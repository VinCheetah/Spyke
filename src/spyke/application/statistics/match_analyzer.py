"""Pure, deterministic match and set volleyball analyzer built on FDME facts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from spyke.domain.enums import Side
from spyke.domain.rules.service_timeline import (
    RallyEvent,
    SanctionInput,
    ServiceTurn,
    SetTeamInput,
    SetTimeline,
    reconstruct_set_timeline,
)

STATISTICS_VERSION: str = "2026.3"


def _pct(num: int | float, den: int | float) -> float | None:
    return round(float(num) / float(den) * 100.0, 2) if den > 0 else None


def merge_int_distributions(dicts: Sequence[dict[str, int] | dict[int, int]]) -> dict[str, int]:
    """Merge run-length frequency histograms sorted numerically by key."""
    acc: dict[int, int] = defaultdict(int)
    for mapping in dicts:
        for k, v in mapping.items():
            k_str = str(k)
            if k_str.lstrip("-").isdigit() and int(v) > 0:
                acc[int(k_str)] += int(v)
    return {str(k): acc[k] for k in sorted(acc)}


def distribution_mean(dist: dict[str, int]) -> float | None:
    """Compute arithmetic mean from a frequency histogram ``{size: count}``."""
    tot = sum(dist.values())
    if tot <= 0:
        return None
    weighted = sum(int(k) * int(v) for k, v in dist.items())
    return round(weighted / tot, 2)


def distribution_median(dist: dict[str, int]) -> float | None:
    """Compute exact median from a frequency histogram ``{size: count}``."""
    tot = sum(dist.values())
    if tot <= 0:
        return None
    items = sorted((int(k), int(v)) for k, v in dist.items() if v > 0)
    mid1 = (tot - 1) // 2
    mid2 = tot // 2
    cum = 0
    v1 = v2 = items[0][0]
    for val, cnt in items:
        prev_cum = cum
        cum += cnt
        if prev_cum <= mid1 < cum:
            v1 = val
        if prev_cum <= mid2 < cum:
            v2 = val
            break
    return round((v1 + v2) / 2.0, 2)


@dataclass(frozen=True, slots=True)
class RotationStats:
    """Serve & reception performance for one starting rotation position (P1..P6)."""

    rotation_pos: int
    service_turns: int = 0
    serves_attempted: int = 0
    break_points: int = 0
    points_lost_serving: int = 0
    max_service_run: int = 0
    max_bp_run: int = 0
    zero_point_turns: int = 0
    receptions_faced: int = 0
    sideouts_earned: int = 0
    points_lost_receiving: int = 0

    @property
    def max_run(self) -> int:
        """Alias returning the max service run (>= 1) on this rotation."""
        return self.max_service_run

    @property
    def points_won_total(self) -> int:
        return self.break_points + self.sideouts_earned

    @property
    def points_lost_total(self) -> int:
        return self.points_lost_serving + self.points_lost_receiving

    @property
    def point_diff(self) -> int:
        return self.points_won_total - self.points_lost_total

    @property
    def break_point_pct(self) -> float | None:
        return (self.break_points / self.serves_attempted * 100.0) if self.serves_attempted > 0 else None

    @property
    def sideout_pct(self) -> float | None:
        return (self.sideouts_earned / self.receptions_faced * 100.0) if self.receptions_faced > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rotation_pos": self.rotation_pos,
            "service_turns": self.service_turns,
            "serves_attempted": self.serves_attempted,
            "break_points": self.break_points,
            "points_lost_serving": self.points_lost_serving,
            "max_run": self.max_service_run,
            "max_service_run": self.max_service_run,
            "max_bp_run": self.max_bp_run,
            "zero_point_turns": self.zero_point_turns,
            "break_point_pct": round(self.break_point_pct, 2) if self.break_point_pct is not None else None,
            "receptions_faced": self.receptions_faced,
            "sideouts_earned": self.sideouts_earned,
            "points_lost_receiving": self.points_lost_receiving,
            "sideout_pct": round(self.sideout_pct, 2) if self.sideout_pct is not None else None,
            "points_won_total": self.points_won_total,
            "points_lost_total": self.points_lost_total,
            "point_diff": self.point_diff,
        }


@dataclass(frozen=True, slots=True)
class PlayerRotationStats:
    """Per-zone (P1..P6) rally win/loss and serve/receive performance across all rotations played."""

    rotation_pos: int
    rallies_played: int = 0
    points_won: int = 0
    points_lost: int = 0
    serves_attempted: int = 0
    break_points: int = 0
    receptions_faced: int = 0
    sideouts_earned: int = 0

    @property
    def point_diff(self) -> int:
        return self.points_won - self.points_lost

    @property
    def win_pct(self) -> float | None:
        return (self.points_won / self.rallies_played * 100.0) if self.rallies_played > 0 else None

    @property
    def win_loss_ratio(self) -> float | None:
        if self.points_lost > 0:
            return round(self.points_won / self.points_lost, 2)
        return float(self.points_won) if self.points_won > 0 else None

    @property
    def break_point_pct(self) -> float | None:
        return (self.break_points / self.serves_attempted * 100.0) if self.serves_attempted > 0 else None

    @property
    def sideout_pct(self) -> float | None:
        return (self.sideouts_earned / self.receptions_faced * 100.0) if self.receptions_faced > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rotation_pos": self.rotation_pos,
            "rallies_played": self.rallies_played,
            "points_won": self.points_won,
            "points_lost": self.points_lost,
            "point_diff": self.point_diff,
            "win_pct": round(self.win_pct, 2) if self.win_pct is not None else None,
            "win_loss_ratio": self.win_loss_ratio,
            "serves_attempted": self.serves_attempted,
            "break_points": self.break_points,
            "break_point_pct": round(self.break_point_pct, 2) if self.break_point_pct is not None else None,
            "receptions_faced": self.receptions_faced,
            "sideouts_earned": self.sideouts_earned,
            "sideout_pct": round(self.sideout_pct, 2) if self.sideout_pct is not None else None,
        }


def accumulate_player_rotation_dict(
    acc: dict[str, dict[str, Any]],
    mapping: dict[str, Any] | None,
) -> None:
    """Merge per-zone player rotation stats into ``acc`` in place."""
    if not mapping:
        return
    for rot_key, raw_vals in mapping.items():
        if not isinstance(raw_vals, dict):
            continue
        cur = acc.get(str(rot_key))
        if cur is None:
            cur = {
                "rotation_pos": int(rot_key),
                "rallies_played": 0,
                "points_won": 0,
                "points_lost": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "receptions_faced": 0,
                "sideouts_earned": 0,
            }
            acc[str(rot_key)] = cur
        cur["rallies_played"] += int(raw_vals.get("rallies_played", 0) or 0)
        cur["points_won"] += int(raw_vals.get("points_won", 0) or 0)
        cur["points_lost"] += int(raw_vals.get("points_lost", 0) or 0)
        cur["serves_attempted"] += int(raw_vals.get("serves_attempted", 0) or 0)
        cur["break_points"] += int(raw_vals.get("break_points", 0) or 0)
        cur["receptions_faced"] += int(raw_vals.get("receptions_faced", 0) or 0)
        cur["sideouts_earned"] += int(raw_vals.get("sideouts_earned", 0) or 0)


def finalize_player_rotation_dict(acc: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compute derived win/loss ratios and percentages for accumulated player rotation stats."""
    for vals in acc.values():
        rp = int(vals["rallies_played"])
        pw = int(vals["points_won"])
        pl = int(vals["points_lost"])
        sa = int(vals["serves_attempted"])
        rf = int(vals["receptions_faced"])
        vals["point_diff"] = pw - pl
        vals["win_pct"] = round(pw / rp * 100.0, 2) if rp > 0 else None
        vals["win_loss_ratio"] = round(pw / pl, 2) if pl > 0 else (float(pw) if pw > 0 else None)
        vals["break_point_pct"] = round(int(vals["break_points"]) / sa * 100.0, 2) if sa > 0 else None
        vals["sideout_pct"] = round(int(vals["sideouts_earned"]) / rf * 100.0, 2) if rf > 0 else None
    return dict(sorted(acc.items(), key=lambda kv: int(kv[0])))


