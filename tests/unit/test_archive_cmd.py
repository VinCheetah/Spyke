from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from spyke.cli.app import app
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage import ArchiveService, ArchiveStatus

runner = CliRunner()

VALID_PDF = b"%PDF-1.4\n1 0 obj\nVille: LYON\n%%EOF\n"


def _seed_archive(archive_dir: Path) -> None:
    with ArchiveService(archive_dir) as service:
        service.save(
            document=HttpDocument(
                url="https://example.test/fdme/CMRA001",
                body=VALID_PDF,
                status_code=200,
                content_type="application/pdf",
                etag=None,
            ),
            category=RawDataCategory.FDME,
            params={"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA001"},
        )
        service.save(
            document=HttpDocument(
                url="https://example.test/clubs/0690001",
                body=b"<html>club</html>",
                status_code=200,
                content_type="text/html",
                etag=None,
            ),
            category=RawDataCategory.CLUBS,
            params={"id_club": "0690001"},
        )
        service.record_status(
            category=RawDataCategory.FDME,
            params={"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA404"},
            status=ArchiveStatus.NOT_FOUND,
            url="https://example.test/fdme/CMRA404",
            http_status=404,
            detail="HTTP 404",
        )


def test_cli_archive_status_list_and_show(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    _seed_archive(archive_dir)

    res_status = runner.invoke(app, ["archive", "--archive-dir", str(archive_dir), "status", "--json"])
    assert res_status.exit_code == 0, res_status.output
    stats = json.loads(res_status.output)
    assert stats["total_entries"] == 3
    assert stats["total_archived"] == 2

    res_list = runner.invoke(
        app,
        ["archive", "--archive-dir", str(archive_dir), "list", "--category", "FDME", "--json"],
    )
    assert res_list.exit_code == 0, res_list.output
    listed = json.loads(res_list.output)
    assert listed["total"] == 2

    res_show = runner.invoke(
        app,
        ["archive", "--archive-dir", str(archive_dir), "show", "CMRA001", "--json"],
    )
    assert res_show.exit_code == 0, res_show.output
    shown = json.loads(res_show.output)
    assert shown["key"] == "fdme/2025-2026/LIRA/CMR/CMRA001"
    assert shown["disk"]["exists"] is True
    assert shown["disk"]["sha256_valid"] is True


def test_cli_archive_verify_clean_delete_vacuum_and_reset(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    _seed_archive(archive_dir)

    orphan = archive_dir / "clubs" / "orphan.json"
    orphan.write_text("{}", encoding="utf-8")

    # Verify catches orphan and exits 1 without --fix
    res_verify_fail = runner.invoke(
        app,
        ["archive", "--archive-dir", str(archive_dir), "verify", "--checksum", "--pdf"],
    )
    assert res_verify_fail.exit_code == 1

    # Clean orphans + failed
    res_clean = runner.invoke(
        app,
        ["archive", "--archive-dir", str(archive_dir), "clean", "--orphans", "--failed", "--yes"],
    )
    assert res_clean.exit_code == 0, res_clean.output
    assert not orphan.exists()

    # Verify now succeeds cleanly
    res_verify_ok = runner.invoke(
        app,
        ["archive", "--archive-dir", str(archive_dir), "verify", "--checksum", "--pdf"],
    )
    assert res_verify_ok.exit_code == 0, res_verify_ok.output

    # Delete by key
    res_del = runner.invoke(
        app,
        ["archive", "--archive-dir", str(archive_dir), "delete", "clubs/0690001", "--yes"],
    )
    assert res_del.exit_code == 0, res_del.output

    # Vacuum succeeds
    res_vac = runner.invoke(app, ["archive", "--archive-dir", str(archive_dir), "vacuum"])
    assert res_vac.exit_code == 0, res_vac.output

    # Reset clears remaining entries and files
    res_reset = runner.invoke(app, ["archive", "--archive-dir", str(archive_dir), "reset", "--yes"])
    assert res_reset.exit_code == 0, res_reset.output
    with ArchiveService(archive_dir) as service:
        assert service.get_stats().total_entries == 0
