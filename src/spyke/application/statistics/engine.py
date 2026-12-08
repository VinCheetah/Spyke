"""Bulk and incremental statistics computation engine for Spyke."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from spyke.application.cleaning.normalizers import normalize_key
from spyke.application.statistics.match_analyzer import (
    STATISTICS_VERSION,
    MatchAnalysis,
    MatchPlayerInput,
    SetInput,
    accumulate_player_rotation_dict,
    analyze_match,
    distribution_median,
    finalize_player_rotation_dict,
)
from spyke.domain.enums import Category, MatchStatus, RoleReferee, Side
from spyke.domain.rules.categorisation import infer_youth_max_age_cutoff
from spyke.domain.rules.service_timeline import SanctionInput, SetTeamInput, SubstitutionInput, TimeoutInput
from spyke.infrastructure.database.models.models import (
    ClubSeasonStatisticsModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CoachSeasonStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    DataAnomalyModel,
    DatabaseFacetStateModel,
    EntityModel,
    EntitySeasonStatisticsModel,
    EntityStatisticsModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchProDataModel,
    MatchRefereeModel,
    MatchSanctionModel,
    MatchSetModel,
    MatchSetSubstitutionModel,
    MatchSetTeamModel,
    MatchSetTimeoutModel,
    MatchStatisticsModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerMatchStatisticsModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    PrecomputedAnalyticsModel,
    RefereeCareerStatisticsModel,
    RefereeSeasonStatisticsModel,
    SeasonModel,
    TeamMatchStatisticsModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    TeamStatisticsModel,
)
from spyke.infrastructure.database.session import chunked, delete_in_chunks

_CHUNK_SIZE = 500
_MAX_BIND_PARAMS = 28000
_NON_PLAYED_STATUSES = frozenset(
    {
        MatchStatus.SCHEDULED,
        MatchStatus.EXEMPT,
        MatchStatus.CANCELLED,
        MatchStatus.POSTPONED,
        MatchStatus.UNKNOWN,
    }
)


def _chunks[T](items: Sequence[T], size: int = _CHUNK_SIZE) -> Iterable[Sequence[T]]:
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


def _safe_insert(session: Session, model: type[Any], rows: Sequence[dict[str, Any]], *, max_rows: int = 1000) -> None:
    if not rows:
        return
    num_cols = max(1, len(rows[0]))
    csize = max(100, min(max_rows, _MAX_BIND_PARAMS // num_cols))
    stmt = insert(model)
    for chunk in _chunks(rows, csize):
        session.execute(stmt, list(chunk))


def _pct(num: int, den: int) -> float | None:
    return round(num / den * 100.0, 2) if den > 0 else None


def _ffvb_ranking_points(sets_won: int, sets_lost: int, *, won: bool | None, is_forfeit: bool) -> int:
    if won is None:
        return 0
    if is_forfeit and not won:
        return 0
    if sets_won == 3:
        return 2 if sets_lost == 2 else 3
    if sets_lost == 3:
        return 1 if sets_won == 2 else 0
    # Best-of-3 youth/loisir format (2 sets to win)
    if sets_won == 2 and sets_lost <= 1:
        return 2 if sets_lost == 1 else 3
    if sets_lost == 2 and sets_won <= 1:
        return 1 if sets_won == 1 else 0
    return 3 if won else 0


def _accumulate_int_dist(acc: dict[int, int], mapping: dict[str, int] | dict[int, int] | None) -> None:
    """Merge a run-length histogram into an integer-keyed accumulator in place."""
    if not mapping:
        return
    for k, v in mapping.items():
        k_str = str(k)
        if k_str.lstrip("-").isdigit() and int(v) > 0:
            acc[int(k_str)] = acc.get(int(k_str), 0) + int(v)


def _finalize_int_dist(acc: dict[int, int]) -> dict[str, int]:
    """Convert an integer-keyed histogram accumulator into a sorted string-keyed dict."""
    return {str(k): acc[k] for k in sorted(acc)}


def _accumulate_rotation_dict(acc: dict[str, dict[str, Any]], mapping: dict[str, Any] | None) -> None:
    """Merge per-rotation stats into ``acc`` in place."""
    if not mapping:
        return
    for rot_key, raw_vals in mapping.items():
        vals = cast(dict[str, Any], raw_vals)
        cur = acc.get(rot_key)
        if cur is None:
            cur = {
                "rotation_pos": int(rot_key),
                "service_turns": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "points_lost_serving": 0,
                "max_run": 0,
                "max_service_run": 0,
                "max_bp_run": 0,
                "zero_point_turns": 0,
                "receptions_faced": 0,
                "sideouts_earned": 0,
                "points_lost_receiving": 0,
            }
            acc[rot_key] = cur
        cur["service_turns"] += int(vals.get("service_turns", 0))
        cur["serves_attempted"] += int(vals.get("serves_attempted", 0))
        cur["break_points"] += int(vals.get("break_points", 0))
        cur["points_lost_serving"] += int(vals.get("points_lost_serving", 0))
        cur["max_service_run"] = max(
            int(cur["max_service_run"]), int(vals.get("max_service_run", vals.get("max_run", 0)))
        )
        cur["max_run"] = cur["max_service_run"]
        cur["max_bp_run"] = max(int(cur["max_bp_run"]), int(vals.get("max_bp_run", 0)))
        cur["zero_point_turns"] += int(vals.get("zero_point_turns", 0))
        cur["receptions_faced"] += int(vals.get("receptions_faced", 0))
        cur["sideouts_earned"] += int(vals.get("sideouts_earned", 0))
        cur["points_lost_receiving"] += int(vals.get("points_lost_receiving", 0))


def _finalize_rotation_dict(acc: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compute derived percentages and return rotations sorted by position."""
    for vals in acc.values():
        sa = int(vals["serves_attempted"])
        rf = int(vals["receptions_faced"])
        vals["break_point_pct"] = round(int(vals["break_points"]) / sa * 100.0, 2) if sa > 0 else None
        vals["sideout_pct"] = round(int(vals["sideouts_earned"]) / rf * 100.0, 2) if rf > 0 else None
        vals["points_won_total"] = int(vals["break_points"]) + int(vals["sideouts_earned"])
        vals["points_lost_total"] = int(vals["points_lost_serving"]) + int(vals["points_lost_receiving"])
        vals["point_diff"] = vals["points_won_total"] - vals["points_lost_total"]
    return dict(sorted(acc.items(), key=lambda kv: int(kv[0])))


def _make_pro_acc() -> dict[str, Any]:
    """Return an accumulator dictionary for DataVolley professional box-score metrics."""
    return {
        "matches": 0,
        "sets": 0,
        "points_total": 0,
        "break_points": 0,
        "gain_loss": 0,
        "serve_total": 0,
        "serve_errors": 0,
        "serve_aces": 0,
        "rec_total": 0,
        "rec_errors": 0,
        "rec_pos_sum": 0.0,
        "rec_exc_sum": 0.0,
        "att_total": 0,
        "att_errors": 0,
        "att_blocked": 0,
        "att_points": 0,
        "block_points": 0,
        "mvp_count": 0,
        "positions": defaultdict(int),
    }


def _accumulate_pro_metrics(acc: dict[str, Any], pro: dict[str, Any] | None, *, sets_count: int = 0) -> None:
    """Fold one match/player/team ``pro`` metrics payload into *acc*."""
    if not pro:
        return
    acc["matches"] += int(pro.get("matches") or 1)
    acc["sets"] += max(0, sets_count)
    acc["points_total"] += int(pro.get("points_total") or 0)
    acc["break_points"] += int(pro.get("break_points") or 0)
    acc["gain_loss"] += int(pro.get("gain_loss") or 0)
    acc["serve_total"] += int(pro.get("serve_total") or 0)
    acc["serve_errors"] += int(pro.get("serve_errors") or 0)
    acc["serve_aces"] += int(pro.get("serve_aces") or 0)
    r_tot = int(pro.get("rec_total") or 0)
    acc["rec_total"] += r_tot
    acc["rec_errors"] += int(pro.get("rec_errors") or 0)
    if r_tot > 0:
        if pro.get("rec_pos_pct") is not None:
            acc["rec_pos_sum"] += float(pro["rec_pos_pct"]) * r_tot
        if pro.get("rec_exc_pct") is not None:
            acc["rec_exc_sum"] += float(pro["rec_exc_pct"]) * r_tot
    acc["att_total"] += int(pro.get("att_total") or 0)
    acc["att_errors"] += int(pro.get("att_errors") or 0)
    acc["att_blocked"] += int(pro.get("att_blocked") or 0)
    acc["att_points"] += int(pro.get("att_points") or 0)
    acc["block_points"] += int(pro.get("block_points") or 0)
    if pro.get("mvp_count"):
        acc["mvp_count"] += int(pro["mvp_count"])
    elif pro.get("is_mvp"):
        acc["mvp_count"] += 1
    pos = pro.get("official_position")
    if pos:
        acc["positions"][str(pos)] += 1


def _finalize_pro_metrics(acc: dict[str, Any]) -> dict[str, Any] | None:
    """Finalize accumulated pro scouting metrics into a compact summary dict."""
    if acc["matches"] <= 0:
        return None
    r_tot = acc["rec_total"]
    a_tot = acc["att_total"]
    s_tot = acc["serve_total"]
    sets = acc["sets"]
    m_cnt = acc["matches"]
    pos_counts = dict(acc["positions"])
    top_pos = max(pos_counts.items(), key=lambda kv: kv[1])[0] if pos_counts else None
    return {
        "matches": m_cnt,
        "sets": sets,
        "points_total": acc["points_total"],
        "break_points": acc["break_points"],
        "gain_loss": acc["gain_loss"],
        "pts_per_set": round(acc["points_total"] / sets, 2) if sets > 0 else None,
        "pts_per_match": round(acc["points_total"] / m_cnt, 1),
        "serve_total": s_tot,
        "serve_errors": acc["serve_errors"],
        "serve_aces": acc["serve_aces"],
        "aces_per_set": round(acc["serve_aces"] / sets, 2) if sets > 0 else None,
        "serve_ace_pct": _pct(acc["serve_aces"], s_tot),
        "rec_total": r_tot,
        "rec_errors": acc["rec_errors"],
        "rec_pos_pct": round(acc["rec_pos_sum"] / r_tot, 1) if r_tot > 0 else None,
        "rec_exc_pct": round(acc["rec_exc_sum"] / r_tot, 1) if r_tot > 0 else None,
        "att_total": a_tot,
        "att_errors": acc["att_errors"],
        "att_blocked": acc["att_blocked"],
        "att_points": acc["att_points"],
        "att_pct": _pct(acc["att_points"], a_tot),
        "att_eff_pct": round((acc["att_points"] - acc["att_errors"] - acc["att_blocked"]) / a_tot * 100.0, 1)
        if a_tot > 0
        else None,
        "block_points": acc["block_points"],
        "blocks_per_set": round(acc["block_points"] / sets, 2) if sets > 0 else None,
        "mvp_count": acc["mvp_count"],
        "official_position": top_pos,
    }


def _match_pro_player_metrics(
    pro_row: MatchProDataModel,
    participants: Sequence[tuple[int, Side, str | None, str]],
) -> tuple[dict[str, Any], dict[Side, dict[str, Any]], dict[tuple[Side, int], dict[str, Any]]]:
    """Map stored DataProject player stats onto match/team/player metrics dictionaries."""
    rallies_total = sum(len(v) for v in (pro_row.rallies_by_set or {}).values() if isinstance(v, list))
    match_pro = {
        "dataproject_match_id": pro_row.dataproject_match_id,
        "dataproject_url": pro_row.dataproject_url,
        "scoresheet_pdf_url": pro_row.scoresheet_pdf_url,
        "datavolley_pdf_url": pro_row.datavolley_pdf_url,
        "spectators": pro_row.spectators,
        "mvp_name": pro_row.mvp_name,
        "mvp_person_id": pro_row.mvp_person_id,
        "has_rallies": rallies_total > 0,
        "rallies_count": rallies_total,
    }

    team_pro: dict[Side, dict[str, Any]] = {}
    player_pro: dict[tuple[Side, int], dict[str, Any]] = {}

    for side, stats_list in ((Side.HOME, pro_row.home_players_stats), (Side.AWAY, pro_row.away_players_stats)):
        if not stats_list:
            continue
        side_parts = [(pid, j, nm) for pid, s, j, nm in participants if s == side]
        by_jersey = {j: pid for pid, j, _nm in side_parts if j}
        by_name = {nm: pid for pid, _j, nm in side_parts if nm}

        t_acc = _make_pro_acc()
        t_acc["matches"] = 1
        t_gl = 0
        for box in stats_list:
            if not isinstance(box, dict):
                continue
            r_tot = int(box.get("rec_total") or 0)
            a_tot = int(box.get("att_total") or 0)
            p_tot = int(box.get("points_total") or 0)
            t_acc["points_total"] += p_tot
            t_acc["break_points"] += int(box.get("break_points") or 0)
            t_gl += int(box.get("gain_loss") or 0)
            t_acc["serve_total"] += int(box.get("serve_total") or 0)
            t_acc["serve_errors"] += int(box.get("serve_errors") or 0)
            t_acc["serve_aces"] += int(box.get("serve_aces") or 0)
            t_acc["rec_total"] += r_tot
            t_acc["rec_errors"] += int(box.get("rec_errors") or 0)
            if r_tot > 0:
                if box.get("rec_pos_pct") is not None:
                    t_acc["rec_pos_sum"] += float(box["rec_pos_pct"]) * r_tot
                if box.get("rec_exc_pct") is not None:
                    t_acc["rec_exc_sum"] += float(box["rec_exc_pct"]) * r_tot
            t_acc["att_total"] += a_tot
            t_acc["att_errors"] += int(box.get("att_errors") or 0)
            t_acc["att_blocked"] += int(box.get("att_blocked") or 0)
            t_acc["att_points"] += int(box.get("att_points") or 0)
            t_acc["block_points"] += int(box.get("block_points") or 0)

            j_raw = str(box.get("jersey") or "").strip() or None
            n_norm = normalize_key(str(box.get("name") or ""))
            pid = by_jersey.get(j_raw) if j_raw else None
            if pid is None and n_norm:
                pid = by_name.get(n_norm)
                if pid is None:
                    for cand_nm, cand_pid in by_name.items():
                        if n_norm in cand_nm or cand_nm in n_norm:
                            pid = cand_pid
                            break
            if pid is not None:
                is_mvp = bool(pro_row.mvp_person_id and pro_row.mvp_person_id == pid)
                player_pro[(side, pid)] = {
                    "official_position": box.get("official_position"),
                    "official_role": box.get("official_role"),
                    "points_total": p_tot,
                    "break_points": int(box.get("break_points") or 0),
                    "gain_loss": box.get("gain_loss"),
                    "serve_total": int(box.get("serve_total") or 0),
                    "serve_errors": int(box.get("serve_errors") or 0),
                    "serve_aces": int(box.get("serve_aces") or 0),
                    "rec_total": r_tot,
                    "rec_errors": int(box.get("rec_errors") or 0),
                    "rec_pos_pct": box.get("rec_pos_pct"),
                    "rec_exc_pct": box.get("rec_exc_pct"),
                    "att_total": a_tot,
                    "att_errors": int(box.get("att_errors") or 0),
                    "att_blocked": int(box.get("att_blocked") or 0),
                    "att_points": int(box.get("att_points") or 0),
                    "att_pct": box.get("att_pct")
                    if box.get("att_pct") is not None
                    else _pct(int(box.get("att_points") or 0), a_tot),
                    "block_points": int(box.get("block_points") or 0),
                    "is_mvp": is_mvp,
                    "per_set": box.get("per_set") or {},
                }

        t_r = t_acc["rec_total"]
        t_a = t_acc["att_total"]
        t_s = t_acc["serve_total"]
        team_pro[side] = {
            "points_total": t_acc["points_total"],
            "break_points": t_acc["break_points"],
            "gain_loss": t_gl,
            "serve_total": t_s,
            "serve_errors": t_acc["serve_errors"],
            "serve_aces": t_acc["serve_aces"],
            "serve_ace_pct": _pct(t_acc["serve_aces"], t_s),
            "rec_total": t_r,
            "rec_errors": t_acc["rec_errors"],
            "rec_pos_pct": round(t_acc["rec_pos_sum"] / t_r, 1) if t_r > 0 else None,
            "rec_exc_pct": round(t_acc["rec_exc_sum"] / t_r, 1) if t_r > 0 else None,
            "att_total": t_a,
            "att_errors": t_acc["att_errors"],
            "att_blocked": t_acc["att_blocked"],
            "att_points": t_acc["att_points"],
            "att_pct": _pct(t_acc["att_points"], t_a),
            "att_eff_pct": round((t_acc["att_points"] - t_acc["att_errors"] - t_acc["att_blocked"]) / t_a * 100.0, 1)
            if t_a > 0
            else None,
            "block_points": t_acc["block_points"],
        }

    return match_pro, team_pro, player_pro


ProgressCallback = Callable[[str, int, int, str], None]


@dataclass(frozen=True, slots=True)
class StatisticsComputeReport:
    """Telemetry summary of a statistics recomputation run."""

    mode: str
    duration_s: float
    matches_analyzed: int
    total_rows_written: int
    counts: dict[str, int]
    stage_timings: dict[str, float] = field(default_factory=lambda: dict[str, float]())