@dataclass(frozen=True, slots=True)
class SetSideAnalysis:
    """Computed volleyball metrics for one team within a single set."""

    side: Side
    points: int
    won: bool
    first_server: bool
    service_turns: int = 0
    serves_attempted: int = 0
    break_points: int = 0
    sideouts_earned: int = 0
    immediate_sideouts: int = 0
    opponent_service_turns: int = 0
    opponent_serves_attempted: int = 0
    max_service_run: int = 0
    max_bp_run: int = 0
    runs_3_plus: int = 0
    runs_5_plus: int = 0
    bp_runs_3_plus: int = 0
    bp_runs_5_plus: int = 0
    single_serve_turns: int = 0
    zero_point_turns: int = 0
    service_run_distribution: dict[str, int] = field(default_factory=dict[str, int])
    bp_run_distribution: dict[str, int] = field(default_factory=dict[str, int])
    max_lead: int = 0
    max_deficit_overcome: int = 0
    timeouts_called: int = 0
    timeouts_effective: int = 0
    timeout_rating_sum: float = 0.0
    timeout_rating_count: int = 0
    substitutions_made: int = 0
    substitutions_closed: int = 0
    money_time_points: int = 0
    money_time_serves: int = 0
    money_time_bp: int = 0
    money_time_receptions: int = 0
    money_time_sideouts: int = 0
    set_points_for: int = 0
    set_points_converted: int = 0
    set_points_faced: int = 0
    set_points_saved: int = 0
    match_points_for: int = 0
    match_points_converted: int = 0
    match_points_faced: int = 0
    match_points_saved: int = 0
    serves_under_sp_pressure: int = 0
    serves_under_sp_saved: int = 0
    serves_under_mp_pressure: int = 0
    serves_under_mp_saved: int = 0
    serves_for_sp: int = 0
    serves_for_sp_converted: int = 0
    serves_for_mp: int = 0
    serves_for_mp_converted: int = 0
    rotation_stats: dict[int, RotationStats] = field(default_factory=dict[int, RotationStats])

    @property
    def avg_service_run(self) -> float | None:
        return round(self.serves_attempted / self.service_turns, 2) if self.service_turns > 0 else None

    @property
    def break_point_pct(self) -> float | None:
        return (self.break_points / self.serves_attempted * 100.0) if self.serves_attempted > 0 else None

    @property
    def sideout_rally_pct(self) -> float | None:
        if self.opponent_serves_attempted <= 0:
            return None
        return self.sideouts_earned / self.opponent_serves_attempted * 100.0

    @property
    def immediate_sideout_pct(self) -> float | None:
        if self.opponent_service_turns <= 0:
            return None
        return self.immediate_sideouts / self.opponent_service_turns * 100.0

    @property
    def avg_timeout_rating(self) -> float | None:
        if self.timeout_rating_count <= 0:
            return None
        return round(self.timeout_rating_sum / self.timeout_rating_count, 2)

    def to_dict(self) -> dict[str, Any]:
        im_so = self.immediate_sideout_pct
        so_rally = self.sideout_rally_pct
        return {
            "side": self.side.value,
            "points": self.points,
            "won": self.won,
            "first_server": self.first_server,
            "service_turns": self.service_turns,
            "serves_attempted": self.serves_attempted,
            "break_points": self.break_points,
            "break_point_pct": round(self.break_point_pct, 2) if self.break_point_pct is not None else None,
            "sideouts_earned": self.sideouts_earned,
            "immediate_sideouts": self.immediate_sideouts,
            "immediate_sideout_pct": round(im_so, 2) if im_so is not None else None,
            "sideout_rally_pct": round(so_rally, 2) if so_rally is not None else None,
            "max_service_run": self.max_service_run,
            "max_bp_run": self.max_bp_run,
            "avg_service_run": self.avg_service_run,
            "runs_3_plus": self.runs_3_plus,
            "runs_5_plus": self.runs_5_plus,
            "bp_runs_3_plus": self.bp_runs_3_plus,
            "bp_runs_5_plus": self.bp_runs_5_plus,
            "single_serve_turns": self.single_serve_turns,
            "zero_point_turns": self.zero_point_turns,
            "service_run_distribution": self.service_run_distribution,
            "bp_run_distribution": self.bp_run_distribution,
            "max_lead": self.max_lead,
            "max_deficit_overcome": self.max_deficit_overcome,
            "timeouts_called": self.timeouts_called,
            "timeouts_effective": self.timeouts_effective,
            "timeout_rating_sum": round(self.timeout_rating_sum, 4),
            "timeout_rating_count": self.timeout_rating_count,
            "avg_timeout_rating": self.avg_timeout_rating,
            "substitutions_made": self.substitutions_made,
            "substitutions_closed": self.substitutions_closed,
            "money_time_points": self.money_time_points,
            "money_time_serves": self.money_time_serves,
            "money_time_bp": self.money_time_bp,
            "money_time_receptions": self.money_time_receptions,
            "money_time_sideouts": self.money_time_sideouts,
            "set_points_for": self.set_points_for,
            "set_points_converted": self.set_points_converted,
            "set_points_faced": self.set_points_faced,
            "set_points_saved": self.set_points_saved,
            "match_points_for": self.match_points_for,
            "match_points_converted": self.match_points_converted,
            "match_points_faced": self.match_points_faced,
            "match_points_saved": self.match_points_saved,
            "serves_under_sp_pressure": self.serves_under_sp_pressure,
            "serves_under_sp_saved": self.serves_under_sp_saved,
            "serves_under_mp_pressure": self.serves_under_mp_pressure,
            "serves_under_mp_saved": self.serves_under_mp_saved,
            "serves_for_sp": self.serves_for_sp,
            "serves_for_sp_converted": self.serves_for_sp_converted,
            "serves_for_mp": self.serves_for_mp,
            "serves_for_mp_converted": self.serves_for_mp_converted,
            "rotation_stats": {str(k): v.to_dict() for k, v in sorted(self.rotation_stats.items())},
        }


@dataclass(frozen=True, slots=True)
class SetAnalysis:
    """Complete tactical and flow analysis for a single set."""

    set_number: int
    home_score: int
    away_score: int
    winner_side: Side | None
    duration_minutes: int | None
    duration_valid: bool
    is_close_set: bool
    is_overtime_set: bool
    first_serving_side: Side | None
    court_switch_home_score: int | None
    court_switch_away_score: int | None
    lead_changes: int
    ties_count: int
    max_deficit_overcome_winner: int
    timeline: SetTimeline
    home: SetSideAnalysis
    away: SetSideAnalysis

    @property
    def points_per_minute(self) -> float | None:
        if not self.duration_valid or self.duration_minutes is None or self.duration_minutes <= 0:
            return None
        return (self.home_score + self.away_score) / self.duration_minutes

    def to_dict(self, *, include_timeline: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "set_number": self.set_number,
            "home_score": self.home_score,
            "away_score": self.away_score,
            "winner_side": self.winner_side.value if self.winner_side else None,
            "duration_minutes": self.duration_minutes if self.duration_valid else None,
            "raw_duration_minutes": self.duration_minutes,
            "duration_valid": self.duration_valid,
            "points_per_minute": round(self.points_per_minute, 2) if self.points_per_minute is not None else None,
            "is_close_set": self.is_close_set,
            "is_overtime_set": self.is_overtime_set,
            "first_serving_side": self.first_serving_side.value if self.first_serving_side else None,
            "court_switch_home_score": self.court_switch_home_score,
            "court_switch_away_score": self.court_switch_away_score,
            "timeline_valid": self.timeline.timeline_valid,
            "is_summary_only": self.timeline.is_summary_only,
            "timeline_warnings": self.timeline.warnings,
            "lead_changes": self.lead_changes,
            "ties_count": self.ties_count,
            "max_deficit_overcome_winner": self.max_deficit_overcome_winner,
            "home": self.home.to_dict(),
            "away": self.away.to_dict(),
        }
        if include_timeline:
            payload["turns"] = [
                {
                    "turn_index": t.turn_index,
                    "side": t.side.value,
                    "rotation_pos": t.rotation_pos,
                    "server_jersey": t.server_jersey,
                    "server_person_id": t.server_person_id,
                    "start": [t.start_score_home, t.start_score_away],
                    "end": [t.end_score_home, t.end_score_away],
                    "break_points": t.break_points,
                    "serves_attempted": t.serves_attempted,
                    "service_run": t.service_run,
                    "won_set_on_serve": t.won_set_on_serve,
                }
                for t in self.timeline.turns
            ]
        return payload


@dataclass(frozen=True, slots=True)
class SetInput:
    """Normalized set input independent of source (FDME DTO or SQLAlchemy ORM)."""

    number: int
    home_score: int
    away_score: int
    first_serving_side: Side | None
    duration_minutes: int | None
    court_switch_home_score: int | None
    court_switch_away_score: int | None
    home: SetTeamInput
    away: SetTeamInput
    sanctions: Sequence[SanctionInput] = ()


@dataclass(frozen=True, slots=True)
class MatchPlayerInput:
    """Player roster entry for one match."""

    person_id: int
    team_season_id: int | None
    side: Side
    jersey: int | None
    is_captain: bool
    is_libero: bool


@dataclass(frozen=True, slots=True)
class PlayerMatchComputedStats:
    """Complete per-player metrics derived for a single match."""

    person_id: int
    team_season_id: int | None
    side: Side
    jersey: int | None
    is_captain: bool
    is_libero: bool
    won_match: bool | None
    lineup_known: bool = False
    sets_started: int = 0
    sets_subbed_in: int = 0
    sets_subbed_out: int = 0
    sets_played: int = 0
    sets_completed: int = 0
    sets_won_when_started: int = 0
    sets_lost_when_started: int = 0
    team_point_diff_when_started: int = 0
    starting_positions: dict[int, int] = field(default_factory=dict[int, int])
    rallies_played: int | None = None
    match_rallies_known: int | None = None
    court_presence_pct: float | None = None
    court_time_minutes: float | None = None
    known_duration_minutes: float | None = None
    is_dnp: bool | None = None
    is_full_starter: bool | None = None
    is_ever_present: bool | None = None
    is_sub_only: bool | None = None
    on_court_points_for: int = 0
    on_court_points_against: int = 0
    service_turns: int = 0
    serves_attempted: int = 0
    points_won_serving: int = 0
    max_service_run: int = 0
    max_bp_run: int = 0
    runs_3_plus: int = 0
    runs_5_plus: int = 0
    bp_runs_3_plus: int = 0
    bp_runs_5_plus: int = 0
    single_serve_turns: int = 0
    zero_point_turns: int = 0
    service_run_distribution: dict[str, int] = field(default_factory=dict[str, int])
    bp_run_distribution: dict[str, int] = field(default_factory=dict[str, int])
    serves_under_mp_pressure: int = 0
    serves_under_mp_saved: int = 0
    serves_under_mp_lost: int = 0
    serves_under_sp_pressure: int = 0
    serves_under_sp_saved: int = 0
    serves_under_sp_lost: int = 0
    serves_for_mp: int = 0
    serves_for_mp_converted: int = 0
    serves_for_sp: int = 0
    serves_for_sp_converted: int = 0
    money_time_serves: int = 0
    money_time_bp: int = 0
    subs_in: int = 0
    subs_out: int = 0
    closed_subs: int = 0
    sub_entry_score_diff_sum: int = 0
    sub_entry_score_diff_cnt: int = 0
    sanctions_count: int = 0
    sanctions_by_type: dict[str, int] = field(default_factory=dict[str, int])
    rotation_stats: dict[int, PlayerRotationStats] = field(default_factory=dict[int, PlayerRotationStats])
    tiebreak_played: bool = False
    tiebreak_won: bool | None = None
    five_set_match: bool = False

    @property
    def break_point_pct(self) -> float | None:
        return (self.points_won_serving / self.serves_attempted * 100.0) if self.serves_attempted > 0 else None

    @property
    def avg_service_run(self) -> float | None:
        return round(self.serves_attempted / self.service_turns, 2) if self.service_turns > 0 else None

    @property
    def on_court_point_diff(self) -> int:
        return self.on_court_points_for - self.on_court_points_against

    @property
    def avg_entry_score_diff(self) -> float | None:
        return (
            round(self.sub_entry_score_diff_sum / self.sub_entry_score_diff_cnt, 2)
            if self.sub_entry_score_diff_cnt > 0
            else None
        )

    def to_metrics_dict(self) -> dict[str, Any]:
        return {
            "jersey": self.jersey,
            "is_captain": self.is_captain,
            "is_libero": self.is_libero,
            "won_match": self.won_match,
            "lineup_known": self.lineup_known,
            "sets_subbed_out": self.sets_subbed_out,
            "sets_completed": self.sets_completed,
            "sets_won_when_started": self.sets_won_when_started,
            "sets_lost_when_started": self.sets_lost_when_started,
            "team_point_diff_when_started": self.team_point_diff_when_started,
            "starting_positions": {str(k): v for k, v in sorted(self.starting_positions.items())},
            "rallies_played": self.rallies_played,
            "match_rallies_known": self.match_rallies_known,
            "court_presence_pct": self.court_presence_pct,
            "court_time_minutes": self.court_time_minutes,
            "known_duration_minutes": self.known_duration_minutes,
            "is_dnp": self.is_dnp,
            "is_full_starter": self.is_full_starter,
            "is_ever_present": self.is_ever_present,
            "is_sub_only": self.is_sub_only,
            "on_court_points_for": self.on_court_points_for,
            "on_court_points_against": self.on_court_points_against,
            "on_court_point_diff": self.on_court_point_diff,
            "serves_attempted": self.serves_attempted,
            "break_point_pct": round(self.break_point_pct, 2) if self.break_point_pct is not None else None,
            "max_service_run": self.max_service_run,
            "max_bp_run": self.max_bp_run,
            "avg_service_run": self.avg_service_run,
            "runs_3_plus": self.runs_3_plus,
            "runs_5_plus": self.runs_5_plus,
            "bp_runs_3_plus": self.bp_runs_3_plus,
            "bp_runs_5_plus": self.bp_runs_5_plus,
            "single_serve_turns": self.single_serve_turns,
            "zero_point_turns": self.zero_point_turns,
            "service_run_distribution": self.service_run_distribution,
            "bp_run_distribution": self.bp_run_distribution,
            "serves_under_mp_pressure": self.serves_under_mp_pressure,
            "serves_under_mp_saved": self.serves_under_mp_saved,
            "serves_under_mp_lost": self.serves_under_mp_lost,
            "serves_under_sp_pressure": self.serves_under_sp_pressure,
            "serves_under_sp_saved": self.serves_under_sp_saved,
            "serves_under_sp_lost": self.serves_under_sp_lost,
            "serves_for_mp": self.serves_for_mp,
            "serves_for_mp_converted": self.serves_for_mp_converted,
            "serves_for_sp": self.serves_for_sp,
            "serves_for_sp_converted": self.serves_for_sp_converted,
            "money_time_serves": self.money_time_serves,
            "money_time_bp": self.money_time_bp,
            "subs_in": self.subs_in,
            "subs_out": self.subs_out,
            "closed_subs": self.closed_subs,
            "open_subs": max(0, self.subs_in - self.closed_subs),
            "sub_entry_score_diff_sum": self.sub_entry_score_diff_sum,
            "sub_entry_score_diff_cnt": self.sub_entry_score_diff_cnt,
            "avg_entry_score_diff": self.avg_entry_score_diff,
            "sanctions_by_type": self.sanctions_by_type,
            "rotation_stats": {str(k): v.to_dict() for k, v in sorted(self.rotation_stats.items())},
            "tiebreak_played": self.tiebreak_played,
            "tiebreak_won": self.tiebreak_won,
            "five_set_match": self.five_set_match,
        }


