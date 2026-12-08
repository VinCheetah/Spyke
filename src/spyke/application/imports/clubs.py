from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select

from spyke.application.cleaning import (
    clean_club_code,
    clean_colors,
    clean_email,
    clean_person_name,
    clean_phones,
    clean_text,
    clean_website,
    parse_french_address,
)
from spyke.application.imports.address_store import find_or_create_address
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
        self.session.flush()
        return ImportSummary(len(records), created, updated)

    def find_or_create(self, record: ClubRecord) -> tuple[ClubModel, bool]:
        code = self._club_code(record.code_ffvb)
        model = self.session.scalar(select(ClubModel).where(ClubModel.code_ffvb == code))
        if model is not None:
            return model, False

        dept_hint = code[1:3] if code.startswith("0") else code[:2]
        parsed_addr = parse_french_address(record.headquarters_address, department_hint=dept_hint)
        addr_id: int | None = None
        if parsed_addr is not None:
            addr_id = find_or_create_address(self.session, parsed_addr).id

        phones = clean_phones(record.phone_numbers)
        model = ClubModel(
            code_ffvb=code,
            name=clean_text(record.name) or f"CLUB {code}",
            city=parsed_addr.city if parsed_addr else None,
            department=(parsed_addr.department if parsed_addr else None) or code[1:3],
            league_id=self._entity_id_by_num(record.league_code),
            committee_id=self._entity_id_by_num(record.committee_code),
            address_id=addr_id,
            email=clean_email(record.email),
            website=clean_website(record.website),
            phone=phones[0] if phones else None,
            phones=phones,
            correspondent=clean_person_name(record.correspondant),
            colors=clean_colors(record.colors),
        )
        self.session.add(model)
        self.session.flush()
        return model, True

    def _update(self, model: ClubModel, record: ClubRecord) -> None:
        dept_hint = model.code_ffvb[1:3] if model.code_ffvb.startswith("0") else model.code_ffvb[:2]
        parsed_addr = parse_french_address(record.headquarters_address, department_hint=dept_hint)
        phones = clean_phones(record.phone_numbers)
        model.name = clean_text(record.name) or model.name
        if parsed_addr is not None:
            model.city = parsed_addr.city or model.city
            model.department = parsed_addr.department or model.department
        model.league_id = self._entity_id_by_num(record.league_code) or model.league_id
        model.committee_id = self._entity_id_by_num(record.committee_code) or model.committee_id
        model.email = clean_email(record.email) or model.email
        model.website = clean_website(record.website) or model.website
        if phones:
            model.phone = phones[0]
            model.phones = phones
        model.correspondent = clean_person_name(record.correspondant) or model.correspondent
        if cols := clean_colors(record.colors):
            model.colors = cols

    def _entity_id_by_num(self, num_ffvb: str | None) -> int | None:
        if not num_ffvb:
            return None
        return self.session.scalar(select(EntityModel.id).where(EntityModel.num_ffvb == num_ffvb))

    @staticmethod
    def _club_code(code: str) -> str:
        cleaned = clean_club_code(code)
        if cleaned is None:
            raise ValueError(f"Invalid FFVB club number: {code!r}")
        return cleaned
