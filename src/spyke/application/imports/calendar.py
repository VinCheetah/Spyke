import logging
from select import select

from spyke.application.imports.base import BaseImporter, ImportSummary
from spyke.domain.entities.organisation import Season
from spyke.infrastructure.database.models.models import CompetitionModel, MatchModel
from spyke.infrastructure.ffvb.dto import EntityRecord, MatchRecord
from spyke.infrastructure.ffvb.parsers.calendar import CalendarParser

logger = logging.getLogger(__name__)


class CalendarImporter(
    BaseImporter[MatchRecord, MatchModel]  # Assuming you have a MatchModel defined in your database models,
):
    def get_matches(self, entities: list[EntityRecord], seasons: list[Season]) -> list[MatchRecord]:
        """Get matches from the FFVB website."""
        calendarParser = CalendarParser()
        calendards: list[MatchRecord] = []
        for season in seasons:
            for entity in entities:
                document = self.client.fetch_calendar_export(entity_code=entity.code_ffvb, season=season)
                c = calendarParser.parse(document, entity.code_ffvb, season)
                calendards.extend(c)
        return calendards