@dataclass(frozen=True, slots=True)
class TeamMatchComputedStats:
    """Complete per-team metrics derived for a single match."""

    side: Side
    team_season_id: int | None
    won: bool | None
    sets_won: int
    sets_lost: int
    points_for: int
    points_against: int
    service_turns: int = 0
    serves_attempted: int = 0
    break_points: int = 0
    sideouts_earned: int = 0
    immediate_sideouts: int = 0
    opponent_service_turns: int = 0
    opponent_serves_attempted: int = 0
    max_service_run: int = 0
    max_bp_run: int = 0
    runs_3_plus: int = 0
    runs_5_plus: int = 0
    bp_runs_3_plus: int = 0
    bp_runs_5_plus: int = 0
    single_serve_turns: int = 0
    zero_point_turns: int = 0
    service_run_distribution: dict[str, int] = field(default_factory=dict[str, int])
    bp_run_distribution: dict[str, int] = field(default_factory=dict[str, int])
    timeouts_called: int = 0
    timeouts_effective: int = 0
    timeout_rating_sum: float = 0.0
    timeout_rating_count: int = 0
    substitutions_made: int = 0
    substitutions_closed: int = 0
    sanctions_count: int = 0
    sanctions_by_type: dict[str, int] = field(default_factory=dict[str, int])
    players_listed: int = 0
    players_used: int = 0
    max_lead: int = 0
    max_deficit_overcome_set: int = 0
    comeback_sets: int = 0
    set_points_for: int = 0
    set_points_converted: int = 0
    set_points_faced: int = 0
    set_points_saved: int = 0
    match_points_for: int = 0
    match_points_converted: int = 0
    match_points_faced: int = 0
    match_points_saved: int = 0
    serves_under_mp_pressure: int = 0
    serves_under_mp_saved: int = 0
    serves_for_mp: int = 0
    serves_for_mp_converted: int = 0
    money_time_serves: int = 0
    money_time_bp: int = 0
    money_time_receptions: int = 0
    money_time_sideouts: int = 0
    sets_played_serving_first: int = 0
    sets_won_serving_first: int = 0
    sets_played_receiving_first: int = 0
    sets_won_receiving_first: int = 0
    rotation_stats: dict[int, RotationStats] = field(default_factory=dict[int, RotationStats])

    @property
    def avg_service_run(self) -> float | None:
        return round(self.serves_attempted / self.service_turns, 2) if self.service_turns > 0 else None

    @property
    def break_point_pct(self) -> float | None:
        return (self.break_points / self.serves_attempted * 100.0) if self.serves_attempted > 0 else None

    @property
    def sideout_rally_pct(self) -> float | None:
        if self.opponent_serves_attempted <= 0:
            return None
        return self.sideouts_earned / self.opponent_serves_attempted * 100.0

    @property
    def immediate_sideout_pct(self) -> float | None:
        if self.opponent_service_turns <= 0:
            return None
        return self.immediate_sideouts / self.opponent_service_turns * 100.0

    @property
    def avg_timeout_rating(self) -> float | None:
        if self.timeout_rating_count <= 0:
            return None
        return round(self.timeout_rating_sum / self.timeout_rating_count, 2)

    def to_metrics_dict(self) -> dict[str, Any]:
        im_so = self.immediate_sideout_pct
        so_rally = self.sideout_rally_pct
        return {
            "break_point_pct": round(self.break_point_pct, 2) if self.break_point_pct is not None else None,
            "sideout_rally_pct": round(so_rally, 2) if so_rally is not None else None,
            "immediate_sideout_pct": round(im_so, 2) if im_so is not None else None,
            "max_service_run": self.max_service_run,
            "max_bp_run": self.max_bp_run,
            "avg_service_run": self.avg_service_run,
            "median_service_run": distribution_median(self.service_run_distribution),
            "runs_3_plus": self.runs_3_plus,
            "runs_5_plus": self.runs_5_plus,
            "bp_runs_3_plus": self.bp_runs_3_plus,
            "bp_runs_5_plus": self.bp_runs_5_plus,
            "single_serve_turns": self.single_serve_turns,
            "zero_point_turns": self.zero_point_turns,
            "service_run_distribution": self.service_run_distribution,
            "bp_run_distribution": self.bp_run_distribution,
            "timeout_rating_sum": round(self.timeout_rating_sum, 4),
            "timeout_rating_count": self.timeout_rating_count,
            "avg_timeout_rating": self.avg_timeout_rating,
            "substitutions_closed": self.substitutions_closed,
            "closed_subs_pct": _pct(self.substitutions_closed, self.substitutions_made),
            "sanctions_by_type": self.sanctions_by_type,
            "players_listed": self.players_listed,
            "players_used": self.players_used,
            "max_lead": self.max_lead,
            "max_deficit_overcome_set": self.max_deficit_overcome_set,
            "comeback_sets": self.comeback_sets,
            "set_points_for": self.set_points_for,
            "set_points_converted": self.set_points_converted,
            "set_points_faced": self.set_points_faced,
            "set_points_saved": self.set_points_saved,
            "match_points_for": self.match_points_for,
            "match_points_converted": self.match_points_converted,
            "match_points_faced": self.match_points_faced,
            "match_points_saved": self.match_points_saved,
            "serves_under_mp_pressure": self.serves_under_mp_pressure,
            "serves_under_mp_saved": self.serves_under_mp_saved,
            "serves_for_mp": self.serves_for_mp,
            "serves_for_mp_converted": self.serves_for_mp_converted,
            "money_time_serves": self.money_time_serves,
            "money_time_bp": self.money_time_bp,
            "money_time_receptions": self.money_time_receptions,
            "money_time_sideouts": self.money_time_sideouts,
            "sets_played_serving_first": self.sets_played_serving_first,
            "sets_won_serving_first": self.sets_won_serving_first,
            "sets_played_receiving_first": self.sets_played_receiving_first,
            "sets_won_receiving_first": self.sets_won_receiving_first,
            "rotation_stats": {str(k): v.to_dict() for k, v in sorted(self.rotation_stats.items())},
        }


@dataclass(frozen=True, slots=True)
class MatchAnomalyItem:
    """Structured data quality anomaly detected during match analysis."""

    category: str
    severity: str
    status: str
    field_name: str | None
    original_value: str | None
    corrected_value: str | None
    description: str


@dataclass(frozen=True, slots=True)
class MatchAnalysis:
    """Complete analytical profile of a volleyball match and all its sets."""

    match_id: int | None
    code: str
    statistics_version: str
    has_fdme: bool
    has_flow_data: bool
    has_lineup_data: bool
    total_sets: int
    timeline_valid_sets: int
    all_timelines_valid: bool
    winner_side: Side | None
    home_sets: int
    away_sets: int
    home_points: int
    away_points: int
    duration_minutes: int | None
    tiebreak_played: bool
    comeback_match: bool
    comeback_from_0_2: bool
    close_sets_count: int
    lead_changes: int
    ties_count: int
    sets: list[SetAnalysis]
    home_team: TeamMatchComputedStats
    away_team: TeamMatchComputedStats
    players: list[PlayerMatchComputedStats]
    anomalies: list[MatchAnomalyItem] = field(default_factory=list[MatchAnomalyItem])

    def to_metrics_dict(self, *, include_timeline: bool = False) -> dict[str, Any]:
        return {
            "statistics_version": self.statistics_version,
            "has_fdme": self.has_fdme,
            "has_flow_data": self.has_flow_data,
            "has_lineup_data": self.has_lineup_data,
            "total_sets": self.total_sets,
            "timeline_valid_sets": self.timeline_valid_sets,
            "all_timelines_valid": self.all_timelines_valid,
            "winner_side": self.winner_side.value if self.winner_side else None,
            "home_sets": self.home_sets,
            "away_sets": self.away_sets,
            "home_points": self.home_points,
            "away_points": self.away_points,
            "duration_minutes": self.duration_minutes,
            "tiebreak_played": self.tiebreak_played,
            "comeback_match": self.comeback_match,
            "comeback_from_0_2": self.comeback_from_0_2,
            "close_sets_count": self.close_sets_count,
            "lead_changes": self.lead_changes,
            "ties_count": self.ties_count,
            "sets": [s.to_dict(include_timeline=include_timeline) for s in self.sets],
        }


