"""Generic high-performance parallel FFVB document downloader (GET/POST).

Accelerates referential acquisition phases (entities, clubs, competitions,
adressiers) using:
- PycURL C libcurl + CurlShare connection reuse (or httpx fallback).
- Adaptive concurrency control (AIMD / Gradient / Static) decoupled from disk I/O.
- Bounded async task pools and O(1) archive cache lookups.
- Dual-regime immutability for past seasons and SHA-256 deduplication.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

import httpx

from spyke.domain.enums import ArchiveMode, RawDataCategory
from spyke.infrastructure.sources.async_http import AsyncHttpEngine, FetchResult, create_async_engine
from spyke.infrastructure.sources.concurrency import (
    AdaptiveConcurrencyController,
    ConcurrencyMode,
    ConcurrencySnapshot,
    TimingBreakdown,
)
from spyke.infrastructure.sources.http import HttpDocument, ParameterMapping, url_params_to_str
from spyke.infrastructure.storage.models import ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService

logger = logging.getLogger(__name__)


class DocumentDownloadStatus(StrEnum):
    """Outcome of one referential document download task."""

    CACHED = "cached"
    SKIPPED_IMMUTABLE = "skipped_immutable"
    UNCHANGED = "unchanged"
    UPDATED = "updated"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    INVALID = "invalid"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class DocumentTask:
    """One generic GET or POST FFVB document acquisition unit."""

    key_id: str
    category: RawDataCategory
    archive_params: Mapping[str, Any]
    endpoint: str
    method: Literal["GET", "POST"] = "GET"
    query_params: ParameterMapping | None = None
    form_data: ParameterMapping | None = None
    is_immutable: bool = False
    timeout: float | None = None
    fallback_content_type: str = "text/html"
    metadata: Any = None


@dataclass(slots=True)
class DocumentDownloadResult:
    """Acquisition result and phase timings for one ``DocumentTask``."""

    task: DocumentTask
    status: DocumentDownloadStatus
    document: HttpDocument | None = None
    file_size: int = 0
    sha256: str = ""
    timings: TimingBreakdown = field(default_factory=TimingBreakdown)
    http_status: int = 0
    attempts: int = 1
    error_message: str | None = None


@dataclass(slots=True)
class DocumentBatchSummary:
    """Aggregate summary of a bulk referential document download run."""

    results: list[DocumentDownloadResult]
    wall_time: float
    concurrency_stats: dict[str, Any]
    counts: dict[DocumentDownloadStatus, int]
    total_bytes: int
    throughput_rps: float

    @classmethod
    def from_results(
        cls,
        results: list[DocumentDownloadResult],
        wall_time: float,
        concurrency_stats: dict[str, Any],
    ) -> DocumentBatchSummary:
        counts: dict[DocumentDownloadStatus, int] = dict(Counter(r.status for r in results))
        fetched = [r for r in results if r.status in (DocumentDownloadStatus.UPDATED, DocumentDownloadStatus.UNCHANGED)]
        total_bytes = sum(r.file_size for r in fetched)
        rps = len(fetched) / wall_time if wall_time > 0 else 0.0
        return cls(
            results=results,
            wall_time=wall_time,
            concurrency_stats=concurrency_stats,
            counts=counts,
            total_bytes=total_bytes,
            throughput_rps=rps,
        )


@dataclass(slots=True)
class DocumentBatchConfig:
    """Configuration for ``BulkDocumentDownloader``."""

    base_url: str = "https://www.ffvbbeach.org/ffvbapp/"
    archive_mode: ArchiveMode = ArchiveMode.USE
    engine_name: str = "pycurl"
    concurrency_mode: ConcurrencyMode | str = ConcurrencyMode.AIMD
    max_concurrency: int = 12
    min_concurrency: int = 4
    initial_concurrency: int | None = None
    target_latency: float | None = None
    timeout: float = 30.0
    retries: int = 3
    force: bool = False
    worker_threads: int | None = None


PayloadValidator = Callable[[bytes], str | None]


def validate_non_empty_html(data: bytes) -> str | None:
    """Reject empty payloads or PHP fatal error pages."""
    if not data or not data.strip():
        return "Empty HTTP response body"
    sample = data[:512].decode("latin-1", errors="ignore").casefold()
    if "fatal error" in sample and "<html" not in sample:
        return "PHP fatal error response"
    return None


class BulkDocumentDownloader:
    """High-throughput async downloader for FFVB GET/POST referential documents."""

    def __init__(
        self,
        config: DocumentBatchConfig,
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
            init_c = min(max_c, 10)
        return AdaptiveConcurrencyController(
            mode=mode,
            initial_concurrency=init_c,
            min_concurrency=min_c,
            max_concurrency=max_c,
            target_latency=self.config.target_latency,
        )

    def deduplicate_tasks(self, tasks: Sequence[DocumentTask]) -> list[DocumentTask]:
        """Deduplicate tasks by canonical archive key while preserving order."""
        seen: set[str] = set()
        unique: list[DocumentTask] = []
        for task in tasks:
            archive_key = self.archive.build_key(task.category, task.archive_params)
            if archive_key not in seen:
                seen.add(archive_key)
                unique.append(task)
        return unique

    @staticmethod
    def _document_params_for(task: DocumentTask) -> dict[str, str | list[str]]:
        raw = task.form_data if task.method == "POST" else task.query_params
        converted = url_params_to_str(raw)
        return dict(converted) if converted else {}

    async def _download_one(
        self,
        task: DocumentTask,
        engine: AsyncHttpEngine,
        controller: AdaptiveConcurrencyController,
        *,
        validator: PayloadValidator | None = None,
    ) -> DocumentDownloadResult:
        t_overall_start = time.perf_counter()
        last_error = ""
        last_http_status = 0
        last_timings = TimingBreakdown()
        write_archive = self.config.archive_mode != ArchiveMode.DISABLED
        effective_timeout = task.timeout if task.timeout is not None else self.config.timeout

        for attempt in range(self.config.retries + 1):
            t_queue_start = time.perf_counter()
            fetch_result: FetchResult

            async with controller:
                queue_wait = time.perf_counter() - t_queue_start
                fetch_result = await engine.fetch(
                    task.endpoint,
                    method=task.method,
                    params=task.query_params,
                    data=task.form_data,
                    timeout=effective_timeout,
                )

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
                        category=task.category,
                        params=task.archive_params,
                        status=ArchiveStatus.NOT_FOUND,
                        url=fetch_result.url,
                        http_status=404,
                        detail="HTTP 404",
                    )
                timings.total = time.perf_counter() - t_overall_start
                return DocumentDownloadResult(
                    task=task,
                    status=DocumentDownloadStatus.NOT_FOUND,
                    timings=timings,
                    http_status=404,
                    attempts=attempt + 1,
                    error_message="HTTP 404",
                )

            if http_status == 429:
                controller.record_result(network_duration, is_success=False, is_rate_limit=True, status_detail="429")
                if attempt < self.config.retries:
                    await asyncio.sleep(min(2**attempt, 10))
                    continue
                if write_archive:
                    self.archive.record_status(
                        category=task.category,
                        params=task.archive_params,
                        status=ArchiveStatus.RATE_LIMITED,
                        url=fetch_result.url,
                        http_status=429,
                        detail="HTTP 429",
                    )
                timings.total = time.perf_counter() - t_overall_start
                return DocumentDownloadResult(
                    task=task,
                    status=DocumentDownloadStatus.RATE_LIMITED,
                    timings=timings,
                    http_status=429,
                    attempts=attempt + 1,
                    error_message="HTTP 429",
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
                if write_archive:
                    self.archive.record_status(
                        category=task.category,
                        params=task.archive_params,
                        status=ArchiveStatus.ERROR,
                        url=fetch_result.url,
                        http_status=http_status,
                        detail=f"HTTP {http_status}",
                    )
                timings.total = time.perf_counter() - t_overall_start
                return DocumentDownloadResult(
                    task=task,
                    status=DocumentDownloadStatus.ERROR,
                    timings=timings,
                    http_status=http_status,
                    attempts=attempt + 1,
                    error_message=f"HTTP {http_status}",
                )

            if fetch_result.error or http_status != 200:
                last_error = fetch_result.error or f"HTTP {http_status}"
                controller.record_result(network_duration, is_success=False, status_detail=last_error)
                if attempt < self.config.retries:
                    await asyncio.sleep(min(2**attempt, 10))
                    continue
                break

            data = fetch_result.body
            if validator is not None:
                validation_error = validator(data)
                if validation_error is not None:
                    last_error = validation_error
                    controller.record_result(network_duration, is_success=False, status_detail="invalid_payload")
                    if attempt < self.config.retries:
                        await asyncio.sleep(min(2**attempt, 10))
                        continue
                    if write_archive:
                        self.archive.record_status(
                            category=task.category,
                            params=task.archive_params,
                            status=ArchiveStatus.INVALID,
                            url=fetch_result.url,
                            http_status=http_status,
                            detail=validation_error,
                        )
                    timings.total = time.perf_counter() - t_overall_start
                    return DocumentDownloadResult(
                        task=task,
                        status=DocumentDownloadStatus.INVALID,
                        timings=timings,
                        http_status=http_status,
                        attempts=attempt + 1,
                        error_message=validation_error,
                    )

            sha256 = hashlib.sha256(data).hexdigest()
            document = HttpDocument(
                url=fetch_result.url,
                body=data,
                status_code=http_status,
                content_type=fetch_result.content_type or task.fallback_content_type,
                etag=None,
                params=self._document_params_for(task),
            )

            if write_archive and not self.config.force:
                cached_sha = self.archive.get_sha256(category=task.category, params=task.archive_params)
                if cached_sha and cached_sha == sha256:
                    timings.total = time.perf_counter() - t_overall_start
                    controller.record_result(network_duration, is_success=True)
                    return DocumentDownloadResult(
                        task=task,
                        status=DocumentDownloadStatus.UNCHANGED,
                        document=document,
                        file_size=len(data),
                        sha256=sha256,
                        timings=timings,
                        http_status=http_status,
                        attempts=attempt + 1,
                    )

            t_disk_start = time.perf_counter()
            if write_archive:
                self.archive.save(
                    document=document,
                    category=task.category,
                    params=task.archive_params,
                    fsync=False,
                )
            timings.disk = time.perf_counter() - t_disk_start
            timings.total = time.perf_counter() - t_overall_start
            controller.record_result(network_duration, is_success=True)

            return DocumentDownloadResult(
                task=task,
                status=DocumentDownloadStatus.UPDATED,
                document=document,
                file_size=len(data),
                sha256=sha256,
                timings=timings,
                http_status=http_status,
                attempts=attempt + 1,
            )

        last_timings.total = time.perf_counter() - t_overall_start
        if write_archive:
            self.archive.record_status(
                category=task.category,
                params=task.archive_params,
                status=ArchiveStatus.ERROR,
                http_status=last_http_status,
                detail=last_error,
            )
        return DocumentDownloadResult(
            task=task,
            status=DocumentDownloadStatus.ERROR,
            timings=last_timings,
            http_status=last_http_status,
            attempts=self.config.retries + 1,
            error_message=last_error,
        )

    def _emit_result(
        self,
        res: DocumentDownloadResult,
        results: list[DocumentDownloadResult],
        *,
        on_document: Callable[[DocumentDownloadResult], None] | None,
        retain_documents: bool,
    ) -> None:
        if on_document is not None:
            on_document(res)
        if not retain_documents:
            res.document = None
        results.append(res)

    async def download(
        self,
        tasks: Sequence[DocumentTask],
        *,
        validator: PayloadValidator | None = None,
        on_document: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        retain_documents: bool = True,
    ) -> DocumentBatchSummary:
        """Download or load from archive all ``tasks`` concurrently."""
        unique_tasks = self.deduplicate_tasks(tasks)
        controller = self._build_controller()
        if on_telemetry is not None:
            controller.add_listener(on_telemetry)

        if not unique_tasks:
            return DocumentBatchSummary.from_results([], 0.0, controller.get_summary_stats())

        t_start = time.perf_counter()
        results: list[DocumentDownloadResult] = []
        pending_tasks: list[DocumentTask] = []
        mode = self.config.archive_mode

        for task in unique_tasks:
            if mode == ArchiveMode.OFFLINE:
                doc = self.archive.load(category=task.category, params=task.archive_params)
                if doc is None:
                    res = DocumentDownloadResult(
                        task=task,
                        status=DocumentDownloadStatus.ERROR,
                        error_message="Document not found in archive (OFFLINE mode)",
                    )
                else:
                    res = DocumentDownloadResult(
                        task=task,
                        status=DocumentDownloadStatus.CACHED,
                        document=doc,
                        file_size=len(doc.body),
                        sha256=hashlib.sha256(doc.body).hexdigest(),
                    )
                self._emit_result(res, results, on_document=on_document, retain_documents=retain_documents)
                continue

            if (
                mode == ArchiveMode.USE
                and not self.config.force
                and self.archive.has_archived_key(self.archive.build_key(task.category, task.archive_params))
            ):
                doc = self.archive.load(category=task.category, params=task.archive_params)
                if doc is not None:
                    res = DocumentDownloadResult(
                        task=task,
                        status=DocumentDownloadStatus.CACHED,
                        document=doc,
                        file_size=len(doc.body),
                        sha256=self.archive.get_sha256(category=task.category, params=task.archive_params) or "",
                    )
                    self._emit_result(res, results, on_document=on_document, retain_documents=retain_documents)
                    continue

            if (
                mode == ArchiveMode.REFRESH
                and task.is_immutable
                and not self.config.force
                and self.archive.has_archived_key(self.archive.build_key(task.category, task.archive_params))
            ):
                doc = self.archive.load(category=task.category, params=task.archive_params)
                if doc is not None:
                    res = DocumentDownloadResult(
                        task=task,
                        status=DocumentDownloadStatus.SKIPPED_IMMUTABLE,
                        document=doc,
                        file_size=len(doc.body),
                        sha256=self.archive.get_sha256(category=task.category, params=task.archive_params) or "",
                    )
                    self._emit_result(res, results, on_document=on_document, retain_documents=retain_documents)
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

            active: set[asyncio.Task[DocumentDownloadResult]] = set()
            try:
                if owns_engine:
                    await engine.initialize()
                task_iter = iter(pending_tasks)
                initial_batch = min(max(1, self.config.max_concurrency * 2), len(pending_tasks))
                for _ in range(initial_batch):
                    next_task = next(task_iter, None)
                    if next_task is None:
                        break
                    active.add(
                        asyncio.create_task(self._download_one(next_task, engine, controller, validator=validator))
                    )

                while active:
                    done, active = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                    for completed in done:
                        res = completed.result()
                        self._emit_result(
                            res,
                            results,
                            on_document=on_document,
                            retain_documents=retain_documents,
                        )
                        next_task = next(task_iter, None)
                        if next_task is not None:
                            active.add(
                                asyncio.create_task(
                                    self._download_one(next_task, engine, controller, validator=validator)
                                )
                            )
            finally:
                for pending_t in active:
                    pending_t.cancel()
                if active:
                    await asyncio.gather(*active, return_exceptions=True)
                if owns_engine:
                    await engine.close()

        wall_time = time.perf_counter() - t_start
        return DocumentBatchSummary.from_results(results, wall_time, controller.get_summary_stats())
