from __future__ import annotations

from pathlib import Path

from spyke.infrastructure.ffvb.validators import (
    is_blank_match_sheet,
    is_file_valid_pdf,
    is_html_error_response,
    is_pdf_complete,
    is_pdf_header,
)


def test_pdf_header_and_completeness_checks() -> None:
    valid_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    truncated_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
    html_payload = b"<!DOCTYPE html><html><body>Error</body></html>"

    assert is_pdf_header(valid_pdf)
    assert is_pdf_header(b"  \n" + valid_pdf)
    assert not is_pdf_header(html_payload)

    assert is_pdf_complete(valid_pdf)
    assert not is_pdf_complete(truncated_pdf)
    assert not is_pdf_complete(b"%PDF-1.4%%EOF")


def test_is_file_valid_pdf(tmp_path: Path) -> None:
    good = tmp_path / "good.pdf"
    good.write_bytes(b"%PDF-1.4\n" + b"0" * 100 + b"\n%%EOF\n")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4\n" + b"0" * 100)
    missing = tmp_path / "missing.pdf"

    assert is_file_valid_pdf(good)
    assert not is_file_valid_pdf(bad)
    assert not is_file_valid_pdf(missing)


def test_blank_match_sheet_detection() -> None:
    blank_lf = b"%PDF-1.4\nVille:\nSalle:\n%%EOF"
    blank_crlf = b"%PDF-1.4\nVille:\r\nSalle:\r\n%%EOF"
    populated = b"%PDF-1.4\nVille: LYON\nSalle: Palais des Sports\n%%EOF"

    assert is_blank_match_sheet(blank_lf)
    assert is_blank_match_sheet(blank_crlf)
    assert not is_blank_match_sheet(populated)


def test_html_error_detection() -> None:
    assert is_html_error_response(b"<!doctype html><html><body>500</body></html>")
    assert is_html_error_response(b"<html><body>Fatal error: allowed memory</body></html>")
    assert is_html_error_response(b"<b>Fatal error</b>: MySQL server has gone away")
    assert not is_html_error_response(b"Entite;Jo;Match;Date;Heure;\nLIRA;1;PMAA001;2025-10-01;20:00;\n")
