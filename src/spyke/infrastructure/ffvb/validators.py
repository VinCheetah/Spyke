"""Validation routines for FFVB binary match sheets (PDF) and CSV calendar exports."""

from __future__ import annotations

from pathlib import Path


def is_pdf_header(data: bytes) -> bool:
    """Return True if binary data begins with valid PDF magic bytes."""
    return data[:1024].lstrip().startswith(b"%PDF-")


def is_pdf_complete(data: bytes) -> bool:
    """Return True if byte buffer forms a complete PDF ending with %%EOF."""
    if len(data) < 32:
        return False
    if not is_pdf_header(data):
        return False
    tail = data[-2048:] if len(data) > 2048 else data
    return b"%%EOF" in tail


def is_file_valid_pdf(path: Path) -> bool:
    """Validate on-disk PDF header and %%EOF marker without loading the whole file."""
    try:
        size = path.stat().st_size
        if size < 32:
            return False
        with path.open("rb") as handle:
            head = handle.read(1024)
            if not is_pdf_header(head):
                return False
            handle.seek(max(0, size - 2048))
            tail = handle.read()
            return b"%%EOF" in tail
    except OSError:
        return False


def is_blank_match_sheet(data: bytes) -> bool:
    """Detect whether FFVB returned an unpopulated blank FDME template.

    When a match code is not yet populated in FFVolley, ``ffvolley_fdme.php``
    serves a blank template containing empty header fields (``Ville:`` followed
    immediately by ``Salle:``).
    """
    sample = data[:4096]
    return b"Ville:\nSalle:" in sample or b"Ville:\r\nSalle:" in sample


def is_blank_ffvb_aalnv_template(data: bytes) -> bool:
    """Detect FFVB's ~29 KB empty template served for pro AALNV matches."""
    if not data or not is_pdf_header(data):
        return False
    # Real AALNV pro sheets use Synactis eScoresheet ("Ordre du service" / "Rondes de")
    if b"Ordre du service" in data or b"Synactis" in data:
        return False
    return b"0 / 0" in data or b"Nombre de joueurs : 0" in data or is_blank_match_sheet(data)


def is_html_error_response(data: bytes) -> bool:
    """Detect an HTML error page or PHP fatal error disguised as an HTTP 200 payload."""
    if not data:
        return False
    sample = data[:512].lstrip().decode("latin-1", errors="ignore").casefold()
    return sample.startswith("<!doctype html") or "<html" in sample or "<table" in sample or "fatal error" in sample
