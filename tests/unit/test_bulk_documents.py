from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from spyke.domain.enums import ArchiveMode, RawDataCategory
from spyke.infrastructure.ffvb.bulk_documents import (
    BulkDocumentDownloader,
    DocumentBatchConfig,
    DocumentDownloadResult,
    DocumentDownloadStatus,
    DocumentTask,
    validate_non_empty_html,
)
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.models import ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService


def test_bulk_document_downloader_handles_get_post_cache_and_retries(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    retry_429_left = 1

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal retry_429_left
        if request.method == "POST":
            club_id = parse_qs(request.content.decode()).get("id_club", [""])[0]
            calls.append(("POST", club_id))
            if club_id == "429":
                if retry_429_left > 0:
                    retry_429_left -= 1
                    return httpx.Response(429, request=request)
                return httpx.Response(
                    200, content=b"<html>club-429</html>", headers={"content-type": "text/html"}, request=request
                )
            if club_id == "404":
                return httpx.Response(404, request=request)
            if club_id == "EMPTY":
                return httpx.Response(200, content=b"   ", headers={"content-type": "text/html"}, request=request)
            return httpx.Response(
                200,
                content=f"<html>club-{club_id}</html>".encode(),
                headers={"content-type": "text/html"},
                request=request,
            )

        codent = request.url.params.get("codent", "")
        calls.append(("GET", codent))
        return httpx.Response(
            200, content=f"<html>comp-{codent}</html>".encode(), headers={"content-type": "text/html"}, request=request
        )

    transport = httpx.MockTransport(handler)
    tasks = [
        DocumentTask(
            key_id="001",
            category=RawDataCategory.CLUBS,
            archive_params={"id_club": "001"},
            endpoint="/adressier/rech_aff_club.php",
            method="POST",
            form_data={"id_club": "001"},
        ),
        DocumentTask(
            key_id="001_dup",
            category=RawDataCategory.CLUBS,
            archive_params={"id_club": "001"},
            endpoint="/adressier/rech_aff_club.php",
            method="POST",
            form_data={"id_club": "001"},
        ),
        DocumentTask(
            key_id="429",
            category=RawDataCategory.CLUBS,
            archive_params={"id_club": "429"},
            endpoint="/adressier/rech_aff_club.php",
            method="POST",
            form_data={"id_club": "429"},
        ),
        DocumentTask(
            key_id="404",
            category=RawDataCategory.CLUBS,
            archive_params={"id_club": "404"},
            endpoint="/adressier/rech_aff_club.php",
            method="POST",
            form_data={"id_club": "404"},
        ),
        DocumentTask(
            key_id="EMPTY",
            category=RawDataCategory.CLUBS,
            archive_params={"id_club": "EMPTY"},
            endpoint="/adressier/rech_aff_club.php",
            method="POST",
            form_data={"id_club": "EMPTY"},
        ),
        DocumentTask(
            key_id="2024/2025:LIRA",
            category=RawDataCategory.COMPETITIONS,
            archive_params={"season": "2024/2025", "entity_code": "LIRA"},
            endpoint="/resu/vbspo_home.php",
            method="GET",
            query_params={"saison": "2024/2025", "codent": "LIRA"},
            is_immutable=True,
        ),
    ]

    async def run() -> None:
        with ArchiveService(tmp_path) as archive:
            # Pre-seed past competition as immutable
            archive.save(
                document=HttpDocument(
                    url="https://example.test/past",
                    body=b"<html>past-comp</html>",
                    status_code=200,
                    content_type="text/html",
                    etag=None,
                ),
                category=RawDataCategory.COMPETITIONS,
                params={"season": "2024/2025", "entity_code": "LIRA"},
            )

            seen_in_callback: list[bytes] = []

            def on_doc(res: DocumentDownloadResult) -> None:
                if res.document is not None:
                    seen_in_callback.append(res.document.body)

            refresh_cfg = DocumentBatchConfig(
                base_url="https://www.ffvbbeach.org/ffvbapp/",
                archive_mode=ArchiveMode.REFRESH,
                engine_name="httpx",
                max_concurrency=4,
                min_concurrency=1,
                retries=1,
            )
            downloader = BulkDocumentDownloader(refresh_cfg, archive, transport=transport)
            summary = await downloader.download(
                tasks,
                validator=validate_non_empty_html,
                on_document=on_doc,
                retain_documents=False,
            )

            # Deduplicated to 5 tasks; retain_documents=False cleared document bodies after callback
            assert len(summary.results) == 5
            assert all(r.document is None for r in summary.results)
            assert len(seen_in_callback) == 3  # 001, 429, 2024/2025:LIRA

            by_key = {r.task.key_id: r for r in summary.results}
            assert by_key["001"].status == DocumentDownloadStatus.UPDATED
            assert by_key["429"].status == DocumentDownloadStatus.UPDATED
            assert by_key["404"].status == DocumentDownloadStatus.NOT_FOUND
            assert by_key["EMPTY"].status == DocumentDownloadStatus.INVALID
            assert by_key["2024/2025:LIRA"].status == DocumentDownloadStatus.SKIPPED_IMMUTABLE
            assert ("GET", "LIRA") not in calls

            # Archive DB recorded 404 and INVALID statuses properly
            entry_404 = archive.get_entry(category=RawDataCategory.CLUBS, params={"id_club": "404"})
            assert entry_404 is not None and entry_404.status == ArchiveStatus.NOT_FOUND

            # Second REFRESH run for club 001 -> identical SHA-256 -> UNCHANGED
            calls.clear()
            res_unchanged = await downloader.download([tasks[0]])
            assert res_unchanged.results[0].status == DocumentDownloadStatus.UNCHANGED
            assert calls == [("POST", "001")]

            # USE mode hits O(1) cache with zero HTTP calls
            calls.clear()
            use_dl = BulkDocumentDownloader(
                DocumentBatchConfig(
                    base_url="https://www.ffvbbeach.org/ffvbapp/",
                    archive_mode=ArchiveMode.USE,
                    engine_name="httpx",
                ),
                archive,
                transport=transport,
            )
            res_use = await use_dl.download([tasks[0]])
            assert calls == []
            assert res_use.results[0].status == DocumentDownloadStatus.CACHED
            assert res_use.results[0].document is not None
            assert res_use.results[0].document.body == b"<html>club-001</html>"

    asyncio.run(run())
