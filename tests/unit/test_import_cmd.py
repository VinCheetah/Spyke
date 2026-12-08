from __future__ import annotations

from contextlib import nullcontext
from io import StringIO

import pytest
from rich.console import Console

from spyke.cli.commands import import_cmd
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode, Echelon
from spyke.infrastructure.ffvb.bulk_calendar import CalendarDownloadResult, CalendarDownloadStatus
from spyke.infrastructure.ffvb.bulk_documents import (
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
)
from spyke.infrastructure.ffvb.bulk_fdme import (
    FdmeBatchSummary,
    FdmeDownloadResult,
    FdmeDownloadStatus,
    FdmeTask,
)
from spyke.infrastructure.ffvb.dto import ClubRecord, CompetitionRecord, EntityRecord, MatchRecord, TeamRecord
from spyke.infrastructure.sources.concurrency import ConcurrencySnapshot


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

        def enrich_entities(self, *_args: object, **kwargs: object) -> None:
            captured["entities_kwargs"] = kwargs

    class DummyClubsImporter:
        def __init__(self, **_kwargs: object) -> None:
            self.last_summary: DocumentBatchSummary | None = None

        def get_clubs(self, *_args: object, **kwargs: object) -> list[ClubRecord]:
            captured["clubs_kwargs"] = kwargs
            return []

    class DummyCompetitionImporter:
        def __init__(self, **_kwargs: object) -> None:
            self.last_summary: DocumentBatchSummary | None = None

        def get_competitions(self, *_args: object, **kwargs: object) -> list[CompetitionRecord]:
            captured["competitions_kwargs"] = kwargs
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
            self.last_summary: DocumentBatchSummary | None = None

        def get_adressiers(self, *_args: object, **kwargs: object) -> list[TeamRecord]:
            captured["adressier_kwargs"] = kwargs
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

    clubs_kwargs = captured["clubs_kwargs"]
    assert isinstance(clubs_kwargs, dict)
    assert clubs_kwargs["engine_name"] == "httpx"
    assert clubs_kwargs["concurrency"] == 8

    assert "entities_kwargs" in captured
    assert "competitions_kwargs" in captured
    assert "adressier_kwargs" in captured

    rendered = output.getvalue()
    assert "FFVB" not in rendered
    assert "Bilan de l'importation" in rendered
    assert "Bilan Téléchargement FDME" in rendered
    assert "Calendriers CSV" in rendered


def test_live_stage_tracker_tracks_counters_and_telemetry() -> None:
    from spyke.domain.enums import RawDataCategory

    output = StringIO()
    con = Console(file=output, width=120)
    with import_cmd.make_progress(con) as progress:
        task_id = progress.add_task("[cyan]Clubs[/cyan]", total=3, detail="")
        tracker = import_cmd.LiveStageTracker(progress=progress, task_id=task_id, total=3)
        task = DocumentTask(
            key_id="0690001",
            category=RawDataCategory.CLUBS,
            archive_params={"id_club": "0690001"},
            endpoint="/adressier/rech_aff_club.php",
        )
        tracker.on_document(DocumentDownloadResult(task=task, status=DocumentDownloadStatus.UPDATED))
        tracker.on_document(DocumentDownloadResult(task=task, status=DocumentDownloadStatus.CACHED))
        tracker.on_document(DocumentDownloadResult(task=task, status=DocumentDownloadStatus.ERROR))
        tracker.on_telemetry(
            ConcurrencySnapshot(
                timestamp=1.0,
                elapsed_seconds=1.0,
                current_concurrency=12,
                active_requests=4,
                queued_requests=2,
                completed_requests=3,
                download_rate_per_sec=25.0,
                recent_p50_latency=0.2,
                recent_p95_latency=0.4,
                error_count=1,
            )
        )

        rich_task = progress.tasks[0]
        live_detail = str(rich_task.fields["detail"])
        assert "C=12" in live_detail
        assert "P50=200ms" in live_detail
        assert "maj:1" in live_detail
        assert "cache:1" in live_detail
        assert "err:1" in live_detail

        tracker.finish("Clubs", "[bold]2[/bold] clubs")

        assert rich_task.completed == 3
        assert rich_task.finished is True
        finished_detail = str(rich_task.fields["detail"])
        assert "C=12" not in finished_detail
        assert "P50=200ms" not in finished_detail
        assert "25.0/s" not in finished_detail
        assert "2[/bold] clubs" in finished_detail
        assert "maj:1" in finished_detail
        assert "cache:1" in finished_detail
        assert "err:1" in finished_detail

        from rich.progress import ProgressColumn
        from rich.text import Text

        rate_col = progress.columns[5]
        rem_col = progress.columns[7]
        assert isinstance(rate_col, ProgressColumn)
        assert isinstance(rem_col, ProgressColumn)
        rate_text = rate_col.render(rich_task)
        rem_text = rem_col.render(rich_task)
        assert isinstance(rate_text, Text) and rate_text.plain == ""
        assert isinstance(rem_text, Text) and rem_text.plain == ""
