from __future__ import annotations

from collections.abc import Callable, Sequence

from spyke.application.cleaning import is_placeholder_team_name
from spyke.application.imports.base import BaseImporter, run_async
from spyke.application.imports.fdme_parallel import FdmeParseOutcome, FdmeSourceItem, parse_fdme_files_parallel
from spyke.application.imports.lnv import LnvImportService
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.database.models.models import MatchModel
from spyke.infrastructure.ffvb.bulk_fdme import (
    BulkFdmeDownloader,
    FdmeBatchSummary,
    FdmeDownloadResult,
    FdmeDownloadStatus,
    FdmeTask,
)
from spyke.infrastructure.ffvb.dto import FdmeRecord, MatchRecord
from spyke.infrastructure.lnv.dataproject import comp_group_from_code
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot
from spyke.infrastructure.storage.models import ArchiveStatus


def is_played_match(match: MatchRecord) -> bool:
    """Return ``True`` when a calendar match has a recorded outcome and is not exempt/double-forfeit."""
    if is_placeholder_team_name(match.a_team) or is_placeholder_team_name(match.b_team):
        return False
    if match.sets:
        return True
    if match.total_points and (match.total_points[0] > 0 or match.total_points[1] > 0):
        return True
    if match.score is not None:
        sa = match.score[0].strip().upper()
        sb = match.score[1].strip().upper()
        if (sa, sb) not in {("", ""), ("0", "0"), ("F", "F")}:
            return True
    return False


