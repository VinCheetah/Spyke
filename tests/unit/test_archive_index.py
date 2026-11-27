from __future__ import annotations

import json
from pathlib import Path

from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.service import ArchiveService


def test_archive_service_deduplicates_identical_sha256_and_indexes_o1(tmp_path: Path) -> None:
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
        saved_path, sha = service.save(
            document=doc,
            category=RawDataCategory.FDME,
            params=params,
            write_sidecar=False,
        )
        assert saved_path is not None
        assert saved_path.is_file()
        assert sha
        assert service.is_archived(category=RawDataCategory.FDME, params=params)

        # No sidecar written when write_sidecar=False
        assert not saved_path.with_suffix(".json").exists()

        # Re-saving identical bytes must skip rewriting disk file
        mtime_before = saved_path.stat().st_mtime_ns
        service.save(document=doc, category=RawDataCategory.FDME, params=params, write_sidecar=False)
        assert saved_path.stat().st_mtime_ns == mtime_before

        # Loading from SQLite index without .json sidecar works
        loaded = service.load(category=RawDataCategory.FDME, params=params)
        assert loaded is not None
        assert loaded.body == pdf_bytes
        assert loaded.url == doc.url


def test_archive_service_backfills_legacy_json_sidecars(tmp_path: Path) -> None:
    legacy_dir = tmp_path / "fdme" / "2025-2026" / "LIRA" / "CMR"
    legacy_dir.mkdir(parents=True)
    pdf_path = legacy_dir / "CMRA002.pdf"
    pdf_bytes = b"%PDF-1.4\n" + b"y" * 64 + b"\n%%EOF\n"
    pdf_path.write_bytes(pdf_bytes)
    (legacy_dir / "CMRA002.json").write_text(
        json.dumps(
            {
                "url": "https://example.test/CMRA002",
                "status_code": 200,
                "content_type": "application/pdf",
                "body_file": "CMRA002.pdf",
                "body_size": len(pdf_bytes),
            }
        ),
        encoding="utf-8",
    )

    params = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA002"}
    with ArchiveService(tmp_path) as service:
        assert service.is_archived(category=RawDataCategory.FDME, params=params, verify_pdf=True)
        key = service.build_key(RawDataCategory.FDME, params)
        assert service.index.has_archived(key)

        loaded = service.load(category=RawDataCategory.FDME, params=params)
        assert loaded is not None
        assert loaded.body == pdf_bytes


def test_archive_service_records_non_archived_status_without_marking_archived(tmp_path: Path) -> None:
    params = {"season": "2025/2026", "entity_code": "LIRA", "competition": "CMR", "match_code": "CMRA999"}
    with ArchiveService(tmp_path) as service:
        service.record_status(
            category=RawDataCategory.FDME,
            params=params,
            status="blank_template",
            url="https://example.test/CMRA999",
            status_code=200,
        )
        assert not service.is_archived(category=RawDataCategory.FDME, params=params)
        entry = service.get_entry(category=RawDataCategory.FDME, params=params)
        assert entry is not None
        assert entry.status == "blank_template"
