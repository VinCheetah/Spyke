"""Concurrent acquisition and header-only parsing of 3-char blank FDME pool templates."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from spyke.application.imports.base import BaseImporter, run_async
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.database.models.models import PoolModel
from spyke.infrastructure.ffvb.bulk_calendar import get_current_season_code
from spyke.infrastructure.ffvb.bulk_documents import (
    BulkDocumentDownloader,
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
)
from spyke.infrastructure.ffvb.dto import CompetitionRecord, MatchRecord, PoolHeaderRecord
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser
from spyke.infrastructure.ffvb.validators import is_pdf_complete, is_pdf_header
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot

logger = logging.getLogger(__name__)


def _validate_pool_fdme_pdf(data: bytes) -> str | None:
    if not is_pdf_header(data):
        return "Response is not a PDF (%PDF- header missing)"
    if not is_pdf_complete(data):
        return "Incomplete PDF (missing %%EOF)"
    return None


class PoolFdmeImporter(BaseImporter[PoolHeaderRecord, PoolModel]):
    """Fetch and parse 3-char pool-code blank FDME PDFs for reliable category & gender classification."""

    last_summary: DocumentBatchSummary | None = None

    @staticmethod
    def build_tasks(
        competitions: Sequence[CompetitionRecord],
        matches: Sequence[MatchRecord],
        *,
        endpoint: str,
    ) -> list[DocumentTask]:
        """Collect unique ``(season, entity, pool_code)`` targets across competitions and calendars."""
        current_season = get_current_season_code()
        pool_specs: dict[tuple[str, str, str], None] = {}

        for comp in competitions:
            s_code = Season(comp.season_start).code
            ent = comp.entity_code.strip().upper()
            for pool in comp.pools:
                if pool.code and (p_code := pool.code.strip()):
                    pool_specs[(s_code, ent, p_code)] = None

        for match in matches:
            s_code = match.season.code
            ent = match.entity.strip().upper()
            if len(match.code) >= 3:
                p_code = match.code[:3].strip()
                if p_code:
                    pool_specs[(s_code, ent, p_code)] = None

        tasks: list[DocumentTask] = []
        for s_code, ent, p_code in sorted(pool_specs):
            tasks.append(
                DocumentTask(
                    key_id=f"{s_code}:{ent}:{p_code}",
                    category=RawDataCategory.POOL_FDME,
                    archive_params={"season": s_code, "entity_code": ent, "pool_code": p_code},
                    endpoint=endpoint,
                    method="GET",
                    query_params={"saison": s_code, "codent": ent, "codmatch": p_code},
                    is_immutable=s_code != current_season,
                    fallback_content_type="application/pdf",
                    metadata=(s_code, ent, p_code),
                )
            )
        return tasks

    async def get_pool_headers_async(
        self,
        competitions: Sequence[CompetitionRecord],
        matches: Sequence[MatchRecord] = (),
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
        tasks: list[DocumentTask] | None = None,
    ) -> dict[tuple[str, str, str], PoolHeaderRecord]:
        """Download and extract age category / gender headers for all pools."""
        resolved_tasks = (
            tasks if tasks is not None else self.build_tasks(competitions, matches, endpoint=self.client.endpoints.fdme)
        )
        if not resolved_tasks:
            self.last_summary = None
            return {}

        active_downloader = downloader or self.client.create_document_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency,
            force=force,
        )
        parser = FdmeParser()
        headers: dict[tuple[str, str, str], PoolHeaderRecord] = {}

        def handle_document(res: DocumentDownloadResult) -> None:
            if res.document is not None and res.status in (
                DocumentDownloadStatus.CACHED,
                DocumentDownloadStatus.SKIPPED_IMMUTABLE,
                DocumentDownloadStatus.UNCHANGED,
                DocumentDownloadStatus.UPDATED,
            ):
                s_code, ent, p_code = res.task.metadata
                try:
                    parsed = parser.parse_pool_header_bytes(
                        res.document.body,
                        season_code=s_code,
                        entity_code=ent,
                        pool_code=p_code,
                    )
                    if parsed is not None:
                        headers[(s_code, ent, p_code)] = parsed
                except Exception as exc:
                    logger.warning("Failed to parse pool FDME header %s: %s", res.task.key_id, exc)
            elif res.error_message:
                logger.warning("Failed to fetch pool FDME %s: %s", res.task.key_id, res.error_message)
            if on_progress is not None:
                on_progress(res)

        summary = await active_downloader.download(
            resolved_tasks,
            validator=_validate_pool_fdme_pdf,
            on_document=handle_document,
            on_telemetry=on_telemetry,
            retain_documents=False,
        )
        self.last_summary = summary
        return headers

    def get_pool_headers(
        self,
        competitions: Sequence[CompetitionRecord],
        matches: Sequence[MatchRecord] = (),
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
        tasks: list[DocumentTask] | None = None,
    ) -> dict[tuple[str, str, str], PoolHeaderRecord]:
        """Synchronous wrapper around ``get_pool_headers_async``."""
        return run_async(
            self.get_pool_headers_async(
                competitions,
                matches,
                engine_name=engine_name,
                concurrency_mode=concurrency_mode,
                concurrency=concurrency,
                force=force,
                on_progress=on_progress,
                on_telemetry=on_telemetry,
                downloader=downloader,
                tasks=tasks,
            )
        )
