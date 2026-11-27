from __future__ import annotations

from contextlib import nullcontext
from io import StringIO

import pytest
from rich.console import Console

from spyke.cli.commands import import_cmd
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode, Echelon
from spyke.infrastructure.ffvb.bulk_calendar import CalendarDownloadResult, CalendarDownloadStatus
from spyke.infrastructure.ffvb.bulk_fdme import (
    FdmeBatchSummary,
    FdmeDownloadResult,
    FdmeDownloadStatus,
    FdmeTask,
)
from spyke.infrastructure.ffvb.dto import ClubRecord, CompetitionRecord, EntityRecord, MatchRecord, TeamRecord


def test_import_data_propagates_archive_mode_and_options(monkeypatch: pytest.MonkeyPatch) -> None:
    output = StringIO()
    monkeypatch.setattr(import_cmd, "console", Console(file=output, width=120))

    captured: dict[str, object] = {}

    class DummyClient:
        def __init__(self, *, archive_mode: ArchiveMode = ArchiveMode.USE) -> None:
            captured["archive_mode"] = archive_mode

        def __enter__(self) -> DummyClient:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class DummyEntitiesImporter:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def get_filtered_entities(self, *_args: object) -> list[EntityRecord]:
            return [EntityRecord(code_ffvb="LIRA", name="LIRA", entity_type=Echelon.REGIONAL)]

        def enrich_entities_codes(self, *_args: object) -> None:
            pass

        def enrich_entities(self, *_args: object) -> None:
            pass

    class DummyClubsImporter:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def get_clubs(self, *_args: object) -> list[ClubRecord]:
            return []

    class DummyCompetitionImporter:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def get_competitions(self, *_args: object) -> list[CompetitionRecord]:
            return []

    class DummyCalendarImporter:
        def __init__(self, **_kwargs: object) -> None:
            self.last_results: list[CalendarDownloadResult] = []

        def get_matches(
            self,
            entities: list[EntityRecord],
            seasons: list[Season],
            **kwargs: object,
        ) -> list[MatchRecord]:
            captured["calendar_kwargs"] = kwargs
            res = CalendarDownloadResult(
                entity_code="LIRA",
                season=seasons[0].code,
                status=CalendarDownloadStatus.UPDATED,
            )
            self.last_results = [res]
            on_progress = kwargs.get("on_progress")
            if callable(on_progress):
                on_progress(res)
            return [
                MatchRecord(
                    code="CMRA001",
                    entity="LIRA",
                    season=seasons[0],
                    a_team="A",
                    b_team="B",
                    a_club_code="0000001",
                    b_club_code="0000002",
                )
            ]

    class DummyAdressierImporter:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def get_adressiers(self, *_args: object) -> list[TeamRecord]:
            return []

    class DummyFdmeImporter:
        def __init__(self, **_kwargs: object) -> None:
            pass

        @staticmethod
        def build_tasks(matches: list[MatchRecord], *, limit: int | None = None) -> list[FdmeTask]:
            items = matches[:limit] if limit else matches
            return [FdmeTask(m.season.code, m.entity, m.code, m.code[:3]) for m in items]

        def download_fdmes(self, matches: list[MatchRecord], **kwargs: object) -> FdmeBatchSummary:
            captured["fdme_kwargs"] = kwargs
            task = FdmeTask("2025/2026", "LIRA", "CMRA001", "CMR")
            res = FdmeDownloadResult(task=task, status=FdmeDownloadStatus.DOWNLOADED, size=1024)
            on_progress = kwargs.get("on_progress")
            if callable(on_progress):
                on_progress(res)
            return FdmeBatchSummary.from_results(
                [res],
                wall_time=0.1,
                concurrency_stats={"mode": "aimd", "min_observed": 4, "mean_concurrency": 8, "max_observed": 12},
            )

    import spyke.infrastructure.database.session as db_session
    import spyke.infrastructure.ffvb.client as ffvb_client_mod

    monkeypatch.setattr(db_session, "DatabaseSession", lambda: nullcontext(object()))
    monkeypatch.setattr(ffvb_client_mod, "FfvbClient", DummyClient)
    monkeypatch.setattr(import_cmd, "EntitiesImporter", DummyEntitiesImporter)
    monkeypatch.setattr(import_cmd, "ClubsImporter", DummyClubsImporter)
    monkeypatch.setattr(import_cmd, "CompetitionImporter", DummyCompetitionImporter)
    monkeypatch.setattr(import_cmd, "CalendarImporter", DummyCalendarImporter)
    monkeypatch.setattr(import_cmd, "AdressierImporter", DummyAdressierImporter)
    monkeypatch.setattr(import_cmd, "FdmeImporter", DummyFdmeImporter)

    import_cmd.import_data(
        entities=["LIRA"],
        seasons=["25/26"],
        archive_mode=ArchiveMode.REFRESH,
        engine="httpx",
        concurrency=8,
        heavy_concurrency=1,
        limit=5,
    )

    assert captured["archive_mode"] == ArchiveMode.REFRESH
    cal_kwargs = captured["calendar_kwargs"]
    assert isinstance(cal_kwargs, dict)
    assert cal_kwargs["engine_name"] == "httpx"
    assert cal_kwargs["heavy_concurrency"] == 1

    fdme_kwargs = captured["fdme_kwargs"]
    assert isinstance(fdme_kwargs, dict)
    assert fdme_kwargs["engine_name"] == "httpx"
    assert fdme_kwargs["concurrency"] == 8
    assert fdme_kwargs["limit"] == 5

    rendered = output.getvalue()
    assert "Bilan de l'importation" in rendered
    assert "Bilan Téléchargement FDME" in rendered
