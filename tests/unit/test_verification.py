"""Unit and integration tests for FDME completeness verification and chronological match replay."""

from __future__ import annotations

import importlib.util
import json
import random
import subprocess
import sys
import threading
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from spyke.application.statistics.verification import build_match_replay
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RoleReferee, Side, TypeSanction
from spyke.infrastructure.ffvb.dto import (
    FdmeRecord,
    PlayerRecord,
    RefereeRecord,
    ReplacementRecord,
    SanctionRecord,
    SetRecord,
    TeamDataRecord,
    TeamSetDataRecord,
    TimeoutRecord,
)
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser

SMAA010_PDF = Path("data/archive/fdme/2026-2027/PTRA69/SMA/SMAA010.pdf")


def _sample_fdme_record() -> FdmeRecord:
    home_players = [
        PlayerRecord(jersey=str(i), name=f"HOME_{i}", licence=f"100{i}", is_captain=(i == 1))
        for i in range(1, 8)
    ]
    away_players = [
        PlayerRecord(jersey=str(10 + i), name=f"AWAY_{10 + i}", licence=f"200{i}", is_captain=(i == 1))
        for i in range(1, 8)
    ]

    set1_home = TeamSetDataRecord(
        is_A_team=True,
        formation={1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"},
        first_server=True,
        points=15,
        won=True,
        services={1: [2], 2: [3], 3: [10], 4: [15]},
        final_service_position=4,
        timeouts=[TimeoutRecord(team_score=2, opponent_score=3)],
        timeouts_count=1,
        replacements=[
            ReplacementRecord(
                player_in="7",
                player_out="1",
                position=1,
                team_score=3,
                opponent_score=6,
                is_closed=False,
            )
        ],
        replacements_count=1,
    )
    set1_away = TeamSetDataRecord(
        is_A_team=False,
        formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
        first_server=False,
        had_initial_x=True,
        points=9,
        won=False,
        services={2: [4], 3: [8], 4: [9]},
        timeouts=[TimeoutRecord(team_score=8, opponent_score=10)],
        timeouts_count=1,
        replacements=[],
        replacements_count=0,
    )

    return FdmeRecord(
        code="TEST001",
        season=Season(start_year=2026),
        date="2026-11-30",
        raw_date="30 Novembre 2026",
        competition_name="Test League",
        venue="Gymnase Test",
        city="Lyon",
        played=True,
        forfeit=False,
        winner="HOME TEAM",
        score_final="1/0",
        sets_a=1,
        sets_b=0,
        home_sets=1,
        away_sets=0,
        team_data=[
            TeamDataRecord(
                is_A_team=True,
                is_Left_team=True,
                team_name="HOME TEAM",
                captain_jersey="1",
                players=home_players,
                total_timeouts=1,
                total_replacements=1,
                sets_won=1,
                total_points=15,
            ),
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=False,
                team_name="AWAY TEAM",
                captain_jersey="11",
                players=away_players,
                total_timeouts=1,
                total_replacements=0,
                sets_won=0,
                total_points=9,
            ),
        ],
        sets=[
            SetRecord(
                number=1,
                score=(15, 9),
                score_a=15,
                score_b=9,
                left_team_data=set1_home,
                right_team_data=set1_away,
                first_serving_side=Side.HOME,
                duration_minutes=18,
                court_switch_score=(8, 5),
            )
        ],
        referees=[RefereeRecord(role=RoleReferee.PREMIER, name="REF ONE", licence="999999")],
        sanctions=[SanctionRecord(sanction_type=TypeSanction.AVERTISSEMENT, team="B", set_number=1, score=(4, 2))],
    )


def test_build_match_replay_chronological_and_realtime_stats() -> None:
    """Verify step-by-step replay ordering, dynamic court substitutions, and 100% parity."""
    fdme = _sample_fdme_record()
    replay = build_match_replay(fdme)

    assert all(c.status != "error" for c in replay.checks)
    assert all(c.status == "ok" for c in replay.parity_checks)
    assert replay.events[0].kind == "MATCH_START"
    assert replay.events[-1].kind == "MATCH_END"

    sub_events = [e for e in replay.events if e.kind == "SUBSTITUTION"]
    assert len(sub_events) == 1
    assert sub_events[0].home_score == 3
    assert sub_events[0].away_score == 6

    # After the substitution in slot 1 (#7 replacing #1), verify #7 appears on home court.
    court_jerseys = {cell["jersey"] for cell in sub_events[0].home_court.values()}
    assert "7" in court_jerseys
    assert "1" not in court_jerseys

    # Real-time stats progress monotonically and match final totals at MATCH_END.
    final_home = replay.events[-1].match_stats["home"]
    assert final_home["points"] == 15
    assert final_home["break_points"] == 12
    assert final_home["serves_attempted"] == 15
    assert final_home["substitutions_made"] == 1
    assert final_home["max_bp_run"] == 6
    assert final_home["max_service_run"] == 7  # 6 BP + losing serve = 7 consecutive serves

    set_start = next(e for e in replay.events if e.kind == "SET_START")
    assert set_start.current_run == 1  # service runs start at 1 on the first serve!

    mid_bp = [e for e in replay.events if e.kind == "RALLY_BREAK_POINT"]
    assert mid_bp[0].match_stats["home"]["break_points"] == 1
    assert mid_bp[-1].match_stats["home"]["break_points"] == 12


