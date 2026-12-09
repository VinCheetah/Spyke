from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select

from spyke.application.cleaning import clean_club_code, clean_text, normalize_key
from spyke.application.imports.base import BaseImporter, ImportSummary, run_async
from spyke.config import settings
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.database.models.models import ClubModel, TeamModel
from spyke.infrastructure.ffvb.bulk_calendar import get_current_season_code
from spyke.infrastructure.ffvb.bulk_documents import (
    BulkDocumentDownloader,
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
)
from spyke.infrastructure.ffvb.dto import CompetitionRecord, EntityRecord, TeamRecord
from spyke.infrastructure.ffvb.parsers.adressier import AdressierParser
from spyke.infrastructure.ffvb.validators import is_html_error_response
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot

logger = logging.getLogger(__name__)


def _validate_addressier_csv(data: bytes) -> str | None:
    if is_html_error_response(data):
        return "Server returned HTML error instead of addressier CSV"
    return None


class AdressierImporter(BaseImporter[TeamRecord, TeamModel]):
    last_summary: DocumentBatchSummary | None = None

    @staticmethod
    def build_tasks(
        entities: list[EntityRecord],
        competitions: list[CompetitionRecord],
        seasons: list[Season],
        *,
        endpoint: str,
        timeout: float,
    ) -> list[DocumentTask]:
        """Build deduplicated addressier tasks across entities and seasons."""
        current_season = get_current_season_code()
        pools_by_key: dict[tuple[str, int], list[str]] = {}
        for comp in competitions:
            key = (comp.entity_code, comp.season_start)
            pools_by_key.setdefault(key, []).extend(pool.code for pool in comp.pools if pool.code is not None)

        tasks: list[DocumentTask] = []
        for season in seasons:
            is_immutable = season.code != current_season
            for entity in entities:
                pool_codes = pools_by_key.get((entity.code_ffvb, season.start_year), [])
                if not pool_codes:
                    if not any(
                        c.entity_code == entity.code_ffvb and c.season_start == season.start_year for c in competitions
                    ):
                        logger.warning(
                            "No competition found for entity %s and season %s. Skipping.",
                            entity.code_ffvb,
                            season.start_year,
                        )
                    else:
                        logger.warning(
                            "No pool codes found for entity %s and season %s. Skipping.",
                            entity.code_ffvb,
                            season.start_year,
                        )
                    continue

                tasks.append(
                    DocumentTask(
                        key_id=f"{season.code}:{entity.code_ffvb}",
                        category=RawDataCategory.ADDRESSIER,
                        archive_params={"season": season.code, "entity_code": entity.code_ffvb},
                        endpoint=endpoint,
                        method="POST",
                        form_data={
                            "wss_get_saison": season.code,
                            "codent": entity.code_ffvb,
                            "typ_edition": "E",
                            "adr_poule[]": pool_codes,
                        },
                        is_immutable=is_immutable,
                        timeout=timeout,
                        fallback_content_type="text/csv",
                    )
                )
        return tasks

    async def get_adressiers_async(
        self,
        entities: list[EntityRecord],
        competitions: list[CompetitionRecord],
        seasons: list[Season],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
        tasks: list[DocumentTask] | None = None,
    ) -> list[TeamRecord]:
        """Fetch and parse FFVB addressiers concurrently across entities and seasons."""
        resolved_tasks = (
            tasks
            if tasks is not None
            else self.build_tasks(
                entities,
                competitions,
                seasons,
                endpoint=self.client.endpoints.clubs_adressier,
                timeout=settings.ffvb_export_timeout,
            )
        )
        if not resolved_tasks:
            self.last_summary = None
            return []

        active_downloader = downloader or self.client.create_document_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency if concurrency is not None else settings.ffvb_addressier_concurrency,
            timeout=settings.ffvb_export_timeout,
            force=force,
        )
        parser = AdressierParser()
        adressiers: list[TeamRecord] = []

        def handle_document(res: DocumentDownloadResult) -> None:
            if res.document is not None and res.status in (
                DocumentDownloadStatus.CACHED,
                DocumentDownloadStatus.SKIPPED_IMMUTABLE,
                DocumentDownloadStatus.UNCHANGED,
                DocumentDownloadStatus.UPDATED,
            ):
                try:
                    adressiers.extend(parser.parse(res.document))
                except Exception as exc:
                    logger.warning("Failed to parse addressier %s: %s", res.task.key_id, exc)
            elif res.error_message:
                logger.warning("Failed to fetch addressier %s: %s", res.task.key_id, res.error_message)
            if on_progress is not None:
                on_progress(res)

        summary = await active_downloader.download(
            resolved_tasks,
            validator=_validate_addressier_csv,
            on_document=handle_document,
            on_telemetry=on_telemetry,
            retain_documents=False,
        )
        self.last_summary = summary
        return adressiers

    def get_adressiers(
        self,
        entities: list[EntityRecord],
        competitions: list[CompetitionRecord],
        seasons: list[Season],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
        tasks: list[DocumentTask] | None = None,
    ) -> list[TeamRecord]:
        """Synchronous wrapper around ``get_adressiers_async``."""
        return run_async(
            self.get_adressiers_async(
                entities,
                competitions,
                seasons,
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

    def import_records(self, records: list[TeamRecord]) -> ImportSummary:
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

    def _update(self, model: TeamModel, record: TeamRecord) -> None:
        if name := clean_text(record.name):
            model.name = name
            model.normalized_name = normalize_key(name)

    def find_or_create(self, record: TeamRecord) -> tuple[TeamModel, bool]:
        cc = clean_club_code(record.club_code)
        club_id = self.session.scalar(select(ClubModel.id).where(ClubModel.code_ffvb == cc)) if cc else None
        name = clean_text(record.name) or "Unknown"
        norm = normalize_key(name)
        model = self.session.scalar(
            select(TeamModel).where(
                TeamModel.club_id == club_id,
                TeamModel.normalized_name == norm,
            )
        )
        if model is not None:
            return model, False

        model = TeamModel(
            club_id=club_id,
            name=name,
            normalized_name=norm,
        )
        self.session.add(model)
        self.session.flush()
        return model, True
