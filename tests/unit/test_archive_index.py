from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, RawDataCategory
from spyke.infrastructure.database.models.base import Base
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage import (
    ARCHIVE_SCHEMA_VERSION,
    ArchiveBase,
    ArchiveService,
    ArchiveStatus,
    build_archive_key,
)


def test_build_archive_key_canonical_formats() -> None:
    assert build_archive_key(RawDataCategory.ENTITIES).key == "entities/detection"
    assert build_archive_key(RawDataCategory.ENTITIES_CODE).key == "entities/code"
    assert (
        build_archive_key(
            RawDataCategory.ENTITY,
            {"entity_type": Echelon.REGIONAL, "entity_code": "09"},
        ).key
        == "entities/REGIONAL/09"
    )
    assert build_archive_key(RawDataCategory.CLUBS, {"id_club": "0544386"}).key == "clubs/0544386"
    assert (
        build_archive_key(
            RawDataCategory.COMPETITIONS,
            {"season": Season(2025), "entity_code": "LIRA"},
        ).key
        == "competitions/2025-2026/LIRA"
    )
    assert (
        build_archive_key(
            RawDataCategory.CALENDAR,
            {"season": "2025/2026", "entity_code": "LIRA"},
        ).key
        == "calendar/2025-2026/LIRA"
    )
    assert (
        build_archive_key(
            RawDataCategory.CALENDAR,
            {"season": "2025/2026", "entity_code": "LIRA", "pool_code": "CMR"},
        ).key
        == "calendar/2025-2026/LIRA/CMR"
    )
    assert (
        build_archive_key(
            RawDataCategory.ADDRESSIER,
            {"season": "25/26", "entity_code": "LIPL"},
        ).key
        == "adressier/2025-2026/LIPL"
    )
    fdme = build_archive_key(
        RawDataCategory.FDME,
        {"season": Season(2025), "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA001"},
    )
    assert fdme.key == "fdme/2025-2026/LIRA/CMR/CMRA001"
    assert fdme.season == "2025/2026"
    assert fdme.entity_code == "LIRA"
    assert fdme.competition_code == "CMR"
    assert fdme.match_code == "CMRA001"


def test_archive_database_is_isolated_from_main_database(tmp_path: Path) -> None:
    main_engine = create_engine(f"sqlite:///{tmp_path / 'main.db'}")
    Base.metadata.create_all(main_engine)

    with ArchiveService(tmp_path / "archive") as archive:
        main_tables = set(inspect(main_engine).get_table_names())
        archive_tables = set(inspect(archive.db.engine).get_table_names())

        assert "archive_entries" in archive_tables
        assert "archive_meta" in archive_tables
        assert "archive_entries" not in main_tables
        assert "source_document" not in main_tables
        assert set(ArchiveBase.metadata.tables.keys()) == {"archive_entries", "archive_meta"}
        assert archive.db.get_schema_version() == ARCHIVE_SCHEMA_VERSION
        assert archive.db.integrity_check() == ["ok"]

        doc = HttpDocument(
            url="https://example.test/fdme?codmatch=CMRA001",
            body=b"%PDF-1.4\n" + b"x" * 64 + b"\n%%EOF\n",
            status_code=200,
            content_type="application/pdf",
            etag=None,
        )
        params = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA001"}
        archive.save(document=doc, category=RawDataCategory.FDME, params=params)

        # Dropping and recreating the main database must leave archive untouched
        Base.metadata.drop_all(main_engine)
        Base.metadata.create_all(main_engine)
        assert archive.is_archived(category=RawDataCategory.FDME, params=params)
        loaded = archive.load(category=RawDataCategory.FDME, params=params)
        assert loaded is not None
        assert loaded.body == doc.body


