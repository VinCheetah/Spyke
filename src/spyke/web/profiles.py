"""Detailed, adaptive entity profile queries for Spyke web pages."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from typing import Any, cast

from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session, selectinload

from spyke.application.roles import ROLE_ESTIMATION_VERSION, get_signal_registry_summary
from spyke.application.statistics.engine import (
    _accumulate_pro_metrics,  # pyright: ignore[reportPrivateUsage]
    _ffvb_ranking_points,  # pyright: ignore[reportPrivateUsage]
    _finalize_pro_metrics,  # pyright: ignore[reportPrivateUsage]
    _make_pro_acc,  # pyright: ignore[reportPrivateUsage]
    _match_pro_player_metrics,  # pyright: ignore[reportPrivateUsage]
)
from spyke.application.statistics.match_analyzer import (
    SetAnalysis,
    _compute_set_presence_intervals,  # pyright: ignore[reportPrivateUsage]
    accumulate_player_rotation_dict,
    distribution_median,
    finalize_player_rotation_dict,
    merge_int_distributions,
)
from spyke.application.statistics.queries import analyze_match_from_db
from spyke.domain.enums import Category, Division, Gender, MatchStatus, Side
from spyke.domain.rules.categorisation import compute_estimated_max_age, infer_youth_max_age_cutoff, is_youth_category
from spyke.domain.rules.competition_info import default_match_format, format_match_format_label
from spyke.domain.rules.service_timeline import SetTeamInput, SubstitutionInput
from spyke.infrastructure.database.models.analytics import PlayerMatchRoleModel, PlayerRoleEstimateModel
from spyke.infrastructure.database.models.models import (
    ClubModel,
    ClubSeasonStatisticsModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CoachSeasonStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    EntityModel,
    EntitySeasonStatisticsModel,
    EntityStatisticsModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchProDataModel,
    MatchRefereeModel,
    MatchSetModel,
    MatchSetSubstitutionModel,
    MatchSetTeamModel,
    MatchStatisticsModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerMatchStatisticsModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    RefereeCareerStatisticsModel,
    RefereeSeasonStatisticsModel,
    SeasonModel,
    TeamMatchStatisticsModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    TeamStatisticsModel,
    VenueModel,
)
from spyke.web.cdf_jeunes import (
    build_cdf_tournament_view,
    build_multi_tour_pool_breakdown,
    build_structured_bracket,
    compute_club_cdf_campaign_summaries,
    resolve_team_cdf_campaign,
)
from spyke.web.common import SAFE_ADDRESS_LOAD, SAFE_VENUE_LOAD, as_dict, parse_enum_param, safe_div, safe_pct
from spyke.web.ffvb_links import (
    build_ffvb_links_list,
    ffvb_club_results_url,
    ffvb_competition_url,
    ffvb_fdme_url,
    ffvb_pool_url,
    match_ffvb_links,
)
from spyke.web.geo import (
    department_info,
    haversine_km,
    normalize_department_code,
    parse_club_colors,
    resolve_club_department,
    resolve_coordinates,
    resolve_region,
    resolve_venue_department,
)
from spyke.web.levels import (
    acjeunes_prefixes_for_series_title,
    build_smart_level_ladder,
    competition_prestige_key,
    extract_competition_series,
    get_level_meta,
)
from spyke.web.logos import club_public_logo_url


def _resolve_pool_match_format(
    pool: PoolModel, _org_code: str | None
) -> tuple[int | None, int | None, int | None, str]:
    """Return ``(sets_to_win, points_per_set, tiebreak_points, label)`` for a pool."""
    s_win = pool.sets_to_win
    p_set = pool.points_per_set
    tb_pts = pool.tiebreak_points
    if s_win is None or p_set is None:
        comp_name = pool.competition.name if pool.competition else ""
        d_win, d_pts, d_tb = default_match_format(
            division=pool.division,
            category=pool.category,
            play_variant=pool.play_variant,
            echelon=pool.echelon,
            clean_text=f"{comp_name} {pool.name}".upper(),
        )
        s_win = s_win if s_win is not None else d_win
        p_set = p_set if p_set is not None else d_pts
        tb_pts = tb_pts if tb_pts is not None else d_tb
    return s_win, p_set, tb_pts, format_match_format_label(pool.play_format, s_win, p_set, tb_pts)


def _is_season_finished(season: SeasonModel | None, *, latest_start_year: int | None = None) -> bool:
    """Return True when a season has ended so its standings/results are never marked provisional."""
    if season is None:
        return False
    if season.end_date < date.today():
        return True
    return latest_start_year is not None and season.start_year < latest_start_year


def _build_two_legged_payload(matches: list[MatchModel]) -> dict[str, Any] | None:
    """Build structured aggregate confrontation payload for a 2-match (Aller/Retour) tie."""
    if len(matches) < 2:
        return None
    ordered = sorted(
        matches,
        key=lambda m: (m.scheduled_date.isoformat() if m.scheduled_date else "", m.journee or 0, m.id),
    )
    m1 = ordered[0]
    t1 = m1.home_team
    t2 = m1.away_team
    if t1 is None or t2 is None:
        return None
    c1 = t1.club
    c2 = t2.club

    def _agg_for(tid: int) -> dict[str, int]:
        wins = 0
        sets_w = 0
        sets_l = 0
        pts_f = 0
        pts_a = 0
        for m in ordered[:2]:
            if m.home_team_id == tid:
                if m.winner_team_id == tid:
                    wins += 1
                sets_w += m.home_sets or 0
                sets_l += m.away_sets or 0
                pts_f += m.home_total_points or sum(s.home_score for s in m.sets)
                pts_a += m.away_total_points or sum(s.away_score for s in m.sets)
            elif m.away_team_id == tid:
                if m.winner_team_id == tid:
                    wins += 1
                sets_w += m.away_sets or 0
                sets_l += m.home_sets or 0
                pts_f += m.away_total_points or sum(s.away_score for s in m.sets)
                pts_a += m.home_total_points or sum(s.home_score for s in m.sets)
        return {"wins": wins, "sets_won": sets_w, "sets_lost": sets_l, "points_for": pts_f, "points_against": pts_a}

    s1 = _agg_for(t1.id)
    s2 = _agg_for(t2.id)
    all_played = all(
        m.status in (MatchStatus.PLAYED, MatchStatus.FORFEIT, MatchStatus.PENALTY, MatchStatus.DOUBLE_FORFEIT)
        for m in ordered[:2]
    )
    winner_team_id: int | None = None
    if all_played:
        k1 = (s1["wins"], s1["sets_won"] - s1["sets_lost"], s1["points_for"] - s1["points_against"])
        k2 = (s2["wins"], s2["sets_won"] - s2["sets_lost"], s2["points_for"] - s2["points_against"])
        if k1 > k2:
            winner_team_id = t1.id
        elif k2 > k1:
            winner_team_id = t2.id

    return {
        "team1": {
            "team_season_id": t1.id,
            "name": t1.name,
            "club_id": c1.id if c1 else None,
            "logo_url": club_public_logo_url(c1) if c1 else None,
            "colors": parse_club_colors(c1.colors) if c1 else [],
            **s1,
        },
        "team2": {
            "team_season_id": t2.id,
            "name": t2.name,
            "club_id": c2.id if c2 else None,
            "logo_url": club_public_logo_url(c2) if c2 else None,
            "colors": parse_club_colors(c2.colors) if c2 else [],
            **s2,
        },
        "winner_team_id": winner_team_id,
        "legs": [_build_single_match_payload(m) for m in ordered[:2]],
    }


def _is_cdf_jeunes_pool(pool: PoolModel, org_code: str | None) -> bool:
    """Return True if a pool belongs to Coupe/Challenge de France Jeunes or Volleyades."""
    return pool.division == Division.COUPE_DE_FRANCE_JEUNES or (org_code or "").upper() == "ACJEUNES"


def _build_single_match_payload(m: MatchModel) -> dict[str, Any]:
    """Build structured hero-card payload for a single-match competition or pool (e.g. Supercoupe)."""
    h_club = m.home_team.club if m.home_team else None
    a_club = m.away_team.club if m.away_team else None
    winner_name: str | None = None
    if m.winner_team_id is not None:
        if m.winner_team_id == m.home_team_id and m.home_team:
            winner_name = m.home_team.name
        elif m.winner_team_id == m.away_team_id and m.away_team:
            winner_name = m.away_team.name
    return {
        "id": m.id,
        "code": m.code,
        "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
        "time": m.scheduled_time.strftime("%H:%M") if m.scheduled_time else None,
        "status": m.status.value,
        "venue_name": m.venue.name if m.venue else None,
        "venue_city": m.venue.city if m.venue else None,
        "home_team_id": m.home_team_id,
        "home_name": m.home_team.name if m.home_team else "Domicile",
        "home_club_id": h_club.id if h_club else None,
        "home_logo_url": club_public_logo_url(h_club) if h_club else None,
        "home_colors": parse_club_colors(h_club.colors) if h_club else [],
        "away_team_id": m.away_team_id,
        "away_name": m.away_team.name if m.away_team else "Extérieur",
        "away_club_id": a_club.id if a_club else None,
        "away_logo_url": club_public_logo_url(a_club) if a_club else None,
        "away_colors": parse_club_colors(a_club.colors) if a_club else [],
        "home_sets": m.home_sets,
        "away_sets": m.away_sets,
        "winner_team_id": m.winner_team_id,
        "winner_name": winner_name,
        "duration_minutes": m.duration_minutes,
        "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
        "sets": [
            {
                "number": s.number,
                "home_score": s.home_score,
                "away_score": s.away_score,
                "duration_minutes": s.duration_minutes,
            }
            for s in sorted(m.sets, key=lambda s: s.number)
        ],
        "has_fdme": m.has_fdme,
    }


def _club_geo_payload(club: ClubModel | None) -> dict[str, Any] | None:
    """Resolve coordinates and visual metadata for a ClubModel."""
    if club is None:
        return None
    addr = club.address
    dept = resolve_club_department(
        club.department,
        code_ffvb=club.code_ffvb,
        city=club.city or (addr.city if addr else None),
        postal_code=addr.postal_code if addr else None,
    )
    lat, lng, prec = resolve_coordinates(
        latitude=addr.latitude if addr else None,
        longitude=addr.longitude if addr else None,
        department=dept,
        city=club.city or (addr.city if addr else None),
        seed_key=f"club:{club.code_ffvb}",
    )
    if lat is None or lng is None:
        return None
    return {
        "id": club.id,
        "name": club.name,
        "city": club.city or (addr.city if addr else None),
        "department": dept,
        "colors": parse_club_colors(club.colors),
        "logo_url": club_public_logo_url(club),
        "latitude": lat,
        "longitude": lng,
        "precision": prec,
    }


def _match_venue_geo(m: MatchModel) -> tuple[float | None, float | None, str, str | None, str | None]:
    """Resolve coordinates, precision, venue city, and venue name for a match."""
    if m.venue is not None:
        v_dept = resolve_venue_department(
            m.venue.address.department if m.venue.address else None,
            postal_code=m.venue.postal_code,
            city=m.venue.city,
        )
        lat, lng, prec = resolve_coordinates(
            latitude=m.venue.latitude,
            longitude=m.venue.longitude,
            department=v_dept,
            city=m.venue.city,
            seed_key=f"venue:{m.venue.id}",
        )
        if lat is not None and lng is not None:
            return lat, lng, prec, m.venue.city, m.venue.name
    if m.home_team and m.home_team.club:
        hc = _club_geo_payload(m.home_team.club)
        if hc:
            return hc["latitude"], hc["longitude"], hc["precision"], hc["city"], m.venue.name if m.venue else None
    return None, None, "none", m.venue.city if m.venue else None, m.venue.name if m.venue else None


def _compute_seniority(dates: list[date], season_pairs: list[tuple[str, int]]) -> dict[str, Any]:
    """Compute known career seniority from observed match dates and seasons."""
    unique_seasons = sorted(set(season_pairs), key=lambda x: x[1])
    first_season = unique_seasons[0][0] if unique_seasons else None
    last_season = unique_seasons[-1][0] if unique_seasons else None
    first_date = min(dates) if dates else None
    last_date = max(dates) if dates else None
    known_days = (last_date - first_date).days if (first_date and last_date) else None

    months_fr = [
        "janv.",
        "févr.",
        "mars",
        "avr.",
        "mai",
        "juin",
        "juil.",
        "août",
        "sept.",
        "oct.",
        "nov.",
        "déc.",
    ]
    since_label = (
        f"depuis {months_fr[first_date.month - 1]} {first_date.year}"
        if first_date
        else (f"depuis {first_season}" if first_season else "Non daté")
    )
    span_parts: list[str] = []
    if unique_seasons:
        n = len(unique_seasons)
        span_parts.append(f"{n} saison{'s' if n > 1 else ''}")
    if first_date:
        span_parts.append(since_label)

    return {
        "seasons_count": len(unique_seasons),
        "first_season": first_season,
        "last_season": last_season,
        "first_match_date": first_date.isoformat() if first_date else None,
        "last_match_date": last_date.isoformat() if last_date else None,
        "known_days": known_days,
        "known_span_label": " · ".join(span_parts) if span_parts else "Inconnue",
    }


def _league_divisions_for_organizers(session: Session, organizer_ids: set[int]) -> set[Division] | None:
    """Fetch distinct divisions observed in the given organizer entities."""
    if not organizer_ids:
        return None
    rows = list(
        session.scalars(
            select(PoolModel.division).where(PoolModel.organizer_id.in_(list(organizer_ids))).distinct()
        ).all()
    )
    return set(rows) if rows else None


def _build_level_summary(
    career_season_divs: list[tuple[str, int, Division]],
    chart_divs: list[Division],
    *,
    league_divs: set[Division] | None = None,
    active_season: str | None = None,
) -> dict[str, Any]:
    """Compute max current-season level, max career level, and smart chart Y-axis levels."""
    valid_career = [(sc, sy, d) for sc, sy, d in career_season_divs if d != Division.UNKNOWN]
    if not valid_career:
        return {
            "current_season": active_season,
            "max_level_current_season": None,
            "max_level_career": None,
            "is_career_higher": False,
            "min_level_career": None,
            "chart_levels": [],
        }

    target_season = active_season or max(valid_career, key=lambda x: x[1])[0]
    current_items = [(sc, sy, d) for sc, sy, d in valid_career if sc == target_season]
    if not current_items:
        current_items = valid_career

    best_curr = max(current_items, key=lambda x: get_level_meta(x[2]).rank)
    best_career = max(valid_career, key=lambda x: get_level_meta(x[2]).rank)
    worst_career = min(valid_career, key=lambda x: get_level_meta(x[2]).rank)

    curr_meta = get_level_meta(best_curr[2])
    career_meta = get_level_meta(best_career[2])
    worst_meta = get_level_meta(worst_career[2])

    ladder = build_smart_level_ladder(chart_divs or [d for _, _, d in valid_career], league_divisions=league_divs)
    div_counts: dict[str, int] = defaultdict(int)
    for d in chart_divs:
        div_counts[d.value] += 1
    for lvl in ladder:
        lvl["matches_count"] = div_counts.get(lvl["division"], 0)

    return {
        "current_season": target_season,
        "max_level_current_season": {**curr_meta.to_dict(), "season": best_curr[0]},
        "max_level_career": {**career_meta.to_dict(), "season": best_career[0]},
        "is_career_higher": career_meta.rank > curr_meta.rank or career_meta.division != curr_meta.division,
        "min_level_career": {**worst_meta.to_dict(), "season": worst_career[0]},
        "chart_levels": ladder,
    }


def _pool_standings_snapshot(
    session: Session,
    pool_id: int,
    *,
    highlight_ts_ids: set[int] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Return sorted pool standings with club logos and provisional status."""
    pstats = session.scalar(select(PoolStatisticsModel).where(PoolStatisticsModel.pool_id == pool_id))
    pool_season = session.scalar(
        select(SeasonModel).join(PoolModel, PoolModel.season_id == SeasonModel.id).where(PoolModel.id == pool_id)
    )
    rows = list(
        session.execute(
            select(TeamSeasonModel, TeamSeasonStatisticsModel, ClubModel)
            .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .where(TeamSeasonModel.pool_id == pool_id)
        ).all()
    )
    rows.sort(
        key=lambda pair: (
            -(int((pair[1].metrics or {}).get("ranking_points", pair[1].wins * 3)) if pair[1] else 0),
            -(pair[1].wins if pair[1] else 0),
            -((pair[1].sets_won - pair[1].sets_lost) if pair[1] else 0),
            -((pair[1].points_for - pair[1].points_against) if pair[1] else 0),
            pair[0].name,
        )
    )
    is_provisional = not _is_season_finished(pool_season) and bool(
        pstats and pstats.matches_total > 0 and pstats.matches_played < pstats.matches_total
    )
    hi = highlight_ts_ids or set()
    out: list[dict[str, Any]] = []
    for idx, (ts, st, club) in enumerate(rows, start=1):
        m = as_dict(st.metrics) if st else {}
        out.append(
            {
                "rank": idx,
                "team_season_id": ts.id,
                "team_name": ts.name,
                "club_id": club.id if club else None,
                "club_name": club.name if club else None,
                "club_logo_url": club_public_logo_url(club) if club else None,
                "club_colors": parse_club_colors(club.colors) if club else [],
                "ranking_points": m.get("ranking_points", 0),
                "matches_played": st.matches_played if st else 0,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
                "sets_won": st.sets_won if st else 0,
                "sets_lost": st.sets_lost if st else 0,
                "points_for": st.points_for if st else 0,
                "points_against": st.points_against if st else 0,
                "win_pct": m.get("win_pct"),
                "is_highlighted": ts.id in hi,
            }
        )
    return out, is_provisional


def _pool_ranks_for_ids(session: Session, pool_ids: set[int]) -> dict[int, dict[int, dict[str, Any]]]:
    """Batch-compute team rank & provisional status for a set of pools."""
    if not pool_ids:
        return {}
    pstats_map = {
        ps.pool_id: ps
        for ps in session.scalars(
            select(PoolStatisticsModel).where(PoolStatisticsModel.pool_id.in_(list(pool_ids)))
        ).all()
    }
    season_by_pool = {
        pid: sea
        for pid, sea in session.execute(
            select(PoolModel.id, SeasonModel)
            .join(SeasonModel, PoolModel.season_id == SeasonModel.id)
            .where(PoolModel.id.in_(list(pool_ids)))
        ).all()
    }
    rows = list(
        session.execute(
            select(TeamSeasonModel, TeamSeasonStatisticsModel)
            .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .where(TeamSeasonModel.pool_id.in_(list(pool_ids)))
        ).all()
    )
    by_pool: dict[int, list[tuple[TeamSeasonModel, TeamSeasonStatisticsModel | None]]] = defaultdict(list)
    for ts, st in rows:
        by_pool[ts.pool_id].append((ts, st))

    result: dict[int, dict[int, dict[str, Any]]] = {}
    for pid, items in by_pool.items():
        items.sort(
            key=lambda pair: (
                -(int((pair[1].metrics or {}).get("ranking_points", pair[1].wins * 3)) if pair[1] else 0),
                -(pair[1].wins if pair[1] else 0),
                -((pair[1].sets_won - pair[1].sets_lost) if pair[1] else 0),
                -((pair[1].points_for - pair[1].points_against) if pair[1] else 0),
                pair[0].name,
            )
        )
        ps = pstats_map.get(pid)
        is_prov = not _is_season_finished(season_by_pool.get(pid)) and bool(
            ps and ps.matches_total > 0 and ps.matches_played < ps.matches_total
        )
        total_teams = len(items)
        pool_ranks: dict[int, dict[str, Any]] = {}
        for idx, (ts, _st) in enumerate(items, start=1):
            pool_ranks[ts.id] = {
                "rank": idx,
                "teams_count": total_teams,
                "matches_played": ps.matches_played if ps else 0,
                "matches_total": ps.matches_total if ps else 0,
                "is_provisional": is_prov,
            }
        result[pid] = pool_ranks
    return result


