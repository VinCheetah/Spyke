"""News (Actualités) generation engine with criteria registry and diversity selection."""

from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from spyke.application.news.registry import NEWS_CRITERIA_REGISTRY, get_criterion
from spyke.domain.enums import MatchStatus
from spyke.infrastructure.database.models.models import (
    ClubModel,
    DatabaseFacetStateModel,
    MatchModel,
    MatchSetModel,
    MatchStatisticsModel,
    NewsItemModel,
    PersonModel,
    PlayerMatchStatisticsModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
)
from spyke.infrastructure.database.session import chunked

NEWS_VERSION = "2026.1"


@dataclass(slots=True)
class _CandidateNews:
    criterion_code: str
    category: str
    entity_scope: str
    title: str
    headline: str
    summary: str
    highlight_value: str
    route: str
    score: float
    event_date: date | None
    match_id: int | None = None
    club_id: int | None = None
    extra_club_id: int | None = None
    team_season_id: int | None = None
    person_id: int | None = None
    pool_id: int | None = None
    echelon: str | None = None
    gender: str | None = None
    metadata_json: dict[str, Any] = field(default_factory=lambda: dict[str, Any]())


ProgressCallback = Callable[[str, int, int, str], None]


@dataclass(slots=True)
class NewsDigestReport:
    """Telemetry returned by ``NewsGenerationService.compute_recent_news``."""

    window_start: date | None
    window_end: date | None
    matches_scanned: int
    candidates_found: int
    items_selected: int
    duration_s: float
    by_category: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    by_criterion: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    stage_timings: dict[str, float] = field(default_factory=lambda: dict[str, float]())