def _compute_flow_metrics(
    timeline: SetTimeline,
    home_score: int,
    away_score: int,
    winner_side: Side | None,
) -> tuple[int, int, int, int, int]:
    """Compute (max_lead_home, max_lead_away, max_deficit_overcome_winner, lead_changes, ties_count).

    Returns zeros when the set timeline is invalid so summary-only sheets never produce fake flow metrics.
    """
    if not timeline.timeline_valid or not timeline.turns:
        return 0, 0, 0, 0, 0

    max_lead_h = 0
    max_lead_a = 0
    lead_changes = 0
    prev_leader: Side | None = None
    seen_tie_totals: set[int] = set()

    for t in timeline.turns:
        for sh, sa in ((t.start_score_home, t.start_score_away), (t.end_score_home, t.end_score_away)):
            if sh == 0 and sa == 0:
                continue
            diff = sh - sa
            if diff > max_lead_h:
                max_lead_h = diff
            if -diff > max_lead_a:
                max_lead_a = -diff

            if diff > 0:
                cur_leader: Side | None = Side.HOME
            elif diff < 0:
                cur_leader = Side.AWAY
            else:
                cur_leader = None
                seen_tie_totals.add(sh)

            if cur_leader is not None and prev_leader is not None and cur_leader != prev_leader:
                lead_changes += 1
            if cur_leader is not None:
                prev_leader = cur_leader

    max_def_winner = 0
    if winner_side == Side.HOME:
        max_def_winner = max_lead_a
    elif winner_side == Side.AWAY:
        max_def_winner = max_lead_h

    return max_lead_h, max_lead_a, max_def_winner, lead_changes, len(seen_tie_totals)


