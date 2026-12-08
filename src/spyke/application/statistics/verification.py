"""FDME completeness verification and chronological point-by-point match replay with real-time stats."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from spyke.application.statistics.match_analyzer import (
    MatchAnalysis,
    SetAnalysis,
)
from spyke.application.statistics.queries import analyze_fdme_record
from spyke.domain.enums import Side, TypeSanction
from spyke.domain.rules.service_timeline import ServiceTurn, TimeoutEvaluation
from spyke.infrastructure.ffvb.dto import (
    FdmeRecord,
    PlayerRecord,
    ReplacementRecord,
    SanctionRecord,
    SetRecord,
    TeamDataRecord,
    TeamSetDataRecord,
)

CheckStatus = Literal["ok", "warn", "error"]
EventKind = Literal[
    "MATCH_START",
    "SET_START",
    "RALLY_BREAK_POINT",
    "RALLY_SIDEOUT",
    "SUBSTITUTION",
    "TIMEOUT",
    "SANCTION",
    "COURT_SWITCH",
    "SET_END",
    "SET_INVALID",
    "MATCH_END",
]

_SANCTION_LABELS: dict[TypeSanction, str] = {
    TypeSanction.AVERTISSEMENT: "Avertissement (Jaune)",
    TypeSanction.PENALITE: "Pénalité (Rouge)",
    TypeSanction.EXPULSION: "Expulsion",
    TypeSanction.DISQUALIFICATION: "Disqualification",
}


@dataclass(frozen=True, slots=True)
class VerificationCheck:
    """Single automated verification check on FDME extraction or statistics parity."""

    category: str
    name: str
    status: CheckStatus
    expected: str
    actual: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TimelineEvent:
    """Single chronological step in the match replay with real-time computed statistics."""

    index: int
    set_number: int
    kind: EventKind
    title: str
    description: str
    side: str | None
    home_sets: int
    away_sets: int
    home_score: int
    away_score: int
    serving_side: str | None
    rotation_pos: int | None
    server_jersey: str | None
    server_name: str | None
    current_run: int
    turn_index: int | None
    rotation_size: int
    home_court: dict[int, dict[str, Any]]
    away_court: dict[int, dict[str, Any]]
    set_stats: dict[str, Any]
    match_stats: dict[str, Any]
    meta: dict[str, Any] = field(default_factory=dict[str, Any])

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "set_number": self.set_number,
            "kind": self.kind,
            "title": self.title,
            "description": self.description,
            "side": self.side,
            "home_sets": self.home_sets,
            "away_sets": self.away_sets,
            "home_score": self.home_score,
            "away_score": self.away_score,
            "serving_side": self.serving_side,
            "rotation_pos": self.rotation_pos,
            "server_jersey": self.server_jersey,
            "server_name": self.server_name,
            "current_run": self.current_run,
            "turn_index": self.turn_index,
            "rotation_size": self.rotation_size,
            "home_court": {str(k): v for k, v in self.home_court.items()},
            "away_court": {str(k): v for k, v in self.away_court.items()},
            "set_stats": self.set_stats,
            "match_stats": self.match_stats,
            "meta": self.meta,
        }


@dataclass(frozen=True, slots=True)
class MatchReplay:
    """Complete FDME audit, parsed data summary, chronological events, and parity checks."""

    fdme_summary: dict[str, Any]
    analysis_summary: dict[str, Any]
    checks: list[VerificationCheck]
    parity_checks: list[VerificationCheck]
    events: list[TimelineEvent]

    def to_dict(self) -> dict[str, Any]:
        return {
            "fdme": self.fdme_summary,
            "analysis": self.analysis_summary,
            "checks": [c.to_dict() for c in self.checks],
            "parity_checks": [c.to_dict() for c in self.parity_checks],
            "events": [e.to_dict() for e in self.events],
        }


def _norm_jersey(jersey: str | None) -> str:
    if not jersey:
        return ""
    stripped = jersey.strip()
    return stripped.lstrip("0") or stripped


def _pct(num: int, den: int) -> float | None:
    return round(num / den * 100.0, 2) if den > 0 else None


def _build_roster_map(fdme: FdmeRecord) -> dict[tuple[Side, str], PlayerRecord]:
    """Index roster players by both exact and zero-stripped jersey per side."""
    by_jersey: dict[tuple[Side, str], PlayerRecord] = {}
    team_left = fdme.team_data[0] if len(fdme.team_data) >= 1 else None
    team_right = fdme.team_data[1] if len(fdme.team_data) >= 2 else None
    for side, td in ((Side.HOME, team_left), (Side.AWAY, team_right)):
        if td is None:
            continue
        for pl in td.players:
            if pl.jersey:
                by_jersey[(side, pl.jersey.strip())] = pl
                by_jersey[(side, _norm_jersey(pl.jersey))] = pl
    return by_jersey


def _lookup_player(
    by_jersey: dict[tuple[Side, str], PlayerRecord],
    side: Side,
    jersey: str | None,
) -> PlayerRecord | None:
    if not jersey:
        return None
    j = jersey.strip()
    return by_jersey.get((side, j)) or by_jersey.get((side, _norm_jersey(j)))


def _fdme_to_summary_dict(fdme: FdmeRecord, analysis: MatchAnalysis) -> dict[str, Any]:
    """Serialize every extracted field of an ``FdmeRecord`` for full human inspection."""
    team_left = fdme.team_data[0] if len(fdme.team_data) >= 1 else None
    team_right = fdme.team_data[1] if len(fdme.team_data) >= 2 else None

    def _ser_team(td: TeamDataRecord | None, side: Side) -> dict[str, Any] | None:
        if td is None:
            return None
        return {
            "side": side.value,
            "team_name": td.team_name,
            "is_A_team": td.is_A_team,
            "is_Left_team": td.is_Left_team,
            "captain_jersey": td.captain_jersey,
            "total_timeouts": td.total_timeouts,
            "total_replacements": td.total_replacements,
            "sets_won": td.sets_won,
            "total_points": td.total_points,
            "players": [
                {
                    "jersey": p.jersey,
                    "name": p.name,
                    "licence": p.licence,
                    "is_captain": p.is_captain,
                    "is_libero": p.is_libero,
                }
                for p in td.players
            ],
            "liberos": [{"jersey": p.jersey, "name": p.name, "licence": p.licence} for p in td.liberos],
            "coaches": [{"role": c.role, "name": c.name, "licence": c.licence} for c in td.coaches],
        }

    def _ser_set_side(td_set: TeamSetDataRecord | None) -> dict[str, Any] | None:
        if td_set is None:
            return None
        return {
            "is_A_team": td_set.is_A_team,
            "formation": {str(k): v for k, v in sorted(td_set.formation.items())},
            "first_server": td_set.first_server,
            "had_initial_x": td_set.had_initial_x,
            "points": td_set.points,
            "won": td_set.won,
            "final_service_position": td_set.final_service_position,
            "timeouts_count": td_set.timeouts_count,
            "replacements_count": td_set.replacements_count,
            "timeouts": [{"team_score": t.team_score, "opponent_score": t.opponent_score} for t in td_set.timeouts],
            "replacements": [
                {
                    "player_in": r.player_in,
                    "player_out": r.player_out,
                    "position": r.position,
                    "team_score": r.team_score,
                    "opponent_score": r.opponent_score,
                    "is_closed": r.is_closed,
                }
                for r in td_set.replacements
            ],
            "services": {str(k): list(v) for k, v in sorted(td_set.services.items())},
        }

    an_by_num = {s.set_number: s for s in analysis.sets}
    sets_out: list[dict[str, Any]] = []
    for s in fdme.sets:
        sa = an_by_num.get(s.number)
        sets_out.append(
            {
                "number": s.number,
                "score": list(s.score) if s.score else None,
                "score_a": s.score_a,
                "score_b": s.score_b,
                "first_serving_side": s.first_serving_side.value if s.first_serving_side else None,
                "begin_time": s.begin_time,
                "end_time": s.end_time,
                "duration_minutes": s.duration_minutes,
                "court_switch_score": list(s.court_switch_score) if s.court_switch_score else None,
                "left_team_data": _ser_set_side(s.left_team_data),
                "right_team_data": _ser_set_side(s.right_team_data),
                "timeline_valid": sa.timeline.timeline_valid if sa else False,
                "timeline_warnings": list(sa.timeline.warnings) if sa else [],
                "rotation_size": sa.timeline.rotation_size if sa else 6,
            }
        )

    return {
        "code": fdme.code,
        "entity": fdme.entity,
        "season": fdme.season.code if fdme.season else None,
        "date": fdme.date,
        "raw_date": fdme.raw_date,
        "time": fdme.time,
        "venue": fdme.venue,
        "city": fdme.city,
        "journee": fdme.journee,
        "gender": fdme.gender,
        "category": fdme.category,
        "competition_name": fdme.competition_name,
        "competition_entity": fdme.competition_entity,
        "played": fdme.played,
        "forfeit": fdme.forfeit,
        "winner": fdme.winner,
        "score_final": fdme.score_final,
        "sets_a": fdme.sets_a,
        "sets_b": fdme.sets_b,
        "home_sets": fdme.home_sets,
        "away_sets": fdme.away_sets,
        "start_time": fdme.start_time,
        "end_time": fdme.end_time,
        "duration": fdme.duration,
        "total_duration_minutes": fdme.total_duration_minutes,
        "home_team": _ser_team(team_left, Side.HOME),
        "away_team": _ser_team(team_right, Side.AWAY),
        "referees": [
            {"role": r.role.value if r.role else None, "name": r.name, "licence": r.licence, "entity": r.entity}
            for r in fdme.referees
        ],
        "sanctions": [
            {
                "sanction_type": sc.sanction_type.value,
                "team": sc.team,
                "set_number": sc.set_number,
                "score": list(sc.score) if sc.score else None,
                "player_jersey": sc.player_jersey,
            }
            for sc in fdme.sanctions
        ],
        "remarks": fdme.remarks,
        "sets": sets_out,
    }


def verify_fdme_completeness(fdme: FdmeRecord, analysis: MatchAnalysis) -> list[VerificationCheck]:
    """Run exhaustive completeness and cross-consistency checks on an extracted ``FdmeRecord``."""
    checks: list[VerificationCheck] = []

    def _add(cat: str, name: str, status: CheckStatus, expected: str, actual: str, detail: str = "") -> None:
        checks.append(
            VerificationCheck(
                category=cat,
                name=name,
                status=status,
                expected=expected,
                actual=actual,
                detail=detail,
            )
        )

    _add("En-tête", "Code match", "ok" if fdme.code else "error", "Code non vide", fdme.code or "—")
    _add(
        "En-tête",
        "Date & Saison",
        "ok" if (fdme.date and fdme.season) else "warn",
        "Date ISO + Saison",
        f"{fdme.date or '—'} ({fdme.season.code if fdme.season else '—'})",
    )
    _add(
        "En-tête",
        "Compétition & Lieu",
        "ok" if fdme.competition_name else "warn",
        "Compétition renseignée",
        f"{fdme.competition_name or '—'} · {fdme.venue or '—'} ({fdme.city or '—'})",
    )

    team_left = fdme.team_data[0] if len(fdme.team_data) >= 1 else None
    team_right = fdme.team_data[1] if len(fdme.team_data) >= 2 else None
    if team_left and team_right:
        ab_ok = team_left.is_A_team != team_right.is_A_team
        _add(
            "Équipes",
            "Assignation A/B vs Domicile/Extérieur",
            "ok" if ab_ok else "error",
            "Exactement une équipe A et une équipe B",
            f"Dom={'A' if team_left.is_A_team else 'B'} ({team_left.team_name}), "
            f"Ext={'A' if team_right.is_A_team else 'B'} ({team_right.team_name})",
        )
    else:
        _add("Équipes", "Présence des deux équipes", "error", "2 équipes", f"{len(fdme.team_data)} équipe(s)")

    by_jersey = _build_roster_map(fdme)
    for side_lbl, side, td in (("Domicile", Side.HOME, team_left), ("Extérieur", Side.AWAY, team_right)):
        if td is None:
            continue
        _add(
            "Effectif",
            f"Joueurs inscrits ({side_lbl})",
            "ok" if td.players else ("warn" if not fdme.played else "error"),
            ">= 1 joueur",
            f"{len(td.players)} joueurs, {len(td.liberos)} libéro(s), {len(td.coaches)} officiel(s)",
        )
        if td.captain_jersey:
            cap_found = _lookup_player(by_jersey, side, td.captain_jersey) is not None
            _add(
                "Effectif",
                f"Capitaine ({side_lbl})",
                "ok" if cap_found else "warn",
                f"Maillot #{td.captain_jersey} dans l'effectif",
                "Trouvé" if cap_found else "Absent de la liste",
            )

    if not fdme.played:
        _add("Match", "Statut du match", "warn", "Match joué", "Non joué / feuille vierge")
        return checks

    if fdme.forfeit:
        _add("Match", "Forfait détecté", "warn", "Match joué normal", "Forfait")

    if fdme.sets:
        sum_h_pts = sum(s.score[0] for s in fdme.sets if s.score)
        sum_a_pts = sum(s.score[1] for s in fdme.sets if s.score)
        sum_h_won = sum(1 for s in fdme.sets if s.score and s.score[0] > s.score[1])
        sum_a_won = sum(1 for s in fdme.sets if s.score and s.score[1] > s.score[0])

        if fdme.home_sets is not None and fdme.away_sets is not None:
            sets_ok = (fdme.home_sets, fdme.away_sets) == (sum_h_won, sum_a_won)
            _add(
                "Résultats",
                "Cohérence score en sets",
                "ok" if sets_ok else "error",
                f"{sum_h_won}-{sum_a_won} (somme des sets)",
                f"{fdme.home_sets}-{fdme.away_sets} (tableau RESULTATS)",
            )

        if team_left and team_left.total_points is not None:
            _add(
                "Résultats",
                "Total points Domicile",
                "ok" if team_left.total_points == sum_h_pts else "error",
                str(sum_h_pts),
                str(team_left.total_points),
            )
        if team_right and team_right.total_points is not None:
            _add(
                "Résultats",
                "Total points Extérieur",
                "ok" if team_right.total_points == sum_a_pts else "error",
                str(sum_a_pts),
                str(team_right.total_points),
            )

    an_by_num = {s.set_number: s for s in analysis.sets}
    for s in fdme.sets:
        sa = an_by_num.get(s.number)
        if sa is None:
            _add(f"Set {s.number}", "Analyse du set", "error", "Présent", "Manquant")
            continue

        _add(
            f"Set {s.number}",
            "Reconstruction chronologique",
            "ok" if sa.timeline.timeline_valid else "error",
            "timeline_valid = True",
            "Valide" if sa.timeline.timeline_valid else f"Invalide ({', '.join(sa.timeline.warnings)})",
        )

        if sa.timeline.timeline_valid and sa.timeline.turns:
            last_turn = sa.timeline.turns[-1]
            td_win = s.left_team_data if last_turn.side == Side.HOME else s.right_team_data
            if td_win and td_win.final_service_position is not None:
                fpos_ok = td_win.final_service_position == last_turn.column_pos
                _add(
                    f"Set {s.number}",
                    "Position finale de service (cercle)",
                    "ok" if fpos_ok else "warn",
                    f"Colonne {last_turn.column_pos}",
                    f"Colonne {td_win.final_service_position}",
                )

        for side_lbl, side, td_set in (
            ("Domicile", Side.HOME, s.left_team_data),
            ("Extérieur", Side.AWAY, s.right_team_data),
        ):
            if td_set is None:
                continue
            if td_set.timeouts_count is not None:
                _add(
                    f"Set {s.number}",
                    f"Temps-morts {side_lbl}",
                    "ok" if td_set.timeouts_count == len(td_set.timeouts) else "error",
                    str(td_set.timeouts_count),
                    str(len(td_set.timeouts)),
                )
            if td_set.replacements_count is not None:
                _add(
                    f"Set {s.number}",
                    f"Remplacements {side_lbl}",
                    "ok" if td_set.replacements_count == len(td_set.replacements) else "error",
                    str(td_set.replacements_count),
                    str(len(td_set.replacements)),
                )

            missing_form = [
                f"P{pos}:#{j}"
                for pos, j in sorted(td_set.formation.items())
                if _lookup_player(by_jersey, side, j) is None
            ]
            _add(
                f"Set {s.number}",
                f"Titulaires dans l'effectif ({side_lbl})",
                "ok" if not missing_form else "error",
                f"{len(td_set.formation)} titulaires trouvés",
                "Tous trouvés" if not missing_form else f"Introuvables: {', '.join(missing_form)}",
            )

            missing_subs = [
                f"#{j}"
                for sub in td_set.replacements
                for j in (sub.player_in, sub.player_out)
                if j and _lookup_player(by_jersey, side, j) is None
            ]
            if td_set.replacements:
                _add(
                    f"Set {s.number}",
                    f"Remplaçants dans l'effectif ({side_lbl})",
                    "ok" if not missing_subs else "error",
                    "Tous trouvés",
                    "Tous trouvés" if not missing_subs else f"Introuvables: {', '.join(missing_subs)}",
                )

    return checks


@dataclass(slots=True)
class _RunningSideStats:
    """Mutable real-time accumulator for one side (set or match scope)."""

    points: int = 0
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
    zero_point_turns: int = 0
    max_lead: int = 0
    timeouts_called: int = 0
    timeouts_effective: int = 0
    substitutions_made: int = 0
    substitutions_closed: int = 0
    money_time_points: int = 0
    sanctions_by_type: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    rotation_stats: dict[int, dict[str, int]] = field(default_factory=dict[int, dict[str, int]])

    def rot(self, pos: int) -> dict[str, int]:
        if pos not in self.rotation_stats:
            self.rotation_stats[pos] = {
                "rotation_pos": pos,
                "service_turns": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "max_run": 0,
                "max_service_run": 0,
                "max_bp_run": 0,
                "zero_point_turns": 0,
            }
        return self.rotation_stats[pos]

    def to_dict(self) -> dict[str, Any]:
        rot_out: dict[str, Any] = {}
        for pos, r in sorted(self.rotation_stats.items()):
            rot_out[str(pos)] = {**r, "break_point_pct": _pct(r["break_points"], r["serves_attempted"])}
        return {
            "points": self.points,
            "service_turns": self.service_turns,
            "serves_attempted": self.serves_attempted,
            "break_points": self.break_points,
            "break_point_pct": _pct(self.break_points, self.serves_attempted),
            "sideouts_earned": self.sideouts_earned,
            "sideout_rally_pct": _pct(self.sideouts_earned, self.opponent_serves_attempted),
            "immediate_sideouts": self.immediate_sideouts,
            "immediate_sideout_pct": _pct(self.immediate_sideouts, self.opponent_service_turns),
            "opponent_service_turns": self.opponent_service_turns,
            "opponent_serves_attempted": self.opponent_serves_attempted,
            "max_service_run": self.max_service_run,
            "max_bp_run": self.max_bp_run,
            "runs_3_plus": self.runs_3_plus,
            "runs_5_plus": self.runs_5_plus,
            "bp_runs_3_plus": self.bp_runs_3_plus,
            "bp_runs_5_plus": self.bp_runs_5_plus,
            "zero_point_turns": self.zero_point_turns,
            "max_lead": self.max_lead,
            "timeouts_called": self.timeouts_called,
            "timeouts_effective": self.timeouts_effective,
            "substitutions_made": self.substitutions_made,
            "substitutions_closed": self.substitutions_closed,
            "money_time_points": self.money_time_points,
            "sanctions_count": sum(self.sanctions_by_type.values()),
            "sanctions_by_type": dict(self.sanctions_by_type),
            "rotation_stats": rot_out,
        }


@dataclass(slots=True)
class _RunningPlayerStats:
    """Mutable real-time accumulator for one player across the match."""

    side: Side
    jersey: str | None
    name: str
    is_captain: bool
    is_libero: bool
    sets_started: set[int] = field(default_factory=set[int])
    sets_subbed_in: set[int] = field(default_factory=set[int])
    sets_subbed_out: set[int] = field(default_factory=set[int])
    sets_won_when_started: int = 0
    sets_lost_when_started: int = 0
    completed_sets_point_diff_started: int = 0
    starting_positions: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    service_turns: int = 0
    serves_attempted: int = 0
    points_won_serving: int = 0
    max_service_run: int = 0
    max_bp_run: int = 0
    runs_3_plus: int = 0
    runs_5_plus: int = 0
    bp_runs_3_plus: int = 0
    bp_runs_5_plus: int = 0
    zero_point_turns: int = 0
    subs_in: int = 0
    subs_out: int = 0
    closed_subs: int = 0
    sanctions_count: int = 0
    sanctions_by_type: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def to_dict(self, *, active_set_num: int | None, cur_h: int, cur_a: int) -> dict[str, Any]:
        played = self.sets_started | self.sets_subbed_in
        completed = self.sets_started - self.sets_subbed_out
        live_diff = self.completed_sets_point_diff_started
        if active_set_num is not None and active_set_num in self.sets_started:
            live_diff += (cur_h - cur_a) if self.side == Side.HOME else (cur_a - cur_h)
        return {
            "side": self.side.value,
            "jersey": self.jersey,
            "name": self.name,
            "is_captain": self.is_captain,
            "is_libero": self.is_libero,
            "sets_started": len(self.sets_started),
            "sets_subbed_in": len(self.sets_subbed_in),
            "sets_played": len(played),
            "sets_completed": len(completed),
            "sets_won_when_started": self.sets_won_when_started,
            "sets_lost_when_started": self.sets_lost_when_started,
            "team_point_diff_when_started": live_diff,
            "starting_positions": {str(k): v for k, v in sorted(self.starting_positions.items())},
            "service_turns": self.service_turns,
            "serves_attempted": self.serves_attempted,
            "points_won_serving": self.points_won_serving,
            "break_point_pct": _pct(self.points_won_serving, self.serves_attempted),
            "max_service_run": self.max_service_run,
            "max_bp_run": self.max_bp_run,
            "runs_3_plus": self.runs_3_plus,
            "runs_5_plus": self.runs_5_plus,
            "bp_runs_3_plus": self.bp_runs_3_plus,
            "bp_runs_5_plus": self.bp_runs_5_plus,
            "zero_point_turns": self.zero_point_turns,
            "subs_in": self.subs_in,
            "subs_out": self.subs_out,
            "closed_subs": self.closed_subs,
            "sanctions_count": self.sanctions_count,
            "sanctions_by_type": dict(self.sanctions_by_type),
        }


def _merge_side_into_match(match_side: _RunningSideStats, set_side: _RunningSideStats) -> dict[str, Any]:
    """Return combined (completed sets + active set) side dict without mutating ``match_side``."""
    comb = _RunningSideStats(
        points=match_side.points + set_side.points,
        service_turns=match_side.service_turns + set_side.service_turns,
        serves_attempted=match_side.serves_attempted + set_side.serves_attempted,
        break_points=match_side.break_points + set_side.break_points,
        sideouts_earned=match_side.sideouts_earned + set_side.sideouts_earned,
        immediate_sideouts=match_side.immediate_sideouts + set_side.immediate_sideouts,
        opponent_service_turns=match_side.opponent_service_turns + set_side.opponent_service_turns,
        opponent_serves_attempted=match_side.opponent_serves_attempted + set_side.opponent_serves_attempted,
        max_service_run=max(match_side.max_service_run, set_side.max_service_run),
        max_bp_run=max(match_side.max_bp_run, set_side.max_bp_run),
        runs_3_plus=match_side.runs_3_plus + set_side.runs_3_plus,
        runs_5_plus=match_side.runs_5_plus + set_side.runs_5_plus,
        bp_runs_3_plus=match_side.bp_runs_3_plus + set_side.bp_runs_3_plus,
        bp_runs_5_plus=match_side.bp_runs_5_plus + set_side.bp_runs_5_plus,
        zero_point_turns=match_side.zero_point_turns + set_side.zero_point_turns,
        max_lead=max(match_side.max_lead, set_side.max_lead),
        timeouts_called=match_side.timeouts_called + set_side.timeouts_called,
        timeouts_effective=match_side.timeouts_effective + set_side.timeouts_effective,
        substitutions_made=match_side.substitutions_made + set_side.substitutions_made,
        substitutions_closed=match_side.substitutions_closed + set_side.substitutions_closed,
        money_time_points=match_side.money_time_points + set_side.money_time_points,
    )
    for src in (match_side.sanctions_by_type, set_side.sanctions_by_type):
        for k, v in src.items():
            comb.sanctions_by_type[k] += v
    for src in (match_side.rotation_stats, set_side.rotation_stats):
        for pos, r in src.items():
            dst = comb.rot(pos)
            dst["service_turns"] += r["service_turns"]
            dst["serves_attempted"] += r["serves_attempted"]
            dst["break_points"] += r["break_points"]
            dst["max_run"] = max(dst["max_run"], r["max_run"])
            dst["max_service_run"] = max(dst["max_service_run"], r["max_service_run"])
            dst["max_bp_run"] = max(dst["max_bp_run"], r["max_bp_run"])
            dst["zero_point_turns"] += r["zero_point_turns"]
    return comb.to_dict()


def _commit_set_into_match(match_side: _RunningSideStats, set_side: _RunningSideStats) -> None:
    match_side.points += set_side.points
    match_side.service_turns += set_side.service_turns
    match_side.serves_attempted += set_side.serves_attempted
    match_side.break_points += set_side.break_points
    match_side.sideouts_earned += set_side.sideouts_earned
    match_side.immediate_sideouts += set_side.immediate_sideouts
    match_side.opponent_service_turns += set_side.opponent_service_turns
    match_side.opponent_serves_attempted += set_side.opponent_serves_attempted
    match_side.max_service_run = max(match_side.max_service_run, set_side.max_service_run)
    match_side.max_bp_run = max(match_side.max_bp_run, set_side.max_bp_run)
    match_side.runs_3_plus += set_side.runs_3_plus
    match_side.runs_5_plus += set_side.runs_5_plus
    match_side.bp_runs_3_plus += set_side.bp_runs_3_plus
    match_side.bp_runs_5_plus += set_side.bp_runs_5_plus
    match_side.zero_point_turns += set_side.zero_point_turns
    match_side.max_lead = max(match_side.max_lead, set_side.max_lead)
    match_side.timeouts_called += set_side.timeouts_called
    match_side.timeouts_effective += set_side.timeouts_effective
    match_side.substitutions_made += set_side.substitutions_made
    match_side.substitutions_closed += set_side.substitutions_closed
    match_side.money_time_points += set_side.money_time_points
    for k, v in set_side.sanctions_by_type.items():
        match_side.sanctions_by_type[k] += v
    for pos, r in set_side.rotation_stats.items():
        dst = match_side.rot(pos)
        dst["service_turns"] += r["service_turns"]
        dst["serves_attempted"] += r["serves_attempted"]
        dst["break_points"] += r["break_points"]
        dst["max_run"] = max(dst["max_run"], r["max_run"])
        dst["max_service_run"] = max(dst["max_service_run"], r["max_service_run"])
        dst["max_bp_run"] = max(dst["max_bp_run"], r["max_bp_run"])
        dst["zero_point_turns"] += r["zero_point_turns"]


def _court_view(
    slot_lineup: dict[int, dict[str, Any]],
    current_rot: int,
    rotation_size: int,
) -> dict[int, dict[str, Any]]:
    """Map starting slots (1..N) to current physical court zones (1..N, Zone 1 = server)."""
    court: dict[int, dict[str, Any]] = {}
    for zone in range(1, rotation_size + 1):
        slot = ((current_rot - 1 + (zone - 1)) % rotation_size) + 1
        info = slot_lineup.get(slot, {"slot": slot, "jersey": None, "name": None, "is_sub": False})
        court[zone] = {**info, "zone": zone, "slot": slot}
    return court


@dataclass(slots=True)
class _PendingTimeout:
    side: Side
    home_score: int
    away_score: int
    total: int
    evaluation: TimeoutEvaluation | None
    triggered: bool = False
    resolved: bool = False


@dataclass(slots=True)
class _PendingSub:
    side: Side
    sub: ReplacementRecord
    total: int
    has_score: bool
    home_score: int | None
    away_score: int | None
    triggered: bool = False


@dataclass(slots=True)
class _PendingSanction:
    side: Side
    sanction: SanctionRecord
    total: int
    has_score: bool
    home_score: int | None
    away_score: int | None
    triggered: bool = False


class _MatchReplayBuilder:
    """Stateful chronological replay builder that emits events with real-time stats snapshots."""

    def __init__(self, fdme: FdmeRecord, analysis: MatchAnalysis) -> None:
        self.fdme = fdme
        self.analysis = analysis
        self.by_jersey = _build_roster_map(fdme)
        team_left = fdme.team_data[0] if len(fdme.team_data) >= 1 else None
        team_right = fdme.team_data[1] if len(fdme.team_data) >= 2 else None
        self.home_name = (team_left.team_name if team_left and team_left.team_name else None) or "Domicile"
        self.away_name = (team_right.team_name if team_right and team_right.team_name else None) or "Extérieur"
        self.left_is_a = team_left.is_A_team if team_left else True

        self.player_stats: dict[tuple[Side, str], _RunningPlayerStats] = {}
        for side, td in ((Side.HOME, team_left), (Side.AWAY, team_right)):
            if td is None:
                continue
            for pl in td.players:
                nj = _norm_jersey(pl.jersey)
                self.player_stats[(side, nj or pl.name)] = _RunningPlayerStats(
                    side=side,
                    jersey=pl.jersey,
                    name=pl.name,
                    is_captain=pl.is_captain,
                    is_libero=pl.is_libero,
                )

        self.match_side_stats: dict[Side, _RunningSideStats] = {
            Side.HOME: _RunningSideStats(),
            Side.AWAY: _RunningSideStats(),
        }
        self.match_lead_changes = 0
        self.match_ties = 0
        self.home_sets_won = 0
        self.away_sets_won = 0
        self.events: list[TimelineEvent] = []

    def _player_stat(self, side: Side, jersey: str | None) -> _RunningPlayerStats | None:
        if not jersey:
            return None
        return self.player_stats.get((side, _norm_jersey(jersey)))

    def _team_label(self, side: Side) -> str:
        return self.home_name if side == Side.HOME else self.away_name

    def _snapshot_players(self, active_set_num: int | None, cur_h: int, cur_a: int) -> list[dict[str, Any]]:
        out = [ps.to_dict(active_set_num=active_set_num, cur_h=cur_h, cur_a=cur_a) for ps in self.player_stats.values()]
        out.sort(
            key=lambda p: (
                0 if p["side"] == "HOME" else 1,
                -int(p["points_won_serving"]),
                -int(p["sets_played"]),
                int(_norm_jersey(p["jersey"])) if _norm_jersey(p["jersey"]).isdigit() else 999,
            )
        )
        return out

    def _snapshot_stats(
        self,
        set_side: dict[Side, _RunningSideStats] | None,
        set_lead_changes: int,
        set_ties: int,
        active_set_num: int | None,
        cur_h: int,
        cur_a: int,
        *,
        set_committed: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if set_side is None:
            s_dict: dict[str, Any] = {
                "home": _RunningSideStats().to_dict(),
                "away": _RunningSideStats().to_dict(),
                "lead_changes": 0,
                "ties_count": 0,
            }
            m_home = self.match_side_stats[Side.HOME].to_dict()
            m_away = self.match_side_stats[Side.AWAY].to_dict()
        else:
            s_dict = {
                "home": set_side[Side.HOME].to_dict(),
                "away": set_side[Side.AWAY].to_dict(),
                "lead_changes": set_lead_changes,
                "ties_count": set_ties,
            }
            if set_committed:
                m_home = self.match_side_stats[Side.HOME].to_dict()
                m_away = self.match_side_stats[Side.AWAY].to_dict()
            else:
                m_home = _merge_side_into_match(self.match_side_stats[Side.HOME], set_side[Side.HOME])
                m_away = _merge_side_into_match(self.match_side_stats[Side.AWAY], set_side[Side.AWAY])

        m_dict: dict[str, Any] = {
            "home": m_home,
            "away": m_away,
            "lead_changes": self.match_lead_changes + (0 if set_committed else set_lead_changes),
            "ties_count": self.match_ties + (0 if set_committed else set_ties),
            "players": self._snapshot_players(active_set_num, cur_h, cur_a),
        }
        return s_dict, m_dict

    def _emit(
        self,
        *,
        set_number: int,
        kind: EventKind,
        title: str,
        description: str,
        side: Side | None,
        cur_h: int,
        cur_a: int,
        serving_side: Side | None,
        rotation_pos: int | None,
        server_jersey: str | None,
        current_run: int,
        turn_index: int | None,
        rotation_size: int,
        home_court: dict[int, dict[str, Any]],
        away_court: dict[int, dict[str, Any]],
        set_side: dict[Side, _RunningSideStats] | None,
        set_lead_changes: int,
        set_ties: int,
        active_set_num: int | None,
        set_committed: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> None:
        srv_pl = _lookup_player(self.by_jersey, serving_side, server_jersey) if serving_side and server_jersey else None
        s_dict, m_dict = self._snapshot_stats(
            set_side, set_lead_changes, set_ties, active_set_num, cur_h, cur_a, set_committed=set_committed
        )
        self.events.append(
            TimelineEvent(
                index=len(self.events),
                set_number=set_number,
                kind=kind,
                title=title,
                description=description,
                side=side.value if side else None,
                home_sets=self.home_sets_won,
                away_sets=self.away_sets_won,
                home_score=cur_h,
                away_score=cur_a,
                serving_side=serving_side.value if serving_side else None,
                rotation_pos=rotation_pos,
                server_jersey=server_jersey,
                server_name=srv_pl.name if srv_pl else None,
                current_run=current_run,
                turn_index=turn_index,
                rotation_size=rotation_size,
                home_court=home_court,
                away_court=away_court,
                set_stats=s_dict,
                match_stats=m_dict,
                meta=meta or {},
            )
        )

    def _init_set_lineups(self, s: SetRecord, rot_size: int) -> dict[Side, dict[int, dict[str, Any]]]:
        lineups: dict[Side, dict[int, dict[str, Any]]] = {Side.HOME: {}, Side.AWAY: {}}
        for side, td_set in ((Side.HOME, s.left_team_data), (Side.AWAY, s.right_team_data)):
            if td_set is None:
                continue
            for pos in range(1, rot_size + 1):
                j = td_set.formation.get(pos)
                pl = _lookup_player(self.by_jersey, side, j)
                lineups[side][pos] = {
                    "jersey": j,
                    "name": pl.name if pl else None,
                    "is_sub": False,
                    "starter_jersey": j,
                }
                if j:
                    ps = self._player_stat(side, j)
                    if ps is not None:
                        ps.sets_started.add(s.number)
                        ps.starting_positions[pos] += 1
        return lineups

    def _finalize_starters_for_set(
        self,
        s: SetRecord,
        hs: int,
        as_: int,
        set_winner: Side | None,
    ) -> None:
        for side, td_set in ((Side.HOME, s.left_team_data), (Side.AWAY, s.right_team_data)):
            if td_set is None:
                continue
            seen: set[str] = set()
            for j in td_set.formation.values():
                nj = _norm_jersey(j)
                if not nj or nj in seen:
                    continue
                seen.add(nj)
                ps = self._player_stat(side, j)
                if ps is not None:
                    if set_winner is not None:
                        if set_winner == side:
                            ps.sets_won_when_started += 1
                        else:
                            ps.sets_lost_when_started += 1
                    ps.completed_sets_point_diff_started += (hs - as_) if side == Side.HOME else (as_ - hs)

    def _replay_invalid_set(
        self,
        s: SetRecord,
        sa: SetAnalysis | None,
        rot_size: int,
        slot_lineups: dict[Side, dict[int, dict[str, Any]]],
        set_side: dict[Side, _RunningSideStats],
        set_sanctions: list[SanctionRecord],
    ) -> None:
        td_home, td_away = s.left_team_data, s.right_team_data
        hs = s.score[0] if s.score else (td_home.points or 0 if td_home else 0)
        as_ = s.score[1] if s.score else (td_away.points or 0 if td_away else 0)
        set_side[Side.HOME].points = hs
        set_side[Side.AWAY].points = as_
        set_side[Side.HOME].max_lead = max(0, hs - as_)
        set_side[Side.AWAY].max_lead = max(0, as_ - hs)

        for side, td_set in ((Side.HOME, td_home), (Side.AWAY, td_away)):
            if td_set is None:
                continue
            set_side[side].timeouts_called = len(td_set.timeouts)
            set_side[side].substitutions_made = len(td_set.replacements)
            set_side[side].substitutions_closed = sum(1 for r in td_set.replacements if r.is_closed)
            for r in td_set.replacements:
                ps_in = self._player_stat(side, r.player_in)
                ps_out = self._player_stat(side, r.player_out)
                if ps_in is not None:
                    ps_in.sets_subbed_in.add(s.number)
                    ps_in.subs_in += 1
                    if r.is_closed:
                        ps_in.closed_subs += 1
                if ps_out is not None:
                    ps_out.sets_subbed_out.add(s.number)
                    ps_out.subs_out += 1

        for sc in set_sanctions:
            sc_side = Side.HOME if ((sc.team.upper() == "A") == self.left_is_a) else Side.AWAY
            set_side[sc_side].sanctions_by_type[sc.sanction_type.value] += 1
            ps = self._player_stat(sc_side, sc.player_jersey)
            if ps is not None:
                ps.sanctions_count += 1
                ps.sanctions_by_type[sc.sanction_type.value] += 1

        set_winner = Side.HOME if hs > as_ else (Side.AWAY if as_ > hs else None)
        if set_winner == Side.HOME:
            self.home_sets_won += 1
        elif set_winner == Side.AWAY:
            self.away_sets_won += 1
        self._finalize_starters_for_set(s, hs, as_, set_winner)

        _commit_set_into_match(self.match_side_stats[Side.HOME], set_side[Side.HOME])
        _commit_set_into_match(self.match_side_stats[Side.AWAY], set_side[Side.AWAY])
        warns = ", ".join(sa.timeline.warnings) if sa else "missing_analysis"
        self._emit(
            set_number=s.number,
            kind="SET_INVALID",
            title=f"Set {s.number} — Chronologie incomplète ({hs}-{as_})",
            description=f"Impossible de reconstruire point par point ({warns}). Score et effectifs enregistrés.",
            side=None,
            cur_h=hs,
            cur_a=as_,
            serving_side=s.first_serving_side,
            rotation_pos=None,
            server_jersey=None,
            current_run=0,
            turn_index=None,
            rotation_size=rot_size,
            home_court=_court_view(slot_lineups[Side.HOME], 1, rot_size),
            away_court=_court_view(slot_lineups[Side.AWAY], 1, rot_size),
            set_side=set_side,
            set_lead_changes=0,
            set_ties=0,
            active_set_num=None,
            set_committed=True,
            meta={"warnings": sa.timeline.warnings if sa else []},
        )

    def _replay_valid_set(
        self,
        s: SetRecord,
        sa: SetAnalysis,
        max_set_num: int,
        set_sanctions: list[SanctionRecord],
    ) -> None:
        rot_size = sa.timeline.rotation_size
        slot_lineups = self._init_set_lineups(s, rot_size)
        cur_rot: dict[Side, int] = {Side.HOME: 1, Side.AWAY: 1}
        set_side: dict[Side, _RunningSideStats] = {
            Side.HOME: _RunningSideStats(),
            Side.AWAY: _RunningSideStats(),
        }
        set_lead_changes = 0
        set_ties = 0
        prev_leader: Side | None = None
        seen_ties: set[int] = set()
        is_tiebreak = s.number == 5 or (s.number == 3 and max_set_num == 3 and s.court_switch_score is not None)
        money_threshold = 11 if is_tiebreak else 19

        def _update_flow(h: int, a: int) -> None:
            nonlocal prev_leader, set_lead_changes, set_ties
            if h == 0 and a == 0:
                return
            diff = h - a
            if diff > set_side[Side.HOME].max_lead:
                set_side[Side.HOME].max_lead = diff
            if -diff > set_side[Side.AWAY].max_lead:
                set_side[Side.AWAY].max_lead = -diff
            if h > money_threshold:
                set_side[Side.HOME].money_time_points = h - money_threshold
            if a > money_threshold:
                set_side[Side.AWAY].money_time_points = a - money_threshold
            if diff > 0:
                cur_leader: Side | None = Side.HOME
            elif diff < 0:
                cur_leader = Side.AWAY
            else:
                cur_leader = None
                if h not in seen_ties:
                    seen_ties.add(h)
                    set_ties += 1
            if cur_leader is not None and prev_leader is not None and cur_leader != prev_leader:
                set_lead_changes += 1
            if cur_leader is not None:
                prev_leader = cur_leader

        first_srv = sa.timeline.first_serving_side
        srv_lbl = self._team_label(first_srv) if first_srv else "—"
        self._emit(
            set_number=s.number,
            kind="SET_START",
            title=f"Début du Set {s.number}",
            description=f"1er serveur : {srv_lbl} · Format {rot_size}x{rot_size}",
            side=first_srv,
            cur_h=0,
            cur_a=0,
            serving_side=first_srv,
            rotation_pos=1,
            server_jersey=slot_lineups[first_srv].get(1, {}).get("jersey") if first_srv else None,
            current_run=1,
            turn_index=0,
            rotation_size=rot_size,
            home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
            away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
            set_side=set_side,
            set_lead_changes=set_lead_changes,
            set_ties=set_ties,
            active_set_num=s.number,
        )

        to_eval_by_score: dict[tuple[Side, int, int], list[TimeoutEvaluation]] = defaultdict(list)
        for te in sa.timeline.timeout_evaluations:
            to_eval_by_score[(te.side, te.team_score, te.opponent_score)].append(te)

        pending_tos: list[_PendingTimeout] = []
        pending_subs: list[_PendingSub] = []
        for side, td_set in ((Side.HOME, s.left_team_data), (Side.AWAY, s.right_team_data)):
            if td_set is None:
                continue
            for to in td_set.timeouts:
                th, ta = (to.team_score, to.opponent_score) if side == Side.HOME else (to.opponent_score, to.team_score)
                eval_list = to_eval_by_score.get((side, to.team_score, to.opponent_score), [])
                pending_tos.append(
                    _PendingTimeout(
                        side=side,
                        home_score=th,
                        away_score=ta,
                        total=th + ta,
                        evaluation=eval_list.pop(0) if eval_list else None,
                    )
                )
            for sub in td_set.replacements:
                has_sc = sub.team_score is not None and sub.opponent_score is not None
                sh = (sub.team_score if side == Side.HOME else sub.opponent_score) if has_sc else None
                sa_sc = (sub.opponent_score if side == Side.HOME else sub.team_score) if has_sc else None
                tot = (
                    (sub.team_score + sub.opponent_score)
                    if (sub.team_score is not None and sub.opponent_score is not None)
                    else 9999
                )
                pending_subs.append(
                    _PendingSub(side=side, sub=sub, total=tot, has_score=has_sc, home_score=sh, away_score=sa_sc)
                )

        pending_sanctions: list[_PendingSanction] = []
        for sc in set_sanctions:
            sc_side = Side.HOME if ((sc.team.upper() == "A") == self.left_is_a) else Side.AWAY
            sh = (sc.score[0] if sc_side == Side.HOME else sc.score[1]) if sc.score else None
            sa_sc = (sc.score[1] if sc_side == Side.HOME else sc.score[0]) if sc.score else None
            pending_sanctions.append(
                _PendingSanction(
                    side=sc_side,
                    sanction=sc,
                    total=(sc.score[0] + sc.score[1]) if sc.score else 9999,
                    has_score=sc.score is not None,
                    home_score=sh,
                    away_score=sa_sc,
                )
            )

        court_switch_done = False

        def _trigger_mid_events(
            cur_h: int,
            cur_a: int,
            active_turn: ServiceTurn | None,
            current_run: int,
            *,
            force_flush: bool = False,
        ) -> None:
            nonlocal court_switch_done
            cur_tot = cur_h + cur_a

            if (
                not court_switch_done
                and s.court_switch_score is not None
                and ((cur_h, cur_a) == s.court_switch_score or force_flush)
            ):
                court_switch_done = True
                self._emit(
                    set_number=s.number,
                    kind="COURT_SWITCH",
                    title=f"Changement de terrain ({s.court_switch_score[0]}-{s.court_switch_score[1]})",
                    description=f"Les équipes changent de côté à {cur_h}-{cur_a}.",
                    side=None,
                    cur_h=cur_h,
                    cur_a=cur_a,
                    serving_side=active_turn.side if active_turn else None,
                    rotation_pos=active_turn.rotation_pos if active_turn else None,
                    server_jersey=active_turn.server_jersey if active_turn else None,
                    current_run=current_run,
                    turn_index=active_turn.turn_index if active_turn else None,
                    rotation_size=rot_size,
                    home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
                    away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
                    set_side=set_side,
                    set_lead_changes=set_lead_changes,
                    set_ties=set_ties,
                    active_set_num=s.number,
                )

            for ps_item in pending_subs:
                if ps_item.triggered:
                    continue
                if not force_flush and not (
                    ps_item.has_score
                    and ((ps_item.home_score == cur_h and ps_item.away_score == cur_a) or cur_tot > ps_item.total)
                ):
                    continue
                ps_item.triggered = True
                sub = ps_item.sub
                sub_side = ps_item.side
                set_side[sub_side].substitutions_made += 1
                if sub.is_closed:
                    set_side[sub_side].substitutions_closed += 1

                if 1 <= sub.position <= rot_size and sub.player_in:
                    pl_in = _lookup_player(self.by_jersey, sub_side, sub.player_in)
                    starter_j = slot_lineups[sub_side].get(sub.position, {}).get("starter_jersey")
                    slot_lineups[sub_side][sub.position] = {
                        "jersey": sub.player_in,
                        "name": pl_in.name if pl_in else None,
                        "is_sub": _norm_jersey(sub.player_in) != _norm_jersey(starter_j),
                        "starter_jersey": starter_j,
                    }

                p_in_stat = self._player_stat(sub_side, sub.player_in)
                p_out_stat = self._player_stat(sub_side, sub.player_out)
                if p_in_stat is not None:
                    p_in_stat.sets_subbed_in.add(s.number)
                    p_in_stat.subs_in += 1
                    if sub.is_closed:
                        p_in_stat.closed_subs += 1
                if p_out_stat is not None:
                    p_out_stat.sets_subbed_out.add(s.number)
                    p_out_stat.subs_out += 1

                eq_lbl = self._team_label(sub_side)
                in_name = p_in_stat.name if p_in_stat else ""
                out_name = p_out_stat.name if p_out_stat else ""
                closed_lbl = " (fermé)" if sub.is_closed else ""
                self._emit(
                    set_number=s.number,
                    kind="SUBSTITUTION",
                    title=(
                        f"Remplacement {eq_lbl} P{sub.position} : "
                        f"#{sub.player_in or '?'} ↔ #{sub.player_out or '?'}"
                    ),
                    description=(
                        f"Entrée #{sub.player_in or '?'} {in_name} / Sortie #{sub.player_out or '?'} {out_name} "
                        f"en poste {sub.position}{closed_lbl} à {cur_h}-{cur_a}."
                    ),
                    side=sub_side,
                    cur_h=cur_h,
                    cur_a=cur_a,
                    serving_side=active_turn.side if active_turn else None,
                    rotation_pos=active_turn.rotation_pos if active_turn else None,
                    server_jersey=active_turn.server_jersey if active_turn else None,
                    current_run=current_run,
                    turn_index=active_turn.turn_index if active_turn else None,
                    rotation_size=rot_size,
                    home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
                    away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
                    set_side=set_side,
                    set_lead_changes=set_lead_changes,
                    set_ties=set_ties,
                    active_set_num=s.number,
                    meta={
                        "position": sub.position,
                        "player_in": sub.player_in,
                        "player_out": sub.player_out,
                        "is_closed": sub.is_closed,
                    },
                )

            for pt in pending_tos:
                if pt.triggered:
                    continue
                if force_flush or (pt.home_score == cur_h and pt.away_score == cur_a) or cur_tot > pt.total:
                    pt.triggered = True
                    set_side[pt.side].timeouts_called += 1
                    if force_flush and pt.evaluation and pt.evaluation.stopped_opponent_run and not pt.resolved:
                        pt.resolved = True
                        set_side[pt.side].timeouts_effective += 1
                    eq_lbl = self._team_label(pt.side)
                    self._emit(
                        set_number=s.number,
                        kind="TIMEOUT",
                        title=f"Temps-mort {eq_lbl} ({cur_h}-{cur_a})",
                        description=f"Temps-mort demandé par {eq_lbl} à {cur_h}-{cur_a}.",
                        side=pt.side,
                        cur_h=cur_h,
                        cur_a=cur_a,
                        serving_side=active_turn.side if active_turn else None,
                        rotation_pos=active_turn.rotation_pos if active_turn else None,
                        server_jersey=active_turn.server_jersey if active_turn else None,
                        current_run=current_run,
                        turn_index=active_turn.turn_index if active_turn else None,
                        rotation_size=rot_size,
                        home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
                        away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
                        set_side=set_side,
                        set_lead_changes=set_lead_changes,
                        set_ties=set_ties,
                        active_set_num=s.number,
                        meta={
                            "stopped_opponent_run": pt.evaluation.stopped_opponent_run if pt.evaluation else None,
                            "opponent_points_after_on_turn": (
                                pt.evaluation.opponent_points_after_on_turn if pt.evaluation else None
                            ),
                        },
                    )

            for psc in pending_sanctions:
                if psc.triggered:
                    continue
                if not force_flush and not (
                    psc.has_score
                    and ((psc.home_score == cur_h and psc.away_score == cur_a) or cur_tot > psc.total)
                ):
                    continue
                psc.triggered = True
                sc = psc.sanction
                sc_side = psc.side
                s_val = sc.sanction_type.value
                set_side[sc_side].sanctions_by_type[s_val] += 1
                ps = self._player_stat(sc_side, sc.player_jersey)
                if ps is not None:
                    ps.sanctions_count += 1
                    ps.sanctions_by_type[s_val] += 1
                eq_lbl = self._team_label(sc_side)
                label = _SANCTION_LABELS.get(sc.sanction_type, s_val)
                self._emit(
                    set_number=s.number,
                    kind="SANCTION",
                    title=f"Sanction {s_val} — {eq_lbl} #{sc.player_jersey or '?'}",
                    description=f"{label} pour {eq_lbl} (#{sc.player_jersey or '—'}) à {cur_h}-{cur_a}.",
                    side=sc_side,
                    cur_h=cur_h,
                    cur_a=cur_a,
                    serving_side=active_turn.side if active_turn else None,
                    rotation_pos=active_turn.rotation_pos if active_turn else None,
                    server_jersey=active_turn.server_jersey if active_turn else None,
                    current_run=current_run,
                    turn_index=active_turn.turn_index if active_turn else None,
                    rotation_size=rot_size,
                    home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
                    away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
                    set_side=set_side,
                    set_lead_changes=set_lead_changes,
                    set_ties=set_ties,
                    active_set_num=s.number,
                    meta={"sanction_type": s_val, "player_jersey": sc.player_jersey},
                )

        def _resolve_timeouts(turn_idx: int) -> None:
            for pt in pending_tos:
                if pt.triggered and not pt.resolved and pt.evaluation and pt.evaluation.turn_index == turn_idx:
                    pt.resolved = True
                    if pt.evaluation.stopped_opponent_run is True:
                        set_side[pt.side].timeouts_effective += 1

        for turn in sa.timeline.turns:
            if not turn.is_actual_serve_turn:
                continue

            srv_side = turn.side
            rcv_side = Side.AWAY if srv_side == Side.HOME else Side.HOME
            cur_rot[srv_side] = turn.rotation_pos
            cur_h = turn.start_score_home
            cur_a = turn.start_score_away
            _trigger_mid_events(cur_h, cur_a, turn, 1)

            srv_ps = self._player_stat(srv_side, turn.server_jersey)
            srv_team = set_side[srv_side]
            rcv_team = set_side[rcv_side]
            srv_rot = srv_team.rot(turn.rotation_pos)

            srv_team.service_turns += 1
            rcv_team.opponent_service_turns += 1
            srv_rot["service_turns"] += 1
            if srv_ps is not None:
                srv_ps.service_turns += 1

            srv_name_lbl = self._team_label(srv_side)
            rcv_name_lbl = self._team_label(rcv_side)
            srv_player_lbl = f"#{turn.server_jersey or '?'} {srv_ps.name if srv_ps else ''}".strip()

            for bp_idx in range(turn.break_points):
                run_counter = bp_idx + 1
                srv_team.serves_attempted += 1
                srv_team.break_points += 1
                srv_team.points += 1
                rcv_team.opponent_serves_attempted += 1

                srv_rot["serves_attempted"] += 1
                srv_rot["break_points"] += 1
                srv_rot["max_run"] = max(srv_rot["max_run"], run_counter)
                srv_rot["max_service_run"] = max(srv_rot["max_service_run"], run_counter)
                srv_rot["max_bp_run"] = max(srv_rot["max_bp_run"], run_counter)
                srv_team.max_service_run = max(srv_team.max_service_run, run_counter)
                srv_team.max_bp_run = max(srv_team.max_bp_run, run_counter)

                if srv_ps is not None:
                    srv_ps.serves_attempted += 1
                    srv_ps.points_won_serving += 1
                    srv_ps.max_service_run = max(srv_ps.max_service_run, run_counter)
                    srv_ps.max_bp_run = max(srv_ps.max_bp_run, run_counter)

                if srv_side == Side.HOME:
                    cur_h += 1
                else:
                    cur_a += 1
                _update_flow(cur_h, cur_a)

                is_final_win_bp = turn.won_set_on_serve and (bp_idx == turn.break_points - 1)
                if is_final_win_bp:
                    if turn.service_run >= 3:
                        srv_team.runs_3_plus += 1
                        if srv_ps is not None:
                            srv_ps.runs_3_plus += 1
                    if turn.service_run >= 5:
                        srv_team.runs_5_plus += 1
                        if srv_ps is not None:
                            srv_ps.runs_5_plus += 1
                    if turn.break_points >= 3:
                        srv_team.bp_runs_3_plus += 1
                        if srv_ps is not None:
                            srv_ps.bp_runs_3_plus += 1
                    if turn.break_points >= 5:
                        srv_team.bp_runs_5_plus += 1
                        if srv_ps is not None:
                            srv_ps.bp_runs_5_plus += 1
                    _resolve_timeouts(turn.turn_index)

                self._emit(
                    set_number=s.number,
                    kind="RALLY_BREAK_POINT",
                    title=f"Break Point {srv_name_lbl} ({cur_h}-{cur_a})",
                    description=(
                        f"Service {srv_player_lbl} (P{turn.rotation_pos}) → "
                        f"Point au service (+1 BP, service #{run_counter})."
                    ),
                    side=srv_side,
                    cur_h=cur_h,
                    cur_a=cur_a,
                    serving_side=srv_side,
                    rotation_pos=turn.rotation_pos,
                    server_jersey=turn.server_jersey,
                    current_run=run_counter,
                    turn_index=turn.turn_index,
                    rotation_size=rot_size,
                    home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
                    away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
                    set_side=set_side,
                    set_lead_changes=set_lead_changes,
                    set_ties=set_ties,
                    active_set_num=s.number,
                    meta={"won_set_on_serve": is_final_win_bp, "break_points_in_turn": run_counter},
                )
                _trigger_mid_events(cur_h, cur_a, turn, run_counter)

            if not turn.won_set_on_serve:
                final_srv_count = turn.service_run
                srv_team.serves_attempted += 1
                rcv_team.opponent_serves_attempted += 1
                rcv_team.sideouts_earned += 1
                rcv_team.points += 1
                srv_rot["serves_attempted"] += 1
                srv_rot["max_run"] = max(srv_rot["max_run"], final_srv_count)
                srv_rot["max_service_run"] = max(srv_rot["max_service_run"], final_srv_count)
                srv_team.max_service_run = max(srv_team.max_service_run, final_srv_count)

                if turn.break_points == 0:
                    srv_team.zero_point_turns += 1
                    srv_rot["zero_point_turns"] += 1
                    rcv_team.immediate_sideouts += 1
                    if srv_ps is not None:
                        srv_ps.zero_point_turns += 1
                if final_srv_count >= 3:
                    srv_team.runs_3_plus += 1
                    if srv_ps is not None:
                        srv_ps.runs_3_plus += 1
                if final_srv_count >= 5:
                    srv_team.runs_5_plus += 1
                    if srv_ps is not None:
                        srv_ps.runs_5_plus += 1
                if turn.break_points >= 3:
                    srv_team.bp_runs_3_plus += 1
                    if srv_ps is not None:
                        srv_ps.bp_runs_3_plus += 1
                if turn.break_points >= 5:
                    srv_team.bp_runs_5_plus += 1
                    if srv_ps is not None:
                        srv_ps.bp_runs_5_plus += 1

                if rcv_side == Side.HOME:
                    cur_h += 1
                else:
                    cur_a += 1
                if srv_ps is not None:
                    srv_ps.serves_attempted += 1
                    srv_ps.max_service_run = max(srv_ps.max_service_run, final_srv_count)

                cur_rot[rcv_side] = (cur_rot[rcv_side] % rot_size) + 1
                _resolve_timeouts(turn.turn_index)
                _update_flow(cur_h, cur_a)

                self._emit(
                    set_number=s.number,
                    kind="RALLY_SIDEOUT",
                    title=f"Side-Out {rcv_name_lbl} ({cur_h}-{cur_a})",
                    description=(
                        f"Service {srv_player_lbl} (P{turn.rotation_pos}, série {final_srv_count} srv) → "
                        f"{rcv_name_lbl} reprend le service (+1, passe en P{cur_rot[rcv_side]})."
                    ),
                    side=rcv_side,
                    cur_h=cur_h,
                    cur_a=cur_a,
                    serving_side=rcv_side,
                    rotation_pos=cur_rot[rcv_side],
                    server_jersey=slot_lineups[rcv_side].get(cur_rot[rcv_side], {}).get("jersey"),
                    current_run=1,
                    turn_index=turn.turn_index,
                    rotation_size=rot_size,
                    home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
                    away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
                    set_side=set_side,
                    set_lead_changes=set_lead_changes,
                    set_ties=set_ties,
                    active_set_num=s.number,
                    meta={"immediate_sideout": turn.break_points == 0, "ended_turn_serves": final_srv_count},
                )
                _trigger_mid_events(cur_h, cur_a, turn, 1)

        _trigger_mid_events(sa.home_score, sa.away_score, None, 0, force_flush=True)

        set_winner = (
            Side.HOME if sa.home_score > sa.away_score else (Side.AWAY if sa.away_score > sa.home_score else None)
        )
        if set_winner == Side.HOME:
            self.home_sets_won += 1
        elif set_winner == Side.AWAY:
            self.away_sets_won += 1
        self._finalize_starters_for_set(s, sa.home_score, sa.away_score, set_winner)

        _commit_set_into_match(self.match_side_stats[Side.HOME], set_side[Side.HOME])
        _commit_set_into_match(self.match_side_stats[Side.AWAY], set_side[Side.AWAY])
        self.match_lead_changes += set_lead_changes
        self.match_ties += set_ties

        win_lbl = self._team_label(set_winner) if set_winner else "Égalité"
        self._emit(
            set_number=s.number,
            kind="SET_END",
            title=f"Fin du Set {s.number} — {win_lbl} ({sa.home_score}-{sa.away_score})",
            description=(
                f"Set {s.number} remporté par {win_lbl} ({sa.home_score}-{sa.away_score}). "
                f"Score sets : {self.home_sets_won}-{self.away_sets_won}."
            ),
            side=set_winner,
            cur_h=sa.home_score,
            cur_a=sa.away_score,
            serving_side=None,
            rotation_pos=None,
            server_jersey=None,
            current_run=0,
            turn_index=None,
            rotation_size=rot_size,
            home_court=_court_view(slot_lineups[Side.HOME], cur_rot[Side.HOME], rot_size),
            away_court=_court_view(slot_lineups[Side.AWAY], cur_rot[Side.AWAY], rot_size),
            set_side=set_side,
            set_lead_changes=set_lead_changes,
            set_ties=set_ties,
            active_set_num=None,
            set_committed=True,
        )

    def build(self) -> list[TimelineEvent]:
        """Build all chronological events across all sets of the match."""
        self._emit(
            set_number=0,
            kind="MATCH_START",
            title="Début du match",
            description=f"{self.home_name} vs {self.away_name} ({self.fdme.code or '—'})",
            side=None,
            cur_h=0,
            cur_a=0,
            serving_side=None,
            rotation_pos=None,
            server_jersey=None,
            current_run=0,
            turn_index=None,
            rotation_size=6,
            home_court={},
            away_court={},
            set_side=None,
            set_lead_changes=0,
            set_ties=0,
            active_set_num=None,
            set_committed=True,
        )

        an_by_num = {s.set_number: s for s in self.analysis.sets}
        max_set_num = max((s.number for s in self.fdme.sets), default=0)
        sanctions_by_set: dict[int, list[SanctionRecord]] = defaultdict(list)
        for sc in self.fdme.sanctions:
            sanctions_by_set[sc.set_number].append(sc)

        for s in sorted(self.fdme.sets, key=lambda x: x.number):
            sa = an_by_num.get(s.number)
            if sa is None or not sa.timeline.timeline_valid:
                rot_size = sa.timeline.rotation_size if sa else 6
                lineups = self._init_set_lineups(s, rot_size)
                self._replay_invalid_set(
                    s,
                    sa,
                    rot_size,
                    lineups,
                    {Side.HOME: _RunningSideStats(), Side.AWAY: _RunningSideStats()},
                    sanctions_by_set.get(s.number, []),
                )
            else:
                self._replay_valid_set(s, sa, max_set_num, sanctions_by_set.get(s.number, []))

        final_h = self.fdme.sets[-1].score[0] if self.fdme.sets and self.fdme.sets[-1].score else 0
        final_a = self.fdme.sets[-1].score[1] if self.fdme.sets and self.fdme.sets[-1].score else 0
        self._emit(
            set_number=max_set_num,
            kind="MATCH_END",
            title=f"Fin du Match — {self.home_sets_won} - {self.away_sets_won}",
            description=(
                f"Score final : {self.home_name} {self.home_sets_won} - "
                f"{self.away_sets_won} {self.away_name}."
            ),
            side=self.analysis.winner_side,
            cur_h=final_h,
            cur_a=final_a,
            serving_side=None,
            rotation_pos=None,
            server_jersey=None,
            current_run=0,
            turn_index=None,
            rotation_size=6,
            home_court={},
            away_court={},
            set_side=None,
            set_lead_changes=0,
            set_ties=0,
            active_set_num=None,
            set_committed=True,
        )
        return self.events


def _verify_replay_parity(
    analysis: MatchAnalysis,
    final_event: TimelineEvent,
    player_stats: dict[tuple[Side, str], _RunningPlayerStats],
) -> list[VerificationCheck]:
    """Confirm that the final chronological replay snapshot matches ``MatchAnalysis`` exactly."""
    checks: list[VerificationCheck] = []
    m_stats = final_event.match_stats

    for side_lbl, side_key, team_an in (
        ("Domicile", "home", analysis.home_team),
        ("Extérieur", "away", analysis.away_team),
    ):
        rt = m_stats[side_key]
        pairs = [
            ("Points marqués", team_an.points_for, rt["points"]),
            ("Tours au service", team_an.service_turns, rt["service_turns"]),
            ("Services effectués", team_an.serves_attempted, rt["serves_attempted"]),
            ("Break Points", team_an.break_points, rt["break_points"]),
            ("Side-Outs gagnés", team_an.sideouts_earned, rt["sideouts_earned"]),
            ("Side-Outs immédiats", team_an.immediate_sideouts, rt["immediate_sideouts"]),
            ("Série max (services)", team_an.max_service_run, rt["max_service_run"]),
            ("Série max (BP)", team_an.max_bp_run, rt["max_bp_run"]),
            ("Temps-morts appelés", team_an.timeouts_called, rt["timeouts_called"]),
            ("Temps-morts efficaces", team_an.timeouts_effective, rt["timeouts_effective"]),
            ("Remplacements", team_an.substitutions_made, rt["substitutions_made"]),
        ]
        for metric_name, expected, actual in pairs:
            checks.append(
                VerificationCheck(
                    category=f"Parité Stats ({side_lbl})",
                    name=metric_name,
                    status="ok" if expected == actual else "error",
                    expected=str(expected),
                    actual=str(actual),
                )
            )

    if analysis.all_timelines_valid:
        for side_lbl, side, team_an in (
            ("Domicile", Side.HOME, analysis.home_team),
            ("Extérieur", Side.AWAY, analysis.away_team),
        ):
            p_bp = sum(ps.points_won_serving for ps in player_stats.values() if ps.side == side)
            p_srv = sum(ps.serves_attempted for ps in player_stats.values() if ps.side == side)
            checks.append(
                VerificationCheck(
                    category=f"Cohérence Joueurs ({side_lbl})",
                    name="Somme BP joueurs == BP équipe",
                    status="ok" if p_bp == team_an.break_points else "error",
                    expected=str(team_an.break_points),
                    actual=str(p_bp),
                )
            )
            checks.append(
                VerificationCheck(
                    category=f"Cohérence Joueurs ({side_lbl})",
                    name="Somme services joueurs == Services équipe",
                    status="ok" if p_srv == team_an.serves_attempted else "error",
                    expected=str(team_an.serves_attempted),
                    actual=str(p_srv),
                )
            )

    return checks


def build_match_replay(fdme: FdmeRecord) -> MatchReplay:
    """Build complete FDME completeness checks and chronological event-by-event replay."""
    analysis = analyze_fdme_record(fdme)
    checks = verify_fdme_completeness(fdme, analysis)
    fdme_summary = _fdme_to_summary_dict(fdme, analysis)
    analysis_summary: dict[str, Any] = {
        **analysis.to_metrics_dict(include_timeline=True),
        "home_team": {
            "service_turns": analysis.home_team.service_turns,
            "serves_attempted": analysis.home_team.serves_attempted,
            "break_points": analysis.home_team.break_points,
            "sideouts_earned": analysis.home_team.sideouts_earned,
            "immediate_sideouts": analysis.home_team.immediate_sideouts,
            "max_service_run": analysis.home_team.max_service_run,
            "timeouts_called": analysis.home_team.timeouts_called,
            "timeouts_effective": analysis.home_team.timeouts_effective,
            "substitutions_made": analysis.home_team.substitutions_made,
            "sanctions_count": analysis.home_team.sanctions_count,
            **analysis.home_team.to_metrics_dict(),
        },
        "away_team": {
            "service_turns": analysis.away_team.service_turns,
            "serves_attempted": analysis.away_team.serves_attempted,
            "break_points": analysis.away_team.break_points,
            "sideouts_earned": analysis.away_team.sideouts_earned,
            "immediate_sideouts": analysis.away_team.immediate_sideouts,
            "max_service_run": analysis.away_team.max_service_run,
            "timeouts_called": analysis.away_team.timeouts_called,
            "timeouts_effective": analysis.away_team.timeouts_effective,
            "substitutions_made": analysis.away_team.substitutions_made,
            "sanctions_count": analysis.away_team.sanctions_count,
            **analysis.away_team.to_metrics_dict(),
        },
    }

    builder = _MatchReplayBuilder(fdme, analysis)
    events = builder.build()
    parity_checks = _verify_replay_parity(analysis, events[-1], builder.player_stats)
    return MatchReplay(
        fdme_summary=fdme_summary,
        analysis_summary=analysis_summary,
        checks=checks,
        parity_checks=parity_checks,
        events=events,
    )