def _build_pool_evolution_and_format(
    standings: list[dict[str, Any]],
    all_pool_matches: list[MatchModel],
    pool_division: Division,
    pool_name: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute progressive standings evolution (by journee & date) and detect pool format from announced matches."""
    played_matches = [
        m
        for m in all_pool_matches
        if m.status in (MatchStatus.PLAYED, MatchStatus.FORFEIT, MatchStatus.PENALTY, MatchStatus.DOUBLE_FORFEIT)
        and m.home_team_id is not None
        and m.away_team_id is not None
    ]
    team_ids = [int(s["team_season_id"]) for s in standings]
    team_meta = {
        int(s["team_season_id"]): {
            "team_season_id": int(s["team_season_id"]),
            "team_name": s["team_name"],
            "club_colors": s.get("club_colors", []),
            "club_logo_url": s.get("club_logo_url"),
        }
        for s in standings
    }

    def _compute_step_series(steps: list[tuple[str, list[MatchModel]]]) -> dict[str, Any]:
        acc: dict[int, dict[str, int]] = {tid: {"pts": 0, "wins": 0, "sd": 0, "pd": 0} for tid in team_ids}
        labels: list[str] = []
        pts_by_team: dict[int, list[int]] = {tid: [] for tid in team_ids}
        ranks_by_team: dict[int, list[int]] = {tid: [] for tid in team_ids}

        for lbl, step_matches in steps:
            labels.append(lbl)
            for m in step_matches:
                h_id = m.home_team_id
                a_id = m.away_team_id
                hs = m.home_sets or 0
                as_ = m.away_sets or 0
                hp = m.home_total_points or 0
                ap = m.away_total_points or 0
                if h_id in acc:
                    h_won = (m.winner_team_id == h_id) if m.winner_team_id is not None else None
                    acc[h_id]["pts"] += _ffvb_ranking_points(hs, as_, won=h_won, is_forfeit=m.is_forfeit)
                    if h_won is True:
                        acc[h_id]["wins"] += 1
                    acc[h_id]["sd"] += hs - as_
                    acc[h_id]["pd"] += hp - ap
                if a_id in acc:
                    a_won = (m.winner_team_id == a_id) if m.winner_team_id is not None else None
                    acc[a_id]["pts"] += _ffvb_ranking_points(as_, hs, won=a_won, is_forfeit=m.is_forfeit)
                    if a_won is True:
                        acc[a_id]["wins"] += 1
                    acc[a_id]["sd"] += as_ - hs
                    acc[a_id]["pd"] += ap - hp

            ordered = sorted(
                team_ids,
                key=lambda tid: (
                    -acc[tid]["pts"],
                    -acc[tid]["wins"],
                    -acc[tid]["sd"],
                    -acc[tid]["pd"],
                    team_meta[tid]["team_name"],
                ),
            )
            rank_now = {tid: idx for idx, tid in enumerate(ordered, start=1)}
            for tid in team_ids:
                pts_by_team[tid].append(acc[tid]["pts"])
                ranks_by_team[tid].append(rank_now[tid])

        series = [
            {
                **team_meta[tid],
                "points": pts_by_team[tid],
                "ranks": ranks_by_team[tid],
            }
            for tid in team_ids
        ]
        return {"labels": labels, "series": series}

    # Evolution by journee
    by_j_groups: dict[int, list[MatchModel]] = defaultdict(list)
    for m in played_matches:
        if m.journee is not None:
            by_j_groups[int(m.journee)].append(m)
    j_steps = [(f"J{j}", by_j_groups[j]) for j in sorted(by_j_groups)]

    # Evolution by chronological date
    by_d_groups: dict[str, list[MatchModel]] = defaultdict(list)
    for m in played_matches:
        if m.scheduled_date is not None:
            by_d_groups[m.scheduled_date.isoformat()].append(m)
    d_steps = [(d_iso, by_d_groups[d_iso]) for d_iso in sorted(by_d_groups)]

    evolution = {
        "by_journee": _compute_step_series(j_steps) if len(j_steps) >= 2 and 2 <= len(team_ids) <= 20 else None,
        "by_date": _compute_step_series(d_steps) if len(d_steps) >= 2 and 2 <= len(team_ids) <= 20 else None,
    }

    # Format detection from announced matches (all_pool_matches)
    journee_counts: dict[int, int] = defaultdict(int)
    pairs_undirected: Counter[tuple[int, int]] = Counter()
    team_match_counts: Counter[int] = Counter()
    for m in all_pool_matches:
        if m.journee is not None:
            journee_counts[int(m.journee)] += 1
        h_id = m.home_team_id
        a_id = m.away_team_id
        if h_id is not None:
            team_match_counts[int(h_id)] += 1
        if a_id is not None:
            team_match_counts[int(a_id)] += 1
        if h_id is not None and a_id is not None and h_id != a_id:
            pair = (min(int(h_id), int(a_id)), max(int(h_id), int(a_id)))
            pairs_undirected[pair] += 1

    sorted_j = sorted(journee_counts)
    j_cnts = [journee_counts[j] for j in sorted_j]
    n_teams = len(team_ids)
    m_count = len(all_pool_matches)
    expected_single_rr = (n_teams * (n_teams - 1)) // 2 if n_teams >= 2 else 0
    distinct_pairs = len(pairs_undirected)
    max_pair_meetings = max(pairs_undirected.values(), default=0)
    max_team_matches = max(team_match_counts.values(), default=0)
    repeat_pair_ratio = (
        sum(1 for cnt in pairs_undirected.values() if cnt >= 2) / distinct_pairs if distinct_pairs > 0 else 0.0
    )
    coverage_single = (distinct_pairs / expected_single_rr) if expected_single_rr > 0 else 0.0

    is_cup_div = pool_division in (
        Division.COUPE_DE_FRANCE,
        Division.COUPE_DE_FRANCE_BEACH,
        Division.COUPE_DE_FRANCE_ASSIS,
        Division.COUPE_DE_FRANCE_SOURD,
    )
    up_name = (pool_name or "").upper()
    is_ko_hint = any(
        tok in up_name
        for tok in (
            "PHASE FINALE",
            "PHASES FINALES",
            "PLAYOFF",
            "PLAY-OFF",
            "PLAY OFF",
            "DEMI",
            "QUART",
            "8E",
            "16E",
            "FINALE",
            "ELIMINATION",
            "BARRAGE",
            "BRACKET",
        )
    )
    is_shrinking_cup = (
        len(j_cnts) >= 2
        and j_cnts[-1] == 1
        and j_cnts[-2] >= 2
        and (n_teams > 6 or (expected_single_rr > 0 and m_count < expected_single_rr))
    )
    is_monotonic_shrinking = (
        len(j_cnts) >= 2
        and all(j_cnts[i] >= j_cnts[i + 1] for i in range(len(j_cnts) - 1))
        and j_cnts[0] >= 2 * max(1, j_cnts[-1])
        and expected_single_rr > 0
        and m_count < expected_single_rr
    )
    is_single_day_bracket = (
        len(j_cnts) <= 1
        and n_teams >= 4
        and max_team_matches >= 2
        and expected_single_rr > 0
        and m_count < expected_single_rr
        and repeat_pair_ratio < 0.25
    )
    is_disjoint_round = max_team_matches == 1 and m_count >= 2 and (is_ko_hint or is_cup_div or 0 in journee_counts)

    if (m_count == 1 and n_teams <= 2) or (
        pool_division == Division.SUPERCOUPE and m_count <= 2 and max_pair_meetings <= 1
    ):
        detected_format = "single_match"
    elif n_teams == 2 and m_count == 2 and max_pair_meetings == 2:
        detected_format = "two_legged"
    elif (
        is_shrinking_cup
        or is_monotonic_shrinking
        or is_single_day_bracket
        or is_disjoint_round
        or (is_cup_div and n_teams > 8 and coverage_single < 0.7)
        or (is_ko_hint and n_teams >= 4 and coverage_single < 0.7 and repeat_pair_ratio < 0.25)
    ):
        detected_format = "knockout"
    elif pool_division == Division.COUPE_DE_FRANCE_JEUNES or (99 in journee_counts and len(j_cnts) >= 2):
        detected_format = "tournament"
    elif max_pair_meetings >= 3 or (expected_single_rr > 0 and m_count > expected_single_rr * 2.25):
        detected_format = "round_robin_multi"
    elif repeat_pair_ratio >= 0.4 or (
        expected_single_rr > 0 and m_count > expected_single_rr * 1.15 and max_pair_meetings >= 2
    ):
        detected_format = "round_robin_double"
    else:
        detected_format = "round_robin_single"

    format_labels = {
        "single_match": "Match unique",
        "two_legged": "Aller-Retour",
        "knockout": "Tableau (Bracket)",
        "tournament": "Tournoi multi-phases",
        "round_robin_single": "Poule simple",
        "round_robin_double": "Poule aller-retour",
        "round_robin_multi": "Poule multi-tours",
    }

    # Bracket / Rounds view
    bracket_rounds: list[dict[str, Any]] = []
    bracket_sections: list[dict[str, Any]] = []
    ko_ranking: list[dict[str, Any]] = []
    if detected_format in ("knockout", "tournament") and all_pool_matches:
        bracket_rounds, bracket_sections, ko_ranks = build_structured_bracket(all_pool_matches)
        if ko_ranks:
            team_by_id = {int(s["team_season_id"]): s for s in standings}
            for m in all_pool_matches:
                for ts_obj in (m.home_team, m.away_team):
                    if ts_obj is None:
                        continue
                    c_key = (
                        ("club", int(ts_obj.club_id))
                        if ts_obj.club_id is not None
                        else ("name", ts_obj.normalized_name)
                    )
                    rk = ko_ranks.get(c_key)
                    if rk is not None and not any(r["team_season_id"] == ts_obj.id for r in ko_ranking):
                        s_meta = team_by_id.get(ts_obj.id, {})
                        ko_ranking.append(
                            {
                                "rank": rk,
                                "team_season_id": ts_obj.id,
                                "team_name": ts_obj.name,
                                "club_id": s_meta.get("club_id"),
                                "club_logo_url": s_meta.get("club_logo_url"),
                                "club_colors": s_meta.get("club_colors", []),
                            }
                        )
            ko_ranking.sort(key=lambda r: (r["rank"], r["team_name"]))

    # Head-to-Head Matrix (for pools up to 18 teams with round-robin / tournament matches)
    h2h_matrix: dict[str, Any] | None = None
    if 2 <= n_teams <= 18 and detected_format not in ("knockout", "single_match", "two_legged"):
        cells: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for m in all_pool_matches:
            if m.home_team_id is None or m.away_team_id is None:
                continue
            key = f"{m.home_team_id}:{m.away_team_id}"
            cells[key].append(
                {
                    "match_id": m.id,
                    "code": m.code,
                    "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "status": m.status.value,
                    "home_sets": m.home_sets,
                    "away_sets": m.away_sets,
                    "home_won": (m.winner_team_id == m.home_team_id) if m.winner_team_id is not None else None,
                    "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
                }
            )
        if cells:
            h2h_matrix = {
                "teams": [team_meta[tid] for tid in team_ids],
                "cells": dict(cells),
            }

    if detected_format in ("single_match", "two_legged", "knockout"):
        evolution = {"by_journee": None, "by_date": None}

    format_analysis = {
        "type": detected_format,
        "label": format_labels.get(detected_format, "Poule"),
        "is_round_robin": detected_format.startswith("round_robin"),
        "announced_matches_count": m_count,
        "max_pair_meetings": max_pair_meetings,
        "bracket_rounds": bracket_rounds,
        "bracket_sections": bracket_sections,
        "ko_ranking": ko_ranking,
        "h2h_matrix": h2h_matrix,
    }
    return evolution, format_analysis


def _person_roles_summary(session: Session, person_id: int) -> dict[str, bool]:
    is_player = (
        session.scalar(select(PlayerCareerStatisticsModel.id).where(PlayerCareerStatisticsModel.person_id == person_id))
        is not None
    )
    is_coach = (
        session.scalar(select(CoachCareerStatisticsModel.id).where(CoachCareerStatisticsModel.person_id == person_id))
        is not None
    )
    is_referee = (
        session.scalar(
            select(RefereeCareerStatisticsModel.id).where(RefereeCareerStatisticsModel.person_id == person_id)
        )
        is not None
    )
    return {"is_player": is_player, "is_coach": is_coach, "is_referee": is_referee}


def get_player_detail(
    session: Session,
    person_id: int,
    *,
    season: str | None = None,
    team_season_id: int | None = None,
    min_team_matches: int | None = None,
) -> dict[str, Any] | None:
    """Return full adaptive profile for a player including career, multi-season evolution, positions, and match log."""
    person = session.scalar(select(PersonModel).where(PersonModel.id == person_id))
    if person is None:
        return None
    career = session.scalar(
        select(PlayerCareerStatisticsModel).where(PlayerCareerStatisticsModel.person_id == person_id)
    )
    roles = _person_roles_summary(session, person_id)

    season_rows = list(
        session.execute(
            select(
                PlayerSeasonStatisticsModel,
                SeasonModel,
                TeamSeasonModel,
                PoolModel,
                ClubModel,
                CompetitionModel.id,
                CompetitionModel.name,
                EntityModel.code_ffvb,
                TeamSeasonStatisticsModel,
            )
            .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
            .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
            .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
            .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .where(PlayerSeasonStatisticsModel.person_id == person_id)
            .order_by(desc(SeasonModel.start_year), PoolModel.code)
        ).all()
    )

    player_pool_ranks = _pool_ranks_for_ids(session, {pool.id for _pss, _sea, _ts, pool, *_rest in season_rows})

    seasons_breakdown: list[dict[str, Any]] = []
    available_seasons: set[str] = set()
    available_teams: list[dict[str, Any]] = []
    clubs_map: dict[int, dict[str, Any]] = {}
    career_season_divs: list[tuple[str, int, Division]] = []
    career_season_pairs: list[tuple[str, int]] = []
    organizer_ids: set[int] = set()
    latest_season_year = -1
    latest_club_id: int | None = None

    # Aggregate seasonal evolution chart data (grouped by season code)
    season_chart_acc: dict[str, dict[str, Any]] = {}
    palmares_regular: list[dict[str, Any]] = []
    cdf_palmares_groups: dict[tuple[str, str], list[tuple[Any, ...]]] = defaultdict(list)

    for pss, sea, ts, pool, club, comp_id, comp_name, org_code, tst in season_rows:
        available_seasons.add(sea.code)
        career_season_pairs.append((sea.code, sea.start_year))
        career_season_divs.append((sea.code, sea.start_year, pool.division))
        organizer_ids.add(pool.organizer_id)
        club_opt = cast(ClubModel | None, club)
        if sea.start_year > latest_season_year and club_opt is not None:
            latest_season_year = sea.start_year
            latest_club_id = club_opt.id
        available_teams.append(
            {
                "team_season_id": ts.id,
                "name": ts.name,
                "season": sea.code,
                "pool_code": pool.code,
                "division": pool.division.value,
            }
        )
        if club_opt is not None:
            entry = clubs_map.setdefault(
                club_opt.id,
                {
                    "id": club_opt.id,
                    "name": club_opt.name,
                    "code_ffvb": club_opt.code_ffvb,
                    "colors": parse_club_colors(club_opt.colors),
                    "logo_url": club_public_logo_url(club_opt),
                    "seasons": [],
                    "matches_played": 0,
                    "latest_year": -1,
                    "is_current": False,
                },
            )
            if sea.code not in entry["seasons"]:
                entry["seasons"].append(sea.code)
            entry["matches_played"] += pss.matches_played
            entry["latest_year"] = max(entry["latest_year"], sea.start_year)

        sm = as_dict(pss.metrics)
        tm = as_dict(tst.metrics) if tst else {}
        lvl_meta = get_level_meta(pool.division)
        _sw, _ps, _tb, fmt_label = _resolve_pool_match_format(pool, org_code)
        pr = player_pool_ranks.get(pool.id, {}).get(ts.id)
        row_obj = {
            "season": sea.code,
            "start_year": sea.start_year,
            "competition_id": comp_id,
            "competition_name": comp_name,
            "team_season_id": ts.id,
            "team_name": ts.name,
            "club_id": club.id if club else None,
            "club_name": club.name if club else None,
            "club_logo_url": club_public_logo_url(club) if club else None,
            "club_colors": parse_club_colors(club.colors) if club else [],
            "pool_id": pool.id,
            "pool_code": pool.code,
            "pool_name": pool.name,
            "division": pool.division.value,
            "level_meta": lvl_meta.to_dict(),
            "category": pool.category.value,
            "gender": pool.gender.value,
            "play_format": pool.play_format.value,
            "match_format_label": fmt_label,
            "pool_rank": pr["rank"] if pr else None,
            "pool_teams_count": pr["teams_count"] if pr else None,
            "pool_is_provisional": pr["is_provisional"] if pr else False,
            "team_wins": tst.wins if tst else 0,
            "team_losses": tst.losses if tst else 0,
            "matches_listed": pss.matches_listed,
            "matches_played": pss.matches_played,
            "sets_played": pss.sets_played,
            "sets_started": int(sm.get("sets_started", 0) or 0),
            "sets_subbed_in": int(sm.get("sets_subbed_in", 0) or 0),
            "wins": int(sm.get("wins", 0) or 0),
            "losses": int(sm.get("losses", 0) or 0),
            "win_pct": sm.get("win_pct"),
            "service_turns": pss.service_turns,
            "serves_attempted": int(sm.get("serves_attempted", 0) or 0),
            "points_won_serving": pss.points_won_serving,
            "break_point_pct": sm.get("break_point_pct"),
            "max_service_run": int(sm.get("max_service_run", 0) or 0),
            "max_bp_run": int(sm.get("max_bp_run", 0) or 0),
            "avg_service_run": sm.get("avg_service_run"),
            "runs_3_plus": int(sm.get("runs_3_plus", 0) or 0),
            "runs_5_plus": int(sm.get("runs_5_plus", 0) or 0),
            "court_presence_pct": sm.get("court_presence_pct"),
            "avg_match_presence_pct": sm.get("avg_match_presence_pct"),
            "court_time_minutes": sm.get("court_time_minutes"),
            "matches_dnp": sm.get("matches_dnp"),
            "matches_full_starter": sm.get("matches_full_starter"),
            "matches_ever_present": sm.get("matches_ever_present"),
            "team_point_diff": int(sm.get("team_point_diff_when_started", 0) or 0),
            "on_court_point_diff": int(sm.get("on_court_point_diff", 0) or 0),
            "rotation_stats": as_dict(sm.get("rotation_stats")),
            "captain_matches": int(sm.get("captain_matches", 0) or 0),
            "libero_matches": int(sm.get("libero_matches", 0) or 0),
            "tiebreaks_played": int(sm.get("tiebreaks_played", 0) or 0),
            "tiebreaks_won": int(sm.get("tiebreaks_won", 0) or 0),
            "five_set_matches": int(sm.get("five_set_matches", 0) or 0),
            "pro": sm.get("pro"),
        }
        seasons_breakdown.append(row_obj)

        if _is_cdf_jeunes_pool(pool, org_code):
            skey, stitle = extract_competition_series(
                comp_name, org_code, sea.code, divisions=[pool.division.value], pool_codes=[pool.code]
            )
            if skey and stitle:
                cdf_palmares_groups[(sea.code, skey)].append(
                    (pss, sea, ts, pool, club, comp_id, comp_name, org_code, stitle, fmt_label, sm)
                )
            else:
                cdf_palmares_groups[(sea.code, f"pool:{pool.id}")].append(
                    (pss, sea, ts, pool, club, comp_id, comp_name, org_code, comp_name, fmt_label, sm)
                )
        else:
            p_rank = pr["rank"] if pr else None
            p_tot = pr["teams_count"] if pr else None
            p_prov = pr["is_provisional"] if pr else False
            team_mj = int(tst.matches_played) if tst else max(int(pss.matches_listed), int(pss.matches_played))
            m_pres_pct = (
                min(100.0, round(float(pss.matches_listed) / float(team_mj) * 100.0, 1)) if team_mj > 0 else None
            )
            if p_rank is not None:
                if pool.division == Division.SUPERCOUPE and not p_prov:
                    res_lbl = "🏆 Vainqueur" if (tst and tst.wins > 0) else "Finaliste"
                elif p_rank == 1 and not p_prov:
                    res_lbl = f"🥇 1er / {p_tot}" if p_tot else "🥇 1er"
                else:
                    res_lbl = f"{p_rank}e / {p_tot}" if p_tot else f"{p_rank}e"
            else:
                res_lbl = None
            palmares_regular.append(
                {
                    "season": sea.code,
                    "start_year": sea.start_year,
                    "prestige": lvl_meta.prestige,
                    "competition_id": comp_id,
                    "competition_name": comp_name,
                    "team_season_id": ts.id,
                    "team_name": ts.name,
                    "pool_id": pool.id,
                    "pool_code": pool.code,
                    "division": pool.division.value,
                    "level_meta": lvl_meta.to_dict(),
                    "category": pool.category.value,
                    "gender": pool.gender.value,
                    "match_format_label": fmt_label,
                    "club_id": club.id if club else None,
                    "club_name": club.name if club else None,
                    "club_logo_url": club_public_logo_url(club) if club else None,
                    "club_colors": parse_club_colors(club.colors) if club else [],
                    "is_cdf_consolidated": False,
                    "tours_played": 1,
                    "reached_phase_finale": False,
                    "final_rank": p_rank if not p_prov else None,
                    "pool_rank": p_rank,
                    "pool_teams_count": p_tot,
                    "pool_is_provisional": p_prov,
                    "result_label": res_lbl,
                    "team_matches_played": team_mj,
                    "team_wins": tst.wins if tst else 0,
                    "team_losses": tst.losses if tst else 0,
                    "team_win_pct": tm.get("win_pct"),
                    "player_matches_listed": pss.matches_listed,
                    "player_matches_played": pss.matches_played,
                    "match_presence_pct": m_pres_pct,
                    "player_sets_played": pss.sets_played,
                    "player_sets_started": int(sm.get("sets_started", 0) or 0),
                    "player_wins": int(sm.get("wins", 0) or 0),
                    "player_losses": int(sm.get("losses", 0) or 0),
                    "player_win_pct": sm.get("win_pct"),
                    "rallies_played": int(sm.get("rallies_played", 0) or 0),
                    "match_rallies_known": int(sm.get("match_rallies_known", 0) or 0),
                    "court_presence_pct": sm.get("court_presence_pct"),
                    "court_time_minutes": sm.get("court_time_minutes"),
                    "known_duration_minutes": sm.get("known_duration_minutes"),
                    "libero_matches": int(sm.get("libero_matches", 0) or 0),
                    "break_point_pct": sm.get("break_point_pct"),
                    "points_won_serving": pss.points_won_serving,
                    "team_point_diff": int(sm.get("team_point_diff_when_started", 0) or 0),
                }
            )

        sc = season_chart_acc.setdefault(
            sea.code,
            {
                "season": sea.code,
                "start_year": sea.start_year,
                "matches_played": 0,
                "sets_played": 0,
                "wins": 0,
                "losses": 0,
                "serves_attempted": 0,
                "points_won_serving": 0,
                "max_service_run": 0,
            },
        )
        sc["matches_played"] += row_obj["matches_played"]
        sc["sets_played"] += row_obj["sets_played"]
        sc["wins"] += row_obj["wins"]
        sc["losses"] += row_obj["losses"]
        sc["serves_attempted"] += row_obj["serves_attempted"]
        sc["points_won_serving"] += row_obj["points_won_serving"]
        sc["max_service_run"] = max(sc["max_service_run"], row_obj["max_service_run"])

    # Consolidate CDF Jeunes palmarès rows across tours
    palmares_cdf: list[dict[str, Any]] = []
    tourney_cache: dict[tuple[int, int, str], dict[str, Any] | None] = {}
    for (scode, _skey), grp in cdf_palmares_groups.items():
        first_pss, first_sea, first_ts, first_pool, first_club, first_cid, _cname, org_code, stitle, fmt_label, _sm = (
            grp[0]
        )
        last_ts = grp[-1][2]
        last_pool = grp[-1][3]
        t_key = (first_sea.id, first_pool.organizer_id, stitle)
        if t_key not in tourney_cache:
            tourney_cache[t_key] = build_cdf_tournament_view(
                session,
                season_id=first_sea.id,
                season_code=scode,
                organizer_id=first_pool.organizer_id,
                organizer_code=org_code,
                series_title=stitle,
            )
        tourney = tourney_cache[t_key]
        matched_cc = None
        if tourney:
            group_ts_ids = {item[2].id for item in grp}
            usable_club = first_club is not None and (first_club.code_ffvb or "").strip() != "9990001"
            club_key_str = f"club:{first_club.id}" if usable_club else f"name:{first_ts.normalized_name}"
            for cc in tourney["club_campaigns"]:
                if cc["key_str"] == club_key_str or cc["team_season_id"] in group_ts_ids:
                    matched_cc = cc
                    break

        p_listed = sum(x[0].matches_listed for x in grp)
        p_played = sum(x[0].matches_played for x in grp)
        p_sets = sum(x[0].sets_played for x in grp)
        p_started = sum(int(x[10].get("sets_started", 0) or 0) for x in grp)
        p_wins = sum(int(x[10].get("wins", 0) or 0) for x in grp)
        p_losses = sum(int(x[10].get("losses", 0) or 0) for x in grp)
        p_serves = sum(int(x[10].get("serves_attempted", 0) or 0) for x in grp)
        p_bp_won = sum(x[0].points_won_serving for x in grp)
        p_rallies = sum(int(x[10].get("rallies_played", 0) or 0) for x in grp)
        p_known_rallies = sum(int(x[10].get("match_rallies_known", 0) or 0) for x in grp)
        p_ctime = sum(float(x[10].get("court_time_minutes", 0) or 0) for x in grp)
        p_ktime = sum(float(x[10].get("known_duration_minutes", 0) or 0) for x in grp)
        p_tpd = sum(int(x[10].get("team_point_diff_when_started", 0) or 0) for x in grp)
        presence_pct = safe_pct(p_rallies, p_known_rallies)
        if presence_pct is None and p_ktime > 0:
            presence_pct = round(p_ctime / p_ktime * 100.0, 2)
        if presence_pct is None:
            pcts = [x[10].get("court_presence_pct") for x in grp if x[10].get("court_presence_pct") is not None]
            if pcts:
                presence_pct = round(sum(float(v) for v in pcts) / len(pcts), 2)

        p_libero = sum(int(x[10].get("libero_matches", 0) or 0) for x in grp)
        cdf_team_mj = int(matched_cc["matches_played"]) if matched_cc else max(p_listed, p_played)
        cdf_match_pres = min(100.0, round(float(p_listed) / float(cdf_team_mj) * 100.0, 1)) if cdf_team_mj > 0 else None
        is_sea_finished = _is_season_finished(first_sea)
        lvl_meta = get_level_meta(Division.COUPE_DE_FRANCE_JEUNES)
        palmares_cdf.append(
            {
                "season": scode,
                "start_year": first_sea.start_year,
                "prestige": lvl_meta.prestige,
                "competition_id": first_cid,
                "competition_name": stitle,
                "team_season_id": matched_cc["team_season_id"] if matched_cc else last_ts.id,
                "team_name": matched_cc["team_name"] if matched_cc else first_ts.name,
                "pool_id": last_pool.id,
                "pool_code": last_pool.code,
                "division": Division.COUPE_DE_FRANCE_JEUNES.value,
                "level_meta": lvl_meta.to_dict(),
                "category": first_pool.category.value,
                "gender": first_pool.gender.value,
                "match_format_label": fmt_label,
                "club_id": first_club.id if first_club else None,
                "club_name": first_club.name if first_club else None,
                "club_logo_url": club_public_logo_url(first_club) if first_club else None,
                "club_colors": parse_club_colors(first_club.colors) if first_club else [],
                "is_cdf_consolidated": True,
                "tours_played": matched_cc["tours_played"] if matched_cc else len(grp),
                "reached_phase_finale": matched_cc["reached_phase_finale"] if matched_cc else False,
                "final_rank": matched_cc["final_rank"] if matched_cc else None,
                "pool_rank": matched_cc["final_rank"] if matched_cc else None,
                "pool_teams_count": tourney["teams_count"] if tourney else None,
                "pool_is_provisional": not (
                    is_sea_finished or (matched_cc is not None and matched_cc.get("final_rank") is not None)
                ),
                "result_label": matched_cc["result_label"] if matched_cc else f"{len(grp)} tour(s)",
                "team_matches_played": cdf_team_mj,
                "team_wins": matched_cc["wins"] if matched_cc else p_wins,
                "team_losses": matched_cc["losses"] if matched_cc else p_losses,
                "team_win_pct": matched_cc["win_pct"] if matched_cc else safe_pct(p_wins, p_wins + p_losses),
                "player_matches_listed": p_listed,
                "player_matches_played": p_played,
                "match_presence_pct": cdf_match_pres,
                "player_sets_played": p_sets,
                "player_sets_started": p_started,
                "player_wins": p_wins,
                "player_losses": p_losses,
                "player_win_pct": safe_pct(p_wins, p_wins + p_losses),
                "rallies_played": p_rallies,
                "match_rallies_known": p_known_rallies,
                "court_presence_pct": presence_pct,
                "court_time_minutes": round(p_ctime, 1) if p_ctime > 0 else None,
                "known_duration_minutes": round(p_ktime, 1) if p_ktime > 0 else None,
                "libero_matches": p_libero,
                "break_point_pct": safe_pct(p_bp_won, p_serves),
                "points_won_serving": p_bp_won,
                "team_point_diff": p_tpd,
            }
        )

    palmares = sorted(
        palmares_regular + palmares_cdf,
        key=lambda r: (-int(r["start_year"]), int(r["prestige"]), -int(r["player_matches_played"]), r["team_name"]),
    )
    if min_team_matches is not None and min_team_matches > 0:
        palmares = [r for r in palmares if int(r.get("team_matches_played", 0) or 0) >= min_team_matches]
    tot_ral = sum(int(r.get("rallies_played", 0) or 0) for r in palmares)
    tot_kral = sum(int(r.get("match_rallies_known", 0) or 0) for r in palmares)
    overall_presence = safe_pct(tot_ral, tot_kral)
    if overall_presence is None:
        p_vals = [float(r["court_presence_pct"]) for r in palmares if r.get("court_presence_pct") is not None]
        if p_vals:
            overall_presence = round(sum(p_vals) / len(p_vals), 2)
    tot_listed = sum(int(r.get("player_matches_listed", 0) or 0) for r in palmares)
    tot_team_mj = sum(int(r.get("team_matches_played", 0) or 0) for r in palmares)
    overall_match_presence = (
        min(100.0, round(float(tot_listed) / float(tot_team_mj) * 100.0, 1)) if tot_team_mj > 0 else None
    )
    palmares_summary = {
        "competitions_count": len(palmares),
        "titles_count": sum(1 for r in palmares if r.get("final_rank") == 1),
        "podiums_count": sum(1 for r in palmares if r.get("final_rank") is not None and int(r["final_rank"]) <= 3),
        "phase_finale_count": sum(1 for r in palmares if r.get("reached_phase_finale")),
        "avg_match_presence_pct": overall_match_presence,
        "avg_court_presence_pct": overall_presence,
        "best_level": min(palmares, key=lambda r: int(r["prestige"]))["level_meta"] if palmares else None,
    }

    season_evolution = sorted(season_chart_acc.values(), key=lambda x: int(x["start_year"]))
    for s_ev in season_evolution:
        s_ev["win_pct"] = safe_pct(s_ev["wins"], s_ev["wins"] + s_ev["losses"])
        s_ev["break_point_pct"] = safe_pct(s_ev["points_won_serving"], s_ev["serves_attempted"])

    # Match log (filtered by season / team_season_id)
    m_stmt = (
        select(PlayerMatchStatisticsModel, MatchModel, MatchPlayerModel, SeasonModel.code, PoolModel)
        .join(MatchModel, PlayerMatchStatisticsModel.match_id == MatchModel.id)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .join(
            MatchPlayerModel,
            (MatchPlayerModel.match_id == PlayerMatchStatisticsModel.match_id)
            & (MatchPlayerModel.person_id == PlayerMatchStatisticsModel.person_id)
            & (MatchPlayerModel.team_season_id == PlayerMatchStatisticsModel.team_season_id),
        )
        .where(PlayerMatchStatisticsModel.person_id == person_id)
        .options(
            selectinload(MatchModel.organizer),
            selectinload(MatchModel.home_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.away_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.venue)
            .options(SAFE_VENUE_LOAD)
            .selectinload(VenueModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.sets),
        )
        .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
    )
    if season:
        m_stmt = m_stmt.where(SeasonModel.code == season)
    if team_season_id is not None:
        m_stmt = m_stmt.where(PlayerMatchStatisticsModel.team_season_id == team_season_id)

    match_rows = list(session.execute(m_stmt).all())
    matches_out: list[dict[str, Any]] = []
    jerseys_by_club: dict[tuple[int, int | None], dict[str, Any]] = {}
    filtered_divs: list[Division] = []
    match_dates_observed: list[date] = []
    filtered_summary: dict[str, Any] = {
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
        "sets_completed": 0,
        "sets_played": 0,
        "wins": 0,
        "losses": 0,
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
        "srv_dists": [],
        "bp_dists": [],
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
        "team_point_diff": 0,
        "captain_matches": 0,
        "libero_matches": 0,
        "tiebreaks_played": 0,
        "tiebreaks_won": 0,
        "five_set_matches": 0,
        "sanctions_count": 0,
    }
    rot_acc: dict[str, dict[str, Any]] = {}
    pro_acc = _make_pro_acc()

    for pms, m, mp, scode, pool in match_rows:
        pm = as_dict(pms.metrics)
        is_home = m.home_team_id == pms.team_season_id
        my_team = m.home_team if is_home else m.away_team
        opp_team = m.away_team if is_home else m.home_team
        my_club = my_team.club if my_team else None
        opp_club = opp_team.club if opp_team else None

        if m.scheduled_date is not None:
            match_dates_observed.append(m.scheduled_date)
        if pool.division != Division.UNKNOWN:
            filtered_divs.append(pool.division)

        if mp.jersey is not None:
            j_key = (mp.jersey, my_club.id if my_club else None)
            j_entry = jerseys_by_club.setdefault(
                j_key,
                {
                    "number": mp.jersey,
                    "matches": 0,
                    "club_id": my_club.id if my_club else None,
                    "club_name": my_club.name if my_club else (my_team.name if my_team else None),
                    "club_colors": parse_club_colors(my_club.colors) if my_club else [],
                    "club_logo_url": club_public_logo_url(my_club) if my_club else None,
                    "seasons": [],
                    "last_date": None,
                    "is_libero": False,
                },
            )
            j_entry["matches"] += 1
            if scode not in j_entry["seasons"]:
                j_entry["seasons"].append(scode)
            if mp.is_libero:
                j_entry["is_libero"] = True
            if m.scheduled_date is not None:
                d_iso = m.scheduled_date.isoformat()
                if j_entry["last_date"] is None or d_iso > j_entry["last_date"]:
                    j_entry["last_date"] = d_iso
        played_match = pms.sets_played > 0
        won_match: bool | None = None
        if m.winner_team_id is not None:
            won_match = m.winner_team_id == pms.team_season_id

        filtered_summary["matches_listed"] += 1
        if played_match:
            filtered_summary["matches_played"] += 1
            if won_match is True:
                filtered_summary["wins"] += 1
            elif won_match is False:
                filtered_summary["losses"] += 1
        filtered_summary["sets_started"] += pms.sets_started
        filtered_summary["sets_subbed_in"] += pms.sets_subbed_in
        filtered_summary["sets_subbed_out"] += int(pm.get("sets_subbed_out", 0) or 0)
        filtered_summary["sets_completed"] += int(pm.get("sets_completed", 0) or 0)
        filtered_summary["sets_played"] += pms.sets_played
        lineup_known = bool(pm.get("lineup_known")) and not mp.is_libero
        if lineup_known:
            filtered_summary["matches_lineup_known"] += 1
            if pm.get("is_dnp") is True:
                filtered_summary["matches_dnp"] += 1
            if pm.get("is_full_starter") is True:
                filtered_summary["matches_full_starter"] += 1
            if pm.get("is_ever_present") is True:
                filtered_summary["matches_ever_present"] += 1
            if pm.get("is_sub_only") is True:
                filtered_summary["matches_sub_only"] += 1
            rp = pm.get("rallies_played")
            mr = pm.get("match_rallies_known")
            cpct = pm.get("court_presence_pct")
            if rp is not None and mr is not None and int(mr) > 0:
                filtered_summary["rallies_played"] += int(rp)
                filtered_summary["match_rallies_known"] += int(mr)
            if cpct is not None:
                filtered_summary["presence_pct_sum"] += float(cpct)
                filtered_summary["presence_pct_cnt"] += 1
            ct = pm.get("court_time_minutes")
            kd = pm.get("known_duration_minutes")
            if ct is not None and kd is not None and float(kd) > 0:
                filtered_summary["court_time_minutes"] += float(ct)
                filtered_summary["known_duration_minutes"] += float(kd)
                filtered_summary["duration_matches_cnt"] += 1
        filtered_summary["on_court_points_for"] += int(pm.get("on_court_points_for", 0) or 0)
        filtered_summary["on_court_points_against"] += int(pm.get("on_court_points_against", 0) or 0)
        filtered_summary["service_turns"] += pms.service_turns
        filtered_summary["serves_attempted"] += int(pm.get("serves_attempted", 0) or 0)
        filtered_summary["points_won_serving"] += pms.points_won_serving
        filtered_summary["max_service_run"] = max(filtered_summary["max_service_run"], pms.max_service_run)
        filtered_summary["max_bp_run"] = max(filtered_summary["max_bp_run"], int(pm.get("max_bp_run", 0) or 0))
        filtered_summary["runs_3_plus"] += int(pm.get("runs_3_plus", 0) or 0)
        filtered_summary["runs_5_plus"] += int(pm.get("runs_5_plus", 0) or 0)
        filtered_summary["bp_runs_3_plus"] += int(pm.get("bp_runs_3_plus", 0) or 0)
        filtered_summary["bp_runs_5_plus"] += int(pm.get("bp_runs_5_plus", 0) or 0)
        filtered_summary["single_serve_turns"] += int(pm.get("single_serve_turns", 0) or 0)
        filtered_summary["zero_point_turns"] += int(pm.get("zero_point_turns", 0) or 0)
        if isinstance(pm.get("service_run_distribution"), dict) and pm["service_run_distribution"]:
            filtered_summary["srv_dists"].append(pm["service_run_distribution"])
        if isinstance(pm.get("bp_run_distribution"), dict) and pm["bp_run_distribution"]:
            filtered_summary["bp_dists"].append(pm["bp_run_distribution"])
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
            filtered_summary[ck] += int(pm.get(ck, 0) or 0)
        filtered_summary["team_point_diff"] += int(pm.get("team_point_diff_when_started", 0) or 0)
        if mp.is_captain:
            filtered_summary["captain_matches"] += 1
        if mp.is_libero:
            filtered_summary["libero_matches"] += 1
        if pms.sets_played > 0:
            if pm.get("tiebreak_played"):
                filtered_summary["tiebreaks_played"] += 1
                if won_match is True:
                    filtered_summary["tiebreaks_won"] += 1
            if pm.get("five_set_match"):
                filtered_summary["five_set_matches"] += 1
        filtered_summary["sanctions_count"] += pms.sanctions_count
        accumulate_player_rotation_dict(rot_acc, pm.get("rotation_stats"))
        _accumulate_pro_metrics(pro_acc, pm.get("pro"), sets_count=pms.sets_played)

        lvl_meta = get_level_meta(pool.division)
        m_lat, m_lng, m_prec, m_city, m_venue_name = _match_venue_geo(m)
        set_scores = [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)]
        org_code = m.organizer.code_ffvb if m.organizer else None
        has_detailed_stats = bool(m.has_fdme or pms.sets_played > 0 or lineup_known or pms.service_turns > 0)
        matches_out.append(
            {
                "match_id": m.id,
                "code": m.code,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "season": scode,
                "pool_id": pool.id,
                "pool_code": pool.code,
                "pool_name": pool.name,
                "division": pool.division.value,
                "category": pool.category.value,
                "gender": pool.gender.value,
                "echelon": pool.echelon.value,
                "level_rank": lvl_meta.rank,
                "level_label": lvl_meta.label,
                "level_short": lvl_meta.short,
                "level_tier": lvl_meta.tier,
                "level_color": lvl_meta.color,
                "team_season_id": pms.team_season_id,
                "team_name": my_team.name if my_team else None,
                "team_club_id": my_club.id if my_club else None,
                "team_logo_url": club_public_logo_url(my_club) if my_club else None,
                "team_colors": parse_club_colors(my_club.colors) if my_club else [],
                "opponent_id": opp_team.id if opp_team else None,
                "opponent_name": opp_team.name if opp_team else None,
                "opponent_club_id": opp_club.id if opp_club else None,
                "opponent_logo_url": club_public_logo_url(opp_club) if opp_club else None,
                "opponent_colors": parse_club_colors(opp_club.colors) if opp_club else [],
                "is_home": is_home,
                "score": f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else None,
                "set_scores": set_scores,
                "duration_minutes": m.duration_minutes,
                "won": won_match,
                "has_fdme": m.has_fdme,
                "has_detailed_stats": has_detailed_stats,
                "ffvb_fdme_url": ffvb_fdme_url(scode, org_code, m.code) if m.has_fdme else None,
                "ffvb_pool_url": ffvb_pool_url(
                    scode, org_code, pool.code, division_code=pool.division_code, tour=pool.tour
                ),
                "jersey": mp.jersey,
                "is_captain": mp.is_captain,
                "is_libero": mp.is_libero,
                "lineup_known": lineup_known,
                "sets_started": pms.sets_started,
                "sets_subbed_in": pms.sets_subbed_in,
                "sets_played": pms.sets_played,
                "court_presence_pct": None if mp.is_libero else pm.get("court_presence_pct"),
                "court_time_minutes": None if mp.is_libero else pm.get("court_time_minutes"),
                "is_dnp": None if mp.is_libero else pm.get("is_dnp"),
                "is_ever_present": None if mp.is_libero else pm.get("is_ever_present"),
                "on_court_point_diff": pm.get("on_court_point_diff"),
                "service_turns": pms.service_turns,
                "serves_attempted": int(pm.get("serves_attempted", 0) or 0),
                "points_won_serving": pms.points_won_serving,
                "break_point_pct": pm.get("break_point_pct"),
                "max_service_run": pms.max_service_run,
                "max_bp_run": int(pm.get("max_bp_run", 0) or 0),
                "team_point_diff": pm.get("team_point_diff_when_started"),
                "venue_id": m.venue.id if m.venue else None,
                "venue_name": m_venue_name,
                "venue_city": m_city,
                "latitude": m_lat,
                "longitude": m_lng,
                "coord_precision": m_prec,
                "pro": pm.get("pro"),
            }
        )

    player_rot_stats = finalize_player_rotation_dict(rot_acc)
    f_srv_dist = merge_int_distributions(filtered_summary["srv_dists"])
    f_bp_dist = merge_int_distributions(filtered_summary["bp_dists"])
    has_f_pres = filtered_summary["matches_lineup_known"] > 0 and filtered_summary["match_rallies_known"] > 0
    has_f_dur = filtered_summary["matches_lineup_known"] > 0 and filtered_summary["known_duration_minutes"] > 0
    summary_payload: dict[str, Any] = {
        "matches_listed": filtered_summary["matches_listed"],
        "matches_played": filtered_summary["matches_played"],
        "matches_lineup_known": filtered_summary["matches_lineup_known"],
        "matches_dnp": filtered_summary["matches_dnp"] if filtered_summary["matches_lineup_known"] > 0 else None,
        "matches_full_starter": (
            filtered_summary["matches_full_starter"] if filtered_summary["matches_lineup_known"] > 0 else None
        ),
        "matches_ever_present": (
            filtered_summary["matches_ever_present"] if filtered_summary["matches_lineup_known"] > 0 else None
        ),
        "matches_sub_only": (
            filtered_summary["matches_sub_only"] if filtered_summary["matches_lineup_known"] > 0 else None
        ),
        "sets_started": filtered_summary["sets_started"],
        "sets_subbed_in": filtered_summary["sets_subbed_in"],
        "sets_subbed_out": filtered_summary["sets_subbed_out"],
        "sets_completed": filtered_summary["sets_completed"],
        "sets_played": filtered_summary["sets_played"],
        "wins": filtered_summary["wins"],
        "losses": filtered_summary["losses"],
        "win_pct": safe_pct(filtered_summary["wins"], filtered_summary["wins"] + filtered_summary["losses"]),
        "court_presence_pct": (
            round(filtered_summary["rallies_played"] / filtered_summary["match_rallies_known"] * 100.0, 2)
            if has_f_pres
            else None
        ),
        "avg_match_presence_pct": (
            round(filtered_summary["presence_pct_sum"] / filtered_summary["presence_pct_cnt"], 2)
            if filtered_summary["presence_pct_cnt"] > 0
            else None
        ),
        "court_time_minutes": round(filtered_summary["court_time_minutes"], 1) if has_f_dur else None,
        "avg_court_time_per_match": (
            round(filtered_summary["court_time_minutes"] / filtered_summary["duration_matches_cnt"], 1)
            if has_f_dur and filtered_summary["duration_matches_cnt"] > 0
            else None
        ),
        "on_court_points_for": filtered_summary["on_court_points_for"],
        "on_court_points_against": filtered_summary["on_court_points_against"],
        "on_court_point_diff": filtered_summary["on_court_points_for"] - filtered_summary["on_court_points_against"],
        "service_turns": filtered_summary["service_turns"],
        "serves_attempted": filtered_summary["serves_attempted"],
        "points_won_serving": filtered_summary["points_won_serving"],
        "break_point_pct": safe_pct(filtered_summary["points_won_serving"], filtered_summary["serves_attempted"]),
        "avg_bp_per_turn": safe_div(filtered_summary["points_won_serving"], filtered_summary["service_turns"]),
        "avg_service_run": safe_div(filtered_summary["serves_attempted"], filtered_summary["service_turns"]),
        "median_service_run": distribution_median(f_srv_dist),
        "max_service_run": filtered_summary["max_service_run"],
        "max_bp_run": filtered_summary["max_bp_run"],
        "runs_3_plus": filtered_summary["runs_3_plus"],
        "runs_5_plus": filtered_summary["runs_5_plus"],
        "bp_runs_3_plus": filtered_summary["bp_runs_3_plus"],
        "bp_runs_5_plus": filtered_summary["bp_runs_5_plus"],
        "single_serve_turns": filtered_summary["single_serve_turns"],
        "zero_point_turns": filtered_summary["zero_point_turns"],
        "service_run_distribution": f_srv_dist,
        "bp_run_distribution": f_bp_dist,
        "serves_under_mp_pressure": filtered_summary["serves_under_mp_pressure"],
        "serves_under_mp_saved": filtered_summary["serves_under_mp_saved"],
        "serves_under_mp_lost": filtered_summary["serves_under_mp_lost"],
        "serves_under_sp_pressure": filtered_summary["serves_under_sp_pressure"],
        "serves_under_sp_saved": filtered_summary["serves_under_sp_saved"],
        "serves_under_sp_lost": filtered_summary["serves_under_sp_lost"],
        "serves_for_mp": filtered_summary["serves_for_mp"],
        "serves_for_mp_converted": filtered_summary["serves_for_mp_converted"],
        "serves_for_sp": filtered_summary["serves_for_sp"],
        "serves_for_sp_converted": filtered_summary["serves_for_sp_converted"],
        "money_time_serves": filtered_summary["money_time_serves"],
        "money_time_bp": filtered_summary["money_time_bp"],
        "subs_in": filtered_summary["subs_in"],
        "subs_out": filtered_summary["subs_out"],
        "closed_subs": filtered_summary["closed_subs"],
        "open_subs": max(0, filtered_summary["subs_in"] - filtered_summary["closed_subs"]),
        "avg_entry_score_diff": (
            round(filtered_summary["sub_entry_score_diff_sum"] / filtered_summary["sub_entry_score_diff_cnt"], 2)
            if filtered_summary["sub_entry_score_diff_cnt"] > 0
            else None
        ),
        "team_point_diff": filtered_summary["team_point_diff"],
        "captain_matches": filtered_summary["captain_matches"],
        "libero_matches": filtered_summary["libero_matches"],
        "tiebreaks_played": filtered_summary["tiebreaks_played"],
        "tiebreaks_won": filtered_summary["tiebreaks_won"],
        "five_set_matches": filtered_summary["five_set_matches"],
        "sanctions_count": filtered_summary["sanctions_count"],
        "rotation_stats": player_rot_stats,
        "pro": _finalize_pro_metrics(pro_acc),
    }

    career_dict = None
    if career is not None:
        cm = as_dict(career.metrics)
        career_dict = {
            "seasons_played": career.seasons_played,
            "teams_count": career.teams_count,
            "clubs_count": career.clubs_count,
            "matches_listed": career.matches_listed,
            "matches_played": career.matches_played,
            "matches_lineup_known": cm.get("matches_lineup_known", 0),
            "matches_dnp": cm.get("matches_dnp"),
            "matches_full_starter": cm.get("matches_full_starter"),
            "matches_ever_present": cm.get("matches_ever_present"),
            "matches_sub_only": cm.get("matches_sub_only"),
            "sets_started": career.sets_started,
            "sets_subbed_in": career.sets_subbed_in,
            "sets_subbed_out": int(cm.get("sets_subbed_out", 0) or 0),
            "sets_completed": int(cm.get("sets_completed", 0) or 0),
            "sets_played": career.sets_played,
            "wins": career.wins,
            "losses": career.losses,
            "win_pct": cm.get("win_pct"),
            "court_presence_pct": cm.get("court_presence_pct"),
            "avg_match_presence_pct": cm.get("avg_match_presence_pct"),
            "court_time_minutes": cm.get("court_time_minutes"),
            "avg_court_time_per_match": cm.get("avg_court_time_per_match"),
            "on_court_point_diff": int(cm.get("on_court_point_diff", 0) or 0),
            "service_turns": career.service_turns,
            "serves_attempted": career.serves_attempted,
            "points_won_serving": career.points_won_serving,
            "break_point_pct": cm.get("break_point_pct"),
            "avg_bp_per_turn": cm.get("avg_bp_per_turn"),
            "avg_service_run": cm.get("avg_service_run"),
            "median_service_run": cm.get("median_service_run"),
            "max_service_run": career.max_service_run,
            "max_bp_run": int(cm.get("max_bp_run", 0) or 0),
            "runs_3_plus": int(cm.get("runs_3_plus", 0) or 0),
            "runs_5_plus": int(cm.get("runs_5_plus", 0) or 0),
            "bp_runs_3_plus": int(cm.get("bp_runs_3_plus", 0) or 0),
            "bp_runs_5_plus": int(cm.get("bp_runs_5_plus", 0) or 0),
            "single_serve_turns": int(cm.get("single_serve_turns", 0) or 0),
            "zero_point_turns": int(cm.get("zero_point_turns", 0) or 0),
            "service_run_distribution": as_dict(cm.get("service_run_distribution")),
            "bp_run_distribution": as_dict(cm.get("bp_run_distribution")),
            "serves_under_mp_pressure": int(cm.get("serves_under_mp_pressure", 0) or 0),
            "serves_under_mp_saved": int(cm.get("serves_under_mp_saved", 0) or 0),
            "serves_for_mp": int(cm.get("serves_for_mp", 0) or 0),
            "serves_for_mp_converted": int(cm.get("serves_for_mp_converted", 0) or 0),
            "subs_in": int(cm.get("subs_in", 0) or 0),
            "subs_out": int(cm.get("subs_out", 0) or 0),
            "closed_subs": int(cm.get("closed_subs", 0) or 0),
            "team_point_diff": int(cm.get("team_point_diff_when_started", 0) or 0),
            "captain_matches": int(cm.get("captain_matches", 0) or 0),
            "libero_matches": int(cm.get("libero_matches", 0) or 0),
            "tiebreaks_played": int(cm.get("tiebreaks_played", 0) or 0),
            "tiebreaks_won": int(cm.get("tiebreaks_won", 0) or 0),
            "five_set_matches": int(cm.get("five_set_matches", 0) or 0),
            "sanctions_count": career.sanctions_count,
            "rotation_stats": as_dict(cm.get("rotation_stats")),
            "pro": cm.get("pro"),
        }

    role_est = session.scalar(select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id == person_id))
    match_ids_list = [int(item["match_id"]) for item in matches_out if item.get("match_id") is not None]
    match_role_map: dict[int, PlayerMatchRoleModel] = {}
    if match_ids_list:
        for mr in session.scalars(
            select(PlayerMatchRoleModel).where(
                PlayerMatchRoleModel.person_id == person_id,
                PlayerMatchRoleModel.match_id.in_(match_ids_list),
            )
        ).all():
            match_role_map[mr.match_id] = mr
    for m_item in matches_out:
        mr = match_role_map.get(int(m_item["match_id"]))
        if mr is not None:
            m_item["estimated_role"] = mr.estimated_role.value
            m_item["secondary_role"] = mr.secondary_role.value if mr.secondary_role else None
            m_item["role_confidence"] = mr.confidence
            m_item["role_evidence"] = mr.evidence_source
        else:
            m_item["estimated_role"] = None
            m_item["secondary_role"] = None
            m_item["role_confidence"] = None
            m_item["role_evidence"] = None

    role_estimation_payload: dict[str, Any] | None = None
    if role_est is not None:
        role_estimation_payload = {
            "primary_role": role_est.primary_role.value,
            "secondary_role": role_est.secondary_role.value if role_est.secondary_role else None,
            "confidence": role_est.confidence,
            "role_scores": role_est.role_scores,
            "roles_summary": role_est.roles_summary,
            "team_roles": role_est.team_roles,
            "evidence_summary": role_est.evidence_summary,
            "matches_analyzed": role_est.matches_analyzed,
            "estimation_version": role_est.estimation_version,
        }

    # Career seniority dates (even if filtered by season/team)
    seniority_dates = match_dates_observed
    if season or team_season_id is not None:
        all_dates = list(
            session.scalars(
                select(MatchModel.scheduled_date)
                .join(MatchPlayerModel, MatchPlayerModel.match_id == MatchModel.id)
                .where(MatchPlayerModel.person_id == person_id, MatchModel.scheduled_date.is_not(None))
            ).all()
        )
        seniority_dates = [d for d in all_dates if d is not None]
    seniority_payload = _compute_seniority(seniority_dates, career_season_pairs)

    # Current club = club of the latest match (or latest season)
    current_club_id = latest_club_id
    for m_item in matches_out:
        if m_item.get("team_club_id") is not None:
            current_club_id = m_item["team_club_id"]
            break
    clubs_list = list(clubs_map.values())
    for c_item in clubs_list:
        c_item["is_current"] = c_item["id"] == current_club_id
        c_item["seasons"] = sorted(c_item["seasons"], reverse=True)
        c_item["ffvb_url"] = ffvb_club_results_url(c_item.get("code_ffvb"))
    clubs_list.sort(key=lambda c: (not c["is_current"], -c["latest_year"], -c["matches_played"], c["name"]))

    # Jerseys enriched with most_used & most_recent flags
    jerseys_list = list(jerseys_by_club.values())
    if jerseys_list:
        most_used_entry = max(jerseys_list, key=lambda x: (x["matches"], x["last_date"] or ""))
        most_recent_entry = max(jerseys_list, key=lambda x: (x["last_date"] or "", x["matches"]))
        for j_item in jerseys_list:
            j_item["seasons"] = sorted(j_item["seasons"], reverse=True)
            j_item["is_most_used"] = j_item is most_used_entry
            j_item["is_most_recent"] = j_item is most_recent_entry
        jerseys_list.sort(key=lambda x: (not x["is_most_recent"], not x["is_most_used"], -x["matches"], x["number"]))

    league_divs = _league_divisions_for_organizers(session, organizer_ids)
    level_summary = _build_level_summary(
        career_season_divs,
        filtered_divs,
        league_divs=league_divs,
        active_season=season,
    )

    # Estimated max age from youth competitions
    age_estimate_payload: dict[str, Any] | None = None
    cm_age = as_dict(career.metrics) if career else {}
    stored_mby = cm_age.get("min_birth_year")
    if stored_mby is not None:
        mby_int = int(stored_mby)
        age_estimate_payload = {
            "min_birth_year": mby_int,
            "estimated_max_age": compute_estimated_max_age(mby_int),
            "source": cm_age.get("age_estimate_source"),
        }
    elif season_rows:
        has_vet = any(row[3].category == Category.VETERAN for row in season_rows)
        if not has_vet:
            youth_cands = []
            for pss, sea, _ts, pool, _cl, _cid, comp_name, _oc, _tst in season_rows:
                cutoff = infer_youth_max_age_cutoff(pool.category, pool.code, pool.name, comp_name or "", pool.division)
                if cutoff is not None:
                    youth_cands.append((pss, sea, pool, cutoff))
            if youth_cands:
                coach_mids = set(
                    session.scalars(
                        select(MatchCoachModel.match_id).where(MatchCoachModel.person_id == person_id)
                    ).all()
                )
                ref_mids = set(
                    session.scalars(
                        select(MatchRefereeModel.match_id).where(MatchRefereeModel.person_id == person_id)
                    ).all()
                )
                excluded_mids = coach_mids | ref_mids
                youth_pool_ids = sorted({pool.id for _pss, _sea, pool, _cutoff in youth_cands})
                mids_by_pool: dict[int, list[int]] = defaultdict(list)
                for pool_id_val, mid_val in session.execute(
                    select(MatchModel.pool_id, MatchPlayerModel.match_id)
                    .join(MatchModel, MatchPlayerModel.match_id == MatchModel.id)
                    .where(
                        MatchPlayerModel.person_id == person_id,
                        MatchModel.pool_id.in_(youth_pool_ids),
                    )
                ):
                    mids_by_pool[int(pool_id_val)].append(int(mid_val))
                best_by: int | None = None
                best_src: dict[str, Any] | None = None
                for _pss, sea, pool, cutoff in youth_cands:
                    valid_mids = [mid for mid in mids_by_pool.get(pool.id, ()) if mid not in excluded_mids]
                    if not valid_mids:
                        continue
                    cand_by = (sea.start_year + 1) - cutoff
                    if best_by is None or cand_by > best_by:
                        best_by = cand_by
                        best_src = {
                            "category": pool.category.value,
                            "season": sea.code,
                            "age_cutoff": cutoff,
                            "matches": len(valid_mids),
                        }
                if best_by is not None:
                    age_estimate_payload = {
                        "min_birth_year": best_by,
                        "estimated_max_age": compute_estimated_max_age(best_by),
                        "source": best_src,
                    }

    return {
        "person": {
            "id": person.id,
            "full_name": person.full_name,
            "licence": person.licence,
            "default_league_code": person.default_league_code,
            **roles,
            "estimated_role": role_est.primary_role.value if role_est else None,
            "secondary_role": (role_est.secondary_role.value if role_est and role_est.secondary_role else None),
            "role_confidence": role_est.confidence if role_est else None,
            "estimated_max_age": age_estimate_payload["estimated_max_age"] if age_estimate_payload else None,
            "min_birth_year": age_estimate_payload["min_birth_year"] if age_estimate_payload else None,
        },
        "age_estimate": age_estimate_payload,
        "seniority": seniority_payload,
        "level_summary": level_summary,
        "role_estimation": role_estimation_payload,
        "clubs": clubs_list,
        "jerseys": jerseys_list,
        "career": career_dict,
        "filtered_summary": summary_payload,
        "season_evolution": season_evolution,
        "seasons": seasons_breakdown,
        "palmares": palmares,
        "palmares_summary": palmares_summary,
        "matches": matches_out,
        "filters": {
            "available_seasons": sorted(available_seasons, reverse=True),
            "available_teams": available_teams,
            "active_season": season,
            "active_team_season_id": team_season_id,
        },
    }


def get_club_detail(
    session: Session,
    club_id: int,
    *,
    season: str | None = None,
    gender: str | None = None,
    category: str | None = None,
    division: str | None = None,
    min_matches: int | None = None,
) -> dict[str, Any] | None:
    """Return complete club profile with colors, map coordinates, seasonal evolution, teams, players, and matches."""
    club = session.scalar(
        select(ClubModel)
        .where(ClubModel.id == club_id)
        .options(
            selectinload(ClubModel.league),
            selectinload(ClubModel.committee),
            selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD),
        )
    )
    if club is None:
        return None

    overall = session.scalar(select(ClubStatisticsModel).where(ClubStatisticsModel.club_id == club_id))
    season_rows = list(
        session.execute(
            select(ClubSeasonStatisticsModel, SeasonModel)
            .join(SeasonModel, ClubSeasonStatisticsModel.season_id == SeasonModel.id)
            .where(ClubSeasonStatisticsModel.club_id == club_id)
            .order_by(SeasonModel.start_year)
        ).all()
    )

    gen_enum = parse_enum_param(Gender, gender)
    cat_enum = parse_enum_param(Category, category)
    div_enum = parse_enum_param(Division, division)

    ts_stmt = (
        select(TeamSeasonModel, TeamSeasonStatisticsModel, SeasonModel, PoolModel, CompetitionModel)
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
        .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .options(selectinload(PoolModel.organizer))
        .where(TeamSeasonModel.club_id == club_id)
        .order_by(desc(SeasonModel.start_year), PoolModel.division, TeamSeasonModel.name)
    )
    all_ts = list(session.execute(ts_stmt).all())

    available_seasons: set[str] = set()
    available_genders: set[str] = set()
    available_categories: set[str] = set()
    available_divisions: set[str] = set()
    venue_ids: set[int] = set()
    filtered_regular: list[
        tuple[TeamSeasonModel, TeamSeasonStatisticsModel | None, SeasonModel, PoolModel, CompetitionModel]
    ] = []
    filtered_cdf: list[tuple[TeamSeasonModel, SeasonModel, PoolModel, CompetitionModel]] = []
    cdf_meta_by_key: dict[tuple[str, str], tuple[SeasonModel, PoolModel, CompetitionModel]] = {}

    for ts, st, sea, pool, comp in all_ts:
        available_seasons.add(sea.code)
        available_genders.add(pool.gender.value)
        available_categories.add(pool.category.value)
        available_divisions.add(pool.division.value)
        if ts.home_venue_id:
            venue_ids.add(ts.home_venue_id)
        if season and sea.code != season:
            continue
        if gen_enum and pool.gender != gen_enum:
            continue
        if cat_enum and pool.category != cat_enum:
            continue
        if div_enum and pool.division != div_enum:
            continue
        if min_matches is not None and min_matches > 0:
            t_mj = st.matches_played if st else 0
            if t_mj < min_matches:
                continue

        org_code = pool.organizer.code_ffvb if pool.organizer else None
        if _is_cdf_jeunes_pool(pool, org_code):
            skey, _stitle = extract_competition_series(
                comp.name, org_code or "", sea.code, divisions=[pool.division.value], pool_codes=[pool.code]
            )
            if skey:
                filtered_cdf.append((ts, sea, pool, comp))
                cdf_meta_by_key.setdefault((sea.code, skey), (sea, pool, comp))
                continue
        filtered_regular.append((ts, st, sea, pool, comp))

    cdf_summaries = (
        compute_club_cdf_campaign_summaries(session, club_id=club_id, team_seasons=filtered_cdf) if filtered_cdf else {}
    )

    teams_out: list[dict[str, Any]] = []
    by_gender: dict[str, int] = defaultdict(int)
    by_category: dict[str, int] = defaultdict(int)
    by_division: dict[str, int] = defaultdict(int)
    regular_pool_ids: set[int] = set()

    # Track helper tuple for season/bucket/gender grouping: (bucket, age_cutoff, is_challenge, prestige, item)
    comp_result_entries: list[tuple[str, int, str, int, int, int, dict[str, Any]]] = []

    for ts, st, sea, pool, comp in filtered_regular:
        org_code = pool.organizer.code_ffvb if pool.organizer else None
        by_gender[pool.gender.value] += 1
        by_category[pool.category.value] += 1
        by_division[pool.division.value] += 1
        m = as_dict(st.metrics) if st else {}
        lvl_meta = get_level_meta(pool.division)
        _sw, _ps, _tb, fmt_label = _resolve_pool_match_format(pool, org_code)
        regular_pool_ids.add(pool.id)
        t_item: dict[str, Any] = {
            "id": ts.id,
            "name": ts.name,
            "season": sea.code,
            "start_year": sea.start_year,
            "pool_id": pool.id,
            "pool_code": pool.code,
            "pool_name": pool.name,
            "competition_id": comp.id,
            "competition_name": comp.name,
            "division": pool.division.value,
            "level_meta": lvl_meta.to_dict(),
            "category": pool.category.value,
            "gender": pool.gender.value,
            "play_format": pool.play_format.value,
            "match_format_label": fmt_label,
            "coach_name": ts.coach_name,
            "matches_played": st.matches_played if st else 0,
            "wins": st.wins if st else 0,
            "losses": st.losses if st else 0,
            "win_pct": m.get("win_pct"),
            "ranking_points": m.get("ranking_points", 0),
            "sets_won": st.sets_won if st else 0,
            "sets_lost": st.sets_lost if st else 0,
            "break_point_pct": m.get("break_point_pct"),
            "immediate_sideout_pct": m.get("immediate_sideout_pct"),
            "is_cdf_consolidated": False,
        }
        teams_out.append(t_item)

        if (
            pool.division
            in (
                Division.LOISIR,
                Division.COUPE_DE_FRANCE_BEACH,
                Division.COUPE_DE_FRANCE_ASSIS,
                Division.COUPE_DE_FRANCE_SOURD,
            )
            or pool.category == Category.VETERAN
            or ("UNKNOWN" in (pool.division.value,) and pool.category != Category.SENIOR)
        ):
            bucket = "loisir_autres"
        elif is_youth_category(pool.category) or pool.division in (
            Division.JEUNES_ELITE,
            Division.JEUNES_REGIONALE,
            Division.JEUNES_DEPARTEMENTALE,
        ):
            bucket = "jeunes"
        elif pool.division == Division.UNKNOWN:
            bucket = "loisir_autres"
        else:
            bucket = "seniors"
        age_cut = infer_youth_max_age_cutoff(pool.category, pool.code, pool.name, comp.name, pool.division) or 0
        comp_result_entries.append((sea.code, sea.start_year, bucket, age_cut, 0, lvl_meta.prestige, t_item))

    pool_ranks = _pool_ranks_for_ids(session, regular_pool_ids)
    for t_item in teams_out:
        pr = pool_ranks.get(t_item["pool_id"], {}).get(t_item["id"])
        t_item["pool_rank"] = pr["rank"] if pr else None
        t_item["pool_teams_count"] = pr["teams_count"] if pr else None
        t_item["pool_is_provisional"] = pr["is_provisional"] if pr else False
        if pr and pr.get("rank") is not None:
            if t_item["division"] == Division.SUPERCOUPE.value:
                if not pr["is_provisional"] and t_item["wins"] > 0:
                    t_item["result_label"] = "🏆 Vainqueur"
                elif not pr["is_provisional"] and t_item["losses"] > 0:
                    t_item["result_label"] = "Finaliste"
                else:
                    t_item["result_label"] = f"{pr['rank']}e / {pr['teams_count']}"
            else:
                t_item["result_label"] = f"{pr['rank']}e / {pr['teams_count']}"
        else:
            t_item["result_label"] = None

    for (scode, skey), summary in cdf_summaries.items():
        sea, pool, comp = cdf_meta_by_key[(scode, skey)]
        org_code = pool.organizer.code_ffvb if pool.organizer else None
        by_gender[pool.gender.value] += 1
        by_category[pool.category.value] += 1
        by_division[pool.division.value] += 1
        lvl_meta = get_level_meta(Division.COUPE_DE_FRANCE_JEUNES)
        _sw, _ps, _tb, fmt_label = _resolve_pool_match_format(pool, org_code)
        is_chal = 1 if "CHALLENGE" in summary["series_title"].upper() else 0
        age_cut = infer_youth_max_age_cutoff(pool.category, pool.code, pool.name, comp.name, pool.division) or 0
        cdf_item: dict[str, Any] = {
            "id": summary["team_season_id"],
            "name": summary["series_title"],
            "team_name": summary["team_name"],
            "season": scode,
            "start_year": sea.start_year,
            "pool_id": summary["pool_id"],
            "pool_code": pool.code,
            "pool_name": summary["series_title"],
            "competition_id": summary["competition_id"],
            "competition_name": summary["series_title"],
            "division": Division.COUPE_DE_FRANCE_JEUNES.value,
            "level_meta": lvl_meta.to_dict(),
            "category": pool.category.value,
            "gender": pool.gender.value,
            "play_format": pool.play_format.value,
            "match_format_label": fmt_label,
            "coach_name": None,
            "matches_played": summary["matches_played"],
            "wins": summary["wins"],
            "losses": summary["losses"],
            "win_pct": summary["win_pct"],
            "ranking_points": 0,
            "sets_won": summary["sets_won"],
            "sets_lost": summary["sets_lost"],
            "break_point_pct": None,
            "immediate_sideout_pct": None,
            "pool_rank": summary["final_rank"],
            "pool_teams_count": None,
            "pool_is_provisional": False,
            "is_cdf_consolidated": True,
            "result_label": summary["result_label"],
            "final_rank": summary["final_rank"],
            "reached_phase_finale": summary["reached_phase_finale"],
            "furthest_tour": summary["furthest_tour"],
            "tours_played": summary["tours_played"],
            "tour_results": summary["tour_results"],
        }
        teams_out.append(cdf_item)
        comp_result_entries.append((scode, sea.start_year, "cdf_jeunes", age_cut, is_chal, lvl_meta.prestige, cdf_item))

    # Build seasonal structured competition_results with Masculin / Feminin / Mixte separation
    season_buckets: dict[str, dict[str, Any]] = {}
    for scode, syear, bucket, age_cut, is_chal, prestige, item in comp_result_entries:
        sb = season_buckets.setdefault(
            scode,
            {
                "season": scode,
                "start_year": syear,
                "_items": defaultdict(lambda: {"MASCULIN": [], "FEMININ": [], "MIXTE": []}),
            },
        )
        g_key = item["gender"] if item["gender"] in ("MASCULIN", "FEMININ") else "MIXTE"
        sb["_items"][bucket][g_key].append((age_cut, is_chal, prestige, item))

    competition_results: list[dict[str, Any]] = []
    for sb in sorted(season_buckets.values(), key=lambda x: -x["start_year"]):
        out_season: dict[str, Any] = {"season": sb["season"], "start_year": sb["start_year"]}
        for bname in ("seniors", "cdf_jeunes", "jeunes", "loisir_autres"):
            gmap: dict[str, list[dict[str, Any]]] = {}
            for gname in ("MASCULIN", "FEMININ", "MIXTE"):
                raw_list = sb["_items"][bname][gname]
                if bname == "cdf_jeunes":
                    raw_list.sort(
                        key=lambda t: (t[1], -t[0], t[3]["final_rank"] is None, t[3]["final_rank"] or 999, t[3]["name"])
                    )
                elif bname == "jeunes":
                    raw_list.sort(key=lambda t: (-t[0], t[2], t[3]["name"]))
                else:
                    raw_list.sort(key=lambda t: (t[2], t[3]["name"]))
                gmap[gname] = [t[3] for t in raw_list]
            out_season[bname] = gmap
        competition_results.append(out_season)

    # Top players of the club
    p_stmt = (
        select(PlayerSeasonStatisticsModel, PersonModel, SeasonModel.code, TeamSeasonModel.name)
        .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
        .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .where(TeamSeasonModel.club_id == club_id)
    )
    if season:
        p_stmt = p_stmt.where(SeasonModel.code == season)
    if gen_enum:
        p_stmt = p_stmt.where(PoolModel.gender == gen_enum)
    if cat_enum:
        p_stmt = p_stmt.where(PoolModel.category == cat_enum)
    if div_enum:
        p_stmt = p_stmt.where(PoolModel.division == div_enum)

    player_acc: dict[int, dict[str, Any]] = {}
    for pss, person, _scode, tname in session.execute(p_stmt).all():
        sm = as_dict(pss.metrics)
        acc = player_acc.setdefault(
            person.id,
            {
                "person_id": person.id,
                "full_name": person.full_name,
                "licence": person.licence,
                "teams": set(),
                "matches_played": 0,
                "sets_played": 0,
                "serves_attempted": 0,
                "points_won_serving": 0,
                "max_service_run": 0,
            },
        )
        acc["teams"].add(tname)
        acc["matches_played"] += pss.matches_played
        acc["sets_played"] += pss.sets_played
        acc["serves_attempted"] += int(sm.get("serves_attempted", 0) or 0)
        acc["points_won_serving"] += pss.points_won_serving
        acc["max_service_run"] = max(acc["max_service_run"], int(sm.get("max_service_run", 0) or 0))

    top_players: list[dict[str, Any]] = [
        {
            "person_id": p["person_id"],
            "full_name": p["full_name"],
            "licence": p["licence"],
            "teams": sorted(p["teams"])[:3],
            "matches_played": p["matches_played"],
            "sets_played": p["sets_played"],
            "serves_attempted": p["serves_attempted"],
            "points_won_serving": p["points_won_serving"],
            "break_point_pct": safe_pct(p["points_won_serving"], p["serves_attempted"]),
            "max_service_run": p["max_service_run"],
        }
        for p in player_acc.values()
    ]
    top_players.sort(
        key=lambda x: (
            -int(x["points_won_serving"]),
            -int(x["matches_played"]),
            str(x["full_name"]),
        )
    )

    # Club venues
    venues_out: list[dict[str, Any]] = []
    if venue_ids:
        for v in session.scalars(select(VenueModel).options(SAFE_VENUE_LOAD).where(VenueModel.id.in_(venue_ids))):
            v_lat, v_lng, v_prec = resolve_coordinates(
                latitude=v.latitude,
                longitude=v.longitude,
                department=club.department,
                city=v.city,
                seed_key=f"venue:{v.id}",
            )
            venues_out.append(
                {
                    "id": v.id,
                    "name": v.name,
                    "city": v.city,
                    "postal_code": v.postal_code,
                    "latitude": v_lat,
                    "longitude": v_lng,
                    "precision": v_prec,
                }
            )

    # Club coaches
    c_stmt = (
        select(CoachSeasonStatisticsModel, PersonModel, TeamSeasonModel.name)
        .join(PersonModel, CoachSeasonStatisticsModel.person_id == PersonModel.id)
        .join(SeasonModel, CoachSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, CoachSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .where(TeamSeasonModel.club_id == club_id)
    )
    if season:
        c_stmt = c_stmt.where(SeasonModel.code == season)
    if gen_enum:
        c_stmt = c_stmt.where(PoolModel.gender == gen_enum)
    if cat_enum:
        c_stmt = c_stmt.where(PoolModel.category == cat_enum)
    if div_enum:
        c_stmt = c_stmt.where(PoolModel.division == div_enum)

    coach_acc: dict[int, dict[str, Any]] = {}
    for css, person, tname in session.execute(c_stmt).all():
        acc_c = coach_acc.setdefault(
            person.id,
            {
                "person_id": person.id,
                "full_name": person.full_name,
                "teams": set(),
                "matches_coached": 0,
                "wins": 0,
                "losses": 0,
                "timeouts_called": 0,
                "timeouts_effective": 0,
            },
        )
        acc_c["teams"].add(tname)
        acc_c["matches_coached"] += css.matches_coached
        acc_c["wins"] += css.wins
        acc_c["losses"] += css.losses
        acc_c["timeouts_called"] += css.timeouts_called
        acc_c["timeouts_effective"] += css.timeouts_effective
    club_coaches = [
        {
            "person_id": co["person_id"],
            "full_name": co["full_name"],
            "teams": sorted(co["teams"])[:3],
            "matches_coached": co["matches_coached"],
            "wins": co["wins"],
            "losses": co["losses"],
            "win_pct": safe_pct(co["wins"], co["wins"] + co["losses"]),
            "timeout_efficiency_pct": safe_pct(co["timeouts_effective"], co["timeouts_called"]),
        }
        for co in coach_acc.values()
    ]
    club_coaches.sort(key=lambda x: (-int(cast(int, x["matches_coached"])), str(x["full_name"])))

    # Recent matches involving club teams
    club_ts_ids = [t["id"] for t in teams_out] or [ts.id for ts, _, _, _ in all_ts]
    recent_matches: list[dict[str, Any]] = []
    if club_ts_ids:
        m_rows = list(
            session.scalars(
                select(MatchModel)
                .where(or_(MatchModel.home_team_id.in_(club_ts_ids), MatchModel.away_team_id.in_(club_ts_ids)))
                .options(
                    selectinload(MatchModel.season),
                    selectinload(MatchModel.pool),
                    selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
                    selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
                )
                .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
                .limit(30)
            ).all()
        )
        for m in m_rows:
            h_club = m.home_team.club if m.home_team else None
            a_club = m.away_team.club if m.away_team else None
            recent_matches.append(
                {
                    "id": m.id,
                    "code": m.code,
                    "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "season": m.season.code,
                    "pool_id": m.pool.id,
                    "pool_code": m.pool.code,
                    "division": m.pool.division.value,
                    "home_name": m.home_team.name if m.home_team else "Domicile",
                    "home_logo_url": club_public_logo_url(h_club) if h_club else None,
                    "away_name": m.away_team.name if m.away_team else "Extérieur",
                    "away_logo_url": club_public_logo_url(a_club) if a_club else None,
                    "home_sets": m.home_sets,
                    "away_sets": m.away_sets,
                    "status": m.status.value,
                }
            )

    dept_code = normalize_department_code(club.department)
    d_info = department_info(dept_code)
    addr = club.address
    lat, lng, coord_prec = resolve_coordinates(
        latitude=addr.latitude if addr else None,
        longitude=addr.longitude if addr else None,
        department=dept_code,
        city=club.city or (addr.city if addr else None),
        seed_key=f"club:{club.code_ffvb}",
    )

    ov_dict = None
    if overall is not None:
        om = as_dict(overall.metrics)
        ov_dict = {
            "seasons_played": overall.seasons_played,
            "teams_count": overall.teams_count,
            "matches_played": overall.matches_played,
            "wins": overall.wins,
            "losses": overall.losses,
            "sets_won": overall.sets_won,
            "sets_lost": overall.sets_lost,
            "win_pct": om.get("win_pct"),
            "break_point_pct": om.get("break_point_pct"),
            "immediate_sideout_pct": om.get("immediate_sideout_pct"),
            "tiebreaks_played": om.get("tiebreaks_played"),
            "tiebreaks_won": om.get("tiebreaks_won"),
            "points_for": om.get("points_for"),
            "points_against": om.get("points_against"),
        }

    return {
        "club": {
            "id": club.id,
            "code_ffvb": club.code_ffvb,
            "name": club.name,
            "city": club.city or (addr.city if addr else None),
            "postal_code": addr.postal_code if addr else None,
            "raw_address": addr.raw_address if addr else None,
            "department": dept_code,
            "department_name": d_info.name if d_info else None,
            "region": resolve_region(dept_code, club.league.code_ffvb if club.league else None),
            "league_id": club.league.id if club.league else None,
            "league_name": club.league.name if club.league else None,
            "league_code": club.league.code_ffvb if club.league else None,
            "committee_name": club.committee.name if club.committee else None,
            "email": club.email,
            "website": club.website,
            "phone": club.phone,
            "president": club.president,
            "correspondent": club.correspondent,
            "colors": parse_club_colors(club.colors),
            "raw_colors": club.colors,
            "logo_url": club_public_logo_url(club),
            "logo_status": club.logo_status,
            "logo_source": club.logo_source,
            "logo_confidence": club.logo_confidence,
            "latitude": lat,
            "longitude": lng,
            "coord_precision": coord_prec,
            "ffvb_links": build_ffvb_links_list(
                [
                    ("club_results", ffvb_club_results_url(club.code_ffvb), "Fiche club FFVB"),
                ]
            ),
        },
        "overall": ov_dict,
        "seasons": [
            {
                "season": sea.code,
                "start_year": sea.start_year,
                "teams_count": cs.teams_count,
                "unique_players": cs.unique_players,
                "unique_coaches": cs.unique_coaches,
                "matches_played": cs.matches_played,
                "wins": cs.wins,
                "losses": cs.losses,
                "forfeits": cs.forfeits,
                "sets_won": cs.sets_won,
                "sets_lost": cs.sets_lost,
                "points_for": cs.points_for,
                "points_against": cs.points_against,
                "win_pct": as_dict(cs.metrics).get("win_pct"),
                "break_point_pct": as_dict(cs.metrics).get("break_point_pct"),
                "immediate_sideout_pct": as_dict(cs.metrics).get("immediate_sideout_pct"),
            }
            for cs, sea in season_rows
        ],
        "breakdowns": {
            "by_gender": dict(by_gender),
            "by_category": dict(by_category),
            "by_division": dict(by_division),
        },
        "teams": teams_out,
        "competition_results": competition_results,
        "top_players": top_players[:25],
        "coaches": club_coaches[:25],
        "venues": venues_out,
        "recent_matches": recent_matches,
        "filters": {
            "available_seasons": sorted(available_seasons, reverse=True),
            "available_genders": sorted(available_genders),
            "available_categories": sorted(available_categories),
            "available_divisions": sorted(available_divisions),
        },
    }


def get_team_detail(
    session: Session,
    team_season_id: int,
    *,
    side: str | None = None,
    status: str | None = None,
) -> dict[str, Any] | None:
    """Return full team-season tactical profile, multi-season history, roster, and matches."""
    ts = session.scalar(
        select(TeamSeasonModel)
        .where(TeamSeasonModel.id == team_season_id)
        .options(
            selectinload(TeamSeasonModel.season),
            selectinload(TeamSeasonModel.pool).selectinload(PoolModel.organizer),
            selectinload(TeamSeasonModel.competition),
            selectinload(TeamSeasonModel.club).selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD),
            selectinload(TeamSeasonModel.home_venue).options(SAFE_VENUE_LOAD),
        )
    )
    if ts is None:
        return None

    tss = session.scalar(
        select(TeamSeasonStatisticsModel).where(TeamSeasonStatisticsModel.team_season_id == team_season_id)
    )
    team_career = (
        session.scalar(select(TeamStatisticsModel).where(TeamStatisticsModel.team_id == ts.team_id))
        if ts.team_id is not None
        else None
    )

    # Multi-season evolution for the canonical TeamModel
    team_history: list[dict[str, Any]] = []
    if ts.team_id is not None:
        hist_rows = list(
            session.execute(
                select(TeamSeasonModel, TeamSeasonStatisticsModel, SeasonModel, PoolModel)
                .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
                .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
                .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
                .where(TeamSeasonModel.team_id == ts.team_id)
                .order_by(SeasonModel.start_year)
            ).all()
        )
        for h_ts, h_st, h_sea, h_pool in hist_rows:
            hm = as_dict(h_st.metrics) if h_st else {}
            team_history.append(
                {
                    "team_season_id": h_ts.id,
                    "season": h_sea.code,
                    "pool_id": h_pool.id,
                    "pool_code": h_pool.code,
                    "division": h_pool.division.value,
                    "matches_played": h_st.matches_played if h_st else 0,
                    "wins": h_st.wins if h_st else 0,
                    "losses": h_st.losses if h_st else 0,
                    "win_pct": hm.get("win_pct"),
                    "break_point_pct": hm.get("break_point_pct"),
                    "immediate_sideout_pct": hm.get("immediate_sideout_pct"),
                }
            )

    org_code = ts.pool.organizer.code_ffvb if ts.pool and ts.pool.organizer else None
    s_win, p_set, tb_pts, match_format_label = _resolve_pool_match_format(ts.pool, org_code)
    cdf_campaign = resolve_team_cdf_campaign(session, ts) if _is_cdf_jeunes_pool(ts.pool, org_code) else None
    roster_ts_ids = (
        [int(x) for x in cdf_campaign["campaign_ts_ids"]]
        if cdf_campaign and cdf_campaign.get("campaign_ts_ids")
        else [team_season_id]
    )

    # Roster (consolidated across all CDF Jeunes campaign tours when applicable)
    roster_rows = list(
        session.execute(
            select(PlayerSeasonStatisticsModel, PersonModel)
            .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
            .where(PlayerSeasonStatisticsModel.team_season_id.in_(roster_ts_ids))
            .order_by(
                desc(PlayerSeasonStatisticsModel.points_won_serving), desc(PlayerSeasonStatisticsModel.sets_played)
            )
        ).all()
    )
    roster_pids = list({person.id for _pss, person in roster_rows})
    roster_role_map: dict[int, PlayerRoleEstimateModel] = {}
    if roster_pids:
        roster_role_map = {
            est.person_id: est
            for est in session.scalars(
                select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id.in_(roster_pids))
            ).all()
        }

    roster_acc: dict[int, dict[str, Any]] = {}
    for pss, person in roster_rows:
        pm = as_dict(pss.metrics)
        r_est = roster_role_map.get(person.id)
        entry = roster_acc.get(person.id)
        if entry is None:
            entry = {
                "person_id": person.id,
                "full_name": person.full_name,
                "licence": person.licence,
                "matches_listed": 0,
                "matches_played": 0,
                "sets_played": 0,
                "sets_started": 0,
                "sets_subbed_in": 0,
                "service_turns": 0,
                "serves_attempted": 0,
                "points_won_serving": 0,
                "max_service_run": 0,
                "rallies_played": 0,
                "match_rallies_known": 0,
                "court_time_minutes": 0.0,
                "known_duration_minutes": 0.0,
                "_pct_fallback": pm.get("court_presence_pct"),
                "estimated_role": r_est.primary_role.value if r_est else None,
                "secondary_role": (r_est.secondary_role.value if (r_est and r_est.secondary_role) else None),
                "role_confidence": r_est.confidence if r_est else None,
                "team_point_diff": 0,
                "captain_matches": 0,
                "libero_matches": 0,
                "pro_acc": _make_pro_acc(),
            }
            roster_acc[person.id] = entry
        entry["matches_listed"] += pss.matches_listed
        entry["matches_played"] += pss.matches_played
        entry["sets_played"] += pss.sets_played
        entry["sets_started"] += int(pm.get("sets_started", 0) or 0)
        entry["sets_subbed_in"] += int(pm.get("sets_subbed_in", 0) or 0)
        entry["service_turns"] += pss.service_turns
        entry["serves_attempted"] += int(pm.get("serves_attempted", 0) or 0)
        entry["points_won_serving"] += pss.points_won_serving
        entry["max_service_run"] = max(entry["max_service_run"], int(pm.get("max_service_run", 0) or 0))
        entry["rallies_played"] += int(pm.get("rallies_played", 0) or 0)
        entry["match_rallies_known"] += int(pm.get("match_rallies_known", 0) or 0)
        entry["court_time_minutes"] += float(pm.get("court_time_minutes", 0) or 0)
        entry["known_duration_minutes"] += float(pm.get("known_duration_minutes", 0) or 0)
        entry["team_point_diff"] += int(pm.get("team_point_diff_when_started", 0) or 0)
        entry["captain_matches"] += int(pm.get("captain_matches", 0) or 0)
        entry["libero_matches"] += int(pm.get("libero_matches", 0) or 0)
        if isinstance(pm.get("pro"), dict):
            _accumulate_pro_metrics(entry["pro_acc"], pm["pro"], sets_count=pss.sets_played)

    roster: list[dict[str, Any]] = []
    for entry in roster_acc.values():
        presence = safe_pct(entry["rallies_played"], entry["match_rallies_known"])
        if presence is None and entry["known_duration_minutes"] > 0:
            presence = round(entry["court_time_minutes"] / entry["known_duration_minutes"] * 100.0, 2)
        if presence is None:
            presence = entry["_pct_fallback"]
        roster.append(
            {
                "person_id": entry["person_id"],
                "full_name": entry["full_name"],
                "licence": entry["licence"],
                "matches_listed": entry["matches_listed"],
                "matches_played": entry["matches_played"],
                "sets_played": entry["sets_played"],
                "sets_started": entry["sets_started"],
                "sets_subbed_in": entry["sets_subbed_in"],
                "service_turns": entry["service_turns"],
                "serves_attempted": entry["serves_attempted"],
                "points_won_serving": entry["points_won_serving"],
                "break_point_pct": safe_pct(entry["points_won_serving"], entry["serves_attempted"]),
                "max_service_run": entry["max_service_run"],
                "avg_service_run": safe_div(entry["points_won_serving"], entry["service_turns"]),
                "court_presence_pct": presence,
                "court_time_minutes": round(entry["court_time_minutes"], 1)
                if entry["court_time_minutes"] > 0
                else None,
                "estimated_role": entry["estimated_role"],
                "secondary_role": entry["secondary_role"],
                "role_confidence": entry["role_confidence"],
                "team_point_diff": entry["team_point_diff"],
                "captain_matches": entry["captain_matches"],
                "libero_matches": entry["libero_matches"],
                "pro": _finalize_pro_metrics(entry["pro_acc"]),
            }
        )
    roster.sort(key=lambda r: (-r["points_won_serving"], -r["sets_played"], r["full_name"]))

    # Coaches linked to this team_season (or full campaign)
    coach_rows = list(
        session.execute(
            select(CoachSeasonStatisticsModel, PersonModel)
            .join(PersonModel, CoachSeasonStatisticsModel.person_id == PersonModel.id)
            .where(CoachSeasonStatisticsModel.team_season_id.in_(roster_ts_ids))
            .order_by(desc(CoachSeasonStatisticsModel.matches_coached))
        ).all()
    )
    coach_acc: dict[int, dict[str, Any]] = {}
    for css, p in coach_rows:
        cm_d = as_dict(css.metrics)
        ce = coach_acc.setdefault(
            p.id,
            {
                "person_id": p.id,
                "full_name": p.full_name,
                "matches_coached": 0,
                "wins": 0,
                "losses": 0,
                "timeout_efficiency_pct": cm_d.get("timeout_efficiency_pct"),
                "avg_timeout_rating": cm_d.get("avg_timeout_rating"),
                "roles": cm_d.get("roles"),
            },
        )
        ce["matches_coached"] += css.matches_coached
        ce["wins"] += css.wins
        ce["losses"] += css.losses
    coaches = sorted(coach_acc.values(), key=lambda c: (-c["matches_coached"], c["full_name"]))

    # Matches
    m_stmt = (
        select(MatchModel)
        .where(or_(MatchModel.home_team_id == team_season_id, MatchModel.away_team_id == team_season_id))
        .options(
            selectinload(MatchModel.home_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.away_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.sets),
            selectinload(MatchModel.venue)
            .options(SAFE_VENUE_LOAD)
            .selectinload(VenueModel.address)
            .options(SAFE_ADDRESS_LOAD),
        )
        .order_by(MatchModel.scheduled_date, MatchModel.journee, MatchModel.id)
    )
    if side and side.upper() == "HOME":
        m_stmt = m_stmt.where(MatchModel.home_team_id == team_season_id)
    elif side and side.upper() == "AWAY":
        m_stmt = m_stmt.where(MatchModel.away_team_id == team_season_id)
    status_enum = parse_enum_param(MatchStatus, status)
    if status_enum:
        m_stmt = m_stmt.where(MatchModel.status == status_enum)

    matches_out: list[dict[str, Any]] = []
    team_map_points: list[dict[str, Any]] = []
    for m in session.scalars(m_stmt).all():
        is_home = m.home_team_id == team_season_id
        won = (m.winner_team_id == team_season_id) if m.winner_team_id is not None else None
        opp_team = m.away_team if is_home else m.home_team
        opp_club = opp_team.club if opp_team else None

        # Determine match location (venue if known, else home club)
        m_lat: float | None = None
        m_lng: float | None = None
        m_prec = "none"
        m_city: str | None = None
        if m.venue is not None:
            v_dept = resolve_venue_department(
                m.venue.address.department if m.venue.address else None,
                postal_code=m.venue.postal_code,
                city=m.venue.city,
            )
            m_lat, m_lng, m_prec = resolve_coordinates(
                latitude=m.venue.latitude,
                longitude=m.venue.longitude,
                department=v_dept,
                city=m.venue.city,
                seed_key=f"venue:{m.venue.id}",
            )
            m_city = m.venue.city
        if m_lat is None and m.home_team and m.home_team.club:
            hc_geo = _club_geo_payload(m.home_team.club)
            if hc_geo:
                m_lat, m_lng, m_prec = hc_geo["latitude"], hc_geo["longitude"], hc_geo["precision"]
                m_city = hc_geo["city"]

        if m_lat is not None and m_lng is not None:
            team_map_points.append(
                {
                    "match_id": m.id,
                    "code": m.code,
                    "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "status": m.status.value,
                    "is_home": is_home,
                    "won": won,
                    "home_sets": m.home_sets,
                    "away_sets": m.away_sets,
                    "opponent_id": opp_team.id if opp_team else None,
                    "opponent_name": opp_team.name if opp_team else "Adversaire",
                    "opponent_club_id": opp_club.id if opp_club else None,
                    "opponent_colors": parse_club_colors(opp_club.colors) if opp_club else [],
                    "venue_id": m.venue.id if m.venue else None,
                    "venue_name": m.venue.name if m.venue else None,
                    "city": m_city,
                    "latitude": m_lat,
                    "longitude": m_lng,
                    "precision": m_prec,
                }
            )

        matches_out.append(
            {
                "id": m.id,
                "code": m.code,
                "journee": m.journee,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "status": m.status.value,
                "is_home": is_home,
                "opponent_id": m.away_team_id if is_home else m.home_team_id,
                "opponent_name": (m.away_team.name if is_home else m.home_team.name)
                if (m.home_team and m.away_team)
                else "Adversaire",
                "opponent_club_id": opp_club.id if opp_club else None,
                "opponent_logo_url": club_public_logo_url(opp_club) if opp_club else None,
                "opponent_colors": parse_club_colors(opp_club.colors) if opp_club else [],
                "home_sets": m.home_sets,
                "away_sets": m.away_sets,
                "won": won,
                "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
                "has_fdme": m.has_fdme,
                "duration_minutes": m.duration_minutes,
                "venue_name": m.venue.name if m.venue else None,
            }
        )

    st_metrics = as_dict(tss.metrics) if tss else {}
    season_stats = (
        {
            "matches_played": tss.matches_played,
            "wins": tss.wins,
            "losses": tss.losses,
            "forfeits": tss.forfeits,
            "sets_won": tss.sets_won,
            "sets_lost": tss.sets_lost,
            "points_for": tss.points_for,
            "points_against": tss.points_against,
            **st_metrics,
        }
        if tss
        else None
    )

    career_stats = None
    if team_career is not None:
        cm = as_dict(team_career.metrics)
        career_stats = {
            "seasons_played": team_career.seasons_played,
            "matches_played": team_career.matches_played,
            "wins": team_career.wins,
            "losses": team_career.losses,
            "sets_won": team_career.sets_won,
            "sets_lost": team_career.sets_lost,
            "points_for": team_career.points_for,
            "points_against": team_career.points_against,
            **cm,
        }

    home_club_geo = _club_geo_payload(ts.club)
    home_venue_geo: dict[str, Any] | None = None
    if ts.home_venue is not None:
        hv_dept = resolve_venue_department(None, postal_code=ts.home_venue.postal_code, city=ts.home_venue.city)
        hv_lat, hv_lng, hv_prec = resolve_coordinates(
            latitude=ts.home_venue.latitude,
            longitude=ts.home_venue.longitude,
            department=hv_dept,
            city=ts.home_venue.city,
            seed_key=f"venue:{ts.home_venue.id}",
        )
        if hv_lat is not None and hv_lng is not None:
            home_venue_geo = {
                "id": ts.home_venue.id,
                "name": ts.home_venue.name,
                "city": ts.home_venue.city,
                "latitude": hv_lat,
                "longitude": hv_lng,
                "precision": hv_prec,
            }

    pool_standings, pool_is_provisional = _pool_standings_snapshot(session, ts.pool.id, highlight_ts_ids={ts.id})
    my_pool_rank = next((s["rank"] for s in pool_standings if s["team_season_id"] == ts.id), None)

    is_youth_team = is_youth_category(ts.pool.category) or ts.pool.division in (
        Division.JEUNES_ELITE,
        Division.JEUNES_REGIONALE,
        Division.JEUNES_DEPARTEMENTALE,
        Division.COUPE_DE_FRANCE_JEUNES,
    )
    team_journey: dict[str, Any] | None = None
    pool_format_type: str | None = None
    pool_format_label: str | None = None
    if cdf_campaign is None:
        pool_matches_all = list(
            session.scalars(
                select(MatchModel)
                .where(MatchModel.pool_id == ts.pool.id)
                .options(
                    selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
                    selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
                    selectinload(MatchModel.sets),
                )
                .order_by(MatchModel.journee, MatchModel.scheduled_date, MatchModel.id)
            ).all()
        )
        _evo, pool_fmt = _build_pool_evolution_and_format(
            pool_standings, pool_matches_all, ts.pool.division, ts.pool.name
        )
        pool_format_type = pool_fmt.get("type")
        pool_format_label = pool_fmt.get("label")

        # Build round-by-round journey for youth teams or knockout/multi-tour pools
        match_round_label_by_id: dict[int, tuple[int, str]] = {}
        for r_idx, rd in enumerate(pool_fmt.get("bracket_rounds", []), start=1):
            for bm in rd.get("matches", []):
                match_round_label_by_id[int(bm["id"])] = (r_idx, str(rd.get("label") or f"Tour {r_idx}"))

        rounds_acc: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
        for mo in matches_out:
            mid_int = int(mo["id"])
            if mid_int in match_round_label_by_id:
                r_key = match_round_label_by_id[mid_int]
            else:
                j_val = int(mo["journee"]) if mo.get("journee") is not None else 0
                if pool_format_type == "round_robin_multi":
                    r_lbl = f"Tour / Plateau {j_val}" if j_val > 0 else "Plateau"
                elif is_youth_team:
                    r_lbl = f"Tour {j_val}" if j_val > 0 else "Matchs"
                else:
                    r_lbl = f"Journée {j_val}" if j_val > 0 else "Matchs"
                r_key = (j_val, r_lbl)
            rounds_acc[r_key].append(mo)

        journey_rounds: list[dict[str, Any]] = []
        for (_r_ord, r_lbl), r_ms in sorted(rounds_acc.items(), key=lambda kv: kv[0]):
            w_cnt = sum(1 for x in r_ms if x.get("won") is True)
            l_cnt = sum(1 for x in r_ms if x.get("won") is False)
            dates = [str(x["date"]) for x in r_ms if x.get("date")]
            journey_rounds.append(
                {
                    "label": r_lbl,
                    "date": min(dates) if dates else None,
                    "matches_count": len(r_ms),
                    "wins": w_cnt,
                    "losses": l_cnt,
                    "matches": r_ms,
                }
            )

        related_phases: list[dict[str, Any]] = []
        if is_youth_team and ts.club_id is not None:
            rel_rows = list(
                session.execute(
                    select(TeamSeasonModel, PoolModel, TeamSeasonStatisticsModel)
                    .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
                    .outerjoin(
                        TeamSeasonStatisticsModel,
                        TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id,
                    )
                    .where(
                        TeamSeasonModel.club_id == ts.club_id,
                        TeamSeasonModel.season_id == ts.season_id,
                        PoolModel.category == ts.pool.category,
                        PoolModel.gender == ts.pool.gender,
                    )
                    .order_by(PoolModel.code, TeamSeasonModel.id)
                ).all()
            )
            if len(rel_rows) > 1:
                for r_ts, r_pool, r_st in rel_rows:
                    related_phases.append(
                        {
                            "team_season_id": r_ts.id,
                            "team_name": r_ts.name,
                            "pool_id": r_pool.id,
                            "pool_code": r_pool.code,
                            "pool_name": r_pool.name,
                            "division": r_pool.division.value,
                            "matches_played": r_st.matches_played if r_st else 0,
                            "wins": r_st.wins if r_st else 0,
                            "losses": r_st.losses if r_st else 0,
                            "is_current": r_ts.id == ts.id,
                        }
                    )

        has_multi_phase_or_round = (
            len(journey_rounds) >= 2
            or len(related_phases) >= 2
            or pool_format_type in ("knockout", "tournament", "round_robin_multi")
        )
        if (is_youth_team and has_multi_phase_or_round) or pool_format_type in ("knockout", "tournament"):
            team_journey = {
                "format_type": pool_format_type,
                "format_label": pool_format_label,
                "is_knockout": pool_format_type == "knockout",
                "rounds": journey_rounds,
                "related_phases": related_phases,
            }

    tournament_result_label: str | None = None
    if cdf_campaign is not None:
        tournament_result_label = cdf_campaign.get("result_label")
        # Override season_stats & matches_out with consolidated CDF Jeunes campaign view when multi-tour
        if len(roster_ts_ids) > 1 or cdf_campaign.get("matches_played", 0) > (
            season_stats["matches_played"] if season_stats else 0
        ):
            base_m = dict(season_stats or {})
            base_m.update(
                {
                    "matches_played": cdf_campaign["matches_played"],
                    "wins": cdf_campaign["wins"],
                    "losses": cdf_campaign["losses"],
                    "win_pct": cdf_campaign["win_pct"],
                    "sets_won": cdf_campaign["sets_won"],
                    "sets_lost": cdf_campaign["sets_lost"],
                    "points_for": cdf_campaign["points_for"],
                    "points_against": cdf_campaign["points_against"],
                }
            )
            season_stats = base_m
    elif ts.pool.division == Division.SUPERCOUPE and season_stats is not None:
        if not pool_is_provisional and season_stats.get("wins", 0) > 0:
            tournament_result_label = "🏆 Vainqueur"
        elif not pool_is_provisional and season_stats.get("losses", 0) > 0:
            tournament_result_label = "Finaliste"
    elif my_pool_rank is not None and pool_standings:
        tournament_result_label = f"{my_pool_rank}e / {len(pool_standings)}"

    return {
        "team": {
            "id": ts.id,
            "team_id": ts.team_id,
            "name": cdf_campaign["series_title"] if cdf_campaign else ts.name,
            "raw_name": ts.name,
            "season": ts.season.code,
            "pool_id": ts.pool.id,
            "pool_code": ts.pool.code,
            "pool_name": ts.pool.name,
            "competition_id": ts.competition.id,
            "competition_name": cdf_campaign["series_title"] if cdf_campaign else ts.competition.name,
            "division": ts.pool.division.value,
            "level_meta": get_level_meta(ts.pool.division).to_dict(),
            "category": ts.pool.category.value,
            "gender": ts.pool.gender.value,
            "play_format": ts.pool.play_format.value,
            "sets_to_win": s_win,
            "points_per_set": p_set,
            "tiebreak_points": tb_pts,
            "match_format_label": match_format_label,
            "pool_format_type": pool_format_type,
            "pool_format_label": pool_format_label,
            "club_id": ts.club.id if ts.club else None,
            "club_name": ts.club.name if ts.club else None,
            "club_logo_url": club_public_logo_url(ts.club) if ts.club else None,
            "club_colors": parse_club_colors(ts.club.colors) if ts.club else [],
            "coach_name": ts.coach_name,
            "home_venue_id": ts.home_venue.id if ts.home_venue else None,
            "home_venue_name": ts.home_venue.name if ts.home_venue else None,
            "pool_rank": my_pool_rank,
            "pool_teams_count": len(pool_standings),
            "pool_is_provisional": pool_is_provisional,
            "tournament_result_label": tournament_result_label,
            "ffvb_links": build_ffvb_links_list(
                [
                    (
                        "pool",
                        ffvb_pool_url(
                            ts.season.code,
                            ts.pool.organizer.code_ffvb if ts.pool.organizer else None,
                            ts.pool.code,
                            division_code=ts.pool.division_code,
                            tour=ts.pool.tour,
                        ),
                        f"Poule {ts.pool.code} sur FFVB",
                    ),
                ]
            ),
        },
        "cdf_campaign": cdf_campaign,
        "team_journey": team_journey,
        "pool_standings": pool_standings,
        "season_stats": season_stats,
        "career_stats": career_stats,
        "history": team_history,
        "roster": roster,
        "coaches": coaches,
        "matches": cdf_campaign["matches"] if (cdf_campaign and not side and not status) else matches_out,
        "map_context": {
            "home_club": home_club_geo,
            "home_venue": home_venue_geo,
            "match_points": team_map_points,
        },
    }


def _compute_match_standings_context(session: Session, match: MatchModel) -> dict[str, Any]:
    """Compute provisional pool standings immediately before and after this match."""
    if match.home_team_id is None or match.away_team_id is None:
        return {"is_relevant": False}
    pool = match.pool
    div = pool.division
    if div in (
        Division.COUPE_DE_FRANCE,
        Division.COUPE_DE_FRANCE_BEACH,
        Division.COUPE_DE_FRANCE_ASSIS,
        Division.COUPE_DE_FRANCE_SOURD,
    ):
        return {"is_relevant": False}

    teams_rows = list(
        session.execute(
            select(TeamSeasonModel, ClubModel)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .where(TeamSeasonModel.pool_id == match.pool_id)
        ).all()
    )
    if len(teams_rows) < 3:
        return {"is_relevant": False}

    pool_matches = list(
        session.scalars(
            select(MatchModel).where(
                MatchModel.pool_id == match.pool_id,
                MatchModel.status.in_(
                    [MatchStatus.PLAYED, MatchStatus.FORFEIT, MatchStatus.PENALTY, MatchStatus.DOUBLE_FORFEIT]
                ),
                MatchModel.home_team_id.is_not(None),
                MatchModel.away_team_id.is_not(None),
            )
        ).all()
    )

    def _match_sort_key(m_item: MatchModel) -> tuple[str, int, int]:
        d_str = m_item.scheduled_date.isoformat() if m_item.scheduled_date else "9999-12-31"
        j_num = int(m_item.journee) if m_item.journee is not None else 9999
        return (d_str, j_num, m_item.id)

    pool_matches.sort(key=_match_sort_key)
    target_key = _match_sort_key(match)
    hi_ids = {match.home_team_id, match.away_team_id}

    team_meta: dict[int, dict[str, Any]] = {}
    for ts, club in teams_rows:
        team_meta[ts.id] = {
            "team_season_id": ts.id,
            "team_name": ts.name,
            "club_id": club.id if club else None,
            "club_name": club.name if club else None,
            "club_logo_url": club_public_logo_url(club) if club else None,
            "club_colors": parse_club_colors(club.colors) if club else [],
            "is_highlighted": ts.id in hi_ids,
        }

    def _tally(subset: list[MatchModel]) -> list[dict[str, Any]]:
        acc: dict[int, dict[str, int]] = {
            tid: {
                "pts": 0,
                "mj": 0,
                "wins": 0,
                "losses": 0,
                "sw": 0,
                "sl": 0,
                "pf": 0,
                "pa": 0,
            }
            for tid in team_meta
        }
        for m_item in subset:
            h_id = m_item.home_team_id
            a_id = m_item.away_team_id
            hs = m_item.home_sets or 0
            as_ = m_item.away_sets or 0
            hp = m_item.home_total_points or 0
            ap = m_item.away_total_points or 0
            if h_id in acc:
                h_won = (m_item.winner_team_id == h_id) if m_item.winner_team_id is not None else None
                acc[h_id]["pts"] += _ffvb_ranking_points(hs, as_, won=h_won, is_forfeit=m_item.is_forfeit)
                acc[h_id]["mj"] += 1
                if h_won is True:
                    acc[h_id]["wins"] += 1
                elif h_won is False:
                    acc[h_id]["losses"] += 1
                acc[h_id]["sw"] += hs
                acc[h_id]["sl"] += as_
                acc[h_id]["pf"] += hp
                acc[h_id]["pa"] += ap
            if a_id in acc:
                a_won = (m_item.winner_team_id == a_id) if m_item.winner_team_id is not None else None
                acc[a_id]["pts"] += _ffvb_ranking_points(as_, hs, won=a_won, is_forfeit=m_item.is_forfeit)
                acc[a_id]["mj"] += 1
                if a_won is True:
                    acc[a_id]["wins"] += 1
                elif a_won is False:
                    acc[a_id]["losses"] += 1
                acc[a_id]["sw"] += as_
                acc[a_id]["sl"] += hs
                acc[a_id]["pf"] += ap
                acc[a_id]["pa"] += hp

        ordered = sorted(
            team_meta.keys(),
            key=lambda tid: (
                -acc[tid]["pts"],
                -acc[tid]["wins"],
                -(acc[tid]["sw"] - acc[tid]["sl"]),
                -(acc[tid]["pf"] - acc[tid]["pa"]),
                team_meta[tid]["team_name"],
            ),
        )
        rows: list[dict[str, Any]] = []
        for rank_idx, tid in enumerate(ordered, start=1):
            st = acc[tid]
            rows.append(
                {
                    "rank": rank_idx,
                    **team_meta[tid],
                    "ranking_points": st["pts"],
                    "matches_played": st["mj"],
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "sets_won": st["sw"],
                    "sets_lost": st["sl"],
                    "points_for": st["pf"],
                    "points_against": st["pa"],
                }
            )
        return rows

    before_matches = [m_item for m_item in pool_matches if _match_sort_key(m_item) < target_key]
    target_in_pool = any(m_item.id == match.id for m_item in pool_matches)
    after_matches = [m_item for m_item in pool_matches if _match_sort_key(m_item) <= target_key]
    if not target_in_pool and match.status == MatchStatus.PLAYED:
        after_matches.append(match)

    standings_before = _tally(before_matches)
    standings_after = _tally(after_matches)
    before_by_tid = {int(r["team_season_id"]): r for r in standings_before}
    after_by_tid = {int(r["team_season_id"]): r for r in standings_after}

    return {
        "is_relevant": True,
        "teams_count": len(team_meta),
        "matches_before_count": len(before_matches),
        "matches_after_count": len(after_matches),
        "home_before": before_by_tid.get(match.home_team_id),
        "home_after": after_by_tid.get(match.home_team_id),
        "away_before": before_by_tid.get(match.away_team_id),
        "away_after": after_by_tid.get(match.away_team_id),
        "standings_before": standings_before,
        "standings_after": standings_after,
    }


def _build_set_events_payload(
    *,
    set_analysis: SetAnalysis,
    formations: dict[str, dict[str, Any]],
    subs_list: list[dict[str, Any]],
    timeouts_list: list[dict[str, Any]],
    sanctions_list: list[dict[str, Any]],
    person_map: dict[int, PersonModel],
    player_meta_by_key: dict[tuple[str, int | None], dict[str, Any]],
    player_meta_by_pid: dict[int, dict[str, Any]],
    sets_to_win: int,
    h_sets_before: int,
    a_sets_before: int,
) -> list[dict[str, Any]]:
    """Build deterministic event-by-event timeline for set visualization and animated replay."""
    rot_size = int(getattr(set_analysis.timeline, "rotation_size", 6) or 6)

    def _clone_lineup(side_key: str) -> dict[str, Any]:
        src = formations.get(side_key) or {}
        out: dict[str, Any] = {}
        for pos in range(1, rot_size + 1):
            slot = src.get(str(pos))
            if slot:
                pid = slot.get("person_id")
                pmeta = player_meta_by_pid.get(pid) if pid else None
                out[str(pos)] = {
                    "position": pos,
                    "jersey": slot.get("jersey"),
                    "person_id": pid,
                    "full_name": slot.get("full_name"),
                    "estimated_role": slot.get("estimated_role"),
                    "is_captain": bool(pmeta.get("is_captain")) if pmeta else False,
                    "is_libero": bool(pmeta.get("is_libero")) if pmeta else False,
                    "is_sub": False,
                }
        return out

    def _snapshot(lineup: dict[str, dict[str, Any]]) -> dict[str, Any]:
        return {k: dict(v) for k, v in lineup.items()}

    def _rotate_clockwise(lineup: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        if not lineup:
            return lineup
        rotated: dict[str, dict[str, Any]] = {}
        for pos in range(1, rot_size + 1):
            src_pos = (pos % rot_size) + 1
            if str(src_pos) in lineup:
                slot = dict(lineup[str(src_pos)])
                slot["position"] = pos
                rotated[str(pos)] = slot
        return rotated

    def _apply_sub(lineup: dict[str, dict[str, Any]], sub: dict[str, Any]) -> None:
        if not lineup:
            return
        target_pos: str | None = None
        out_pid = sub.get("player_out_id")
        out_j = str(sub.get("player_out_jersey")) if sub.get("player_out_jersey") is not None else None
        for pos_k, slot in lineup.items():
            if out_pid is not None and slot.get("person_id") == out_pid:
                target_pos = pos_k
                break
            if out_j is not None and str(slot.get("jersey")) == out_j:
                target_pos = pos_k
                break
        if target_pos is None:
            pos_fallback = str(sub.get("position") or "")
            if pos_fallback in lineup:
                target_pos = pos_fallback
        if target_pos is None:
            return
        in_pid = sub.get("player_in_id")
        p_obj = person_map.get(in_pid) if in_pid else None
        pmeta = (
            player_meta_by_pid.get(in_pid)
            if in_pid
            else player_meta_by_key.get((sub["side"], sub.get("player_in_jersey")))
        )
        lineup[target_pos] = {
            "position": int(target_pos) if target_pos.isdigit() else target_pos,
            "jersey": sub.get("player_in_jersey"),
            "person_id": in_pid,
            "full_name": p_obj.full_name if p_obj else sub.get("player_in_name"),
            "estimated_role": pmeta.get("estimated_role") if pmeta else None,
            "is_captain": bool(pmeta.get("is_captain")) if pmeta else False,
            "is_libero": bool(pmeta.get("is_libero")) if pmeta else False,
            "is_sub": True,
        }

    cur_lineups = {
        "HOME": _clone_lineup("HOME"),
        "AWAY": _clone_lineup("AWAY"),
    }

    events: list[dict[str, Any]] = [
        {
            "event_index": 0,
            "type": "SET_START",
            "set_number": set_analysis.set_number,
            "home_score": 0,
            "away_score": 0,
            "serving_side": set_analysis.first_serving_side.value if set_analysis.first_serving_side else None,
            "home_lineup": _snapshot(cur_lineups["HOME"]),
            "away_lineup": _snapshot(cur_lineups["AWAY"]),
        }
    ]

    # Bucket non-rally events by total_points = home_score + away_score
    subs_by_tot: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for sub in subs_list:
        h_s = sub.get("home_score")
        a_s = sub.get("away_score")
        tot = int(h_s) + int(a_s) if (h_s is not None and a_s is not None) else 0
        subs_by_tot[tot].append(sub)

    tos_by_tot: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for to in timeouts_list:
        tot = int(to.get("home_score", 0)) + int(to.get("away_score", 0))
        tos_by_tot[tot].append(to)

    sanc_by_tot: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for sc in sanctions_list:
        h_s = sc.get("home_score")
        a_s = sc.get("away_score")
        tot = int(h_s) + int(a_s) if (h_s is not None and a_s is not None) else 0
        sanc_by_tot[tot].append(sc)

    sw_h = set_analysis.court_switch_home_score
    sw_a = set_analysis.court_switch_away_score
    sw_tot = (int(sw_h) + int(sw_a)) if (sw_h is not None and sw_a is not None) else None
    sw_emitted = False

    sp_thresh = 14 if set_analysis.set_number == 5 or (sets_to_win == 2 and set_analysis.set_number == 3) else 24

    def _emit_at_score(tot_pts: int, cur_h: int, cur_a: int, srv_side: str | None) -> None:
        nonlocal sw_emitted
        for sc in sanc_by_tot.pop(tot_pts, []):
            events.append(
                {
                    "event_index": len(events),
                    "type": "SANCTION",
                    "set_number": set_analysis.set_number,
                    "side": sc["side"],
                    "sanction_type": sc["type"],
                    "jersey": sc.get("jersey"),
                    "player_name": sc.get("player_name"),
                    "home_score": cur_h,
                    "away_score": cur_a,
                    "serving_side": srv_side,
                    "home_lineup": _snapshot(cur_lineups["HOME"]),
                    "away_lineup": _snapshot(cur_lineups["AWAY"]),
                }
            )
        for to in tos_by_tot.pop(tot_pts, []):
            events.append(
                {
                    "event_index": len(events),
                    "type": "TIMEOUT",
                    "set_number": set_analysis.set_number,
                    "side": to["side"],
                    "home_score": to.get("home_score", cur_h),
                    "away_score": to.get("away_score", cur_a),
                    "stopped_opponent_run": to.get("stopped_opponent_run"),
                    "rating": to.get("rating"),
                    "pre_trend": to.get("pre_trend"),
                    "post_trend": to.get("post_trend"),
                    "trend_delta": to.get("trend_delta"),
                    "serving_side": srv_side,
                    "home_lineup": _snapshot(cur_lineups["HOME"]),
                    "away_lineup": _snapshot(cur_lineups["AWAY"]),
                }
            )
        for sub in subs_by_tot.pop(tot_pts, []):
            _apply_sub(cur_lineups[sub["side"]], sub)
            events.append(
                {
                    "event_index": len(events),
                    "type": "SUBSTITUTION",
                    "set_number": set_analysis.set_number,
                    "side": sub["side"],
                    "position": sub.get("position"),
                    "player_in_id": sub.get("player_in_id"),
                    "player_in_jersey": sub.get("player_in_jersey"),
                    "player_in_name": sub.get("player_in_name"),
                    "player_out_id": sub.get("player_out_id"),
                    "player_out_jersey": sub.get("player_out_jersey"),
                    "player_out_name": sub.get("player_out_name"),
                    "is_closed": sub.get("is_closed", False),
                    "home_score": sub.get("home_score") if sub.get("home_score") is not None else cur_h,
                    "away_score": sub.get("away_score") if sub.get("away_score") is not None else cur_a,
                    "serving_side": srv_side,
                    "home_lineup": _snapshot(cur_lineups["HOME"]),
                    "away_lineup": _snapshot(cur_lineups["AWAY"]),
                }
            )
        if sw_tot is not None and not sw_emitted and tot_pts == sw_tot:
            sw_emitted = True
            events.append(
                {
                    "event_index": len(events),
                    "type": "COURT_SWITCH",
                    "set_number": set_analysis.set_number,
                    "home_score": sw_h,
                    "away_score": sw_a,
                    "serving_side": srv_side,
                    "home_lineup": _snapshot(cur_lineups["HOME"]),
                    "away_lineup": _snapshot(cur_lineups["AWAY"]),
                }
            )

    rallies = set_analysis.timeline.iter_rallies() if set_analysis.timeline.timeline_valid else []
    _emit_at_score(0, 0, 0, set_analysis.first_serving_side.value if set_analysis.first_serving_side else None)

    run_streak = 0
    last_srv_side: str | None = None
    for r in rallies:
        srv_s = r.serving_side.value
        rcv_s = r.receiving_side.value
        win_s = r.winner_side.value
        run_streak = (run_streak + 1 if last_srv_side == srv_s else 1) if r.is_break_point else 0
        last_srv_side = srv_s

        is_sp_home = r.start_home >= sp_thresh and r.start_home > r.start_away
        is_sp_away = r.start_away >= sp_thresh and r.start_away > r.start_home
        is_sp = is_sp_home or is_sp_away
        is_mp = (is_sp_home and h_sets_before + 1 >= sets_to_win) or (is_sp_away and a_sets_before + 1 >= sets_to_win)

        lineup_before_home = _snapshot(cur_lineups["HOME"])
        lineup_before_away = _snapshot(cur_lineups["AWAY"])

        if r.is_sideout:
            cur_lineups[rcv_s] = _rotate_clockwise(cur_lineups[rcv_s])

        srv_slot = lineup_before_home.get("1") if srv_s == "HOME" else lineup_before_away.get("1")
        srv_pid = r.server_person_id or (srv_slot.get("person_id") if srv_slot else None)
        srv_name = (
            person_map[srv_pid].full_name
            if srv_pid and srv_pid in person_map
            else (srv_slot.get("full_name") if srv_slot else None)
        )
        srv_jersey = r.server_jersey or (str(srv_slot.get("jersey")) if srv_slot and srv_slot.get("jersey") else None)

        events.append(
            {
                "event_index": len(events),
                "type": "RALLY",
                "set_number": set_analysis.set_number,
                "rally_index": r.rally_index,
                "turn_index": r.turn_index,
                "serving_side": srv_s,
                "receiving_side": rcv_s,
                "winner_side": win_s,
                "server_person_id": srv_pid,
                "server_jersey": srv_jersey,
                "server_name": srv_name,
                "serving_rotation_pos": r.serving_rotation_pos,
                "start_home": r.start_home,
                "start_away": r.start_away,
                "home_score": r.end_home,
                "away_score": r.end_away,
                "is_break_point": r.is_break_point,
                "is_sideout": r.is_sideout,
                "rotated_side": rcv_s if r.is_sideout else None,
                "run_streak": run_streak,
                "serve_number_in_turn": r.serve_number_in_turn,
                "is_set_point": is_sp,
                "is_match_point": is_mp,
                "home_lineup_before": lineup_before_home,
                "away_lineup_before": lineup_before_away,
                "home_lineup": _snapshot(cur_lineups["HOME"]),
                "away_lineup": _snapshot(cur_lineups["AWAY"]),
            }
        )
        _emit_at_score(r.end_home + r.end_away, r.end_home, r.end_away, win_s)

    # Flush any remaining non-rally events when timeline wasn't valid or scores exceeded
    for rem_tot in sorted(set(subs_by_tot.keys()) | set(tos_by_tot.keys()) | set(sanc_by_tot.keys())):
        _emit_at_score(rem_tot, set_analysis.home_score, set_analysis.away_score, None)

    events.append(
        {
            "event_index": len(events),
            "type": "SET_END",
            "set_number": set_analysis.set_number,
            "home_score": set_analysis.home_score,
            "away_score": set_analysis.away_score,
            "winner_side": set_analysis.winner_side.value if set_analysis.winner_side else None,
            "home_lineup": _snapshot(cur_lineups["HOME"]),
            "away_lineup": _snapshot(cur_lineups["AWAY"]),
        }
    )
    return events


def get_match_detail(session: Session, match_id: int) -> dict[str, Any] | None:
    """Return full match details, reconstructed set-by-set timelines, formations, and player stats."""
    match = session.scalar(
        select(MatchModel)
        .where(MatchModel.id == match_id)
        .options(
            selectinload(MatchModel.season),
            selectinload(MatchModel.organizer),
            selectinload(MatchModel.competition),
            selectinload(MatchModel.pool),
            selectinload(MatchModel.venue)
            .options(SAFE_VENUE_LOAD)
            .selectinload(VenueModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.home_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.away_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.sets),
            selectinload(MatchModel.players).selectinload(MatchPlayerModel.person),
            selectinload(MatchModel.coaches).selectinload(MatchCoachModel.person),
            selectinload(MatchModel.referees).selectinload(MatchRefereeModel.person),
            selectinload(MatchModel.sanctions),
        )
    )
    if match is None:
        return None

    analysis = analyze_match_from_db(session, match)
    person_map: dict[int, PersonModel] = {mp.person_id: mp.person for mp in match.players}
    pro_row = session.scalar(select(MatchProDataModel).where(MatchProDataModel.match_id == match_id))
    match_pro_d: dict[str, Any] | None = None
    team_pro_d: dict[Side, dict[str, Any]] = {}
    player_pro_d: dict[tuple[Side, int], dict[str, Any]] = {}
    pro_rally_lookup: dict[tuple[int, int, int], dict[str, Any]] = {}
    if pro_row is not None:
        participants_norm = [
            (
                mp.person_id,
                mp.side,
                str(mp.jersey) if mp.jersey is not None else None,
                str(mp.person.normalized_name or "") if mp.person else "",
            )
            for mp in match.players
        ]
        match_pro_d, team_pro_d, player_pro_d = _match_pro_player_metrics(pro_row, participants_norm)
        for sk, r_list in (pro_row.rallies_by_set or {}).items():
            if not str(sk).isdigit() or not isinstance(r_list, list):
                continue
            s_i = int(sk)
            for rr in r_list:
                if not isinstance(rr, dict) or rr.get("is_timeout") or rr.get("is_substitution"):
                    continue
                hs_r = rr.get("home_score")
                as_r = rr.get("away_score")
                if hs_r is None or as_r is None:
                    continue
                if rr.get("action_text") or rr.get("skill"):
                    pro_rally_lookup[(s_i, int(hs_r), int(as_r))] = {
                        "action_text": rr.get("action_text"),
                        "skill": rr.get("skill"),
                        "player_jersey": rr.get("player_jersey"),
                        "player_name": rr.get("player_name"),
                        "team_flag": rr.get("team_flag"),
                    }

    match_role_rows = session.scalars(
        select(PlayerMatchRoleModel).where(PlayerMatchRoleModel.match_id == match_id)
    ).all()
    mr_by_ts_pid = {(mr.team_season_id, mr.person_id): mr for mr in match_role_rows}
    mr_by_pid = {mr.person_id: mr for mr in match_role_rows}
    career_role_by_pid: dict[int, PlayerRoleEstimateModel] = {}
    all_pids = list(person_map.keys())
    if all_pids:
        career_role_by_pid = {
            est.person_id: est
            for est in session.scalars(
                select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id.in_(all_pids))
            ).all()
        }

    # Build starting formations with names, jerseys, roles & substitutions per set
    ordered_sets = sorted(match.sets, key=lambda s: s.number)
    set_ids = [s.id for s in ordered_sets]
    formations_by_set: dict[int, dict[str, dict[str, Any]]] = {}
    subs_by_set: dict[int, list[dict[str, Any]]] = defaultdict(list)
    if set_ids:
        for mst in session.scalars(select(MatchSetTeamModel).where(MatchSetTeamModel.match_set_id.in_(set_ids))):
            pos_players: dict[str, Any] = {}
            pid_attrs = {
                "1": mst.pos_1_player_id,
                "2": mst.pos_2_player_id,
                "3": mst.pos_3_player_id,
                "4": mst.pos_4_player_id,
                "5": mst.pos_5_player_id,
                "6": mst.pos_6_player_id,
            }
            for pos_str, jersey in (mst.formation or {}).items():
                pid = pid_attrs.get(str(pos_str))
                p_obj = person_map.get(pid) if pid else None
                mr_slot = (
                    mr_by_ts_pid.get((mst.team_season_id, pid))
                    if (mst.team_season_id is not None and pid is not None)
                    else (mr_by_pid.get(pid) if pid is not None else None)
                )
                est_slot = career_role_by_pid.get(pid) if pid is not None else None
                pos_players[str(pos_str)] = {
                    "position": int(pos_str) if str(pos_str).isdigit() else pos_str,
                    "jersey": jersey,
                    "person_id": pid,
                    "full_name": p_obj.full_name if p_obj else None,
                    "estimated_role": (
                        mr_slot.estimated_role.value if mr_slot else (est_slot.primary_role.value if est_slot else None)
                    ),
                    "role_confidence": (mr_slot.confidence if mr_slot else (est_slot.confidence if est_slot else None)),
                }
            formations_by_set.setdefault(mst.match_set_id, {})[mst.side.value] = pos_players

        for sub in session.scalars(
            select(MatchSetSubstitutionModel)
            .where(MatchSetSubstitutionModel.match_set_id.in_(set_ids))
            .order_by(MatchSetSubstitutionModel.order_index, MatchSetSubstitutionModel.id)
        ):
            p_in = person_map.get(sub.player_in_id) if sub.player_in_id else None
            p_out = person_map.get(sub.player_out_id) if sub.player_out_id else None
            h_sc = sub.team_score if sub.side == Side.HOME else sub.opponent_score
            a_sc = sub.opponent_score if sub.side == Side.HOME else sub.team_score
            subs_by_set[sub.match_set_id].append(
                {
                    "side": sub.side.value,
                    "position": sub.position,
                    "player_in_id": sub.player_in_id,
                    "player_in_jersey": sub.player_in_jersey,
                    "player_in_name": p_in.full_name if p_in else None,
                    "player_out_id": sub.player_out_id,
                    "player_out_jersey": sub.player_out_jersey,
                    "player_out_name": p_out.full_name if p_out else None,
                    "team_score": sub.team_score,
                    "opponent_score": sub.opponent_score,
                    "home_score": h_sc,
                    "away_score": a_sc,
                    "is_closed": sub.is_closed,
                    "order_index": sub.order_index,
                }
            )

    # Pre-build player meta lookup for live lineup rendering & simulation
    player_meta_by_pid: dict[int, dict[str, Any]] = {}
    player_meta_by_key: dict[tuple[str, int | None], dict[str, Any]] = {}
    for mp in match.players:
        mr_slot = mr_by_ts_pid.get((mp.team_season_id, mp.person_id)) or mr_by_pid.get(mp.person_id)
        est_slot = career_role_by_pid.get(mp.person_id)
        meta_entry = {
            "person_id": mp.person_id,
            "is_captain": mp.is_captain,
            "is_libero": mp.is_libero,
            "estimated_role": (
                mr_slot.estimated_role.value if mr_slot else (est_slot.primary_role.value if est_slot else None)
            ),
        }
        player_meta_by_pid[mp.person_id] = meta_entry
        player_meta_by_key[(mp.side.value, mp.jersey)] = meta_entry

    sanctions_by_set: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for sc in match.sanctions:
        p_obj = person_map.get(sc.person_id) if sc.person_id else None
        h_sc = sc.team_score if sc.side == Side.HOME else sc.opponent_score
        a_sc = sc.opponent_score if sc.side == Side.HOME else sc.team_score
        sanctions_by_set[sc.set_number].append(
            {
                "set_number": sc.set_number,
                "side": sc.side.value,
                "type": sc.sanction_type.value,
                "jersey": sc.player_jersey,
                "person_id": sc.person_id,
                "player_name": p_obj.full_name if p_obj else None,
                "team_score": sc.team_score,
                "opponent_score": sc.opponent_score,
                "home_score": h_sc,
                "away_score": a_sc,
            }
        )

    # Infer sets_to_win for match-point detection in simulation
    max_set_num = max((s.set_number for s in analysis.sets), default=0)
    if max(analysis.home_sets, analysis.away_sets) >= 3 or max_set_num >= 4:
        sets_to_win_sim = 3
    elif (max(analysis.home_sets, analysis.away_sets) == 2 and max_set_num <= 3) or any(
        s.set_number == 3 and s.court_switch_home_score is not None for s in analysis.sets
    ):
        sets_to_win_sim = 2
    else:
        sets_to_win_sim = 3

    db_set_by_num = {s.number: s for s in ordered_sets}
    sets_out: list[dict[str, Any]] = []
    h_sets_prog = 0
    a_sets_prog = 0
    for s in analysis.sets:
        db_s = db_set_by_num.get(s.set_number)
        set_dict = s.to_dict(include_timeline=False)
        set_formations = formations_by_set.get(db_s.id, {}) if db_s else {}
        set_subs = subs_by_set.get(db_s.id, []) if db_s else []
        set_sanctions = sanctions_by_set.get(s.set_number, [])
        all_tos: list[dict[str, Any]] = [
            {
                "side": to.side.value,
                "team_score": to.team_score,
                "opponent_score": to.opponent_score,
                "home_score": to.team_score if to.side == Side.HOME else to.opponent_score,
                "away_score": to.opponent_score if to.side == Side.HOME else to.team_score,
                "serving_side": to.serving_side.value if to.serving_side else None,
                "turn_index": to.turn_index,
                "opponent_points_after_on_turn": to.opponent_points_after_on_turn,
                "stopped_opponent_run": to.stopped_opponent_run,
                "rating": to.rating,
                "pre_trend": to.pre_trend,
                "post_trend": to.post_trend,
                "trend_delta": to.trend_delta,
            }
            for to in s.timeline.timeout_evaluations
        ]
        all_tos.sort(key=lambda x: (int(x["home_score"]) + int(x["away_score"]), str(x["side"])))

        set_dict["timeline"] = {
            "timeline_valid": s.timeline.timeline_valid,
            "warnings": list(s.timeline.warnings),
            "turns": [
                {
                    "turn_index": t.turn_index,
                    "side": t.side.value,
                    "rotation_pos": t.rotation_pos,
                    "server_jersey": t.server_jersey,
                    "server_person_id": t.server_person_id,
                    "server_name": (
                        person_map[t.server_person_id].full_name
                        if t.server_person_id and t.server_person_id in person_map
                        else None
                    ),
                    "start_score_home": t.start_score_home,
                    "start_score_away": t.start_score_away,
                    "end_score_home": t.end_score_home,
                    "end_score_away": t.end_score_away,
                    "break_points": t.break_points,
                    "serves_attempted": t.serves_attempted,
                }
                for t in s.timeline.turns
            ],
            "timeouts_home": [to for to in all_tos if to["side"] == "HOME"],
            "timeouts_away": [to for to in all_tos if to["side"] == "AWAY"],
            "timeouts": all_tos,
            "substitutions": set_subs,
            "sanctions": set_sanctions,
        }
        set_dict["formations"] = set_formations
        set_dict["substitutions"] = set_subs
        set_dict["timeouts"] = all_tos
        set_dict["sanctions"] = set_sanctions
        events_payload = _build_set_events_payload(
            set_analysis=s,
            formations=set_formations,
            subs_list=set_subs,
            timeouts_list=all_tos,
            sanctions_list=set_sanctions,
            person_map=person_map,
            player_meta_by_key=player_meta_by_key,
            player_meta_by_pid=player_meta_by_pid,
            sets_to_win=sets_to_win_sim,
            h_sets_before=h_sets_prog,
            a_sets_before=a_sets_prog,
        )
        if pro_rally_lookup:
            for ev in events_payload:
                if (
                    ev.get("type") in ("RALLY", "POINT")
                    and ev.get("home_score") is not None
                    and ev.get("away_score") is not None
                ):
                    pa = pro_rally_lookup.get((s.set_number, int(ev["home_score"]), int(ev["away_score"])))
                    if pa is not None:
                        ev["pro_action"] = pa
        if pro_row is not None:
            p_scores = (pro_row.partial_scores or {}).get(str(s.set_number))
            if p_scores:
                set_dict["partial_scores"] = p_scores
        set_dict["events"] = events_payload
        if s.winner_side == Side.HOME:
            h_sets_prog += 1
        elif s.winner_side == Side.AWAY:
            a_sets_prog += 1
        sets_out.append(set_dict)

    home_club = match.home_team.club if match.home_team else None
    away_club = match.away_team.club if match.away_team else None
    home_club_geo = _club_geo_payload(home_club)
    away_club_geo = _club_geo_payload(away_club)

    venue_payload = None
    if match.venue is not None:
        v_dept = resolve_venue_department(
            match.venue.address.department if match.venue.address else None,
            postal_code=match.venue.postal_code,
            city=match.venue.city,
        )
        v_lat, v_lng, v_prec = resolve_coordinates(
            latitude=match.venue.latitude,
            longitude=match.venue.longitude,
            department=v_dept,
            city=match.venue.city,
            seed_key=f"venue:{match.venue.id}",
        )
        venue_payload = {
            "id": match.venue.id,
            "name": match.venue.name,
            "city": match.venue.city,
            "postal_code": match.venue.postal_code,
            "department": v_dept,
            "latitude": v_lat,
            "longitude": v_lng,
            "precision": v_prec,
        }

    target_lat = venue_payload["latitude"] if venue_payload else (home_club_geo["latitude"] if home_club_geo else None)
    target_lng = (
        venue_payload["longitude"] if venue_payload else (home_club_geo["longitude"] if home_club_geo else None)
    )
    travel_km: float | None = None
    if away_club_geo and target_lat is not None and target_lng is not None:
        travel_km = haversine_km(
            float(away_club_geo["latitude"]),
            float(away_club_geo["longitude"]),
            float(target_lat),
            float(target_lng),
        )

    players_out: list[dict[str, Any]] = []
    role_side_buckets: dict[str, dict[str, Any]] = {
        "HOME": {
            "players_total": 0,
            "players_resolved": 0,
            "players_libero": 0,
            "players_indetermine": 0,
            "conf_sum": 0.0,
            "conf_cnt": 0,
            "signals_map": {},
            "channel_weights": defaultdict(list),
        },
        "AWAY": {
            "players_total": 0,
            "players_resolved": 0,
            "players_libero": 0,
            "players_indetermine": 0,
            "conf_sum": 0.0,
            "conf_cnt": 0,
            "signals_map": {},
            "channel_weights": defaultdict(list),
        },
    }

    for p in sorted(
        analysis.players,
        key=lambda item: (
            0 if item.side == Side.HOME else 1,
            -item.points_won_serving,
            -item.sets_played,
            item.jersey or 999,
        ),
    ):
        person = person_map.get(p.person_id)
        ts_id_side = match.home_team_id if p.side == Side.HOME else match.away_team_id
        mr_p = mr_by_ts_pid.get((ts_id_side, p.person_id)) if ts_id_side else mr_by_pid.get(p.person_id)
        if mr_p is None:
            mr_p = mr_by_pid.get(p.person_id)
        est_p = career_role_by_pid.get(p.person_id)
        eff_role = mr_p.estimated_role.value if mr_p else (est_p.primary_role.value if est_p else None)
        eff_sec = (
            mr_p.secondary_role.value
            if (mr_p and mr_p.secondary_role)
            else (est_p.secondary_role.value if (est_p and est_p.secondary_role) else None)
        )
        eff_conf = mr_p.confidence if mr_p else (est_p.confidence if est_p else None)
        eff_scores: dict[str, Any] = (
            dict(mr_p.role_scores or {}) if mr_p else (dict(est_p.role_scores or {}) if est_p else {})
        )
        ev_details: dict[str, Any] = dict(mr_p.evidence_details or {}) if (mr_p and mr_p.evidence_details) else {}

        sb = role_side_buckets[p.side.value]
        sb["players_total"] += 1
        if eff_role == "LIBERO":
            sb["players_libero"] += 1
            sb["players_resolved"] += 1
        elif eff_role and eff_role != "INDETERMINE":
            sb["players_resolved"] += 1
        else:
            sb["players_indetermine"] += 1
        if eff_conf is not None and eff_role not in (None, "INDETERMINE"):
            sb["conf_sum"] += float(eff_conf)
            sb["conf_cnt"] += 1

        ev_signals: list[dict[str, Any]] = [s for s in (ev_details.get("signals") or []) if isinstance(s, dict)]
        for sig in ev_signals:
            scode = str(sig.get("code") or "other")
            if scode not in sb["signals_map"]:
                sb["signals_map"][scode] = {
                    "code": scode,
                    "label": sig.get("label") or scode,
                    "count": 0,
                    "max_weight": float(sig.get("weight") or 0.0),
                    "total_weight": 0.0,
                }
            s_acc = sb["signals_map"][scode]
            s_acc["count"] += 1
            w_val = float(sig.get("weight") or 0.0)
            s_acc["max_weight"] = max(s_acc["max_weight"], w_val)
            s_acc["total_weight"] = round(s_acc["total_weight"] + w_val, 3)

        ev_channels: dict[str, Any] = ev_details.get("channels") if isinstance(ev_details.get("channels"), dict) else {}
        for ch_key, ch_info in ev_channels.items():
            if not isinstance(ch_info, dict):
                continue
            sb["channel_weights"][str(ch_key)].append(
                (str(ch_info.get("label") or ch_key), float(ch_info.get("weight_pct") or 0.0))
            )

        players_out.append(
            {
                "person_id": p.person_id,
                "full_name": person.full_name if person else f"Joueur #{p.person_id}",
                "licence": person.licence if person else None,
                "side": p.side.value,
                "jersey": p.jersey,
                "is_captain": p.is_captain,
                "is_libero": p.is_libero,
                "estimated_role": eff_role,
                "secondary_role": eff_sec,
                "role_confidence": eff_conf,
                "role_evidence": mr_p.evidence_source if mr_p else ("career_fallback" if est_p else None),
                "role_scores": eff_scores,
                "role_evidence_details": ev_details,
                "career_role": est_p.primary_role.value if est_p else None,
                "career_confidence": est_p.confidence if est_p else None,
                "sets_started": p.sets_started,
                "sets_subbed_in": p.sets_subbed_in,
                "sets_played": p.sets_played,
                "service_turns": p.service_turns,
                "serves_attempted": p.serves_attempted,
                "points_won_serving": p.points_won_serving,
                "max_service_run": p.max_service_run,
                "sanctions_count": p.sanctions_count,
                "has_detailed_stats": bool(
                    match.has_fdme or p.sets_played > 0 or p.service_turns > 0 or p.lineup_known
                ),
                **p.to_metrics_dict(),
                "pro": player_pro_d.get((p.side, p.person_id)),
            }
        )

    def _finalize_role_bucket(side_key: str) -> dict[str, Any]:
        b = role_side_buckets[side_key]
        ch_weights: dict[str, list[tuple[str, float]]] = b["channel_weights"]
        active_cnt = sum(len(v) for v in ch_weights.values())
        total_w_sum = sum(w for vals in ch_weights.values() for _, w in vals)
        channels_summary: list[dict[str, Any]] = []
        if total_w_sum > 0 and active_cnt > 0:
            for ch_key, vals in ch_weights.items():
                lbl = vals[0][0]
                ch_sum = sum(w for _, w in vals)
                channels_summary.append(
                    {
                        "key": ch_key,
                        "label": lbl,
                        "avg_weight_pct": round(ch_sum / total_w_sum * 100.0, 1),
                        "players_count": len(vals),
                    }
                )
            channels_summary.sort(key=lambda x: -float(x["avg_weight_pct"]))
        signals_list = sorted(b["signals_map"].values(), key=lambda x: (-x["total_weight"], -x["count"]))
        return {
            "players_total": b["players_total"],
            "players_resolved": b["players_resolved"],
            "players_libero": b["players_libero"],
            "players_indetermine": b["players_indetermine"],
            "avg_confidence": round(b["conf_sum"] / b["conf_cnt"], 4) if b["conf_cnt"] > 0 else None,
            "signals_used": signals_list,
            "channels_summary": channels_summary,
        }

    role_detection_payload = {
        "has_match_roles": bool(match_role_rows),
        "version": ROLE_ESTIMATION_VERSION,
        "signals_registry": get_signal_registry_summary(),
        "home": _finalize_role_bucket("HOME"),
        "away": _finalize_role_bucket("AWAY"),
    }

    pool_standings_snapshot, pool_is_provisional = _pool_standings_snapshot(
        session,
        match.pool.id,
        highlight_ts_ids={tid for tid in (match.home_team_id, match.away_team_id) if tid is not None},
    )
    pool_standings_context = _compute_match_standings_context(session, match)
    ffvb_links = match_ffvb_links(
        season_code=match.season.code,
        organizer_code=match.organizer.code_ffvb,
        match_code=match.code,
        has_fdme=match.has_fdme,
        pool_code=match.pool.code,
        division_code=match.pool.division_code,
        tour=match.pool.tour,
        home_club_code=home_club.code_ffvb if home_club else None,
        home_club_name=home_club.name if home_club else (match.home_team.name if match.home_team else None),
        away_club_code=away_club.code_ffvb if away_club else None,
        away_club_name=away_club.name if away_club else (match.away_team.name if match.away_team else None),
        dataproject_url=pro_row.dataproject_url if pro_row else None,
        scoresheet_pdf_url=pro_row.scoresheet_pdf_url if pro_row else None,
        datavolley_pdf_url=pro_row.datavolley_pdf_url if pro_row else None,
    )

    return {
        "match": {
            "id": match.id,
            "code": match.code,
            "season": match.season.code,
            "organizer_id": match.organizer.id,
            "organizer": match.organizer.name,
            "organizer_code": match.organizer.code_ffvb,
            "competition_id": match.competition.id,
            "competition_name": match.competition.name,
            "pool_id": match.pool.id,
            "pool_code": match.pool.code,
            "pool_name": match.pool.name,
            "division": match.pool.division.value,
            "level_meta": get_level_meta(match.pool.division).to_dict(),
            "category": match.pool.category.value,
            "gender": match.pool.gender.value,
            "journee": match.journee,
            "date": match.scheduled_date.isoformat() if match.scheduled_date else None,
            "time": match.scheduled_time.strftime("%H:%M") if match.scheduled_time else None,
            "started_at": match.started_at.strftime("%H:%M") if match.started_at else None,
            "ended_at": match.ended_at.strftime("%H:%M") if match.ended_at else None,
            "duration_minutes": match.duration_minutes,
            "status": match.status.value,
            "has_fdme": match.has_fdme,
            "has_flow_data": analysis.has_flow_data,
            "has_lineup_data": analysis.has_lineup_data,
            "has_pro_stats": pro_row is not None,
            "spectators": pro_row.spectators if pro_row else None,
            "mvp_name": pro_row.mvp_name if pro_row else None,
            "mvp_person_id": pro_row.mvp_person_id if pro_row else None,
            "is_forfeit": match.is_forfeit,
            "remarks": match.remarks,
            "home_team_id": match.home_team_id,
            "home_name": match.home_team.name if match.home_team else "Domicile",
            "home_club_id": home_club.id if home_club else None,
            "home_club_code": home_club.code_ffvb if home_club else None,
            "home_logo_url": club_public_logo_url(home_club) if home_club else None,
            "home_colors": parse_club_colors(home_club.colors) if home_club else [],
            "away_team_id": match.away_team_id,
            "away_name": match.away_team.name if match.away_team else "Extérieur",
            "away_club_id": away_club.id if away_club else None,
            "away_club_code": away_club.code_ffvb if away_club else None,
            "away_logo_url": club_public_logo_url(away_club) if away_club else None,
            "away_colors": parse_club_colors(away_club.colors) if away_club else [],
            "winner_side": analysis.winner_side.value if analysis.winner_side else None,
            "home_sets": analysis.home_sets,
            "away_sets": analysis.away_sets,
            "home_points": analysis.home_points,
            "away_points": analysis.away_points,
            "total_sets": analysis.total_sets,
            "timeline_valid_sets": analysis.timeline_valid_sets,
            "all_timelines_valid": analysis.all_timelines_valid,
            "total_rallies": analysis.home_points + analysis.away_points,
            "max_service_run": max(analysis.home_team.max_service_run, analysis.away_team.max_service_run),
            "lead_changes": analysis.lead_changes,
            "ties_count": analysis.ties_count,
            "tiebreak_played": analysis.tiebreak_played,
            "comeback_match": analysis.comeback_match,
            "comeback_from_0_2": analysis.comeback_from_0_2,
            "close_sets_count": analysis.close_sets_count,
        },
        "ffvb_links": ffvb_links,
        "pro_data": match_pro_d,
        "venue": venue_payload,
        "home_club_geo": home_club_geo,
        "away_club_geo": away_club_geo,
        "travel_distance_km": travel_km,
        "home_stats": {
            "sets_won": analysis.home_team.sets_won,
            "points_for": analysis.home_team.points_for,
            "service_turns": analysis.home_team.service_turns,
            "serves_attempted": analysis.home_team.serves_attempted,
            "break_points": analysis.home_team.break_points,
            "max_service_run": analysis.home_team.max_service_run,
            "timeouts_called": analysis.home_team.timeouts_called,
            "timeouts_effective": analysis.home_team.timeouts_effective,
            **analysis.home_team.to_metrics_dict(),
            "pro": team_pro_d.get(Side.HOME),
        },
        "away_stats": {
            "sets_won": analysis.away_team.sets_won,
            "points_for": analysis.away_team.points_for,
            "service_turns": analysis.away_team.service_turns,
            "serves_attempted": analysis.away_team.serves_attempted,
            "break_points": analysis.away_team.break_points,
            "max_service_run": analysis.away_team.max_service_run,
            "timeouts_called": analysis.away_team.timeouts_called,
            "timeouts_effective": analysis.away_team.timeouts_effective,
            **analysis.away_team.to_metrics_dict(),
            "pro": team_pro_d.get(Side.AWAY),
        },
        "sets": sets_out,
        "players": players_out,
        "role_detection": role_detection_payload,
        "coaches": [
            {
                "person_id": mc.person_id,
                "full_name": mc.person.full_name,
                "side": mc.side.value,
                "role": mc.role.value,
            }
            for mc in match.coaches
        ],
        "referees": [
            {
                "person_id": mr.person_id,
                "full_name": mr.person.full_name,
                "role": mr.role.value,
                "league_code": mr.league_code,
            }
            for mr in match.referees
        ],
        "sanctions": [
            {
                "set_number": sc.set_number,
                "side": sc.side.value,
                "type": sc.sanction_type.value,
                "jersey": sc.player_jersey,
                "team_score": sc.team_score,
                "opponent_score": sc.opponent_score,
            }
            for sc in match.sanctions
        ],
        "pool_standings_snapshot": pool_standings_snapshot,
        "pool_is_provisional": pool_is_provisional,
        "pool_standings_context": pool_standings_context,
    }


def get_player_match_detail(session: Session, match_id: int, person_id: int) -> dict[str, Any] | None:
    """Return exhaustive per-player analytics for a single match (presence, service turns, positions, subs)."""
    match = session.scalar(
        select(MatchModel)
        .where(MatchModel.id == match_id)
        .options(
            selectinload(MatchModel.season),
            selectinload(MatchModel.organizer),
            selectinload(MatchModel.competition),
            selectinload(MatchModel.pool),
            selectinload(MatchModel.venue).options(SAFE_VENUE_LOAD),
            selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
            selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
            selectinload(MatchModel.sets),
            selectinload(MatchModel.players).selectinload(MatchPlayerModel.person),
            selectinload(MatchModel.sanctions),
        )
    )
    if match is None:
        return None

    mp = next((item for item in match.players if item.person_id == person_id), None)
    if mp is None:
        return None

    analysis = analyze_match_from_db(session, match)
    player_stats = next(
        (pl for pl in analysis.players if pl.person_id == person_id and pl.side == mp.side),
        next((pl for pl in analysis.players if pl.person_id == person_id), None),
    )
    if player_stats is None:
        return None

    person_map: dict[int, PersonModel] = {item.person_id: item.person for item in match.players}
    jersey_lookup: dict[tuple[Side, int], int] = {
        (item.side, item.jersey): item.person_id for item in match.players if item.jersey is not None
    }

    my_team = match.home_team if mp.side == Side.HOME else match.away_team
    opp_team = match.away_team if mp.side == Side.HOME else match.home_team
    my_club = my_team.club if my_team else None
    opp_club = opp_team.club if opp_team else None
    home_club = match.home_team.club if match.home_team else None
    away_club = match.away_team.club if match.away_team else None

    mr_row = session.scalar(
        select(PlayerMatchRoleModel).where(
            PlayerMatchRoleModel.match_id == match_id,
            PlayerMatchRoleModel.person_id == person_id,
        )
    )
    career_est = session.scalar(select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id == person_id))

    ordered_sets = sorted(match.sets, key=lambda s: s.number)
    set_ids = [s.id for s in ordered_sets]
    team_states_by_set: dict[tuple[int, Side], MatchSetTeamModel] = {}
    subs_by_set_side: dict[tuple[int, Side], list[SubstitutionInput]] = defaultdict(list)
    if set_ids:
        for mst in session.scalars(select(MatchSetTeamModel).where(MatchSetTeamModel.match_set_id.in_(set_ids))):
            team_states_by_set[(mst.match_set_id, mst.side)] = mst
        for sub in session.scalars(
            select(MatchSetSubstitutionModel)
            .where(MatchSetSubstitutionModel.match_set_id.in_(set_ids))
            .order_by(MatchSetSubstitutionModel.order_index, MatchSetSubstitutionModel.id)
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

    db_set_by_num = {s.number: s for s in ordered_sets}
    set_presence: list[dict[str, Any]] = []
    service_turns_detail: list[dict[str, Any]] = []
    subs_involving_player: list[dict[str, Any]] = []

    pos_acc: dict[int, dict[str, Any]] = {
        pos: {
            "position": pos,
            "sets_started": 0,
            "sets_started_numbers": [],
            "sets_won": 0,
            "sets_lost": 0,
            "service_turns": 0,
            "serves_attempted": 0,
            "break_points": 0,
            "max_service_run": 0,
            "runs_3_plus": 0,
            "zero_point_turns": 0,
            "on_court_points_for": 0,
            "on_court_points_against": 0,
        }
        for pos in range(1, 7)
    }

    max_set_num = max((s.set_number for s in analysis.sets), default=0)
    sets_to_win = 3 if (max(analysis.home_sets, analysis.away_sets) >= 3 or max_set_num >= 4) else 2
    h_sets_prog = 0
    a_sets_prog = 0

    for s_an in analysis.sets:
        db_s = db_set_by_num.get(s_an.set_number)
        tot_rallies = s_an.home_score + s_an.away_score
        mst = team_states_by_set.get((db_s.id, mp.side)) if db_s else None
        subs_list = subs_by_set_side.get((db_s.id, mp.side), []) if db_s else []

        # Starting position in this set
        starting_pos: int | None = None
        if mst is not None:
            pid_attrs = {
                1: mst.pos_1_player_id,
                2: mst.pos_2_player_id,
                3: mst.pos_3_player_id,
                4: mst.pos_4_player_id,
                5: mst.pos_5_player_id,
                6: mst.pos_6_player_id,
            }
            for pos_i in range(1, 7):
                j_str = (mst.formation or {}).get(str(pos_i))
                resolved_pid = pid_attrs.get(pos_i)
                if resolved_pid is None and j_str and str(j_str).isdigit():
                    resolved_pid = jersey_lookup.get((mp.side, int(str(j_str))))
                if resolved_pid == person_id:
                    starting_pos = pos_i
                    break

        won_set = s_an.winner_side == mp.side
        if starting_pos is not None and starting_pos in pos_acc:
            pos_acc[starting_pos]["sets_started"] += 1
            pos_acc[starting_pos]["sets_started_numbers"].append(s_an.set_number)
            if s_an.winner_side is not None:
                if won_set:
                    pos_acc[starting_pos]["sets_won"] += 1
                else:
                    pos_acc[starting_pos]["sets_lost"] += 1

        # Compute presence intervals using canonical match_analyzer logic
        intervals_out: list[dict[str, Any]] = []
        rallies_played_set = 0
        on_for_set = 0
        on_against_set = 0
        if mst is not None and tot_rallies > 0 and not mp.is_libero:
            form_int = {int(k): str(v) for k, v in (mst.formation or {}).items() if str(k).isdigit()}
            pids = {
                1: mst.pos_1_player_id,
                2: mst.pos_2_player_id,
                3: mst.pos_3_player_id,
                4: mst.pos_4_player_id,
                5: mst.pos_5_player_id,
                6: mst.pos_6_player_id,
            }
            team_in = SetTeamInput(
                side=mp.side,
                formation=form_int,
                player_ids=pids,
                substitutions=subs_list,
            )
            lineup_exact, intervals_map = _compute_set_presence_intervals(
                mp.side, team_in, tot_rallies, s_an.timeline.rotation_size, jersey_lookup
            )
            p_ivs = intervals_map.get(person_id, [])
            rallies_list = s_an.timeline.iter_rallies() if s_an.timeline.timeline_valid else []
            for a_r, b_r in p_ivs:
                rallies_played_set += max(0, b_r - a_r)
                intervals_out.append(
                    {
                        "start_rally": a_r,
                        "end_rally": b_r,
                        "start_pct": round(a_r / tot_rallies * 100.0, 1),
                        "end_pct": round(b_r / tot_rallies * 100.0, 1),
                    }
                )
                if rallies_list:
                    for r_ev in rallies_list:
                        idx0 = r_ev.rally_index - 1
                        if a_r <= idx0 < b_r:
                            if r_ev.winner_side == mp.side:
                                on_for_set += 1
                            else:
                                on_against_set += 1
            if starting_pos is not None and starting_pos in pos_acc and rallies_list:
                pos_acc[starting_pos]["on_court_points_for"] += on_for_set
                pos_acc[starting_pos]["on_court_points_against"] += on_against_set
        else:
            lineup_exact = False

        # Substitutions in this set involving player
        set_subs_player: list[dict[str, Any]] = []
        for sub in subs_list:
            pid_in = sub.player_in_id or (
                jersey_lookup.get((mp.side, int(sub.player_in_jersey)))
                if sub.player_in_jersey and sub.player_in_jersey.isdigit()
                else None
            )
            pid_out = sub.player_out_id or (
                jersey_lookup.get((mp.side, int(sub.player_out_jersey)))
                if sub.player_out_jersey and sub.player_out_jersey.isdigit()
                else None
            )
            if pid_in == person_id or pid_out == person_id:
                partner_pid = pid_out if pid_in == person_id else pid_in
                partner_jersey = sub.player_out_jersey if pid_in == person_id else sub.player_in_jersey
                entry = {
                    "set_number": s_an.set_number,
                    "direction": "IN" if pid_in == person_id else "OUT",
                    "position": sub.position,
                    "team_score": sub.team_score,
                    "opponent_score": sub.opponent_score,
                    "is_closed": sub.is_closed,
                    "partner_person_id": partner_pid,
                    "partner_jersey": partner_jersey,
                    "partner_name": person_map[partner_pid].full_name if partner_pid in person_map else None,
                }
                set_subs_player.append(entry)
                subs_involving_player.append(entry)

        # Service turns by this player in this set
        set_turns_count = 0
        set_serves_count = 0
        set_bp_count = 0
        is_dec = s_an.set_number == 5 or (sets_to_win == 2 and s_an.set_number == 3)
        mt_thresh = 10 if is_dec else 20
        for t in s_an.timeline.turns:
            if t.side != mp.side or not t.is_actual_serve_turn:
                continue
            matches_player = t.server_person_id == person_id or (
                t.server_person_id is None
                and mp.jersey is not None
                and t.server_jersey is not None
                and t.server_jersey.isdigit()
                and int(t.server_jersey) == mp.jersey
            )
            if not matches_player:
                continue
            set_turns_count += 1
            set_serves_count += t.serves_attempted
            set_bp_count += t.break_points

            is_mt = max(t.start_score_home, t.start_score_away) >= mt_thresh
            service_turns_detail.append(
                {
                    "set_number": s_an.set_number,
                    "turn_index": t.turn_index,
                    "rotation_pos": t.rotation_pos,
                    "start_score_home": t.start_score_home,
                    "start_score_away": t.start_score_away,
                    "end_score_home": t.end_score_home,
                    "end_score_away": t.end_score_away,
                    "serves_attempted": t.serves_attempted,
                    "break_points": t.break_points,
                    "won_set_on_serve": t.won_set_on_serve,
                    "is_money_time": is_mt,
                }
            )
            if t.rotation_pos in pos_acc:
                pa = pos_acc[t.rotation_pos]
                pa["service_turns"] += 1
                pa["serves_attempted"] += t.serves_attempted
                pa["break_points"] += t.break_points
                pa["max_service_run"] = max(pa["max_service_run"], t.serves_attempted)
                if t.serves_attempted >= 3:
                    pa["runs_3_plus"] += 1
                if t.break_points == 0:
                    pa["zero_point_turns"] += 1

        pres_pct = (
            round(rallies_played_set / tot_rallies * 100.0, 1)
            if (lineup_exact and tot_rallies > 0 and not mp.is_libero)
            else None
        )
        est_min = (
            round(float(s_an.duration_minutes) * (rallies_played_set / tot_rallies), 1)
            if (pres_pct is not None and s_an.duration_valid and s_an.duration_minutes)
            else None
        )
        played_set = (
            starting_pos is not None or any(s["direction"] == "IN" for s in set_subs_player) or set_turns_count > 0
        )

        set_presence.append(
            {
                "set_number": s_an.set_number,
                "home_score": s_an.home_score,
                "away_score": s_an.away_score,
                "won_set": won_set,
                "duration_minutes": s_an.duration_minutes if s_an.duration_valid else None,
                "played": played_set,
                "started": starting_pos is not None,
                "starting_pos": starting_pos,
                "lineup_exact": lineup_exact,
                "intervals": intervals_out,
                "rallies_played": rallies_played_set if lineup_exact else None,
                "total_rallies": tot_rallies,
                "presence_pct": pres_pct,
                "court_time_minutes": est_min,
                "on_court_points_for": on_for_set if s_an.timeline.timeline_valid else None,
                "on_court_points_against": on_against_set if s_an.timeline.timeline_valid else None,
                "on_court_point_diff": (on_for_set - on_against_set) if s_an.timeline.timeline_valid else None,
                "substitutions": set_subs_player,
                "service_turns": set_turns_count,
                "serves_attempted": set_serves_count,
                "break_points": set_bp_count,
            }
        )
        if s_an.winner_side == Side.HOME:
            h_sets_prog += 1
        elif s_an.winner_side == Side.AWAY:
            a_sets_prog += 1

    position_stats: list[dict[str, Any]] = []
    for pos in range(1, 7):
        pa = pos_acc[pos]
        rs = player_stats.rotation_stats.get(pos)
        srv_att = rs.serves_attempted if rs is not None else pa["serves_attempted"]
        bp = rs.break_points if rs is not None else pa["break_points"]
        r_played = rs.rallies_played if rs is not None else 0
        p_won = rs.points_won if rs is not None else 0
        p_lost = rs.points_lost if rs is not None else 0
        rec_faced = rs.receptions_faced if rs is not None else 0
        so_earned = rs.sideouts_earned if rs is not None else 0
        position_stats.append(
            {
                "position": pos,
                "rotation_pos": pos,
                "rallies_played": r_played,
                "points_won": p_won,
                "points_lost": p_lost,
                "point_diff": p_won - p_lost,
                "win_pct": safe_pct(p_won, r_played),
                "win_loss_ratio": (round(p_won / p_lost, 2) if p_lost > 0 else (float(p_won) if p_won > 0 else None)),
                "service_turns": pa["service_turns"],
                "serves_attempted": srv_att,
                "break_points": bp,
                "break_point_pct": safe_pct(bp, srv_att),
                "receptions_faced": rec_faced,
                "sideouts_earned": so_earned,
                "sideout_pct": safe_pct(so_earned, rec_faced),
                "max_service_run": pa["max_service_run"],
                "runs_3_plus": pa["runs_3_plus"],
                "zero_point_turns": pa["zero_point_turns"],
            }
        )

    player_sanctions = [
        {
            "set_number": sc.set_number,
            "type": sc.sanction_type.value,
            "team_score": sc.team_score,
            "opponent_score": sc.opponent_score,
        }
        for sc in match.sanctions
        if sc.side == mp.side
        and (sc.person_id == person_id or (mp.jersey is not None and sc.player_jersey == str(mp.jersey)))
    ]

    pro_row_pm = session.scalar(select(MatchProDataModel).where(MatchProDataModel.match_id == match_id))
    pm_pro_stats: dict[str, Any] | None = None
    if pro_row_pm is not None:
        participants_norm_pm = [
            (
                item.person_id,
                item.side,
                str(item.jersey) if item.jersey is not None else None,
                str(item.person.normalized_name or "") if item.person else "",
            )
            for item in match.players
        ]
        _m_pro_pm, _t_pro_pm, p_pro_pm = _match_pro_player_metrics(pro_row_pm, participants_norm_pm)
        pm_pro_stats = p_pro_pm.get((mp.side, person_id))

    ffvb_links = match_ffvb_links(
        season_code=match.season.code,
        organizer_code=match.organizer.code_ffvb,
        match_code=match.code,
        has_fdme=match.has_fdme,
        pool_code=match.pool.code,
        division_code=match.pool.division_code,
        tour=match.pool.tour,
        home_club_code=home_club.code_ffvb if home_club else None,
        home_club_name=home_club.name if home_club else None,
        away_club_code=away_club.code_ffvb if away_club else None,
        away_club_name=away_club.name if away_club else None,
        dataproject_url=pro_row_pm.dataproject_url if pro_row_pm else None,
        scoresheet_pdf_url=pro_row_pm.scoresheet_pdf_url if pro_row_pm else None,
        datavolley_pdf_url=pro_row_pm.datavolley_pdf_url if pro_row_pm else None,
    )

    return {
        "match": {
            "id": match.id,
            "code": match.code,
            "season": match.season.code,
            "date": match.scheduled_date.isoformat() if match.scheduled_date else None,
            "time": match.scheduled_time.strftime("%H:%M") if match.scheduled_time else None,
            "duration_minutes": match.duration_minutes,
            "pool_id": match.pool.id,
            "pool_code": match.pool.code,
            "pool_name": match.pool.name,
            "division": match.pool.division.value,
            "level_meta": get_level_meta(match.pool.division).to_dict(),
            "home_team_id": match.home_team_id,
            "home_name": match.home_team.name if match.home_team else "Domicile",
            "home_logo_url": club_public_logo_url(home_club) if home_club else None,
            "home_colors": parse_club_colors(home_club.colors) if home_club else [],
            "away_team_id": match.away_team_id,
            "away_name": match.away_team.name if match.away_team else "Extérieur",
            "away_logo_url": club_public_logo_url(away_club) if away_club else None,
            "away_colors": parse_club_colors(away_club.colors) if away_club else [],
            "home_sets": analysis.home_sets,
            "away_sets": analysis.away_sets,
            "set_scores": [f"{s.home_score}-{s.away_score}" for s in analysis.sets],
            "has_fdme": match.has_fdme,
            "has_flow_data": analysis.has_flow_data,
            "has_lineup_data": analysis.has_lineup_data,
            "spectators": pro_row_pm.spectators if pro_row_pm else None,
            "mvp_name": pro_row_pm.mvp_name if pro_row_pm else None,
            "mvp_person_id": pro_row_pm.mvp_person_id if pro_row_pm else None,
            "venue_name": match.venue.name if match.venue else None,
            "venue_city": match.venue.city if match.venue else None,
        },
        "ffvb_links": ffvb_links,
        "player": {
            "person_id": person_id,
            "full_name": mp.person.full_name,
            "licence": mp.person.licence,
            "side": mp.side.value,
            "team_season_id": mp.team_season_id,
            "team_name": my_team.name if my_team else None,
            "club_id": my_club.id if my_club else None,
            "club_name": my_club.name if my_club else None,
            "club_logo_url": club_public_logo_url(my_club) if my_club else None,
            "club_colors": parse_club_colors(my_club.colors) if my_club else [],
            "opponent_name": opp_team.name if opp_team else None,
            "opponent_logo_url": club_public_logo_url(opp_club) if opp_club else None,
            "jersey": mp.jersey,
            "is_captain": mp.is_captain,
            "is_libero": mp.is_libero,
            "estimated_role": (
                mr_row.estimated_role.value if mr_row else (career_est.primary_role.value if career_est else None)
            ),
            "secondary_role": (
                mr_row.secondary_role.value
                if (mr_row and mr_row.secondary_role)
                else (career_est.secondary_role.value if (career_est and career_est.secondary_role) else None)
            ),
            "role_confidence": mr_row.confidence if mr_row else (career_est.confidence if career_est else None),
            "role_evidence": mr_row.evidence_source if mr_row else ("career_fallback" if career_est else None),
            "role_scores": (
                dict(mr_row.role_scores or {}) if mr_row else (dict(career_est.role_scores or {}) if career_est else {})
            ),
            "role_evidence_details": (
                dict(mr_row.evidence_details or {}) if (mr_row and mr_row.evidence_details) else {}
            ),
        },
        "stats": {
            "sets_started": player_stats.sets_started,
            "sets_subbed_in": player_stats.sets_subbed_in,
            "sets_played": player_stats.sets_played,
            "service_turns": player_stats.service_turns,
            "points_won_serving": player_stats.points_won_serving,
            "sanctions_count": player_stats.sanctions_count,
            **player_stats.to_metrics_dict(),
            "pro": pm_pro_stats,
        },
        "set_presence": set_presence,
        "service_turns": service_turns_detail,
        "position_stats": position_stats,
        "substitutions": subs_involving_player,
        "sanctions": player_sanctions,
        "has_sufficient_data": bool(
            match.has_fdme or player_stats.sets_played > 0 or bool(service_turns_detail) or bool(set_presence)
        ),
    }


def get_pool_detail(
    session: Session,
    pool_id: int,
    *,
    journee: int | None = None,
    team_season_id: int | None = None,
) -> dict[str, Any] | None:
    """Return pool standings, benchmarks, top servers, club map markers, and filtered fixtures."""
    pool = session.scalar(
        select(PoolModel)
        .where(PoolModel.id == pool_id)
        .options(selectinload(PoolModel.season), selectinload(PoolModel.competition), selectinload(PoolModel.organizer))
    )
    if pool is None:
        return None
    pstats = session.scalar(select(PoolStatisticsModel).where(PoolStatisticsModel.pool_id == pool_id))

    standings_raw = list(
        session.execute(
            select(TeamSeasonModel, TeamSeasonStatisticsModel, ClubModel)
            .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .options(selectinload(TeamSeasonModel.club).selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD))
            .where(TeamSeasonModel.pool_id == pool_id)
        ).all()
    )
    standings_raw.sort(
        key=lambda pair: (
            -(int((pair[1].metrics or {}).get("ranking_points", pair[1].wins * 3)) if pair[1] else 0),
            -(pair[1].wins if pair[1] else 0),
            -((pair[1].sets_won - pair[1].sets_lost) if pair[1] else 0),
            -((pair[1].points_for - pair[1].points_against) if pair[1] else 0),
            pair[0].name,
        )
    )

    standings: list[dict[str, Any]] = []
    club_markers: list[dict[str, Any]] = []
    seen_clubs: set[int] = set()
    for idx, (ts, st, club) in enumerate(standings_raw, start=1):
        m = as_dict(st.metrics) if st else {}
        standings.append(
            {
                "rank": idx,
                "team_season_id": ts.id,
                "team_name": ts.name,
                "club_id": club.id if club else None,
                "club_name": club.name if club else None,
                "club_logo_url": club_public_logo_url(club) if club else None,
                "club_colors": parse_club_colors(club.colors) if club else [],
                "ranking_points": m.get("ranking_points", 0),
                "matches_played": st.matches_played if st else 0,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
                "forfeits": st.forfeits if st else 0,
                "sets_won": st.sets_won if st else 0,
                "sets_lost": st.sets_lost if st else 0,
                "points_for": st.points_for if st else 0,
                "points_against": st.points_against if st else 0,
                "win_pct": m.get("win_pct"),
                "break_point_pct": m.get("break_point_pct"),
                "immediate_sideout_pct": m.get("immediate_sideout_pct"),
                "home_wins": m.get("home_wins", 0),
                "home_losses": m.get("home_losses", 0),
                "away_wins": m.get("away_wins", 0),
                "away_losses": m.get("away_losses", 0),
                "form": [],
            }
        )
        club_opt = cast(ClubModel | None, club)
        if club_opt is not None and club_opt.id not in seen_clubs:
            seen_clubs.add(club_opt.id)
            geo_c = _club_geo_payload(club_opt)
            if geo_c is not None:
                club_markers.append(
                    {
                        "club_id": club_opt.id,
                        "team_season_id": ts.id,
                        "rank": idx,
                        "name": club_opt.name,
                        "city": geo_c["city"],
                        "department": geo_c["department"],
                        "colors": geo_c["colors"],
                        "logo_url": geo_c["logo_url"],
                        "team_name": ts.name,
                        "ranking_points": m.get("ranking_points", 0),
                        "wins": st.wins if st else 0,
                        "losses": st.losses if st else 0,
                        "win_pct": m.get("win_pct"),
                        "latitude": geo_c["latitude"],
                        "longitude": geo_c["longitude"],
                        "precision": geo_c["precision"],
                    }
                )

    top_servers = list(
        session.execute(
            select(PlayerSeasonStatisticsModel, PersonModel.full_name, TeamSeasonModel.name)
            .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
            .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .where(TeamSeasonModel.pool_id == pool_id)
            .order_by(desc(PlayerSeasonStatisticsModel.points_won_serving))
            .limit(20)
        ).all()
    )

    m_stmt = (
        select(MatchModel)
        .where(MatchModel.pool_id == pool_id)
        .options(
            selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
            selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
            selectinload(MatchModel.sets),
            selectinload(MatchModel.venue).options(SAFE_VENUE_LOAD),
        )
        .order_by(MatchModel.journee, MatchModel.scheduled_date, MatchModel.id)
    )
    all_pool_matches = list(session.scalars(m_stmt).all())
    available_journees = sorted({m.journee for m in all_pool_matches if m.journee is not None})

    # Compute recent form (last 5 played matches) per team
    team_form: dict[int, list[str]] = defaultdict(list)
    for m in sorted(
        all_pool_matches,
        key=lambda x: (x.scheduled_date.isoformat() if x.scheduled_date else "", x.journee or 0, x.id),
    ):
        if m.status == MatchStatus.PLAYED and m.winner_team_id is not None:
            if m.home_team_id:
                team_form[m.home_team_id].append("V" if m.winner_team_id == m.home_team_id else "D")
            if m.away_team_id:
                team_form[m.away_team_id].append("V" if m.winner_team_id == m.away_team_id else "D")
    for s_row in standings:
        s_row["form"] = team_form.get(int(s_row["team_season_id"]), [])[-5:]

    standings_evolution, format_analysis = _build_pool_evolution_and_format(
        standings, all_pool_matches, pool.division, pool.name
    )

    matches_out: list[dict[str, Any]] = []
    for m in all_pool_matches:
        if journee is not None and m.journee != journee:
            continue
        if team_season_id is not None and m.home_team_id != team_season_id and m.away_team_id != team_season_id:
            continue
        h_club = m.home_team.club if m.home_team else None
        a_club = m.away_team.club if m.away_team else None
        matches_out.append(
            {
                "id": m.id,
                "code": m.code,
                "journee": m.journee,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "status": m.status.value,
                "home_team_id": m.home_team_id,
                "home_name": m.home_team.name if m.home_team else "Domicile",
                "home_logo_url": club_public_logo_url(h_club) if h_club else None,
                "home_colors": parse_club_colors(h_club.colors) if h_club else [],
                "away_team_id": m.away_team_id,
                "away_name": m.away_team.name if m.away_team else "Extérieur",
                "away_logo_url": club_public_logo_url(a_club) if a_club else None,
                "away_colors": parse_club_colors(a_club.colors) if a_club else [],
                "winner_team_id": m.winner_team_id,
                "home_sets": m.home_sets,
                "away_sets": m.away_sets,
                "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
                "has_fdme": m.has_fdme,
            }
        )

    # Sibling pools in same competition (or same tournament series)
    org_code = pool.organizer.code_ffvb if pool.organizer else None
    series_key, series_title = extract_competition_series(
        pool.competition.name,
        org_code,
        pool.season.code,
        divisions=[pool.division.value],
        pool_codes=[pool.code],
    )
    if series_key and series_title:
        prefixes = acjeunes_prefixes_for_series_title(series_title) if org_code == "ACJEUNES" else ()
        sib_stmt = (
            select(PoolModel, PoolStatisticsModel)
            .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
            .outerjoin(PoolStatisticsModel, PoolStatisticsModel.pool_id == PoolModel.id)
            .where(
                PoolModel.season_id == pool.season_id,
                PoolModel.organizer_id == pool.organizer_id,
            )
            .order_by(PoolModel.code)
        )
        if prefixes:
            sib_stmt = sib_stmt.where(or_(*[PoolModel.code.like(f"{pref}%") for pref in prefixes]))
        else:
            sib_stmt = sib_stmt.where(CompetitionModel.name.ilike(f"%{series_title}%"))
    else:
        sib_stmt = (
            select(PoolModel, PoolStatisticsModel)
            .outerjoin(PoolStatisticsModel, PoolStatisticsModel.pool_id == PoolModel.id)
            .where(PoolModel.competition_id == pool.competition_id)
            .order_by(PoolModel.division, PoolModel.code)
        )
    sibling_pools = [
        {
            "id": sp.id,
            "code": sp.code,
            "name": sp.name,
            "division": sp.division.value,
            "gender": sp.gender.value,
            "category": sp.category.value,
            "teams_count": sps.teams_count if sps else 0,
            "matches_played": sps.matches_played if sps else 0,
            "matches_total": sps.matches_total if sps else 0,
            "is_current": sp.id == pool.id,
        }
        for sp, sps in session.execute(sib_stmt).all()
    ]

    is_provisional = not _is_season_finished(pool.season) and bool(
        pstats and pstats.matches_total > 0 and pstats.matches_played < pstats.matches_total
    )
    pm = as_dict(pstats.metrics) if pstats else {}
    s_win, p_set, tb_pts, match_format_label = _resolve_pool_match_format(pool, org_code)
    tour_breakdown = (
        build_multi_tour_pool_breakdown(pool, all_pool_matches) if _is_cdf_jeunes_pool(pool, org_code) else None
    )
    single_match_payload = (
        _build_single_match_payload(all_pool_matches[0])
        if format_analysis.get("type") == "single_match" and all_pool_matches
        else None
    )
    two_legged_payload = (
        _build_two_legged_payload(all_pool_matches)
        if format_analysis.get("type") == "two_legged" and len(all_pool_matches) >= 2
        else None
    )
    return {
        "pool": {
            "id": pool.id,
            "code": pool.code,
            "name": pool.name,
            "season": pool.season.code,
            "competition_id": pool.competition.id,
            "competition_name": pool.competition.name,
            "series_title": series_title,
            "organizer_id": pool.organizer.id,
            "organizer_name": pool.organizer.name,
            "organizer_code": pool.organizer.code_ffvb,
            "division": pool.division.value,
            "level_meta": get_level_meta(pool.division).to_dict(),
            "category": pool.category.value,
            "gender": pool.gender.value,
            "echelon": pool.echelon.value,
            "play_format": pool.play_format.value,
            "sets_to_win": s_win,
            "points_per_set": p_set,
            "tiebreak_points": tb_pts,
            "match_format_label": match_format_label,
            "is_provisional": is_provisional,
            "ffvb_links": build_ffvb_links_list(
                [
                    (
                        "pool",
                        ffvb_pool_url(
                            pool.season.code,
                            pool.organizer.code_ffvb,
                            pool.code,
                            division_code=pool.division_code,
                            tour=pool.tour,
                        ),
                        f"Poule {pool.code} sur FFVB",
                    ),
                ]
            ),
        },
        "stats": (
            {
                "teams_count": pstats.teams_count,
                "matches_total": pstats.matches_total,
                "matches_played": pstats.matches_played,
                "fdme_count": pstats.fdme_count,
                "tiebreak_matches": pstats.tiebreak_matches,
                "forfeits_count": pstats.forfeits_count,
                "avg_duration_minutes": pstats.avg_duration_minutes,
                "total_points": pstats.total_points,
                **pm,
            }
            if pstats
            else None
        ),
        "standings": standings,
        "standings_evolution": standings_evolution,
        "format_analysis": format_analysis,
        "single_match": single_match_payload,
        "two_legged": two_legged_payload,
        "tour_breakdown": tour_breakdown,
        "sibling_pools": sibling_pools,
        "top_servers": [
            {
                "person_id": pss.person_id,
                "full_name": fname,
                "team_name": tname,
                "team_season_id": pss.team_season_id,
                "matches_played": pss.matches_played,
                "sets_played": pss.sets_played,
                "service_turns": pss.service_turns,
                "serves_attempted": as_dict(pss.metrics).get("serves_attempted", 0),
                "points_won_serving": pss.points_won_serving,
                "break_point_pct": as_dict(pss.metrics).get("break_point_pct"),
                "max_service_run": as_dict(pss.metrics).get("max_service_run", 0),
            }
            for pss, fname, tname in top_servers
        ],
        "club_markers": club_markers,
        "matches": matches_out,
        "available_journees": available_journees,
    }


def get_competition_detail(session: Session, competition_id: int) -> dict[str, Any] | None:
    """Return competition-level overview, unified pools (including tournament series), and standings previews."""
    comp = session.scalar(
        select(CompetitionModel)
        .where(CompetitionModel.id == competition_id)
        .options(selectinload(CompetitionModel.season), selectinload(CompetitionModel.organizer))
    )
    if comp is None:
        return None
    cstats = session.scalar(
        select(CompetitionStatisticsModel).where(CompetitionStatisticsModel.competition_id == competition_id)
    )
    own_pools_rows = list(
        session.execute(
            select(PoolModel, PoolStatisticsModel)
            .outerjoin(PoolStatisticsModel, PoolStatisticsModel.pool_id == PoolModel.id)
            .where(PoolModel.competition_id == competition_id)
            .order_by(PoolModel.division, PoolModel.code)
        ).all()
    )
    own_divs = [p.division.value for p, _ in own_pools_rows]
    own_codes = [p.code for p, _ in own_pools_rows]
    org_code = comp.organizer.code_ffvb if comp.organizer else ""
    series_key, series_title = extract_competition_series(
        comp.name,
        org_code,
        comp.season.code,
        divisions=own_divs,
        pool_codes=own_codes,
    )

    pools_rows = own_pools_rows
    if series_key and series_title:
        prefixes = acjeunes_prefixes_for_series_title(series_title) if org_code == "ACJEUNES" else ()
        series_stmt = (
            select(PoolModel, PoolStatisticsModel)
            .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
            .outerjoin(PoolStatisticsModel, PoolStatisticsModel.pool_id == PoolModel.id)
            .where(
                PoolModel.season_id == comp.season_id,
                PoolModel.organizer_id == comp.organizer_id,
            )
            .order_by(PoolModel.code)
        )
        if prefixes:
            series_stmt = series_stmt.where(or_(*[PoolModel.code.like(f"{pref}%") for pref in prefixes]))
        else:
            series_stmt = series_stmt.where(CompetitionModel.name.ilike(f"%{series_title}%"))
        series_rows = list(session.execute(series_stmt).all())
        if len(series_rows) > len(own_pools_rows):
            pools_rows = series_rows

    pool_ids = [p.id for p, _ in pools_rows]
    standings_by_pool: dict[int, list[dict[str, Any]]] = defaultdict(list)
    if pool_ids and len(pool_ids) <= 80:
        ts_rows = list(
            session.execute(
                select(TeamSeasonModel, TeamSeasonStatisticsModel, ClubModel)
                .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
                .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
                .where(TeamSeasonModel.pool_id.in_(pool_ids))
            ).all()
        )
        by_p: dict[int, list[tuple[TeamSeasonModel, TeamSeasonStatisticsModel | None, ClubModel | None]]] = defaultdict(
            list
        )
        for ts, st, club in ts_rows:
            by_p[ts.pool_id].append((ts, st, club))
        for pid, items in by_p.items():
            items.sort(
                key=lambda pair: (
                    -(int((pair[1].metrics or {}).get("ranking_points", pair[1].wins * 3)) if pair[1] else 0),
                    -(pair[1].wins if pair[1] else 0),
                    -((pair[1].sets_won - pair[1].sets_lost) if pair[1] else 0),
                    -((pair[1].points_for - pair[1].points_against) if pair[1] else 0),
                    pair[0].name,
                )
            )
            for idx, (ts, st, club) in enumerate(items, start=1):
                m = as_dict(st.metrics) if st else {}
                standings_by_pool[pid].append(
                    {
                        "rank": idx,
                        "team_season_id": ts.id,
                        "team_name": ts.name,
                        "club_id": club.id if club else None,
                        "club_logo_url": club_public_logo_url(club) if club else None,
                        "club_colors": parse_club_colors(club.colors) if club else [],
                        "ranking_points": m.get("ranking_points", 0),
                        "matches_played": st.matches_played if st else 0,
                        "wins": st.wins if st else 0,
                        "losses": st.losses if st else 0,
                        "sets_won": st.sets_won if st else 0,
                        "sets_lost": st.sets_lost if st else 0,
                    }
                )

    pools_out: list[dict[str, Any]] = []
    agg_teams = 0
    agg_played = 0
    agg_total = 0
    agg_fdme = 0
    agg_tb = 0
    for p, ps in pools_rows:
        pm = as_dict(ps.metrics) if ps else {}
        t_cnt = ps.teams_count if ps else 0
        m_pl = ps.matches_played if ps else 0
        m_tot = ps.matches_total if ps else 0
        agg_teams += t_cnt
        agg_played += m_pl
        agg_total += m_tot
        agg_fdme += ps.fdme_count if ps else 0
        agg_tb += ps.tiebreak_matches if ps else 0
        s_win, p_set, tb_pts, fmt_label = _resolve_pool_match_format(p, org_code)
        comp_finished = _is_season_finished(comp.season)
        pools_out.append(
            {
                "id": p.id,
                "code": p.code,
                "name": p.name,
                "division": p.division.value,
                "level_meta": get_level_meta(p.division).to_dict(),
                "category": p.category.value,
                "gender": p.gender.value,
                "play_format": p.play_format.value,
                "sets_to_win": s_win,
                "points_per_set": p_set,
                "tiebreak_points": tb_pts,
                "match_format_label": fmt_label,
                "teams_count": t_cnt,
                "matches_played": m_pl,
                "matches_total": m_tot,
                "is_provisional": (not comp_finished) and bool(m_tot > 0 and m_pl < m_tot),
                "tiebreak_pct": pm.get("tiebreak_pct"),
                "avg_break_point_pct": pm.get("avg_break_point_pct"),
                "avg_immediate_sideout_pct": pm.get("avg_immediate_sideout_pct"),
                "home_win_pct": pm.get("home_win_pct"),
                "top_standings": standings_by_pool.get(p.id, [])[:4],
                "standings": standings_by_pool.get(p.id, []),
            }
        )

    all_divs: list[str] = list({str(p["division"]) for p in pools_out})
    prestige = competition_prestige_key(comp.name, all_divs, comp.echelon, comp.organizer.code_ffvb)
    primary_meta = get_level_meta(all_divs[0]) if all_divs else get_level_meta(None)

    # Structured CDF Jeunes / Challenge / Volleyades tournament view
    is_cdf_series = bool(
        series_key and series_title and pools_rows and any(_is_cdf_jeunes_pool(p, org_code) for p, _ in pools_rows)
    )
    cdf_tournament: dict[str, Any] | None = None
    if is_cdf_series and series_title:
        cdf_tournament = build_cdf_tournament_view(
            session,
            season_id=comp.season_id,
            season_code=comp.season.code,
            organizer_id=comp.organizer_id,
            organizer_code=org_code,
            series_title=series_title,
        )

    # Single-match competition hero payload (e.g. Supercoupe)
    single_match_payload: dict[str, Any] | None = None
    if len(pools_rows) == 1 and (
        pools_rows[0][0].division == Division.SUPERCOUPE
        or (agg_total <= 1 and len(standings_by_pool.get(pools_rows[0][0].id, [])) == 2)
    ):
        sm_obj = session.scalar(
            select(MatchModel)
            .where(MatchModel.pool_id == pools_rows[0][0].id)
            .options(
                selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
                selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
                selectinload(MatchModel.sets),
                selectinload(MatchModel.venue).options(SAFE_VENUE_LOAD),
            )
            .order_by(MatchModel.id)
        )
        if sm_obj is not None:
            single_match_payload = _build_single_match_payload(sm_obj)

    stats_payload: dict[str, Any] | None = None
    if len(pools_rows) > len(own_pools_rows) or cdf_tournament is not None:
        unique_teams = cdf_tournament["teams_count"] if cdf_tournament else agg_teams
        stats_payload = {
            "pools_count": len(pools_out),
            "teams_count": unique_teams,
            "clubs_count": unique_teams if cdf_tournament else (cstats.clubs_count if cstats else None),
            "matches_total": agg_total,
            "matches_played": agg_played,
            "fdme_count": agg_fdme,
            "tiebreak_matches": agg_tb,
            "unique_players": cstats.unique_players if cstats else None,
        }
    elif cstats is not None:
        stats_payload = {
            "pools_count": cstats.pools_count,
            "teams_count": cstats.teams_count,
            "clubs_count": cstats.clubs_count,
            "matches_total": cstats.matches_total,
            "matches_played": cstats.matches_played,
            "fdme_count": cstats.fdme_count,
            "tiebreak_matches": cstats.tiebreak_matches,
            "unique_players": cstats.unique_players,
            **as_dict(cstats.metrics),
        }

    return {
        "competition": {
            "id": comp.id,
            "name": series_title or comp.name,
            "raw_name": comp.name,
            "series_title": series_title,
            "season": comp.season.code,
            "organizer_id": comp.organizer.id,
            "organizer_name": comp.organizer.name,
            "organizer_code": comp.organizer.code_ffvb,
            "echelon": comp.echelon.value,
            "divisions": all_divs,
            "level_meta": primary_meta.to_dict(),
            "prestige_rank": prestige[0],
            "match_format_label": pools_out[0]["match_format_label"] if pools_out else None,
            "ffvb_links": build_ffvb_links_list(
                [
                    (
                        "competition",
                        ffvb_competition_url(comp.organizer.code_ffvb, comp.season.code),
                        f"Compétitions {comp.organizer.code_ffvb} FFVB",
                    ),
                ]
            ),
        },
        "stats": stats_payload,
        "cdf_tournament": cdf_tournament,
        "single_match": single_match_payload,
        "pools": pools_out,
    }


def get_coach_detail(session: Session, person_id: int, *, season: str | None = None) -> dict[str, Any] | None:
    """Return full coach/staff profile with seasonal evolution, tactical metrics, seniority, levels, and matches."""
    person = session.scalar(select(PersonModel).where(PersonModel.id == person_id))
    if person is None:
        return None
    career = session.scalar(select(CoachCareerStatisticsModel).where(CoachCareerStatisticsModel.person_id == person_id))
    roles = _person_roles_summary(session, person_id)

    stmt = (
        select(CoachSeasonStatisticsModel, SeasonModel, TeamSeasonModel, PoolModel, ClubModel)
        .join(SeasonModel, CoachSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, CoachSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .where(CoachSeasonStatisticsModel.person_id == person_id)
        .order_by(desc(SeasonModel.start_year), PoolModel.code)
    )
    all_rows = list(session.execute(stmt).all())
    rows = [r for r in all_rows if not season or r[1].code == season]

    clubs_map: dict[int, dict[str, Any]] = {}
    career_season_divs: list[tuple[str, int, Division]] = []
    career_season_pairs: list[tuple[str, int]] = []
    organizer_ids: set[int] = set()
    latest_year = -1
    latest_club_id: int | None = None
    available_seasons: set[str] = set()

    for css, sea, _ts, pool, club in all_rows:
        available_seasons.add(sea.code)
        career_season_pairs.append((sea.code, sea.start_year))
        career_season_divs.append((sea.code, sea.start_year, pool.division))
        organizer_ids.add(pool.organizer_id)
        if sea.start_year > latest_year and club is not None:
            latest_year = sea.start_year
            latest_club_id = club.id
        if club is not None:
            c_entry = clubs_map.setdefault(
                club.id,
                {
                    "id": club.id,
                    "name": club.name,
                    "code_ffvb": club.code_ffvb,
                    "colors": parse_club_colors(club.colors),
                    "logo_url": club_public_logo_url(club),
                    "seasons": [],
                    "matches_coached": 0,
                    "latest_year": -1,
                    "is_current": False,
                },
            )
            if sea.code not in c_entry["seasons"]:
                c_entry["seasons"].append(sea.code)
            c_entry["matches_coached"] += css.matches_coached
            c_entry["latest_year"] = max(c_entry["latest_year"], sea.start_year)

    m_stmt = (
        select(MatchCoachModel, MatchModel, SeasonModel.code, PoolModel)
        .join(MatchModel, MatchCoachModel.match_id == MatchModel.id)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(MatchCoachModel.person_id == person_id)
        .options(
            selectinload(MatchModel.organizer),
            selectinload(MatchModel.home_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.away_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.venue)
            .options(SAFE_VENUE_LOAD)
            .selectinload(VenueModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.sets),
        )
        .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
        .limit(120)
    )
    if season:
        m_stmt = m_stmt.where(SeasonModel.code == season)
    matches: list[dict[str, Any]] = []
    chart_divs: list[Division] = []
    match_dates: list[date] = []
    for mc, m, scode, pool in session.execute(m_stmt).all():
        won = (m.winner_team_id == mc.team_season_id) if m.winner_team_id is not None else None
        is_home = m.home_team_id == mc.team_season_id
        if m.scheduled_date is not None:
            match_dates.append(m.scheduled_date)
        if pool.division != Division.UNKNOWN:
            chart_divs.append(pool.division)
        lvl_meta = get_level_meta(pool.division)
        m_lat, m_lng, m_prec, m_city, m_venue_name = _match_venue_geo(m)
        h_club = m.home_team.club if m.home_team else None
        a_club = m.away_team.club if m.away_team else None
        matches.append(
            {
                "match_id": m.id,
                "code": m.code,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "season": scode,
                "pool_id": pool.id,
                "pool_code": pool.code,
                "division": pool.division.value,
                "level_rank": lvl_meta.rank,
                "level_label": lvl_meta.label,
                "level_short": lvl_meta.short,
                "level_tier": lvl_meta.tier,
                "level_color": lvl_meta.color,
                "role": mc.role.value,
                "is_home": is_home,
                "home_name": m.home_team.name if m.home_team else "Domicile",
                "home_logo_url": club_public_logo_url(h_club) if h_club else None,
                "away_name": m.away_team.name if m.away_team else "Extérieur",
                "away_logo_url": club_public_logo_url(a_club) if a_club else None,
                "score": f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else None,
                "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
                "won": won,
                "ffvb_fdme_url": (
                    ffvb_fdme_url(scode, m.organizer.code_ffvb if m.organizer else None, m.code) if m.has_fdme else None
                ),
                "venue_id": m.venue.id if m.venue else None,
                "venue_name": m_venue_name,
                "venue_city": m_city,
                "latitude": m_lat,
                "longitude": m_lng,
                "coord_precision": m_prec,
            }
        )

    clubs_list = list(clubs_map.values())
    for c_item in clubs_list:
        c_item["is_current"] = c_item["id"] == latest_club_id
        c_item["seasons"] = sorted(c_item["seasons"], reverse=True)
    clubs_list.sort(key=lambda c: (not c["is_current"], -c["latest_year"], -c["matches_coached"], c["name"]))

    seniority_payload = _compute_seniority(match_dates, career_season_pairs)
    league_divs = _league_divisions_for_organizers(session, organizer_ids)
    level_summary = _build_level_summary(career_season_divs, chart_divs, league_divs=league_divs, active_season=season)

    return {
        "person": {
            "id": person.id,
            "full_name": person.full_name,
            "licence": person.licence,
            **roles,
        },
        "seniority": seniority_payload,
        "level_summary": level_summary,
        "clubs": clubs_list,
        "career": (
            {
                "seasons_played": career.seasons_played,
                "teams_count": career.teams_count,
                "clubs_count": career.clubs_count,
                "matches_coached": career.matches_coached,
                "wins": career.wins,
                "losses": career.losses,
                "sets_won": career.sets_won,
                "sets_lost": career.sets_lost,
                "tiebreaks_played": career.tiebreaks_played,
                "tiebreaks_won": career.tiebreaks_won,
                "timeouts_called": career.timeouts_called,
                "timeouts_effective": career.timeouts_effective,
                "substitutions_made": career.substitutions_made,
                "sanctions_count": career.sanctions_count,
                **as_dict(career.metrics),
            }
            if career
            else None
        ),
        "seasons": [
            {
                "season": sea.code,
                "team_season_id": ts.id,
                "team_name": ts.name,
                "club_id": club.id if club else None,
                "club_name": club.name if club else None,
                "club_logo_url": club_public_logo_url(club) if club else None,
                "pool_id": pool.id,
                "pool_code": pool.code,
                "division": pool.division.value,
                "level_meta": get_level_meta(pool.division).to_dict(),
                "matches_coached": css.matches_coached,
                "wins": css.wins,
                "losses": css.losses,
                "sets_won": css.sets_won,
                "sets_lost": css.sets_lost,
                "tiebreaks_played": css.tiebreaks_played,
                "tiebreaks_won": css.tiebreaks_won,
                "timeouts_called": css.timeouts_called,
                "timeouts_effective": css.timeouts_effective,
                "substitutions_made": css.substitutions_made,
                **as_dict(css.metrics),
            }
            for css, sea, ts, pool, club in rows
        ],
        "matches": matches,
        "filters": {
            "available_seasons": sorted(available_seasons, reverse=True),
            "active_season": season,
        },
    }


def get_referee_detail(session: Session, person_id: int, *, season: str | None = None) -> dict[str, Any] | None:
    """Return full referee profile with seasonal activity, seniority, levels, and officiated matches."""
    person = session.scalar(select(PersonModel).where(PersonModel.id == person_id))
    if person is None:
        return None
    career = session.scalar(
        select(RefereeCareerStatisticsModel).where(RefereeCareerStatisticsModel.person_id == person_id)
    )
    roles = _person_roles_summary(session, person_id)

    stmt = (
        select(RefereeSeasonStatisticsModel, SeasonModel)
        .join(SeasonModel, RefereeSeasonStatisticsModel.season_id == SeasonModel.id)
        .where(RefereeSeasonStatisticsModel.person_id == person_id)
        .order_by(desc(SeasonModel.start_year))
    )
    all_rows = list(session.execute(stmt).all())
    available_seasons = sorted({sea.code for _rss, sea in all_rows}, reverse=True)
    career_season_pairs = [(sea.code, sea.start_year) for _rss, sea in all_rows]
    rows = [r for r in all_rows if not season or r[1].code == season]

    m_stmt = (
        select(MatchRefereeModel, MatchModel, SeasonModel.code, SeasonModel.start_year, PoolModel)
        .join(MatchModel, MatchRefereeModel.match_id == MatchModel.id)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(MatchRefereeModel.person_id == person_id)
        .options(
            selectinload(MatchModel.organizer),
            selectinload(MatchModel.home_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.away_team)
            .selectinload(TeamSeasonModel.club)
            .selectinload(ClubModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.venue)
            .options(SAFE_VENUE_LOAD)
            .selectinload(VenueModel.address)
            .options(SAFE_ADDRESS_LOAD),
            selectinload(MatchModel.sets),
        )
        .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
        .limit(120)
    )
    if season:
        m_stmt = m_stmt.where(SeasonModel.code == season)

    matches: list[dict[str, Any]] = []
    match_dates: list[date] = []
    chart_divs: list[Division] = []
    career_season_divs: list[tuple[str, int, Division]] = []
    organizer_ids: set[int] = set()
    for mr, m, scode, syear, pool in session.execute(m_stmt).all():
        if m.scheduled_date is not None:
            match_dates.append(m.scheduled_date)
        if pool.division != Division.UNKNOWN:
            chart_divs.append(pool.division)
            career_season_divs.append((scode, syear, pool.division))
        organizer_ids.add(pool.organizer_id)
        lvl_meta = get_level_meta(pool.division)
        m_lat, m_lng, m_prec, m_city, m_venue_name = _match_venue_geo(m)
        h_club = m.home_team.club if m.home_team else None
        a_club = m.away_team.club if m.away_team else None
        matches.append(
            {
                "match_id": m.id,
                "code": m.code,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "season": scode,
                "pool_id": pool.id,
                "pool_code": pool.code,
                "division": pool.division.value,
                "level_rank": lvl_meta.rank,
                "level_label": lvl_meta.label,
                "level_short": lvl_meta.short,
                "level_tier": lvl_meta.tier,
                "level_color": lvl_meta.color,
                "role": mr.role.value,
                "home_name": m.home_team.name if m.home_team else "Domicile",
                "home_logo_url": club_public_logo_url(h_club) if h_club else None,
                "away_name": m.away_team.name if m.away_team else "Extérieur",
                "away_logo_url": club_public_logo_url(a_club) if a_club else None,
                "score": f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else None,
                "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
                "ffvb_fdme_url": (
                    ffvb_fdme_url(scode, m.organizer.code_ffvb if m.organizer else None, m.code) if m.has_fdme else None
                ),
                "duration_minutes": m.duration_minutes,
                "venue_id": m.venue.id if m.venue else None,
                "venue_name": m_venue_name,
                "venue_city": m_city,
                "latitude": m_lat,
                "longitude": m_lng,
                "coord_precision": m_prec,
            }
        )

    seniority_payload = _compute_seniority(match_dates, career_season_pairs)
    league_divs = _league_divisions_for_organizers(session, organizer_ids)
    level_summary = _build_level_summary(career_season_divs, chart_divs, league_divs=league_divs, active_season=season)

    return {
        "person": {
            "id": person.id,
            "full_name": person.full_name,
            "licence": person.licence,
            "default_league_code": person.default_league_code,
            **roles,
        },
        "seniority": seniority_payload,
        "level_summary": level_summary,
        "career": (
            {
                "seasons_played": career.seasons_played,
                "matches_officiated": career.matches_officiated,
                "matches_first_ref": career.matches_first_ref,
                "matches_second_ref": career.matches_second_ref,
                "matches_scorer": career.matches_scorer,
                "five_set_matches": career.five_set_matches,
                "total_duration_minutes": career.total_duration_minutes,
                "sanctions_issued": career.sanctions_issued,
                **as_dict(career.metrics),
            }
            if career
            else None
        ),
        "seasons": [
            {
                "season": sea.code,
                "matches_officiated": rss.matches_officiated,
                "matches_first_ref": rss.matches_first_ref,
                "matches_second_ref": rss.matches_second_ref,
                "matches_scorer": rss.matches_scorer,
                "five_set_matches": rss.five_set_matches,
                "total_duration_minutes": rss.total_duration_minutes,
                "sanctions_issued": rss.sanctions_issued,
                **as_dict(rss.metrics),
            }
            for rss, sea in rows
        ],
        "matches": matches,
        "filters": {
            "available_seasons": available_seasons,
            "active_season": season,
        },
    }


def get_venue_detail(session: Session, venue_id: int, *, season: str | None = None) -> dict[str, Any] | None:
    """Return gymnasium/venue profile with map coords, resident teams, and match statistics."""
    venue = session.scalar(
        select(VenueModel)
        .where(VenueModel.id == venue_id)
        .options(SAFE_VENUE_LOAD, selectinload(VenueModel.address).options(SAFE_ADDRESS_LOAD))
    )
    if venue is None:
        return None
    dept = normalize_department_code(
        (venue.address.department if venue.address else None)
        or (venue.postal_code[:2] if venue.postal_code and len(venue.postal_code) >= 2 else None)
    )
    lat, lng, prec = resolve_coordinates(
        latitude=venue.latitude,
        longitude=venue.longitude,
        department=dept,
        city=venue.city,
        seed_key=f"venue:{venue.id}",
    )

    m_stmt = (
        select(MatchModel, SeasonModel.code, PoolModel)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(MatchModel.venue_id == venue_id)
        .options(
            selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
            selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
        )
        .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
    )
    if season:
        m_stmt = m_stmt.where(SeasonModel.code == season)
    rows = list(session.execute(m_stmt).all())

    played = 0
    home_wins = 0
    durations: list[int] = []
    matches_out: list[dict[str, Any]] = []
    for m, scode, pool in rows:
        if m.status == MatchStatus.PLAYED:
            played += 1
            if m.winner_team_id is not None and m.winner_team_id == m.home_team_id:
                home_wins += 1
            if m.duration_minutes:
                durations.append(m.duration_minutes)
        if len(matches_out) < 60:
            h_club = m.home_team.club if m.home_team else None
            a_club = m.away_team.club if m.away_team else None
            matches_out.append(
                {
                    "id": m.id,
                    "code": m.code,
                    "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "season": scode,
                    "pool_id": pool.id,
                    "pool_code": pool.code,
                    "division": pool.division.value,
                    "home_name": m.home_team.name if m.home_team else "Domicile",
                    "home_logo_url": club_public_logo_url(h_club) if h_club else None,
                    "away_name": m.away_team.name if m.away_team else "Extérieur",
                    "away_logo_url": club_public_logo_url(a_club) if a_club else None,
                    "home_sets": m.home_sets,
                    "away_sets": m.away_sets,
                    "status": m.status.value,
                    "duration_minutes": m.duration_minutes,
                }
            )

    resident_teams = list(
        session.execute(
            select(TeamSeasonModel, SeasonModel.code, ClubModel)
            .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .options(selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD))
            .where(or_(TeamSeasonModel.home_venue_id == venue_id, TeamSeasonModel.secondary_venue_id == venue_id))
            .order_by(desc(SeasonModel.start_year), TeamSeasonModel.name)
        ).all()
    )

    resident_clubs_map: dict[int, dict[str, Any]] = {}
    resident_teams_out: list[dict[str, Any]] = []
    for ts, scode, r_club_raw in resident_teams:
        r_club = cast(ClubModel | None, r_club_raw)
        resident_teams_out.append(
            {
                "team_season_id": ts.id,
                "team_name": ts.name,
                "season": scode,
                "club_id": r_club.id if r_club else None,
                "club_name": r_club.name if r_club else None,
                "club_logo_url": club_public_logo_url(r_club) if r_club else None,
            }
        )
        if r_club is not None and r_club.id not in resident_clubs_map:
            rc_geo = _club_geo_payload(r_club)
            if rc_geo is not None:
                resident_clubs_map[r_club.id] = rc_geo

    return {
        "venue": {
            "id": venue.id,
            "name": venue.name,
            "city": venue.city,
            "postal_code": venue.postal_code,
            "department": dept,
            "surface": venue.surface,
            "capacity": venue.capacity,
            "transport": venue.transport,
            "phone": venue.phone,
            "latitude": lat,
            "longitude": lng,
            "precision": prec,
        },
        "stats": {
            "matches_total": len(rows),
            "matches_played": played,
            "home_win_pct": safe_pct(home_wins, played),
            "avg_duration_minutes": safe_div(sum(durations), len(durations), 1),
        },
        "resident_teams": resident_teams_out,
        "resident_clubs": list(resident_clubs_map.values()),
        "matches": matches_out,
    }


def get_entity_detail(session: Session, entity_id: int, *, season: str | None = None) -> dict[str, Any] | None:
    """Return governing entity (league/committee) overview, seasonal stats, competitions, and clubs."""
    ent = session.scalar(select(EntityModel).where(EntityModel.id == entity_id))
    if ent is None:
        return None
    overall = session.scalar(select(EntityStatisticsModel).where(EntityStatisticsModel.entity_id == entity_id))
    season_rows = list(
        session.execute(
            select(EntitySeasonStatisticsModel, SeasonModel)
            .join(SeasonModel, EntitySeasonStatisticsModel.season_id == SeasonModel.id)
            .where(EntitySeasonStatisticsModel.entity_id == entity_id)
            .order_by(SeasonModel.start_year)
        ).all()
    )
    comp_stmt = (
        select(CompetitionModel, CompetitionStatisticsModel, SeasonModel.code, SeasonModel.start_year)
        .join(SeasonModel, CompetitionModel.season_id == SeasonModel.id)
        .outerjoin(CompetitionStatisticsModel, CompetitionStatisticsModel.competition_id == CompetitionModel.id)
        .where(CompetitionModel.organizer_id == entity_id)
    )
    if season:
        comp_stmt = comp_stmt.where(SeasonModel.code == season)
    comp_rows = list(session.execute(comp_stmt).all())
    comp_ids = [c.id for c, _cs, _sc, _sy in comp_rows]
    comp_divs: dict[int, set[str]] = defaultdict(set)
    if comp_ids:
        for cid, div in session.execute(
            select(PoolModel.competition_id, PoolModel.division)
            .where(PoolModel.competition_id.in_(comp_ids))
            .distinct()
        ).all():
            comp_divs[cid].add(div.value)

    comps_with_sort = []
    for c, cs, scode, syear in comp_rows:
        divs = sorted(comp_divs.get(c.id, set()))
        pk = competition_prestige_key(c.name, divs, c.echelon, ent.code_ffvb)
        primary_meta = get_level_meta(divs[0]) if divs else get_level_meta(None)
        comps_with_sort.append(
            (
                (-syear, pk),
                {
                    "id": c.id,
                    "name": c.name,
                    "season": scode,
                    "echelon": c.echelon.value,
                    "divisions": divs,
                    "level_meta": primary_meta.to_dict(),
                    "pools_count": cs.pools_count if cs else 0,
                    "teams_count": cs.teams_count if cs else 0,
                    "matches_played": cs.matches_played if cs else 0,
                },
            )
        )
    comps_with_sort.sort(key=lambda pair: pair[0])
    comps = [item for _k, item in comps_with_sort]
    clubs = list(
        session.scalars(
            select(ClubModel)
            .options(selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD))
            .where(or_(ClubModel.league_id == entity_id, ClubModel.committee_id == entity_id))
            .order_by(ClubModel.name)
            .limit(300)
        ).all()
    )
    club_markers: list[dict[str, Any]] = []
    for c in clubs:
        cg = _club_geo_payload(c)
        if cg is not None:
            club_markers.append(cg)

    return {
        "entity": {
            "id": ent.id,
            "code_ffvb": ent.code_ffvb,
            "name": ent.name,
            "echelon": ent.echelon.value,
            "region": resolve_region(None, ent.code_ffvb),
            "president": ent.president,
            "website": ent.website,
            "email": ent.email,
            "phone": ent.phone,
            "ffvb_links": build_ffvb_links_list(
                [
                    (
                        "competition",
                        ffvb_competition_url(ent.code_ffvb, season or None),
                        f"Compétitions {ent.code_ffvb} sur FFVB",
                    ),
                ]
            ),
        },
        "overall": (
            {
                "seasons_count": overall.seasons_count,
                "competitions_count": overall.competitions_count,
                "pools_count": overall.pools_count,
                "clubs_count": overall.clubs_count,
                "teams_count": overall.teams_count,
                "matches_total": overall.matches_total,
                "matches_played": overall.matches_played,
                "fdme_count": overall.fdme_count,
                "unique_players": overall.unique_players,
                **as_dict(overall.metrics),
            }
            if overall
            else None
        ),
        "seasons": [
            {
                "season": sea.code,
                "competitions_count": es.competitions_count,
                "pools_count": es.pools_count,
                "clubs_count": es.clubs_count,
                "teams_count": es.teams_count,
                "matches_total": es.matches_total,
                "matches_played": es.matches_played,
                "fdme_count": es.fdme_count,
                "unique_players": es.unique_players,
                **as_dict(es.metrics),
            }
            for es, sea in season_rows
        ],
        "competitions": comps,
        "clubs": [
            {
                "id": c.id,
                "code_ffvb": c.code_ffvb,
                "name": c.name,
                "city": c.city,
                "department": normalize_department_code(c.department),
                "colors": parse_club_colors(c.colors),
                "logo_url": club_public_logo_url(c),
            }
            for c in clubs[:150]
        ],
        "club_markers": club_markers,
    }


_KEEP = (MatchSetModel, MatchStatisticsModel, TeamMatchStatisticsModel)
