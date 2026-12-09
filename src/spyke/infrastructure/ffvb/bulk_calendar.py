"""High-performance parallel FFVB calendar CSV export downloader.

Implements:
- Two-tier prioritized concurrency (global + heavy MySQL entity throttle).
- Shortest-Job-First (SJF) scheduling so fast leagues complete immediately.
- Dual-regime caching integrated with Spyke's ``ArchiveMode`` and ``ArchiveService``:
  past seasons are treated as immutable when cached, while current-season exports
  use SHA-256 fingerprinting to avoid redundant disk rewrites.
- Resilient retries with HTML-error detection and long read timeouts (90s).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

import httpx

from spyke.domain.enums import ArchiveMode, Echelon, RawDataCategory
from spyke.infrastructure.ffvb.validators import is_html_error_response
from spyke.infrastructure.sources.async_http import AsyncHttpEngine, create_async_engine
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.models import ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService

logger = logging.getLogger(__name__)

# Entities known to generate heavy SQL queries on FFVB MySQL (> 400KB to 1.5MB CSV)
KNOWN_HEAVY_ENTITIES: frozenset[str] = frozenset(
    {
        "ABCCS",
        "LIIDF",
        "PTRA69",
        "LIFL",
        "LILO",
        "PTFL59",
        "LILR",
        "LIBR",
        "LINA",
        "LIRA",
        "LIPL",
        "PTIF75",
        "PTIF92",
        "PTIF78",
        "PTIF94",
        "PTBO21",
        "PTCA06",
        "PTCA83",
        "PTMP31",
        "PTPL44",
        "PTPO17",
        "PTRA38",
    }
)


class CalendarDownloadStatus(StrEnum):
    """Outcome of one entity/season calendar export acquisition."""

    CACHED = "CACHED"
    SKIPPED_IMMUTABLE = "SKIPPED_IMMUTABLE"
    UNCHANGED = "UNCHANGED"
    UPDATED = "UPDATED"
    EMPTY = "EMPTY"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class CalendarTask:
    """One (season, entity) calendar export unit of work."""

    entity_code: str
    season: str
    echelon: Echelon | None = None
    is_current_season: bool = True
    is_heavy: bool = False
    priority: int = 100
    pool_code: str | None = None


@dataclass(slots=True)
class CalendarDownloadResult:
    """Acquisition result for one calendar export task."""

    entity_code: str
    season: str
    status: CalendarDownloadStatus
    document: HttpDocument | None = None
    file_size: int = 0
    sha256: str = ""
    duration_s: float = 0.0
    error_message: str | None = None


@dataclass(slots=True)
class CalendarDownloadConfig:
    """Configuration for ``BulkCalendarDownloader``."""

    base_url: str = "https://www.ffvbbeach.org/ffvbapp/"
    endpoint: str = "/resu/vbspo_calendrier_export.php"
    archive_mode: ArchiveMode = ArchiveMode.USE
    engine_name: str = "pycurl"
    concurrency: int = 6
    heavy_concurrency: int = 2
    timeout: float = 90.0
    max_retries: int = 3
    force: bool = False
    current_season: str = field(default_factory=lambda: get_current_season_code())
    current_season_ttl_seconds: float | None = 3600.0


def get_current_season_code() -> str:
    """Return the active FFVB sports season code (e.g. ``'2025/2026'``)."""
    now = datetime.now()
    if now.month >= 7:
        return f"{now.year}/{now.year + 1}"
    return f"{now.year - 1}/{now.year}"


def _task_priority(entity_code: str, echelon: Echelon | None) -> tuple[bool, int]:
    is_heavy = entity_code in KNOWN_HEAVY_ENTITIES
    if is_heavy:
        return True, 90
    if echelon == Echelon.REGIONAL:
        return False, 50
    if echelon == Echelon.DEPARTEMENTAL:
        return False, 20
    return False, 10


class BulkCalendarDownloader:
    """Orchestrates parallel two-tier downloading and caching of FFVB CSV exports."""

    def __init__(
        self,
        config: CalendarDownloadConfig,
        archive: ArchiveService,
        *,
        engine: AsyncHttpEngine | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.archive = archive
        self._external_engine = engine
        self._transport = transport
        self._global_sem: asyncio.Semaphore | None = None
        self._heavy_sem: asyncio.Semaphore | None = None

    def _get_semaphores(self) -> tuple[asyncio.Semaphore, asyncio.Semaphore]:
        if self._global_sem is None:
            self._global_sem = asyncio.Semaphore(max(1, self.config.concurrency))
        if self._heavy_sem is None:
            self._heavy_sem = asyncio.Semaphore(max(1, self.config.heavy_concurrency))
        return self._global_sem, self._heavy_sem

    def build_tasks(
        self,
        entities: Sequence[tuple[str, Echelon | None]],
        seasons: Sequence[str],
        *,
        pool_code: str | None = None,
    ) -> list[CalendarTask]:
        """Construct deduplicated tasks sorted by Shortest-Job-First heuristic."""
        seen: set[tuple[str, str]] = set()
        tasks: list[CalendarTask] = []

        for season in seasons:
            is_curr = season == self.config.current_season
            for entity_code, echelon in entities:
                key = (season, entity_code)
                if key in seen:
                    continue
                seen.add(key)
                is_heavy, priority = _task_priority(entity_code, echelon)
                tasks.append(
                    CalendarTask(
                        entity_code=entity_code,
                        season=season,
                        echelon=echelon,
                        is_current_season=is_curr,
                        is_heavy=is_heavy,
                        priority=priority,
                        pool_code=pool_code,
                    )
                )

        tasks.sort(key=lambda t: (not t.is_current_season, t.priority, t.entity_code, t.season))
        return tasks

    async def _fetch_export_with_retry(
        self,
        engine: AsyncHttpEngine,
        task: CalendarTask,
    ) -> tuple[bytes, str, str | None, int]:
        params: dict[str, str] = {
            "saison": task.season,
            "codent": task.entity_code,
            "calend": "COMPLET",
        }
        if task.pool_code:
            params["poule"] = task.pool_code

        last_error: str = ""
        attempts = max(1, self.config.max_retries)
        for attempt in range(1, attempts + 1):
            result = await engine.fetch(
                self.config.endpoint,
                params=params,
                timeout=self.config.timeout,
            )
            if result.status_code == 200 and not result.error:
                if is_html_error_response(result.body):
                    last_error = f"Server returned HTML error disguised as HTTP 200: {result.body[:120]!r}"
                else:
                    return result.body, result.url, result.content_type, result.status_code
            elif result.status_code in (429, 500, 502, 503, 504) or result.error or result.status_code == 0:
                last_error = result.error or f"HTTP {result.status_code}"
            else:
                raise RuntimeError(f"HTTP {result.status_code} for {task.season}/{task.entity_code}")

            if attempt < attempts:
                backoff = (2 ** (attempt - 1)) * 1.5
                logger.debug(
                    "Retry %d/%d for calendar %s/%s after %.1fs (%s)",
                    attempt,
                    attempts,
                    task.season,
                    task.entity_code,
                    backoff,
                    last_error,
                )
                await asyncio.sleep(backoff)

        raise RuntimeError(last_error or f"Failed to download export for {task.season}/{task.entity_code}")

    async def _execute_task(
        self,
        task: CalendarTask,
        engine: AsyncHttpEngine,
    ) -> CalendarDownloadResult:
        archive_params: dict[str, str] = {"season": task.season, "entity_code": task.entity_code}
        if task.pool_code:
            archive_params["pool_code"] = task.pool_code
        mode = self.config.archive_mode

        if mode == ArchiveMode.OFFLINE:
            doc = self.archive.load(category=RawDataCategory.CALENDAR, params=archive_params)
            if doc is None:
                return CalendarDownloadResult(
                    entity_code=task.entity_code,
                    season=task.season,
                    status=CalendarDownloadStatus.ERROR,
                    error_message="Document not found in archive (OFFLINE mode)",
                )
            sha = hashlib.sha256(doc.body).hexdigest()
            return CalendarDownloadResult(
                entity_code=task.entity_code,
                season=task.season,
                status=CalendarDownloadStatus.CACHED,
                document=doc,
                file_size=len(doc.body),
                sha256=sha,
            )

        if mode == ArchiveMode.USE and not self.config.force:
            ttl = self.config.current_season_ttl_seconds
            can_use_cache = (
                not task.is_current_season
                or ttl is None
                or self.archive.is_fresh(
                    category=RawDataCategory.CALENDAR,
                    params=archive_params,
                    ttl_seconds=ttl,
                )
            )
            if can_use_cache:
                doc = self.archive.load(category=RawDataCategory.CALENDAR, params=archive_params)
                if doc is not None:
                    sha = hashlib.sha256(doc.body).hexdigest()
                    return CalendarDownloadResult(
                        entity_code=task.entity_code,
                        season=task.season,
                        status=CalendarDownloadStatus.CACHED,
                        document=doc,
                        file_size=len(doc.body),
                        sha256=sha,
                    )

        if mode == ArchiveMode.REFRESH and not task.is_current_season and not self.config.force:
            entry = self.archive.get_entry(category=RawDataCategory.CALENDAR, params=archive_params)
            if entry is not None and entry.status == ArchiveStatus.ARCHIVED and entry.file_size > 300:
                doc = self.archive.load(category=RawDataCategory.CALENDAR, params=archive_params)
                if doc is not None:
                    return CalendarDownloadResult(
                        entity_code=task.entity_code,
                        season=task.season,
                        status=CalendarDownloadStatus.SKIPPED_IMMUTABLE,
                        document=doc,
                        file_size=entry.file_size,
                        sha256=entry.sha256 or "",
                    )

        t0 = time.perf_counter()
        global_sem, heavy_sem = self._get_semaphores()
        try:
            if task.is_heavy:
                async with heavy_sem, global_sem:
                    raw_bytes, url, content_type, status_code = await self._fetch_export_with_retry(engine, task)
            else:
                async with global_sem:
                    raw_bytes, url, content_type, status_code = await self._fetch_export_with_retry(engine, task)
        except Exception as exc:
            return CalendarDownloadResult(
                entity_code=task.entity_code,
                season=task.season,
                status=CalendarDownloadStatus.ERROR,
                duration_s=time.perf_counter() - t0,
                error_message=str(exc),
            )

        duration = time.perf_counter() - t0
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        http_params: dict[str, str | list[str]] = {
            "saison": task.season,
            "codent": task.entity_code,
            "calend": "COMPLET",
        }
        if task.pool_code:
            http_params["poule"] = task.pool_code

        document = HttpDocument(
            url=url,
            body=raw_bytes,
            status_code=status_code,
            content_type=content_type or "text/csv",
            etag=None,
            params=http_params,
        )

        if mode != ArchiveMode.DISABLED and not self.config.force:
            cached_sha = self.archive.get_sha256(category=RawDataCategory.CALENDAR, params=archive_params)
            if cached_sha and cached_sha == sha256:
                self.archive.touch_fetched(category=RawDataCategory.CALENDAR, params=archive_params)
                return CalendarDownloadResult(
                    entity_code=task.entity_code,
                    season=task.season,
                    status=CalendarDownloadStatus.UNCHANGED,
                    document=document,
                    file_size=len(raw_bytes),
                    sha256=sha256,
                    duration_s=duration,
                )

        if mode != ArchiveMode.DISABLED:
            self.archive.save(
                document=document,
                category=RawDataCategory.CALENDAR,
                params=archive_params,
                fsync=False,
            )

        has_data_rows = sum(1 for line in raw_bytes.splitlines() if line.strip()) > 1
        final_status = CalendarDownloadStatus.UPDATED if has_data_rows else CalendarDownloadStatus.EMPTY

        return CalendarDownloadResult(
            entity_code=task.entity_code,
            season=task.season,
            status=final_status,
            document=document,
            file_size=len(raw_bytes),
            sha256=sha256,
            duration_s=duration,
        )

    async def download(
        self,
        entities: Sequence[tuple[str, Echelon | None]],
        seasons: Sequence[str],
        *,
        pool_code: str | None = None,
        on_task_done: Callable[[CalendarDownloadResult], None] | None = None,
    ) -> list[CalendarDownloadResult]:
        """Download all configured (season, entity) calendar exports concurrently."""
        tasks = self.build_tasks(entities, seasons, pool_code=pool_code)
        if not tasks:
            return []

        owns_engine = self._external_engine is None
        engine = self._external_engine or create_async_engine(
            self.config.engine_name,
            base_url=self.config.base_url,
            timeout=self.config.timeout,
            worker_threads=max(4, self.config.concurrency * 2),
            transport=self._transport,
        )

        async def worker(task: CalendarTask) -> CalendarDownloadResult:
            res = await self._execute_task(task, engine)
            if on_task_done is not None:
                on_task_done(res)
            return res

        # Reset semaphores so they bind cleanly to the active event loop
        self._global_sem = None
        self._heavy_sem = None

        try:
            if owns_engine:
                await engine.initialize()
            results = await asyncio.gather(*(worker(t) for t in tasks))
            return list(results)
        finally:
            if owns_engine:
                await engine.close()
