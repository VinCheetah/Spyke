"""Unit tests for LNV (AALNV) pro match acquisition, eScoresheet parsing, ingestion, stats, roles, and API."""

from __future__ import annotations

from typing import Any

import pymupdf
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService, normalize_key
from spyke.application.roles.estimator import PlayerRoleEstimator
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import (
    Echelon,
    RolePlayer,
    Side,
    TypeSanction,
)
from spyke.domain.rules.service_timeline import SetTeamInput, SetTimeline, reconstruct_set_timeline
from spyke.infrastructure.database.models import (
    Base,
    MatchProDataModel,
    MatchStatisticsModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerMatchRoleModel,
    PlayerMatchStatisticsModel,
    PlayerSeasonStatisticsModel,
    TeamSeasonModel,
)
from spyke.infrastructure.ffvb.dto import (
    CompetitionRecord,
    EntityRecord,
    MatchRecord,
    PouleRecord,
)
from spyke.infrastructure.ffvb.parsers.fdme.base import FdmeParser
from spyke.infrastructure.ffvb.validators import is_blank_ffvb_aalnv_template
from spyke.infrastructure.lnv import (
    LnvMatchRef,
    LnvMatchReport,
    LnvPlayerBoxScore,
    LnvRallyAction,
    build_fdme_from_lnv_report,
    clean_lnv_team_name,
    is_lnv_escoresheet_bytes,
    match_ffvb_to_dataproject,
    merge_fdme_with_lnv_report,
    parse_competition_matches,
    parse_competition_phases,
    parse_competition_teams,
    parse_history_competition_ids,
    parse_match_statistics_html,
    parse_play_by_play_html,
    parse_team_roster_positions,
)
from spyke.web.app import create_app


def _draw_panel(
    page: pymupdf.Page,
    *,
    x_cols: tuple[float, float, float, float, float, float],
    y_hdr: float,
    team_letter: str,
    team_name: str,
    flag_sr: str | None,
    formation: dict[int, str],
    services: dict[int, list[int]],
    had_initial_x: bool = False,
    timeouts: list[tuple[int, int]] | None = None,
    subs: list[tuple[int, str, str, str | None]] | None = None,
    round5_plus: bool = False,
) -> None:
    """Render one Synactis eScoresheet panel at exact parser coordinates."""
    y_head = y_hdr - 11.34
    page.insert_text((x_cols[0] - 4.0, y_head + 6.0), team_letter, fontsize=6.5)
    page.insert_text((x_cols[0] + 4.0, y_head + 6.0), team_name, fontsize=6.5)
    if flag_sr in ("S", "R"):
        page.insert_text((x_cols[5] + 34.0, y_head + 6.0), flag_sr, fontsize=6.5)

    romans = ("I", "II", "III", "IV", "V", "VI")
    for idx, rom in enumerate(romans):
        page.insert_text((x_cols[idx] - 2.0, y_hdr + 6.0), rom, fontsize=6.5)
        if idx + 1 in formation:
            page.insert_text((x_cols[idx] - 2.0, y_hdr + 8.5 + 6.0), formation[idx + 1], fontsize=6.5)

    for col_pos, j_in, s1, s2 in subs or []:
        cx = x_cols[col_pos - 1]
        page.insert_text((cx - 2.0, y_hdr + 22.68 + 6.0), j_in, fontsize=6.0)
        page.insert_text((cx - 4.0, y_hdr + 34.02 + 6.0), s1, fontsize=5.8)
        if s2:
            page.insert_text((cx - 4.0, y_hdr + 45.36 + 6.0), s2, fontsize=5.8)

    y_srv_rows = (y_hdr + 53.86, y_hdr + 62.36, y_hdr + 70.87, y_hdr + 79.37)
    if had_initial_x:
        page.insert_text((x_cols[0] - 2.0, y_srv_rows[0] + 6.0), "X", fontsize=6.5)

    # Row labels 5°..8° on overtime panels when requested
    if round5_plus:
        for ri, lbl in enumerate(("5°", "6°", "7°", "8°")):
            page.insert_text((x_cols[0] - 12.0, y_srv_rows[ri] + 6.0), lbl, fontsize=5.5)

    for col_pos, vals in services.items():
        cx = x_cols[col_pos - 1]
        for r_idx, v in enumerate(vals[:4]):
            page.insert_text((cx - 2.5, y_srv_rows[r_idx] + 6.0), str(v), fontsize=6.2)

    for t_idx, (ts, os_) in enumerate(timeouts or []):
        tx = x_cols[5] + 24.0
        ty = y_hdr + 54.0 + t_idx * 12.0
        page.insert_text((tx, ty + 6.0), f"{ts} - {os_}", fontsize=6.0)


