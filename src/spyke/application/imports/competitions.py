from __future__ import annotations

import logging
from collections.abc import Callable

from spyke.application.imports.base import BaseImporter, ImportSummary, run_async
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.database.models.models import CompetitionModel
from spyke.infrastructure.ffvb.bulk_calendar import get_current_season_code
from spyke.infrastructure.ffvb.bulk_documents import (
    BulkDocumentDownloader,
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
    validate_non_empty_html,
)
from spyke.infrastructure.ffvb.dto import CompetitionRecord, EntityRecord
from spyke.infrastructure.ffvb.parsers.competitions import CompetitionParser
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot

logger = logging.getLogger(__name__)


class CompetitionImporter(
    BaseImporter[CompetitionRecord, CompetitionModel],
):
    last_summary: DocumentBatchSummary | None = None

    async def get_competitions_async(
        self,
        entities: list[EntityRecord],
        seasons: list[Season],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
    ) -> list[CompetitionRecord]:
        """Fetch and parse FFVB competitions concurrently across entities and seasons."""
        if not entities or not seasons:
            self.last_summary = None
            return []

        current_season = get_current_season_code()
        tasks: list[DocumentTask] = []
        for season in seasons:
            is_immutable = season.code != current_season
            for entity in entities:
                tasks.append(
                    DocumentTask(
                        key_id=f"{season.code}:{entity.code_ffvb}",
                        category=RawDataCategory.COMPETITIONS,
                        archive_params={"season": season.code, "entity_code": entity.code_ffvb},
                        endpoint=self.client.endpoints.competitions,
                        method="GET",
                        query_params={"saison": season.code, "codent": entity.code_ffvb},
                        is_immutable=is_immutable,
                        fallback_content_type="text/html",
                        metadata=(entity.code_ffvb, season),
                    )
                )

        active_downloader = downloader or self.client.create_document_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency,
            force=force,
        )
        parser = CompetitionParser()
        competitions: list[CompetitionRecord] = []

        def handle_document(res: DocumentDownloadResult) -> None:
            if res.document is not None and res.status in (
                DocumentDownloadStatus.CACHED,
                DocumentDownloadStatus.SKIPPED_IMMUTABLE,
                DocumentDownloadStatus.UNCHANGED,
                DocumentDownloadStatus.UPDATED,
            ):
                entity_code, season_obj = res.task.metadata
                try:
                    competitions.extend(parser.parse(res.document, entity_code, season_obj))
                except Exception as exc:
                    logger.warning(
                        "Failed to parse competitions for %s (%s): %s",
                        entity_code,
                        season_obj.code,
                        exc,
                    )
            elif res.error_message:
                logger.warning("Failed to fetch competitions %s: %s", res.task.key_id, res.error_message)
            if on_progress is not None:
                on_progress(res)

        summary = await active_downloader.download(
            tasks,
            validator=validate_non_empty_html,
            on_document=handle_document,
            on_telemetry=on_telemetry,
            retain_documents=False,
        )
        self.last_summary = summary
        return competitions

    def get_competitions(
        self,
        entities: list[EntityRecord],
        seasons: list[Season],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
    ) -> list[CompetitionRecord]:
        """Synchronous wrapper around ``get_competitions_async``."""
        return run_async(
            self.get_competitions_async(
                entities,
                seasons,
                engine_name=engine_name,
                concurrency_mode=concurrency_mode,
                concurrency=concurrency,
                force=force,
                on_progress=on_progress,
                on_telemetry=on_telemetry,
                downloader=downloader,
            )
        )

    def import_records(self, records: list[CompetitionRecord]) -> ImportSummary:
        created = updated = 0
        for record in records:
            model, was_created = self.find_or_create(record)
            if was_created:
                created += 1
            else:
                self._update(model, record)
                updated += 1
        return ImportSummary(len(records), created, updated)

    def find_or_create(self, record: CompetitionRecord) -> tuple[CompetitionModel, bool]:
        model = self.session.scalar(
            select(CompetitionModel).where(
                CompetitionModel.name == record.name,
                CompetitionModel.entity_code == record.entity_code,
                CompetitionModel.season_start == record.season_start,
            )
        )
        if model is not None:
            return model, False

        model = CompetitionModel(
            name=record.name,
            entity_code=record.entity_code,
            season_start=record.season_start,
        )
        self.session.add(model)
        self.session.commit()
        return model, True
