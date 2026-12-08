from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select

from spyke.application.cleaning import clean_text, normalize_key
from spyke.application.imports.base import BaseImporter, ImportSummary, run_async
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, RawDataCategory
from spyke.domain.rules.categorisation import get_echelon_from_code_ffvb
from spyke.infrastructure.database.models.models import CompetitionModel, EntityModel, SeasonModel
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
        self.session.flush()
        return ImportSummary(len(records), created, updated)

    def _update(self, model: CompetitionModel, record: CompetitionRecord) -> None:
        model.name = clean_text(record.name) or model.name
        model.normalized_name = normalize_key(model.name)

    def find_or_create(self, record: CompetitionRecord) -> tuple[CompetitionModel, bool]:
        season_obj = Season(record.season_start)
        season = self.session.scalar(select(SeasonModel).where(SeasonModel.start_year == record.season_start))
        if season is None:
            season = SeasonModel(
                start_year=season_obj.start_year,
                code=season_obj.code,
                start_date=season_obj.start_date,
                end_date=season_obj.end_date,
            )
            self.session.add(season)
            self.session.flush()

        ent_code = record.entity_code.strip().upper()
        organizer = self.session.scalar(select(EntityModel).where(EntityModel.code_ffvb == ent_code))
        if organizer is None:
            try:
                echelon = get_echelon_from_code_ffvb(ent_code)
            except ValueError:
                echelon = Echelon.NATIONAL
            organizer = EntityModel(code_ffvb=ent_code, name=ent_code, echelon=echelon)
            self.session.add(organizer)
            self.session.flush()

        name = clean_text(record.name) or "Unknown"
        norm = normalize_key(name)
        model = self.session.scalar(
            select(CompetitionModel).where(
                CompetitionModel.season_id == season.id,
                CompetitionModel.organizer_id == organizer.id,
                CompetitionModel.normalized_name == norm,
            )
        )
        if model is not None:
            return model, False

        model = CompetitionModel(
            season_id=season.id,
            organizer_id=organizer.id,
            name=name,
            normalized_name=norm,
            echelon=organizer.echelon,
        )
        self.session.add(model)
        self.session.flush()
        return model, True
