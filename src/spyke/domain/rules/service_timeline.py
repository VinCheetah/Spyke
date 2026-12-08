"""Deterministic reconstruction of chronological service order and set timeline from FDME data."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from spyke.domain.enums import Side, TypeSanction


@dataclass(frozen=True, slots=True)
class SubstitutionInput:
    """Normalized substitution input independent of DTO or ORM representation."""

    side: Side
    position: int
    player_in_jersey: str | None = None
    player_out_jersey: str | None = None
    player_in_id: int | None = None
    player_out_id: int | None = None
    team_score: int | None = None
    opponent_score: int | None = None
    is_closed: bool = False
    order_index: int = 0


@dataclass(frozen=True, slots=True)
class TimeoutInput:
    """Normalized timeout input independent of DTO or ORM representation."""

    side: Side
    team_score: int
    opponent_score: int
    order_index: int = 0


@dataclass(frozen=True, slots=True)
class SanctionInput:
    """Normalized sanction input independent of DTO or ORM representation."""

    side: Side
    sanction_type: TypeSanction
    player_jersey: str | None = None
    person_id: int | None = None
    team_score: int | None = None
    opponent_score: int | None = None


@dataclass(frozen=True, slots=True)
class SetTeamInput:
    """Per-team per-set FDME state required to reconstruct chronological service turns."""

    side: Side
    formation: dict[int, str] = field(default_factory=dict[int, str])
    player_ids: dict[int, int | None] = field(default_factory=dict[int, int | None])
    services: dict[int, list[int]] = field(default_factory=dict[int, list[int]])
    first_server: bool | None = None
    had_initial_x: bool = False
    final_service_position: int | None = None
    substitutions: Sequence[SubstitutionInput] = ()
    timeouts: Sequence[TimeoutInput] = ()


@dataclass(frozen=True, slots=True)
class ServiceTurn:
    """Single uninterrupted service turn in chronological order within a set."""

    turn_index: int
    side: Side
    column_pos: int
    rotation_pos: int
    server_jersey: str | None
    server_person_id: int | None
    start_score_home: int
    start_score_away: int
    end_score_home: int
    end_score_away: int
    break_points: int
    serves_attempted: int
    won_set_on_serve: bool

    @property
    def is_actual_serve_turn(self) -> bool:
        """Return False only for the terminal side-out rotation marker (0 serves attempted)."""
        return self.serves_attempted > 0

    @property
    def service_run(self) -> int:
        """Number of consecutive serves executed by this player on this turn (starts at 1)."""
        return self.serves_attempted

    @property
    def team_start_score(self) -> int:
        return self.start_score_home if self.side == Side.HOME else self.start_score_away

    @property
    def team_end_score(self) -> int:
        return self.end_score_home if self.side == Side.HOME else self.end_score_away

    @property
    def opponent_score_during_turn(self) -> int:
        return self.start_score_away if self.side == Side.HOME else self.start_score_home


@dataclass(frozen=True, slots=True)
class TimeoutEvaluation:
    """Timeout linked to its chronological context, immediate impact, and trend rating."""

    side: Side
    team_score: int
    opponent_score: int
    serving_side: Side | None
    turn_index: int | None
    opponent_points_after_on_turn: int | None
    stopped_opponent_run: bool | None
    rating: float | None = None
    pre_trend: float | None = None
    post_trend: float | None = None
    trend_delta: float | None = None


@dataclass(frozen=True, slots=True)
class RallyEvent:
    """Single deterministic point/rally reconstructed from a valid set timeline."""

    rally_index: int
    turn_index: int
    serving_side: Side
    receiving_side: Side
    serving_rotation_pos: int
    receiving_rotation_pos: int
    server_person_id: int | None
    server_jersey: str | None
    start_home: int
    start_away: int
    end_home: int
    end_away: int
    winner_side: Side
    is_break_point: bool
    is_sideout: bool
    serve_number_in_turn: int


@dataclass(frozen=True, slots=True)
class SetTimeline:
    """Complete reconstructed chronological unfolding of one volleyball set."""

    home_score: int
    away_score: int
    first_serving_side: Side | None
    rotation_size: int
    timeline_valid: bool
    warnings: list[str] = field(default_factory=list[str])
    turns: list[ServiceTurn] = field(default_factory=list[ServiceTurn])
    timeout_evaluations: list[TimeoutEvaluation] = field(default_factory=list[TimeoutEvaluation])
    court_switch_home_score: int | None = None
    court_switch_away_score: int | None = None
    duration_valid: bool = True
    is_summary_only: bool = False

    def iter_rallies(self) -> list[RallyEvent]:
        """Expand valid turns into an exact point-by-point rally sequence."""
        if not self.timeline_valid or self.first_serving_side is None:
            return []
        return _iter_rallies_from_turns(
            self.turns,
            home_score=self.home_score,
            away_score=self.away_score,
            first_serving_side=self.first_serving_side,
            rotation_size=self.rotation_size,
        )


def _iter_rallies_from_turns(
    turns: Sequence[ServiceTurn],
    *,
    home_score: int,
    away_score: int,
    first_serving_side: Side | None,
    rotation_size: int,
) -> list[RallyEvent]:
    """Expand valid turns into an exact point-by-point rally sequence."""
    if first_serving_side is None:
        return []
    rallies: list[RallyEvent] = []
    cur_rot: dict[Side, int] = {Side.HOME: 1, Side.AWAY: 1}
    rally_idx = 0
    for turn in turns:
        if not turn.is_actual_serve_turn:
            continue
        srv_side = turn.side
        rcv_side = Side.AWAY if srv_side == Side.HOME else Side.HOME
        cur_rot[srv_side] = turn.rotation_pos
        cur_h = turn.start_score_home
        cur_a = turn.start_score_away

        for bp_idx in range(turn.break_points):
            rally_idx += 1
            next_h = cur_h + (1 if srv_side == Side.HOME else 0)
            next_a = cur_a + (1 if srv_side == Side.AWAY else 0)
            rallies.append(
                RallyEvent(
                    rally_index=rally_idx,
                    turn_index=turn.turn_index,
                    serving_side=srv_side,
                    receiving_side=rcv_side,
                    serving_rotation_pos=cur_rot[srv_side],
                    receiving_rotation_pos=cur_rot[rcv_side],
                    server_person_id=turn.server_person_id,
                    server_jersey=turn.server_jersey,
                    start_home=cur_h,
                    start_away=cur_a,
                    end_home=next_h,
                    end_away=next_a,
                    winner_side=srv_side,
                    is_break_point=True,
                    is_sideout=False,
                    serve_number_in_turn=bp_idx + 1,
                )
            )
            cur_h, cur_a = next_h, next_a

        at_final_score = (
            turn.turn_index == len(turns) - 1
            and (cur_h >= home_score and home_score > away_score or cur_a >= away_score and away_score > home_score)
        )
        if not turn.won_set_on_serve and not at_final_score:
            rally_idx += 1
            next_h = cur_h + (1 if rcv_side == Side.HOME else 0)
            next_a = cur_a + (1 if rcv_side == Side.AWAY else 0)
            rallies.append(
                RallyEvent(
                    rally_index=rally_idx,
                    turn_index=turn.turn_index,
                    serving_side=srv_side,
                    receiving_side=rcv_side,
                    serving_rotation_pos=cur_rot[srv_side],
                    receiving_rotation_pos=cur_rot[rcv_side],
                    server_person_id=turn.server_person_id,
                    server_jersey=turn.server_jersey,
                    start_home=cur_h,
                    start_away=cur_a,
                    end_home=next_h,
                    end_away=next_a,
                    winner_side=rcv_side,
                    is_break_point=False,
                    is_sideout=True,
                    serve_number_in_turn=turn.break_points + 1,
                )
            )
            cur_rot[rcv_side] = (cur_rot[rcv_side] % rotation_size) + 1
    return rallies


def _detect_rotation_size(home: SetTeamInput, away: SetTeamInput) -> int:
    """Infer 4x4 vs 6x6 rotation size from starting formations."""
    h_keys = {k for k in home.formation if k >= 1}
    a_keys = {k for k in away.formation if k >= 1}
    if h_keys and a_keys and max(h_keys) <= 4 and max(a_keys) <= 4 and len(h_keys) <= 4 and len(a_keys) <= 4:
        return 4
    return 6


def _flatten_team_turns(team: SetTeamInput, is_first_server: bool, rotation_size: int) -> list[tuple[int, int, int]]:
    """Return chronological ``(column_pos, rotation_pos, end_score)`` tuples for one team."""
    start_col = 1 if is_first_server else 2
    max_rounds = max((len(vals) for vals in team.services.values()), default=0)
    raw_turns: list[tuple[int, int]] = []
    for round_idx in range(max_rounds):
        for offset in range(6):
            col = ((start_col - 1 + offset) % 6) + 1
            vals = team.services.get(col)
            if vals is not None and round_idx < len(vals):
                raw_turns.append((col, vals[round_idx]))

    start_rot = 1 if is_first_server else 2
    result: list[tuple[int, int, int]] = []
    for idx, (col, end_score) in enumerate(raw_turns):
        rot = col if rotation_size == 6 else ((start_rot - 1 + idx) % rotation_size) + 1
        result.append((col, rot, end_score))
    return result


def _to_home_away(side: Side, team_score: int, opponent_score: int) -> tuple[int, int]:
    return (team_score, opponent_score) if side == Side.HOME else (opponent_score, team_score)


_TIMEOUT_DECAY = 0.75
_TIMEOUT_MAX_WEIGHT = 1.0 / (1.0 - _TIMEOUT_DECAY)
_TIMEOUT_BOUNDARY_BETA = 0.6
_TIMEOUT_RELIABILITY_NORM = (_TIMEOUT_MAX_WEIGHT + _TIMEOUT_BOUNDARY_BETA) / _TIMEOUT_MAX_WEIGHT


def _compute_timeout_rating(
    rallies: Sequence[RallyEvent],
    to_tot: int,
    side: Side,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Compute timeout effectiveness rating (0..10) from exponentially decayed post vs pre trends.

    Points closer to the timeout receive exponentially higher weight (``0.75**d``).
    Boundary cases (very start or very end of a set) are smoothed via effective sample
    reliability so 1-point edges do not produce extreme ratings, and timeouts with no
    subsequent rallies return ``None``.
    """
    n = len(rallies)
    if n == 0 or to_tot >= n:
        return None, None, None, None
    k = max(0, to_tot)

    w_post = 0.0
    s_post = 0.0
    for idx in range(k, n):
        w = _TIMEOUT_DECAY ** (idx - k)
        w_post += w
        if rallies[idx].winner_side == side:
            s_post += w
    if w_post <= 0.0:
        return None, None, None, None
    p_post = s_post / w_post

    if k > 0:
        w_pre = 0.0
        s_pre = 0.0
        for idx in range(k):
            w = _TIMEOUT_DECAY ** (k - 1 - idx)
            w_pre += w
            if rallies[idx].winner_side == side:
                s_pre += w
        p_pre = s_pre / w_pre
        w_pre_eff = w_pre
    else:
        p_pre = 0.5
        w_pre_eff = 1.0

    def _rel(w: float) -> float:
        return min(1.0, (w / (w + _TIMEOUT_BOUNDARY_BETA)) * _TIMEOUT_RELIABILITY_NORM) if w > 0 else 0.0

    conf = math.sqrt(_rel(w_pre_eff) * _rel(w_post))
    eff_delta = (p_post - p_pre) * conf
    rating = round(max(0.0, min(10.0, 5.0 + 5.0 * eff_delta)), 2)
    return (
        rating,
        round(p_pre * 100.0, 1),
        round(p_post * 100.0, 1),
        round(eff_delta * 100.0, 1),
    )