class FdmeImporter(BaseImporter[FdmeRecord, MatchModel]):
    """High-speed concurrent downloader and archive manager for FFVB FDME PDFs."""

    last_summary: FdmeBatchSummary | None = None

    @staticmethod
    def build_tasks(
        matches: Sequence[MatchRecord],
        *,
        limit: int | None = None,
        played_only: bool = True,
    ) -> list[FdmeTask]:
        """Convert deduplicated ``MatchRecord`` entries into ``FdmeTask`` items."""
        tasks: list[FdmeTask] = []
        seen: set[str] = set()
        for match in matches:
            if played_only and not is_played_match(match):
                continue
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
        played_only: bool = True,
        on_progress: Callable[[FdmeDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkFdmeDownloader | None = None,
        tasks: Sequence[FdmeTask] | None = None,
    ) -> FdmeBatchSummary:
        """Download, validate, and archive FDME PDFs (FFVB + LNV DataProject for AALNV)."""
        resolved_tasks = (
            list(tasks) if tasks is not None else self.build_tasks(matches, limit=limit, played_only=played_only)
        )
        archive = getattr(self.client, "archive", None)

        # Route real pro AALNV matches away from FFVB's empty placeholder endpoint
        ffvb_tasks: list[FdmeTask] = []
        lnv_matches: list[MatchRecord] = []
        lnv_task_map: dict[tuple[str, str], FdmeTask] = {}
        matched_by_key = {(m.season.code, m.entity.strip().upper(), m.code.strip()): m for m in matches}

        for task in resolved_tasks:
            if (
                archive is not None
                and task.entity_code.strip().upper() == "AALNV"
                and comp_group_from_code(task.match_code) is not None
            ):
                lnv_task_map[(task.season, task.match_code)] = task
                src_match = matched_by_key.get((task.season, "AALNV", task.match_code))
                if src_match is not None:
                    lnv_matches.append(src_match)
            else:
                ffvb_tasks.append(task)

        active_downloader = downloader or self.client.create_fdme_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency,
            min_concurrency=min_concurrency,
            force=force,
        )
        summary = await active_downloader.download(
            ffvb_tasks,
            on_progress=on_progress,
            on_telemetry=on_telemetry,
        )

        if lnv_matches and archive is not None:
            lnv_svc = LnvImportService(archive=archive)
            await lnv_svc.download_for_match_records(lnv_matches, force=force)
            for (_season_code, _match_code), task in lnv_task_map.items():
                entry = archive.get_entry(category=RawDataCategory.FDME, params=task.archive_params)
                if entry is not None and entry.file_path:
                    res = FdmeDownloadResult(
                        task=task,
                        status=FdmeDownloadStatus.DOWNLOADED,
                        size=entry.file_size or 0,
                        sha256=entry.sha256 or "",
                        storage_key=entry.key,
                    )
                    summary.results.append(res)
                    summary.counts[FdmeDownloadStatus.DOWNLOADED] = (
                        summary.counts.get(FdmeDownloadStatus.DOWNLOADED, 0) + 1
                    )
                else:
                    res = FdmeDownloadResult(task=task, status=FdmeDownloadStatus.NOT_FOUND)
                    summary.results.append(res)
                    summary.counts[FdmeDownloadStatus.NOT_FOUND] = (
                        summary.counts.get(FdmeDownloadStatus.NOT_FOUND, 0) + 1
                    )
                if on_progress is not None:
                    on_progress(res)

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
        played_only: bool = True,
        on_progress: Callable[[FdmeDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkFdmeDownloader | None = None,
        tasks: Sequence[FdmeTask] | None = None,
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
                played_only=played_only,
                on_progress=on_progress,
                on_telemetry=on_telemetry,
                downloader=downloader,
                tasks=tasks,
            )
        )

    def get_fdme(
        self,
        matches: Sequence[MatchRecord],
        *,
        limit: int | None = None,
        force: bool = False,
        played_only: bool = True,
    ) -> FdmeBatchSummary:
        """Fetch and archive FDME PDFs for the provided matches."""
        return self.download_fdmes(matches, limit=limit, force=force, played_only=played_only)

    def parse_downloaded_fdmes(
        self,
        summary: FdmeBatchSummary,
        *,
        workers: int | None = None,
        on_chunk_done: Callable[[int, int], None] | None = None,
        skip_keys: set[tuple[str, str, str]] | None = None,
    ) -> FdmeParseOutcome:
        """Parse all ready/archived FDME PDFs from a download batch in parallel across CPU cores."""
        archive = getattr(self.client, "archive", None)
        if archive is None:
            return FdmeParseOutcome(records={}, errors=[])

        # Filter eligible results, then batch-resolve archive file paths per season (no N+1 queries)
        ready_results = [
            res
            for res in summary.results
            if res.status in (FdmeDownloadStatus.DOWNLOADED, FdmeDownloadStatus.ALREADY_PRESENT)
            and not (
                skip_keys
                and res.status == FdmeDownloadStatus.ALREADY_PRESENT
                and (res.task.season, res.task.entity_code.strip().upper(), res.task.match_code.strip()) in skip_keys
            )
        ]
        if not ready_results:
            return FdmeParseOutcome(records={}, errors=[])

        file_path_by_key: dict[tuple[str, str, str], str] = {}
        seasons_needed = sorted({res.task.season for res in ready_results})
        for s_code in seasons_needed:
            entries, _ = archive.list_entries(
                category=RawDataCategory.FDME,
                status=ArchiveStatus.ARCHIVED,
                season=s_code,
                limit=None,
            )
            for entry in entries:
                if entry.season and entry.entity_code and entry.match_code and entry.file_path:
                    file_path_by_key[(entry.season, entry.entity_code.strip().upper(), entry.match_code.strip())] = (
                        entry.file_path
                    )

        items: list[FdmeSourceItem] = []
        for res in ready_results:
            lookup_key = (res.task.season, res.task.entity_code.strip().upper(), res.task.match_code.strip())
            rel_path = file_path_by_key.get(lookup_key)
            if rel_path is None:
                entry = archive.get_entry(category=RawDataCategory.FDME, params=res.task.archive_params)
                rel_path = entry.file_path if entry is not None else None
            if rel_path:
                path = archive.resolve_path(rel_path)
                if path.exists():
                    items.append(
                        FdmeSourceItem(
                            season_code=res.task.season,
                            entity_code=res.task.entity_code,
                            match_code=res.task.match_code,
                            file_path=path,
                        )
                    )
        return parse_fdme_files_parallel(items, workers=workers, on_chunk_done=on_chunk_done)