def _compute_clutch_and_rotations(
    rallies: Sequence[RallyEvent],
    *,
    reg_target: int,
    money_threshold: int,
    home_sets_before: int,
    away_sets_before: int,
    sets_to_win: int,
) -> tuple[dict[Side, dict[str, int]], dict[tuple[Side, int], dict[str, int]]]:
    """Extract set/match points, pressure serving, money-time, and P1..P6 serve/receive tallies."""
    side_clutch: dict[Side, dict[str, int]] = {
        Side.HOME: defaultdict(int),
        Side.AWAY: defaultdict(int),
    }
    rot_acc: dict[tuple[Side, int], dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for r in rallies:
        srv = r.serving_side
        rcv = r.receiving_side

        # Rotation P1..P6 point-by-point tallies (both serving and receiving)
        sr = rot_acc[(srv, r.serving_rotation_pos)]
        rr = rot_acc[(rcv, r.receiving_rotation_pos)]
        sr["serves_attempted"] += 1
        rr["receptions_faced"] += 1
        if r.is_break_point:
            sr["break_points"] += 1
            rr["points_lost_receiving"] += 1
        else:
            sr["points_lost_serving"] += 1
            rr["sideouts_earned"] += 1

        # Money-time (from >= 20 or >= 12 in tiebreak)
        if r.start_home > money_threshold or r.start_away > money_threshold:
            side_clutch[srv]["money_time_serves"] += 1
            side_clutch[rcv]["money_time_receptions"] += 1
            if r.is_break_point:
                side_clutch[srv]["money_time_bp"] += 1
            else:
                side_clutch[rcv]["money_time_sideouts"] += 1

        # Set & Match points
        h_has_sp = r.start_home >= reg_target - 1 and r.start_home > r.start_away
        a_has_sp = r.start_away >= reg_target - 1 and r.start_away > r.start_home
        h_has_mp = h_has_sp and home_sets_before == sets_to_win - 1
        a_has_mp = a_has_sp and away_sets_before == sets_to_win - 1

        for att_side, def_side, has_sp, has_mp in (
            (Side.HOME, Side.AWAY, h_has_sp, h_has_mp),
            (Side.AWAY, Side.HOME, a_has_sp, a_has_mp),
        ):
            if not has_sp:
                continue
            side_clutch[att_side]["set_points_for"] += 1
            side_clutch[def_side]["set_points_faced"] += 1
            if r.winner_side == att_side:
                side_clutch[att_side]["set_points_converted"] += 1
            else:
                side_clutch[def_side]["set_points_saved"] += 1

            if srv == def_side:
                side_clutch[srv]["serves_under_sp_pressure"] += 1
                if r.winner_side == srv:
                    side_clutch[srv]["serves_under_sp_saved"] += 1
            elif srv == att_side:
                side_clutch[srv]["serves_for_sp"] += 1
                if r.winner_side == srv:
                    side_clutch[srv]["serves_for_sp_converted"] += 1

            if has_mp:
                side_clutch[att_side]["match_points_for"] += 1
                side_clutch[def_side]["match_points_faced"] += 1
                if r.winner_side == att_side:
                    side_clutch[att_side]["match_points_converted"] += 1
                else:
                    side_clutch[def_side]["match_points_saved"] += 1

                if srv == def_side:
                    side_clutch[srv]["serves_under_mp_pressure"] += 1
                    if r.winner_side == srv:
                        side_clutch[srv]["serves_under_mp_saved"] += 1
                elif srv == att_side:
                    side_clutch[srv]["serves_for_mp"] += 1
                    if r.winner_side == srv:
                        side_clutch[srv]["serves_for_mp_converted"] += 1

    return side_clutch, rot_acc


def _build_set_side_analysis(
    side: Side,
    team_in: SetTeamInput,
    points: int,
    won: bool,
    timeline: SetTimeline,
    max_lead: int,
    max_deficit_overcome: int,
    money_threshold: int,
    clutch_counts: dict[str, int],
    rot_rally_counts: dict[tuple[Side, int], dict[str, int]],
) -> SetSideAnalysis:
    """Compute per-side metrics for one set from a reconstructed timeline."""
    turns = timeline.turns
    if not timeline.timeline_valid:
        return SetSideAnalysis(
            side=side,
            points=points,
            won=won,
            first_server=bool(team_in.first_server),
            max_lead=0,
            max_deficit_overcome=0,
            timeouts_called=len(team_in.timeouts),
            substitutions_made=len(team_in.substitutions),
            substitutions_closed=sum(1 for s in team_in.substitutions if s.is_closed),
        )

    own_turns = [t for t in turns if t.side == side and t.is_actual_serve_turn]
    opp_turns = [t for t in turns if t.side != side and t.is_actual_serve_turn]

    serves_attempted = sum(t.serves_attempted for t in own_turns)
    break_points = sum(t.break_points for t in own_turns)
    max_srv_run = max((t.service_run for t in own_turns), default=0)
    max_bp_run = max((t.break_points for t in own_turns), default=0)
    srv_runs_3 = sum(1 for t in own_turns if t.service_run >= 3)
    srv_runs_5 = sum(1 for t in own_turns if t.service_run >= 5)
    bp_runs_3 = sum(1 for t in own_turns if t.break_points >= 3)
    bp_runs_5 = sum(1 for t in own_turns if t.break_points >= 5)
    single_srv_turns = sum(1 for t in own_turns if t.service_run == 1)
    zero_turns = sum(1 for t in own_turns if t.break_points == 0)

    srv_dist_acc: dict[int, int] = defaultdict(int)
    bp_dist_acc: dict[int, int] = defaultdict(int)
    for t in own_turns:
        srv_dist_acc[t.service_run] += 1
        bp_dist_acc[t.break_points] += 1
    srv_dist = {str(k): srv_dist_acc[k] for k in sorted(srv_dist_acc)}
    bp_dist = {str(k): bp_dist_acc[k] for k in sorted(bp_dist_acc)}

    opp_serves_attempted = sum(t.serves_attempted for t in opp_turns)
    opp_break_points = sum(t.break_points for t in opp_turns)
    sideouts_earned = max(0, opp_serves_attempted - opp_break_points)
    immediate_sideouts = sum(1 for t in opp_turns if t.break_points == 0)

    money_pts = max(0, points - money_threshold) if points > money_threshold else 0

    rot_buckets: dict[int, list[ServiceTurn]] = defaultdict(list)
    for t in own_turns:
        rot_buckets[t.rotation_pos].append(t)

    all_rots = set(rot_buckets.keys()) | {
        rpos for (rs, rpos) in rot_rally_counts if rs == side
    }
    rot_stats: dict[int, RotationStats] = {}
    for rot_pos in sorted(all_rots):
        rturns = rot_buckets.get(rot_pos, [])
        rc = rot_rally_counts.get((side, rot_pos), {})
        rot_stats[rot_pos] = RotationStats(
            rotation_pos=rot_pos,
            service_turns=len(rturns),
            serves_attempted=rc.get("serves_attempted", sum(rt.serves_attempted for rt in rturns)),
            break_points=rc.get("break_points", sum(rt.break_points for rt in rturns)),
            points_lost_serving=rc.get("points_lost_serving", sum(1 for rt in rturns if not rt.won_set_on_serve)),
            max_service_run=max((rt.service_run for rt in rturns), default=0),
            max_bp_run=max((rt.break_points for rt in rturns), default=0),
            zero_point_turns=sum(1 for rt in rturns if rt.break_points == 0),
            receptions_faced=rc.get("receptions_faced", 0),
            sideouts_earned=rc.get("sideouts_earned", 0),
            points_lost_receiving=rc.get("points_lost_receiving", 0),
        )

    to_evals = [te for te in timeline.timeout_evaluations if te.side == side]
    timeouts_effective = sum(1 for te in to_evals if te.stopped_opponent_run is True)
    rated_tos = [te.rating for te in to_evals if te.rating is not None]
    to_rating_sum = sum(rated_tos)
    to_rating_cnt = len(rated_tos)

    return SetSideAnalysis(
        side=side,
        points=points,
        won=won,
        first_server=bool(team_in.first_server),
        service_turns=len(own_turns),
        serves_attempted=serves_attempted,
        break_points=break_points,
        sideouts_earned=sideouts_earned,
        immediate_sideouts=immediate_sideouts,
        opponent_service_turns=len(opp_turns),
        opponent_serves_attempted=opp_serves_attempted,
        max_service_run=max_srv_run,
        max_bp_run=max_bp_run,
        runs_3_plus=srv_runs_3,
        runs_5_plus=srv_runs_5,
        bp_runs_3_plus=bp_runs_3,
        bp_runs_5_plus=bp_runs_5,
        single_serve_turns=single_srv_turns,
        zero_point_turns=zero_turns,
        service_run_distribution=srv_dist,
        bp_run_distribution=bp_dist,
        max_lead=max_lead,
        max_deficit_overcome=max_deficit_overcome if won else 0,
        timeouts_called=len(team_in.timeouts),
        timeouts_effective=timeouts_effective,
        timeout_rating_sum=to_rating_sum,
        timeout_rating_count=to_rating_cnt,
        substitutions_made=len(team_in.substitutions),
        substitutions_closed=sum(1 for s in team_in.substitutions if s.is_closed),
        money_time_points=money_pts,
        money_time_serves=clutch_counts.get("money_time_serves", 0),
        money_time_bp=clutch_counts.get("money_time_bp", 0),
        money_time_receptions=clutch_counts.get("money_time_receptions", 0),
        money_time_sideouts=clutch_counts.get("money_time_sideouts", 0),
        set_points_for=clutch_counts.get("set_points_for", 0),
        set_points_converted=clutch_counts.get("set_points_converted", 0),
        set_points_faced=clutch_counts.get("set_points_faced", 0),
        set_points_saved=clutch_counts.get("set_points_saved", 0),
        match_points_for=clutch_counts.get("match_points_for", 0),
        match_points_converted=clutch_counts.get("match_points_converted", 0),
        match_points_faced=clutch_counts.get("match_points_faced", 0),
        match_points_saved=clutch_counts.get("match_points_saved", 0),
        serves_under_sp_pressure=clutch_counts.get("serves_under_sp_pressure", 0),
        serves_under_sp_saved=clutch_counts.get("serves_under_sp_saved", 0),
        serves_under_mp_pressure=clutch_counts.get("serves_under_mp_pressure", 0),
        serves_under_mp_saved=clutch_counts.get("serves_under_mp_saved", 0),
        serves_for_sp=clutch_counts.get("serves_for_sp", 0),
        serves_for_sp_converted=clutch_counts.get("serves_for_sp_converted", 0),
        serves_for_mp=clutch_counts.get("serves_for_mp", 0),
        serves_for_mp_converted=clutch_counts.get("serves_for_mp_converted", 0),
        rotation_stats=rot_stats,
    )


def analyze_set(
    set_in: SetInput,
    *,
    is_deciding_set: bool = False,
    home_sets_before: int = 0,
    away_sets_before: int = 0,
    sets_to_win: int = 3,
) -> SetAnalysis:
    """Perform full service-order reconstruction and tactical analysis for one set."""
    tl = reconstruct_set_timeline(
        set_in.home,
        set_in.away,
        home_score=set_in.home_score,
        away_score=set_in.away_score,
        first_serving_side=set_in.first_serving_side,
        court_switch_home_score=set_in.court_switch_home_score,
        court_switch_away_score=set_in.court_switch_away_score,
        duration_minutes=set_in.duration_minutes,
    )
    winner_side: Side | None = (
        Side.HOME
        if set_in.home_score > set_in.away_score
        else (Side.AWAY if set_in.away_score > set_in.home_score else None)
    )
    max_lead_h, max_lead_a, max_def_winner, lead_changes, ties_count = _compute_flow_metrics(
        tl, set_in.home_score, set_in.away_score, winner_side
    )
    is_tiebreak_shape = is_deciding_set or set_in.number == 5 or set_in.court_switch_home_score is not None
    reg_target = 15 if is_tiebreak_shape else 25
    money_threshold = 11 if is_tiebreak_shape else 19
    is_close = abs(set_in.home_score - set_in.away_score) <= 2
    is_overtime = max(set_in.home_score, set_in.away_score) > reg_target

    rallies = tl.iter_rallies()
    empty_clutch: dict[Side, dict[str, int]] = {Side.HOME: {}, Side.AWAY: {}}
    empty_rots: dict[tuple[Side, int], dict[str, int]] = {}
    side_clutch, rot_rally_counts = (
        _compute_clutch_and_rotations(
            rallies,
            reg_target=reg_target,
            money_threshold=money_threshold,
            home_sets_before=home_sets_before,
            away_sets_before=away_sets_before,
            sets_to_win=sets_to_win,
        )
        if rallies
        else (empty_clutch, empty_rots)
    )

    home_side = _build_set_side_analysis(
        Side.HOME,
        set_in.home,
        set_in.home_score,
        winner_side == Side.HOME,
        tl,
        max_lead_h,
        max_def_winner,
        money_threshold,
        side_clutch[Side.HOME],
        rot_rally_counts,
    )
    away_side = _build_set_side_analysis(
        Side.AWAY,
        set_in.away,
        set_in.away_score,
        winner_side == Side.AWAY,
        tl,
        max_lead_a,
        max_def_winner,
        money_threshold,
        side_clutch[Side.AWAY],
        rot_rally_counts,
    )

    return SetAnalysis(
        set_number=set_in.number,
        home_score=set_in.home_score,
        away_score=set_in.away_score,
        winner_side=winner_side,
        duration_minutes=set_in.duration_minutes,
        duration_valid=tl.duration_valid,
        is_close_set=is_close,
        is_overtime_set=is_overtime,
        first_serving_side=set_in.first_serving_side,
        court_switch_home_score=set_in.court_switch_home_score,
        court_switch_away_score=set_in.court_switch_away_score,
        lead_changes=lead_changes,
        ties_count=ties_count,
        max_deficit_overcome_winner=max_def_winner,
        timeline=tl,
        home=home_side,
        away=away_side,
    )


def _merge_rotation_stats(items: Sequence[dict[int, RotationStats]]) -> dict[int, RotationStats]:
    acc: dict[int, list[RotationStats]] = defaultdict(list)
    for mapping in items:
        for rot, rs in mapping.items():
            acc[rot].append(rs)
    merged: dict[int, RotationStats] = {}
    for rot, rlist in sorted(acc.items()):
        merged[rot] = RotationStats(
            rotation_pos=rot,
            service_turns=sum(r.service_turns for r in rlist),
            serves_attempted=sum(r.serves_attempted for r in rlist),
            break_points=sum(r.break_points for r in rlist),
            points_lost_serving=sum(r.points_lost_serving for r in rlist),
            max_service_run=max((r.max_service_run for r in rlist), default=0),
            max_bp_run=max((r.max_bp_run for r in rlist), default=0),
            zero_point_turns=sum(r.zero_point_turns for r in rlist),
            receptions_faced=sum(r.receptions_faced for r in rlist),
            sideouts_earned=sum(r.sideouts_earned for r in rlist),
            points_lost_receiving=sum(r.points_lost_receiving for r in rlist),
        )
    return merged


def _resolve_sub_player_id(
    pid: int | None,
    jersey_str: str | None,
    side: Side,
    jersey_lookup: dict[tuple[Side, int], int],
) -> int | None:
    if pid is not None:
        return pid
    if jersey_str and jersey_str.isdigit():
        return jersey_lookup.get((side, int(jersey_str)))
    return None


def _compute_set_slot_intervals(
    side: Side,
    team_in: SetTeamInput,
    tot_rallies: int,
    rotation_size: int,
    jersey_lookup: dict[tuple[Side, int], int],
) -> tuple[bool, list[tuple[int, int, int, int]]]:
    """Return ``(lineup_exact, [(slot_pos, person_id, start_rally, end_rally), ...])``."""
    if not team_in.formation or tot_rallies <= 0:
        return False, []

    subs_by_pos: dict[int, list[Any]] = defaultdict(list)
    for idx, sub in enumerate(team_in.substitutions):
        subs_by_pos[sub.position].append((idx, sub))

    slot_intervals: list[tuple[int, int, int, int]] = []
    lineup_exact = True

    for pos in range(1, rotation_size + 1):
        j_str = team_in.formation.get(pos)
        cur_pid = _resolve_sub_player_id(team_in.player_ids.get(pos), j_str, side, jersey_lookup)
        cur_start = 0

        pos_subs = subs_by_pos.get(pos, [])
        # Check for closed sub flag with missing return sub row
        if any(s.is_closed for _, s in pos_subs) and len(pos_subs) == 1:
            lineup_exact = False

        sorted_pos_subs = sorted(
            pos_subs,
            key=lambda item: (
                (item[1].team_score + item[1].opponent_score)
                if (item[1].team_score is not None and item[1].opponent_score is not None)
                else 9999,
                item[0],
            ),
        )
        for _idx, sub in sorted_pos_subs:
            if sub.team_score is None or sub.opponent_score is None:
                lineup_exact = False
                continue
            r_idx = min(tot_rallies, max(0, sub.team_score + sub.opponent_score))
            if r_idx < cur_start:
                r_idx = cur_start
            if cur_pid is not None and r_idx > cur_start:
                slot_intervals.append((pos, cur_pid, cur_start, r_idx))
            pid_in = _resolve_sub_player_id(sub.player_in_id, sub.player_in_jersey, side, jersey_lookup)
            cur_pid = pid_in
            cur_start = r_idx

        if cur_pid is not None and tot_rallies > cur_start:
            slot_intervals.append((pos, cur_pid, cur_start, tot_rallies))

    return lineup_exact, slot_intervals


def _compute_set_presence_intervals(
    side: Side,
    team_in: SetTeamInput,
    tot_rallies: int,
    rotation_size: int,
    jersey_lookup: dict[tuple[Side, int], int],
) -> tuple[bool, dict[int, list[tuple[int, int]]]]:
    """Return ``(lineup_exact, {person_id: [(start_rally, end_rally), ...]})`` for one side in one set."""
    lineup_exact, slot_intervals = _compute_set_slot_intervals(
        side, team_in, tot_rallies, rotation_size, jersey_lookup
    )
    intervals: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for _pos, pid, a, b in slot_intervals:
        intervals[pid].append((a, b))
    return lineup_exact, intervals


def analyze_match(
    *,
    match_id: int | None,
    code: str,
    has_fdme: bool,
    home_team_season_id: int | None,
    away_team_season_id: int | None,
    winner_side: Side | None,
    home_sets_override: int | None,
    away_sets_override: int | None,
    duration_minutes: int | None,
    sets: Sequence[SetInput],
    players: Sequence[MatchPlayerInput],
    sanctions: Sequence[SanctionInput] = (),
) -> MatchAnalysis:
    """Compute complete match, set, team, and player statistics from normalized match facts."""
    ordered_sets = sorted(sets, key=lambda s: s.number)
    max_set_num = max((s.number for s in ordered_sets), default=0)

    # Infer match format (best-of-3 vs best-of-5) for accurate match-point detection
    raw_h_wins = sum(1 for s in ordered_sets if s.home_score > s.away_score)
    raw_a_wins = sum(1 for s in ordered_sets if s.away_score > s.home_score)
    eff_h_sets_hint = home_sets_override if home_sets_override is not None else raw_h_wins
    eff_a_sets_hint = away_sets_override if away_sets_override is not None else raw_a_wins
    if max(eff_h_sets_hint, eff_a_sets_hint) >= 3 or max_set_num >= 4:
        sets_to_win = 3
    elif (max(eff_h_sets_hint, eff_a_sets_hint) == 2 and max_set_num <= 3) or any(
        s.number == 3 and s.court_switch_home_score is not None for s in ordered_sets
    ):
        sets_to_win = 2
    else:
        sets_to_win = 3

    set_analyses: list[SetAnalysis] = []
    h_sets_before = 0
    a_sets_before = 0
    for s in ordered_sets:
        is_dec = s.number == 5 or (
            s.number == 3 and sets_to_win == 2 and (max_set_num == 3 or s.court_switch_home_score is not None)
        )
        sa = analyze_set(
            s,
            is_deciding_set=is_dec,
            home_sets_before=h_sets_before,
            away_sets_before=a_sets_before,
            sets_to_win=sets_to_win,
        )
        set_analyses.append(sa)
        if sa.winner_side == Side.HOME:
            h_sets_before += 1
        elif sa.winner_side == Side.AWAY:
            a_sets_before += 1

    h_sets = (
        home_sets_override
        if home_sets_override is not None
        else sum(1 for s in set_analyses if s.winner_side == Side.HOME)
    )
    a_sets = (
        away_sets_override
        if away_sets_override is not None
        else sum(1 for s in set_analyses if s.winner_side == Side.AWAY)
    )
    eff_winner = winner_side
    if eff_winner is None and h_sets != a_sets:
        eff_winner = Side.HOME if h_sets > a_sets else Side.AWAY

    h_pts = sum(s.home_score for s in set_analyses)
    a_pts = sum(s.away_score for s in set_analyses)

    # Check match-level comebacks (trailing in set score at some point before winning)
    running_h, running_a = 0, 0
    was_down_winner = False
    down_0_2 = False
    for s in set_analyses:
        if s.winner_side == Side.HOME:
            running_h += 1
        elif s.winner_side == Side.AWAY:
            running_a += 1
        if eff_winner == Side.HOME and running_h < running_a:
            was_down_winner = True
            if running_h == 0 and running_a == 2:
                down_0_2 = True
        elif eff_winner == Side.AWAY and running_a < running_h:
            was_down_winner = True
            if running_a == 0 and running_h == 2:
                down_0_2 = True

    valid_sets = sum(1 for s in set_analyses if s.timeline.timeline_valid)
    all_valid = bool(set_analyses) and valid_sets == len(set_analyses)
    has_flow_data = valid_sets > 0
    tiebreak_played = any(s.set_number == 5 for s in set_analyses) or (
        sets_to_win == 2 and len(set_analyses) == 3
    )

    anomalies: list[MatchAnomalyItem] = []

    if set_analyses and (raw_h_wins != h_sets or raw_a_wins != a_sets) and (
        home_sets_override is not None and away_sets_override is not None
    ):
        anomalies.append(
            MatchAnomalyItem(
                category="SCORE_SETS_MISMATCH",
                severity="WARNING",
                status="DETECTED",
                field_name="home_sets/away_sets",
                original_value=f"sets_sum={raw_h_wins}-{raw_a_wins}",
                corrected_value=f"match={h_sets}-{a_sets}",
                description=(
                    f"Écart entre le score en sets du match ({h_sets}-{a_sets}) "
                    f"et la somme des sets ({raw_h_wins}-{raw_a_wins})."
                ),
            )
        )

    if duration_minutes is not None and (duration_minutes <= 0 or duration_minutes > 300):
        anomalies.append(
            MatchAnomalyItem(
                category="INVALID_DURATION",
                severity="WARNING",
                status="EXCLUDED",
                field_name="duration_minutes",
                original_value=str(duration_minutes),
                corrected_value="Exclue des moyennes de durée",
                description=f"Durée totale de match aberrante ({duration_minutes} min).",
            )
        )

    # Side-level lineup availability: every played set has non-empty starting formation
    side_has_lineup: dict[Side, bool] = {
        Side.HOME: bool(ordered_sets) and all(bool(s.home.formation) for s in ordered_sets),
        Side.AWAY: bool(ordered_sets) and all(bool(s.away.formation) for s in ordered_sets),
    }
    has_lineup_data = side_has_lineup[Side.HOME] or side_has_lineup[Side.AWAY]

    # Per-player match accumulation
    p_acc: dict[tuple[Side, int], dict[str, Any]] = {}
    jersey_lookup: dict[tuple[Side, int], int] = {}
    for pl in players:
        if pl.jersey is not None:
            jersey_lookup[(pl.side, pl.jersey)] = pl.person_id
        p_acc[(pl.side, pl.person_id)] = {
            "meta": pl,
            "sets_started": set(),
            "sets_subbed_in": set(),
            "sets_subbed_out": set(),
            "sets_won_started": 0,
            "sets_lost_started": 0,
            "point_diff_started": 0,
            "starting_positions": defaultdict(int),
            "rallies_played": 0,
            "match_rallies_known": 0,
            "presence_exact": True,
            "court_time_minutes": 0.0,
            "known_duration_minutes": 0.0,
            "on_court_points_for": 0,
            "on_court_points_against": 0,
            "service_turns": 0,
            "serves_attempted": 0,
            "points_won_serving": 0,
            "max_service_run": 0,
            "max_bp_run": 0,
            "runs_3_plus": 0,
            "runs_5_plus": 0,
            "bp_runs_3_plus": 0,
            "bp_runs_5_plus": 0,
            "single_serve_turns": 0,
            "zero_point_turns": 0,
            "srv_dist": defaultdict(int),
            "bp_dist": defaultdict(int),
            "serves_under_mp_pressure": 0,
            "serves_under_mp_saved": 0,
            "serves_under_mp_lost": 0,
            "serves_under_sp_pressure": 0,
            "serves_under_sp_saved": 0,
            "serves_under_sp_lost": 0,
            "serves_for_mp": 0,
            "serves_for_mp_converted": 0,
            "serves_for_sp": 0,
            "serves_for_sp_converted": 0,
            "money_time_serves": 0,
            "money_time_bp": 0,
            "subs_in": 0,
            "subs_out": 0,
            "closed_subs": 0,
            "sub_entry_score_diff_sum": 0,
            "sub_entry_score_diff_cnt": 0,
            "sanctions_count": 0,
            "sanctions_by_type": defaultdict(int),
            "rot_acc": defaultdict(lambda: defaultdict(int)),
        }

    h_sets_prog = 0
    a_sets_prog = 0
    for s_in, s_an in zip(ordered_sets, set_analyses, strict=True):
        tot_rallies = s_in.home_score + s_in.away_score
        if not s_an.timeline.duration_valid and s_in.duration_minutes is not None:
            anomalies.append(
                MatchAnomalyItem(
                    category="INVALID_DURATION",
                    severity="WARNING",
                    status="EXCLUDED",
                    field_name=f"set_{s_in.number}.duration_minutes",
                    original_value=str(s_in.duration_minutes),
                    corrected_value="Exclue du temps de jeu et points/min",
                    description=(
                        f"Set {s_in.number} ({s_in.home_score}-{s_in.away_score}) : "
                        f"durée aberrante ({s_in.duration_minutes} min)."
                    ),
                )
            )
        if not s_an.timeline.timeline_valid:
            if s_an.timeline.is_summary_only:
                anomalies.append(
                    MatchAnomalyItem(
                        category="SUMMARY_ONLY_FLOW",
                        severity="WARNING",
                        status="EXCLUDED",
                        field_name=f"set_{s_in.number}.services",
                        original_value="; ".join(s_an.timeline.warnings),
                        corrected_value="timeline_valid=False (stats service/rotation/clutch exclues)",
                        description=(
                            f"Set {s_in.number} ({s_in.home_score}-{s_in.away_score}) : "
                            "feuille sans déroulé détaillé (résultats finaux uniquement), "
                            "exclu pour éviter de fausses séries."
                        ),
                    )
                )
            elif any(w in ("missing_service_turns", "missing_first_serving_side") for w in s_an.timeline.warnings) and (
                s_in.home.services or s_in.away.services or s_in.home.formation or s_in.away.formation
            ):
                anomalies.append(
                    MatchAnomalyItem(
                        category="MISSING_FLOW",
                        severity="INFO",
                        status="EXCLUDED",
                        field_name=f"set_{s_in.number}.services",
                        original_value="; ".join(s_an.timeline.warnings),
                        corrected_value="timeline_valid=False",
                        description=f"Set {s_in.number} : données de déroulé de service incomplètes.",
                    )
                )
            elif not s_an.timeline.is_summary_only and s_an.timeline.warnings:
                anomalies.append(
                    MatchAnomalyItem(
                        category="TIMELINE_INCONSISTENT",
                        severity="WARNING",
                        status="EXCLUDED",
                        field_name=f"set_{s_in.number}.timeline",
                        original_value="; ".join(s_an.timeline.warnings),
                        corrected_value="timeline_valid=False",
                        description=(
                            f"Set {s_in.number} : incohérence de saisie chronologique "
                            f"({', '.join(s_an.timeline.warnings)})."
                        ),
                    )
                )

        rallies = s_an.timeline.iter_rallies() if s_an.timeline.timeline_valid else []

        for side, team_in in ((Side.HOME, s_in.home), (Side.AWAY, s_in.away)):
            team_pts = s_in.home_score if side == Side.HOME else s_in.away_score
            opp_pts = s_in.away_score if side == Side.HOME else s_in.home_score
            won_set = s_an.winner_side == side

            # Starting positions
            started_in_set: set[int] = set()
            for pos, j_str in team_in.formation.items():
                pid = _resolve_sub_player_id(team_in.player_ids.get(pos), j_str, side, jersey_lookup)
                if pid is not None and (side, pid) in p_acc:
                    st = p_acc[(side, pid)]
                    if st["meta"].is_libero:
                        anomalies.append(
                            MatchAnomalyItem(
                                category="LIBERO_IN_FORMATION_OR_SUB",
                                severity="WARNING",
                                status="EXCLUDED",
                                field_name=f"set_{s_in.number}.{side.value}.formation[{pos}]",
                                original_value=f"#{j_str} (libéro)",
                                corrected_value="Présence terrain conservée à inconnu (libéro)",
                                description=(
                                    f"Set {s_in.number} ({side.value}) : "
                                    f"joueur #{j_str} marqué libéro apparaît dans la formation de départ."
                                ),
                            )
                        )
                    st["sets_started"].add(s_in.number)
                    st["starting_positions"][pos] += 1
                    if pid not in started_in_set:
                        started_in_set.add(pid)
                        if s_an.winner_side is not None:
                            if won_set:
                                st["sets_won_started"] += 1
                            else:
                                st["sets_lost_started"] += 1
                        st["point_diff_started"] += team_pts - opp_pts

            # Substitutions
            for sub in team_in.substitutions:
                pid_in = _resolve_sub_player_id(sub.player_in_id, sub.player_in_jersey, side, jersey_lookup)
                pid_out = _resolve_sub_player_id(sub.player_out_id, sub.player_out_jersey, side, jersey_lookup)

                if pid_in is not None and (side, pid_in) in p_acc:
                    st_in = p_acc[(side, pid_in)]
                    if st_in["meta"].is_libero:
                        anomalies.append(
                            MatchAnomalyItem(
                                category="LIBERO_IN_FORMATION_OR_SUB",
                                severity="WARNING",
                                status="EXCLUDED",
                                field_name=f"set_{s_in.number}.{side.value}.sub_in",
                                original_value=f"#{sub.player_in_jersey}",
                                corrected_value="Présence terrain conservée à inconnu (libéro)",
                                description=(
                                    f"Set {s_in.number} ({side.value}) : "
                                    f"joueur #{sub.player_in_jersey} marqué libéro apparaît dans un remplacement."
                                ),
                            )
                        )
                    st_in["sets_subbed_in"].add(s_in.number)
                    st_in["subs_in"] += 1
                    if sub.is_closed:
                        st_in["closed_subs"] += 1
                    if sub.team_score is not None and sub.opponent_score is not None:
                        st_in["sub_entry_score_diff_sum"] += sub.team_score - sub.opponent_score
                        st_in["sub_entry_score_diff_cnt"] += 1
                if pid_out is not None and (side, pid_out) in p_acc:
                    st_out = p_acc[(side, pid_out)]
                    st_out["sets_subbed_out"].add(s_in.number)
                    st_out["subs_out"] += 1

            # Court presence, exact playing time & per-rotation win/loss stats (excluding liberos)
            if side_has_lineup[side] and tot_rallies > 0:
                lineup_exact, slot_intervals = _compute_set_slot_intervals(
                    side, team_in, tot_rallies, s_an.timeline.rotation_size, jersey_lookup
                )
                rot_size = s_an.timeline.rotation_size
                slots_by_pid: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
                for slot_pos, s_pid, a, b in slot_intervals:
                    slots_by_pid[s_pid].append((slot_pos, a, b))

                rallies_indexed = len(rallies) == tot_rallies
                for (p_side, pid), st in p_acc.items():
                    if p_side != side or st["meta"].is_libero:
                        continue
                    if not lineup_exact:
                        st["presence_exact"] = False
                        continue
                    st["match_rallies_known"] += tot_rallies
                    p_slots = slots_by_pid.get(pid, ())
                    r_played = sum(b - a for _sp, a, b in p_slots)
                    st["rallies_played"] += r_played
                    if s_an.timeline.duration_valid and s_in.duration_minutes is not None:
                        st["known_duration_minutes"] += float(s_in.duration_minutes)
                        st["court_time_minutes"] += float(s_in.duration_minutes) * (r_played / tot_rallies)

                    if p_slots and rallies:
                        rot_acc = st["rot_acc"]
                        for slot_pos, a, b in p_slots:
                            seg = rallies[a:b] if rallies_indexed else [rl for rl in rallies if a < rl.rally_index <= b]
                            for rl in seg:
                                won_rally = rl.winner_side == side
                                if won_rally:
                                    st["on_court_points_for"] += 1
                                else:
                                    st["on_court_points_against"] += 1
                                team_rot = (
                                    rl.serving_rotation_pos if rl.serving_side == side else rl.receiving_rotation_pos
                                )
                                zone = ((slot_pos - team_rot) % rot_size) + 1
                                rz = rot_acc[zone]
                                rz["rallies_played"] += 1
                                if won_rally:
                                    rz["points_won"] += 1
                                else:
                                    rz["points_lost"] += 1
                                if rl.serving_side == side:
                                    rz["serves_attempted"] += 1
                                    if rl.is_break_point:
                                        rz["break_points"] += 1
                                else:
                                    rz["receptions_faced"] += 1
                                    if rl.is_sideout:
                                        rz["sideouts_earned"] += 1

        # Service turns & clutch rally attribution (ONLY when timeline is genuinely valid!)
        if s_an.timeline.timeline_valid:
            for turn in s_an.timeline.turns:
                if not turn.is_actual_serve_turn:
                    continue
                pid = _resolve_sub_player_id(turn.server_person_id, turn.server_jersey, turn.side, jersey_lookup)
                if pid is None or (turn.side, pid) not in p_acc:
                    continue
                st = p_acc[(turn.side, pid)]
                srv_run = turn.service_run
                bp = turn.break_points
                st["service_turns"] += 1
                st["serves_attempted"] += turn.serves_attempted
                st["points_won_serving"] += bp
                if srv_run > st["max_service_run"]:
                    st["max_service_run"] = srv_run
                if bp > st["max_bp_run"]:
                    st["max_bp_run"] = bp
                if srv_run >= 3:
                    st["runs_3_plus"] += 1
                if srv_run >= 5:
                    st["runs_5_plus"] += 1
                if bp >= 3:
                    st["bp_runs_3_plus"] += 1
                if bp >= 5:
                    st["bp_runs_5_plus"] += 1
                if srv_run == 1:
                    st["single_serve_turns"] += 1
                if bp == 0:
                    st["zero_point_turns"] += 1
                st["srv_dist"][srv_run] += 1
                st["bp_dist"][bp] += 1

            is_tiebreak_shape = (
                s_in.number == 5
                or (
                    s_in.number == 3
                    and sets_to_win == 2
                    and (max_set_num == 3 or s_in.court_switch_home_score is not None)
                )
                or s_in.court_switch_home_score is not None
            )
            reg_target = 15 if is_tiebreak_shape else 25
            money_threshold = 11 if is_tiebreak_shape else 19

            for rl in rallies:
                pid = _resolve_sub_player_id(rl.server_person_id, rl.server_jersey, rl.serving_side, jersey_lookup)
                if pid is None or (rl.serving_side, pid) not in p_acc:
                    continue
                st = p_acc[(rl.serving_side, pid)]
                if rl.start_home > money_threshold or rl.start_away > money_threshold:
                    st["money_time_serves"] += 1
                    if rl.is_break_point:
                        st["money_time_bp"] += 1

                h_has_sp = rl.start_home >= reg_target - 1 and rl.start_home > rl.start_away
                a_has_sp = rl.start_away >= reg_target - 1 and rl.start_away > rl.start_home
                h_has_mp = h_has_sp and h_sets_prog == sets_to_win - 1
                a_has_mp = a_has_sp and a_sets_prog == sets_to_win - 1

                opp_sp = a_has_sp if rl.serving_side == Side.HOME else h_has_sp
                own_sp = h_has_sp if rl.serving_side == Side.HOME else a_has_sp
                opp_mp = a_has_mp if rl.serving_side == Side.HOME else h_has_mp
                own_mp = h_has_mp if rl.serving_side == Side.HOME else a_has_mp

                if opp_sp:
                    st["serves_under_sp_pressure"] += 1
                    if rl.winner_side == rl.serving_side:
                        st["serves_under_sp_saved"] += 1
                    else:
                        st["serves_under_sp_lost"] += 1
                if opp_mp:
                    st["serves_under_mp_pressure"] += 1
                    if rl.winner_side == rl.serving_side:
                        st["serves_under_mp_saved"] += 1
                    else:
                        st["serves_under_mp_lost"] += 1
                if own_sp:
                    st["serves_for_sp"] += 1
                    if rl.winner_side == rl.serving_side:
                        st["serves_for_sp_converted"] += 1
                if own_mp:
                    st["serves_for_mp"] += 1
                    if rl.winner_side == rl.serving_side:
                        st["serves_for_mp_converted"] += 1

        if s_an.winner_side == Side.HOME:
            h_sets_prog += 1
        elif s_an.winner_side == Side.AWAY:
            a_sets_prog += 1

    # Sanctions (match-level + set-level)
    all_sanctions = list(sanctions) + [sc for s in ordered_sets for sc in s.sanctions]
    side_sanctions: dict[Side, dict[str, int]] = {Side.HOME: defaultdict(int), Side.AWAY: defaultdict(int)}
    for sc in all_sanctions:
        s_key = sc.sanction_type.value
        side_sanctions[sc.side][s_key] += 1
        pid = _resolve_sub_player_id(sc.person_id, sc.player_jersey, sc.side, jersey_lookup)
        if pid is not None and (sc.side, pid) in p_acc:
            p_acc[(sc.side, pid)]["sanctions_count"] += 1
            p_acc[(sc.side, pid)]["sanctions_by_type"][s_key] += 1

    player_results: list[PlayerMatchComputedStats] = []
    used_by_side: dict[Side, int] = {Side.HOME: 0, Side.AWAY: 0}
    listed_by_side: dict[Side, int] = {Side.HOME: 0, Side.AWAY: 0}

    for (side, _pid), st in p_acc.items():
        meta: MatchPlayerInput = st["meta"]
        listed_by_side[side] += 1
        started_set = st["sets_started"]
        subbed_in_set = st["sets_subbed_in"]
        subbed_out_set = st["sets_subbed_out"]
        played_set = started_set | subbed_in_set
        completed_set = started_set - subbed_out_set
        if played_set:
            used_by_side[side] += 1

        lineup_known = (not meta.is_libero) and side_has_lineup[side] and st["presence_exact"]
        rallies_played: int | None = None
        match_rallies_known: int | None = None
        court_presence_pct: float | None = None
        court_time_minutes: float | None = None
        known_duration_minutes: float | None = None
        is_dnp: bool | None = None
        is_full_starter: bool | None = None
        is_ever_present: bool | None = None
        is_sub_only: bool | None = None

        if lineup_known and st["match_rallies_known"] > 0:
            r_played_int = int(st["rallies_played"])
            m_known_int = int(st["match_rallies_known"])
            rallies_played = r_played_int
            match_rallies_known = m_known_int
            court_presence_pct = round(r_played_int / m_known_int * 100.0, 2)
            if st["known_duration_minutes"] > 0:
                court_time_minutes = round(st["court_time_minutes"], 2)
                known_duration_minutes = round(st["known_duration_minutes"], 2)
            tot_sets_n = len(set_analyses)
            is_dnp = len(played_set) == 0
            is_full_starter = tot_sets_n > 0 and len(started_set) == tot_sets_n
            is_ever_present = is_full_starter and len(completed_set) == tot_sets_n
            is_sub_only = len(started_set) == 0 and len(subbed_in_set) > 0

        won_m: bool | None = (eff_winner == side) if eff_winner is not None else None
        srv_dist = {str(k): st["srv_dist"][k] for k in sorted(st["srv_dist"])}
        bp_dist = {str(k): st["bp_dist"][k] for k in sorted(st["bp_dist"])}
        p_rot_stats = {
            zone: PlayerRotationStats(
                rotation_pos=zone,
                rallies_played=vals.get("rallies_played", 0),
                points_won=vals.get("points_won", 0),
                points_lost=vals.get("points_lost", 0),
                serves_attempted=vals.get("serves_attempted", 0),
                break_points=vals.get("break_points", 0),
                receptions_faced=vals.get("receptions_faced", 0),
                sideouts_earned=vals.get("sideouts_earned", 0),
            )
            for zone, vals in sorted(st["rot_acc"].items())
        }
        played_match_bool = len(played_set) > 0
        is_five_set = len(set_analyses) == 5

        player_results.append(
            PlayerMatchComputedStats(
                person_id=meta.person_id,
                team_season_id=meta.team_season_id,
                side=side,
                jersey=meta.jersey,
                is_captain=meta.is_captain,
                is_libero=meta.is_libero,
                won_match=won_m,
                lineup_known=lineup_known,
                sets_started=len(started_set),
                sets_subbed_in=len(subbed_in_set),
                sets_subbed_out=len(subbed_out_set),
                sets_played=len(played_set),
                sets_completed=len(completed_set),
                sets_won_when_started=st["sets_won_started"],
                sets_lost_when_started=st["sets_lost_started"],
                team_point_diff_when_started=st["point_diff_started"],
                starting_positions=dict(st["starting_positions"]),
                rallies_played=rallies_played,
                match_rallies_known=match_rallies_known,
                court_presence_pct=court_presence_pct,
                court_time_minutes=court_time_minutes,
                known_duration_minutes=known_duration_minutes,
                is_dnp=is_dnp,
                is_full_starter=is_full_starter,
                is_ever_present=is_ever_present,
                is_sub_only=is_sub_only,
                on_court_points_for=st["on_court_points_for"],
                on_court_points_against=st["on_court_points_against"],
                service_turns=st["service_turns"],
                serves_attempted=st["serves_attempted"],
                points_won_serving=st["points_won_serving"],
                max_service_run=st["max_service_run"],
                max_bp_run=st["max_bp_run"],
                runs_3_plus=st["runs_3_plus"],
                runs_5_plus=st["runs_5_plus"],
                bp_runs_3_plus=st["bp_runs_3_plus"],
                bp_runs_5_plus=st["bp_runs_5_plus"],
                single_serve_turns=st["single_serve_turns"],
                zero_point_turns=st["zero_point_turns"],
                service_run_distribution=srv_dist,
                bp_run_distribution=bp_dist,
                serves_under_mp_pressure=st["serves_under_mp_pressure"],
                serves_under_mp_saved=st["serves_under_mp_saved"],
                serves_under_mp_lost=st["serves_under_mp_lost"],
                serves_under_sp_pressure=st["serves_under_sp_pressure"],
                serves_under_sp_saved=st["serves_under_sp_saved"],
                serves_under_sp_lost=st["serves_under_sp_lost"],
                serves_for_mp=st["serves_for_mp"],
                serves_for_mp_converted=st["serves_for_mp_converted"],
                serves_for_sp=st["serves_for_sp"],
                serves_for_sp_converted=st["serves_for_sp_converted"],
                money_time_serves=st["money_time_serves"],
                money_time_bp=st["money_time_bp"],
                subs_in=st["subs_in"],
                subs_out=st["subs_out"],
                closed_subs=st["closed_subs"],
                sub_entry_score_diff_sum=st["sub_entry_score_diff_sum"],
                sub_entry_score_diff_cnt=st["sub_entry_score_diff_cnt"],
                sanctions_count=st["sanctions_count"],
                sanctions_by_type=dict(st["sanctions_by_type"]),
                rotation_stats=p_rot_stats,
                tiebreak_played=bool(tiebreak_played and played_match_bool),
                tiebreak_won=(won_m if (tiebreak_played and played_match_bool) else None),
                five_set_match=bool(is_five_set and played_match_bool),
            )
        )

    def _build_team_stats(side: Side, ts_id: int | None) -> TeamMatchComputedStats:
        sides_data = [s.home if side == Side.HOME else s.away for s in set_analyses]
        s_won = h_sets if side == Side.HOME else a_sets
        s_lost = a_sets if side == Side.HOME else h_sets
        p_for = h_pts if side == Side.HOME else a_pts
        p_against = a_pts if side == Side.HOME else h_pts
        sanc_map = dict(side_sanctions[side])
        srv_first_sets = [
            sd for s_an, sd in zip(set_analyses, sides_data, strict=True) if s_an.first_serving_side == side
        ]
        rcv_first_sets = [
            sd
            for s_an, sd in zip(set_analyses, sides_data, strict=True)
            if s_an.first_serving_side is not None and s_an.first_serving_side != side
        ]
        return TeamMatchComputedStats(
            side=side,
            team_season_id=ts_id,
            won=(eff_winner == side) if eff_winner is not None else None,
            sets_won=s_won,
            sets_lost=s_lost,
            points_for=p_for,
            points_against=p_against,
            service_turns=sum(sd.service_turns for sd in sides_data),
            serves_attempted=sum(sd.serves_attempted for sd in sides_data),
            break_points=sum(sd.break_points for sd in sides_data),
            sideouts_earned=sum(sd.sideouts_earned for sd in sides_data),
            immediate_sideouts=sum(sd.immediate_sideouts for sd in sides_data),
            opponent_service_turns=sum(sd.opponent_service_turns for sd in sides_data),
            opponent_serves_attempted=sum(sd.opponent_serves_attempted for sd in sides_data),
            max_service_run=max((sd.max_service_run for sd in sides_data), default=0),
            max_bp_run=max((sd.max_bp_run for sd in sides_data), default=0),
            runs_3_plus=sum(sd.runs_3_plus for sd in sides_data),
            runs_5_plus=sum(sd.runs_5_plus for sd in sides_data),
            bp_runs_3_plus=sum(sd.bp_runs_3_plus for sd in sides_data),
            bp_runs_5_plus=sum(sd.bp_runs_5_plus for sd in sides_data),
            single_serve_turns=sum(sd.single_serve_turns for sd in sides_data),
            zero_point_turns=sum(sd.zero_point_turns for sd in sides_data),
            service_run_distribution=merge_int_distributions([sd.service_run_distribution for sd in sides_data]),
            bp_run_distribution=merge_int_distributions([sd.bp_run_distribution for sd in sides_data]),
            timeouts_called=sum(sd.timeouts_called for sd in sides_data),
            timeouts_effective=sum(sd.timeouts_effective for sd in sides_data),
            timeout_rating_sum=sum(sd.timeout_rating_sum for sd in sides_data),
            timeout_rating_count=sum(sd.timeout_rating_count for sd in sides_data),
            substitutions_made=sum(sd.substitutions_made for sd in sides_data),
            substitutions_closed=sum(sd.substitutions_closed for sd in sides_data),
            sanctions_count=sum(sanc_map.values()),
            sanctions_by_type=sanc_map,
            players_listed=listed_by_side[side],
            players_used=used_by_side[side],
            max_lead=max((sd.max_lead for sd in sides_data), default=0),
            max_deficit_overcome_set=max((sd.max_deficit_overcome for sd in sides_data), default=0),
            comeback_sets=sum(1 for sd in sides_data if sd.won and sd.max_deficit_overcome >= 4),
            set_points_for=sum(sd.set_points_for for sd in sides_data),
            set_points_converted=sum(sd.set_points_converted for sd in sides_data),
            set_points_faced=sum(sd.set_points_faced for sd in sides_data),
            set_points_saved=sum(sd.set_points_saved for sd in sides_data),
            match_points_for=sum(sd.match_points_for for sd in sides_data),
            match_points_converted=sum(sd.match_points_converted for sd in sides_data),
            match_points_faced=sum(sd.match_points_faced for sd in sides_data),
            match_points_saved=sum(sd.match_points_saved for sd in sides_data),
            serves_under_mp_pressure=sum(sd.serves_under_mp_pressure for sd in sides_data),
            serves_under_mp_saved=sum(sd.serves_under_mp_saved for sd in sides_data),
            serves_for_mp=sum(sd.serves_for_mp for sd in sides_data),
            serves_for_mp_converted=sum(sd.serves_for_mp_converted for sd in sides_data),
            money_time_serves=sum(sd.money_time_serves for sd in sides_data),
            money_time_bp=sum(sd.money_time_bp for sd in sides_data),
            money_time_receptions=sum(sd.money_time_receptions for sd in sides_data),
            money_time_sideouts=sum(sd.money_time_sideouts for sd in sides_data),
            sets_played_serving_first=len(srv_first_sets),
            sets_won_serving_first=sum(1 for sd in srv_first_sets if sd.won),
            sets_played_receiving_first=len(rcv_first_sets),
            sets_won_receiving_first=sum(1 for sd in rcv_first_sets if sd.won),
            rotation_stats=_merge_rotation_stats([sd.rotation_stats for sd in sides_data]),
        )

    eff_duration = (
        duration_minutes if (duration_minutes is not None and 0 < duration_minutes <= 300) else None
    )

    return MatchAnalysis(
        match_id=match_id,
        code=code,
        statistics_version=STATISTICS_VERSION,
        has_fdme=has_fdme,
        has_flow_data=has_flow_data,
        has_lineup_data=has_lineup_data,
        total_sets=len(set_analyses),
        timeline_valid_sets=valid_sets,
        all_timelines_valid=all_valid,
        winner_side=eff_winner,
        home_sets=h_sets,
        away_sets=a_sets,
        home_points=h_pts,
        away_points=a_pts,
        duration_minutes=eff_duration,
        tiebreak_played=tiebreak_played,
        comeback_match=was_down_winner,
        comeback_from_0_2=down_0_2,
        close_sets_count=sum(1 for s in set_analyses if s.is_close_set),
        lead_changes=sum(s.lead_changes for s in set_analyses),
        ties_count=sum(s.ties_count for s in set_analyses),
        sets=set_analyses,
        home_team=_build_team_stats(Side.HOME, home_team_season_id),
        away_team=_build_team_stats(Side.AWAY, away_team_season_id),
        players=player_results,
        anomalies=anomalies,
    )