def _evaluate_timeouts_from_turns(
    turns: Sequence[ServiceTurn],
    timeouts: Sequence[TimeoutInput],
    *,
    rallies: Sequence[RallyEvent] = (),
) -> list[TimeoutEvaluation]:
    """Attach each timeout to the active service turn and measure immediate side-out & trend rating."""
    evals: list[TimeoutEvaluation] = []
    for to in timeouts:
        to_h, to_a = _to_home_away(to.side, to.team_score, to.opponent_score)
        to_tot = to_h + to_a
        matched_turn: ServiceTurn | None = None
        for turn in turns:
            s_tot = turn.start_score_home + turn.start_score_away
            e_tot = turn.end_score_home + turn.end_score_away
            if s_tot <= to_tot <= e_tot:
                matched_turn = turn
                break

        rating, pre_t, post_t, delta_t = _compute_timeout_rating(rallies, to_tot, to.side)

        if matched_turn is None:
            evals.append(
                TimeoutEvaluation(
                    side=to.side,
                    team_score=to.team_score,
                    opponent_score=to.opponent_score,
                    serving_side=None,
                    turn_index=None,
                    opponent_points_after_on_turn=None,
                    stopped_opponent_run=None,
                    rating=rating,
                    pre_trend=pre_t,
                    post_trend=post_t,
                    trend_delta=delta_t,
                )
            )
            continue

        if matched_turn.side != to.side:
            opp_end = matched_turn.team_end_score
            opp_at_to = to.opponent_score
            pts_after = max(0, opp_end - opp_at_to)
            evals.append(
                TimeoutEvaluation(
                    side=to.side,
                    team_score=to.team_score,
                    opponent_score=to.opponent_score,
                    serving_side=matched_turn.side,
                    turn_index=matched_turn.turn_index,
                    opponent_points_after_on_turn=pts_after,
                    stopped_opponent_run=(pts_after == 0 and not matched_turn.won_set_on_serve),
                    rating=rating,
                    pre_trend=pre_t,
                    post_trend=post_t,
                    trend_delta=delta_t,
                )
            )
        else:
            evals.append(
                TimeoutEvaluation(
                    side=to.side,
                    team_score=to.team_score,
                    opponent_score=to.opponent_score,
                    serving_side=matched_turn.side,
                    turn_index=matched_turn.turn_index,
                    opponent_points_after_on_turn=None,
                    stopped_opponent_run=None,
                    rating=rating,
                    pre_trend=pre_t,
                    post_trend=post_t,
                    trend_delta=delta_t,
                )
            )
    return evals