def test_build_match_replay_handles_invalid_timeline_gracefully() -> None:
    """Invalid service sequences emit SET_INVALID without crashing and flag completeness error."""
    fdme = _sample_fdme_record()
    assert fdme.sets[0].right_team_data is not None
    fdme.sets[0].right_team_data.services = {}
    replay = build_match_replay(fdme)

    assert any(e.kind == "SET_INVALID" for e in replay.events)
    assert any(c.status == "error" and c.category == "Set 1" for c in replay.checks)
    assert replay.events[-1].match_stats["home"]["points"] == 15


def test_build_match_replay_4x4_court_size() -> None:
    """4x4 formations build 4-zone court snapshots and wrap service rotations cleanly."""
    fdme = FdmeRecord(
        code="TEST4X4",
        season=Season(start_year=2026),
        played=True,
        home_sets=1,
        away_sets=0,
        team_data=[
            TeamDataRecord(
                is_A_team=True,
                is_Left_team=True,
                team_name="H4",
                players=[PlayerRecord(jersey=str(i), name=f"P{i}") for i in range(1, 5)],
                total_points=25,
            ),
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=False,
                team_name="A4",
                players=[PlayerRecord(jersey=str(10 + i), name=f"Q{i}") for i in range(1, 5)],
                total_points=19,
            ),
        ],
        sets=[
            SetRecord(
                number=1,
                score=(25, 19),
                left_team_data=TeamSetDataRecord(
                    is_A_team=True,
                    formation={1: "1", 2: "2", 3: "3", 4: "4"},
                    first_server=True,
                    points=25,
                    won=True,
                    services={1: [2], 2: [5], 3: [8], 4: [12], 5: [18], 6: [25]},
                ),
                right_team_data=TeamSetDataRecord(
                    is_A_team=False,
                    formation={1: "11", 2: "12", 3: "13", 4: "14"},
                    first_server=False,
                    had_initial_x=True,
                    points=19,
                    won=False,
                    services={2: [3], 3: [6], 4: [9], 5: [14], 6: [19]},
                ),
                first_serving_side=Side.HOME,
            )
        ],
    )
    replay = build_match_replay(fdme)
    assert all(c.status == "ok" for c in replay.parity_checks)
    set_start = next(e for e in replay.events if e.kind == "SET_START")
    assert set_start.rotation_size == 4
    assert len(set_start.home_court) == 4


@pytest.mark.skipif(not SMAA010_PDF.exists(), reason="Local FDME archive not present")
def test_verify_script_server_and_cli_on_real_fdme() -> None:
    """Verify CLI --check-only and local HTTP server endpoints on real SMAA010.pdf."""
    spec = importlib.util.spec_from_file_location("verify_fdme", Path("scripts/verify_fdme.py"))
    assert spec is not None and spec.loader is not None
    verify_mod = importlib.util.module_from_spec(spec)
    sys.modules["verify_fdme"] = verify_mod
    spec.loader.exec_module(verify_mod)

    proc = subprocess.run(
        [sys.executable, "scripts/verify_fdme.py", str(SMAA010_PDF), "--check-only"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "SMAA010" in proc.stdout

    pdfs = [SMAA010_PDF.resolve()]
    state = verify_mod._ServerState(
        initial_pdf=SMAA010_PDF.resolve(),
        archive_dir=SMAA010_PDF.parent.resolve(),
        pdfs=pdfs,
        rng=random.Random(1),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(verify_mod._VerifyHandler, state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
            assert resp.status == 200
            assert "Spyke" in resp.read().decode("utf-8")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/initial") as resp:
            data = cast(dict[str, Any], json.loads(resp.read().decode("utf-8")))
            assert data["fdme"]["code"] == "SMAA010"
            assert all(c["status"] == "ok" for c in data["parity_checks"])

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/pdf-image?path={SMAA010_PDF.resolve()}") as resp:
            assert resp.status == 200
            assert resp.read().startswith(b"\x89PNG")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/pdf?path={SMAA010_PDF.resolve()}") as resp:
            assert resp.status == 200
            assert resp.read().startswith(b"%PDF")
    finally:
        server.shutdown()
        server.server_close()

    # Also verify direct parsing parity
    rec = FdmeParser().parse_file(SMAA010_PDF)
    rep = build_match_replay(rec)
    assert all(c.status == "ok" for c in rep.parity_checks)
