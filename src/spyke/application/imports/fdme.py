from spyke.application.imports.base import BaseImporter
from spyke.domain.match import MatchModel
from spyke.infrastructure.ffvb.parsers.fdme.base import FdmeParser
from spyke.infrastructure.ffvb.dto import FdmeRecord, MatchRecord
from spyke.infrastructure.sources.http import HttpDocument


class FdmeImporter(BaseImporter[FdmeRecord, MatchModel]):
    def get_fdme(self, matches: list[MatchRecord]) -> list[FdmeRecord]:
        parser = FdmeParser()
        fdme_documents: list[HttpDocument] = []
        fdme_records: list[FdmeRecord] = []
        for match in matches:
            fdme_documents.append(
                self.client.fetch_fdme(
                    entity_code=match.entity, season=match.season, match_code=match.code, competition=match.code[:3]
                )
            )
        for document in fdme_documents:
            fdme_records.append(parser.parse_record(document))
            print("Finished")
            break
        return fdme_records
