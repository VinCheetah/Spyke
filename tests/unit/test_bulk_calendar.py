from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from spyke.application.imports.calendar import CalendarImporter
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode, Echelon, RawDataCategory
from spyke.infrastructure.ffvb.bulk_calendar import (
    BulkCalendarDownloader,
    CalendarDownloadConfig,
    CalendarDownloadStatus,
)
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import EntityRecord
from spyke.infrastructure.sources.http import HttpDocument, SourceHttpClient
from spyke.infrastructure.storage.service import ArchiveService

CSV_HEADER = (
    "Entite;Jo;Match;Date;Heure;EQA_no;EQA_nom;EQB_no;EQB_nom;Set;Score;Total;Salle\n"
)


def _csv_payload(entity: str, match_code: str) -> bytes:
    row = (
        f"{entity};1;{match_code};2026-01-10;20:00;0750001;AS VILLE;"
        "0590002;VB PARIS;3/1;25-20,21-25,25-22,25-18;96-85;Central;\n"
    )
    return (CSV_HEADER + row + "X" * 300 + "\n").encode("latin-1")


def test_sjf_task_sorting_prioritizes_light_and_current_season(tmp_path: Path) -> None:
    with ArchiveService(tmp_path) as archive:
        config = CalendarDownloadConfig(current_season="2025/2026")
        downloader = BulkCalendarDownloader(config, archive)
        tasks = downloader.build_tasks(
            entities=[
                ("ABCCS", Echelon.NATIONAL),
                ("LIRA", Echelon.REGIONAL),
                ("LIOTHER", Echelon.REGIONAL),
                ("PTCA05", Echelon.DEPARTEMENTAL),
                ("ACJEUNES", Echelon.NATIONAL),
            ],
            seasons=["2024/2025", "2025/2026"],
        )

        # Current season first, sorted light -> heavy
        current_codes = [t.entity_code for t in tasks if t.season == "2025/2026"]
        assert current_codes == ["ACJEUNES", "PTCA05", "LIOTHER", "ABCCS", "LIRA"]
        assert tasks[0].season == "2025/2026"
        assert tasks[-1].season == "2024/2025"


