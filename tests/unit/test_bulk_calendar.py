from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from sqlalchemy import create_engine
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