class NewsGenerationService:
    """Scans the most recent 1–2 weeks of played matches to curate diverse highlights."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _resolve_anchor_window(
        self,
        *,
        window_days: int,
        reference_date: date | None,
    ) -> tuple[date | None, date | None]:
        cutoff = reference_date or date.today()
        anchor = self.session.scalar(
            select(func.max(MatchModel.scheduled_date)).where(
                MatchModel.status == MatchStatus.PLAYED,
                MatchModel.scheduled_date.is_not(None),
                MatchModel.scheduled_date <= cutoff,
            )
        )
        if anchor is None:
            anchor = self.session.scalar(
                select(func.max(MatchModel.scheduled_date)).where(
                    MatchModel.status == MatchStatus.PLAYED,
                    MatchModel.scheduled_date.is_not(None),
                )
            )
        if anchor is None:
            return None, None
        start = anchor - timedelta(days=max(1, window_days - 1))
        return start, anchor

    def compute_recent_news(
        self,
        *,
        window_days: int = 14,
        max_items: int = 24,
        reference_date: date | None = None,
        criteria_filter: Sequence[str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> NewsDigestReport:
        """Detect remarkable recent facts across matches, sets, teams, clubs, and players."""
        t0 = time.perf_counter()
        stage_timings: dict[str, float] = {}
        _step_t = t0
        now_utc = datetime.now(UTC)

        def _mark(step_idx: int, label: str, prev_key: str | None = None) -> None:
            nonlocal _step_t
            now_t = time.perf_counter()
            if prev_key is not None:
                stage_timings[prev_key] = round(now_t - _step_t, 3)
            _step_t = now_t
            if on_progress is not None:
                on_progress("news", step_idx, 7, label)

        _mark(0, "fenêtre temporelle")

        enabled_codes = {c.code for c in NEWS_CRITERIA_REGISTRY if c.enabled}
        if criteria_filter:
            allowed = {code.strip().upper() for code in criteria_filter}
            enabled_codes &= allowed

        window_start, window_end = self._resolve_anchor_window(
            window_days=window_days,
            reference_date=reference_date,
        )
        if window_start is None or window_end is None:
            self.session.execute(delete(NewsItemModel))
            self._save_facet_state(now_utc, time.perf_counter() - t0, 0, 0, None, None, {}, {})
            self.session.flush()
            return NewsDigestReport(
                window_start=None,
                window_end=None,
                matches_scanned=0,
                candidates_found=0,
                items_selected=0,
                duration_s=time.perf_counter() - t0,
            )

        # Load all played matches in [window_start, window_end] as lightweight Core rows
        match_rows = self.session.execute(
            select(
                MatchModel.id,
                MatchModel.code,
                MatchModel.scheduled_date,
                MatchModel.season_id,
                MatchModel.pool_id,
                MatchModel.home_team_id,
                MatchModel.away_team_id,
                MatchModel.winner_team_id,
                MatchModel.home_sets,
                MatchModel.away_sets,
                MatchModel.home_total_points,
                MatchModel.away_total_points,
                MatchModel.duration_minutes,
                MatchModel.has_fdme,
                PoolModel.code.label("pool_code"),
                PoolModel.name.label("pool_name"),
                PoolModel.division.label("division"),
                PoolModel.category.label("category"),
                PoolModel.gender.label("gender"),
                PoolModel.echelon.label("echelon"),
                SeasonModel.code.label("season_code"),
                MatchStatisticsModel.total_rallies,
                MatchStatisticsModel.max_service_run,
                MatchStatisticsModel.lead_changes,
                MatchStatisticsModel.ties_count,
                MatchStatisticsModel.tiebreak_played,
                MatchStatisticsModel.comeback_match,
                MatchStatisticsModel.metrics.label("ms_metrics"),
            )
            .join(PoolModel, MatchModel.pool_id == PoolModel.id)
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .outerjoin(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
            .where(
                MatchModel.status == MatchStatus.PLAYED,
                MatchModel.scheduled_date.is_not(None),
                MatchModel.scheduled_date >= window_start,
                MatchModel.scheduled_date <= window_end,
            )
        ).all()

        if not match_rows:
            self.session.execute(delete(NewsItemModel))
            self._save_facet_state(now_utc, time.perf_counter() - t0, 0, 0, window_start, window_end, {}, {})
            self.session.flush()
            return NewsDigestReport(
                window_start=window_start,
                window_end=window_end,
                matches_scanned=0,
                candidates_found=0,
                items_selected=0,
                duration_s=time.perf_counter() - t0,
            )

        # Load involved TeamSeasons & Clubs
        ts_ids: set[int] = set()
        pool_ids: set[int] = set()
        match_ids: list[int] = []
        for r in match_rows:
            match_ids.append(r.id)
            pool_ids.add(r.pool_id)
            if r.home_team_id is not None:
                ts_ids.add(r.home_team_id)
            if r.away_team_id is not None:
                ts_ids.add(r.away_team_id)

        ts_info: dict[int, tuple[str, int | None, str | None]] = {}
        club_names: dict[int, tuple[str, str | None, list[str]]] = {}
        club_ids: set[int] = set()
        for ch in chunked(ts_ids):
            for ts_id, ts_name, cid in self.session.execute(
                select(TeamSeasonModel.id, TeamSeasonModel.name, TeamSeasonModel.club_id).where(
                    TeamSeasonModel.id.in_(ch)
                )
            ):
                ts_info[ts_id] = (ts_name, cid, None)
                if cid is not None:
                    club_ids.add(cid)

        for ch in chunked(club_ids):
            for cid, cname, ccity, ccolors in self.session.execute(
                select(ClubModel.id, ClubModel.name, ClubModel.city, ClubModel.colors).where(ClubModel.id.in_(ch))
            ):
                club_names[cid] = (cname, ccity, list(ccolors or []))

        candidates: list[_CandidateNews] = []
        match_by_id: dict[int, Any] = {r.id: r for r in match_rows}

        # ── 1. Match & Set-flow criteria ─────────────────────────────────────
        _mark(1, f"critères matchs ({len(match_rows):,} matchs)", "load_matches")
        for r in match_rows:
            h_name = ts_info[r.home_team_id][0] if r.home_team_id in ts_info else "Domicile"
            a_name = ts_info[r.away_team_id][0] if r.away_team_id in ts_info else "Extérieur"
            h_cid = ts_info[r.home_team_id][1] if r.home_team_id in ts_info else None
            a_cid = ts_info[r.away_team_id][1] if r.away_team_id in ts_info else None
            win_cid = (
                h_cid if r.winner_team_id == r.home_team_id else (a_cid if r.winner_team_id == r.away_team_id else None)
            )
            win_name = (
                h_name
                if r.winner_team_id == r.home_team_id
                else (a_name if r.winner_team_id == r.away_team_id else None)
            )
            lose_name = a_name if r.winner_team_id == r.home_team_id else h_name
            ech_val = r.echelon.value
            gen_val = r.gender.value
            div_val = r.division.value
            ms_m = cast(dict[str, Any], r.ms_metrics or {})

            # MATCH_COMEBACK_0_2
            if "MATCH_COMEBACK_0_2" in enabled_codes and ms_m.get("comeback_from_0_2") and win_name:
                crit = get_criterion("MATCH_COMEBACK_0_2")
                assert crit is not None
                total_pts = int(r.total_rallies or ((r.home_total_points or 0) + (r.away_total_points or 0)))
                candidates.append(
                    _CandidateNews(
                        criterion_code=crit.code,
                        category=crit.category,
                        entity_scope=crit.entity_scope,
                        title="Remontada 0–2 → 3–2",
                        headline=f"{win_name} renverse {lose_name} après avoir été mené 0–2",
                        summary=f"{r.pool_code} ({div_val}) · Victoire 3–2 en {total_pts} échanges.",
                        highlight_value="3–2 (0–2)",
                        route=f"/matches/{r.id}",
                        score=crit.base_priority * (1.0 + min(0.4, total_pts / 600.0)),
                        event_date=r.scheduled_date,
                        match_id=r.id,
                        club_id=win_cid,
                        extra_club_id=a_cid if win_cid == h_cid else h_cid,
                        team_season_id=r.winner_team_id,
                        pool_id=r.pool_id,
                        echelon=ech_val,
                        gender=gen_val,
                        metadata_json={"division": div_val, "pool_code": r.pool_code, "season": r.season_code},
                    )
                )

            # MATCH_MARATHON
            if "MATCH_MARATHON" in enabled_codes:
                crit = get_criterion("MATCH_MARATHON")
                assert crit is not None
                min_dur = int(crit.thresholds["min_duration_minutes"])
                max_dur = int(crit.thresholds["max_valid_duration_minutes"])
                min_ral = int(crit.thresholds["min_total_rallies"])
                dur = r.duration_minutes if r.duration_minutes and r.duration_minutes <= max_dur else None
                ral = int(r.total_rallies or ((r.home_total_points or 0) + (r.away_total_points or 0)))
                if (dur is not None and dur >= min_dur) or ral >= min_ral:
                    intensity = max((dur or 0) / min_dur, ral / min_ral)
                    val_str = f"{dur} min" if dur else f"{ral} pts"
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Match marathon",
                            headline=f"Bataille XXL entre {h_name} et {a_name} ({r.home_sets}–{r.away_sets})",
                            summary=f"{r.pool_code} ({div_val}) · {val_str} · {ral} échanges au total.",
                            highlight_value=val_str,
                            route=f"/matches/{r.id}",
                            score=crit.base_priority * min(1.5, intensity),
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=win_cid or h_cid,
                            extra_club_id=a_cid if (win_cid or h_cid) == h_cid else h_cid,
                            team_season_id=r.winner_team_id,
                            pool_id=r.pool_id,
                            echelon=ech_val,
                            gender=gen_val,
                            metadata_json={"division": div_val, "pool_code": r.pool_code, "rallies": ral},
                        )
                    )

            # MATCH_ULTRA_TIGHT
            if "MATCH_ULTRA_TIGHT" in enabled_codes and r.tiebreak_played:
                crit = get_criterion("MATCH_ULTRA_TIGHT")
                assert crit is not None
                hp = r.home_total_points or 0
                ap = r.away_total_points or 0
                ral = int(r.total_rallies or (hp + ap))
                if (
                    hp > 0
                    and ap > 0
                    and abs(hp - ap) <= int(crit.thresholds["max_total_point_diff"])
                    and ral >= int(crit.thresholds["min_total_rallies"])
                ):
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Duel au couteau",
                            headline=f"{h_name} vs {a_name} séparés par {abs(hp - ap)} pt(s) sur 5 sets",
                            summary=(
                                f"{r.pool_code} ({div_val}) · Score final {r.home_sets}–{r.away_sets} ({hp}–{ap} pts)."
                            ),
                            highlight_value=f"{hp}–{ap} pts",
                            route=f"/matches/{r.id}",
                            score=crit.base_priority * (1.0 + (ral - 180) / 100.0),
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=win_cid or h_cid,
                            team_season_id=r.winner_team_id,
                            pool_id=r.pool_id,
                            echelon=ech_val,
                            gender=gen_val,
                            metadata_json={"division": div_val, "pool_code": r.pool_code},
                        )
                    )

            # MATCH_ROLLERCOASTER
            if "MATCH_ROLLERCOASTER" in enabled_codes:
                crit = get_criterion("MATCH_ROLLERCOASTER")
                assert crit is not None
                lc = int(r.lead_changes or 0)
                ties = int(r.ties_count or 0)
                if lc >= int(crit.thresholds["min_lead_changes"]) and ties >= int(crit.thresholds["min_ties"]):
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Chassé-croisé haletant",
                            headline=f"{lc} changements de leader entre {h_name} et {a_name}",
                            summary=(
                                f"{r.pool_code} ({div_val}) · {ties} égalités sur la rencontre "
                                f"({r.home_sets}–{r.away_sets})."
                            ),
                            highlight_value=f"{lc} bascules",
                            route=f"/matches/{r.id}",
                            score=crit.base_priority * min(1.5, lc / 22.0),
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=win_cid or h_cid,
                            team_season_id=r.winner_team_id,
                            pool_id=r.pool_id,
                            echelon=ech_val,
                            gender=gen_val,
                            metadata_json={"division": div_val, "pool_code": r.pool_code},
                        )
                    )

            # TEAM_CLUTCH_COMEBACK_SET
            if "TEAM_CLUTCH_COMEBACK_SET" in enabled_codes and ms_m.get("sets"):
                crit = get_criterion("TEAM_CLUTCH_COMEBACK_SET")
                assert crit is not None
                min_def = int(crit.thresholds["min_deficit_overcome"])
                best_def = 0
                best_set_info: dict[str, Any] | None = None
                for s_dict in cast(list[dict[str, Any]], ms_m.get("sets") or []):
                    d_over = int(s_dict.get("max_deficit_overcome_winner", 0) or 0)
                    if d_over >= min_def and d_over > best_def:
                        best_def = d_over
                        best_set_info = s_dict
                if best_set_info is not None:
                    w_side = best_set_info.get("winner_side")
                    set_w_name = h_name if w_side == "HOME" else (a_name if w_side == "AWAY" else win_name or h_name)
                    set_w_cid = h_cid if w_side == "HOME" else (a_cid if w_side == "AWAY" else win_cid)
                    set_w_tid = (
                        r.home_team_id
                        if w_side == "HOME"
                        else (r.away_team_id if w_side == "AWAY" else r.winner_team_id)
                    )
                    sc_txt = f"{best_set_info.get('home_score')}–{best_set_info.get('away_score')}"
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Remontée dans un set",
                            headline=(
                                f"{set_w_name} remonte un déficit de {best_def} pts "
                                f"au set {best_set_info.get('set_number')}"
                            ),
                            summary=(
                                f"{r.pool_code} ({div_val}) · Set remporté {sc_txt} "
                                f"contre {a_name if w_side == 'HOME' else h_name}."
                            ),
                            highlight_value=f"-{best_def} pts remontés",
                            route=f"/matches/{r.id}",
                            score=crit.base_priority * min(1.5, best_def / 6.0),
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=set_w_cid,
                            team_season_id=set_w_tid,
                            pool_id=r.pool_id,
                            echelon=ech_val,
                            gender=gen_val,
                            metadata_json={"division": div_val, "pool_code": r.pool_code},
                        )
                    )

        # ── 2. SET_MARATHON_OVERTIME ─────────────────────────────────────────
        _mark(2, "critères sets", "match_criteria")
        if "SET_MARATHON_OVERTIME" in enabled_codes:
            crit = get_criterion("SET_MARATHON_OVERTIME")
            assert crit is not None
            min_reg = int(crit.thresholds["min_regular_set_max"])
            min_tb = int(crit.thresholds["min_tiebreak_max"])
            for ch in chunked(match_ids):
                for srow in self.session.execute(
                    select(
                        MatchSetModel.match_id,
                        MatchSetModel.number,
                        MatchSetModel.home_score,
                        MatchSetModel.away_score,
                    ).where(MatchSetModel.match_id.in_(ch))
                ):
                    hi = max(srow.home_score, srow.away_score)
                    lo = min(srow.home_score, srow.away_score)
                    if hi - lo != 2:
                        continue
                    is_tb_ot = srow.number == 5 and hi >= min_tb
                    is_reg_ot = srow.number < 5 and hi >= min_reg
                    if not (is_tb_ot or is_reg_ot):
                        continue
                    r = match_by_id[srow.match_id]
                    h_name = ts_info[r.home_team_id][0] if r.home_team_id in ts_info else "Domicile"
                    a_name = ts_info[r.away_team_id][0] if r.away_team_id in ts_info else "Extérieur"
                    h_cid = ts_info[r.home_team_id][1] if r.home_team_id in ts_info else None
                    a_cid = ts_info[r.away_team_id][1] if r.away_team_id in ts_info else None
                    intensity = (hi / min_tb) if is_tb_ot else (hi / min_reg)
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Set aux prolongations",
                            headline=(
                                f"Set {srow.number} interminable ({srow.home_score}–{srow.away_score}) "
                                f"entre {h_name} et {a_name}"
                            ),
                            summary=f"{r.pool_code} ({r.division.value}) · Score final {r.home_sets}–{r.away_sets}.",
                            highlight_value=f"{srow.home_score}–{srow.away_score}",
                            route=f"/matches/{r.id}",
                            score=crit.base_priority * min(1.6, intensity),
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=h_cid or a_cid,
                            extra_club_id=a_cid,
                            pool_id=r.pool_id,
                            echelon=r.echelon.value,
                            gender=r.gender.value,
                            metadata_json={"set_number": srow.number, "pool_code": r.pool_code},
                        )
                    )

        # ── 3. UPSET_STANDINGS & TEAM_WIN_STREAK ─────────────────────────────
        _mark(3, "surprises & séries équipes", "set_criteria")
        if "UPSET_STANDINGS" in enabled_codes or "TEAM_WIN_STREAK" in enabled_codes:
            pool_standings: dict[int, dict[int, tuple[int, int, int]]] = defaultdict(dict)
            pool_sizes: dict[int, int] = defaultdict(int)
            team_streaks: dict[int, int] = {}

            for ch in chunked(pool_ids):
                rows = self.session.execute(
                    select(
                        TeamSeasonModel.id,
                        TeamSeasonModel.pool_id,
                        TeamSeasonStatisticsModel.matches_played,
                        TeamSeasonStatisticsModel.wins,
                        TeamSeasonStatisticsModel.sets_won,
                        TeamSeasonStatisticsModel.sets_lost,
                        TeamSeasonStatisticsModel.points_for,
                        TeamSeasonStatisticsModel.points_against,
                        TeamSeasonStatisticsModel.metrics,
                    )
                    .join(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
                    .where(TeamSeasonModel.pool_id.in_(ch))
                ).all()
                grouped: dict[int, list[tuple[int, int, int, int, int, int]]] = defaultdict(list)
                for ts_id, p_id, mj, w, sw, sl, pf, pa, t_metrics in rows:
                    tm = t_metrics or {}
                    rpts = int(tm.get("ranking_points", w * 3) or 0)
                    grouped[p_id].append((ts_id, rpts, w, sw - sl, pf - pa, mj))
                    if ts_id in ts_ids:
                        team_streaks[ts_id] = int(tm.get("current_win_streak", 0) or 0)

                for p_id, items in grouped.items():
                    items.sort(key=lambda x: (-x[1], -x[2], -x[3], -x[4]))
                    pool_sizes[p_id] = len(items)
                    for rank_idx, (ts_id, rpts, _w, _sd, _pd, mj) in enumerate(items, start=1):
                        pool_standings[p_id][ts_id] = (rank_idx, rpts, mj)

            if "UPSET_STANDINGS" in enabled_codes:
                crit = get_criterion("UPSET_STANDINGS")
                assert crit is not None
                min_mj = int(crit.thresholds["min_pool_matches"])
                max_opp_rank = int(crit.thresholds["max_winner_opp_rank"])
                min_gap = int(crit.thresholds["min_rank_gap"])
                for r in match_rows:
                    if r.winner_team_id is None or r.home_team_id is None or r.away_team_id is None:
                        continue
                    loser_id = r.away_team_id if r.winner_team_id == r.home_team_id else r.home_team_id
                    st_map = pool_standings.get(r.pool_id, {})
                    w_info = st_map.get(r.winner_team_id)
                    l_info = st_map.get(loser_id)
                    p_size = pool_sizes.get(r.pool_id, 0)
                    if not w_info or not l_info or p_size < 6:
                        continue
                    w_rank, _w_pts, w_mj = w_info
                    l_rank, _l_pts, l_mj = l_info
                    rank_gap = w_rank - l_rank
                    if w_mj >= min_mj and l_mj >= min_mj and l_rank <= max_opp_rank and rank_gap >= min_gap:
                        w_name = ts_info[r.winner_team_id][0] if r.winner_team_id in ts_info else "Équipe"
                        l_name = ts_info[loser_id][0] if loser_id in ts_info else "Leader"
                        w_cid = ts_info[r.winner_team_id][1] if r.winner_team_id in ts_info else None
                        away_bonus = " à l'extérieur" if r.winner_team_id == r.away_team_id else ""
                        candidates.append(
                            _CandidateNews(
                                criterion_code=crit.code,
                                category=crit.category,
                                entity_scope=crit.entity_scope,
                                title="Surprise du classement",
                                headline=f"{w_name} ({w_rank}e) fait tomber {l_name} ({l_rank}e){away_bonus}",
                                summary=(
                                    f"{r.pool_code} ({r.division.value}) · Victoire {r.home_sets}–{r.away_sets} "
                                    "face au haut de tableau."
                                ),
                                highlight_value=f"{w_rank}e bat {l_rank}e",
                                route=f"/matches/{r.id}",
                                score=crit.base_priority
                                * (1.0 + (rank_gap - min_gap) * 0.1 + (0.12 if l_rank == 1 else 0.0)),
                                event_date=r.scheduled_date,
                                match_id=r.id,
                                club_id=w_cid,
                                team_season_id=r.winner_team_id,
                                pool_id=r.pool_id,
                                echelon=r.echelon.value,
                                gender=r.gender.value,
                                metadata_json={"winner_rank": w_rank, "loser_rank": l_rank, "pool_size": p_size},
                            )
                        )

            if "TEAM_WIN_STREAK" in enabled_codes:
                crit = get_criterion("TEAM_WIN_STREAK")
                assert crit is not None
                min_st = int(crit.thresholds["min_streak"])
                latest_team_match: dict[int, Any] = {}
                for r in match_rows:
                    if r.winner_team_id is not None:
                        prev = latest_team_match.get(r.winner_team_id)
                        if prev is None or (
                            r.scheduled_date and (prev.scheduled_date is None or r.scheduled_date > prev.scheduled_date)
                        ):
                            latest_team_match[r.winner_team_id] = r
                for tid, streak in team_streaks.items():
                    if streak < min_st or tid not in latest_team_match:
                        continue
                    r = latest_team_match[tid]
                    t_name, cid, _ = ts_info[tid]
                    rank_tuple = pool_standings.get(r.pool_id, {}).get(tid)
                    rank_txt = f" · {rank_tuple[0]}e de {r.pool_code}" if rank_tuple else f" · {r.pool_code}"
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Série d'invincibilité",
                            headline=f"{t_name} enchaîne une {streak}e victoire consécutive",
                            summary=f"{r.division.value}{rank_txt} ({r.season_code}).",
                            highlight_value=f"{streak} V de suite",
                            route=f"/teams/{tid}",
                            score=crit.base_priority * min(1.55, streak / float(min_st)),
                            event_date=r.scheduled_date,
                            match_id=None,
                            club_id=cid,
                            team_season_id=tid,
                            pool_id=r.pool_id,
                            echelon=r.echelon.value,
                            gender=r.gender.value,
                            metadata_json={"streak": streak, "pool_code": r.pool_code},
                        )
                    )

        # ── 4. Club weekend / wave criteria ──────────────────────────────────
        _mark(4, "performances clubs", "standings_criteria")
        if "CLUB_PERFECT_WEEKEND" in enabled_codes or "CLUB_WINNING_WAVE" in enabled_codes:
            club_perf: dict[int, dict[str, Any]] = defaultdict(
                lambda: {
                    "played": 0,
                    "wins": 0,
                    "losses": 0,
                    "teams": set(),
                    "last_date": None,
                    "echelons": Counter(),
                }
            )
            for r in match_rows:
                if r.winner_team_id is None:
                    continue
                for tid in (r.home_team_id, r.away_team_id):
                    if tid is None or tid not in ts_info:
                        continue
                    cid = ts_info[tid][1]
                    if cid is None:
                        continue
                    cp = club_perf[cid]
                    cp["played"] += 1
                    cp["teams"].add(tid)
                    cp["echelons"][r.echelon.value] += 1
                    if r.winner_team_id == tid:
                        cp["wins"] += 1
                    else:
                        cp["losses"] += 1
                    if r.scheduled_date and (cp["last_date"] is None or r.scheduled_date > cp["last_date"]):
                        cp["last_date"] = r.scheduled_date

            c_perf = get_criterion("CLUB_PERFECT_WEEKEND")
            c_wave = get_criterion("CLUB_WINNING_WAVE")
            for cid, cp in club_perf.items():
                if cid not in club_names:
                    continue
                cname, ccity, _ = club_names[cid]
                win_pct = (cp["wins"] / cp["played"] * 100.0) if cp["played"] > 0 else 0.0
                top_ech = cp["echelons"].most_common(1)[0][0] if cp["echelons"] else None
                city_txt = f" ({ccity})" if ccity else ""

                if (
                    "CLUB_PERFECT_WEEKEND" in enabled_codes
                    and c_perf is not None
                    and cp["played"] >= int(c_perf.thresholds["min_matches"])
                    and cp["losses"] == 0
                ):
                    candidates.append(
                        _CandidateNews(
                            criterion_code=c_perf.code,
                            category=c_perf.category,
                            entity_scope=c_perf.entity_scope,
                            title="Carton plein du club",
                            headline=f"{cname}{city_txt} : {cp['wins']}/{cp['played']} victoires sur la quinzaine",
                            summary=f"100 % de réussite sur {len(cp['teams'])} équipe(s) engagée(s).",
                            highlight_value=f"{cp['wins']}/{cp['played']} V (100%)",
                            route=f"/clubs/{cid}",
                            score=c_perf.base_priority * (1.0 + math.log1p(cp["wins"] - 3) * 0.2),
                            event_date=cp["last_date"],
                            club_id=cid,
                            echelon=top_ech,
                            metadata_json={"wins": cp["wins"], "played": cp["played"], "teams": len(cp["teams"])},
                        )
                    )
                elif (
                    "CLUB_WINNING_WAVE" in enabled_codes
                    and c_wave is not None
                    and cp["wins"] >= int(c_wave.thresholds["min_wins"])
                    and win_pct >= float(c_wave.thresholds["min_win_pct"])
                ):
                    candidates.append(
                        _CandidateNews(
                            criterion_code=c_wave.code,
                            category=c_wave.category,
                            entity_scope=c_wave.entity_scope,
                            title="Club en grande forme",
                            headline=f"{cname}{city_txt} brille avec {cp['wins']} victoires en {cp['played']} matchs",
                            summary=f"{win_pct:.0f} % de succès toutes équipes confondues sur les dernières journées.",
                            highlight_value=f"{cp['wins']} V ({win_pct:.0f}%)",
                            route=f"/clubs/{cid}",
                            score=c_wave.base_priority * (1.0 + math.log1p(cp["wins"] - 5) * 0.15),
                            event_date=cp["last_date"],
                            club_id=cid,
                            echelon=top_ech,
                            metadata_json={"wins": cp["wins"], "played": cp["played"]},
                        )
                    )

        # ── 5. Player recent match performances & streaks ────────────────────
        _mark(5, "performances joueurs", "club_criteria")
        need_players = any(
            code in enabled_codes
            for code in ("PLAYER_SERVICE_RUN", "PLAYER_BREAK_POINTS_HAUL", "PLAYER_CLUTCH_MP", "PLAYER_WIN_STREAK")
        )
        if need_players:
            p_run_crit = get_criterion("PLAYER_SERVICE_RUN")
            p_bp_crit = get_criterion("PLAYER_BREAK_POINTS_HAUL")
            p_mp_crit = get_criterion("PLAYER_CLUTCH_MP")

            winning_players_recent: dict[int, tuple[int, int, date | None, int]] = {}
            player_ids_needed: set[int] = set()
            raw_player_candidates: list[tuple[str, float, Any]] = []

            for ch in chunked(match_ids):
                for pms in self.session.execute(
                    select(
                        PlayerMatchStatisticsModel.match_id,
                        PlayerMatchStatisticsModel.team_season_id,
                        PlayerMatchStatisticsModel.person_id,
                        PlayerMatchStatisticsModel.points_won_serving,
                        PlayerMatchStatisticsModel.max_service_run,
                        PlayerMatchStatisticsModel.metrics,
                    ).where(PlayerMatchStatisticsModel.match_id.in_(ch))
                ):
                    r = match_by_id[pms.match_id]
                    pm = cast(dict[str, Any], pms.metrics or {})
                    if r.winner_team_id is not None and r.winner_team_id == pms.team_season_id:
                        prev_wp = winning_players_recent.get(pms.person_id)
                        if prev_wp is None or (
                            r.scheduled_date and (prev_wp[2] is None or r.scheduled_date > prev_wp[2])
                        ):
                            winning_players_recent[pms.person_id] = (
                                r.season_id,
                                pms.team_season_id,
                                r.scheduled_date,
                                r.pool_id,
                            )

                    if "PLAYER_SERVICE_RUN" in enabled_codes and p_run_crit is not None:
                        min_run = int(p_run_crit.thresholds["min_service_run"])
                        if pms.max_service_run >= min_run:
                            player_ids_needed.add(pms.person_id)
                            raw_player_candidates.append(
                                (
                                    "PLAYER_SERVICE_RUN",
                                    p_run_crit.base_priority * min(1.6, pms.max_service_run / min_run),
                                    pms,
                                )
                            )

                    if "PLAYER_BREAK_POINTS_HAUL" in enabled_codes and p_bp_crit is not None:
                        bp_pct = float(pm.get("break_point_pct") or 0.0)
                        if pms.points_won_serving >= int(p_bp_crit.thresholds["min_break_points"]) and bp_pct >= float(
                            p_bp_crit.thresholds["min_bp_pct"]
                        ):
                            player_ids_needed.add(pms.person_id)
                            raw_player_candidates.append(
                                (
                                    "PLAYER_BREAK_POINTS_HAUL",
                                    p_bp_crit.base_priority * min(1.5, pms.points_won_serving / 12.0),
                                    pms,
                                )
                            )

                    if "PLAYER_CLUTCH_MP" in enabled_codes and p_mp_crit is not None:
                        mp_saved = int(pm.get("serves_under_mp_saved", 0) or 0)
                        if mp_saved >= int(p_mp_crit.thresholds["min_mp_saved"]) and pm.get("won_match") is True:
                            player_ids_needed.add(pms.person_id)
                            raw_player_candidates.append(
                                ("PLAYER_CLUTCH_MP", p_mp_crit.base_priority * (1.0 + (mp_saved - 2) * 0.15), pms)
                            )

            # Check PLAYER_WIN_STREAK efficiently
            streak_players: dict[int, tuple[int, int, date | None, int]] = {}
            if "PLAYER_WIN_STREAK" in enabled_codes and winning_players_recent:
                p_str_crit = get_criterion("PLAYER_WIN_STREAK")
                assert p_str_crit is not None
                min_p_streak = int(p_str_crit.thresholds["min_streak"])
                # Pre-filter via PlayerSeasonStatisticsModel (only players with >= min_p_streak wins)
                eligible_pids: set[int] = set()
                for ch in chunked(list(winning_players_recent.keys())):
                    for pss_pid, pss_m in self.session.execute(
                        select(PlayerSeasonStatisticsModel.person_id, PlayerSeasonStatisticsModel.metrics).where(
                            PlayerSeasonStatisticsModel.person_id.in_(ch),
                            PlayerSeasonStatisticsModel.matches_played >= min_p_streak,
                        )
                    ):
                        if int((pss_m or {}).get("wins", 0) or 0) >= min_p_streak:
                            eligible_pids.add(pss_pid)

                if eligible_pids:
                    # Fetch match outcomes for eligible players (capped set)
                    p_matches: dict[tuple[int, int], list[tuple[date | None, int, bool]]] = defaultdict(list)
                    for ch in chunked(list(eligible_pids)):
                        for pid, m_date, m_id, ts_id, w_id, m_sid, _sets_p in self.session.execute(
                            select(
                                PlayerMatchStatisticsModel.person_id,
                                MatchModel.scheduled_date,
                                MatchModel.id,
                                PlayerMatchStatisticsModel.team_season_id,
                                MatchModel.winner_team_id,
                                MatchModel.season_id,
                                PlayerMatchStatisticsModel.sets_played,
                            )
                            .join(MatchModel, PlayerMatchStatisticsModel.match_id == MatchModel.id)
                            .where(
                                PlayerMatchStatisticsModel.person_id.in_(ch),
                                MatchModel.status == MatchStatus.PLAYED,
                                PlayerMatchStatisticsModel.sets_played > 0,
                                MatchModel.winner_team_id.is_not(None),
                            )
                        ):
                            p_matches[(pid, m_sid)].append((m_date, m_id, w_id == ts_id))

                    for pid, (sid, ts_id, ev_date, p_id) in winning_players_recent.items():
                        seq = sorted(p_matches.get((pid, sid), ()), key=lambda x: (str(x[0] or ""), x[1]), reverse=True)
                        cur_st = 0
                        for _d, _mid, won_flag in seq:
                            if won_flag:
                                cur_st += 1
                            else:
                                break
                        if cur_st >= min_p_streak:
                            streak_players[pid] = (cur_st, ts_id, ev_date, p_id)
                            player_ids_needed.add(pid)

            person_names: dict[int, str] = {}
            for ch in chunked(player_ids_needed):
                for pid, fname in self.session.execute(
                    select(PersonModel.id, PersonModel.full_name).where(PersonModel.id.in_(ch))
                ):
                    person_names[pid] = fname

            for c_code, sc_val, pms in raw_player_candidates:
                r = match_by_id[pms.match_id]
                pm = cast(dict[str, Any], pms.metrics or {})
                pname = person_names.get(pms.person_id, f"Joueur #{pms.person_id}")
                t_name = ts_info[pms.team_season_id][0] if pms.team_season_id in ts_info else ""
                cid = ts_info[pms.team_season_id][1] if pms.team_season_id in ts_info else None
                crit = get_criterion(c_code)
                assert crit is not None

                if c_code == "PLAYER_SERVICE_RUN":
                    max_bp = int(pm.get("max_bp_run", 0) or 0)
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Série au service",
                            headline=f"{pname} ({t_name}) aligne {pms.max_service_run} services consécutifs",
                            summary=f"{r.pool_code} ({r.division.value}) · +{max_bp} break points sur le tour.",
                            highlight_value=f"{pms.max_service_run} srv",
                            route=f"/players/{pms.person_id}",
                            score=sc_val,
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=cid,
                            team_season_id=pms.team_season_id,
                            person_id=pms.person_id,
                            pool_id=r.pool_id,
                            echelon=r.echelon.value,
                            gender=r.gender.value,
                            metadata_json={"max_service_run": pms.max_service_run, "max_bp_run": max_bp},
                        )
                    )
                elif c_code == "PLAYER_BREAK_POINTS_HAUL":
                    bp_pct = float(pm.get("break_point_pct") or 0.0)
                    srv_att = int(pm.get("serves_attempted", 0) or 0)
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Festival au service",
                            headline=f"{pname} ({t_name}) inscrit {pms.points_won_serving} BP ({bp_pct:.0f}%)",
                            summary=(
                                f"{r.pool_code} ({r.division.value}) · "
                                f"{pms.points_won_serving}/{srv_att} services gagnants."
                            ),
                            highlight_value=f"{pms.points_won_serving} BP",
                            route=f"/players/{pms.person_id}",
                            score=sc_val,
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=cid,
                            team_season_id=pms.team_season_id,
                            person_id=pms.person_id,
                            pool_id=r.pool_id,
                            echelon=r.echelon.value,
                            gender=r.gender.value,
                            metadata_json={"bp": pms.points_won_serving, "bp_pct": bp_pct},
                        )
                    )
                elif c_code == "PLAYER_CLUTCH_MP":
                    mp_saved = int(pm.get("serves_under_mp_saved", 0) or 0)
                    mp_press = int(pm.get("serves_under_mp_pressure", 0) or 0)
                    candidates.append(
                        _CandidateNews(
                            criterion_code=crit.code,
                            category=crit.category,
                            entity_scope=crit.entity_scope,
                            title="Balles de match sauvées",
                            headline=f"{pname} ({t_name}) sauve {mp_saved} balles de match au service",
                            summary=(
                                f"{r.pool_code} ({r.division.value}) · "
                                f"Victoire arrachée ({r.home_sets}–{r.away_sets})."
                            ),
                            highlight_value=f"{mp_saved}/{mp_press} BM",
                            route=f"/players/{pms.person_id}",
                            score=sc_val,
                            event_date=r.scheduled_date,
                            match_id=r.id,
                            club_id=cid,
                            team_season_id=pms.team_season_id,
                            person_id=pms.person_id,
                            pool_id=r.pool_id,
                            echelon=r.echelon.value,
                            gender=r.gender.value,
                            metadata_json={"mp_saved": mp_saved},
                        )
                    )

            for pid, (st_len, ts_id, ev_date, _p_id) in streak_players.items():
                crit = get_criterion("PLAYER_WIN_STREAK")
                assert crit is not None
                pname = person_names.get(pid, f"Joueur #{pid}")
                t_name = ts_info[ts_id][0] if ts_id in ts_info else ""
                cid = ts_info[ts_id][1] if ts_id in ts_info else None
                candidates.append(
                    _CandidateNews(
                        criterion_code=crit.code,
                        category=crit.category,
                        entity_scope=crit.entity_scope,
                        title="Série de victoires",
                        headline=f"{pname} ({t_name}) reste sur {st_len} succès d'affilée",
                        summary="Série de victoires consécutives en championnat cette saison.",
                        highlight_value=f"{st_len} V de suite",
                        route=f"/players/{pid}",
                        score=crit.base_priority * min(1.5, st_len / 6.0),
                        event_date=ev_date,
                        club_id=cid,
                        team_season_id=ts_id,
                        person_id=pid,
                        metadata_json={"streak": st_len},
                    )
                )

        # ── 6. Diversity-aware Selection & Anti-Repetition Interleaving ──────
        _mark(6, f"sélection ({len(candidates):,} candidats)", "player_criteria")
        selected = self._select_diverse_news(candidates, max_items=max_items)

        # Persist active digest (clear previous active items)
        self.session.execute(delete(NewsItemModel))
        by_cat: Counter[str] = Counter()
        by_crit: Counter[str] = Counter()
        for item in selected:
            by_cat[item.category] += 1
            by_crit[item.criterion_code] += 1
            meta = dict(item.metadata_json)
            if item.club_id and item.club_id in club_names:
                meta.setdefault("club_name", club_names[item.club_id][0])
                meta.setdefault("club_colors", club_names[item.club_id][2])
            if item.echelon:
                meta.setdefault("echelon", item.echelon)
            if item.gender:
                meta.setdefault("gender", item.gender)
            self.session.add(
                NewsItemModel(
                    criterion_code=item.criterion_code,
                    category=item.category,
                    entity_scope=item.entity_scope,
                    title=item.title,
                    headline=item.headline,
                    summary=item.summary,
                    highlight_value=item.highlight_value,
                    route=item.route,
                    match_id=item.match_id,
                    club_id=item.club_id,
                    team_season_id=item.team_season_id,
                    person_id=item.person_id,
                    pool_id=item.pool_id,
                    event_date=item.event_date,
                    window_start=window_start,
                    window_end=window_end,
                    score=round(item.score, 4),
                    metadata_json=meta,
                    is_active=True,
                    computed_at=now_utc,
                )
            )

        _mark(7, f"{len(selected)} brèves retenues", "selection_and_save")
        dur = time.perf_counter() - t0
        self._save_facet_state(
            now_utc,
            dur,
            len(match_rows),
            len(selected),
            window_start,
            window_end,
            dict(by_cat),
            dict(by_crit),
            stage_timings=stage_timings,
        )
        self.session.flush()

        return NewsDigestReport(
            window_start=window_start,
            window_end=window_end,
            matches_scanned=len(match_rows),
            candidates_found=len(candidates),
            items_selected=len(selected),
            duration_s=dur,
            by_category=dict(by_cat),
            by_criterion=dict(by_crit),
            stage_timings=stage_timings,
        )

    @staticmethod
    def _select_diverse_news(candidates: list[_CandidateNews], *, max_items: int) -> list[_CandidateNews]:
        """Deduplicate and pick a varied, non-repetitive ordered sequence of highlights."""
        if not candidates or max_items <= 0:
            return []

        # Deduplicate per match_id (keep highest-scoring candidate for a single match)
        best_by_match: dict[int, _CandidateNews] = {}
        non_match_items: list[_CandidateNews] = []
        for cand in candidates:
            if cand.match_id is None:
                non_match_items.append(cand)
            else:
                prev = best_by_match.get(cand.match_id)
                if prev is None or cand.score > prev.score:
                    best_by_match[cand.match_id] = cand

        pool: list[_CandidateNews] = list(best_by_match.values()) + non_match_items
        pool.sort(key=lambda c: (-c.score, str(c.event_date or "")), reverse=False)

        selected: list[_CandidateNews] = []
        crit_counts: Counter[str] = Counter()
        club_counts: Counter[int] = Counter()
        team_counts: Counter[int] = Counter()
        person_counts: Counter[int] = Counter()
        echelon_counts: Counter[str] = Counter()
        cat_counts: Counter[str] = Counter()

        remaining = list(pool)
        while remaining and len(selected) < max_items:
            best_idx = -1
            best_eff = -1.0

            last_cat = selected[-1].category if selected else None
            prev2_cat = selected[-2].category if len(selected) >= 2 else None
            last_crit = selected[-1].criterion_code if selected else None

            for idx, cand in enumerate(remaining):
                crit = get_criterion(cand.criterion_code)
                max_crit = crit.max_per_digest if crit else 3
                if crit_counts[cand.criterion_code] >= max_crit:
                    continue
                if cand.club_id is not None and club_counts[cand.club_id] >= 2:
                    continue
                if cand.team_season_id is not None and team_counts[cand.team_season_id] >= 1:
                    continue
                if cand.person_id is not None and person_counts[cand.person_id] >= 1:
                    continue

                eff = cand.score
                if cand.category == last_cat:
                    eff *= 0.45
                elif cand.category == prev2_cat:
                    eff *= 0.72
                if cand.criterion_code == last_crit:
                    eff *= 0.35
                # Encourage category & echelon diversity across the digest
                eff *= 1.0 / (1.0 + 0.18 * cat_counts[cand.category])
                if cand.echelon and echelon_counts[cand.echelon] < 3:
                    eff *= 1.12

                if eff > best_eff:
                    best_eff = eff
                    best_idx = idx

            if best_idx < 0:
                break

            chosen = remaining.pop(best_idx)
            selected.append(chosen)
            crit_counts[chosen.criterion_code] += 1
            cat_counts[chosen.category] += 1
            if chosen.club_id is not None:
                club_counts[chosen.club_id] += 1
            if chosen.extra_club_id is not None:
                club_counts[chosen.extra_club_id] += 1
            if chosen.team_season_id is not None:
                team_counts[chosen.team_season_id] += 1
            if chosen.person_id is not None:
                person_counts[chosen.person_id] += 1
            if chosen.echelon:
                echelon_counts[chosen.echelon] += 1

        return selected

    def _save_facet_state(
        self,
        now_utc: datetime,
        duration_s: float,
        matches_scanned: int,
        items_selected: int,
        window_start: date | None,
        window_end: date | None,
        by_category: dict[str, int],
        by_criterion: dict[str, int],
        *,
        stage_timings: dict[str, float] | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "window_start": window_start.isoformat() if window_start else None,
            "window_end": window_end.isoformat() if window_end else None,
            "matches_scanned": matches_scanned,
            "by_category": by_category,
            "by_criterion": by_criterion,
        }
        if stage_timings:
            details["stage_timings"] = dict(stage_timings)
        existing = self.session.scalar(select(DatabaseFacetStateModel).where(DatabaseFacetStateModel.facet == "news"))
        if existing is None:
            self.session.add(
                DatabaseFacetStateModel(
                    facet="news",
                    status="READY" if items_selected > 0 or matches_scanned == 0 else "EMPTY",
                    last_run_at=now_utc,
                    duration_s=round(duration_s, 3),
                    items_total=matches_scanned,
                    items_covered=items_selected,
                    coverage_pct=100.0 if items_selected > 0 else 0.0,
                    version=NEWS_VERSION,
                    details=details,
                )
            )
        else:
            existing.status = "READY" if items_selected > 0 or matches_scanned == 0 else "EMPTY"
            existing.last_run_at = now_utc
            existing.duration_s = round(duration_s, 3)
            existing.items_total = matches_scanned
            existing.items_covered = items_selected
            existing.coverage_pct = 100.0 if items_selected > 0 else 0.0
            existing.version = NEWS_VERSION
            existing.details = details


def get_active_news(session: Session, *, limit: int = 24) -> dict[str, Any]:
    """Read active persisted news items and window metadata for Web API / Home showcase."""
    rows = list(
        session.scalars(
            select(NewsItemModel)
            .where(NewsItemModel.is_active.is_(True))
            .order_by(NewsItemModel.id)
            .limit(max(1, limit))
        ).all()
    )
    items = [
        {
            "id": n.id,
            "criterion_code": n.criterion_code,
            "category": n.category,
            "entity_scope": n.entity_scope,
            "title": n.title,
            "headline": n.headline,
            "summary": n.summary,
            "highlight_value": n.highlight_value,
            "route": n.route,
            "match_id": n.match_id,
            "club_id": n.club_id,
            "team_season_id": n.team_season_id,
            "person_id": n.person_id,
            "pool_id": n.pool_id,
            "event_date": n.event_date.isoformat() if n.event_date else None,
            "score": n.score,
            "metadata": dict(n.metadata_json or {}),
        }
        for n in rows
    ]
    w_start = rows[0].window_start.isoformat() if rows and rows[0].window_start else None
    w_end = rows[0].window_end.isoformat() if rows and rows[0].window_end else None
    computed_at = rows[0].computed_at.isoformat() if rows and rows[0].computed_at else None
    return {
        "items": items,
        "count": len(items),
        "window_start": w_start,
        "window_end": w_end,
        "computed_at": computed_at,
    }