def test_bulk_calendar_dual_regime_sha256_and_heavy_throttle(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    active_heavy = 0
    max_active_heavy = 0
    html_failures_left = 1

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active_heavy, max_active_heavy, html_failures_left
        codent = request.url.params["codent"]
        season = request.url.params["saison"]
        calls.append((season, codent))

        if codent in {"ABCCS", "LIIDF", "LIRA"}:
            active_heavy += 1
            max_active_heavy = max(max_active_heavy, active_heavy)
            await asyncio.sleep(0.02)
            active_heavy -= 1

        if codent == "PTCA05" and html_failures_left > 0:
            html_failures_left -= 1
            return httpx.Response(200, content=b"<html><body>Fatal error</body></html>", request=request)

        return httpx.Response(
            200,
            content=_csv_payload(codent, f"{codent[:3]}001"),
            headers={"content-type": "application/vnd.ms-excel"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    with ArchiveService(tmp_path) as archive:
        past_body = _csv_payload("LIRA", "LIR001")
        archive.save(
            document=HttpDocument(
                url="https://example.test/past",
                body=past_body,
                status_code=200,
                content_type="application/vnd.ms-excel",
                etag=None,
            ),
            category=RawDataCategory.CALENDAR,
            params={"season": "2024/2025", "entity_code": "LIRA"},
        )

        config = CalendarDownloadConfig(
            base_url="https://www.ffvbbeach.org/ffvbapp/",
            archive_mode=ArchiveMode.REFRESH,
            engine_name="httpx",
            concurrency=4,
            heavy_concurrency=1,
            max_retries=2,
            current_season="2025/2026",
        )
        downloader = BulkCalendarDownloader(config, archive, transport=transport)
        entities = [
            ("ABCCS", Echelon.NATIONAL),
            ("LIIDF", Echelon.REGIONAL),
            ("LIRA", Echelon.REGIONAL),
            ("PTCA05", Echelon.DEPARTEMENTAL),
        ]

        async def run() -> None:
            results = await downloader.download(entities, ["2024/2025", "2025/2026"])

            assert max_active_heavy <= 1
            by_key = {(r.season, r.entity_code): r for r in results}
            assert by_key[("2024/2025", "LIRA")].status == CalendarDownloadStatus.SKIPPED_IMMUTABLE
            assert ("2024/2025", "LIRA") not in calls
            assert by_key[("2025/2026", "PTCA05")].status == CalendarDownloadStatus.UPDATED

            calls.clear()
            results2 = await downloader.download([("PTCA05", Echelon.DEPARTEMENTAL)], ["2025/2026"])
            assert results2[0].status == CalendarDownloadStatus.UNCHANGED
            assert calls == [("2025/2026", "PTCA05")]

        asyncio.run(run())


def test_calendar_importer_uses_bulk_downloader_and_parses_matches(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        codent = request.url.params["codent"]
        payload = (
            CSV_HEADER
            + f"{codent};1;{codent[:3]}A001;2026-01-10;20:00;0750001;AS VILLE;"
            "0590002;VB PARIS;3/1;25-20,21-25,25-22,25-18;96-85;Central;\n"
        ).encode("latin-1")
        return httpx.Response(200, content=payload, headers={"content-type": "text/csv"}, request=request)

    transport = httpx.MockTransport(handler)
    engine = create_engine("sqlite:///:memory:")
    with (
        Session(engine) as session,
        ArchiveService(tmp_path) as archive,
        FfvbClient(
            http=SourceHttpClient(base_url="https://www.ffvbbeach.org/ffvbapp"),
            archive=archive,
            archive_mode=ArchiveMode.USE,
        ) as client,
    ):
        downloader = BulkCalendarDownloader(
            CalendarDownloadConfig(
                base_url=client.http.base_url,
                archive_mode=ArchiveMode.USE,
                engine_name="httpx",
            ),
            archive,
            transport=transport,
        )
        importer = CalendarImporter(session=session, client=client)
        entities = [
            EntityRecord(code_ffvb="LIRA", name="AUVERGNE-RHONE-ALPES", entity_type=Echelon.REGIONAL),
            EntityRecord(code_ffvb="PTRA69", name="RHONE", entity_type=Echelon.DEPARTEMENTAL),
        ]
        matches = importer.get_matches(entities, [Season(2025)], downloader=downloader)
        assert {m.code for m in matches} == {"LIRA001", "PTRA001"}
        assert len(importer.last_results) == 2


def test_current_season_calendar_ttl_refreshes_only_when_expired(tmp_path: Path) -> None:
    from spyke.infrastructure.storage.models import ArchiveEntryModel

    calls: list[tuple[str, str]] = []
    current_payload = _csv_payload("LIRA", "LIR001")

    async def handler(request: httpx.Request) -> httpx.Response:
        codent = request.url.params["codent"]
        season = request.url.params["saison"]
        calls.append((season, codent))
        return httpx.Response(
            200,
            content=current_payload,
            headers={"content-type": "text/csv"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    with ArchiveService(tmp_path) as archive:
        config = CalendarDownloadConfig(
            base_url="https://www.ffvbbeach.org/ffvbapp/",
            archive_mode=ArchiveMode.USE,
            engine_name="httpx",
            current_season="2025/2026",
            current_season_ttl_seconds=3600.0,
        )
        downloader = BulkCalendarDownloader(config, archive, transport=transport)
        entities = [("LIRA", Echelon.REGIONAL)]

        async def run() -> None:
            # 1. Initial download populates cache for both past and current season
            res1 = await downloader.download(entities, ["2024/2025", "2025/2026"])
            assert {r.season: r.status for r in res1} == {
                "2024/2025": CalendarDownloadStatus.UPDATED,
                "2025/2026": CalendarDownloadStatus.UPDATED,
            }
            assert len(calls) == 2

            # 2. Immediate re-run (< 1h): both seasons served from cache
            calls.clear()
            res2 = await downloader.download(entities, ["2024/2025", "2025/2026"])
            assert {r.season: r.status for r in res2} == {
                "2024/2025": CalendarDownloadStatus.CACHED,
                "2025/2026": CalendarDownloadStatus.CACHED,
            }
            assert calls == []

            # 3. Age both entries by 2 hours: only current season refreshes; past season stays CACHED
            stale_time = datetime.now(UTC) - timedelta(hours=2)
            with archive.db.begin() as db_session:
                entries = db_session.scalars(select(ArchiveEntryModel)).all()
                for entry in entries:
                    entry.fetched_at = stale_time
                    entry.updated_at = stale_time

            res3 = await downloader.download(entities, ["2024/2025", "2025/2026"])
            assert {r.season: r.status for r in res3} == {
                "2024/2025": CalendarDownloadStatus.CACHED,
                "2025/2026": CalendarDownloadStatus.UNCHANGED,
            }
            assert calls == [("2025/2026", "LIRA")]

            # 4. After UNCHANGED refresh, fetched_at was touched so next run hits cache again
            calls.clear()
            res4 = await downloader.download(entities, ["2025/2026"])
            assert res4[0].status == CalendarDownloadStatus.CACHED
            assert calls == []

            # 5. OFFLINE mode still reads stale current-season cache without network
            offline_dl = BulkCalendarDownloader(
                CalendarDownloadConfig(
                    base_url="https://www.ffvbbeach.org/ffvbapp/",
                    archive_mode=ArchiveMode.OFFLINE,
                    engine_name="httpx",
                    current_season="2025/2026",
                    current_season_ttl_seconds=3600.0,
                ),
                archive,
                transport=transport,
            )
            with archive.db.begin() as db_session:
                entry = db_session.scalar(
                    select(ArchiveEntryModel).where(ArchiveEntryModel.season == "2025/2026")
                )
                assert entry is not None
                entry.fetched_at = stale_time
            res5 = await offline_dl.download(entities, ["2025/2026"])
            assert res5[0].status == CalendarDownloadStatus.CACHED
            assert calls == []

        asyncio.run(run())


def test_calendar_parser_handles_overlong_rows_and_unescaped_quotes(caplog: object) -> None:
    import logging

    import pytest

    from spyke.infrastructure.ffvb.parsers.calendar import CalendarParser

    assert isinstance(caplog, pytest.LogCaptureFixture)

    header = (
        "Entité;Jo;Match;Date;Heure;EQA_no;EQA_nom;EQB_no;EQB_nom;Set;Score;Total;Salle;"
        "Arb1_Lic;Arb1_Nom;Arb1_LR;Arb1_CD;Arb2_Lic;Arb2_Nom;Arb2_LR;Arb2_CD;"
        "Jdl1_Lic;Jdl1_Nom;Jdl2_Lic;Jdl2_Nom;Jdl3_Lic;Jdl3_Nom;Jdl4_Lic;Jdl4_Nom;"
        "Mrq1_Lic;Mrq1_Nom;Mrq2_Lic;Mrq2_Nom;Sup_Lic;Sup_Nom;Slnv_Lic;Slnv_Nom;Vid_Lic;Vid_Nom;\n"
    )
    rows = [
        # 42 cols: unescaped ';' in EQB_nom ("5 contre 7; 6 contre 7; 5 contre 6")
        "PTRA26;15;PRFdes;2022-04-30;00:00;;Triangulaire basse;;"
        "5 contre 7; 6 contre 7; 5 contre 6;;;;Chez 5;0;;;;0;;;;;;;;;;;;;;;;;;;;;;",
        # 41 cols: unescaped ';' in EQA_nom shifting EQB_no/EQB_nom/Salle
        "PTPL72;05;m13A024;2023-02-04;14:00;;;;0724826;"
        "LE MANS F1/2/3, M;;;;SALLE POLYVALENTE;0;;;;0;;;;;;;;;;;;;;;;;;;;;;",
        # 41 cols: extra ';' after EQB_nom on exempt match
        "PTCE37;03;15F009;2018-12-08;14:00;;xxxxx;0377980;"
        "LOCHES VOLLEY-BALL;;;;;;0;;;;0;;;;;;;;;;;;;;;;;;;;;;",
        # 40 cols with literal '"' as venue (must NOT swallow next line!)
        'PTIDF77;00;CBF002;2019-11-10;14:00;0770051;LA ROCHETTE;0779890;'
        'US LOGNES; 1/0;25-16;25-16;";0;;;;0;;;;;;;;;;;;;;;;;;;;;;',
        # Following row after '"' must still be parsed as its own match
        'PTIDF77;00;CBF003;2019-11-10;15:00;0777942;SP BRIARD;0779890;'
        'US LOGNES; 0/1;8-25;8-25;";0;;;;0;;;;;;;;;;;;;;;;;;;;;;',
    ]
    payload = (header + "\n".join(rows) + "\n").encode("latin-1")
    doc = HttpDocument(
        url="https://example.test/cal.csv",
        body=payload,
        status_code=200,
        content_type="text/csv",
        etag=None,
    )

    with caplog.at_level(logging.WARNING):
        parsed = CalendarParser().parse(doc, "PTRA26", Season(2022))

    assert len(parsed) == 5
    by_code = {m.code: m for m in parsed}
    assert by_code["PRFdes"].a_team == "Triangulaire basse"
    assert by_code["PRFdes"].b_team == "5 contre 7; 6 contre 7; 5 contre 6"
    assert by_code["PRFdes"].venue == "Chez 5"

    assert by_code["m13A024"].b_club_code == "0724826"
    assert by_code["m13A024"].b_team == "LE MANS F1/2/3, M"
    assert by_code["m13A024"].venue == "SALLE POLYVALENTE"

    assert by_code["15F009"].a_team == "xxxxx"
    assert by_code["15F009"].b_club_code == "0377980"
    assert by_code["15F009"].b_team == "LOCHES VOLLEY-BALL"

    assert by_code["CBF002"].score == ("1", "0")
    assert by_code["CBF003"].score == ("0", "1")
    assert not any(rec.levelno >= logging.CRITICAL for rec in caplog.records)
