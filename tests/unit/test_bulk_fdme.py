from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from spyke.application.imports.fdme import FdmeImporter
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode
from spyke.infrastructure.ffvb.bulk_fdme import (
    BulkFdmeDownloader,
    FdmeDownloadConfig,
    FdmeDownloadStatus,
    FdmeTask,
)
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import MatchRecord
from spyke.infrastructure.sources.http import SourceHttpClient
from spyke.infrastructure.storage.service import ArchiveService

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\nVille: LYON\nSalle: Central\n%%EOF\n"
BLANK_PDF = b"%PDF-1.4\n1 0 obj\nVille:\nSalle:\n%%EOF\n"
TRUNCATED_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\n"


def test_bulk_fdme_downloader_handles_statuses_and_resumes_o1(tmp_path: Path) -> None:
    calls: list[str] = []
    retry_429_left = 1

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal retry_429_left
        code = request.url.params["codmatch"]
        calls.append(code)

        if code == "M_OK":
            return httpx.Response(200, content=VALID_PDF, headers={"content-type": "application/pdf"}, request=request)
        if code == "M_BLANK":
            return httpx.Response(200, content=BLANK_PDF, headers={"content-type": "application/pdf"}, request=request)
        if code == "M_404":
            return httpx.Response(404, request=request)
        if code == "M_HTML":
            return httpx.Response(200, content=b"<html>Error</html>", request=request)
        if code == "M_TRUNC":
            return httpx.Response(200, content=TRUNCATED_PDF, request=request)
        if code == "M_429":
            if retry_429_left > 0:
                retry_429_left -= 1
                return httpx.Response(429, request=request)
            return httpx.Response(200, content=VALID_PDF, headers={"content-type": "application/pdf"}, request=request)
        return httpx.Response(503, request=request)

    transport = httpx.MockTransport(handler)
    tasks = [
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_OK", competition="M_O"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_OK", competition="M_O"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_BLANK", competition="M_B"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_404", competition="M_4"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_HTML", competition="M_H"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_TRUNC", competition="M_T"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_429", competition="M_4"),
        FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_503", competition="M_5"),
    ]

    async def run() -> None:
        with ArchiveService(tmp_path) as archive:
            config = FdmeDownloadConfig(
                base_url="https://www.ffvbbeach.org/ffvbapp/",
                archive_mode=ArchiveMode.USE,
                engine_name="httpx",
                max_concurrency=4,
                min_concurrency=1,
                retries=1,
            )
            downloader = BulkFdmeDownloader(config, archive, transport=transport)
            summary = await downloader.download(tasks)

            assert len(summary.results) == 7
            by_code = {r.task.match_code: r for r in summary.results}
            assert by_code["M_OK"].status == FdmeDownloadStatus.DOWNLOADED
            assert by_code["M_429"].status == FdmeDownloadStatus.DOWNLOADED
            assert by_code["M_BLANK"].status == FdmeDownloadStatus.BLANK_TEMPLATE
            assert by_code["M_404"].status == FdmeDownloadStatus.NOT_FOUND
            assert by_code["M_HTML"].status == FdmeDownloadStatus.INVALID
            assert by_code["M_TRUNC"].status == FdmeDownloadStatus.INVALID
            assert by_code["M_503"].status == FdmeDownloadStatus.ERROR

            assert (tmp_path / "fdme" / "2025-2026" / "LIRA" / "M_O" / "M_OK.pdf").is_file()
            assert not (tmp_path / "fdme" / "2025-2026" / "LIRA" / "M_B" / "M_BLANK.pdf").exists()

            calls.clear()
            summary2 = await downloader.download(
                [
                    FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_OK", competition="M_O"),
                    FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_429", competition="M_4"),
                ]
            )
            assert calls == []
            assert all(r.status == FdmeDownloadStatus.ALREADY_PRESENT for r in summary2.results)

            offline_cfg = FdmeDownloadConfig(
                base_url="https://www.ffvbbeach.org/ffvbapp/",
                archive_mode=ArchiveMode.OFFLINE,
                engine_name="httpx",
            )
            offline_dl = BulkFdmeDownloader(offline_cfg, archive, transport=transport)
            offline_res = await offline_dl.download(
                [
                    FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_OK", competition="M_O"),
                    FdmeTask(season="2025/2026", entity_code="LIRA", match_code="M_MISSING", competition="M_M"),
                ]
            )
            assert calls == []
            assert offline_res.results[0].status == FdmeDownloadStatus.ALREADY_PRESENT
            assert offline_res.results[1].status == FdmeDownloadStatus.NOT_FOUND

    asyncio.run(run())


