"""High-performance parallel FFVB FDME (match sheet PDF) downloader.

Implements:
- Adaptive concurrency control (AIMD / Gradient / Static) decoupled from disk I/O.
- Pluggable PycURL (libcurl C + CurlShare keep-alive) and httpx async engines.
- Bounded async task pool for 1,000-100,000+ matches without unbounded task creation.
- O(1) SQLite WAL archive pre-filtering + atomic disk writes without fsync stalls.
- Binary PDF integrity validation (%PDF-, %%EOF) and blank template detection.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx

from spyke.domain.enums import ArchiveMode, RawDataCategory
from spyke.infrastructure.ffvb.validators import (
    is_blank_match_sheet,
    is_pdf_complete,
    is_pdf_header,
)
from spyke.infrastructure.sources.async_http import AsyncHttpEngine, FetchResult, create_async_engine
from spyke.infrastructure.sources.concurrency import (
    AdaptiveConcurrencyController,
    ConcurrencyMode,
    ConcurrencySnapshot,
    TimingBreakdown,
)
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.models import ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService

logger = logging.getLogger(__name__)


class FdmeDownloadStatus(StrEnum):
    """Outcome of one match sheet PDF download attempt."""

    DOWNLOADED = "downloaded"
    ALREADY_PRESENT = "already_present"
    NOT_FOUND = "not_found"
    BLANK_TEMPLATE = "blank_template"
    RATE_LIMITED = "rate_limited"
    INVALID = "invalid"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class FdmeTask:
    """One match sheet PDF download unit of work."""

    season: str
    entity_code: str
    match_code: str
    competition: str

    @property
    def id(self) -> str:
        return f"{self.season}_{self.entity_code}_{self.match_code}"

    @property
    def archive_params(self) -> dict[str, str]:
        return {
            "season": self.season,
            "entity_code": self.entity_code,
            "competition": self.competition,
            "match_code": self.match_code,
        }


@dataclass(slots=True)
class FdmeDownloadResult:
    """Detailed outcome and timings for one FDME task."""

    task: FdmeTask
    status: FdmeDownloadStatus
    size: int = 0
    sha256: str = ""
    storage_key: str = ""
    timings: TimingBreakdown = field(default_factory=TimingBreakdown)
    http_status: int = 0
    attempts: int = 1
    detail: str = ""


@dataclass(slots=True)
class FdmeBatchSummary:
    """Aggregate summary of a batch FDME download run."""

    results: list[FdmeDownloadResult]
    wall_time: float
    concurrency_stats: dict[str, Any]
    counts: dict[FdmeDownloadStatus, int]
    total_bytes: int
    throughput_rps: float
    throughput_mbps: float

    @classmethod
    def from_results(
        cls,
        results: list[FdmeDownloadResult],
        wall_time: float,
        concurrency_stats: dict[str, Any],
    ) -> FdmeBatchSummary:
        counts: dict[FdmeDownloadStatus, int] = dict(Counter(r.status for r in results))
        downloaded = [r for r in results if r.status == FdmeDownloadStatus.DOWNLOADED]
        total_bytes = sum(r.size for r in downloaded)
        rps = len(downloaded) / wall_time if wall_time > 0 else 0.0
        mbps = (total_bytes / (1024 * 1024)) / wall_time if wall_time > 0 else 0.0
        return cls(
            results=results,
            wall_time=wall_time,
            concurrency_stats=concurrency_stats,
            counts=counts,
            total_bytes=total_bytes,
            throughput_rps=rps,
            throughput_mbps=mbps,
        )


@dataclass(slots=True)
class FdmeDownloadConfig:
    """Configuration for ``BulkFdmeDownloader``."""

    base_url: str = "https://www.ffvbbeach.org/ffvbapp/"
    endpoint: str = "/resu/ffvolley_fdme.php"
    archive_mode: ArchiveMode = ArchiveMode.USE
    engine_name: str = "pycurl"
    concurrency_mode: ConcurrencyMode | str = ConcurrencyMode.AIMD
    max_concurrency: int = 16
    min_concurrency: int = 4
    initial_concurrency: int | None = None
    target_latency: float | None = None
    timeout: float = 30.0
    retries: int = 3
    force: bool = False
    worker_threads: int | None = None


class BulkFdmeDownloader:
    """High-throughput async downloader for FFVB PDF match sheets."""

    def __init__(
        self,
        config: FdmeDownloadConfig,
        archive: ArchiveService,
        *,
        engine: AsyncHttpEngine | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.archive = archive
        self._external_engine = engine
        self._transport = transport

    def _build_controller(self) -> AdaptiveConcurrencyController:
        mode = self.config.concurrency_mode
        if not isinstance(mode, ConcurrencyMode):
            mode = ConcurrencyMode(mode.lower())
        max_c = max(1, self.config.max_concurrency)
        min_c = max(1, min(self.config.min_concurrency, max_c))
        if self.config.initial_concurrency is not None:
            init_c = self.config.initial_concurrency
        elif mode == ConcurrencyMode.STATIC:
            init_c = max_c
        else:
            init_c = min(max_c, 12)
        return AdaptiveConcurrencyController(
            mode=mode,
            initial_concurrency=init_c,
            min_concurrency=min_c,
            max_concurrency=max_c,
            target_latency=self.config.target_latency,
        )

    async def _download_one(
        self,
        task: FdmeTask,
        engine: AsyncHttpEngine,
        controller: AdaptiveConcurrencyController,
    ) -> FdmeDownloadResult:
        t_overall_start = time.perf_counter()
        last_error = ""
        last_http_status = 0
        last_timings = TimingBreakdown()
        archive_params = task.archive_params
        query_params: dict[str, str | list[str]] = {
            "saison": task.season,
            "codent": task.entity_code,
            "codmatch": task.match_code,
        }
        storage_key = self.archive.build_key(RawDataCategory.FDME, archive_params)
        write_archive = self.config.archive_mode != ArchiveMode.DISABLED

        for attempt in range(self.config.retries + 1):
            t_queue_start = time.perf_counter()
            fetch_result: FetchResult

            async with controller:
                queue_wait = time.perf_counter() - t_queue_start
                fetch_result = await engine.fetch(
                    self.config.endpoint,
                    params=query_params,
                    timeout=self.config.timeout,
                )

            # Concurrency slot is released immediately before validation, disk I/O, or SQLite writes.
            timings = fetch_result.timings
            timings.queue_wait = queue_wait
            network_duration = timings.network_duration
            last_timings = timings
            last_http_status = fetch_result.status_code
            http_status = fetch_result.status_code

            if http_status == 404:
                controller.record_result(network_duration, is_success=True, status_detail="404")
                if write_archive:
                    self.archive.record_status(
                        category=RawDataCategory.FDME,
                        params=archive_params,
                        status=ArchiveStatus.NOT_FOUND,
                        url=fetch_result.url,
                        http_status=404,
                        detail="HTTP 404",
                    )
                timings.total = time.perf_counter() - t_overall_start
                return FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.NOT_FOUND,
                    storage_key=storage_key,
                    timings=timings,
                    http_status=404,
                    attempts=attempt + 1,
                    detail="HTTP 404",
                )

            if http_status == 429:
                controller.record_result(network_duration, is_success=False, is_rate_limit=True, status_detail="429")
                if attempt < self.config.retries:
                    await asyncio.sleep(min(2**attempt, 10))
                    continue
                timings.total = time.perf_counter() - t_overall_start
                return FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.RATE_LIMITED,
                    storage_key=storage_key,
                    timings=timings,
                    http_status=429,
                    attempts=attempt + 1,
                    detail="HTTP 429",
                )

            if http_status >= 500:
                controller.record_result(
                    network_duration,
                    is_success=False,
                    is_server_error=True,
                    status_detail=str(http_status),
                )
                if attempt < self.config.retries:
                    await asyncio.sleep(min(2**attempt, 10))
                    continue
                timings.total = time.perf_counter() - t_overall_start
                return FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.ERROR,
                    storage_key=storage_key,
                    timings=timings,
                    http_status=http_status,
                    attempts=attempt + 1,
                    detail=f"HTTP {http_status}",
                )

            if fetch_result.error or http_status != 200:
                last_error = fetch_result.error or f"HTTP {http_status}"
                controller.record_result(network_duration, is_success=False, status_detail=last_error)
                if attempt < self.config.retries:
                    await asyncio.sleep(min(2**attempt, 10))
                    continue
                break

            data = fetch_result.body
            if not is_pdf_header(data):
                controller.record_result(network_duration, is_success=True, status_detail="invalid_header")
                if write_archive:
                    self.archive.record_status(
                        category=RawDataCategory.FDME,
                        params=archive_params,
                        status=ArchiveStatus.INVALID,
                        url=fetch_result.url,
                        http_status=http_status,
                        detail="Missing %PDF- magic bytes",
                    )
                timings.total = time.perf_counter() - t_overall_start
                return FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.INVALID,
                    storage_key=storage_key,
                    timings=timings,
                    http_status=http_status,
                    attempts=attempt + 1,
                    detail="Missing %PDF- magic bytes",
                )

            if not is_pdf_complete(data):
                last_error = "Incomplete PDF: missing %%EOF"
                controller.record_result(network_duration, is_success=False, status_detail="incomplete_pdf")
                if attempt < self.config.retries:
                    await asyncio.sleep(min(2**attempt, 10))
                    continue
                if write_archive:
                    self.archive.record_status(
                        category=RawDataCategory.FDME,
                        params=archive_params,
                        status=ArchiveStatus.INVALID,
                        url=fetch_result.url,
                        http_status=http_status,
                        detail=last_error,
                    )
                timings.total = time.perf_counter() - t_overall_start
                return FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.INVALID,
                    storage_key=storage_key,
                    timings=timings,
                    http_status=http_status,
                    attempts=attempt + 1,
                    detail=last_error,
                )

            if is_blank_match_sheet(data):
                controller.record_result(network_duration, is_success=True, status_detail="blank_template")
                if write_archive:
                    self.archive.record_status(
                        category=RawDataCategory.FDME,
                        params=archive_params,
                        status=ArchiveStatus.BLANK_TEMPLATE,
                        url=fetch_result.url,
                        http_status=http_status,
                        detail="Unpopulated blank template",
                    )
                timings.total = time.perf_counter() - t_overall_start
                return FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.BLANK_TEMPLATE,
                    size=len(data),
                    storage_key=storage_key,
                    timings=timings,
                    http_status=http_status,
                    attempts=attempt + 1,
                    detail="Unpopulated blank template",
                )

            t_disk_start = time.perf_counter()
            sha256 = ""
            if write_archive:
                document = HttpDocument(
                    url=fetch_result.url,
                    body=data,
                    status_code=http_status,
                    content_type=fetch_result.content_type or "application/pdf",
                    etag=None,
                    params=query_params,
                )
                _, sha256 = self.archive.save(
                    document=document,
                    category=RawDataCategory.FDME,
                    params=archive_params,
                    fsync=False,
                )
            timings.disk = time.perf_counter() - t_disk_start
            timings.total = time.perf_counter() - t_overall_start
            controller.record_result(network_duration, is_success=True)

            return FdmeDownloadResult(
                task=task,
                status=FdmeDownloadStatus.DOWNLOADED,
                size=len(data),
                sha256=sha256,
                storage_key=storage_key,
                timings=timings,
                http_status=http_status,
                attempts=attempt + 1,
            )

        last_timings.total = time.perf_counter() - t_overall_start
        if write_archive:
            self.archive.record_status(
                category=RawDataCategory.FDME,
                params=archive_params,
                status=ArchiveStatus.ERROR,
                http_status=last_http_status,
                detail=last_error,
            )
        return FdmeDownloadResult(
            task=task,
            status=FdmeDownloadStatus.ERROR,
            storage_key=storage_key,
            timings=last_timings,
            http_status=last_http_status,
            attempts=self.config.retries + 1,
            detail=last_error,
        )

    @staticmethod
    def deduplicate_tasks(tasks: Sequence[FdmeTask]) -> list[FdmeTask]:
        """Return tasks deduplicated by ``task.id`` while preserving order."""
        seen: set[str] = set()
        unique: list[FdmeTask] = []
        for task in tasks:
            if task.id not in seen:
                seen.add(task.id)
                unique.append(task)
        return unique

    async def download(
        self,
        tasks: Sequence[FdmeTask],
        *,
        on_progress: Callable[[FdmeDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
    ) -> FdmeBatchSummary:
        """Download and validate a batch of FDME PDFs with adaptive concurrency."""
        unique_tasks = self.deduplicate_tasks(tasks)
        controller = self._build_controller()
        if on_telemetry is not None:
            controller.add_listener(on_telemetry)

        if not unique_tasks:
            return FdmeBatchSummary.from_results([], 0.0, controller.get_summary_stats())

        t_start = time.perf_counter()
        results: list[FdmeDownloadResult] = []
        pending_tasks: list[FdmeTask] = []
        mode = self.config.archive_mode

        for task in unique_tasks:
            archive_params = task.archive_params
            storage_key = self.archive.build_key(RawDataCategory.FDME, archive_params)
            if mode == ArchiveMode.OFFLINE:
                if self.archive.is_archived(
                    category=RawDataCategory.FDME,
                    params=archive_params,
                    verify_disk=True,
                    verify_pdf=True,
                ):
                    res = FdmeDownloadResult(
                        task=task,
                        status=FdmeDownloadStatus.ALREADY_PRESENT,
                        size=self.archive.get_archived_size_by_key(storage_key) or 0,
                        storage_key=storage_key,
                    )
                else:
                    res = FdmeDownloadResult(
                        task=task,
                        status=FdmeDownloadStatus.NOT_FOUND,
                        storage_key=storage_key,
                        detail="Missing in archive (OFFLINE mode)",
                    )
                results.append(res)
                if on_progress is not None:
                    on_progress(res)
                continue

            if (
                mode == ArchiveMode.USE
                and not self.config.force
                and self.archive.is_archived(
                    category=RawDataCategory.FDME,
                    params=archive_params,
                )
            ):
                res = FdmeDownloadResult(
                    task=task,
                    status=FdmeDownloadStatus.ALREADY_PRESENT,
                    size=self.archive.get_archived_size_by_key(storage_key) or 0,
                    storage_key=storage_key,
                )
                results.append(res)
                if on_progress is not None:
                    on_progress(res)
                continue

            pending_tasks.append(task)

        if pending_tasks:
            owns_engine = self._external_engine is None
            worker_threads = self.config.worker_threads or max(8, self.config.max_concurrency + 8)
            engine = self._external_engine or create_async_engine(
                self.config.engine_name,
                base_url=self.config.base_url,
                timeout=self.config.timeout,
                worker_threads=worker_threads,
                transport=self._transport,
            )

            active: set[asyncio.Task[FdmeDownloadResult]] = set()
            try:
                if owns_engine:
                    await engine.initialize()
                task_iter = iter(pending_tasks)
                initial_batch = min(max(1, self.config.max_concurrency * 2), len(pending_tasks))
                for _ in range(initial_batch):
                    next_task = next(task_iter, None)
                    if next_task is None:
                        break
                    active.add(asyncio.create_task(self._download_one(next_task, engine, controller)))

                while active:
                    done, active = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                    for completed in done:
                        res = completed.result()
                        results.append(res)
                        if on_progress is not None:
                            on_progress(res)
                        next_task = next(task_iter, None)
                        if next_task is not None:
                            active.add(asyncio.create_task(self._download_one(next_task, engine, controller)))
            finally:
                for pending_t in active:
                    pending_t.cancel()
                if active:
                    await asyncio.gather(*active, return_exceptions=True)
                if owns_engine:
                    await engine.close()

        wall_time = time.perf_counter() - t_start
        return FdmeBatchSummary.from_results(results, wall_time, controller.get_summary_stats())
