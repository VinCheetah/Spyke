from __future__ import annotations

from collections.abc import Callable, Sequence

from spyke.application.imports.base import BaseImporter, run_async
from spyke.domain.match import MatchModel
from spyke.infrastructure.ffvb.bulk_fdme import (
    BulkFdmeDownloader,
    FdmeBatchSummary,
    FdmeDownloadResult,
    FdmeTask,
)
from spyke.infrastructure.ffvb.dto import FdmeRecord, MatchRecord
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot


class FdmeImporter(BaseImporter[FdmeRecord, MatchModel]):
    """High-speed concurrent downloader and archive manager for FFVB FDME PDFs."""

    last_summary: FdmeBatchSummary | None = None

    @staticmethod
    def build_tasks(matches: Sequence[MatchRecord], *, limit: int | None = None) -> list[FdmeTask]:
        """Convert deduplicated ``MatchRecord`` entries into ``FdmeTask`` items."""
        tasks: list[FdmeTask] = []
        seen: set[str] = set()
        for match in matches:
            task = FdmeTask(
                season=match.season.code,
                entity_code=match.entity,
                match_code=match.code,
                competition=match.code[:3],
            )
            if task.id in seen:
                continue
            seen.add(task.id)
            tasks.append(task)
            if limit is not None and limit > 0 and len(tasks) >= limit:
                break
        return tasks

    async def download_fdmes_async(
        self,
        matches: Sequence[MatchRecord],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        min_concurrency: int | None = None,
        force: bool = False,
        limit: int | None = None,
        on_progress: Callable[[FdmeDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkFdmeDownloader | None = None,
    ) -> FdmeBatchSummary:
        """Download, validate, and archive FDME PDFs concurrently."""
        tasks = self.build_tasks(matches, limit=limit)
        active_downloader = downloader or self.client.create_fdme_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency,
            min_concurrency=min_concurrency,
            force=force,
        )
        summary = await active_downloader.download(
            tasks,
            on_progress=on_progress,
            on_telemetry=on_telemetry,
        )
        self.last_summary = summary
        return summary

    def download_fdmes(
        self,
        matches: Sequence[MatchRecord],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        min_concurrency: int | None = None,
        force: bool = False,
        limit: int | None = None,
        on_progress: Callable[[FdmeDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkFdmeDownloader | None = None,
    ) -> FdmeBatchSummary:
        """Synchronous wrapper around ``download_fdmes_async``."""
        return run_async(
            self.download_fdmes_async(
                matches,
                engine_name=engine_name,
                concurrency_mode=concurrency_mode,
                concurrency=concurrency,
                min_concurrency=min_concurrency,
                force=force,
                limit=limit,
                on_progress=on_progress,
                on_telemetry=on_telemetry,
                downloader=downloader,
            )
        )

    def get_fdme(
        self,
        matches: Sequence[MatchRecord],
        *,
        limit: int | None = None,
        force: bool = False,
    ) -> FdmeBatchSummary:
        """Fetch and archive FDME PDFs for the provided matches."""
        return self.download_fdmes(matches, limit=limit, force=force)