def test_fdme_importer_respects_limit_and_returns_summary(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=VALID_PDF, headers={"content-type": "application/pdf"}, request=request)

    transport = httpx.MockTransport(handler)
    engine = create_engine("sqlite:///:memory:")
    matches = [
        MatchRecord(
            code=f"CMRA00{i}",
            entity="LIRA",
            season=Season(2025),
            a_team="A",
            b_team="B",
            a_club_code="0000001",
            b_club_code="0000002",
            score=("3", "1"),
        )
        for i in range(1, 5)
    ]

    with (
        Session(engine) as session,
        ArchiveService(tmp_path) as archive,
        FfvbClient(
            http=SourceHttpClient(base_url="https://www.ffvbbeach.org/ffvbapp"),
            archive=archive,
            archive_mode=ArchiveMode.USE,
        ) as client,
    ):
        downloader = BulkFdmeDownloader(
            FdmeDownloadConfig(base_url=client.http.base_url, archive_mode=ArchiveMode.USE, engine_name="httpx"),
            archive,
            transport=transport,
        )
        importer = FdmeImporter(session=session, client=client)
        summary = importer.download_fdmes(matches, limit=2, downloader=downloader)
        assert len(summary.results) == 2
        assert summary.counts[FdmeDownloadStatus.DOWNLOADED] == 2
        assert importer.last_summary is summary


def test_fdme_importer_skips_unplayed_future_exempt_and_double_forfeit_matches(tmp_path: Path) -> None:
    requested_codes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_codes.append(request.url.params["codmatch"])
        return httpx.Response(200, content=VALID_PDF, headers={"content-type": "application/pdf"}, request=request)

    transport = httpx.MockTransport(handler)
    engine = create_engine("sqlite:///:memory:")
    matches = [
        # Played matches (should be downloaded)
        MatchRecord(
            code="CMRA001",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="Team B",
            a_club_code="0000001",
            b_club_code="0000002",
            score=("3", "1"),
        ),
        MatchRecord(
            code="CMRA002",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="Team C",
            a_club_code="0000001",
            b_club_code="0000003",
            sets=[(25, 20), (25, 18), (25, 22)],
        ),
        MatchRecord(
            code="CMRA003",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="Team D",
            a_club_code="0000001",
            b_club_code="0000004",
            score=("3", "P"),
        ),
        # Unplayed / future / exempt / double forfeit (should be skipped)
        MatchRecord(
            code="CMRA004",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="Team E",
            a_club_code="0000001",
            b_club_code="0000005",
            date="2027-02-15",
            score=None,
        ),
        MatchRecord(
            code="CMRA005",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="EXEMPT",
            a_club_code="0000001",
            b_club_code=None,
            score=("3", "0"),
        ),
        MatchRecord(
            code="CMRA006",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="Team F",
            a_club_code="0000001",
            b_club_code="0000006",
            score=("F", "F"),
        ),
        MatchRecord(
            code="CMRA007",
            entity="LIRA",
            season=Season(2025),
            a_team="Team A",
            b_team="Team G",
            a_club_code="0000001",
            b_club_code="0000007",
            score=("0", "0"),
        ),
    ]

    with (
        Session(engine) as session,
        ArchiveService(tmp_path) as archive,
        FfvbClient(
            http=SourceHttpClient(base_url="https://www.ffvbbeach.org/ffvbapp"),
            archive=archive,
            archive_mode=ArchiveMode.USE,
        ) as client,
    ):
        downloader = BulkFdmeDownloader(
            FdmeDownloadConfig(base_url=client.http.base_url, archive_mode=ArchiveMode.USE, engine_name="httpx"),
            archive,
            transport=transport,
        )
        importer = FdmeImporter(session=session, client=client)
        assert [t.match_code for t in importer.build_tasks(matches)] == ["CMRA001", "CMRA002", "CMRA003"]
        assert len(importer.build_tasks(matches, played_only=False)) == 7

        summary = importer.download_fdmes(matches, downloader=downloader)
        assert sorted(requested_codes) == ["CMRA001", "CMRA002", "CMRA003"]
        assert summary.counts[FdmeDownloadStatus.DOWNLOADED] == 3
