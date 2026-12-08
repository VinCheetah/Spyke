"""Unit and archive tests for chronological service-order timeline reconstruction."""

from __future__ import annotations

from pathlib import Path

import pytest

from spyke.application.statistics.queries import analyze_fdme_record
from spyke.domain.enums import Side
from spyke.domain.rules.service_timeline import (
    SetTeamInput,
    SubstitutionInput,
    TimeoutInput,
    reconstruct_set_timeline,
)
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser

SMAA002_PDF = Path("data/archive/fdme/2026-2027/PTRA69/SMA/SMAA002.pdf")
SMAA010_PDF = Path("data/archive/fdme/2026-2027/PTRA69/SMA/SMAA010.pdf")


def test_reconstruct_6x6_with_substitutions_and_timeout_impact() -> None:
    """Verify exact score progression, dynamic sub server attribution, and timeout effectiveness."""
    # Set to 15 (short 6x6 test): HOME serves first.
    # T0 H P1 (#10): 0-0 -> 2-0 (2 BP)
    # T1 A P2 (#22): 2-1 -> 4-1 (3 BP); HOME calls TO at (2, 3) -> AWAY scores 1 more (4-1) -> NOT stopped
    # T2 H P2 (#11): 3-4 -> 3-4 (0 BP)
    # T3 A P3 (#23): 3-5 -> 8-5 (3 BP); HOME subs #99 in for #10 at P1 at (3, 6)
    # T4 H P3 (#12): 4-8 -> 10-8 (6 BP)
    # T5 A P4 (#24): 10-9 -> 10-9 (0 BP)
    # T6 H P4 (#13): 11-9 -> 15-9 (4 BP, won on serve!)
    home = SetTeamInput(
        side=Side.HOME,
        formation={1: "10", 2: "11", 3: "12", 4: "13", 5: "14", 6: "15"},
        player_ids={1: 101, 2: 102, 3: 103, 4: 104, 5: 105, 6: 106},
        services={1: [2], 2: [3], 3: [10], 4: [15]},
        first_server=True,
        substitutions=[
            SubstitutionInput(
                side=Side.HOME,
                position=1,
                player_in_jersey="99",
                player_out_jersey="10",
                player_in_id=199,
                player_out_id=101,
                team_score=3,
                opponent_score=6,
            )
        ],
        timeouts=[
            TimeoutInput(side=Side.HOME, team_score=2, opponent_score=3),
        ],
    )
    away = SetTeamInput(
        side=Side.AWAY,
        formation={1: "21", 2: "22", 3: "23", 4: "24", 5: "25", 6: "26"},
        player_ids={1: 201, 2: 202, 3: 203, 4: 204, 5: 205, 6: 206},
        services={2: [4], 3: [8], 4: [9]},
        first_server=False,
        had_initial_x=True,
        timeouts=[
            TimeoutInput(side=Side.AWAY, team_score=8, opponent_score=10),
        ],
    )

    tl = reconstruct_set_timeline(
        home,
        away,
        home_score=15,
        away_score=9,
        first_serving_side=Side.HOME,
    )
    assert tl.timeline_valid is True
    assert tl.warnings == []
    assert tl.rotation_size == 6
    assert len(tl.turns) == 7

    assert tl.turns[0].server_person_id == 101
    assert tl.turns[0].break_points == 2
    assert tl.turns[0].serves_attempted == 3
    assert tl.turns[0].service_run == 3
    # 0-BP turn (T2 H P2: 3-4 -> 3-4) still realizes 1 serve!
    assert tl.turns[2].break_points == 0
    assert tl.turns[2].serves_attempted == 1
    assert tl.turns[2].service_run == 1

    rallies = tl.iter_rallies()
    assert len(rallies) == 24
    assert rallies[-1].end_home == 15 and rallies[-1].end_away == 9

    assert tl.turns[6].won_set_on_serve is True
    assert tl.turns[6].break_points == 4
    assert tl.turns[6].serves_attempted == 4
    assert tl.turns[6].service_run == 4

    # Timeout evaluations: HOME TO at (2, 3) happened while AWAY went 2-1 -> 4-1 (1 pt after -> False)
    # AWAY TO at (8, 10) happened at end of HOME's T4 (10-8) -> 0 pts after -> True
    assert len(tl.timeout_evaluations) == 2
    assert tl.timeout_evaluations[0].stopped_opponent_run is False
    assert tl.timeout_evaluations[0].opponent_points_after_on_turn == 1
    assert tl.timeout_evaluations[1].stopped_opponent_run is True
    assert tl.timeout_evaluations[1].opponent_points_after_on_turn == 0


