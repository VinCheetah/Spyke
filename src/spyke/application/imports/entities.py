from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select

from spyke.application.cleaning import (
    clean_email,
    clean_person_name,
    clean_phones,
    clean_text,
    clean_website,
    parse_french_address,
)
from spyke.application.imports.address_store import find_or_create_address
from spyke.application.imports.base import BaseImporter, ImportSummary, run_async
from spyke.domain.enums import Echelon, RawDataCategory
from spyke.domain.rules.categorisation import get_echelon_from_code_ffvb
from spyke.infrastructure.database.models.models import EntityModel
from spyke.infrastructure.ffvb.bulk_documents import (
    BulkDocumentDownloader,
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
    validate_non_empty_html,
)
from spyke.infrastructure.ffvb.dto import EntityRecord
from spyke.infrastructure.ffvb.parsers.entities import (
    EntityDirectoryCodeParser,
    EntityDirectoryParser,
    EntityParser,
)
from spyke.infrastructure.sources.concurrency import ConcurrencyMode, ConcurrencySnapshot

logger = logging.getLogger(__name__)


class EntitiesImporter(BaseImporter[EntityRecord, EntityModel]):
    last_summary: DocumentBatchSummary | None = None

    def enrich_entities_codes(self, entities: list[EntityRecord]) -> None:
        """Enrich a list of entities with additional details from the FFVB directory."""
        parser = EntityDirectoryCodeParser()
        document = self.client.fetch_entities_directory()
        parser.enrich(entities, document)

    async def enrich_entities_async(
        self,
        entities: list[EntityRecord],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
    ) -> DocumentBatchSummary | None:
        """Concurrently fetch and enrich entity directory pages."""
        tasks: list[DocumentTask] = []
        entities_by_key: dict[str, EntityRecord] = {}

        for entity in entities:
            if entity.entity_type not in (Echelon.REGIONAL, Echelon.DEPARTEMENTAL):
                continue
            if entity.num_ffvb is None:
                logger.warning(
                    "Entity %s (%s) does not have a num_ffvb for enrichment.",
                    entity.name,
                    entity.code_ffvb,
                )
                continue

            form_data = self.client.endpoints.entities_directory_params.copy()
            is_committee_in_dir = (
                entity.entity_type == Echelon.DEPARTEMENTAL
                or entity.num_ffvb in {"020", "999"}
                or entity.num_ffvb.startswith(("97", "98"))
            )
            dir_type = Echelon.DEPARTEMENTAL if is_committee_in_dir else Echelon.REGIONAL
            if is_committee_in_dir:
                form_data["ws_new_comit"] = entity.num_ffvb
            else:
                form_data["ws_new_ligue"] = entity.num_ffvb

            archive_params = {"entity_type": dir_type, "entity_code": entity.num_ffvb}
            key_id = f"{dir_type.value}:{entity.num_ffvb}"
            entities_by_key[key_id] = entity
            tasks.append(
                DocumentTask(
                    key_id=key_id,
                    category=RawDataCategory.ENTITY,
                    archive_params=archive_params,
                    endpoint=self.client.endpoints.clubs,
                    method="POST",
                    form_data=form_data,
                    fallback_content_type="text/html",
                    metadata=entity,
                )
            )

        if not tasks:
            self.last_summary = None
            return None

        active_downloader = downloader or self.client.create_document_downloader(
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            max_concurrency=concurrency,
            force=force,
        )
        parser = EntityDirectoryParser()

        def handle_document(res: DocumentDownloadResult) -> None:
            if res.document is not None and res.status in (
                DocumentDownloadStatus.CACHED,
                DocumentDownloadStatus.SKIPPED_IMMUTABLE,
                DocumentDownloadStatus.UNCHANGED,
                DocumentDownloadStatus.UPDATED,
            ):
                entity_obj: EntityRecord = res.task.metadata
                logger.debug("Enriching entity %s (%s).", entity_obj.name, entity_obj.code_ffvb)
                try:
                    parser.enrich_record(entity_obj, res.document)
                except Exception as exc:
                    logger.warning(
                        "Failed to parse directory for entity %s (%s): %s",
                        entity_obj.name,
                        entity_obj.code_ffvb,
                        exc,
                    )
            elif res.error_message:
                logger.warning("Failed to fetch directory for %s: %s", res.task.key_id, res.error_message)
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
        return summary

    def enrich_entities(
        self,
        entities: list[EntityRecord],
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[DocumentDownloadResult], None] | None = None,
        on_telemetry: Callable[[ConcurrencySnapshot], None] | None = None,
        downloader: BulkDocumentDownloader | None = None,
    ) -> None:
        """Enrich a list of entities with additional details from the FFVB directory."""
        run_async(
            self.enrich_entities_async(
                entities,
                engine_name=engine_name,
                concurrency_mode=concurrency_mode,
                concurrency=concurrency,
                force=force,
                on_progress=on_progress,
                on_telemetry=on_telemetry,
                downloader=downloader,
            )
        )

    def get_filtered_entities(
        self,
        selected_entities: list[str],
        all_entities: bool,
        entity_type: Echelon | None = None,
    ) -> list[EntityRecord]:
        """Retrieve a filtered list of entities from the database."""
        entities = self._get_entities()
        return self._filter_entities(entities, selected_entities, all_entities, entity_type)

    def import_records(self, records: list[EntityRecord]) -> ImportSummary:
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

    def _update(self, model: EntityModel, record: EntityRecord) -> None:
        model.name = clean_text(record.name) or record.code_ffvb
        model.code_ffvb = record.code_ffvb
        model.num_ffvb = record.num_ffvb or model.num_ffvb
        model.echelon = get_echelon_from_code_ffvb(record.code_ffvb)
        phones = clean_phones(record.phone_numbers)
        model.phone = phones[0] if phones else model.phone
        model.phones = phones or model.phones
        model.email = clean_email(record.email) or model.email
        model.website = clean_website(record.website) or model.website
        model.president = clean_person_name(record.president) or model.president

    def _get_entities(self) -> list[EntityRecord]:
        """Retrieve all entities from the database."""
        document = self.client.fetch_entities()
        parser = EntityParser()
        return parser.parse(document)

    def _filter_entities(
        self,
        entities: list[EntityRecord],
        selected_entities: list[str],
        all_entities: bool,
        entity_type: Echelon | None = None,
    ) -> list[EntityRecord]:
        """Retrieve a filtered list of entities from the database."""
        if entity_type is not None:
            entities = [entity for entity in entities if entity.entity_type == entity_type]
        if all_entities:
            return entities
        for entity_code in selected_entities:
            if not any(e.code_ffvb == entity_code for e in entities):
                raise ValueError(f"Entity code '{entity_code}' not found in the available entities.")
        return [entity for entity in entities if entity.code_ffvb in selected_entities]

    def find_or_create(self, record: EntityRecord) -> tuple[EntityModel, bool]:
        model: EntityModel | None = self.session.scalar(
            select(EntityModel).where(EntityModel.code_ffvb == record.code_ffvb)
        )
        if model is None:
            phones = clean_phones(record.phone_numbers)
            addr_id: int | None = None
            if parsed := parse_french_address(record.headquarters_address):
                addr_id = find_or_create_address(self.session, parsed).id
            model = EntityModel(
                code_ffvb=record.code_ffvb,
                num_ffvb=record.num_ffvb,
                name=clean_text(record.name) or record.code_ffvb,
                echelon=get_echelon_from_code_ffvb(record.code_ffvb),
                address_id=addr_id,
                email=clean_email(record.email),
                website=clean_website(record.website),
                phone=phones[0] if phones else None,
                phones=phones,
                president=clean_person_name(record.president),
            )
            self.session.add(model)
            self.session.flush()
            return model, True
        return model, False


if __name__ == "__main__":
    from spyke.infrastructure.database.session import DatabaseSession
    from spyke.infrastructure.ffvb.client import FfvbClient

    with DatabaseSession() as session, FfvbClient() as client:
        importer = EntitiesImporter(session, client)
        entities = importer.get_filtered_entities([], True)
        importer.enrich_entities_codes(entities)
        importer.enrich_entities(entities)