def _is_duration_valid(duration_minutes: int | None, winner_score: int) -> bool:
    """Validate whether a set's recorded duration is physically plausible."""
    if duration_minutes is None:
        return True
    if duration_minutes <= 0 or duration_minutes > 90:
        return False
    return not (duration_minutes <= 4 and winner_score >= 15)


def _detect_summary_only_flow(
    turns: Sequence[ServiceTurn],
    home_score: int,
    away_score: int,
    duration_minutes: int | None,
) -> str | None:
    """Detect FDME sheets where only final/summary scores were entered instead of real turns."""
    actual_turns = [t for t in turns if t.is_actual_serve_turn]
    h_turns = sum(1 for t in actual_turns if t.side == Side.HOME)
    a_turns = sum(1 for t in actual_turns if t.side == Side.AWAY)
    tot_turns = h_turns + a_turns
    loser_score = min(home_score, away_score)
    winner_score = max(home_score, away_score)
    tot_pts = home_score + away_score
    max_bp_h = max((t.break_points for t in actual_turns if t.side == Side.HOME), default=0)
    max_bp_a = max((t.break_points for t in actual_turns if t.side == Side.AWAY), default=0)

    if tot_turns <= 4 and loser_score >= 6:
        return f"summary_only_flow:turns={h_turns}+{a_turns},score={home_score}-{away_score}"
    if winner_score >= 15 and tot_turns <= 2 and loser_score >= 1:
        return f"summary_only_flow:turns={h_turns}+{a_turns},score={home_score}-{away_score}"
    if loser_score >= 10 and min(h_turns, a_turns) <= 4 and (tot_pts / max(1, tot_turns)) >= 4.0:
        return f"summary_only_flow:turns={h_turns}+{a_turns},score={home_score}-{away_score}"
    if max_bp_h >= 12 and max_bp_a >= 12:
        return f"summary_only_flow:both_max_bp={max_bp_h}/{max_bp_a}"
    if duration_minutes is not None and duration_minutes <= 3 and winner_score >= 15 and tot_turns <= 6:
        return f"summary_only_flow:dur={duration_minutes}m,turns={h_turns}+{a_turns}"
    return None


