"""Unit tests for FFVB data cleaning and normalization utilities."""

from __future__ import annotations

from spyke.application.cleaning import (
    choose_canonical_person_name,
    clean_club_code,
    clean_colors,
    clean_email,
    clean_licence,
    clean_person_name,
    clean_phone,
    clean_website,
    is_placeholder_team_name,
    parse_french_address,
)
from spyke.infrastructure.ffvb.parsers.base import HttpDocumentParser
from spyke.infrastructure.sources.http import HttpDocument


def test_clean_identifiers_and_placeholders() -> None:
    assert clean_club_code("0015365") == "0015365"
    assert clean_club_code(690044) == "0690044"
    assert clean_club_code("0000000") is None
    assert clean_club_code("xxxxx") is None

    assert clean_licence("2597074") == "2597074"
    assert clean_licence("0") is None
    assert clean_licence("  ") is None

    assert is_placeholder_team_name("xxxxx") is True
    assert is_placeholder_team_name("EXEMPT") is True
    assert is_placeholder_team_name("ASVEL VOLLEY") is False


def test_clean_person_names_and_canonical_selection() -> None:
    assert clean_person_name("Nom Prénom") is None
    assert clean_person_name("GIRET CAMéLIE") == "GIRET CAMÉLIE"

    assert choose_canonical_person_name(["RODET FRED", "RODET FREDERIC", "ROD FRE"]) == "RODET FREDERIC"
    assert choose_canonical_person_name(["E H", "HORT ELISE", "HORT ELISE"]) == "HORT ELISE"


def test_clean_contacts_colors_and_addresses() -> None:
    assert clean_phone("02.40.43.44.64") == "02 40 43 44 64"
    assert clean_phone("+33 6 89 17 69 32") == "06 89 17 69 32"
    assert clean_phone("0000000000") is None

    assert clean_email("mailto:Contact@Volley.fr ") == "contact@volley.fr"
    assert clean_website("//www.paysdeloire-volley.com") == "https://www.paysdeloire-volley.com"
    assert clean_colors("BLEU ET BLANC / Rouge") == ["BLEU", "BLANC", "ROUGE"]

    addr = parse_french_address(
        ["MAIRIE DE LAGNIEU", "16 RUE PASTEUR", "01150 LAGNIEU"],
    )
    assert addr is not None
    assert addr.street == "16 RUE PASTEUR"
    assert addr.complement == "MAIRIE DE LAGNIEU"
    assert addr.postal_code == "01150"
    assert addr.city == "LAGNIEU"
    assert addr.department == "01"


def test_html_parser_decodes_cp1252_without_cp1250_corruption() -> None:
    raw_html = "<html><body><p>1ère PHASE DEUX-SÈVRES ISÈRE</p></body></html>".encode("cp1252")
    doc = HttpDocument(url="https://example.invalid", body=raw_html, status_code=200, content_type="", etag=None)
    soup = HttpDocumentParser.get_soup(doc)
    text = soup.get_text(strip=True)
    assert text == "1ère PHASE DEUX-SÈVRES ISÈRE"
    assert "Č" not in text and "č" not in text
