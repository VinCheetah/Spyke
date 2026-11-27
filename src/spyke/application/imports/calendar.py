from __future__ import annotations

import logging
from collections.abc import Callable

from spyke.application.imports.base import BaseImporter, run_async
from spyke.domain.entities.organisation import Season
from spyke.infrastructure.database.models.models import MatchModel
from spyke.infrastructure.ffvb.bulk_calendar import (
    BulkCalendarDownloader,
    CalendarDownloadResult,
    CalendarDownloadStatus,
)
from spyke.infrastructure.ffvb.dto import EntityRecord, MatchRecord
from spyke.infrastructure.ffvb.parsers.calendar import CalendarParser

logger = logging.getLogger(__name__)


class CalendarImporter(BaseImporter[MatchRecord, MatchModel]):
    """Import FFVB match calendars concurrently with two-tier SJF scheduling."""

    last_results: list[CalendarDownloadResult]

    async def get_matches_async(
        self,
        entities: list[EntityRecord],
        seasons: list[Season],
        *,
        engine_name: str | None = None,
        concurrency: int | None = None,
        heavy_concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[CalendarDownloadResult], None] | None = None,
        downloader: BulkCalendarDownloader | None = None,
    ) -> list[MatchRecord]:
        """Fetch and parse FFVB calendar exports concurrently for all entities and seasons."""
        if not entities or not seasons:
            self.last_results = []
            return []

        active_downloader = downloader or self.client.create_calendar_downloader(
            engine_name=engine_name,
            concurrency=concurrency,
            heavy_concurrency=heavy_concurrency,
            force=force,
        )
        entity_specs = [(entity.code_ffvb, entity.entity_type) for entity in entities]
        season_by_code = {season.code: season for season in seasons}

        results = await active_downloader.download(
            entity_specs,
            list(season_by_code.keys()),
            on_task_done=on_progress,
        )
        self.last_results = results

        parser = CalendarParser()
        matches: list[MatchRecord] = []
        for res in results:
            if res.status == CalendarDownloadStatus.ERROR:
                logger.error(
                    "Erreur lors du téléchargement du calendrier %s (%s): %s",
                    res.entity_code,
                    res.season,
                    res.error_message,
                )
                continue
            if res.document is None or res.status == CalendarDownloadStatus.EMPTY:
                continue
            season_obj = season_by_code[res.season]
            matches.extend(parser.parse(res.document, res.entity_code, season_obj))
        return matches

    def get_matches(
        self,
        entities: list[EntityRecord],
        seasons: list[Season],
        *,
        engine_name: str | None = None,
        concurrency: int | None = None,
        heavy_concurrency: int | None = None,
        force: bool = False,
        on_progress: Callable[[CalendarDownloadResult], None] | None = None,
        downloader: BulkCalendarDownloader | None = None,
    ) -> list[MatchRecord]:
        """Synchronous wrapper around ``get_matches_async``."""
        return run_async(
            self.get_matches_async(
                entities,
                seasons,
                engine_name=engine_name,
                concurrency=concurrency,
                heavy_concurrency=heavy_concurrency,
                force=force,
                on_progress=on_progress,
                downloader=downloader,
            )
        )