def test_archive_service_deduplicates_sha256_and_replaces_changed_extensions(tmp_path: Path) -> None:
    pdf_bytes = b"%PDF-1.4\n" + b"x" * 128 + b"\n%%EOF\n"
    params = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA001"}
    doc = HttpDocument(
        url="https://example.test/fdme?codmatch=CMRA001",
        body=pdf_bytes,
        status_code=200,
        content_type="application/pdf",
        etag=None,
        params={"codmatch": "CMRA001"},
    )

    with ArchiveService(tmp_path) as service:
        saved_path, sha = service.save(document=doc, category=RawDataCategory.FDME, params=params)
        assert saved_path is not None
        assert saved_path.is_file()
        assert sha
        assert service.is_archived(category=RawDataCategory.FDME, params=params)
        assert not saved_path.with_suffix(".json").exists()

        # Re-saving identical bytes skips disk rewrite
        mtime_before = saved_path.stat().st_mtime_ns
        service.save(document=doc, category=RawDataCategory.FDME, params=params)
        assert saved_path.stat().st_mtime_ns == mtime_before

        # Changing MIME extension cleans up old file
        cal_params = {"season": "2025/2026", "entity_code": "LIRA"}
        xls_doc = HttpDocument(
            url="https://example.test/cal",
            body=b"a;b\n1;2\n",
            status_code=200,
            content_type="application/vnd.ms-excel",
            etag=None,
        )
        csv_doc = HttpDocument(
            url="https://example.test/cal",
            body=b"a;b\n1;3\n",
            status_code=200,
            content_type="text/csv",
            etag=None,
        )
        xls_path, _ = service.save(document=xls_doc, category=RawDataCategory.CALENDAR, params=cal_params)
        assert xls_path is not None and xls_path.suffix == ".xls" and xls_path.is_file()

        csv_path, _ = service.save(document=csv_doc, category=RawDataCategory.CALENDAR, params=cal_params)
        assert csv_path is not None and csv_path.suffix == ".csv" and csv_path.is_file()
        assert not xls_path.exists()


def test_archive_service_status_transitions_verify_and_cleanup(tmp_path: Path) -> None:
    p_ok = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA001"}
    p_miss = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA002"}
    p_fail = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA003"}

    valid_pdf = b"%PDF-1.4\n1 0 obj\nVille: LYON\n%%EOF\n"
    with ArchiveService(tmp_path) as service:
        p1, _ = service.save(
            document=HttpDocument(
                url="https://example.test/1",
                body=valid_pdf,
                status_code=200,
                content_type="application/pdf",
                etag=None,
            ),
            category=RawDataCategory.FDME,
            params=p_ok,
        )
        p2, _ = service.save(
            document=HttpDocument(
                url="https://example.test/2",
                body=valid_pdf,
                status_code=200,
                content_type="application/pdf",
                etag=None,
            ),
            category=RawDataCategory.FDME,
            params=p_miss,
        )
        service.record_status(
            category=RawDataCategory.FDME,
            params=p_fail,
            status=ArchiveStatus.BLANK_TEMPLATE,
            url="https://example.test/3",
            http_status=200,
            detail="Unpopulated blank template",
        )

        # Delete p2 from disk and add an orphan file
        assert p1 is not None and p2 is not None
        p2.unlink()
        orphan = tmp_path / "clubs" / "legacy.json"
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_text("{}", encoding="utf-8")

        report = service.verify(check_hashes=True, check_pdfs=True, fix=False)
        assert not report.is_clean
        assert report.missing_files == ["fdme/2025-2026/LIRA/CMR/CMRA002"]
        assert report.orphan_files == [orphan.resolve()]

        fixed = service.verify(check_hashes=True, check_pdfs=True, fix=True)
        assert fixed.fixed_entries == 1
        assert fixed.removed_orphans == 1
        assert not orphan.exists()

        post_fix = service.verify(check_hashes=True, check_pdfs=True)
        assert post_fix.is_clean
        assert post_fix.valid_entries == 1

        # Path traversal guard
        with pytest.raises(ValueError, match="must stay inside"):
            service.resolve_path("../outside.bin")
