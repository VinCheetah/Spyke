"""Unit and archive integration tests for the deterministic FPDF FDME parser."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pymupdf
import pytest

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RoleReferee, Side, TypeSanction
from spyke.infrastructure.ffvb.dto import FdmeRecord
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser
from spyke.infrastructure.ffvb.parsers.fdme.extractors import (
    StreamTokens,
    extract_header,
    extract_referees,
    extract_results,
    extract_rosters,
    extract_sets,
    extract_stream_tokens,
)
from spyke.infrastructure.ffvb.parsers.fdme.layout import ROSTER_LEFT_CAPTAIN_X, SET_PANELS
from spyke.infrastructure.sources.http import HttpDocument

ARCHIVE_DIR = Path("data/archive/fdme")
SMAA002_PDF = ARCHIVE_DIR / "2026-2027/PTRA69/SMA/SMAA002.pdf"
SMAA010_PDF = ARCHIVE_DIR / "2026-2027/PTRA69/SMA/SMAA010.pdf"
CL1A015_PDF = ARCHIVE_DIR / "2026-2027/PTRA69/CL1/CL1A015.pdf"
BM2A002_PDF = ARCHIVE_DIR / "2026-2027/PTRA69/BM2/BM2A002.pdf"
CFFA002_PDF = ARCHIVE_DIR / "2025-2026/LIRA/CFF/CFFA002.pdf"


def _make_fpdf_stream_pdf(text_ops: list[tuple[float, float, bytes]], *, pages: int = 1) -> bytes:
    """Build a valid A4 landscape PDF whose content stream mimics FPDF 1.81 operators."""
    doc = pymupdf.open()
    try:
        for _ in range(pages):
            page = doc.new_page(width=841.89, height=595.28)
            lines = [b"BT /F1 8 Tf"]
            for x, y, raw_text in text_ops:
                lines.append(f"1 0 0 1 0 0 Tm {x:.2f} {y:.2f} Td (".encode("ascii") + raw_text + b") Tj")
            lines.append(b"ET")
            stream_bytes = b"\n".join(lines)

            stream_xref = cast(int, doc.get_new_xref())  # pyright: ignore[reportUnknownMemberType]
            doc.update_object(stream_xref, "<< >>")  # pyright: ignore[reportUnknownMemberType]
            doc.update_stream(stream_xref, stream_bytes)  # pyright: ignore[reportUnknownMemberType]
            page_xref = cast(int, page.xref)  # pyright: ignore[reportUnknownMemberType]
            doc.xref_set_key(page_xref, "Contents", f"{stream_xref} 0 R")  # pyright: ignore[reportUnknownMemberType]

        return doc.tobytes()  # pyright: ignore[reportUnknownMemberType]
    finally:
        doc.close()


def test_stream_tokenization_unescapes_and_filters_static_noise() -> None:
    """FPDF escapes, cp1252 octal codes, and static ladder digits should be handled deterministically."""
    ops: list[tuple[float, float, bytes]] = [
        # Decorative static bytes -> filtered out
        (100.0, 500.0, b"Score"),
        # Static ladder digits inside Set 1 right-panel ladder box (246.5..267.5, 440..505) -> filtered
        (255.0, 480.0, b"1"),
        (255.0, 460.0, b"8"),
        # Left margin of Set 5 (77..105, 243..275) must NOT be treated as static noise
        (90.0, 260.0, b"12"),
        # Real dynamic text with FPDF escapes + octal e-acute (\351 = 0xE9 in cp1252)
        (120.0, 560.0, br"P1A - R\351gionale \(Test\) \\ 2026"),
    ]
    doc = pymupdf.open(stream=_make_fpdf_stream_pdf(ops), filetype="pdf")
    try:
        tokens = extract_stream_tokens(doc, doc[0])
    finally:
        doc.close()

    assert tokens.texts == [
        (90.0, 260.0, "12"),
        (120.0, 560.0, r"P1A - Régionale (Test) \ 2026"),
    ]
    assert tokens.images == []


def test_parse_rejects_multipage_pdf() -> None:
    """Multi-page PDFs must fail loudly instead of silently partial-parsing."""
    pdf_bytes = _make_fpdf_stream_pdf([], pages=2)
    parser = FdmeParser()
    with pytest.raises(ValueError, match="single-page"):
        parser.parse_bytes(pdf_bytes)


def test_http_document_interface_and_synthetic_full_match_with_sanctions_and_remarks() -> None:
    """Verify HttpDocument parse/parse_record plus sanctions (A/P/E/D), remarks, and line judges."""
    ops: list[tuple[float, float, bytes]] = [
        # Header (matching exact FPDF X/Y coordinates)
        (30.0, 535.0, b"Ligue AURA"),
        (120.0, 560.0, b"P2A - PRE-NATIONALE FEMININE"),
        (700.0, 560.0, b"Match: P2FA007 - Jour: 04"),
        (680.0, 550.0, b"Samedi 15 Novembre 2025 - 20h30"),
        (120.0, 550.0, b"Ville: VILLEURBANNE"),
        (120.0, 542.0, b"Salle: PALAIS DES SPORTS"),
        (410.0, 542.0, b"SENIOR | FEMININ"),
        (150.0, 526.0, b"ASVEL VOLLEY"),
        (500.0, 526.0, b"CHAMBERY VB"),
        # Roster anchors & players (y in 205..317, jersey <= 586, name <= 675, lic > 675)
        (575.0, 316.0, b"N\\260"),
        (575.0, 305.0, b"04"),
        (595.0, 305.0, b"DUPONT CLAIRE"),
        (680.0, 305.0, b"1234567"),
        (575.0, 293.0, b"12"),
        (595.0, 293.0, b"MARTIN LISA"),
        (680.0, 293.0, b"0"),
        (575.0, 200.0, b"LIBEROS"),
        (575.0, 165.0, b"OFFICIELS"),
        (575.0, 140.0, b"EA"),
        (595.0, 140.0, b"COACH UN"),
        (680.0, 140.0, b"7654321"),
        (575.0, 110.0, b"SIGNATURES"),
        # Minimal Set 1 summary + header so match is not classified as a 0-set forfeit
        (SET_PANELS[1][0].header_x0 + 80.0, SET_PANELS[1][0].header_y, b"D\\351but: 20:31  S"),
        (SET_PANELS[1][1].header_x0 + 80.0, SET_PANELS[1][1].header_y, b"Fin: 20:55  R"),
        (451.0, 138.0, b"1"),
        (461.0, 138.0, b"25"),
        (480.0, 138.0, b"1"),
        (500.0, 138.0, b"24'"),
        (518.0, 138.0, b"18"),
        (531.0, 138.0, b"0"),
        # Referees (x in 125..420, y in 55..152)
        (132.0, 140.0, b"1er"),
        (170.0, 140.0, b"ARBITRE PRINCIPAL"),
        (260.0, 140.0, b"AURA"),
        (290.0, 140.0, b"1112223"),
        (132.0, 80.0, b"JL1"),
        (170.0, 80.0, b"JUGE LIGNE"),
        (260.0, 80.0, b"0"),
        (290.0, 80.0, b"0"),
        # Sanctions (x in 14..128, y in 70..210)
        (35.0, 145.0, b"04"),
        (73.0, 145.0, b"A"),
        (88.0, 145.0, b"2"),
        (105.0, 145.0, b"18:19"),
        (62.0, 134.0, b"E"),  # Entraineur disqualified under D
        (73.0, 134.0, b"B"),
        (88.0, 134.0, b"3"),
        (105.0, 134.0, b"22:24"),
        # Remarks (x in 130..568, y in 170..235)
        (135.0, 205.0, b"Blessure joueuse #4 au 2e set."),
        (135.0, 192.0, b"Fin sans incident."),
        # RESULTATS table (x in 422..568, y in 55..165)
        # Totals row at y=113 (T_A=3, R_A=4, G_A=3, P_A=95, dur_tot=99', P_B=78, G_B=1, R_B=2, T_B=3)
        (429.0, 113.0, b"3"),
        (440.0, 113.0, b"4"),
        (451.0, 113.0, b"3"),
        (461.0, 113.0, b"95"),
        (489.0, 113.0, b"99'"),
        (518.0, 113.0, b"78"),
        (531.0, 113.0, b"1"),
        (542.0, 113.0, b"2"),
        (553.0, 113.0, b"3"),
        # Times header & values rows
        (439.0, 104.5, b"D\\351but"),
        (488.0, 104.5, b"Fin"),
        (530.0, 104.5, b"Dur\\351e"),
        (440.0, 96.0, b"20:31"),
        (485.0, 96.0, b"22:10"),
        (531.0, 96.0, b"1h39"),
        # Winner banner
        (425.5, 88.0, b"Vainqueur: "),
        (476.0, 87.5, b"ASVEL VOLLEY"),
        (545.5, 87.5, b"3/1"),
    ]
    pdf_bytes = _make_fpdf_stream_pdf(ops)
    doc = HttpDocument(
        url="https://example.invalid/P2FA007.pdf",
        body=pdf_bytes,
        status_code=200,
        content_type="application/pdf",
        etag=None,
    )

    parser = FdmeParser()
    records = parser.parse(doc)
    assert len(records) == 1
    rec = parser.clean(records[0])
    assert isinstance(rec, FdmeRecord)

    assert rec.code == "P2FA007"
    assert rec.external_id == "P2FA007"
    assert rec.journee == "04"
    assert rec.date == "2025-11-15"
    assert rec.time == "20:30"
    assert rec.city == "VILLEURBANNE"
    assert rec.venue == "PALAIS DES SPORTS"
    assert rec.competition_name == "P2A - PRE-NATIONALE FEMININE"
    assert rec.competition_entity == "Ligue AURA"
    assert rec.gender == "FEMININ"
    assert rec.category == "SENIOR"
    assert rec.season is not None and rec.season.code == "2025/2026"

    assert rec.played is True
    assert rec.forfeit is False
    assert rec.winner == "ASVEL VOLLEY"
    assert rec.sets_a == 3 and rec.sets_b == 1
    assert rec.home_sets == 3 and rec.away_sets == 1
    assert rec.score_final == "3/1"
    assert rec.start_time == "20:31"
    assert rec.end_time == "22:10"
    assert rec.duration == "1h39"
    assert rec.total_duration_minutes == 99

    left = rec.team_data[0]
    assert left.team_name == "ASVEL VOLLEY"
    assert left.players[0].jersey == "04"
    assert left.players[0].name == "DUPONT CLAIRE"
    assert left.players[1].licence is None
    assert left.coaches[0].role == "EA"
    assert left.total_timeouts == 3
    assert left.total_replacements == 4
    assert left.total_points == 95

    assert len(rec.referees) == 2
    assert rec.referees[0].role == RoleReferee.PREMIER
    assert rec.referees[0].entity == "AURA"
    assert rec.referees[0].licence == "1112223"
    assert rec.referees[1].role == RoleReferee.JUGE_LIGNE
    assert rec.referees[1].entity is None
    assert rec.referees[1].licence is None

    assert len(rec.sanctions) == 2
    assert rec.sanctions[0].sanction_type == TypeSanction.PENALITE
    assert rec.sanctions[0].team == "A"
    assert rec.sanctions[0].set_number == 2
    assert rec.sanctions[0].score == (18, 19)
    assert rec.sanctions[0].player_jersey == "04"
    assert rec.sanctions[1].sanction_type == TypeSanction.DISQUALIFICATION
    assert rec.sanctions[1].team == "B"
    assert rec.sanctions[1].player_jersey == "E"

    assert rec.remarks == "Blessure joueuse #4 au 2e set. Fin sans incident."


def test_roster_edge_cases_and_tiebreak_in_set5_panel() -> None:
    """Verify overflow/duplicate roster deduplication, missing jersey, B/A orientation, and best-of-3 tiebreak."""
    p1_l, p1_r = SET_PANELS[1]
    p2_l, p2_r = SET_PANELS[2]
    p5_1, p5_2, p5_3 = SET_PANELS[5]

    tokens = StreamTokens(
        texts=[
            (120.0, 560.0, "BM1 - BENJAMINS MASCULINS"),
            (700.0, 560.0, "Match: BM1A001 - Jour: 01"),
            (150.0, 526.0, "HOME TEAM"),
            (500.0, 526.0, "AWAY TEAM"),
            # Roster with captain, missing-jersey player, and duplicated overflowing rows
            (575.0, 316.0, "N°"),
            (575.0, 305.0, "07"),
            (595.0, 305.0, "PLAYER CAP"),
            (680.0, 305.0, "2000001"),
            (595.0, 293.0, "NO JERSEY"),
            (680.0, 293.0, "2000002"),
            (575.0, 280.0, "07"),
            (595.0, 280.0, "PLAYER CAP"),
            (680.0, 280.0, "2000001"),
            (575.0, 200.0, "LIBEROS"),
            (575.0, 165.0, "OFFICIELS"),
            (575.0, 110.0, "SIGNATURES"),
            # Set 1 headers (B on Left, A on Right)
            (p1_l.header_x0 + 80.0, p1_l.header_y, "Début: 14:00  S"),
            (p1_r.header_x0 + 80.0, p1_r.header_y, "Fin: 14:20  R"),
            # Set 2 headers (A on Left, B on Right)
            (p2_l.header_x0 + 80.0, p2_l.header_y, "Début: 14:25  R"),
            (p2_r.header_x0 + 80.0, p2_r.header_y, "Fin: 14:45  S"),
            # Deciding Set 3 printed inside Set 5 3-panel block
            (p5_1.header_x0 + 60.0, p5_1.header_y, "Début: 14:50  S"),
            (p5_2.header_x0 + 60.0, p5_2.header_y, "Fin: 15:05  R"),
            # Court switch score in Set 5 panel 3 header
            (p5_3.header_x0 + 40.0, p5_3.header_y, "Pts 8:5"),
            # Formations mirrored in Set 5 panel 3 (post-switch): pos I="07", pos II="-1" (4x4 placeholder filtered)
            (p5_3.panel_x0 + 5.0, p5_3.formation_y, "07"),
            (p5_3.panel_x0 + 25.0, p5_3.formation_y, "-1"),
            # Post-switch service score in Set 5 panel 3 pos 1
            (p5_3.panel_x0 + 5.0, p5_3.srv_rows_y[0], "15"),
            # Summary table rows (B is on Left, A is on Right!)
            (451.0, 138.0, "0"),
            (461.0, 138.0, "20"),
            (480.0, 138.0, "1"),
            (500.0, 138.0, "20'"),
            (518.0, 138.0, "25"),
            (531.0, 138.0, "1"),
            (451.0, 130.0, "1"),
            (461.0, 130.0, "25"),
            (480.0, 130.0, "2"),
            (500.0, 130.0, "20'"),
            (518.0, 130.0, "20"),
            (531.0, 130.0, "0"),
            (451.0, 122.0, "0"),
            (461.0, 122.0, "10"),
            (480.0, 122.0, "3"),
            (500.0, 122.0, "15'"),
            (518.0, 122.0, "15"),
            (531.0, 122.0, "1"),
        ],
        images=[
            # Header orientation: B on Left (x=405), A on Right (x=435)
            (405.0, 526.0, "ICON_B"),
            (435.0, 526.0, "ICON_A"),
            # Set 1: A on left panel, B on right panel
            (p1_l.icon_x, p1_l.icon_y, "ICON_A"),
            (p1_r.icon_x, p1_r.icon_y, "ICON_B"),
            # Set 2: B on left panel, A on right panel
            (p2_l.icon_x, p2_l.icon_y, "ICON_B"),
            (p2_r.icon_x, p2_r.icon_y, "ICON_A"),
            # Set 5 3-panel: Team B on panels 1 & 3, Team A on panel 2
            (p5_1.icon_x, p5_1.icon_y, "ICON_B"),
            (SET_PANELS[5][1].icon_x, SET_PANELS[5][1].icon_y, "ICON_A"),
            (p5_3.icon_x, p5_3.icon_y, "ICON_B"),
            # Captain circle around left player #07
            (ROSTER_LEFT_CAPTAIN_X, 302.5, "CIRCLE"),
        ],
    )

    hdr = extract_header(tokens)
    assert hdr.left_is_team_a is False

    left, _ = extract_rosters(tokens, hdr)
    assert left.captain_jersey == "07"
    assert len(left.players) == 2
    assert left.players[0].is_captain is True
    assert left.players[1].name == "NO JERSEY"
    assert left.players[1].jersey is None

    res = extract_results(tokens)
    sets_list = extract_sets(tokens, hdr, res)
    assert [s.number for s in sets_list] == [1, 2, 3]
    set3 = sets_list[2]
    assert set3.court_switch_score == (8, 5)
    assert set3.first_serving_side == Side.HOME
    assert set3.left_team_data is not None
    assert set3.left_team_data.formation == {1: "07"}
    assert set3.left_team_data.services[1] == [15]
    assert extract_referees(tokens) == []


@pytest.mark.skipif(not SMAA002_PDF.exists(), reason="Local FDME archive not present")
def test_archive_match_swapped_ab_and_substitutions() -> None:
    """Verify full accuracy on SMAA002 where Team B is Left/Home and multiple closed/open subs occur."""
    parser = FdmeParser()
    rec = parser.parse_file(SMAA002_PDF, entity="PTRA69", season=Season(2026))

    assert rec.code == "SMAA002"
    assert rec.entity == "PTRA69"
    assert rec.date == "2026-10-03"
    assert rec.time == "18:00"
    assert rec.city == "LYON"
    assert rec.venue == "GYMNASE DE LA QUARANTAINE"
    assert rec.competition_name == "SMA - SENIORS MASCULINS-DIVISION 1"
    assert rec.category == "SENIOR"
    assert rec.gender == "MASCULIN"
    assert rec.played is True
    assert rec.forfeit is False
    assert rec.winner == "ASPERLY"
    assert rec.score_final == "3/0"
    assert rec.sets_a == 0 and rec.sets_b == 3
    assert rec.home_sets == 3 and rec.away_sets == 0
    assert rec.start_time == "18:01"
    assert rec.end_time == "19:18"
    assert rec.duration == "1h17"
    assert rec.total_duration_minutes == 67

    home, away = rec.team_data
    assert home.team_name == "ASPERLY"
    assert home.is_Left_team is True
    assert home.is_A_team is False
    assert home.captain_jersey == "02"
    assert len(home.players) == 11
    assert len(home.liberos) == 2
    assert [(c.role, c.name, c.licence) for c in home.coaches] == [("EA", "TERVILLE ARTHUR", "1938392")]

    assert away.team_name == "CLUB RHÔDIA-VAISE"
    assert away.is_Left_team is False
    assert away.is_A_team is True
    assert away.captain_jersey == "14"
    assert len(away.players) == 9
    assert len(away.liberos) == 1

    assert len(rec.referees) == 3
    assert rec.referees[0].role == RoleReferee.PREMIER
    assert rec.referees[0].name == "CAUCHY DEROCHE JOSEPH"
    assert rec.referees[1].role == RoleReferee.SECOND
    assert rec.referees[1].name == "CHEZE PIERRE"
    assert rec.referees[2].role == RoleReferee.MARQUEUR
    assert rec.referees[2].name == "SAUNE BEAUHAIRE FAUSTINE"

    assert len(rec.sets) == 3
    s1 = rec.sets[0]
    assert s1.score == (25, 13)
    assert s1.score_a == 13 and s1.score_b == 25
    assert s1.first_serving_side == Side.AWAY
    assert s1.left_team_data is not None and s1.right_team_data is not None
    assert s1.left_team_data.formation == {1: "13", 2: "9", 3: "14", 4: "15", 5: "2", 6: "16"}
    assert s1.left_team_data.final_service_position == 6
    assert s1.left_team_data.services[6] == [10, 25]
    assert s1.right_team_data.timeouts[0].team_score == 5
    assert s1.right_team_data.timeouts[0].opponent_score == 9

    s3_left = rec.sets[2].left_team_data
    assert s3_left is not None
    assert len(s3_left.replacements) == 5
    assert s3_left.replacements[1].player_in == "7"
    assert s3_left.replacements[1].player_out == "15"
    assert s3_left.replacements[1].position == 4
    assert s3_left.replacements[1].is_closed is True


@pytest.mark.skipif(not SMAA010_PDF.exists(), reason="Local FDME archive not present")
def test_archive_match_five_sets_court_switch() -> None:
    """Verify 5-set match with Set 5 court-switch post-8 service merge, timeouts, and subs."""
    rec = FdmeParser().parse_file(SMAA010_PDF)
    assert len(rec.sets) == 5
    s5 = rec.sets[4]
    # SMAA010 has Team B on Left (Home, reached 8 first) and Team A on Right (Away, had 5).
    assert s5.court_switch_score == (8, 5)
    assert s5.first_serving_side == Side.HOME
    assert s5.left_team_data is not None and s5.right_team_data is not None
    assert s5.left_team_data.points == 17
    assert s5.right_team_data.points == 15
    assert s5.left_team_data.final_service_position == 4
    assert s5.right_team_data.final_service_position == 4
    assert s5.left_team_data.services[1] == [1, 12]
    assert s5.left_team_data.services[4] == [8, 17]
    assert len(s5.left_team_data.timeouts) == 1
    assert s5.left_team_data.timeouts[0].team_score == 14


@pytest.mark.skipif(not (CL1A015_PDF.exists() and BM2A002_PDF.exists()), reason="Local FDME archive not present")
def test_archive_loisir_set5_and_forfeit() -> None:
    """Verify Loisir 5-set match, 0h0 non-forfeit score entry, and real 25-0 forfeit detection."""
    parser = FdmeParser()
    loisir = parser.parse_file(CL1A015_PDF)
    assert loisir.played is True
    assert loisir.forfeit is False
    assert loisir.winner == "MEXIMIEUX 1"
    assert loisir.score_final == "2/3"
    assert len(loisir.sets) == 5
    assert loisir.sets[0].left_team_data is not None
    assert loisir.sets[0].left_team_data.services == {1: [25]}

    # BM2A002 has real played sets (16-25, 18-25) with missing clock times (0h0), so NOT a forfeit.
    manual_entry = parser.parse_file(BM2A002_PDF)
    assert manual_entry.played is True
    assert manual_entry.forfeit is False
    assert manual_entry.winner == "MEYZIEU F"

    if CFFA002_PDF.exists():
        forfeit = parser.parse_file(CFFA002_PDF)
        assert forfeit.played is True
        assert forfeit.forfeit is True
