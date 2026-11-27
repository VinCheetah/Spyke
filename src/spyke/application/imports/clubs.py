from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select

from spyke.application.imports.base import BaseImporter, ImportSummary, run_async
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.database.models.models import ClubModel, EntityModel
from spyke.infrastructure.ffvb.bulk_documents import (
    BulkDocumentDownloader,
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
    validate_non_empty_html,
)
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import ClubRecord, EntityRecord
from spyke.infrastructure.ffvb.parsers.clubs import ClubParser
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot

logger = logging.getLogger(__name__)


class ClubsImporter(BaseImporter[ClubRecord, ClubModel]):
    """Retrieve and persist clubs from the FFVB directory."""

    last_summary: DocumentBatchSummary | None = None

    @staticmethod
    def build_tasks(
        entities: list[EntityRecord],
        client: FfvbClient,
        *,
        limit: int | None = None,
    ) -> list[DocumentTask]:
        """Build deduplicated club acquisition tasks from enriched entities."""
        clubs_code = sorted(
            {code for entity in entities if entity.clubs_code is not None for code in entity.clubs_code}
        )
        if limit is not None and limit > 0:
            clubs_code = clubs_code[:limit]

        tasks: list[DocumentTask] = []
        base_params = client.endpoints.entities_directory_params
        for code in clubs_code:
            form_data = base_params.copy()
            form_data["id_club"] = code
            tasks.append(
                DocumentTask(
                    key_id=code,
                    category=RawDataCategory.CLUBS,
                    archive_params={"id_club": code},
                    endpoint=client.endpoints.clubs,
                    method="POST",
                    form_data=form_data,
                    fallback_content_type="text/html",
                )
            )
        return tasks

    async def get_clubs_async(
        self,
        ffvb_client: FfvbClient | None,
        entities: list[EntityRecord],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        limit: int | None = None,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
    ) -> list[ClubRecord]:
        """Fetch and parse club pages concurrently."""
        active_client = ffvb_client or self.client
        tasks = self.build_tasks(entities, active_client, limit=limit)
        if not tasks:
            self.last_summary = None
            return []

        active_downloader = downloader or active_client.create_document_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency,
            force=force,
        )
        parser = ClubParser()
        clubs: list[ClubRecord] = []

        def handle_document(res: DocumentDownloadResult) -> None:
            if res.document is not None and res.status in (
                DocumentDownloadStatus.CACHED,
                DocumentDownloadStatus.SKIPPED_IMMUTABLE,
                DocumentDownloadStatus.UNCHANGED,
                DocumentDownloadStatus.UPDATED,
            ):
                try:
                    clubs.append(parser.parse_single(res.document))
                except Exception as exc:
                    logger.warning("Failed to parse club %s: %s", res.task.key_id, exc)
            elif res.error_message:
                logger.warning("Failed to fetch club %s: %s", res.task.key_id, res.error_message)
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
        return clubs

    def get_clubs(
        self,
        ffvb_client: FfvbClient | None,
        entities: list[EntityRecord],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        limit: int | None = None,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
    ) -> list[ClubRecord]:
        """Synchronous wrapper around ``get_clubs_async``."""
        return run_async(
            self.get_clubs_async(
                ffvb_client,
                entities,
                engine_name=engine_name,
                concurrency_mode=concurrency_mode,
                concurrency=concurrency,
                force=force,
                limit=limit,
                on_progress=on_progress,
                on_telemetry=on_telemetry,
                downloader=downloader,
            )
        )

    def import_records(self, records: list[ClubRecord]) -> ImportSummary:
        created = updated = 0
        for record in records:
            model, was_created = self.find_or_create(record)
            if was_created:
                created += 1
            else:
                self._update(model, record)
                updated += 1
        return ImportSummary(len(records), created, updated)

    def find_or_create(self, record: ClubRecord) -> tuple[ClubModel, bool]:
        code = self._club_code(record.code_ffvb)
        model = self.session.scalar(select(ClubModel).where(ClubModel.code_ffvb == code))
        if model is not None:
            return model, False

        model = ClubModel(
            code_ffvb=code,
            name=record.name,
            city=record.city,
            department=record.department,
            entity_id=self._entity_id(record.entity_code_ffvb),
            email=record.email,
            website=record.website,
            phone_number=record.phone_number,
            headquarters_address=record.headquarters_address,
            colors=record.colors or [],
        )
        self.session.add(model)
        self.session.flush()
        return model, True

    def _update(self, model: ClubModel, record: ClubRecord) -> None:
        model.name = record.name
        model.city = record.city
        model.department = record.department
        model.entity_id = self._entity_id(record.entity_code_ffvb)
        model.email = record.email
        model.website = record.website
        model.phone_number = record.phone_number
        model.headquarters_address = record.headquarters_address
        if record.colors is not None:
            model.colors = record.colors

    def _entity_id(self, code: str | None) -> int | None:
        if code is None:
            return None
        return self.session.scalar(select(EntityModel.id).where(EntityModel.code_ffvb == code))

    @staticmethod
    def _club_code(code: str) -> int:
        if len(code) != 7 or not code.isdigit():
            raise ValueError(f"Invalid FFVB club number: {code!r}")
        return int(code)