class StatisticsEngine:
    """Computes immutable match/set facts and refreshes derived season/career rollups."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def recompute_all(self, *, on_progress: ProgressCallback | None = None) -> StatisticsComputeReport:
        """Rebuild all analytical statistics tables deterministically from canonical DB facts."""
        t0 = time.perf_counter()
        stage_timings: dict[str, float] = {}

        t_del = time.perf_counter()
        if on_progress is not None:
            on_progress("clear_stats", 0, 1, "purge tables analytiques")
        for model in (
            MatchStatisticsModel,
            TeamMatchStatisticsModel,
            PlayerMatchStatisticsModel,
            PlayerSeasonStatisticsModel,
            PlayerCareerStatisticsModel,
            TeamSeasonStatisticsModel,
            TeamStatisticsModel,
            CoachSeasonStatisticsModel,
            CoachCareerStatisticsModel,
            RefereeSeasonStatisticsModel,
            RefereeCareerStatisticsModel,
            ClubSeasonStatisticsModel,
            ClubStatisticsModel,
            PoolStatisticsModel,
            CompetitionStatisticsModel,
            EntitySeasonStatisticsModel,
            EntityStatisticsModel,
        ):
            self.session.execute(delete(model))
        self.session.execute(delete(DataAnomalyModel).where(DataAnomalyModel.source == "statistics"))
        self.session.flush()
        stage_timings["clear_stats"] = round(time.perf_counter() - t_del, 3)
        if on_progress is not None:
            on_progress("clear_stats", 1, 1, f"{stage_timings['clear_stats']:.2f}s")

        match_ids = list(self.session.scalars(select(MatchModel.id)).all())
        t_ml = time.perf_counter()
        counts = self._compute_match_level(match_ids, on_progress=on_progress)
        stage_timings["match_level"] = round(time.perf_counter() - t_ml, 3)

        t_agg = time.perf_counter()
        agg_counts = self._recompute_aggregates(scopes=None, on_progress=on_progress, stage_timings=stage_timings)
        stage_timings["aggregates_total"] = round(time.perf_counter() - t_agg, 3)
        counts.update(agg_counts)

        self.session.flush()
        elapsed = time.perf_counter() - t0
        self._update_statistics_facet(mode="full", duration_s=elapsed, counts=counts, stage_timings=stage_timings)
        return StatisticsComputeReport(
            mode="full",
            duration_s=elapsed,
            matches_analyzed=counts.get("match_statistics", 0),
            total_rows_written=sum(counts.values()),
            counts=counts,
            stage_timings=stage_timings,
        )

    def recompute_incremental(
        self,
        match_ids: Sequence[int],
        *,
        on_progress: ProgressCallback | None = None,
    ) -> StatisticsComputeReport:
        """Recompute only ``match_ids`` at match level and refresh affected scope rollups."""
        t0 = time.perf_counter()
        stage_timings: dict[str, float] = {}
        target_ids = sorted(set(match_ids))
        if not target_ids:
            return StatisticsComputeReport(
                mode="incremental", duration_s=0.0, matches_analyzed=0, total_rows_written=0, counts={}
            )

        t_del = time.perf_counter()
        for chunk in _chunks(target_ids):
            self.session.execute(delete(MatchStatisticsModel).where(MatchStatisticsModel.match_id.in_(chunk)))
            self.session.execute(delete(TeamMatchStatisticsModel).where(TeamMatchStatisticsModel.match_id.in_(chunk)))
            self.session.execute(
                delete(PlayerMatchStatisticsModel).where(PlayerMatchStatisticsModel.match_id.in_(chunk))
            )
            self.session.execute(
                delete(DataAnomalyModel).where(
                    DataAnomalyModel.source == "statistics",
                    DataAnomalyModel.entity_type == "MATCH",
                    DataAnomalyModel.entity_id.in_(chunk),
                )
            )
        self.session.flush()
        stage_timings["clear_stats"] = round(time.perf_counter() - t_del, 3)

        t_ml = time.perf_counter()
        counts = self._compute_match_level(target_ids, on_progress=on_progress)
        stage_timings["match_level"] = round(time.perf_counter() - t_ml, 3)

        scopes = self._collect_dirty_scopes(target_ids)
        t_agg = time.perf_counter()
        agg_counts = self._recompute_aggregates(scopes=scopes, on_progress=on_progress, stage_timings=stage_timings)
        stage_timings["aggregates_total"] = round(time.perf_counter() - t_agg, 3)
        counts.update(agg_counts)

        self.session.flush()
        elapsed = time.perf_counter() - t0
        self._update_statistics_facet(
            mode="incremental", duration_s=elapsed, counts=counts, stage_timings=stage_timings
        )
        return StatisticsComputeReport(
            mode="incremental",
            duration_s=elapsed,
            matches_analyzed=counts.get("match_statistics", 0),
            total_rows_written=sum(counts.values()),
            counts=counts,
            stage_timings=stage_timings,
        )

    def _update_statistics_facet(
        self,
        *,
        mode: str,
        duration_s: float,
        counts: dict[str, int],
        stage_timings: dict[str, float] | None = None,
    ) -> None:
        """Persist fresh statistics facet telemetry and invalidate stale precomputed UI snapshots."""
        now_utc = datetime.now(UTC)
        total_playable = int(
            self.session.scalar(
                select(func.count(MatchModel.id)).where(MatchModel.status.not_in(list(_NON_PLAYED_STATUSES)))
            )
            or 0
        )
        covered_stats = int(self.session.scalar(select(func.count(MatchStatisticsModel.id))) or 0)
        cov = round(min(100.0, covered_stats / total_playable * 100.0), 2) if total_playable > 0 else None

        existing = self.session.scalar(
            select(DatabaseFacetStateModel).where(DatabaseFacetStateModel.facet == "statistics")
        )
        details: dict[str, Any] = {"mode": mode, "last_counts": dict(counts)}
        if stage_timings:
            details["stage_timings"] = dict(stage_timings)
        if existing is None:
            self.session.add(
                DatabaseFacetStateModel(
                    facet="statistics",
                    status="READY",
                    last_run_at=now_utc,
                    duration_s=round(duration_s, 3),
                    items_total=total_playable,
                    items_covered=covered_stats,
                    coverage_pct=cov,
                    version=STATISTICS_VERSION,
                    details=details,
                )
            )
        else:
            existing.status = "READY"
            existing.last_run_at = now_utc
            existing.duration_s = round(duration_s, 3)
            existing.items_total = total_playable
            existing.items_covered = covered_stats
            existing.coverage_pct = cov
            existing.version = STATISTICS_VERSION
            existing.details = details

        # Mark global_analytics as stale & clear cached UI snapshots so the UI stays consistent
        self.session.execute(delete(PrecomputedAnalyticsModel))
        ga_state = self.session.scalar(
            select(DatabaseFacetStateModel).where(DatabaseFacetStateModel.facet == "global_analytics")
        )
        if ga_state is not None:
            ga_state.status = "STALE"

    def _collect_dirty_scopes(self, match_ids: Sequence[int]) -> dict[str, set[int]]:
        scopes: dict[str, set[int]] = {
            "season_ids": set(),
            "entity_ids": set(),
            "competition_ids": set(),
            "pool_ids": set(),
            "team_season_ids": set(),
            "team_ids": set(),
            "club_ids": set(),
            "person_ids": set(),
        }
        for chunk in _chunks(list(match_ids)):
            for row in self.session.execute(
                select(
                    MatchModel.season_id,
                    MatchModel.organizer_id,
                    MatchModel.competition_id,
                    MatchModel.pool_id,
                    MatchModel.home_team_id,
                    MatchModel.away_team_id,
                ).where(MatchModel.id.in_(chunk))
            ):
                scopes["season_ids"].add(row.season_id)
                scopes["entity_ids"].add(row.organizer_id)
                scopes["competition_ids"].add(row.competition_id)
                scopes["pool_ids"].add(row.pool_id)
                if row.home_team_id is not None:
                    scopes["team_season_ids"].add(row.home_team_id)
                if row.away_team_id is not None:
                    scopes["team_season_ids"].add(row.away_team_id)

            for pid in self.session.scalars(
                select(MatchPlayerModel.person_id).where(MatchPlayerModel.match_id.in_(chunk))
            ):
                scopes["person_ids"].add(pid)
            for pid in self.session.scalars(
                select(MatchCoachModel.person_id).where(MatchCoachModel.match_id.in_(chunk))
            ):
                scopes["person_ids"].add(pid)
            for pid in self.session.scalars(
                select(MatchRefereeModel.person_id).where(MatchRefereeModel.match_id.in_(chunk))
            ):
                scopes["person_ids"].add(pid)

        if scopes["team_season_ids"]:
            for ts_chunk in chunked(scopes["team_season_ids"]):
                for row in self.session.execute(
                    select(TeamSeasonModel.team_id, TeamSeasonModel.club_id).where(TeamSeasonModel.id.in_(ts_chunk))
                ):
                    if row.team_id is not None:
                        scopes["team_ids"].add(row.team_id)
                    if row.club_id is not None:
                        scopes["club_ids"].add(row.club_id)
        return scopes

    def _compute_match_level(
        self,
        match_ids: Sequence[int],
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, int]:
        if not match_ids:
            return {"match_statistics": 0, "team_match_statistics": 0, "player_match_statistics": 0}

        total_matches = len(match_ids)
        processed_matches = 0
        if on_progress is not None:
            on_progress("match_level", 0, total_matches, f"0/{total_matches:,} matchs")

        now_utc = datetime.now(UTC)
        ms_count = 0
        tms_count = 0
        pms_count = 0
        anom_count = 0

        season_lookup = {
            row.id: (row.code, row.start_date, row.end_date)
            for row in self.session.execute(
                select(SeasonModel.id, SeasonModel.code, SeasonModel.start_date, SeasonModel.end_date)
            )
        }
        entity_code_lookup = {
            row.id: row.code_ffvb for row in self.session.execute(select(EntityModel.id, EntityModel.code_ffvb))
        }

        for id_chunk in _chunks(list(match_ids), 500):
            ms_rows: list[dict[str, Any]] = []
            tms_rows: list[dict[str, Any]] = []
            pms_rows: list[dict[str, Any]] = []
            anomaly_rows: list[dict[str, Any]] = []
            matches = list(
                self.session.execute(
                    select(
                        MatchModel.id,
                        MatchModel.code,
                        MatchModel.season_id,
                        MatchModel.organizer_id,
                        MatchModel.scheduled_date,
                        MatchModel.status,
                        MatchModel.has_fdme,
                        MatchModel.home_team_id,
                        MatchModel.away_team_id,
                        MatchModel.winner_team_id,
                        MatchModel.home_sets,
                        MatchModel.away_sets,
                        MatchModel.duration_minutes,
                    ).where(MatchModel.id.in_(id_chunk))
                )
            )
            if not matches:
                continue

            sets_by_match: dict[int, list[Any]] = defaultdict(list)
            set_ids: list[int] = []
            for srow in self.session.execute(
                select(
                    MatchSetModel.id,
                    MatchSetModel.match_id,
                    MatchSetModel.number,
                    MatchSetModel.home_score,
                    MatchSetModel.away_score,
                    MatchSetModel.first_serving_side,
                    MatchSetModel.duration_minutes,
                    MatchSetModel.court_switch_home_score,
                    MatchSetModel.court_switch_away_score,
                )
                .where(MatchSetModel.match_id.in_(id_chunk))
                .order_by(MatchSetModel.number)
            ):
                sets_by_match[srow.match_id].append(srow)
                set_ids.append(srow.id)

            set_teams_by_set: dict[tuple[int, Side], Any] = {}
            subs_by_set_side: dict[tuple[int, Side], list[SubstitutionInput]] = defaultdict(list)
            tos_by_set_side: dict[tuple[int, Side], list[TimeoutInput]] = defaultdict(list)

            for schunk in _chunks(set_ids, 500):
                for mst in self.session.execute(
                    select(
                        MatchSetTeamModel.match_set_id,
                        MatchSetTeamModel.side,
                        MatchSetTeamModel.first_server,
                        MatchSetTeamModel.had_initial_x,
                        MatchSetTeamModel.final_service_position,
                        MatchSetTeamModel.pos_1_player_id,
                        MatchSetTeamModel.pos_2_player_id,
                        MatchSetTeamModel.pos_3_player_id,
                        MatchSetTeamModel.pos_4_player_id,
                        MatchSetTeamModel.pos_5_player_id,
                        MatchSetTeamModel.pos_6_player_id,
                        MatchSetTeamModel.formation,
                        MatchSetTeamModel.services,
                    ).where(MatchSetTeamModel.match_set_id.in_(schunk))
                ):
                    set_teams_by_set[(mst.match_set_id, mst.side)] = mst

                for sub in self.session.execute(
                    select(
                        MatchSetSubstitutionModel.match_set_id,
                        MatchSetSubstitutionModel.side,
                        MatchSetSubstitutionModel.position,
                        MatchSetSubstitutionModel.player_in_id,
                        MatchSetSubstitutionModel.player_out_id,
                        MatchSetSubstitutionModel.player_in_jersey,
                        MatchSetSubstitutionModel.player_out_jersey,
                        MatchSetSubstitutionModel.team_score,
                        MatchSetSubstitutionModel.opponent_score,
                        MatchSetSubstitutionModel.is_closed,
                        MatchSetSubstitutionModel.order_index,
                    )
                    .where(MatchSetSubstitutionModel.match_set_id.in_(schunk))
                    .order_by(MatchSetSubstitutionModel.order_index)
                ):
                    subs_by_set_side[(sub.match_set_id, sub.side)].append(
                        SubstitutionInput(
                            side=sub.side,
                            position=sub.position,
                            player_in_jersey=str(sub.player_in_jersey) if sub.player_in_jersey is not None else None,
                            player_out_jersey=str(sub.player_out_jersey) if sub.player_out_jersey is not None else None,
                            player_in_id=sub.player_in_id,
                            player_out_id=sub.player_out_id,
                            team_score=sub.team_score,
                            opponent_score=sub.opponent_score,
                            is_closed=sub.is_closed,
                            order_index=sub.order_index,
                        )
                    )

                for to in self.session.execute(
                    select(
                        MatchSetTimeoutModel.match_set_id,
                        MatchSetTimeoutModel.side,
                        MatchSetTimeoutModel.team_score,
                        MatchSetTimeoutModel.opponent_score,
                        MatchSetTimeoutModel.order_index,
                    )
                    .where(MatchSetTimeoutModel.match_set_id.in_(schunk))
                    .order_by(MatchSetTimeoutModel.order_index)
                ):
                    tos_by_set_side[(to.match_set_id, to.side)].append(
                        TimeoutInput(
                            side=to.side,
                            team_score=to.team_score,
                            opponent_score=to.opponent_score,
                            order_index=to.order_index,
                        )
                    )

            players_by_match: dict[int, list[MatchPlayerInput]] = defaultdict(list)
            player_norms_by_match: dict[int, list[tuple[int, Side, str | None, str]]] = defaultdict(list)
            for mp in self.session.execute(
                select(
                    MatchPlayerModel.match_id,
                    MatchPlayerModel.team_season_id,
                    MatchPlayerModel.person_id,
                    MatchPlayerModel.side,
                    MatchPlayerModel.jersey,
                    MatchPlayerModel.is_captain,
                    MatchPlayerModel.is_libero,
                    PersonModel.normalized_name,
                )
                .join(PersonModel, MatchPlayerModel.person_id == PersonModel.id)
                .where(MatchPlayerModel.match_id.in_(id_chunk))
            ):
                players_by_match[mp.match_id].append(
                    MatchPlayerInput(
                        person_id=mp.person_id,
                        team_season_id=mp.team_season_id,
                        side=mp.side,
                        jersey=mp.jersey,
                        is_captain=mp.is_captain,
                        is_libero=mp.is_libero,
                    )
                )
                player_norms_by_match[mp.match_id].append(
                    (
                        mp.person_id,
                        mp.side,
                        str(mp.jersey) if mp.jersey is not None else None,
                        str(mp.normalized_name or ""),
                    )
                )

            pro_by_match: dict[int, MatchProDataModel] = {
                row.match_id: row
                for row in self.session.scalars(
                    select(MatchProDataModel).where(MatchProDataModel.match_id.in_(id_chunk))
                ).all()
            }

            sanctions_by_match: dict[int, list[SanctionInput]] = defaultdict(list)
            for sc in self.session.execute(
                select(
                    MatchSanctionModel.match_id,
                    MatchSanctionModel.side,
                    MatchSanctionModel.sanction_type,
                    MatchSanctionModel.player_jersey,
                    MatchSanctionModel.person_id,
                    MatchSanctionModel.team_score,
                    MatchSanctionModel.opponent_score,
                ).where(MatchSanctionModel.match_id.in_(id_chunk))
            ):
                sanctions_by_match[sc.match_id].append(
                    SanctionInput(
                        side=sc.side,
                        sanction_type=sc.sanction_type,
                        player_jersey=sc.player_jersey,
                        person_id=sc.person_id,
                        team_score=sc.team_score,
                        opponent_score=sc.opponent_score,
                    )
                )

            for m in matches:
                if m.status in _NON_PLAYED_STATUSES and not sets_by_match.get(m.id):
                    continue

                winner_side: Side | None = None
                if m.winner_team_id is not None:
                    if m.winner_team_id == m.home_team_id:
                        winner_side = Side.HOME
                    elif m.winner_team_id == m.away_team_id:
                        winner_side = Side.AWAY

                set_inputs: list[SetInput] = []
                for srow in sets_by_match.get(m.id, ()):
                    h_mst = set_teams_by_set.get((srow.id, Side.HOME))
                    a_mst = set_teams_by_set.get((srow.id, Side.AWAY))
                    set_inputs.append(
                        SetInput(
                            number=srow.number,
                            home_score=srow.home_score,
                            away_score=srow.away_score,
                            first_serving_side=srow.first_serving_side,
                            duration_minutes=srow.duration_minutes,
                            court_switch_home_score=srow.court_switch_home_score,
                            court_switch_away_score=srow.court_switch_away_score,
                            home=self._to_set_team_input(
                                Side.HOME,
                                h_mst,
                                subs_by_set_side.get((srow.id, Side.HOME), ()),
                                tos_by_set_side.get((srow.id, Side.HOME), ()),
                            ),
                            away=self._to_set_team_input(
                                Side.AWAY,
                                a_mst,
                                subs_by_set_side.get((srow.id, Side.AWAY), ()),
                                tos_by_set_side.get((srow.id, Side.AWAY), ()),
                            ),
                        )
                    )

                analysis: MatchAnalysis = analyze_match(
                    match_id=m.id,
                    code=m.code,
                    has_fdme=m.has_fdme,
                    home_team_season_id=m.home_team_id,
                    away_team_season_id=m.away_team_id,
                    winner_side=winner_side,
                    home_sets_override=m.home_sets,
                    away_sets_override=m.away_sets,
                    duration_minutes=m.duration_minutes,
                    sets=set_inputs,
                    players=players_by_match.get(m.id, ()),
                    sanctions=sanctions_by_match.get(m.id, ()),
                )

                pro_row = pro_by_match.get(m.id)
                match_pro_d: dict[str, Any] | None = None
                team_pro_d: dict[Side, dict[str, Any]] = {}
                player_pro_d: dict[tuple[Side, int], dict[str, Any]] = {}
                if pro_row is not None:
                    match_pro_d, team_pro_d, player_pro_d = _match_pro_player_metrics(
                        pro_row, player_norms_by_match.get(m.id, ())
                    )

                ms_metrics = analysis.to_metrics_dict(include_timeline=False)
                if match_pro_d is not None:
                    ms_metrics["pro"] = match_pro_d

                ms_rows.append(
                    {
                        "match_id": m.id,
                        "statistics_version": STATISTICS_VERSION,
                        "total_sets": analysis.total_sets,
                        "timeline_valid_sets": analysis.timeline_valid_sets,
                        "all_timelines_valid": analysis.all_timelines_valid,
                        "total_rallies": analysis.home_points + analysis.away_points,
                        "max_service_run": max(analysis.home_team.max_service_run, analysis.away_team.max_service_run),
                        "lead_changes": analysis.lead_changes,
                        "ties_count": analysis.ties_count,
                        "tiebreak_played": analysis.tiebreak_played,
                        "comeback_match": analysis.comeback_match,
                        "close_sets_count": analysis.close_sets_count,
                        "metrics": ms_metrics,
                        "computed_at": now_utc,
                    }
                )

                sea_info = season_lookup.get(m.season_id)
                sea_code = sea_info[0] if sea_info else None
                org_code = entity_code_lookup.get(m.organizer_id)
                if sea_info and m.scheduled_date is not None:
                    _, s_start, s_end = sea_info
                    if m.scheduled_date < s_start or m.scheduled_date > s_end:
                        anomaly_rows.append(
                            {
                                "entity_type": "MATCH",
                                "entity_id": m.id,
                                "match_code": m.code,
                                "season_code": sea_code,
                                "organizer_code": org_code,
                                "category": "DATE_OUTSIDE_SEASON",
                                "severity": "WARNING",
                                "status": "DETECTED",
                                "field_name": "scheduled_date",
                                "original_value": m.scheduled_date.isoformat(),
                                "corrected_value": None,
                                "description": (
                                    f"Date du match ({m.scheduled_date.isoformat()}) hors de la saison "
                                    f"{sea_code} ({s_start.isoformat()}..{s_end.isoformat()})."
                                ),
                                "source": "statistics",
                                "detected_at": now_utc,
                            }
                        )
                for an_item in analysis.anomalies:
                    anomaly_rows.append(
                        {
                            "entity_type": "MATCH",
                            "entity_id": m.id,
                            "match_code": m.code,
                            "season_code": sea_code,
                            "organizer_code": org_code,
                            "category": an_item.category,
                            "severity": an_item.severity,
                            "status": an_item.status,
                            "field_name": an_item.field_name,
                            "original_value": an_item.original_value,
                            "corrected_value": an_item.corrected_value,
                            "description": an_item.description,
                            "source": "statistics",
                            "detected_at": now_utc,
                        }
                    )

                for tm in (analysis.home_team, analysis.away_team):
                    tm_metrics = tm.to_metrics_dict()
                    if tm.side in team_pro_d:
                        tm_metrics["pro"] = team_pro_d[tm.side]
                    tms_rows.append(
                        {
                            "match_id": m.id,
                            "team_season_id": tm.team_season_id,
                            "side": tm.side,
                            "won": tm.won,
                            "sets_won": tm.sets_won,
                            "sets_lost": tm.sets_lost,
                            "points_for": tm.points_for,
                            "points_against": tm.points_against,
                            "service_turns": tm.service_turns,
                            "serves_attempted": tm.serves_attempted,
                            "break_points": tm.break_points,
                            "sideouts_earned": tm.sideouts_earned,
                            "immediate_sideouts": tm.immediate_sideouts,
                            "opponent_service_turns": tm.opponent_service_turns,
                            "opponent_serves_attempted": tm.opponent_serves_attempted,
                            "max_service_run": tm.max_service_run,
                            "timeouts_called": tm.timeouts_called,
                            "timeouts_effective": tm.timeouts_effective,
                            "substitutions_made": tm.substitutions_made,
                            "sanctions_count": tm.sanctions_count,
                            "metrics": tm_metrics,
                            "statistics_version": STATISTICS_VERSION,
                            "computed_at": now_utc,
                        }
                    )

                for pm in analysis.players:
                    if pm.team_season_id is None:
                        continue
                    pm_metrics = pm.to_metrics_dict()
                    p_pro = player_pro_d.get((pm.side, pm.person_id))
                    if p_pro is not None:
                        pm_metrics["pro"] = p_pro
                    pms_rows.append(
                        {
                            "match_id": m.id,
                            "team_season_id": pm.team_season_id,
                            "person_id": pm.person_id,
                            "sets_started": pm.sets_started,
                            "sets_subbed_in": pm.sets_subbed_in,
                            "sets_played": pm.sets_played,
                            "service_turns": pm.service_turns,
                            "points_won_serving": pm.points_won_serving,
                            "max_service_run": pm.max_service_run,
                            "sanctions_count": pm.sanctions_count,
                            "metrics": pm_metrics,
                        }
                    )

            for model, rows in (
                (MatchStatisticsModel, ms_rows),
                (TeamMatchStatisticsModel, tms_rows),
                (PlayerMatchStatisticsModel, pms_rows),
                (DataAnomalyModel, anomaly_rows),
            ):
                if rows:
                    _safe_insert(self.session, model, rows, max_rows=1000)
            ms_count += len(ms_rows)
            tms_count += len(tms_rows)
            pms_count += len(pms_rows)
            anom_count += len(anomaly_rows)
            processed_matches += len(id_chunk)
            if on_progress is not None:
                on_progress("match_level", processed_matches, total_matches, f"{ms_count:,} analysés")

        return {
            "match_statistics": ms_count,
            "team_match_statistics": tms_count,
            "player_match_statistics": pms_count,
            "data_anomalies": anom_count,
        }

    @staticmethod
    def _to_set_team_input(
        side: Side,
        mst: Any | None,
        subs: Sequence[SubstitutionInput],
        tos: Sequence[TimeoutInput],
    ) -> SetTeamInput:
        if mst is None:
            return SetTeamInput(side=side, substitutions=subs, timeouts=tos)
        raw_form = cast(dict[str, str], mst.formation or {})
        form_int: dict[int, str] = {int(k): str(v) for k, v in raw_form.items() if str(k).isdigit()}
        raw_srv = cast(dict[str, list[int]], mst.services or {})
        srv_int: dict[int, list[int]] = {int(k): [int(x) for x in v] for k, v in raw_srv.items() if str(k).isdigit()}
        pids = {
            1: mst.pos_1_player_id,
            2: mst.pos_2_player_id,
            3: mst.pos_3_player_id,
            4: mst.pos_4_player_id,
            5: mst.pos_5_player_id,
            6: mst.pos_6_player_id,
        }
        return SetTeamInput(
            side=side,
            formation=form_int,
            player_ids=pids,
            services=srv_int,
            first_server=mst.first_server,
            had_initial_x=mst.had_initial_x,
            final_service_position=mst.final_service_position,
            substitutions=subs,
            timeouts=tos,
        )

    def _recompute_aggregates(
        self,
        *,
        scopes: dict[str, set[int]] | None,
        on_progress: ProgressCallback | None = None,
        stage_timings: dict[str, float] | None = None,
    ) -> dict[str, int]:
        """Compute all season/career/pool/competition/entity rollups from match-level facts."""
        now_utc = datetime.now(UTC)
        or_ = None
        if scopes is not None:
            from sqlalchemy import or_ as sa_or

            or_ = sa_or

        _agg_t0 = time.perf_counter()

        def _mark_agg(step_idx: int, name: str, timing_key: str | None = None) -> None:
            nonlocal _agg_t0
            now_t = time.perf_counter()
            if timing_key is not None and stage_timings is not None:
                stage_timings[f"agg.{timing_key}"] = round(now_t - _agg_t0, 3)
            _agg_t0 = now_t
            if on_progress is not None:
                on_progress("aggregates", step_idx, 9, name)

        _mark_agg(0, "chargement métadonnées")

        # Lookup maps (lightweight Core tuples)
        ts_meta: dict[int, tuple[int, int, int, int | None, int | None]] = {}
        for row in self.session.execute(
            select(
                TeamSeasonModel.id,
                TeamSeasonModel.season_id,
                TeamSeasonModel.competition_id,
                TeamSeasonModel.pool_id,
                TeamSeasonModel.club_id,
                TeamSeasonModel.team_id,
            )
        ):
            ts_meta[row.id] = (row.season_id, row.competition_id, row.pool_id, row.club_id, row.team_id)

        season_info_map: dict[int, tuple[str, int]] = {
            row.id: (row.code, row.start_year)
            for row in self.session.execute(
                select(SeasonModel.id, SeasonModel.code, SeasonModel.start_date, SeasonModel.start_year)
            )
        }

        comp_meta: dict[int, tuple[int, int]] = {}
        comp_name_map: dict[int, str] = {}
        for row in self.session.execute(
            select(
                CompetitionModel.id,
                CompetitionModel.season_id,
                CompetitionModel.organizer_id,
                CompetitionModel.name,
            )
        ):
            comp_meta[row.id] = (row.season_id, row.organizer_id)
            comp_name_map[row.id] = row.name

        pool_meta: dict[int, tuple[int, int, int]] = {}
        pool_youth_cutoff: dict[int, tuple[int, str]] = {}
        veteran_pool_ids: set[int] = set()
        for row in self.session.execute(
            select(
                PoolModel.id,
                PoolModel.season_id,
                PoolModel.organizer_id,
                PoolModel.competition_id,
                PoolModel.category,
                PoolModel.code,
                PoolModel.name,
                PoolModel.division,
            )
        ):
            pool_meta[row.id] = (row.season_id, row.organizer_id, row.competition_id)
            if row.category == Category.VETERAN:
                veteran_pool_ids.add(row.id)
            else:
                cutoff = infer_youth_max_age_cutoff(
                    row.category,
                    row.code,
                    row.name,
                    comp_name_map.get(row.competition_id, ""),
                    row.division,
                )
                if cutoff is not None:
                    pool_youth_cutoff[row.id] = (cutoff, row.category.value)

        target_ts_ids = scopes["team_season_ids"] if scopes else None
        target_team_ids = scopes["team_ids"] if scopes else None
        target_person_ids = scopes["person_ids"] if scopes else None
        target_club_ids = scopes["club_ids"] if scopes else None
        target_pool_ids = scopes["pool_ids"] if scopes else None
        target_comp_ids = scopes["competition_ids"] if scopes else None
        target_entity_ids = scopes["entity_ids"] if scopes else None

        relevant_match_ids: set[int] | None = None
        all_needed_match_ids: set[int] | None = None
        all_scope_ts_ids: set[int] = set()

        if scopes is not None:
            all_scope_ts_ids = set(target_ts_ids or ())
            for ts_id, (_sid, _cid_comp, pid_pool, club_id, team_id) in ts_meta.items():
                if (
                    (target_team_ids and team_id in target_team_ids)
                    or (target_club_ids and club_id in target_club_ids)
                    or (target_pool_ids and pid_pool in target_pool_ids)
                ):
                    all_scope_ts_ids.add(ts_id)

            relevant_match_ids = set()
            if target_pool_ids:
                for ch in chunked(target_pool_ids):
                    relevant_match_ids.update(
                        self.session.scalars(select(MatchModel.id).where(MatchModel.pool_id.in_(ch)))
                    )
            if all_scope_ts_ids:
                assert or_ is not None
                for ch in chunked(all_scope_ts_ids):
                    relevant_match_ids.update(
                        self.session.scalars(
                            select(MatchModel.id).where(
                                or_(MatchModel.home_team_id.in_(ch), MatchModel.away_team_id.in_(ch))
                            )
                        )
                    )
            all_needed_match_ids = set(relevant_match_ids)

        # Collect coach & referee match roles (scoped when incremental, streaming when full)
        coach_match_roles: dict[tuple[int, int, int], tuple[Side, list[str]]] = {}
        club_season_coaches: dict[tuple[int, int], set[int]] = defaultdict(set)

        def _record_coach_row(row: Any) -> None:
            tmeta = ts_meta.get(row.team_season_id)
            if tmeta and tmeta[3] is not None:
                club_season_coaches[(tmeta[0], tmeta[3])].add(row.person_id)
            if target_person_ids is not None and row.person_id not in target_person_ids:
                return
            key = (row.match_id, row.team_season_id, row.person_id)
            if key not in coach_match_roles:
                coach_match_roles[key] = (row.side, [row.role.value])
            else:
                coach_match_roles[key][1].append(row.role.value)
            if all_needed_match_ids is not None:
                all_needed_match_ids.add(row.match_id)

        coach_stmt = select(
            MatchCoachModel.match_id,
            MatchCoachModel.team_season_id,
            MatchCoachModel.person_id,
            MatchCoachModel.side,
            MatchCoachModel.role,
        )
        if scopes is None:
            for row in self.session.execute(coach_stmt).yield_per(10000):
                _record_coach_row(row)
        else:
            seen_coach_keys: set[tuple[int, int, int, str]] = set()
            for col, ids in (
                (MatchCoachModel.person_id, target_person_ids or ()),
                (MatchCoachModel.team_season_id, all_scope_ts_ids),
            ):
                for ch in chunked(ids):
                    for row in self.session.execute(coach_stmt.where(col.in_(ch))):
                        ck = (row.match_id, row.team_season_id, row.person_id, row.role.value)
                        if ck not in seen_coach_keys:
                            seen_coach_keys.add(ck)
                            _record_coach_row(row)

        ref_match_roles: dict[tuple[int, int], list[RoleReferee]] = defaultdict(list)
        ref_stmt = select(MatchRefereeModel.match_id, MatchRefereeModel.person_id, MatchRefereeModel.role)
        if scopes is None:
            for row in self.session.execute(ref_stmt).yield_per(10000):
                ref_match_roles[(row.match_id, row.person_id)].append(row.role)
        elif target_person_ids:
            for ch in chunked(target_person_ids):
                for row in self.session.execute(ref_stmt.where(MatchRefereeModel.person_id.in_(ch))):
                    ref_match_roles[(row.match_id, row.person_id)].append(row.role)
                    assert all_needed_match_ids is not None
                    all_needed_match_ids.add(row.match_id)

        if all_needed_match_ids is not None and target_person_ids:
            for ch in chunked(target_person_ids):
                for mid in self.session.scalars(
                    select(PlayerMatchStatisticsModel.match_id).where(PlayerMatchStatisticsModel.person_id.in_(ch))
                ):
                    all_needed_match_ids.add(mid)

        match_meta: dict[int, Any] = {}
        match_select = select(
            MatchModel.id,
            MatchModel.season_id,
            MatchModel.organizer_id,
            MatchModel.competition_id,
            MatchModel.pool_id,
            MatchModel.home_team_id,
            MatchModel.away_team_id,
            MatchModel.winner_team_id,
            MatchModel.status,
            MatchModel.home_sets,
            MatchModel.away_sets,
            MatchModel.home_total_points,
            MatchModel.away_total_points,
            MatchModel.is_forfeit,
            MatchModel.has_fdme,
            MatchModel.duration_minutes,
            MatchModel.scheduled_date,
        )
        if all_needed_match_ids is None:
            for row in self.session.execute(match_select).yield_per(10000):
                match_meta[row.id] = row
        else:
            for ch in chunked(all_needed_match_ids):
                for row in self.session.execute(match_select.where(MatchModel.id.in_(ch))):
                    match_meta[row.id] = row

        match_stats_map: dict[int, Any] = {}
        ms_select = select(
            MatchStatisticsModel.match_id,
            MatchStatisticsModel.all_timelines_valid,
            MatchStatisticsModel.max_service_run,
            MatchStatisticsModel.tiebreak_played,
            MatchStatisticsModel.comeback_match,
            MatchStatisticsModel.close_sets_count,
            MatchStatisticsModel.total_sets,
        )
        if all_needed_match_ids is None:
            for row in self.session.execute(ms_select).yield_per(10000):
                match_stats_map[row.match_id] = row
        else:
            for ch in chunked(all_needed_match_ids):
                for row in self.session.execute(ms_select.where(MatchStatisticsModel.match_id.in_(ch))):
                    match_stats_map[row.match_id] = row

        counts: dict[str, int] = {}

        # ── 1. TeamSeasonStatistics & TeamStatistics ─────────────────────────
        if target_ts_ids:
            delete_in_chunks(
                self.session, TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id, target_ts_ids
            )
        if target_team_ids:
            delete_in_chunks(self.session, TeamStatisticsModel, TeamStatisticsModel.team_id, target_team_ids)

        ts_acc: dict[tuple[int, int], dict[str, Any]] = defaultdict(
            lambda: {
                "matches_played": 0,
                "wins": 0,
                "losses": 0,
                "forfeits": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "points_for": 0,
                "points_against": 0,
                "ranking_points": 0,
                "home_wins": 0,
                "home_losses": 0,
                "away_wins": 0,
                "away_losses": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "comeback_sets": 0,
                "comeback_matches": 0,
                "score_dist": defaultdict(int),
                "service_turns": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "sideouts_earned": 0,
                "immediate_sideouts": 0,
                "opp_service_turns": 0,
                "opp_serves_attempted": 0,
                "max_service_run": 0,
                "max_bp_run": 0,
                "runs_3_plus": 0,
                "runs_5_plus": 0,
                "bp_runs_3_plus": 0,
                "bp_runs_5_plus": 0,
                "single_serve_turns": 0,
                "zero_point_turns": 0,
                "srv_dist": {},
                "bp_dist": {},
                "timeouts_called": 0,
                "timeouts_effective": 0,
                "timeout_rating_sum": 0.0,
                "timeout_rating_count": 0,
                "substitutions_made": 0,
                "substitutions_closed": 0,
                "sanctions_count": 0,
                "set_points_for": 0,
                "set_points_converted": 0,
                "set_points_faced": 0,
                "set_points_saved": 0,
                "match_points_for": 0,
                "match_points_converted": 0,
                "match_points_faced": 0,
                "match_points_saved": 0,
                "serves_under_mp_pressure": 0,
                "serves_under_mp_saved": 0,
                "serves_for_mp": 0,
                "serves_for_mp_converted": 0,
                "money_time_serves": 0,
                "money_time_bp": 0,
                "money_time_receptions": 0,
                "money_time_sideouts": 0,
                "sets_played_serving_first": 0,
                "sets_won_serving_first": 0,
                "sets_played_receiving_first": 0,
                "sets_won_receiving_first": 0,
                "duration_sum": 0,
                "duration_cnt": 0,
                "rot_acc": {},
                "pro_acc": _make_pro_acc(),
                "results_seq": [],
            }
        )

        def _make_org_bucket() -> dict[str, Any]:
            return {
                "matches_total": 0,
                "matches_played": 0,
                "fdme_count": 0,
                "tiebreaks": 0,
                "forfeits": 0,
                "home_wins": 0,
                "decided": 0,
                "total_points": 0,
                "total_sets": 0,
                "close_sets": 0,
                "duration_sum": 0,
                "duration_cnt": 0,
                "service_turns": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "immediate_sideouts": 0,
                "opp_service_turns": 0,
                "max_service_run": 0,
                "max_bp_run": 0,
                "set_points_faced": 0,
                "set_points_saved": 0,
                "match_points_faced": 0,
                "match_points_saved": 0,
                "valid_flow_matches": 0,
                "score_dist": defaultdict(int),
                "players": set(),
            }

        pool_acc: dict[int, dict[str, Any]] = defaultdict(_make_org_bucket)
        comp_acc: dict[int, dict[str, Any]] = defaultdict(_make_org_bucket)
        ent_season_acc: dict[tuple[int, int], dict[str, Any]] = defaultdict(_make_org_bucket)
        ent_all_acc: dict[int, dict[str, Any]] = defaultdict(_make_org_bucket)

        for mid, m in match_meta.items():
            ms_row = match_stats_map.get(mid)
            is_played = m.status not in _NON_PLAYED_STATUSES
            # Only feed org buckets for matches in relevant scope (or all when full)
            in_org_scope = relevant_match_ids is None or mid in relevant_match_ids
            if in_org_scope:
                for b in (
                    pool_acc[m.pool_id],
                    comp_acc[m.competition_id],
                    ent_season_acc[(m.organizer_id, m.season_id)],
                    ent_all_acc[m.organizer_id],
                ):
                    b["matches_total"] += 1
                    if m.has_fdme:
                        b["fdme_count"] += 1
                    if is_played:
                        b["matches_played"] += 1
                        if m.is_forfeit:
                            b["forfeits"] += 1
                        hs = m.home_sets or 0
                        as_ = m.away_sets or 0
                        if hs + as_ > 0:
                            w_s, l_s = (hs, as_) if hs >= as_ else (as_, hs)
                            b["score_dist"][f"{w_s}-{l_s}"] += 1
                        b["total_sets"] += hs + as_
                        b["total_points"] += (m.home_total_points or 0) + (m.away_total_points or 0)
                        if m.winner_team_id is not None:
                            b["decided"] += 1
                            if m.winner_team_id == m.home_team_id:
                                b["home_wins"] += 1
                        if m.duration_minutes is not None and 0 < m.duration_minutes <= 300:
                            b["duration_sum"] += m.duration_minutes
                            b["duration_cnt"] += 1
                        if ms_row is not None:
                            if ms_row.tiebreak_played:
                                b["tiebreaks"] += 1
                            if ms_row.all_timelines_valid:
                                b["valid_flow_matches"] += 1
                            b["close_sets"] += ms_row.close_sets_count
                            b["max_service_run"] = max(b["max_service_run"], ms_row.max_service_run)

            if not is_played:
                continue

            for side, ts_id, sw, sl, pf, pa in (
                (
                    Side.HOME,
                    m.home_team_id,
                    m.home_sets or 0,
                    m.away_sets or 0,
                    m.home_total_points or 0,
                    m.away_total_points or 0,
                ),
                (
                    Side.AWAY,
                    m.away_team_id,
                    m.away_sets or 0,
                    m.home_sets or 0,
                    m.away_total_points or 0,
                    m.home_total_points or 0,
                ),
            ):
                if ts_id is None:
                    continue
                if scopes is not None and ts_id not in all_scope_ts_ids:
                    continue
                st = ts_acc[(m.season_id, ts_id)]
                won = (m.winner_team_id == ts_id) if m.winner_team_id is not None else None
                st["matches_played"] += 1
                if won is True:
                    st["wins"] += 1
                    if side == Side.HOME:
                        st["home_wins"] += 1
                    else:
                        st["away_wins"] += 1
                    st["results_seq"].append((m.scheduled_date, mid, True))
                elif won is False or m.status == MatchStatus.DOUBLE_FORFEIT:
                    st["losses"] += 1
                    if side == Side.HOME:
                        st["home_losses"] += 1
                    else:
                        st["away_losses"] += 1
                    st["results_seq"].append((m.scheduled_date, mid, False))
                if m.is_forfeit and won is not True:
                    st["forfeits"] += 1

                st["sets_won"] += sw
                st["sets_lost"] += sl
                st["points_for"] += pf
                st["points_against"] += pa
                st["ranking_points"] += _ffvb_ranking_points(sw, sl, won=won, is_forfeit=m.is_forfeit)
                if sw + sl > 0:
                    st["score_dist"][f"{sw}-{sl}"] += 1
                if m.duration_minutes is not None and 0 < m.duration_minutes <= 300:
                    st["duration_sum"] += m.duration_minutes
                    st["duration_cnt"] += 1
                if ms_row is not None:
                    if ms_row.tiebreak_played:
                        st["tiebreaks_played"] += 1
                        if won is True:
                            st["tiebreaks_won"] += 1
                    if ms_row.comeback_match and won is True:
                        st["comeback_matches"] += 1

        # Stream TeamMatchStatisticsModel once (no ORM objects held in memory)
        needed_coach_sides: set[tuple[int, Side]] = {
            (mid, side) for (mid, _ts, _pid), (side, _r) in coach_match_roles.items()
        }
        coach_tms_by_match_side: dict[tuple[int, Side], tuple[int, ...]] = {}
        tms_select = select(
            TeamMatchStatisticsModel.match_id,
            TeamMatchStatisticsModel.side,
            TeamMatchStatisticsModel.service_turns,
            TeamMatchStatisticsModel.serves_attempted,
            TeamMatchStatisticsModel.break_points,
            TeamMatchStatisticsModel.sideouts_earned,
            TeamMatchStatisticsModel.immediate_sideouts,
            TeamMatchStatisticsModel.opponent_service_turns,
            TeamMatchStatisticsModel.opponent_serves_attempted,
            TeamMatchStatisticsModel.max_service_run,
            TeamMatchStatisticsModel.timeouts_called,
            TeamMatchStatisticsModel.timeouts_effective,
            TeamMatchStatisticsModel.substitutions_made,
            TeamMatchStatisticsModel.sanctions_count,
            TeamMatchStatisticsModel.metrics,
        )

        def _process_tms_row(tms: Any) -> None:
            m = match_meta.get(tms.match_id)
            if m is None or m.status in _NON_PLAYED_STATUSES:
                return
            t_metrics = cast(dict[str, Any], tms.metrics or {})
            ts_id = m.home_team_id if tms.side == Side.HOME else m.away_team_id
            if ts_id is not None and (scopes is None or ts_id in all_scope_ts_ids):
                st = ts_acc[(m.season_id, ts_id)]
                st["service_turns"] += tms.service_turns
                st["serves_attempted"] += tms.serves_attempted
                st["break_points"] += tms.break_points
                st["sideouts_earned"] += tms.sideouts_earned
                st["immediate_sideouts"] += tms.immediate_sideouts
                st["opp_service_turns"] += tms.opponent_service_turns
                st["opp_serves_attempted"] += tms.opponent_serves_attempted
                st["max_service_run"] = max(st["max_service_run"], tms.max_service_run)
                st["timeouts_called"] += tms.timeouts_called
                st["timeouts_effective"] += tms.timeouts_effective
                st["timeout_rating_sum"] += float(t_metrics.get("timeout_rating_sum", 0.0) or 0.0)
                st["timeout_rating_count"] += int(t_metrics.get("timeout_rating_count", 0) or 0)
                st["substitutions_made"] += tms.substitutions_made
                st["sanctions_count"] += tms.sanctions_count
                st["max_bp_run"] = max(st["max_bp_run"], int(t_metrics.get("max_bp_run", 0)))
                st["runs_3_plus"] += int(t_metrics.get("runs_3_plus", 0))
                st["runs_5_plus"] += int(t_metrics.get("runs_5_plus", 0))
                st["bp_runs_3_plus"] += int(t_metrics.get("bp_runs_3_plus", 0))
                st["bp_runs_5_plus"] += int(t_metrics.get("bp_runs_5_plus", 0))
                st["single_serve_turns"] += int(t_metrics.get("single_serve_turns", 0))
                st["zero_point_turns"] += int(t_metrics.get("zero_point_turns", 0))
                st["substitutions_closed"] += int(t_metrics.get("substitutions_closed", 0))
                st["comeback_sets"] += int(t_metrics.get("comeback_sets", 0))
                for ck in (
                    "set_points_for",
                    "set_points_converted",
                    "set_points_faced",
                    "set_points_saved",
                    "match_points_for",
                    "match_points_converted",
                    "match_points_faced",
                    "match_points_saved",
                    "serves_under_mp_pressure",
                    "serves_under_mp_saved",
                    "serves_for_mp",
                    "serves_for_mp_converted",
                    "money_time_serves",
                    "money_time_bp",
                    "money_time_receptions",
                    "money_time_sideouts",
                    "sets_played_serving_first",
                    "sets_won_serving_first",
                    "sets_played_receiving_first",
                    "sets_won_receiving_first",
                ):
                    st[ck] += int(t_metrics.get(ck, 0))
                _accumulate_int_dist(st["srv_dist"], t_metrics.get("service_run_distribution"))
                _accumulate_int_dist(st["bp_dist"], t_metrics.get("bp_run_distribution"))
                _accumulate_rotation_dict(st["rot_acc"], t_metrics.get("rotation_stats"))
                _accumulate_pro_metrics(
                    st["pro_acc"],
                    t_metrics.get("pro"),
                    sets_count=(m.home_sets or 0) + (m.away_sets or 0),
                )

            if relevant_match_ids is None or tms.match_id in relevant_match_ids:
                max_bp = int(t_metrics.get("max_bp_run", 0))
                sp_f = int(t_metrics.get("set_points_faced", 0))
                sp_s = int(t_metrics.get("set_points_saved", 0))
                mp_f = int(t_metrics.get("match_points_faced", 0))
                mp_s = int(t_metrics.get("match_points_saved", 0))
                for b in (
                    pool_acc[m.pool_id],
                    comp_acc[m.competition_id],
                    ent_season_acc[(m.organizer_id, m.season_id)],
                    ent_all_acc[m.organizer_id],
                ):
                    b["service_turns"] += tms.service_turns
                    b["serves_attempted"] += tms.serves_attempted
                    b["break_points"] += tms.break_points
                    b["immediate_sideouts"] += tms.immediate_sideouts
                    b["opp_service_turns"] += tms.opponent_service_turns
                    b["max_bp_run"] = max(b["max_bp_run"], max_bp)
                    b["set_points_faced"] += sp_f
                    b["set_points_saved"] += sp_s
                    b["match_points_faced"] += mp_f
                    b["match_points_saved"] += mp_s

            if (tms.match_id, tms.side) in needed_coach_sides:
                coach_tms_by_match_side[(tms.match_id, tms.side)] = (
                    tms.timeouts_called,
                    tms.timeouts_effective,
                    tms.substitutions_made,
                    tms.sanctions_count,
                    int(t_metrics.get("substitutions_closed", 0)),
                    int(t_metrics.get("set_points_faced", 0)),
                    int(t_metrics.get("set_points_saved", 0)),
                    int(t_metrics.get("match_points_faced", 0)),
                    int(t_metrics.get("match_points_saved", 0)),
                    int(t_metrics.get("match_points_for", 0)),
                    int(t_metrics.get("match_points_converted", 0)),
                    float(t_metrics.get("timeout_rating_sum", 0.0) or 0.0),
                    int(t_metrics.get("timeout_rating_count", 0) or 0),
                )

        _mark_agg(1, "lecture stats équipes", "metadata")

        if all_needed_match_ids is None:
            for tms_row in self.session.execute(tms_select).yield_per(5000):
                _process_tms_row(tms_row)
        else:
            for ch in chunked(all_needed_match_ids):
                for tms_row in self.session.execute(tms_select.where(TeamMatchStatisticsModel.match_id.in_(ch))):
                    _process_tms_row(tms_row)

        _mark_agg(2, "lecture stats joueurs", "stream_tms")

        # Stream PlayerMatchStatisticsModel once into ts_players_*, pss_acc, pcs_acc, and org player sets
        if target_person_ids:
            delete_in_chunks(
                self.session, PlayerSeasonStatisticsModel, PlayerSeasonStatisticsModel.person_id, target_person_ids
            )
            delete_in_chunks(
                self.session, PlayerCareerStatisticsModel, PlayerCareerStatisticsModel.person_id, target_person_ids
            )

        def _make_player_bucket(*, is_career: bool) -> dict[str, Any]:
            base: dict[str, Any] = {
                "matches_listed": 0,
                "matches_played": 0,
                "matches_lineup_known": 0,
                "matches_dnp": 0,
                "matches_full_starter": 0,
                "matches_ever_present": 0,
                "matches_sub_only": 0,
                "sets_started": 0,
                "sets_subbed_in": 0,
                "sets_subbed_out": 0,
                "sets_played": 0,
                "sets_completed": 0,
                "wins": 0,
                "losses": 0,
                "sets_won_when_started": 0,
                "sets_lost_when_started": 0,
                "point_diff_when_started": 0,
                "rallies_played": 0,
                "match_rallies_known": 0,
                "presence_pct_sum": 0.0,
                "presence_pct_cnt": 0,
                "court_time_minutes": 0.0,
                "known_duration_minutes": 0.0,
                "duration_matches_cnt": 0,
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
                "srv_dist": {},
                "bp_dist": {},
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
                "captain_matches": 0,
                "libero_matches": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "five_set_matches": 0,
                "sanctions_count": 0,
                "rot_acc": {},
                "pro_acc": _make_pro_acc(),
            }
            if is_career:
                base["seasons"] = set()
                base["teams"] = set()
                base["clubs"] = set()
                base["has_veteran"] = False
                base["youth_min_birth_year"] = None
                base["youth_source_cat"] = None
                base["youth_source_season"] = None
                base["youth_source_cutoff"] = None
                base["youth_source_matches"] = 0
            return base

        coach_match_person_set: set[tuple[int, int]] = {
            (mid, pid) for (mid, _ts, pid) in coach_match_roles
        }

        ts_players_listed: dict[int, set[int]] = defaultdict(set)
        ts_players_used: dict[int, set[int]] = defaultdict(set)
        pss_acc: dict[tuple[int, int, int], dict[str, Any]] = defaultdict(lambda: _make_player_bucket(is_career=False))
        pcs_acc: dict[int, dict[str, Any]] = defaultdict(lambda: _make_player_bucket(is_career=True))

        pms_select = select(
            PlayerMatchStatisticsModel.id,
            PlayerMatchStatisticsModel.match_id,
            PlayerMatchStatisticsModel.team_season_id,
            PlayerMatchStatisticsModel.person_id,
            PlayerMatchStatisticsModel.sets_started,
            PlayerMatchStatisticsModel.sets_subbed_in,
            PlayerMatchStatisticsModel.sets_played,
            PlayerMatchStatisticsModel.service_turns,
            PlayerMatchStatisticsModel.points_won_serving,
            PlayerMatchStatisticsModel.max_service_run,
            PlayerMatchStatisticsModel.sanctions_count,
            PlayerMatchStatisticsModel.metrics,
        )

        def _process_pms_row(pms: Any) -> None:
            if scopes is None or pms.team_season_id in all_scope_ts_ids:
                ts_players_listed[pms.team_season_id].add(pms.person_id)
                if pms.sets_played > 0:
                    ts_players_used[pms.team_season_id].add(pms.person_id)

            m = match_meta.get(pms.match_id)
            if m is None:
                return

            if relevant_match_ids is None or pms.match_id in relevant_match_ids:
                for b in (
                    pool_acc[m.pool_id],
                    comp_acc[m.competition_id],
                    ent_season_acc[(m.organizer_id, m.season_id)],
                    ent_all_acc[m.organizer_id],
                ):
                    b["players"].add(pms.person_id)

            if target_person_ids is not None and pms.person_id not in target_person_ids:
                return

            sid = m.season_id
            ts_id = pms.team_season_id
            pid = pms.person_id
            pm_metrics = cast(dict[str, Any], pms.metrics or {})
            won_m = pm_metrics.get("won_match")
            lineup_known = bool(pm_metrics.get("lineup_known")) and not bool(pm_metrics.get("is_libero"))
            ms_row_p = match_stats_map.get(pms.match_id)
            is_tb_played = bool(pms.sets_played > 0 and ms_row_p is not None and ms_row_p.tiebreak_played)
            is_five_set = bool(pms.sets_played > 0 and ms_row_p is not None and ms_row_p.total_sets == 5)

            for target in (pss_acc[(sid, ts_id, pid)], pcs_acc[pid]):
                target["matches_listed"] += 1
                if pms.sets_played > 0:
                    target["matches_played"] += 1
                if is_tb_played:
                    target["tiebreaks_played"] += 1
                    if won_m is True:
                        target["tiebreaks_won"] += 1
                if is_five_set:
                    target["five_set_matches"] += 1
                target["sets_started"] += pms.sets_started
                target["sets_subbed_in"] += pms.sets_subbed_in
                target["sets_subbed_out"] += int(pm_metrics.get("sets_subbed_out", 0))
                target["sets_played"] += pms.sets_played
                target["sets_completed"] += int(pm_metrics.get("sets_completed", 0))
                if won_m is True:
                    target["wins"] += 1
                elif won_m is False:
                    target["losses"] += 1
                target["sets_won_when_started"] += int(pm_metrics.get("sets_won_when_started", 0))
                target["sets_lost_when_started"] += int(pm_metrics.get("sets_lost_when_started", 0))
                target["point_diff_when_started"] += int(pm_metrics.get("team_point_diff_when_started", 0))
                if lineup_known:
                    target["matches_lineup_known"] += 1
                    if pm_metrics.get("is_dnp") is True:
                        target["matches_dnp"] += 1
                    if pm_metrics.get("is_full_starter") is True:
                        target["matches_full_starter"] += 1
                    if pm_metrics.get("is_ever_present") is True:
                        target["matches_ever_present"] += 1
                    if pm_metrics.get("is_sub_only") is True:
                        target["matches_sub_only"] += 1
                    rp = pm_metrics.get("rallies_played")
                    mr = pm_metrics.get("match_rallies_known")
                    cpct = pm_metrics.get("court_presence_pct")
                    if rp is not None and mr is not None and int(mr) > 0:
                        target["rallies_played"] += int(rp)
                        target["match_rallies_known"] += int(mr)
                    if cpct is not None:
                        target["presence_pct_sum"] += float(cpct)
                        target["presence_pct_cnt"] += 1
                    ct = pm_metrics.get("court_time_minutes")
                    kd = pm_metrics.get("known_duration_minutes")
                    if ct is not None and kd is not None and float(kd) > 0:
                        target["court_time_minutes"] += float(ct)
                        target["known_duration_minutes"] += float(kd)
                        target["duration_matches_cnt"] += 1

                target["on_court_points_for"] += int(pm_metrics.get("on_court_points_for", 0))
                target["on_court_points_against"] += int(pm_metrics.get("on_court_points_against", 0))
                target["service_turns"] += pms.service_turns
                target["serves_attempted"] += int(pm_metrics.get("serves_attempted", 0))
                target["points_won_serving"] += pms.points_won_serving
                target["max_service_run"] = max(target["max_service_run"], pms.max_service_run)
                target["max_bp_run"] = max(target["max_bp_run"], int(pm_metrics.get("max_bp_run", 0)))
                target["runs_3_plus"] += int(pm_metrics.get("runs_3_plus", 0))
                target["runs_5_plus"] += int(pm_metrics.get("runs_5_plus", 0))
                target["bp_runs_3_plus"] += int(pm_metrics.get("bp_runs_3_plus", 0))
                target["bp_runs_5_plus"] += int(pm_metrics.get("bp_runs_5_plus", 0))
                target["single_serve_turns"] += int(pm_metrics.get("single_serve_turns", 0))
                target["zero_point_turns"] += int(pm_metrics.get("zero_point_turns", 0))
                _accumulate_int_dist(target["srv_dist"], pm_metrics.get("service_run_distribution"))
                _accumulate_int_dist(target["bp_dist"], pm_metrics.get("bp_run_distribution"))
                for ck in (
                    "serves_under_mp_pressure",
                    "serves_under_mp_saved",
                    "serves_under_mp_lost",
                    "serves_under_sp_pressure",
                    "serves_under_sp_saved",
                    "serves_under_sp_lost",
                    "serves_for_mp",
                    "serves_for_mp_converted",
                    "serves_for_sp",
                    "serves_for_sp_converted",
                    "money_time_serves",
                    "money_time_bp",
                    "subs_in",
                    "subs_out",
                    "closed_subs",
                    "sub_entry_score_diff_sum",
                    "sub_entry_score_diff_cnt",
                ):
                    target[ck] += int(pm_metrics.get(ck, 0))
                if pm_metrics.get("is_captain"):
                    target["captain_matches"] += 1
                if pm_metrics.get("is_libero"):
                    target["libero_matches"] += 1
                target["sanctions_count"] += pms.sanctions_count
                accumulate_player_rotation_dict(target["rot_acc"], pm_metrics.get("rotation_stats"))
                _accumulate_pro_metrics(target["pro_acc"], pm_metrics.get("pro"), sets_count=pms.sets_played)

            pc_entry = pcs_acc[pid]
            pc_entry["seasons"].add(sid)
            pc_entry["teams"].add(ts_id)
            tmeta = ts_meta.get(ts_id)
            if tmeta and tmeta[3] is not None:
                pc_entry["clubs"].add(tmeta[3])

            if m.pool_id in veteran_pool_ids:
                pc_entry["has_veteran"] = True
            elif (
                not pc_entry["has_veteran"]
                and m.pool_id in pool_youth_cutoff
                and (pms.match_id, pid) not in coach_match_person_set
                and (pms.match_id, pid) not in ref_match_roles
            ):
                cutoff, cat_lbl = pool_youth_cutoff[m.pool_id]
                sea_pair = season_info_map.get(sid)
                if sea_pair is not None:
                    sea_code, sea_start_year = sea_pair
                    cand_by = (sea_start_year + 1) - cutoff
                    prev_by = pc_entry["youth_min_birth_year"]
                    if prev_by is None or cand_by > prev_by:
                        pc_entry["youth_min_birth_year"] = cand_by
                        pc_entry["youth_source_cat"] = cat_lbl
                        pc_entry["youth_source_season"] = sea_code
                        pc_entry["youth_source_cutoff"] = cutoff
                        pc_entry["youth_source_matches"] = 1
                    elif cand_by == prev_by:
                        pc_entry["youth_source_matches"] += 1

        if scopes is None:
            for pms_row in self.session.execute(pms_select).yield_per(5000):
                _process_pms_row(pms_row)
        else:
            seen_pms_ids: set[int] = set()
            for col, ids in (
                (PlayerMatchStatisticsModel.match_id, relevant_match_ids or ()),
                (PlayerMatchStatisticsModel.person_id, target_person_ids or ()),
            ):
                for ch in chunked(ids):
                    for pms_row in self.session.execute(pms_select.where(col.in_(ch))):
                        if pms_row.id not in seen_pms_ids:
                            seen_pms_ids.add(pms_row.id)
                            _process_pms_row(pms_row)

        _mark_agg(3, "agrégation équipes", "stream_pms")

        ts_rows: list[dict[str, Any]] = []
        team_career_acc: dict[int, dict[str, Any]] = defaultdict(
            lambda: {
                "seasons": set(),
                "matches_played": 0,
                "wins": 0,
                "losses": 0,
                "forfeits": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "points_for": 0,
                "points_against": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "service_turns": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "sideouts_earned": 0,
                "immediate_sideouts": 0,
                "opp_service_turns": 0,
                "opp_serves_attempted": 0,
                "max_service_run": 0,
            }
        )

        for (sid, ts_id), st in ts_acc.items():
            # Compute current & best win streak
            seq = sorted(st["results_seq"], key=lambda x: (str(x[0] or ""), x[1]))
            best_streak = 0
            cur_streak = 0
            run = 0
            for _, _, w in seq:
                if w:
                    run += 1
                    best_streak = max(best_streak, run)
                else:
                    run = 0
            for _, _, w in reversed(seq):
                if w:
                    cur_streak += 1
                else:
                    break

            meta_tuple = ts_meta.get(ts_id)
            if meta_tuple and meta_tuple[4] is not None:
                tid = meta_tuple[4]
                tc = team_career_acc[tid]
                tc["seasons"].add(sid)
                tc["matches_played"] += st["matches_played"]
                tc["wins"] += st["wins"]
                tc["losses"] += st["losses"]
                tc["forfeits"] += st["forfeits"]
                tc["sets_won"] += st["sets_won"]
                tc["sets_lost"] += st["sets_lost"]
                tc["points_for"] += st["points_for"]
                tc["points_against"] += st["points_against"]
                tc["tiebreaks_played"] += st["tiebreaks_played"]
                tc["tiebreaks_won"] += st["tiebreaks_won"]
                tc["service_turns"] += st["service_turns"]
                tc["serves_attempted"] += st["serves_attempted"]
                tc["break_points"] += st["break_points"]
                tc["sideouts_earned"] += st["sideouts_earned"]
                tc["immediate_sideouts"] += st["immediate_sideouts"]
                tc["opp_service_turns"] += st["opp_service_turns"]
                tc["opp_serves_attempted"] += st["opp_serves_attempted"]
                tc["max_service_run"] = max(tc["max_service_run"], st["max_service_run"])

            if target_ts_ids is not None and ts_id not in target_ts_ids:
                continue

            tot_sets = st["sets_won"] + st["sets_lost"]
            srv_dist = _finalize_int_dist(st["srv_dist"])
            bp_dist = _finalize_int_dist(st["bp_dist"])
            ts_rows.append(
                {
                    "season_id": sid,
                    "team_season_id": ts_id,
                    "matches_played": st["matches_played"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "forfeits": st["forfeits"],
                    "sets_won": st["sets_won"],
                    "sets_lost": st["sets_lost"],
                    "points_for": st["points_for"],
                    "points_against": st["points_against"],
                    "metrics": {
                        "statistics_version": STATISTICS_VERSION,
                        "ranking_points": st["ranking_points"],
                        "win_pct": _pct(st["wins"], st["matches_played"]),
                        "home_wins": st["home_wins"],
                        "home_losses": st["home_losses"],
                        "away_wins": st["away_wins"],
                        "away_losses": st["away_losses"],
                        "tiebreaks_played": st["tiebreaks_played"],
                        "tiebreaks_won": st["tiebreaks_won"],
                        "comeback_sets": st["comeback_sets"],
                        "comeback_matches": st["comeback_matches"],
                        "score_distribution": dict(sorted(st["score_dist"].items())),
                        "service_turns": st["service_turns"],
                        "serves_attempted": st["serves_attempted"],
                        "break_points": st["break_points"],
                        "break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "sideouts_earned": st["sideouts_earned"],
                        "sideout_rally_pct": _pct(st["sideouts_earned"], st["opp_serves_attempted"]),
                        "immediate_sideouts": st["immediate_sideouts"],
                        "immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "max_service_run": st["max_service_run"],
                        "max_bp_run": st["max_bp_run"],
                        "avg_service_run": (
                            round(st["serves_attempted"] / st["service_turns"], 2) if st["service_turns"] > 0 else None
                        ),
                        "median_service_run": distribution_median(srv_dist),
                        "runs_3_plus": st["runs_3_plus"],
                        "runs_5_plus": st["runs_5_plus"],
                        "bp_runs_3_plus": st["bp_runs_3_plus"],
                        "bp_runs_5_plus": st["bp_runs_5_plus"],
                        "single_serve_turns": st["single_serve_turns"],
                        "zero_point_turns": st["zero_point_turns"],
                        "service_run_distribution": srv_dist,
                        "bp_run_distribution": bp_dist,
                        "timeouts_called": st["timeouts_called"],
                        "timeouts_effective": st["timeouts_effective"],
                        "timeout_efficiency_pct": _pct(st["timeouts_effective"], st["timeouts_called"]),
                        "timeout_rating_sum": round(st["timeout_rating_sum"], 4),
                        "timeout_rating_count": st["timeout_rating_count"],
                        "avg_timeout_rating": (
                            round(st["timeout_rating_sum"] / st["timeout_rating_count"], 2)
                            if st["timeout_rating_count"] > 0
                            else None
                        ),
                        "substitutions_made": st["substitutions_made"],
                        "substitutions_closed": st["substitutions_closed"],
                        "closed_subs_pct": _pct(st["substitutions_closed"], st["substitutions_made"]),
                        "subs_per_set": round(st["substitutions_made"] / tot_sets, 2) if tot_sets > 0 else None,
                        "sanctions_count": st["sanctions_count"],
                        "set_points_for": st["set_points_for"],
                        "set_points_converted": st["set_points_converted"],
                        "set_points_converted_pct": _pct(st["set_points_converted"], st["set_points_for"]),
                        "set_points_faced": st["set_points_faced"],
                        "set_points_saved": st["set_points_saved"],
                        "set_points_saved_pct": _pct(st["set_points_saved"], st["set_points_faced"]),
                        "match_points_for": st["match_points_for"],
                        "match_points_converted": st["match_points_converted"],
                        "match_points_converted_pct": _pct(st["match_points_converted"], st["match_points_for"]),
                        "match_points_faced": st["match_points_faced"],
                        "match_points_saved": st["match_points_saved"],
                        "match_points_saved_pct": _pct(st["match_points_saved"], st["match_points_faced"]),
                        "serves_under_mp_pressure": st["serves_under_mp_pressure"],
                        "serves_under_mp_saved": st["serves_under_mp_saved"],
                        "serves_for_mp": st["serves_for_mp"],
                        "serves_for_mp_converted": st["serves_for_mp_converted"],
                        "money_time_serves": st["money_time_serves"],
                        "money_time_bp": st["money_time_bp"],
                        "money_time_bp_pct": _pct(st["money_time_bp"], st["money_time_serves"]),
                        "money_time_receptions": st["money_time_receptions"],
                        "money_time_sideouts": st["money_time_sideouts"],
                        "money_time_so_pct": _pct(st["money_time_sideouts"], st["money_time_receptions"]),
                        "sets_played_serving_first": st["sets_played_serving_first"],
                        "sets_won_serving_first": st["sets_won_serving_first"],
                        "sets_played_receiving_first": st["sets_played_receiving_first"],
                        "sets_won_receiving_first": st["sets_won_receiving_first"],
                        "unique_players_listed": len(ts_players_listed.get(ts_id, ())),
                        "unique_players_used": len(ts_players_used.get(ts_id, ())),
                        "avg_duration_minutes": (
                            round(st["duration_sum"] / st["duration_cnt"], 1) if st["duration_cnt"] > 0 else None
                        ),
                        "current_win_streak": cur_streak,
                        "best_win_streak": best_streak,
                        "rotation_stats": _finalize_rotation_dict(st["rot_acc"]),
                        "pro": _finalize_pro_metrics(st["pro_acc"]),
                    },
                }
            )

        for chunk in _chunks(ts_rows, 400):
            self.session.execute(insert(TeamSeasonStatisticsModel), list(chunk))
        counts["team_season_statistics"] = len(ts_rows)
        ts_rows.clear()
        ts_players_used.clear()

        team_rows: list[dict[str, Any]] = []
        for tid, tc in team_career_acc.items():
            if target_team_ids is not None and tid not in target_team_ids:
                continue
            team_rows.append(
                {
                    "team_id": tid,
                    "seasons_played": len(tc["seasons"]),
                    "matches_played": tc["matches_played"],
                    "wins": tc["wins"],
                    "losses": tc["losses"],
                    "forfeits": tc["forfeits"],
                    "sets_won": tc["sets_won"],
                    "sets_lost": tc["sets_lost"],
                    "points_for": tc["points_for"],
                    "points_against": tc["points_against"],
                    "metrics": {
                        "win_pct": _pct(tc["wins"], tc["matches_played"]),
                        "tiebreaks_played": tc["tiebreaks_played"],
                        "tiebreaks_won": tc["tiebreaks_won"],
                        "service_turns": tc["service_turns"],
                        "serves_attempted": tc["serves_attempted"],
                        "break_points": tc["break_points"],
                        "break_point_pct": _pct(tc["break_points"], tc["serves_attempted"]),
                        "sideout_rally_pct": _pct(tc["sideouts_earned"], tc["opp_serves_attempted"]),
                        "immediate_sideout_pct": _pct(tc["immediate_sideouts"], tc["opp_service_turns"]),
                        "max_service_run": tc["max_service_run"],
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(team_rows, 400):
            self.session.execute(insert(TeamStatisticsModel), list(chunk))
        counts["team_statistics"] = len(team_rows)
        team_rows.clear()
        team_career_acc.clear()

        # ── 2. PlayerSeasonStatistics & PlayerCareerStatistics ───────────────
        _mark_agg(4, "agrégation joueurs", "team_stats")
        def _build_player_metrics(st: dict[str, Any], *, include_version: bool) -> dict[str, Any]:
            srv_dist = _finalize_int_dist(st["srv_dist"])
            bp_dist = _finalize_int_dist(st["bp_dist"])
            has_presence = st["matches_lineup_known"] > 0 and st["match_rallies_known"] > 0
            has_duration = st["matches_lineup_known"] > 0 and st["known_duration_minutes"] > 0
            out: dict[str, Any] = {
                "sets_started": st["sets_started"],
                "sets_subbed_in": st["sets_subbed_in"],
                "sets_subbed_out": st["sets_subbed_out"],
                "sets_completed": st["sets_completed"],
                "wins": st["wins"],
                "losses": st["losses"],
                "win_pct": _pct(st["wins"], st["wins"] + st["losses"]),
                "sets_won_when_started": st["sets_won_when_started"],
                "sets_lost_when_started": st["sets_lost_when_started"],
                "team_point_diff_when_started": st["point_diff_when_started"],
                "on_court_points_for": st["on_court_points_for"],
                "on_court_points_against": st["on_court_points_against"],
                "on_court_point_diff": st["on_court_points_for"] - st["on_court_points_against"],
                "matches_lineup_known": st["matches_lineup_known"],
                "matches_dnp": st["matches_dnp"] if st["matches_lineup_known"] > 0 else None,
                "matches_full_starter": st["matches_full_starter"] if st["matches_lineup_known"] > 0 else None,
                "matches_ever_present": st["matches_ever_present"] if st["matches_lineup_known"] > 0 else None,
                "matches_sub_only": st["matches_sub_only"] if st["matches_lineup_known"] > 0 else None,
                "rallies_played": st["rallies_played"] if has_presence else None,
                "match_rallies_known": st["match_rallies_known"] if has_presence else None,
                "court_presence_pct": (
                    round(st["rallies_played"] / st["match_rallies_known"] * 100.0, 2) if has_presence else None
                ),
                "avg_match_presence_pct": (
                    round(st["presence_pct_sum"] / st["presence_pct_cnt"], 2) if st["presence_pct_cnt"] > 0 else None
                ),
                "court_time_minutes": round(st["court_time_minutes"], 1) if has_duration else None,
                "known_duration_minutes": round(st["known_duration_minutes"], 1) if has_duration else None,
                "avg_court_time_per_match": (
                    round(st["court_time_minutes"] / st["duration_matches_cnt"], 1)
                    if has_duration and st["duration_matches_cnt"] > 0
                    else None
                ),
                "serves_attempted": st["serves_attempted"],
                "break_point_pct": _pct(st["points_won_serving"], st["serves_attempted"]),
                "avg_bp_per_turn": (
                    round(st["points_won_serving"] / st["service_turns"], 2) if st["service_turns"] > 0 else None
                ),
                "avg_service_run": (
                    round(st["serves_attempted"] / st["service_turns"], 2) if st["service_turns"] > 0 else None
                ),
                "median_service_run": distribution_median(srv_dist),
                "max_service_run": st["max_service_run"],
                "max_bp_run": st["max_bp_run"],
                "runs_3_plus": st["runs_3_plus"],
                "runs_5_plus": st["runs_5_plus"],
                "bp_runs_3_plus": st["bp_runs_3_plus"],
                "bp_runs_5_plus": st["bp_runs_5_plus"],
                "single_serve_turns": st["single_serve_turns"],
                "zero_point_turns": st["zero_point_turns"],
                "service_run_distribution": srv_dist,
                "bp_run_distribution": bp_dist,
                "serves_under_mp_pressure": st["serves_under_mp_pressure"],
                "serves_under_mp_saved": st["serves_under_mp_saved"],
                "serves_under_mp_lost": st["serves_under_mp_lost"],
                "serves_under_sp_pressure": st["serves_under_sp_pressure"],
                "serves_under_sp_saved": st["serves_under_sp_saved"],
                "serves_under_sp_lost": st["serves_under_sp_lost"],
                "serves_for_mp": st["serves_for_mp"],
                "serves_for_mp_converted": st["serves_for_mp_converted"],
                "serves_for_sp": st["serves_for_sp"],
                "serves_for_sp_converted": st["serves_for_sp_converted"],
                "money_time_serves": st["money_time_serves"],
                "money_time_bp": st["money_time_bp"],
                "money_time_bp_pct": _pct(st["money_time_bp"], st["money_time_serves"]),
                "subs_in": st["subs_in"],
                "subs_out": st["subs_out"],
                "closed_subs": st["closed_subs"],
                "open_subs": max(0, st["subs_in"] - st["closed_subs"]),
                "avg_entry_score_diff": (
                    round(st["sub_entry_score_diff_sum"] / st["sub_entry_score_diff_cnt"], 2)
                    if st["sub_entry_score_diff_cnt"] > 0
                    else None
                ),
                "captain_matches": st["captain_matches"],
                "libero_matches": st["libero_matches"],
                "tiebreaks_played": st["tiebreaks_played"],
                "tiebreaks_won": st["tiebreaks_won"],
                "five_set_matches": st["five_set_matches"],
                "sanctions_count": st["sanctions_count"],
                "rotation_stats": finalize_player_rotation_dict(st["rot_acc"]),
                "pro": _finalize_pro_metrics(st["pro_acc"]),
            }
            if not st.get("has_veteran") and st.get("youth_min_birth_year") is not None:
                out["min_birth_year"] = int(st["youth_min_birth_year"])
                out["age_estimate_source"] = {
                    "category": st.get("youth_source_cat"),
                    "season": st.get("youth_source_season"),
                    "age_cutoff": st.get("youth_source_cutoff"),
                    "matches": st.get("youth_source_matches", 0),
                }
            if include_version:
                out["statistics_version"] = STATISTICS_VERSION
            return out

        pss_batch: list[dict[str, Any]] = []
        pss_count = 0
        for (sid, ts_id, pid), st in pss_acc.items():
            pss_batch.append(
                {
                    "season_id": sid,
                    "team_season_id": ts_id,
                    "person_id": pid,
                    "matches_listed": st["matches_listed"],
                    "matches_played": st["matches_played"],
                    "sets_played": st["sets_played"],
                    "service_turns": st["service_turns"],
                    "points_won_serving": st["points_won_serving"],
                    "metrics": _build_player_metrics(st, include_version=True),
                }
            )
            if len(pss_batch) >= 400:
                self.session.execute(insert(PlayerSeasonStatisticsModel), pss_batch)
                pss_count += len(pss_batch)
                pss_batch.clear()
        if pss_batch:
            self.session.execute(insert(PlayerSeasonStatisticsModel), pss_batch)
            pss_count += len(pss_batch)
            pss_batch.clear()
        counts["player_season_statistics"] = pss_count
        pss_acc.clear()

        pcs_batch: list[dict[str, Any]] = []
        pcs_count = 0
        for pid, st in pcs_acc.items():
            pcs_batch.append(
                {
                    "person_id": pid,
                    "seasons_played": len(st["seasons"]),
                    "teams_count": len(st["teams"]),
                    "clubs_count": len(st["clubs"]),
                    "matches_listed": st["matches_listed"],
                    "matches_played": st["matches_played"],
                    "sets_started": st["sets_started"],
                    "sets_subbed_in": st["sets_subbed_in"],
                    "sets_played": st["sets_played"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "service_turns": st["service_turns"],
                    "serves_attempted": st["serves_attempted"],
                    "points_won_serving": st["points_won_serving"],
                    "max_service_run": st["max_service_run"],
                    "sanctions_count": st["sanctions_count"],
                    "metrics": _build_player_metrics(st, include_version=False),
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
            if len(pcs_batch) >= 400:
                self.session.execute(insert(PlayerCareerStatisticsModel), pcs_batch)
                pcs_count += len(pcs_batch)
                pcs_batch.clear()
        if pcs_batch:
            self.session.execute(insert(PlayerCareerStatisticsModel), pcs_batch)
            pcs_count += len(pcs_batch)
            pcs_batch.clear()
        counts["player_career_statistics"] = pcs_count
        pcs_acc.clear()

        # ── 3. CoachSeasonStatistics & CoachCareerStatistics ─────────────────
        _mark_agg(5, "agrégation coachs", "player_stats")
        if target_person_ids:
            delete_in_chunks(
                self.session, CoachSeasonStatisticsModel, CoachSeasonStatisticsModel.person_id, target_person_ids
            )
            delete_in_chunks(
                self.session, CoachCareerStatisticsModel, CoachCareerStatisticsModel.person_id, target_person_ids
            )

        css_acc: dict[tuple[int, int, int], dict[str, Any]] = defaultdict(
            lambda: {
                "matches_coached": 0,
                "wins": 0,
                "losses": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "timeouts_called": 0,
                "timeouts_effective": 0,
                "timeout_rating_sum": 0.0,
                "timeout_rating_count": 0,
                "substitutions_made": 0,
                "substitutions_closed": 0,
                "set_points_faced": 0,
                "set_points_saved": 0,
                "match_points_faced": 0,
                "match_points_saved": 0,
                "match_points_for": 0,
                "match_points_converted": 0,
                "sanctions_count": 0,
                "home_wins": 0,
                "home_losses": 0,
                "away_wins": 0,
                "away_losses": 0,
                "roles": defaultdict(int),
            }
        )
        ccs_acc: dict[int, dict[str, Any]] = defaultdict(
            lambda: {
                "seasons": set(),
                "teams": set(),
                "clubs": set(),
                "matches_coached": 0,
                "wins": 0,
                "losses": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "timeouts_called": 0,
                "timeouts_effective": 0,
                "timeout_rating_sum": 0.0,
                "timeout_rating_count": 0,
                "substitutions_made": 0,
                "substitutions_closed": 0,
                "set_points_faced": 0,
                "set_points_saved": 0,
                "match_points_faced": 0,
                "match_points_saved": 0,
                "match_points_for": 0,
                "match_points_converted": 0,
                "sanctions_count": 0,
                "home_wins": 0,
                "home_losses": 0,
                "away_wins": 0,
                "away_losses": 0,
                "roles": defaultdict(int),
            }
        )

        for (mid, ts_id, pid), (side, roles) in coach_match_roles.items():
            m = match_meta.get(mid)
            if m is None or m.status in _NON_PLAYED_STATUSES:
                continue
            sid = m.season_id
            ms_row = match_stats_map.get(mid)
            ctms = coach_tms_by_match_side.get((mid, side))
            won = (m.winner_team_id == ts_id) if m.winner_team_id is not None else None
            sw = (m.home_sets or 0) if side == Side.HOME else (m.away_sets or 0)
            sl = (m.away_sets or 0) if side == Side.HOME else (m.home_sets or 0)

            for target in (css_acc[(sid, ts_id, pid)], ccs_acc[pid]):
                target["matches_coached"] += 1
                if won is True:
                    target["wins"] += 1
                    if side == Side.HOME:
                        target["home_wins"] += 1
                    else:
                        target["away_wins"] += 1
                elif won is False:
                    target["losses"] += 1
                    if side == Side.HOME:
                        target["home_losses"] += 1
                    else:
                        target["away_losses"] += 1
                target["sets_won"] += sw
                target["sets_lost"] += sl
                if ms_row is not None and ms_row.tiebreak_played:
                    target["tiebreaks_played"] += 1
                    if won is True:
                        target["tiebreaks_won"] += 1
                if ctms is not None:
                    target["timeouts_called"] += ctms[0]
                    target["timeouts_effective"] += ctms[1]
                    target["substitutions_made"] += ctms[2]
                    target["sanctions_count"] += ctms[3]
                    target["substitutions_closed"] += ctms[4]
                    target["set_points_faced"] += ctms[5]
                    target["set_points_saved"] += ctms[6]
                    target["match_points_faced"] += ctms[7]
                    target["match_points_saved"] += ctms[8]
                    target["match_points_for"] += ctms[9]
                    target["match_points_converted"] += ctms[10]
                    target["timeout_rating_sum"] += ctms[11]
                    target["timeout_rating_count"] += ctms[12]
                for r_val in roles:
                    target["roles"][r_val] += 1

            ccs_acc[pid]["seasons"].add(sid)
            ccs_acc[pid]["teams"].add(ts_id)
            tmeta = ts_meta.get(ts_id)
            if tmeta and tmeta[3] is not None:
                ccs_acc[pid]["clubs"].add(tmeta[3])

        coach_match_roles.clear()
        coach_tms_by_match_side.clear()

        css_rows: list[dict[str, Any]] = []
        for (sid, ts_id, pid), st in css_acc.items():
            tot_sets = st["sets_won"] + st["sets_lost"]
            css_rows.append(
                {
                    "season_id": sid,
                    "team_season_id": ts_id,
                    "person_id": pid,
                    "matches_coached": st["matches_coached"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "sets_won": st["sets_won"],
                    "sets_lost": st["sets_lost"],
                    "tiebreaks_played": st["tiebreaks_played"],
                    "tiebreaks_won": st["tiebreaks_won"],
                    "timeouts_called": st["timeouts_called"],
                    "timeouts_effective": st["timeouts_effective"],
                    "substitutions_made": st["substitutions_made"],
                    "sanctions_count": st["sanctions_count"],
                    "metrics": {
                        "win_pct": _pct(st["wins"], st["wins"] + st["losses"]),
                        "timeout_efficiency_pct": _pct(st["timeouts_effective"], st["timeouts_called"]),
                        "timeout_rating_sum": round(st["timeout_rating_sum"], 4),
                        "timeout_rating_count": st["timeout_rating_count"],
                        "avg_timeout_rating": (
                            round(st["timeout_rating_sum"] / st["timeout_rating_count"], 2)
                            if st["timeout_rating_count"] > 0
                            else None
                        ),
                        "timeouts_per_set": round(st["timeouts_called"] / tot_sets, 2) if tot_sets > 0 else None,
                        "subs_per_set": round(st["substitutions_made"] / tot_sets, 2) if tot_sets > 0 else None,
                        "substitutions_closed": st["substitutions_closed"],
                        "closed_subs_pct": _pct(st["substitutions_closed"], st["substitutions_made"]),
                        "set_points_faced": st["set_points_faced"],
                        "set_points_saved": st["set_points_saved"],
                        "match_points_faced": st["match_points_faced"],
                        "match_points_saved": st["match_points_saved"],
                        "match_points_for": st["match_points_for"],
                        "match_points_converted": st["match_points_converted"],
                        "home_wins": st["home_wins"],
                        "home_losses": st["home_losses"],
                        "away_wins": st["away_wins"],
                        "away_losses": st["away_losses"],
                        "roles": dict(sorted(st["roles"].items())),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(css_rows, 400):
            self.session.execute(insert(CoachSeasonStatisticsModel), list(chunk))
        counts["coach_season_statistics"] = len(css_rows)
        css_rows.clear()
        css_acc.clear()

        ccs_rows: list[dict[str, Any]] = []
        for pid, st in ccs_acc.items():
            tot_sets = st["sets_won"] + st["sets_lost"]
            ccs_rows.append(
                {
                    "person_id": pid,
                    "seasons_played": len(st["seasons"]),
                    "teams_count": len(st["teams"]),
                    "clubs_count": len(st["clubs"]),
                    "matches_coached": st["matches_coached"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "sets_won": st["sets_won"],
                    "sets_lost": st["sets_lost"],
                    "tiebreaks_played": st["tiebreaks_played"],
                    "tiebreaks_won": st["tiebreaks_won"],
                    "timeouts_called": st["timeouts_called"],
                    "timeouts_effective": st["timeouts_effective"],
                    "substitutions_made": st["substitutions_made"],
                    "sanctions_count": st["sanctions_count"],
                    "metrics": {
                        "win_pct": _pct(st["wins"], st["wins"] + st["losses"]),
                        "timeout_efficiency_pct": _pct(st["timeouts_effective"], st["timeouts_called"]),
                        "timeout_rating_sum": round(st["timeout_rating_sum"], 4),
                        "timeout_rating_count": st["timeout_rating_count"],
                        "avg_timeout_rating": (
                            round(st["timeout_rating_sum"] / st["timeout_rating_count"], 2)
                            if st["timeout_rating_count"] > 0
                            else None
                        ),
                        "timeouts_per_set": round(st["timeouts_called"] / tot_sets, 2) if tot_sets > 0 else None,
                        "subs_per_set": round(st["substitutions_made"] / tot_sets, 2) if tot_sets > 0 else None,
                        "substitutions_closed": st["substitutions_closed"],
                        "closed_subs_pct": _pct(st["substitutions_closed"], st["substitutions_made"]),
                        "set_points_faced": st["set_points_faced"],
                        "set_points_saved": st["set_points_saved"],
                        "match_points_faced": st["match_points_faced"],
                        "match_points_saved": st["match_points_saved"],
                        "match_points_for": st["match_points_for"],
                        "match_points_converted": st["match_points_converted"],
                        "home_wins": st["home_wins"],
                        "home_losses": st["home_losses"],
                        "away_wins": st["away_wins"],
                        "away_losses": st["away_losses"],
                        "roles": dict(sorted(st["roles"].items())),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(ccs_rows, 400):
            self.session.execute(insert(CoachCareerStatisticsModel), list(chunk))
        counts["coach_career_statistics"] = len(ccs_rows)
        ccs_rows.clear()
        ccs_acc.clear()

        # ── 4. RefereeSeasonStatistics & RefereeCareerStatistics ─────────────
        _mark_agg(6, "agrégation arbitres", "coach_stats")
        if target_person_ids:
            delete_in_chunks(
                self.session, RefereeSeasonStatisticsModel, RefereeSeasonStatisticsModel.person_id, target_person_ids
            )
            delete_in_chunks(
                self.session, RefereeCareerStatisticsModel, RefereeCareerStatisticsModel.person_id, target_person_ids
            )

        sanctions_per_match: dict[int, int] = defaultdict(int)
        if ref_match_roles:
            ref_mids = {mid for (mid, _pid) in ref_match_roles}
            if scopes is None:
                for row in self.session.execute(select(MatchSanctionModel.match_id)):
                    sanctions_per_match[row.match_id] += 1
            else:
                for ch in chunked(ref_mids):
                    for row in self.session.execute(
                        select(MatchSanctionModel.match_id).where(MatchSanctionModel.match_id.in_(ch))
                    ):
                        sanctions_per_match[row.match_id] += 1

        rss_acc: dict[tuple[int, int], dict[str, Any]] = defaultdict(
            lambda: {
                "matches_officiated": 0,
                "first_ref": 0,
                "second_ref": 0,
                "scorer": 0,
                "five_set_matches": 0,
                "duration_sum": 0,
                "duration_cnt": 0,
                "sanctions_issued": 0,
                "home_wins": 0,
                "decided_matches": 0,
                "roles": defaultdict(int),
            }
        )
        rcs_acc: dict[int, dict[str, Any]] = defaultdict(
            lambda: {
                "seasons": set(),
                "matches_officiated": 0,
                "first_ref": 0,
                "second_ref": 0,
                "scorer": 0,
                "five_set_matches": 0,
                "duration_sum": 0,
                "duration_cnt": 0,
                "sanctions_issued": 0,
                "home_wins": 0,
                "decided_matches": 0,
                "roles": defaultdict(int),
            }
        )

        for (mid, pid), roles in ref_match_roles.items():
            m = match_meta.get(mid)
            if m is None or m.status in _NON_PLAYED_STATUSES:
                continue
            sid = m.season_id
            ms_row = match_stats_map.get(mid)
            sanc_cnt = sanctions_per_match.get(mid, 0)

            for target in (rss_acc[(sid, pid)], rcs_acc[pid]):
                target["matches_officiated"] += 1
                if any(r == RoleReferee.PREMIER for r in roles):
                    target["first_ref"] += 1
                if any(r == RoleReferee.SECOND for r in roles):
                    target["second_ref"] += 1
                if any(r in (RoleReferee.MARQUEUR, RoleReferee.MARQUEUR_ASSISTANT) for r in roles):
                    target["scorer"] += 1
                if ms_row is not None and ms_row.tiebreak_played:
                    target["five_set_matches"] += 1
                if m.duration_minutes is not None and m.duration_minutes > 0:
                    target["duration_sum"] += m.duration_minutes
                    target["duration_cnt"] += 1
                target["sanctions_issued"] += sanc_cnt
                if m.winner_team_id is not None:
                    target["decided_matches"] += 1
                    if m.winner_team_id == m.home_team_id:
                        target["home_wins"] += 1
                for r in roles:
                    target["roles"][r.value] += 1
            rcs_acc[pid]["seasons"].add(sid)

        ref_match_roles.clear()

        rss_rows: list[dict[str, Any]] = []
        for (sid, pid), st in rss_acc.items():
            rss_rows.append(
                {
                    "season_id": sid,
                    "person_id": pid,
                    "matches_officiated": st["matches_officiated"],
                    "matches_first_ref": st["first_ref"],
                    "matches_second_ref": st["second_ref"],
                    "matches_scorer": st["scorer"],
                    "five_set_matches": st["five_set_matches"],
                    "total_duration_minutes": st["duration_sum"],
                    "sanctions_issued": st["sanctions_issued"],
                    "metrics": {
                        "avg_duration_minutes": (
                            round(st["duration_sum"] / st["duration_cnt"], 1) if st["duration_cnt"] > 0 else None
                        ),
                        "tiebreak_pct": _pct(st["five_set_matches"], st["matches_officiated"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided_matches"]),
                        "roles": dict(sorted(st["roles"].items())),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(rss_rows, 400):
            self.session.execute(insert(RefereeSeasonStatisticsModel), list(chunk))
        counts["referee_season_statistics"] = len(rss_rows)
        rss_rows.clear()
        rss_acc.clear()

        rcs_rows: list[dict[str, Any]] = []
        for pid, st in rcs_acc.items():
            rcs_rows.append(
                {
                    "person_id": pid,
                    "seasons_played": len(st["seasons"]),
                    "matches_officiated": st["matches_officiated"],
                    "matches_first_ref": st["first_ref"],
                    "matches_second_ref": st["second_ref"],
                    "matches_scorer": st["scorer"],
                    "five_set_matches": st["five_set_matches"],
                    "total_duration_minutes": st["duration_sum"],
                    "sanctions_issued": st["sanctions_issued"],
                    "metrics": {
                        "avg_duration_minutes": (
                            round(st["duration_sum"] / st["duration_cnt"], 1) if st["duration_cnt"] > 0 else None
                        ),
                        "tiebreak_pct": _pct(st["five_set_matches"], st["matches_officiated"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided_matches"]),
                        "roles": dict(sorted(st["roles"].items())),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(rcs_rows, 400):
            self.session.execute(insert(RefereeCareerStatisticsModel), list(chunk))
        counts["referee_career_statistics"] = len(rcs_rows)
        rcs_rows.clear()
        rcs_acc.clear()

        # ── 5. ClubSeasonStatistics & ClubStatistics ─────────────────────────
        _mark_agg(7, "agrégation clubs", "referee_stats")
        if target_club_ids:
            delete_in_chunks(
                self.session, ClubSeasonStatisticsModel, ClubSeasonStatisticsModel.club_id, target_club_ids
            )
            delete_in_chunks(self.session, ClubStatisticsModel, ClubStatisticsModel.club_id, target_club_ids)

        club_season_players: dict[tuple[int, int], set[int]] = defaultdict(set)
        club_all_players: dict[int, set[int]] = defaultdict(set)
        for ts_id, pids in ts_players_listed.items():
            tmeta = ts_meta.get(ts_id)
            if tmeta and tmeta[3] is not None:
                club_season_players[(tmeta[0], tmeta[3])].update(pids)
                club_all_players[tmeta[3]].update(pids)
        ts_players_listed.clear()

        club_all_coaches: dict[int, set[int]] = defaultdict(set)
        for (_sid, cid), c_pids in club_season_coaches.items():
            club_all_coaches[cid].update(c_pids)

        cs_acc: dict[tuple[int, int], dict[str, Any]] = defaultdict(
            lambda: {
                "teams": set(),
                "matches_played": 0,
                "wins": 0,
                "losses": 0,
                "forfeits": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "points_for": 0,
                "points_against": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "immediate_sideouts": 0,
                "opp_service_turns": 0,
            }
        )
        cc_acc: dict[int, dict[str, Any]] = defaultdict(
            lambda: {
                "seasons": set(),
                "teams": set(),
                "matches_played": 0,
                "wins": 0,
                "losses": 0,
                "forfeits": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "points_for": 0,
                "points_against": 0,
                "tiebreaks_played": 0,
                "tiebreaks_won": 0,
                "serves_attempted": 0,
                "break_points": 0,
                "immediate_sideouts": 0,
                "opp_service_turns": 0,
            }
        )
        for (sid, ts_id), st in ts_acc.items():
            tmeta = ts_meta.get(ts_id)
            if not tmeta or tmeta[3] is None:
                continue
            cid = tmeta[3]
            for target in (cs_acc[(sid, cid)], cc_acc[cid]):
                target["teams"].add(ts_id)
                target["matches_played"] += st["matches_played"]
                target["wins"] += st["wins"]
                target["losses"] += st["losses"]
                target["forfeits"] += st["forfeits"]
                target["sets_won"] += st["sets_won"]
                target["sets_lost"] += st["sets_lost"]
                target["points_for"] += st["points_for"]
                target["points_against"] += st["points_against"]
                target["tiebreaks_played"] += st["tiebreaks_played"]
                target["tiebreaks_won"] += st["tiebreaks_won"]
                target["serves_attempted"] += st["serves_attempted"]
                target["break_points"] += st["break_points"]
                target["immediate_sideouts"] += st["immediate_sideouts"]
                target["opp_service_turns"] += st["opp_service_turns"]
            cc_acc[cid]["seasons"].add(sid)
        ts_acc.clear()

        cs_rows: list[dict[str, Any]] = []
        for (sid, cid), st in cs_acc.items():
            if target_club_ids is not None and cid not in target_club_ids:
                continue
            cs_rows.append(
                {
                    "season_id": sid,
                    "club_id": cid,
                    "teams_count": len(st["teams"]),
                    "unique_players": len(club_season_players.get((sid, cid), ())),
                    "unique_coaches": len(club_season_coaches.get((sid, cid), ())),
                    "matches_played": st["matches_played"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "forfeits": st["forfeits"],
                    "sets_won": st["sets_won"],
                    "sets_lost": st["sets_lost"],
                    "points_for": st["points_for"],
                    "points_against": st["points_against"],
                    "metrics": {
                        "win_pct": _pct(st["wins"], st["matches_played"]),
                        "tiebreaks_played": st["tiebreaks_played"],
                        "tiebreaks_won": st["tiebreaks_won"],
                        "break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(cs_rows, 400):
            self.session.execute(insert(ClubSeasonStatisticsModel), list(chunk))
        counts["club_season_statistics"] = len(cs_rows)
        cs_rows.clear()
        cs_acc.clear()

        club_rows: list[dict[str, Any]] = []
        for cid, st in cc_acc.items():
            if target_club_ids is not None and cid not in target_club_ids:
                continue
            club_rows.append(
                {
                    "club_id": cid,
                    "seasons_played": len(st["seasons"]),
                    "teams_count": len(st["teams"]),
                    "matches_played": st["matches_played"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "sets_won": st["sets_won"],
                    "sets_lost": st["sets_lost"],
                    "metrics": {
                        "forfeits": st["forfeits"],
                        "points_for": st["points_for"],
                        "points_against": st["points_against"],
                        "win_pct": _pct(st["wins"], st["matches_played"]),
                        "tiebreaks_played": st["tiebreaks_played"],
                        "tiebreaks_won": st["tiebreaks_won"],
                        "break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "unique_players": len(club_all_players.get(cid, ())),
                        "unique_coaches": len(club_all_coaches.get(cid, ())),
                    },
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(club_rows, 400):
            self.session.execute(insert(ClubStatisticsModel), list(chunk))
        counts["club_statistics"] = len(club_rows)
        club_rows.clear()
        cc_acc.clear()

        # ── 6. Pool, Competition & Entity Statistics ─────────────────────────
        _mark_agg(8, "agrégation poules / compétitions / entités", "club_stats")
        if target_pool_ids:
            delete_in_chunks(self.session, PoolStatisticsModel, PoolStatisticsModel.pool_id, target_pool_ids)
        if target_comp_ids:
            delete_in_chunks(
                self.session, CompetitionStatisticsModel, CompetitionStatisticsModel.competition_id, target_comp_ids
            )
        if target_entity_ids:
            delete_in_chunks(
                self.session, EntitySeasonStatisticsModel, EntitySeasonStatisticsModel.entity_id, target_entity_ids
            )
            delete_in_chunks(self.session, EntityStatisticsModel, EntityStatisticsModel.entity_id, target_entity_ids)

        pool_teams: dict[int, set[int]] = defaultdict(set)
        pool_clubs: dict[int, set[int]] = defaultdict(set)
        comp_pools: dict[int, set[int]] = defaultdict(set)
        comp_teams: dict[int, set[int]] = defaultdict(set)
        comp_clubs: dict[int, set[int]] = defaultdict(set)
        ent_season_comps: dict[tuple[int, int], set[int]] = defaultdict(set)
        ent_season_pools: dict[tuple[int, int], set[int]] = defaultdict(set)
        ent_season_teams: dict[tuple[int, int], set[int]] = defaultdict(set)
        ent_season_clubs: dict[tuple[int, int], set[int]] = defaultdict(set)

        for ts_id, (sid, cid_comp, pid_pool, club_id, _) in ts_meta.items():
            pool_teams[pid_pool].add(ts_id)
            comp_teams[cid_comp].add(ts_id)
            if club_id is not None:
                pool_clubs[pid_pool].add(club_id)
                comp_clubs[cid_comp].add(club_id)
            pmeta = pool_meta.get(pid_pool)
            if pmeta:
                _, org_id, _ = pmeta
                ent_season_comps[(org_id, sid)].add(cid_comp)
                ent_season_pools[(org_id, sid)].add(pid_pool)
                ent_season_teams[(org_id, sid)].add(ts_id)
                if club_id is not None:
                    ent_season_clubs[(org_id, sid)].add(club_id)

        for pid_pool, (_, _, cid_comp) in pool_meta.items():
            comp_pools[cid_comp].add(pid_pool)

        pool_rows: list[dict[str, Any]] = []
        for pid_pool, st in pool_acc.items():
            if target_pool_ids is not None and pid_pool not in target_pool_ids:
                continue
            sid = pool_meta[pid_pool][0]
            pool_rows.append(
                {
                    "pool_id": pid_pool,
                    "season_id": sid,
                    "teams_count": len(pool_teams.get(pid_pool, ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "tiebreak_matches": st["tiebreaks"],
                    "forfeits_count": st["forfeits"],
                    "avg_duration_minutes": (
                        round(st["duration_sum"] / st["duration_cnt"], 1) if st["duration_cnt"] > 0 else None
                    ),
                    "total_points": st["total_points"],
                    "metrics": {
                        "clubs_count": len(pool_clubs.get(pid_pool, ())),
                        "unique_players": len(st["players"]),
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "close_sets_pct": _pct(st["close_sets"], st["total_sets"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "avg_service_run": (
                            round(st["serves_attempted"] / st["service_turns"], 2) if st["service_turns"] > 0 else None
                        ),
                        "max_service_run": st["max_service_run"],
                        "max_bp_run": st["max_bp_run"],
                        "valid_flow_matches": st["valid_flow_matches"],
                        "set_points_saved_pct": _pct(st["set_points_saved"], st["set_points_faced"]),
                        "match_points_saved_pct": _pct(st["match_points_saved"], st["match_points_faced"]),
                        "score_distribution": dict(sorted(st["score_dist"].items())),
                        # Raw accumulators for fast hierarchical Competition/Entity rollups
                        "home_wins": st["home_wins"],
                        "decided_matches": st["decided"],
                        "total_sets": st["total_sets"],
                        "close_sets": st["close_sets"],
                        "duration_sum": st["duration_sum"],
                        "duration_cnt": st["duration_cnt"],
                        "service_turns": st["service_turns"],
                        "serves_attempted": st["serves_attempted"],
                        "break_points": st["break_points"],
                        "immediate_sideouts": st["immediate_sideouts"],
                        "opp_service_turns": st["opp_service_turns"],
                        "set_points_faced": st["set_points_faced"],
                        "set_points_saved": st["set_points_saved"],
                        "match_points_faced": st["match_points_faced"],
                        "match_points_saved": st["match_points_saved"],
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        _safe_insert(self.session, PoolStatisticsModel, pool_rows, max_rows=1000)
        counts["pool_statistics"] = len(pool_rows)
        self.session.flush()

        if scopes is not None:
            # Fast hierarchical rollup from PoolStatisticsModel + SQL COUNT(DISTINCT person_id)
            comp_rows = self._rollup_competition_stats_from_pools(
                target_comp_ids or set(),
                comp_meta=comp_meta,
                comp_pools=comp_pools,
                comp_teams=comp_teams,
                comp_clubs=comp_clubs,
                now_utc=now_utc,
            )
            _safe_insert(self.session, CompetitionStatisticsModel, comp_rows, max_rows=1000)
            counts["competition_statistics"] = len(comp_rows)

            ent_season_rows, ent_rows = self._rollup_entity_stats_from_pools(
                target_entity_ids or set(),
                pool_meta=pool_meta,
                ent_season_comps=ent_season_comps,
                ent_season_pools=ent_season_pools,
                ent_season_teams=ent_season_teams,
                ent_season_clubs=ent_season_clubs,
                now_utc=now_utc,
            )
            _safe_insert(self.session, EntitySeasonStatisticsModel, ent_season_rows, max_rows=1000)
            counts["entity_season_statistics"] = len(ent_season_rows)
            _safe_insert(self.session, EntityStatisticsModel, ent_rows, max_rows=1000)
            counts["entity_statistics"] = len(ent_rows)
            return counts

        comp_rows: list[dict[str, Any]] = []
        for cid_comp, st in comp_acc.items():
            if target_comp_ids is not None and cid_comp not in target_comp_ids:
                continue
            sid = comp_meta[cid_comp][0]
            comp_rows.append(
                {
                    "competition_id": cid_comp,
                    "season_id": sid,
                    "pools_count": len(comp_pools.get(cid_comp, ())),
                    "teams_count": len(comp_teams.get(cid_comp, ())),
                    "clubs_count": len(comp_clubs.get(cid_comp, ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "tiebreak_matches": st["tiebreaks"],
                    "unique_players": len(st["players"]),
                    "metrics": {
                        "forfeits_count": st["forfeits"],
                        "total_points": st["total_points"],
                        "avg_duration_minutes": (
                            round(st["duration_sum"] / st["duration_cnt"], 1) if st["duration_cnt"] > 0 else None
                        ),
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "close_sets_pct": _pct(st["close_sets"], st["total_sets"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "avg_service_run": (
                            round(st["serves_attempted"] / st["service_turns"], 2) if st["service_turns"] > 0 else None
                        ),
                        "max_service_run": st["max_service_run"],
                        "max_bp_run": st["max_bp_run"],
                        "valid_flow_matches": st["valid_flow_matches"],
                        "set_points_saved_pct": _pct(st["set_points_saved"], st["set_points_faced"]),
                        "match_points_saved_pct": _pct(st["match_points_saved"], st["match_points_faced"]),
                        "score_distribution": dict(sorted(st["score_dist"].items())),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(comp_rows, 400):
            self.session.execute(insert(CompetitionStatisticsModel), list(chunk))
        counts["competition_statistics"] = len(comp_rows)

        ent_season_rows: list[dict[str, Any]] = []
        ent_seasons_seen: dict[int, set[int]] = defaultdict(set)
        ent_all_comps: dict[int, set[int]] = defaultdict(set)
        ent_all_pools: dict[int, set[int]] = defaultdict(set)
        ent_all_teams: dict[int, set[int]] = defaultdict(set)
        ent_all_clubs: dict[int, set[int]] = defaultdict(set)

        for (eid, sid), st in ent_season_acc.items():
            ent_seasons_seen[eid].add(sid)
            ent_all_comps[eid].update(ent_season_comps.get((eid, sid), ()))
            ent_all_pools[eid].update(ent_season_pools.get((eid, sid), ()))
            ent_all_teams[eid].update(ent_season_teams.get((eid, sid), ()))
            ent_all_clubs[eid].update(ent_season_clubs.get((eid, sid), ()))
            if target_entity_ids is not None and eid not in target_entity_ids:
                continue
            ent_season_rows.append(
                {
                    "entity_id": eid,
                    "season_id": sid,
                    "competitions_count": len(ent_season_comps.get((eid, sid), ())),
                    "pools_count": len(ent_season_pools.get((eid, sid), ())),
                    "clubs_count": len(ent_season_clubs.get((eid, sid), ())),
                    "teams_count": len(ent_season_teams.get((eid, sid), ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "unique_players": len(st["players"]),
                    "metrics": {
                        "tiebreak_matches": st["tiebreaks"],
                        "forfeits_count": st["forfeits"],
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "max_service_run": st["max_service_run"],
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        for chunk in _chunks(ent_season_rows, 400):
            self.session.execute(insert(EntitySeasonStatisticsModel), list(chunk))
        counts["entity_season_statistics"] = len(ent_season_rows)

        ent_rows: list[dict[str, Any]] = []
        for eid, st in ent_all_acc.items():
            if target_entity_ids is not None and eid not in target_entity_ids:
                continue
            ent_rows.append(
                {
                    "entity_id": eid,
                    "seasons_count": len(ent_seasons_seen.get(eid, ())),
                    "competitions_count": len(ent_all_comps.get(eid, ())),
                    "pools_count": len(ent_all_pools.get(eid, ())),
                    "clubs_count": len(ent_all_clubs.get(eid, ())),
                    "teams_count": len(ent_all_teams.get(eid, ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "unique_players": len(st["players"]),
                    "metrics": {
                        "tiebreak_matches": st["tiebreaks"],
                        "forfeits_count": st["forfeits"],
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "max_service_run": st["max_service_run"],
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        _safe_insert(self.session, EntityStatisticsModel, ent_rows, max_rows=1000)
        counts["entity_statistics"] = len(ent_rows)
        _mark_agg(9, "agrégations terminées", "org_stats")

        return counts

    def _rollup_competition_stats_from_pools(
        self,
        target_comp_ids: set[int],
        *,
        comp_meta: dict[int, tuple[int, int]],
        comp_pools: dict[int, set[int]],
        comp_teams: dict[int, set[int]],
        comp_clubs: dict[int, set[int]],
        now_utc: datetime,
    ) -> list[dict[str, Any]]:
        if not target_comp_ids:
            return []

        unique_players_by_comp: dict[int, int] = {}
        for ch in chunked(target_comp_ids):
            for cid, cnt in self.session.execute(
                select(MatchModel.competition_id, func.count(func.distinct(PlayerMatchStatisticsModel.person_id)))
                .join(MatchModel, PlayerMatchStatisticsModel.match_id == MatchModel.id)
                .where(MatchModel.competition_id.in_(ch))
                .group_by(MatchModel.competition_id)
            ):
                unique_players_by_comp[int(cid)] = int(cnt or 0)

        acc: dict[int, dict[str, Any]] = {}
        for ch in chunked(target_comp_ids):
            for ps, cid_comp in self.session.execute(
                select(PoolStatisticsModel, PoolModel.competition_id)
                .join(PoolModel, PoolStatisticsModel.pool_id == PoolModel.id)
                .where(PoolModel.competition_id.in_(ch))
            ):
                st = acc.setdefault(
                    int(cid_comp),
                    {
                        "matches_total": 0,
                        "matches_played": 0,
                        "fdme_count": 0,
                        "tiebreaks": 0,
                        "forfeits": 0,
                        "total_points": 0,
                        "home_wins": 0,
                        "decided": 0,
                        "total_sets": 0,
                        "close_sets": 0,
                        "duration_sum": 0,
                        "duration_cnt": 0,
                        "service_turns": 0,
                        "serves_attempted": 0,
                        "break_points": 0,
                        "immediate_sideouts": 0,
                        "opp_service_turns": 0,
                        "max_service_run": 0,
                        "max_bp_run": 0,
                        "valid_flow_matches": 0,
                        "set_points_faced": 0,
                        "set_points_saved": 0,
                        "match_points_faced": 0,
                        "match_points_saved": 0,
                        "score_dist": defaultdict(int),
                    },
                )
                m: dict[str, Any] = ps.metrics or {}
                st["matches_total"] += ps.matches_total
                st["matches_played"] += ps.matches_played
                st["fdme_count"] += ps.fdme_count
                st["tiebreaks"] += ps.tiebreak_matches
                st["forfeits"] += ps.forfeits_count
                st["total_points"] += ps.total_points
                st["home_wins"] += int(m.get("home_wins", 0) or 0)
                st["decided"] += int(m.get("decided_matches", 0) or 0)
                st["total_sets"] += int(m.get("total_sets", 0) or 0)
                st["close_sets"] += int(m.get("close_sets", 0) or 0)
                st["duration_sum"] += int(m.get("duration_sum", 0) or 0)
                st["duration_cnt"] += int(m.get("duration_cnt", 0) or 0)
                st["service_turns"] += int(m.get("service_turns", 0) or 0)
                st["serves_attempted"] += int(m.get("serves_attempted", 0) or 0)
                st["break_points"] += int(m.get("break_points", 0) or 0)
                st["immediate_sideouts"] += int(m.get("immediate_sideouts", 0) or 0)
                st["opp_service_turns"] += int(m.get("opp_service_turns", 0) or 0)
                st["max_service_run"] = max(st["max_service_run"], int(m.get("max_service_run", 0) or 0))
                st["max_bp_run"] = max(st["max_bp_run"], int(m.get("max_bp_run", 0) or 0))
                st["valid_flow_matches"] += int(m.get("valid_flow_matches", 0) or 0)
                st["set_points_faced"] += int(m.get("set_points_faced", 0) or 0)
                st["set_points_saved"] += int(m.get("set_points_saved", 0) or 0)
                st["match_points_faced"] += int(m.get("match_points_faced", 0) or 0)
                st["match_points_saved"] += int(m.get("match_points_saved", 0) or 0)
                score_dist_raw: dict[str, Any] = cast(dict[str, Any], m.get("score_distribution") or {})
                for sk, sv in score_dist_raw.items():
                    st["score_dist"][str(sk)] += int(sv)

        out: list[dict[str, Any]] = []
        for cid_comp, st in acc.items():
            sid = comp_meta[cid_comp][0]
            out.append(
                {
                    "competition_id": cid_comp,
                    "season_id": sid,
                    "pools_count": len(comp_pools.get(cid_comp, ())),
                    "teams_count": len(comp_teams.get(cid_comp, ())),
                    "clubs_count": len(comp_clubs.get(cid_comp, ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "tiebreak_matches": st["tiebreaks"],
                    "unique_players": unique_players_by_comp.get(cid_comp, 0),
                    "metrics": {
                        "forfeits_count": st["forfeits"],
                        "total_points": st["total_points"],
                        "avg_duration_minutes": (
                            round(st["duration_sum"] / st["duration_cnt"], 1) if st["duration_cnt"] > 0 else None
                        ),
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "close_sets_pct": _pct(st["close_sets"], st["total_sets"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "avg_service_run": (
                            round(st["serves_attempted"] / st["service_turns"], 2) if st["service_turns"] > 0 else None
                        ),
                        "max_service_run": st["max_service_run"],
                        "max_bp_run": st["max_bp_run"],
                        "valid_flow_matches": st["valid_flow_matches"],
                        "set_points_saved_pct": _pct(st["set_points_saved"], st["set_points_faced"]),
                        "match_points_saved_pct": _pct(st["match_points_saved"], st["match_points_faced"]),
                        "score_distribution": dict(sorted(st["score_dist"].items())),
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        return out

    def _rollup_entity_stats_from_pools(
        self,
        target_entity_ids: set[int],
        *,
        pool_meta: dict[int, tuple[int, int, int]],
        ent_season_comps: dict[tuple[int, int], set[int]],
        ent_season_pools: dict[tuple[int, int], set[int]],
        ent_season_teams: dict[tuple[int, int], set[int]],
        ent_season_clubs: dict[tuple[int, int], set[int]],
        now_utc: datetime,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if not target_entity_ids:
            return [], []

        unique_players_es: dict[tuple[int, int], int] = {}
        unique_players_e: dict[int, int] = {}
        for ch in chunked(target_entity_ids):
            for oid, sid, cnt in self.session.execute(
                select(
                    MatchModel.organizer_id,
                    MatchModel.season_id,
                    func.count(func.distinct(PlayerMatchStatisticsModel.person_id)),
                )
                .join(MatchModel, PlayerMatchStatisticsModel.match_id == MatchModel.id)
                .where(MatchModel.organizer_id.in_(ch))
                .group_by(MatchModel.organizer_id, MatchModel.season_id)
            ):
                unique_players_es[(int(oid), int(sid))] = int(cnt or 0)
            for oid, cnt in self.session.execute(
                select(
                    MatchModel.organizer_id,
                    func.count(func.distinct(PlayerMatchStatisticsModel.person_id)),
                )
                .join(MatchModel, PlayerMatchStatisticsModel.match_id == MatchModel.id)
                .where(MatchModel.organizer_id.in_(ch))
                .group_by(MatchModel.organizer_id)
            ):
                unique_players_e[int(oid)] = int(cnt or 0)

        def _empty_ent() -> dict[str, Any]:
            return {
                "matches_total": 0,
                "matches_played": 0,
                "fdme_count": 0,
                "tiebreaks": 0,
                "forfeits": 0,
                "home_wins": 0,
                "decided": 0,
                "break_points": 0,
                "serves_attempted": 0,
                "immediate_sideouts": 0,
                "opp_service_turns": 0,
                "max_service_run": 0,
            }

        es_acc: dict[tuple[int, int], dict[str, Any]] = defaultdict(_empty_ent)
        e_acc: dict[int, dict[str, Any]] = defaultdict(_empty_ent)

        for ch in chunked(target_entity_ids):
            for ps, oid, sid in self.session.execute(
                select(PoolStatisticsModel, PoolModel.organizer_id, PoolModel.season_id)
                .join(PoolModel, PoolStatisticsModel.pool_id == PoolModel.id)
                .where(PoolModel.organizer_id.in_(ch))
            ):
                m: dict[str, Any] = ps.metrics or {}
                for target in (es_acc[(int(oid), int(sid))], e_acc[int(oid)]):
                    target["matches_total"] += ps.matches_total
                    target["matches_played"] += ps.matches_played
                    target["fdme_count"] += ps.fdme_count
                    target["tiebreaks"] += ps.tiebreak_matches
                    target["forfeits"] += ps.forfeits_count
                    target["home_wins"] += int(m.get("home_wins", 0) or 0)
                    target["decided"] += int(m.get("decided_matches", 0) or 0)
                    target["break_points"] += int(m.get("break_points", 0) or 0)
                    target["serves_attempted"] += int(m.get("serves_attempted", 0) or 0)
                    target["immediate_sideouts"] += int(m.get("immediate_sideouts", 0) or 0)
                    target["opp_service_turns"] += int(m.get("opp_service_turns", 0) or 0)
                    target["max_service_run"] = max(target["max_service_run"], int(m.get("max_service_run", 0) or 0))

        ent_seasons_seen: dict[int, set[int]] = defaultdict(set)
        ent_all_comps: dict[int, set[int]] = defaultdict(set)
        ent_all_pools: dict[int, set[int]] = defaultdict(set)
        ent_all_teams: dict[int, set[int]] = defaultdict(set)
        ent_all_clubs: dict[int, set[int]] = defaultdict(set)
        es_rows: list[dict[str, Any]] = []

        for (eid, sid), st in es_acc.items():
            ent_seasons_seen[eid].add(sid)
            ent_all_comps[eid].update(ent_season_comps.get((eid, sid), ()))
            ent_all_pools[eid].update(ent_season_pools.get((eid, sid), ()))
            ent_all_teams[eid].update(ent_season_teams.get((eid, sid), ()))
            ent_all_clubs[eid].update(ent_season_clubs.get((eid, sid), ()))
            es_rows.append(
                {
                    "entity_id": eid,
                    "season_id": sid,
                    "competitions_count": len(ent_season_comps.get((eid, sid), ())),
                    "pools_count": len(ent_season_pools.get((eid, sid), ())),
                    "clubs_count": len(ent_season_clubs.get((eid, sid), ())),
                    "teams_count": len(ent_season_teams.get((eid, sid), ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "unique_players": unique_players_es.get((eid, sid), 0),
                    "metrics": {
                        "tiebreak_matches": st["tiebreaks"],
                        "forfeits_count": st["forfeits"],
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "max_service_run": st["max_service_run"],
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )

        e_rows: list[dict[str, Any]] = []
        for eid, st in e_acc.items():
            e_rows.append(
                {
                    "entity_id": eid,
                    "seasons_count": len(ent_seasons_seen.get(eid, ())),
                    "competitions_count": len(ent_all_comps.get(eid, ())),
                    "pools_count": len(ent_all_pools.get(eid, ())),
                    "clubs_count": len(ent_all_clubs.get(eid, ())),
                    "teams_count": len(ent_all_teams.get(eid, ())),
                    "matches_total": st["matches_total"],
                    "matches_played": st["matches_played"],
                    "fdme_count": st["fdme_count"],
                    "unique_players": unique_players_e.get(eid, 0),
                    "metrics": {
                        "tiebreak_matches": st["tiebreaks"],
                        "forfeits_count": st["forfeits"],
                        "fdme_coverage_pct": _pct(st["fdme_count"], st["matches_played"]),
                        "home_win_pct": _pct(st["home_wins"], st["decided"]),
                        "tiebreak_pct": _pct(st["tiebreaks"], st["matches_played"]),
                        "avg_break_point_pct": _pct(st["break_points"], st["serves_attempted"]),
                        "avg_immediate_sideout_pct": _pct(st["immediate_sideouts"], st["opp_service_turns"]),
                        "max_service_run": st["max_service_run"],
                    },
                    "statistics_version": STATISTICS_VERSION,
                    "computed_at": now_utc,
                }
            )
        return es_rows, e_rows