def reconstruct_set_timeline(
    home: SetTeamInput,
    away: SetTeamInput,
    *,
    home_score: int,
    away_score: int,
    first_serving_side: Side | None,
    court_switch_home_score: int | None = None,
    court_switch_away_score: int | None = None,
    duration_minutes: int | None = None,
) -> SetTimeline:
    """Reconstruct exact alternating service turns, active servers, and timeout impacts for one set."""
    rotation_size = _detect_rotation_size(home, away)
    duration_valid = _is_duration_valid(duration_minutes, max(home_score, away_score))
    warnings: list[str] = []

    if home_score == 0 and away_score == 0:
        warnings.append("empty_zero_score_set")
    if first_serving_side is None:
        warnings.append("missing_first_serving_side")
    if not home.services or not away.services:
        warnings.append("missing_service_turns")

    if warnings:
        return SetTimeline(
            home_score=home_score,
            away_score=away_score,
            first_serving_side=first_serving_side,
            rotation_size=rotation_size,
            timeline_valid=False,
            warnings=warnings,
            court_switch_home_score=court_switch_home_score,
            court_switch_away_score=court_switch_away_score,
            duration_valid=duration_valid,
            is_summary_only=False,
        )

    h_turns_raw = _flatten_team_turns(home, first_serving_side == Side.HOME, rotation_size)
    a_turns_raw = _flatten_team_turns(away, first_serving_side == Side.AWAY, rotation_size)

    interleaved: list[tuple[Side, int, int, int]] = []
    hi, ai = 0, 0
    cur = first_serving_side
    while True:
        if cur == Side.HOME:
            if hi >= len(h_turns_raw):
                break
            col, rot, end_pts = h_turns_raw[hi]
            interleaved.append((Side.HOME, col, rot, end_pts))
            hi += 1
            cur = Side.AWAY
        else:
            if ai >= len(a_turns_raw):
                break
            col, rot, end_pts = a_turns_raw[ai]
            interleaved.append((Side.AWAY, col, rot, end_pts))
            ai += 1
            cur = Side.HOME

    if hi != len(h_turns_raw) or ai != len(a_turns_raw):
        warnings.append(f"unconsumed_turns:H={hi}/{len(h_turns_raw)},A={ai}/{len(a_turns_raw)}")

    # Prepare active lineups and chronological substitutions for dynamic server resolution.
    lineups: dict[Side, dict[int, tuple[str | None, int | None]]] = {
        Side.HOME: {
            pos: (home.formation.get(pos), home.player_ids.get(pos))
            for pos in range(1, rotation_size + 1)
        },
        Side.AWAY: {
            pos: (away.formation.get(pos), away.player_ids.get(pos))
            for pos in range(1, rotation_size + 1)
        },
    }

    sorted_subs: list[tuple[int, int, SubstitutionInput]] = []
    for idx, sub in enumerate(list(home.substitutions) + list(away.substitutions)):
        if sub.team_score is not None and sub.opponent_score is not None:
            tot = sub.team_score + sub.opponent_score
        else:
            tot = 9999
        sorted_subs.append((tot, idx, sub))
    sorted_subs.sort(key=lambda item: (item[0], item[1]))
    sub_cursor = 0

    turns: list[ServiceTurn] = []
    h_prev, a_prev = 0, 0
    total_turns = len(interleaved)
    valid = not warnings

    for idx, (side, col, rot, end_pts) in enumerate(interleaved):
        if side == Side.HOME:
            start_h = h_prev + (1 if idx > 0 else 0)
            start_a = a_prev
            end_h = end_pts
            end_a = a_prev
            if end_h < start_h:
                valid = False
                warnings.append(f"non_monotonic_home_turn_{idx}:{start_h}->{end_h}")
            bp = max(0, end_h - start_h)
            h_prev = end_h
        else:
            start_h = h_prev
            start_a = a_prev + (1 if idx > 0 else 0)
            end_h = h_prev
            end_a = end_pts
            if end_a < start_a:
                valid = False
                warnings.append(f"non_monotonic_away_turn_{idx}:{start_a}->{end_a}")
            bp = max(0, end_a - start_a)
            a_prev = end_a

        turn_start_total = start_h + start_a
        while sub_cursor < len(sorted_subs) and sorted_subs[sub_cursor][0] <= turn_start_total:
            _, _, sub = sorted_subs[sub_cursor]
            if 1 <= sub.position <= rotation_size:
                lineups[sub.side][sub.position] = (sub.player_in_jersey, sub.player_in_id)
            sub_cursor += 1

        server_jersey, server_pid = lineups[side].get(rot, (None, None))
        is_last_turn = idx == total_turns - 1
        team_won_final = is_last_turn and (
            (side == Side.HOME and end_h == home_score and home_score > away_score)
            or (side == Side.AWAY and end_a == away_score and away_score > home_score)
        )
        won_set_on_serve = team_won_final and bp > 0
        serves_attempted = bp + (0 if team_won_final else 1)

        turns.append(
            ServiceTurn(
                turn_index=idx,
                side=side,
                column_pos=col,
                rotation_pos=rot,
                server_jersey=server_jersey,
                server_person_id=server_pid,
                start_score_home=start_h,
                start_score_away=start_a,
                end_score_home=end_h,
                end_score_away=end_a,
                break_points=bp,
                serves_attempted=serves_attempted,
                won_set_on_serve=won_set_on_serve,
            )
        )

    if (h_prev, a_prev) != (home_score, away_score):
        valid = False
        warnings.append(f"final_score_mismatch:{h_prev}-{a_prev}!={home_score}-{away_score}")

    is_summary_only = False
    if valid:
        summary_warn = _detect_summary_only_flow(turns, home_score, away_score, duration_minutes)
        if summary_warn is not None:
            valid = False
            is_summary_only = True
            warnings.append(summary_warn)
    else:
        raw_h_cnt = len(h_turns_raw)
        raw_a_cnt = len(a_turns_raw)
        if raw_h_cnt > 0 and raw_a_cnt > 0 and min(home_score, away_score) >= 6 and (raw_h_cnt + raw_a_cnt) <= 4:
            is_summary_only = True
            warnings.append(f"summary_only_flow:raw_turns={raw_h_cnt}+{raw_a_cnt},score={home_score}-{away_score}")

    all_timeouts = list(home.timeouts) + list(away.timeouts)
    rallies_for_to = (
        _iter_rallies_from_turns(
            turns,
            home_score=home_score,
            away_score=away_score,
            first_serving_side=first_serving_side,
            rotation_size=rotation_size,
        )
        if valid
        else []
    )
    timeout_evals = _evaluate_timeouts_from_turns(turns, all_timeouts, rallies=rallies_for_to) if valid else []

    return SetTimeline(
        home_score=home_score,
        away_score=away_score,
        first_serving_side=first_serving_side,
        rotation_size=rotation_size,
        timeline_valid=valid,
        warnings=warnings,
        turns=turns,
        timeout_evaluations=timeout_evals,
        court_switch_home_score=court_switch_home_score,
        court_switch_away_score=court_switch_away_score,
        duration_valid=duration_valid,
        is_summary_only=is_summary_only,
    )