def _build_synthetic_lnv_escoresheet_pdf(*, swap_home_away: bool = True) -> bytes:
    """Generate a valid landscape 842x595 Synactis eScoresheet PDF (Set 1 + Set 5 + overtime Set 2)."""
    doc = pymupdf.open()
    page = doc.new_page(width=842.0, height=595.0)

    # Header & Teams
    page.insert_text((20.0, 10.0), "VOLSTAR MASCULINE 1 - SAISON REGULIERE", fontsize=8.0)
    page.insert_text((310.0, 10.0), "D1M001", fontsize=8.0)
    page.insert_text((390.0, 10.0), "01", fontsize=8.0)
    page.insert_text((430.0, 10.0), "11 October 2025", fontsize=8.0)
    page.insert_text((430.0, 20.0), "20.00.00", fontsize=7.5)
    page.insert_text((20.0, 34.0), "PALAIS DES SPORTS PARIS 15", fontsize=7.0)
    page.insert_text((65.0, 44.0), "FRANCE FRA", fontsize=7.0)

    left_letter = "B" if swap_home_away else "A"
    right_letter = "A" if swap_home_away else "B"
    page.insert_text((285.0, 35.0), "PARIS VOLLEY", fontsize=8.0)
    page.insert_text((396.0, 35.0), left_letter, fontsize=8.0)
    page.insert_text((432.0, 35.0), right_letter, fontsize=8.0)
    page.insert_text((452.0, 35.0), "TOURS VOLLEY-BALL", fontsize=8.0)

    # Synactis headers & watermark
    page.insert_text((20.0, 66.0), "Ordre du service", fontsize=6.0)
    page.insert_text((20.0, 122.0), "Rondes de service", fontsize=6.0)
    page.insert_text((100.0, 588.0), "Logiciel réalisé par SYNACTIS - eScoresheet DataVolley", fontsize=6.0)

    # 1) Set 1 (standard 2 panels, 25-20): home_pts=25, away_pts=20
    # Valid alternating rotation progression for Set 1 (6 turns each, ends at 25-20):
    # Start P1 home serves 1..5, away P1 1..4, ... let's construct exact valid round totals:
    # Home starts serving (S), Away has initial X at col 1 and starts serving round 1 at col 2!
    # Wait: simplify to crisp valid progression ending on col 2 (Home reaches 25 on turn 7):
    # Turn1 (H P1): 1..4 (4 pts), Turn2 (A P2): 1..4 (4 pts), Turn3 (H P2): 5..8 (4 pts),
    # Turn4 (A P3): 5..8 (4 pts), Turn5 (H P3): 9..13 (5 pts), Turn6 (A P4): 9..12 (4 pts),
    # Turn7 (H P4): 14..18 (5 pts), Turn8 (A P5): 13..16 (4 pts), Turn9 (H P5): 19..22 (4 pts),
    # Turn10 (A P6): 17..20 (4 pts), Turn11 (H P6): 23..25 (3 pts, final)
    set1_cols_left = (100.0, 118.0, 136.0, 154.0, 172.0, 190.0)
    set1_cols_right = (255.0, 273.0, 291.0, 309.0, 327.0, 345.0)
    h_form1 = {1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"}
    a_form1 = {1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"}
    # Notice home is left panel (letter left_letter), away is right panel (letter right_letter)
    _draw_panel(
        page,
        x_cols=set1_cols_left,
        y_hdr=68.0,
        team_letter=left_letter,
        team_name="PARIS",
        flag_sr="S",
        formation=h_form1,
        services={1: [4], 2: [8], 3: [13], 4: [18], 5: [22], 6: [25]},
        timeouts=[(12, 14)],
        subs=[(3, "7", "15-12", "20-16")],
    )
    _draw_panel(
        page,
        x_cols=set1_cols_right,
        y_hdr=68.0,
        team_letter=right_letter,
        team_name="TOURS",
        flag_sr="R",
        formation=a_form1,
        had_initial_x=True,
        services={2: [4], 3: [8], 4: [12], 5: [16], 6: [20]},
        timeouts=[(10, 13)],
    )

    # 2) Set 2 (overtime 28-26 using 5°..8° markers!):
    set2_cols_left = (446.0, 464.0, 482.0, 500.0, 518.0, 536.0)
    set2_cols_right = (601.0, 619.0, 637.0, 655.0, 673.0, 691.0)
    _draw_panel(
        page,
        x_cols=set2_cols_left,
        y_hdr=68.0,
        team_letter=left_letter,
        team_name="PARIS",
        flag_sr="S",
        formation=h_form1,
        services={1: [5, 28], 2: [10], 3: [15], 4: [20], 5: [24], 6: [26]},
        round5_plus=True,
    )
    _draw_panel(
        page,
        x_cols=set2_cols_right,
        y_hdr=68.0,
        team_letter=right_letter,
        team_name="TOURS",
        flag_sr="R",
        formation=a_form1,
        had_initial_x=True,
        services={2: [5, 26], 3: [10], 4: [15], 5: [20], 6: [25]},
        round5_plus=True,
    )

    # 3) Set 5 (3-panel tiebreak 15-11, Points au changement 8:6 for home(p3)=8, away(p2)=6):
    # Pre-switch home stops at 8 (turns 1..3), post-switch Panel 2 has full progression 3, 6, 8, 12, 15.
    s5_p0 = (100.0, 118.0, 136.0, 154.0, 172.0, 190.0)
    s5_p1 = (255.0, 273.0, 291.0, 309.0, 327.0, 345.0)
    s5_p2 = (440.0, 458.0, 476.0, 494.0, 512.0, 530.0)
    _draw_panel(
        page,
        x_cols=s5_p0,
        y_hdr=245.0,
        team_letter=left_letter,
        team_name="PARIS",
        flag_sr="S",
        formation=h_form1,
        services={1: [3], 2: [6], 3: [8]},
    )
    _draw_panel(
        page,
        x_cols=s5_p1,
        y_hdr=245.0,
        team_letter=right_letter,
        team_name="TOURS",
        flag_sr="R",
        formation=a_form1,
        had_initial_x=True,
        services={2: [3], 3: [6], 4: [9], 5: [11]},
    )
    _draw_panel(
        page,
        x_cols=s5_p2,
        y_hdr=245.0,
        team_letter=left_letter,
        team_name="PARIS",
        flag_sr=None,
        formation=h_form1,
        services={1: [3], 2: [6], 3: [8], 4: [12], 5: [15]},
    )
    page.insert_text((465.0, 266.0), "Points au changement : 8 : 6", fontsize=6.5)

    # Results table (x=414..575, y=455..565)
    # Set numbers at x~475; points A/B at x~458 (A) and x~512 (B).
    # When swapped, A sits on right (away) and B sits on left (home).
    page.insert_text((470.0, 462.0), "Régler", fontsize=6.5)
    set_rows = [
        (1, 20 if swap_home_away else 25, 25 if swap_home_away else 20, 26),
        (2, 26 if swap_home_away else 28, 28 if swap_home_away else 26, 33),
        (5, 11 if swap_home_away else 15, 15 if swap_home_away else 11, 18),
    ]
    for idx, (snum, pa, pb, dur) in enumerate(set_rows):
        ry = 474.0 + idx * 10.0
        wa, wb = (1, 0) if pa > pb else (0, 1)
        page.insert_text((422.0, ry), "1", fontsize=6.0)
        page.insert_text((436.0, ry), "0", fontsize=6.0)
        page.insert_text((446.0, ry), str(wa), fontsize=6.0)
        page.insert_text((458.0, ry), str(pa), fontsize=6.0)
        page.insert_text((474.0, ry), str(snum), fontsize=6.0)
        page.insert_text((490.0, ry), f"{dur}'", fontsize=6.0)
        page.insert_text((512.0, ry), str(pb), fontsize=6.0)
        page.insert_text((526.0, ry), str(wb), fontsize=6.0)
        page.insert_text((538.0, ry), "1", fontsize=6.0)
        page.insert_text((552.0, ry), "1", fontsize=6.0)

    # Totals row
    tot_a = sum(r[1] for r in set_rows)
    tot_b = sum(r[2] for r in set_rows)
    win_a = sum(1 for r in set_rows if r[1] > r[2])
    win_b = sum(1 for r in set_rows if r[2] > r[1])
    page.insert_text((446.0, 508.0), str(win_a), fontsize=6.0)
    page.insert_text((458.0, 508.0), str(tot_a), fontsize=6.0)
    page.insert_text((512.0, 508.0), str(tot_b), fontsize=6.0)
    page.insert_text((526.0, 508.0), str(win_b), fontsize=6.0)

    page.insert_text((420.0, 526.0), "Début", fontsize=6.0)
    page.insert_text((435.0, 536.0), "20.00", fontsize=6.0)
    page.insert_text((485.0, 536.0), "21.25", fontsize=6.0)
    page.insert_text((535.0, 536.0), "01.25", fontsize=6.0)
    page.insert_text((420.0, 550.0), "GAGNANT", fontsize=6.0)
    page.insert_text((462.0, 550.0), "PARIS VOLLEY", fontsize=6.5)

    # Rosters right-hand side (Left roster: 582..705, Right roster: 710..835)
    page.insert_text((605.0, 282.0), "Nom du joueur", fontsize=6.5)
    page.insert_text((735.0, 282.0), "Nom du joueur", fontsize=6.5)

    home_roster = [
        ("1", "DUPONT Jean"),
        ("2", "MARTIN Lucas"),
        ("3", "LEROY Paul"),
        ("4", "MOREAU Tom"),
        ("5", "SIMON Leo"),
        ("6", "LAURENT Hugo"),
        ("7", "PETIT Theo"),
        ("9", "GARNIER Max"),
    ]
    away_roster = [
        ("11", "BERNARD Noah"),
        ("12", "THOMAS Jules"),
        ("13", "ROBERT Nathan"),
        ("14", "RICHARD Ethan"),
        ("15", "DURAND Gabin"),
        ("16", "DUBOIS Liam"),
        ("18", "ROUX Enzo"),
    ]

    for idx, (jer, nm) in enumerate(home_roster):
        ry = 294.0 + idx * 12.0
        page.insert_text((584.0, ry), jer, fontsize=6.5)
        page.insert_text((602.0, ry), nm, fontsize=6.5)
    # Captain curve marker: two separate rounded-corner Bezier drawings for #1 DUPONT Jean
    for cy_arc in (286.0, 294.0):
        sh = page.new_shape()
        sh.draw_bezier((581.0, cy_arc), (582.0, cy_arc - 1.0), (583.0, cy_arc - 1.0), (585.0, cy_arc))
        sh.finish(color=(0, 0, 0), width=0.8)
        sh.commit()

    for idx, (jer, nm) in enumerate(away_roster):
        ry = 294.0 + idx * 12.0
        page.insert_text((712.0, ry), jer, fontsize=6.5)
        page.insert_text((730.0, ry), nm, fontsize=6.5)

    # Libero rows (y=406..445)
    page.insert_text((584.0, 408.0), "LIBERO", fontsize=6.0)
    page.insert_text((712.0, 408.0), "LIBERO", fontsize=6.0)
    page.insert_text((584.0, 420.0), "L", fontsize=6.0)
    page.insert_text((594.0, 420.0), "9", fontsize=6.0)
    page.insert_text((612.0, 420.0), "GARNIER Max", fontsize=6.0)
    page.insert_text((712.0, 420.0), "L", fontsize=6.0)
    page.insert_text((722.0, 420.0), "18", fontsize=6.0)
    page.insert_text((740.0, 420.0), "ROUX Enzo", fontsize=6.0)

    # Officials (y=452..492)
    page.insert_text((584.0, 454.0), "OFFICIELS", fontsize=6.0)
    page.insert_text((712.0, 454.0), "OFFICIELS", fontsize=6.0)
    page.insert_text((584.0, 466.0), "C", fontsize=6.0)
    page.insert_text((602.0, 466.0), "CLEMENT Coach", fontsize=6.0)
    page.insert_text((712.0, 466.0), "AC", fontsize=6.0)
    page.insert_text((730.0, 466.0), "ROGER Adjoint", fontsize=6.0)

    page.insert_text((584.0, 502.0), "SIGNATURES", fontsize=6.0)
    page.insert_text((712.0, 502.0), "SIGNATURES", fontsize=6.0)

    # Sanctions (left box x=0..111, y0 in [386..580]; warning col cx in [0, 11.5))
    page.insert_text((5.0, 398.0), "2", fontsize=6.0)  # Warning jersey #2
    page.insert_text((48.0, 398.0), left_letter, fontsize=6.0)
    page.insert_text((65.0, 398.0), "1", fontsize=6.0)
    page.insert_text((82.0, 398.0), "11-10", fontsize=6.0)

    # Referees (bottom-left APPROBATION table: role x<145, name 145..252, country 252..290, y0 in [460..575])
    page.insert_text((120.0, 474.0), "1°", fontsize=6.0)
    page.insert_text((150.0, 474.0), "ARBITRE Un", fontsize=6.0)
    page.insert_text((258.0, 474.0), "FRA", fontsize=6.0)
    page.insert_text((120.0, 488.0), "2°", fontsize=6.0)
    page.insert_text((150.0, 488.0), "ARBITRE Deux", fontsize=6.0)
    page.insert_text((258.0, 488.0), "FRA", fontsize=6.0)

    # Remarks
    page.insert_text((118.0, 394.0), "Match televise sans incident.", fontsize=6.5)

    return doc.tobytes()


def _reconstruct_dto_set(s: Any) -> SetTimeline:
    """Run canonical ``reconstruct_set_timeline`` on one parsed or rebuilt ``SetRecord``."""
    assert s.left_team_data is not None and s.right_team_data is not None and s.score is not None
    h_pts, a_pts = s.score
    return reconstruct_set_timeline(
        home=SetTeamInput(
            side=Side.HOME,
            formation=s.left_team_data.formation,
            services=s.left_team_data.services,
            timeouts=[(t.team_score, t.opponent_score) for t in s.left_team_data.timeouts],
            had_initial_x=s.left_team_data.had_initial_x,
            first_server=s.left_team_data.first_server,
        ),
        away=SetTeamInput(
            side=Side.AWAY,
            formation=s.right_team_data.formation,
            services=s.right_team_data.services,
            timeouts=[(t.team_score, t.opponent_score) for t in s.right_team_data.timeouts],
            had_initial_x=s.right_team_data.had_initial_x,
            first_server=s.right_team_data.first_server,
        ),
        home_score=h_pts,
        away_score=a_pts,
        first_serving_side=s.first_serving_side,
        court_switch_home_score=s.court_switch_score[0] if s.court_switch_score else None,
        court_switch_away_score=s.court_switch_score[1] if s.court_switch_score else None,
        duration_minutes=s.duration_minutes,
    )


def test_lnv_escoresheet_parser_handles_swapped_orientation_overtime_and_set5() -> None:
    pdf_bytes = _build_synthetic_lnv_escoresheet_pdf(swap_home_away=True)
    assert is_lnv_escoresheet_bytes(pdf_bytes) is True

    fdme = FdmeParser().parse_bytes(pdf_bytes, entity="AALNV", season=Season(2025))
    assert fdme.code == "D1M001"
    assert fdme.entity == "AALNV"
    assert fdme.played is True
    assert fdme.home_sets == 3
    assert fdme.away_sets == 0
    assert len(fdme.team_data) == 2

    home_td, away_td = fdme.team_data[0], fdme.team_data[1]
    assert home_td.team_name == "PARIS VOLLEY"
    assert home_td.is_A_team is False  # B was placed on left
    assert away_td.team_name == "TOURS VOLLEY-BALL"
    assert away_td.is_A_team is True
    assert home_td.captain_jersey == "1"
    assert any(p.jersey == "9" and p.is_libero for p in home_td.players)
    assert any(c.role == "EA" and c.name == "CLEMENT Coach" for c in home_td.coaches)
    assert len(fdme.referees) == 2
    assert len(fdme.sanctions) == 1
    assert fdme.sanctions[0].sanction_type == TypeSanction.AVERTISSEMENT
    assert fdme.sanctions[0].team == left_letter_expected(swap=True)
    assert fdme.remarks == "Match televise sans incident."

    # Validate reconstructed timelines across Set 1, Set 2 (5°..8° overtime), Set 5 (3-panel + switch)
    assert len(fdme.sets) == 3
    for s in fdme.sets:
        if s.number == 5:
            assert s.court_switch_score == (8, 6)
        tl = _reconstruct_dto_set(s)
        assert tl.timeline_valid is True, f"Set {s.number} warnings={tl.warnings}"
        assert tl.warnings == []


def left_letter_expected(*, swap: bool) -> str:
    return "B" if swap else "A"


def test_blank_ffvb_aalnv_template_validator() -> None:
    blank_pdf = b"%PDF-1.4\nFEDERATION FRANCAISE DE VOLLEY\nAALNV\nNombre de joueurs : 0\n0 / 0\n%%EOF\n"
    assert is_lnv_escoresheet_bytes(blank_pdf) is False
    assert is_blank_ffvb_aalnv_template(blank_pdf) is True
    assert is_blank_ffvb_aalnv_template(_build_synthetic_lnv_escoresheet_pdf()) is False


def test_dataproject_html_parsers_matching_merge_and_fallback_build() -> None:
    hist_html = """
    <a href="CompetitionHome.aspx?ID=120">Volstar</a>
    <a href="CompetitionHome.aspx?ID=113">History</a>
    <a href="CompetitionHome.aspx?ID=122">Pro B</a>
    """
    assert parse_history_competition_ids(hist_html) == [113, 120, 122]

    comp_html = """
    <span id="LBL_CompetitionName">Ligue A Féminine 25-26</span>
    <a href="CompetitionMatches.aspx?ID=120&PID=210">Regular</a>
    <a href="CompetitionMatches.aspx?ID=120&PID=211">Playoffs</a>
    <div onclick="window.open('CompetitionTeamDetails.aspx?TeamID=44&ID=120')">PARIS ST-CLOUD</div>
    """
    title, pids = parse_competition_phases(comp_html, 120)
    assert title == "Ligue A Féminine 25-26"
    assert pids == [210, 211]
    teams_map = parse_competition_teams(comp_html, 120)
    assert clean_lnv_team_name("PARIS ST-CLOUD") in teams_map

    roster_html = """
    <div class="rlvI">
      <div onclick="window.location='PlayerDetails.aspx?PlayerID=999'">
        <span>#</span><span>7</span><span>DUPONT Jean</span><span>Passeur</span><span>192</span><span>1998</span>
      </div>
    </div>
    <div class="rlvI">
      <div onclick="window.location='PlayerDetails.aspx?PlayerID=1000'">
        <span>9</span><span>GARNIER Max</span><span>Libéro</span>
      </div>
    </div>
    """
    pos_map = parse_team_roster_positions(roster_html)
    assert pos_map["j:7"]["official_role"] == RolePlayer.PASSEUR.value
    assert pos_map["j:7"]["height_cm"] == 192
    assert pos_map["j:9"]["official_role"] == RolePlayer.LIBERO.value

    matches_html = """
    <div id="Content_Main_RADLIST_Matches_ctrl0_pnlMatch">
      <input id="Content_Main_RADLIST_Matches_ctrl0_HF_MatchDatetime" value="12/10/2025 - 20:00" />
      <span id="Content_Main_RADLIST_Matches_ctrl0_LBL_HomeTeamName">PARIS ST-CLOUD</span>
      <span id="Content_Main_RADLIST_Matches_ctrl0_LBL_GuestTeamName">CHAMALIERES VB</span>
      <input id="Content_Main_RADLIST_Matches_ctrl0_HF_WonSetHome" value="3" />
      <input id="Content_Main_RADLIST_Matches_ctrl0_HF_WonSetGuest" value="0" />
      <a href="MatchStatistics.aspx?mID=5001&ID=120&CID=1&PID=210">Stats</a>
    </div>
    """
    refs = parse_competition_matches(matches_html, comp_id=120, pid=210)
    assert len(refs) == 1
    assert refs[0].match_id == 5001
    assert refs[0].match_date == "2025-10-12"

    matched = match_ffvb_to_dataproject(
        matches=[
            {
                "code": "D1F001",
                "scheduled_date": "2025-10-12",
                "home_name": "ST-CLOUD PARIS",
                "away_name": "CHAMALIERES",
            },
            {"code": "D1F002", "scheduled_date": "2025-10-12", "home_name": "UNKNOWN A", "away_name": "UNKNOWN B"},
        ],
        dp_refs_by_group={
            "F": [
                LnvMatchRef(
                    match_id=5001,
                    comp_id=120,
                    pid=210,
                    cid=1,
                    url="https://lnv-web.dataproject.com/MatchStatistics.aspx?mID=5001&ID=120&CID=1&PID=210",
                    home_team="PARIS ST-CLOUD",
                    away_team="CHAMALIERES VB",
                    match_date="2025-10-12",
                    match_time="20:00",
                    home_sets=3,
                    away_sets=0,
                )
            ]
        },
    )
    assert matched["D1F001"].match_id == 5001
    assert "D1F002" not in matched

    pbp_html = """
    <div id="RLV_PlayByPlay_ctrl0_PlayByPlayRow">
      <span id="x_LBLPointsHome">1</span>
      <span id="x_LBLPointsGuest">0</span>
      <input id="x_HFWinnerHomeNotGuest" value="True" />
      <input id="x_HFPlayerNumber" value="7" />
      <span id="x_LBLPlayerHome">DUPONT Jean</span>
      <span id="x_LBLSkillHome">Service ace</span>
      <input id="x_HFSkill" value="Serve" />
    </div>
    <div id="RLV_PlayByPlay_ctrl1_PlayByPlayRow">
      <span id="x_LBLPointsHome">1</span>
      <span id="x_LBLPointsGuest">1</span>
      <input id="x_HFWinnerHomeNotGuest" value="False" />
      <input id="x_HFPlayerNumber" value="12" />
      <span id="x_LBLPlayerGuest">THOMAS Jules</span>
      <span id="x_LBLSkillGuest">Attaque gagnante</span>
      <input id="x_HFSkill" value="Attack" />
    </div>
    <div id="RLV_PlayByPlay_ctrl2_PlayByPlayRow">
      <span id="x_LBLPointsHome">2</span>
      <span id="x_LBLPointsGuest">1</span>
      <input id="x_HFWinnerHomeNotGuest" value="True" />
      <input id="x_HFPlayerNumber" value="3" />
      <span id="x_LBLPlayerHome">LEROY Paul</span>
      <span id="x_LBLSkillHome">Contre gagnant</span>
      <input id="x_HFSkill" value="Block" />
    </div>
    """
    rallies = parse_play_by_play_html(pbp_html, set_number=1)
    assert len(rallies) == 3
    assert rallies[0].winner_side == "HOME"
    assert rallies[0].skill == "Serve"
    assert rallies[0].player_jersey == "7"
    assert rallies[1].winner_side == "AWAY"
    assert rallies[1].skill == "Attack"

    _radgrid_hdr = """
      <thead>
        <tr>
          <th></th><th></th>
          <th colspan="3">SETS</th>
          <th colspan="3">POINTS</th>
          <th colspan="3">SERVICE</th>
          <th colspan="4">RECEPTION</th>
          <th colspan="5">ATTAQUE</th>
          <th>BLK</th>
        </tr>
        <tr>
          <th>#</th><th>Nom</th>
          <th>1</th><th>2</th><th>3</th>
          <th>Tot</th><th>BP</th><th>G-P</th>
          <th>Tot</th><th>Err</th><th>Ace</th>
          <th>Tot</th><th>Err</th><th>Pos%</th><th>Exc%</th>
          <th>Tot</th><th>Err</th><th>Blk</th><th>Exc</th><th>Exc%</th>
          <th>Pts</th>
        </tr>
      </thead>
    """
    stats_html = f"""
    <input type="hidden" name="__VIEWSTATE" value="abc" />
    <a href="javascript:__doPostBack('ctl00$Content_Main$BtnTabPlayByPlay','')">Points par points</a>
    <span id="Content_Main_LBL_HomeTeam">PARIS VOLLEY</span>
    <span id="Content_Main_LBL_GuestTeam">TOURS VOLLEY</span>
    <span id="Content_Main_LBL_Spectators">Spectateurs : 2150</span>
    <span id="Content_Main_HYL_MostValuePlayer">DUPONT Jean</span>
    <table id="Content_Main_RP_MatchStats_RG_HomeTeam">
      {_radgrid_hdr}
      <tbody>
        <tr><td>7</td><td>DUPONT Jean</td><td>3</td><td>2</td><td></td><td>5</td><td>2</td><td>+3</td>
          <td>12</td><td>1</td><td>2</td><td>0</td><td>0</td><td></td><td></td>
          <td>4</td><td>0</td><td>0</td><td>2</td><td>50%</td><td>1</td></tr>
        <tr><td>3</td><td>LEROY Paul</td><td>1</td><td></td><td>4</td><td>11</td><td>5</td><td>+6</td>
          <td>10</td><td>2</td><td>1</td><td>18</td><td>1</td><td>61%</td><td>39%</td>
          <td>16</td><td>2</td><td>1</td><td>9</td><td>56%</td><td>1</td></tr>
      </tbody>
    </table>
    <table id="Content_Main_RP_MatchStats_RG_GuestTeam">
      {_radgrid_hdr}
      <tbody>
        <tr><td>12</td><td>THOMAS Jules</td><td>6</td><td></td><td>4</td><td>14</td><td>6</td><td>+8</td>
          <td>11</td><td>1</td><td>1</td><td>20</td><td>2</td><td>50%</td><td>25%</td>
          <td>22</td><td>3</td><td>2</td><td>12</td><td>55%</td><td>1</td></tr>
      </tbody>
    </table>
    """
    parsed_rep = parse_match_statistics_html(
        stats_html,
        match_id=5001,
        comp_id=120,
        cid=1,
        pid=210,
        url="https://lnv-web.dataproject.com/MatchStatistics.aspx?mID=5001",
    )
    assert parsed_rep.spectators == 2150
    assert parsed_rep.mvp_name == "DUPONT Jean"
    assert parsed_rep.home_players[0].starter_sets == {1: "3", 2: "2"}
    assert parsed_rep.home_players[1].rec_pos_pct == 61.0

    # Fallback FDME reconstruction from Points par points + starting lineups (without PDF!)
    report = LnvMatchReport(
        match_id=5001,
        comp_id=120,
        home_team_name="PARIS VOLLEY",
        away_team_name="TOURS VOLLEY",
        home_sets=1,
        away_sets=0,
        set_scores={"1": [2, 1]},
        set_durations={"1": 4},
        spectators=2150,
        mvp_name="DUPONT Jean",
        referees=["ARBITRE Un", "ARBITRE Deux"],
        home_players=[
            LnvPlayerBoxScore(
                jersey="1", name="P1", starter_sets={1: "1"}, official_role=RolePlayer.RECEPTIONNEUR_ATTAQUANT.value
            ),
            LnvPlayerBoxScore(jersey="2", name="P2", starter_sets={1: "2"}),
            LnvPlayerBoxScore(jersey="3", name="P3", starter_sets={1: "3"}),
            LnvPlayerBoxScore(jersey="4", name="P4", starter_sets={1: "4"}),
            LnvPlayerBoxScore(jersey="5", name="P5", starter_sets={1: "5"}),
            LnvPlayerBoxScore(jersey="6", name="P6", starter_sets={1: "6"}),
        ],
        away_players=[
            LnvPlayerBoxScore(jersey="11", name="A1", starter_sets={1: "1"}),
            LnvPlayerBoxScore(jersey="12", name="A2", starter_sets={1: "2"}),
            LnvPlayerBoxScore(jersey="13", name="A3", starter_sets={1: "3"}),
            LnvPlayerBoxScore(jersey="14", name="A4", starter_sets={1: "4"}),
            LnvPlayerBoxScore(jersey="15", name="A5", starter_sets={1: "5"}),
            LnvPlayerBoxScore(jersey="16", name="A6", starter_sets={1: "6"}),
        ],
        rallies_by_set={"1": rallies},
    )
    rebuilt_fdme = build_fdme_from_lnv_report(
        report,
        match_code="D1M001",
        season=Season(2025),
        match_date="2025-10-11",
        match_time="20:00",
    )
    assert rebuilt_fdme is not None
    assert len(rebuilt_fdme.sets) == 1
    s1 = rebuilt_fdme.sets[0]
    tl = _reconstruct_dto_set(s1)
    assert tl.timeline_valid is True

    # Merge enriches FDME player diacritics / durations
    report.home_players[0].name = "DUPONT Jean-René"
    merged = merge_fdme_with_lnv_report(rebuilt_fdme, report)
    assert merged.sets[0].duration_minutes == 4


def test_lnv_full_stack_ingestion_dedup_stats_roles_and_web_api() -> None:
    """Verify licensed person dedup, MatchProDataModel, stats pro metrics, LNV roles, and FastAPI payloads."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    sea = Season(2025)
    # 1) Pre-seed a uniquely licensed DUPONT Jean AND two homonymous MARTIN Lucas persons (to test no over-collapse)
    with Session(engine) as s:
        s.add_all(
            [
                PersonModel(licence="1234567", full_name="DUPONT Jean", normalized_name=normalize_key("DUPONT Jean")),
                PersonModel(licence="9000001", full_name="MARTIN Lucas", normalized_name=normalize_key("MARTIN Lucas")),
                PersonModel(licence="9000002", full_name="MARTIN Lucas", normalized_name=normalize_key("MARTIN Lucas")),
            ]
        )
        s.commit()

    # 2) Build synthetic FDME from eScoresheet PDF + LnvMatchReport enrichment
    fdme = FdmeParser().parse_bytes(
        _build_synthetic_lnv_escoresheet_pdf(swap_home_away=True), entity="AALNV", season=sea
    )
    lnv_rep = LnvMatchReport(
        match_id=8801,
        comp_id=120,
        pid=210,
        cid=1,
        url="https://lnv-web.dataproject.com/MatchStatistics.aspx?mID=8801",
        scoresheet_pdf_url="https://lnv-web.dataproject.com/esfiles/D1M001.pdf",
        datavolley_pdf_url="https://lnv-web.dataproject.com/dvfiles/D1M001.pdf",
        match_code="D1M001",
        home_team_name="PARIS VOLLEY",
        away_team_name="TOURS VOLLEY-BALL",
        home_sets=3,
        away_sets=0,
        set_scores={"1": [25, 20], "2": [28, 26], "5": [15, 11]},
        set_durations={"1": 26, "2": 33, "5": 18},
        partial_scores={"1": ["8-5", "16-12", "21-17"], "5": ["8-6"]},
        spectators=2450,
        mvp_name="DUPONT Jean",
        home_players=[
            LnvPlayerBoxScore(
                jersey="1",
                name="DUPONT Jean",
                official_position="Passeur",
                official_role=RolePlayer.PASSEUR.value,
                points_total=6,
                break_points=3,
                gain_loss=4,
                serve_total=15,
                serve_errors=1,
                serve_aces=2,
                att_total=4,
                att_points=3,
                att_pct=75.0,
                block_points=1,
                per_set={"1": {"points": 3, "serve_ace": 1}, "2": {"points": 3, "serve_ace": 1}},
            ),
            LnvPlayerBoxScore(
                jersey="3",
                name="LEROY Paul",
                official_position="Récept.-Attaq.",
                official_role=RolePlayer.RECEPTIONNEUR_ATTAQUANT.value,
                points_total=18,
                break_points=7,
                gain_loss=10,
                serve_total=14,
                serve_errors=2,
                serve_aces=1,
                rec_total=22,
                rec_errors=1,
                rec_pos_pct=64.0,
                rec_exc_pct=41.0,
                att_total=28,
                att_errors=2,
                att_blocked=1,
                att_points=15,
                att_pct=53.6,
                block_points=2,
            ),
        ],
        away_players=[
            LnvPlayerBoxScore(
                jersey="12",
                name="THOMAS Jules",
                official_position="Pointu",
                official_role=RolePlayer.POINTU.value,
                points_total=19,
                break_points=6,
                gain_loss=9,
                att_total=36,
                att_errors=4,
                att_blocked=2,
                att_points=17,
                att_pct=47.2,
                block_points=2,
            ),
        ],
        rallies_by_set={
            "1": [
                LnvRallyAction(
                    set_number=1,
                    rally_id=1,
                    home_score=1,
                    away_score=0,
                    winner_side="HOME",
                    team_flag="*",
                    player_jersey="1",
                    player_name="DUPONT Jean",
                    skill="Serve",
                    skill_type=None,
                    action_text="Ace",
                )
            ]
        },
    )

    dataset = IngestionDataset(
        entities=[EntityRecord(code_ffvb="AALNV", name="Ligue Nationale de Volley", entity_type=Echelon.NATIONAL)],
        competitions=[
            CompetitionRecord(
                name="MARMARA SPIKELIGUE",
                entity_code="AALNV",
                season_start=2025,
                pools=[PouleRecord(name="VOLSTAR MASCULINE 1", code="D1M")],
            )
        ],
        matches=[
            MatchRecord(
                code="D1M001",
                entity="AALNV",
                season=sea,
                a_team="PARIS VOLLEY",
                b_team="TOURS VOLLEY-BALL",
                a_club_code="0750001",
                b_club_code="0370001",
                score=("3", "0"),
                sets=[(25, 20), (28, 26), (15, 11)],
                date="2025-10-11",
                time="20:00",
                journee="01",
            )
        ],
        fdmes={("2025/2026", "AALNV", "D1M001"): fdme},
        lnv_reports={("2025/2026", "D1M001"): lnv_rep},
    )

    with Session(engine) as s:
        report = SpykeIngestionService(s).ingest(dataset, import_type="lnv_test")
        assert report.counts["pro_data"] == 1
        assert report.counts["matches"] == 1

        # Unique licensed DUPONT Jean linked without duplicate PersonModel;
        # homonyms MARTIN Lucas are NOT collapsed onto 9000001/9000002.
        dupont = s.scalar(select(PersonModel).where(PersonModel.licence == "1234567"))
        assert dupont is not None
        assert (
            s.scalar(
                select(PersonModel).where(
                    PersonModel.normalized_name == normalize_key("DUPONT Jean"),
                    PersonModel.id != dupont.id,
                )
            )
            is None
        )
        martins = list(
            s.scalars(select(PersonModel).where(PersonModel.normalized_name == normalize_key("MARTIN Lucas"))).all()
        )
        assert len(martins) == 3

        pro_row = s.scalar(select(MatchProDataModel))
        assert pro_row is not None
        assert pro_row.spectators == 2450
        assert pro_row.mvp_person_id == dupont.id

        # Run role estimator explicitly too (uses official LNV positions + scouting profile)
        PlayerRoleEstimator(s).estimate_all()
        s.commit()

        dupont_mr = s.scalar(select(PlayerMatchRoleModel).where(PlayerMatchRoleModel.person_id == dupont.id))
        assert dupont_mr is not None
        assert dupont_mr.estimated_role == RolePlayer.PASSEUR

        # Check statistics pro payloads persisted across tables
        ms = s.scalar(select(MatchStatisticsModel))
        assert ms is not None and ms.metrics.get("pro", {}).get("spectators") == 2450
        pms_dupont = s.scalar(
            select(PlayerMatchStatisticsModel).where(PlayerMatchStatisticsModel.person_id == dupont.id)
        )
        assert pms_dupont is not None and pms_dupont.metrics.get("pro", {}).get("is_mvp") is True
        pss_dupont = s.scalar(
            select(PlayerSeasonStatisticsModel).where(PlayerSeasonStatisticsModel.person_id == dupont.id)
        )
        assert pss_dupont is not None and pss_dupont.metrics.get("pro", {}).get("mvp_count") == 1
        pcs_dupont = s.scalar(
            select(PlayerCareerStatisticsModel).where(PlayerCareerStatisticsModel.person_id == dupont.id)
        )
        assert pcs_dupont is not None and pcs_dupont.metrics.get("pro", {}).get("serve_aces") == 2

        match_id = pro_row.match_id
        dupont_id = dupont.id
        ts_home = s.scalar(select(TeamSeasonModel).where(TeamSeasonModel.name == "PARIS VOLLEY"))
        assert ts_home is not None
        ts_home_id = ts_home.id

    app = create_app(engine=engine)
    client: Any = TestClient(app)

    # Match Detail API
    md = client.get(f"/api/matches/{match_id}").json()
    assert md["match"]["has_pro_stats"] is True
    assert md["match"]["spectators"] == 2450
    assert md["match"]["mvp_person_id"] == dupont_id
    assert md["home_stats"]["pro"]["points_total"] == 24
    assert md["sets"][0]["partial_scores"] == ["8-5", "16-12", "21-17"]
    rally_1 = next(
        ev
        for ev in md["sets"][0]["events"]
        if ev["type"] == "RALLY" and ev["home_score"] == 1 and ev["away_score"] == 0
    )
    assert rally_1["pro_action"]["action_text"] == "Ace"
    assert rally_1["pro_action"]["player_jersey"] == "1"
    link_urls = [it["url"] for it in md["ffvb_links"]["items"]]
    assert "https://lnv-web.dataproject.com/MatchStatistics.aspx?mID=8801" in link_urls
    assert "https://lnv-web.dataproject.com/esfiles/D1M001.pdf" in link_urls

    # Player-Match Detail API
    pmd = client.get(f"/api/matches/{match_id}/players/{dupont_id}").json()
    assert pmd["stats"]["pro"]["is_mvp"] is True
    assert pmd["stats"]["pro"]["per_set"]["1"]["serve_ace"] == 1

    # Player Detail API
    pd = client.get(f"/api/players/{dupont_id}").json()
    assert pd["filtered_summary"]["pro"]["mvp_count"] == 1
    assert pd["seasons"][0]["pro"]["official_position"] == "Passeur"
    assert pd["matches"][0]["pro"]["is_mvp"] is True

    # Team Detail API
    td = client.get(f"/api/teams/{ts_home_id}").json()
    assert td["season_stats"]["pro"]["points_total"] == 24
    dupont_roster_row = next(r for r in td["roster"] if r["person_id"] == dupont_id)
    assert dupont_roster_row["pro"]["mvp_count"] == 1


def test_lnv_fallback_rally_reconstruction_rotations_and_broken_winner_flag() -> None:
    """Verify multi-rotation service reconstruction when DataProject winner flags are broken."""

    def _build_rallies(set_num: int, runs: list[tuple[str, int]], first_flag: str) -> list[LnvRallyAction]:
        rallies: list[LnvRallyAction] = []
        h, a = 0, 0
        rid = 1
        for side, count in runs:
            for _ in range(count):
                if side == "HOME":
                    h += 1
                else:
                    a += 1
                rallies.append(
                    LnvRallyAction(
                        set_number=set_num,
                        rally_id=rid,
                        home_score=h,
                        away_score=a,
                        # Simulate DataProject bug where HFWinnerHomeNotGuest is always "False"
                        winner_side="AWAY",
                        team_flag=first_flag if rid == 1 else ("*" if side == "HOME" else "a"),
                        player_jersey="7" if side == "HOME" else "9",
                        player_name="PLAYER" if side == "HOME" else "GUEST",
                        skill="Attack",
                        skill_type=None,
                        action_text="Attaque gagnante",
                    )
                )
                rid += 1
        return rallies

    set1_runs = [
        ("HOME", 2),
        ("AWAY", 1),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 1),
        ("AWAY", 2),
        ("HOME", 3),
        ("AWAY", 1),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 1),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 1),
        ("HOME", 3),
        ("AWAY", 2),
        ("HOME", 4),
    ]
    set2_runs = [
        ("AWAY", 2),
        ("HOME", 1),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 1),
        ("HOME", 2),
        ("AWAY", 3),
        ("HOME", 1),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 1),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 2),
        ("AWAY", 2),
        ("HOME", 1),
        ("AWAY", 3),
        ("HOME", 2),
        ("AWAY", 4),
    ]

    report = LnvMatchReport(
        match_id=999001,
        match_code="D1M999",
        home_team_name="TEAM HOME",
        away_team_name="TEAM AWAY",
        home_sets=1,
        away_sets=1,
        set_scores={"1": [25, 16], "2": [16, 25]},
        set_durations={"1": 24, "2": 25},
        home_players=[
            LnvPlayerBoxScore(jersey=str(i), name=f"HOME {i}", starter_sets={1: str(i), 2: str(i)}) for i in range(1, 7)
        ],
        away_players=[
            LnvPlayerBoxScore(jersey=str(i + 10), name=f"AWAY {i}", starter_sets={1: str(i), 2: str(i)})
            for i in range(1, 7)
        ],
        rallies_by_set={
            "1": _build_rallies(1, set1_runs, "*"),
            "2": _build_rallies(2, set2_runs, "a"),
        },
    )

    fdme = build_fdme_from_lnv_report(
        report,
        match_code="D1M999",
        season=Season(2026),
    )
    assert len(fdme.sets) == 2

    s1, s2 = fdme.sets[0], fdme.sets[1]
    assert s1.first_serving_side == Side.HOME
    assert s1.left_team_data is not None and s1.right_team_data is not None
    # Receiving side (AWAY) must begin serving at column 2 (not 3) and wrap past col 6 back into col 2.
    assert sorted(s1.right_team_data.services.keys()) == [1, 2, 3, 4, 5, 6]
    assert s1.right_team_data.services[2][0] == 1
    assert len(s1.right_team_data.services[2]) == 2
    assert len(s1.left_team_data.services[1]) == 2

    tl1 = _reconstruct_dto_set(s1)
    assert tl1.timeline_valid is True
    assert tl1.warnings == []
    assert len(tl1.iter_rallies()) == 41

    assert s2.first_serving_side == Side.AWAY
    assert s2.left_team_data is not None and s2.right_team_data is not None
    assert sorted(s2.left_team_data.services.keys()) == [1, 2, 3, 4, 5, 6]
    assert s2.left_team_data.services[2][0] == 1
    assert len(s2.left_team_data.services[2]) == 2

    tl2 = _reconstruct_dto_set(s2)
    assert tl2.timeline_valid is True
    assert tl2.warnings == []
    assert len(tl2.iter_rallies()) == 41


def test_dataproject_attack_exc_dot_and_url_cleanup() -> None:
    """Ensure ``Exc.`` vs ``% Exc.`` headers map to att_points/att_pct and ``&#39;;`` is stripped from match URLs."""
    comp_html = (
        '<div id="RADLIST_Matches">'
        '<input id="RADLIST_Matches_ctrl0_HF_MatchDatetime" value="03/10/2026 - 20:00" />'
        '<span id="RADLIST_Matches_ctrl0_LBL_HomeTeamName">VBC CHAMALIERES</span>'
        '<span id="RADLIST_Matches_ctrl0_LBL_GuestTeamName">SAINT DIE VB</span>'
        '<input id="RADLIST_Matches_ctrl0_HF_WonSetHome" value="3" />'
        '<input id="RADLIST_Matches_ctrl0_HF_WonSetGuest" value="2" />'
        '<div onclick="window.location.href=&#39;MatchStatistics.aspx?'
        'mID=9613&amp;ID=135&amp;CID=316&amp;PID=193&amp;type=LegList&#39;;">Stats</div>'
        "</div>"
    )
    refs = parse_competition_matches(comp_html, comp_id=135, pid=193)
    assert len(refs) == 1
    assert refs[0].url == (
        "https://lnv-web.dataproject.com/MatchStatistics.aspx?mID=9613&ID=135&CID=316&PID=193&type=LegList"
    )

    stats_html = """
    <div id="RG_HomeTeam">
      <table class="rgMasterTable">
        <thead>
          <tr>
            <th></th><th></th><th colspan="2">POINTS</th>
            <th colspan="5">Attaque</th><th colspan="1">BLK</th>
          </tr>
          <tr>
            <th></th><th></th><th>Tot</th><th>BP</th>
            <th>Tot</th><th>Err</th><th>Blk</th><th>Exc.</th><th>% Exc.</th><th>Pts</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>1</td><td>WILLIAMS KAYLA</td><td>13</td><td>9</td>
            <td>20</td><td>2</td><td>2</td><td>8</td><td>40 %</td><td>3</td>
          </tr>
        </tbody>
      </table>
    </div>
    """
    parsed = parse_match_statistics_html(stats_html, match_id=9613)
    assert len(parsed.home_players) == 1
    p = parsed.home_players[0]
    assert p.points_total == 13
    assert p.att_total == 20
    assert p.att_errors == 2
    assert p.att_blocked == 2
    assert p.att_points == 8
    assert p.att_pct == 40.0
    assert p.block_points == 3