def test_reconstruct_sideout_win_terminal_marker() -> None:
    """Winning a set on opponent's service error records a 0-serve terminal rotation marker."""
    home = SetTeamInput(
        side=Side.HOME,
        formation={1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"},
        services={1: [3, 24], 2: [6, 25], 3: [10], 4: [14], 5: [18], 6: [22]},
        first_server=True,
    )
    away = SetTeamInput(
        side=Side.AWAY,
        formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
        services={1: [19], 2: [3, 20], 3: [6], 4: [10], 5: [14], 6: [17]},
        first_server=False,
        had_initial_x=True,
    )
    tl = reconstruct_set_timeline(home, away, home_score=25, away_score=20, first_serving_side=Side.HOME)
    assert tl.timeline_valid is True
    assert tl.is_summary_only is False
    last = tl.turns[-1]
    assert last.side == Side.HOME
    assert last.break_points == 0
    assert last.serves_attempted == 0
    assert last.service_run == 0
    assert last.won_set_on_serve is False
    assert last.is_actual_serve_turn is False


def test_detect_summary_only_and_invalid_duration_sets() -> None:
    """Summary-only FDME sheets (e.g. 0-0 -> 18-0 -> 18-25) are flagged and excluded."""
    # Case 1: Classic summary-only entry 0-0 -> 18-0 -> 18-25
    h1 = SetTeamInput(
        side=Side.HOME,
        formation={1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"},
        services={1: [18]},
        first_server=True,
    )
    a1 = SetTeamInput(
        side=Side.AWAY,
        formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
        services={1: [0], 2: [25]},
        first_server=False,
        had_initial_x=True,
    )
    tl1 = reconstruct_set_timeline(
        h1, a1, home_score=18, away_score=25, first_serving_side=Side.HOME, duration_minutes=2
    )
    assert tl1.timeline_valid is False
    assert tl1.is_summary_only is True
    assert tl1.duration_valid is False
    assert any(w.startswith("summary_only_flow:") for w in tl1.warnings)

    # Case 2: 25-20 entered with only 2 actual serve turns
    h2 = SetTeamInput(
        side=Side.HOME,
        formation={1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"},
        services={1: [24], 2: [25]},
        first_server=True,
    )
    a2 = SetTeamInput(
        side=Side.AWAY,
        formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
        services={2: [20]},
        first_server=False,
        had_initial_x=True,
    )
    tl2 = reconstruct_set_timeline(h2, a2, home_score=25, away_score=20, first_serving_side=Side.HOME)
    assert tl2.timeline_valid is False
    assert tl2.is_summary_only is True

    # Case 3: Real turn-by-turn set with typo duration (1825 min) keeps timeline_valid=True, sets duration_valid=False
    h3 = SetTeamInput(
        side=Side.HOME,
        formation={1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"},
        services={1: [3, 24], 2: [6, 25], 3: [10], 4: [14], 5: [18], 6: [22]},
        first_server=True,
    )
    a3 = SetTeamInput(
        side=Side.AWAY,
        formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
        services={1: [19], 2: [3, 20], 3: [6], 4: [10], 5: [14], 6: [17]},
        first_server=False,
        had_initial_x=True,
    )
    tl3 = reconstruct_set_timeline(
        h3, a3, home_score=25, away_score=20, first_serving_side=Side.HOME, duration_minutes=1825
    )
    assert tl3.timeline_valid is True
    assert tl3.is_summary_only is False
    assert tl3.duration_valid is False


def test_reconstruct_4x4_rotation_wrapping() -> None:
    """In 4x4 format, columns 5 and 6 wrap cleanly back to starting positions 1 and 2."""
    home = SetTeamInput(
        side=Side.HOME,
        formation={1: "1", 2: "2", 3: "3", 4: "4"},
        player_ids={1: 11, 2: 12, 3: 13, 4: 14},
        services={1: [2], 2: [5], 3: [8], 4: [12], 5: [18], 6: [25]},
        first_server=True,
    )
    away = SetTeamInput(
        side=Side.AWAY,
        formation={1: "5", 2: "6", 3: "7", 4: "8"},
        player_ids={1: 21, 2: 22, 3: 23, 4: 24},
        services={2: [3], 3: [6], 4: [9], 5: [14], 6: [19]},
        first_server=False,
        had_initial_x=True,
    )
    tl = reconstruct_set_timeline(home, away, home_score=25, away_score=19, first_serving_side=Side.HOME)
    assert tl.timeline_valid is True
    assert tl.rotation_size == 4
    home_turns = [t for t in tl.turns if t.side == Side.HOME]
    assert [t.rotation_pos for t in home_turns] == [1, 2, 3, 4, 1, 2]
    assert [t.server_person_id for t in home_turns] == [11, 12, 13, 14, 11, 12]


def test_reconstruct_detects_inconsistent_manual_sheet() -> None:
    """Manual sheets with missing/inconsistent turns flag timeline_valid=False with explicit warnings."""
    home = SetTeamInput(side=Side.HOME, formation={1: "1"}, services={1: [25]}, first_server=True)
    away = SetTeamInput(side=Side.AWAY, formation={1: "2"}, services={}, first_server=False)
    tl = reconstruct_set_timeline(home, away, home_score=25, away_score=18, first_serving_side=Side.HOME)
    assert tl.timeline_valid is False
    assert "missing_service_turns" in tl.warnings


@pytest.mark.skipif(not (SMAA002_PDF.exists() and SMAA010_PDF.exists()), reason="Local FDME archive not present")
def test_archive_real_matches_full_timeline_analysis() -> None:
    """All sets of SMAA002 and SMAA010 reconstruct 100% accurately from real FDME PDFs."""
    parser = FdmeParser()
    for path in (SMAA002_PDF, SMAA010_PDF):
        rec = parser.parse_file(path)
        an = analyze_fdme_record(rec)
        assert an.all_timelines_valid is True
        assert an.timeline_valid_sets == len(rec.sets)
        assert an.home_team.break_points > 0
        assert an.away_team.break_points > 0


def test_timeout_rating_decay_and_boundaries() -> None:
    """Timeout ratings reflect decayed post-vs-pre momentum shifts and handle start/end boundaries cleanly."""
    from spyke.domain.rules.service_timeline import RallyEvent, _compute_timeout_rating

    def _mk_rallies(winners: list[Side]) -> list[RallyEvent]:
        return [
            RallyEvent(
                rally_index=i + 1,
                turn_index=0,
                serving_side=Side.HOME,
                receiving_side=Side.AWAY,
                serving_rotation_pos=1,
                receiving_rotation_pos=1,
                server_person_id=None,
                server_jersey=None,
                start_home=0,
                start_away=0,
                end_home=0,
                end_away=0,
                winner_side=w,
                is_break_point=w == Side.HOME,
                is_sideout=w == Side.AWAY,
                serve_number_in_turn=1,
            )
            for i, w in enumerate(winners)
        ]

    # Case 1: Team loses 4 points in a row (F,F,F,F), calls timeout, then wins 5 points (T,T,T,T,T) -> high > 7.5
    r_good = _mk_rallies(
        [Side.AWAY, Side.AWAY, Side.AWAY, Side.AWAY, Side.HOME, Side.HOME, Side.HOME, Side.HOME, Side.HOME]
    )
    rating_good, pre_g, post_g, delta_g = _compute_timeout_rating(r_good, 4, Side.HOME)
    assert rating_good is not None and rating_good > 7.5
    assert pre_g == 0.0 and post_g == 100.0 and delta_g is not None and delta_g > 85.0

    # Case 2: Team was winning, calls timeout, then loses -> rating < 3.0
    r_bad = _mk_rallies([Side.HOME, Side.HOME, Side.HOME, Side.HOME, Side.AWAY, Side.AWAY, Side.AWAY, Side.AWAY])
    rating_bad, pre_b, post_b, delta_b = _compute_timeout_rating(r_bad, 4, Side.HOME)
    assert rating_bad is not None and rating_bad < 3.0
    assert pre_b == 100.0 and post_b == 0.0 and delta_b is not None and delta_b < -85.0

    # Case 2b: Exponential decay - immediate wins right after timeout score higher than distant wins
    r_near = _mk_rallies([Side.AWAY, Side.AWAY, Side.HOME, Side.HOME, Side.AWAY, Side.AWAY])
    r_far = _mk_rallies([Side.AWAY, Side.AWAY, Side.AWAY, Side.AWAY, Side.HOME, Side.HOME])
    rating_near, _, _, _ = _compute_timeout_rating(r_near, 2, Side.HOME)
    rating_far, _, _, _ = _compute_timeout_rating(r_far, 2, Side.HOME)
    assert rating_near is not None and rating_far is not None and rating_near > rating_far

    # Case 3: Start of set (0-0 -> to_tot=0) falls back to 50.0 pre-trend neutral prior
    r_start = _mk_rallies([Side.HOME, Side.HOME, Side.HOME, Side.AWAY])
    rating_start, pre_s, post_s, delta_s = _compute_timeout_rating(r_start, 0, Side.HOME)
    assert rating_start is not None and rating_start > 5.0
    assert pre_s == 50.0 and post_s is not None and delta_s is not None

    # Case 4: End of set (0 points remain after timeout) returns None tuple
    rating_none, pre_n, post_n, delta_n = _compute_timeout_rating(r_start, 4, Side.HOME)
    assert rating_none is None and pre_n is None and post_n is None and delta_n is None

    # Case 5: Only 1 rally remains after timeout -> damped closer to 5.0 than a full 5-rally run
    r_tail = _mk_rallies([Side.AWAY, Side.AWAY, Side.AWAY, Side.AWAY, Side.HOME])
    rating_tail, _, _, _ = _compute_timeout_rating(r_tail, 4, Side.HOME)
    assert rating_tail is not None
    assert 5.0 < rating_tail < rating_good
