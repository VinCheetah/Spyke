"""Showcase, notable records, interactive map, and French volleyball macro-analytics."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import ColumnElement, desc, func, or_, select
from sqlalchemy.orm import Session, aliased, load_only, selectinload

from spyke.domain.enums import Category, Division, Echelon, Gender, MatchStatus, Side
from spyke.domain.rules.categorisation import (
    HIGH_LEVEL_DIVISIONS,
    compute_estimated_max_age,
    infer_youth_max_age_cutoff,
)
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    ClubSeasonStatisticsModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CoachSeasonStatisticsModel,
    CompetitionModel,
    EntityModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchRefereeModel,
    MatchSetModel,
    MatchStatisticsModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    RefereeCareerStatisticsModel,
    RefereeSeasonStatisticsModel,
    SeasonModel,
    TeamMatchStatisticsModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    VenueModel,
)
from spyke.infrastructure.database.session import chunked
from spyke.web.common import SAFE_ADDRESS_LOAD, SAFE_VENUE_LOAD, as_dict, parse_enum_param, safe_div, safe_pct
from spyke.web.geo import (
    FRENCH_DEPARTMENTS,
    OVERSEAS_TERRITORIES,
    department_info,
    haversine_km,
    is_overseas_department,
    normalize_department_code,
    parse_club_colors,
    resolve_club_department,
    resolve_coordinates,
    resolve_region,
    resolve_venue_department,
)
from spyke.web.levels import get_level_meta


def _format_match_card(m: MatchModel, ms: MatchStatisticsModel | None, *, tag: str, highlight: str) -> dict[str, Any]:
    set_scores = [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)]
    return {
        "id": m.id,
        "code": m.code,
        "tag": tag,
        "highlight": highlight,
        "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
        "season": m.season.code if m.season else None,
        "pool_id": m.pool.id if m.pool else None,
        "pool_code": m.pool.code if m.pool else None,
        "division": m.pool.division.value if m.pool else None,
        "category": m.pool.category.value if m.pool else None,
        "gender": m.pool.gender.value if m.pool else None,
        "home_team_id": m.home_team_id,
        "home_name": m.home_team.name if m.home_team else "Domicile",
        "away_team_id": m.away_team_id,
        "away_name": m.away_team.name if m.away_team else "Extérieur",
        "home_sets": m.home_sets,
        "away_sets": m.away_sets,
        "set_scores": set_scores,
        "duration_minutes": m.duration_minutes,
        "lead_changes": ms.lead_changes if ms else 0,
        "ties_count": ms.ties_count if ms else 0,
        "max_service_run": ms.max_service_run if ms else 0,
        "total_rallies": ms.total_rallies if ms else 0,
    }


def _compute_pro_a_latest(session: Session) -> dict[str, Any]:
    """Return condensed latest-matchday results for Ligue A Masculine and Féminine (Pro A)."""
    from spyke.web.logos import club_public_logo_url

    divisions: dict[str, dict[str, Any] | None] = {"masculin": None, "feminin": None}
    for key, gender_enum in (("masculin", Gender.MASCULIN), ("feminin", Gender.FEMININ)):
        candidate_pools = session.execute(
            select(
                PoolModel.id,
                PoolModel.code,
                PoolModel.name,
                SeasonModel.code.label("season_code"),
                SeasonModel.start_year,
                func.max(MatchModel.scheduled_date).label("max_date"),
            )
            .join(SeasonModel, PoolModel.season_id == SeasonModel.id)
            .join(MatchModel, MatchModel.pool_id == PoolModel.id)
            .where(
                PoolModel.division == Division.PRO_A,
                PoolModel.gender == gender_enum,
                MatchModel.status == MatchStatus.PLAYED,
                or_(MatchModel.scheduled_date.is_(None), MatchModel.scheduled_date <= SeasonModel.end_date),
            )
            .group_by(PoolModel.id, PoolModel.code, PoolModel.name, SeasonModel.code, SeasonModel.start_year)
            .order_by(desc(SeasonModel.start_year), desc("max_date"), desc(PoolModel.id))
            .limit(1)
        ).first()
        if candidate_pools is None:
            continue

        pool_id, pool_code, pool_name, season_code, _sy, _max_dt = candidate_pools
        latest_journee = session.scalar(
            select(func.max(MatchModel.journee))
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .where(
                MatchModel.pool_id == pool_id,
                MatchModel.status == MatchStatus.PLAYED,
                MatchModel.journee.is_not(None),
                or_(MatchModel.scheduled_date.is_(None), MatchModel.scheduled_date <= SeasonModel.end_date),
            )
        )

        match_stmt = (
            select(MatchModel)
            .where(MatchModel.pool_id == pool_id)
            .options(
                selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
                selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
                selectinload(MatchModel.sets),
            )
        )
        if latest_journee is not None:
            match_stmt = match_stmt.where(MatchModel.journee == latest_journee)
        else:
            match_stmt = match_stmt.where(MatchModel.status == MatchStatus.PLAYED).limit(8)

        match_rows = list(
            session.scalars(
                match_stmt.order_by(MatchModel.scheduled_date, MatchModel.scheduled_time, MatchModel.id)
            ).all()
        )
        if not match_rows:
            continue

        dates = [m.scheduled_date for m in match_rows if m.scheduled_date is not None]
        formatted_matches: list[dict[str, Any]] = []
        for m in match_rows:
            hc = m.home_team.club if m.home_team else None
            ac = m.away_team.club if m.away_team else None
            hs = m.home_sets
            as_ = m.away_sets
            winner_side = None
            if hs is not None and as_ is not None and hs != as_:
                winner_side = "HOME" if hs > as_ else "AWAY"
            set_scores = [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)]
            is_tb = len(set_scores) >= 5 or (hs is not None and as_ is not None and hs + as_ >= 5)
            formatted_matches.append(
                {
                    "id": m.id,
                    "code": m.code,
                    "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "status": m.status.value,
                    "journee": m.journee,
                    "home_team_id": m.home_team_id,
                    "home_name": m.home_team.name if m.home_team else "Domicile",
                    "home_logo_url": club_public_logo_url(hc) if hc else None,
                    "home_colors": parse_club_colors(hc.colors) if hc else [],
                    "away_team_id": m.away_team_id,
                    "away_name": m.away_team.name if m.away_team else "Extérieur",
                    "away_logo_url": club_public_logo_url(ac) if ac else None,
                    "away_colors": parse_club_colors(ac.colors) if ac else [],
                    "home_sets": hs,
                    "away_sets": as_,
                    "set_scores": set_scores,
                    "winner_side": winner_side,
                    "is_tiebreak": is_tb,
                }
            )

        divisions[key] = {
            "pool_id": pool_id,
            "pool_code": pool_code,
            "pool_name": pool_name,
            "season": season_code,
            "gender": gender_enum.value,
            "journee": latest_journee,
            "date_min": min(dates).isoformat() if dates else None,
            "date_max": max(dates).isoformat() if dates else None,
            "matches": formatted_matches,
        }
    return divisions


_HOME_SEASON_MONTHS: tuple[tuple[int, str], ...] = (
    (9, "Sept"),
    (10, "Oct"),
    (11, "Nov"),
    (12, "Déc"),
    (1, "Jan"),
    (2, "Fév"),
    (3, "Mar"),
    (4, "Avr"),
    (5, "Mai"),
    (6, "Juin"),
)


def _compute_home_distributions(session: Session) -> dict[str, Any]:
    """Compute monthly match volume by season, set intensity profile, and echelon pyramid."""
    month_rows = session.execute(
        select(
            SeasonModel.code,
            SeasonModel.start_year,
            func.strftime("%Y-%m", MatchModel.scheduled_date),
            MatchModel.status,
            func.count(MatchModel.id),
        )
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .where(MatchModel.scheduled_date.is_not(None))
        .group_by(
            SeasonModel.code,
            SeasonModel.start_year,
            func.strftime("%Y-%m", MatchModel.scheduled_date),
            MatchModel.status,
        )
    ).all()

    season_buckets: dict[tuple[int, str], dict[int, dict[str, int]]] = defaultdict(
        lambda: {m_num: {"played": 0, "scheduled": 0, "total": 0} for m_num, _lbl in _HOME_SEASON_MONTHS}
    )
    for season_code, start_year, ym, status, cnt in month_rows:
        if not ym or "-" not in ym:
            continue
        try:
            year_val, month_val = (int(part) for part in ym.split("-", 1))
        except ValueError:
            continue
        # Guard against typo years/dates in FFVB feeds outside the season calendar
        in_season = (year_val == start_year and month_val >= 8) or (year_val == start_year + 1 and month_val <= 7)
        if not in_season or month_val not in {m_num for m_num, _ in _HOME_SEASON_MONTHS}:
            continue
        bucket = season_buckets[(int(start_year), str(season_code))][month_val]
        c_int = int(cnt or 0)
        if status == MatchStatus.PLAYED:
            bucket["played"] += c_int
        else:
            bucket["scheduled"] += c_int
        bucket["total"] += c_int

    seasons_payload: list[dict[str, Any]] = []
    agg_by_month = {m_num: {"played": 0, "scheduled": 0, "total": 0} for m_num, _lbl in _HOME_SEASON_MONTHS}
    for (_sy, season_code), m_map in sorted(season_buckets.items(), key=lambda kv: kv[0][0], reverse=True):
        monthly_list = []
        s_played = 0
        s_scheduled = 0
        for m_num, m_lbl in _HOME_SEASON_MONTHS:
            cell = m_map[m_num]
            s_played += cell["played"]
            s_scheduled += cell["scheduled"]
            agg_by_month[m_num]["played"] += cell["played"]
            agg_by_month[m_num]["scheduled"] += cell["scheduled"]
            agg_by_month[m_num]["total"] += cell["total"]
            monthly_list.append(
                {
                    "month": m_lbl,
                    "month_num": m_num,
                    "played": cell["played"],
                    "scheduled": cell["scheduled"],
                    "total": cell["total"],
                }
            )
        seasons_payload.append(
            {
                "season": season_code,
                "played": s_played,
                "scheduled": s_scheduled,
                "total": s_played + s_scheduled,
                "monthly": monthly_list,
            }
        )

    aggregate_list = [
        {
            "month": m_lbl,
            "month_num": m_num,
            "played": agg_by_month[m_num]["played"],
            "scheduled": agg_by_month[m_num]["scheduled"],
            "total": agg_by_month[m_num]["total"],
        }
        for m_num, m_lbl in _HOME_SEASON_MONTHS
    ]

    # Set-count / intensity breakdown (3-0/2-0, 3-1, 3-2/2-1)
    set_rows = session.execute(
        select(MatchModel.home_sets, MatchModel.away_sets, func.count(MatchModel.id))
        .where(
            MatchModel.status == MatchStatus.PLAYED,
            MatchModel.home_sets.is_not(None),
            MatchModel.away_sets.is_not(None),
        )
        .group_by(MatchModel.home_sets, MatchModel.away_sets)
    ).all()
    sec_cnt = 0
    disp_cnt = 0
    tb_cnt = 0
    for hs, as_, cnt in set_rows:
        pair = (int(hs), int(as_))
        c_int = int(cnt or 0)
        if pair in ((3, 0), (0, 3), (2, 0), (0, 2)):
            sec_cnt += c_int
        elif pair in ((3, 1), (1, 3)):
            disp_cnt += c_int
        elif pair in ((3, 2), (2, 3), (2, 1), (1, 2)):
            tb_cnt += c_int
    set_total = max(1, sec_cnt + disp_cnt + tb_cnt)
    set_distribution = [
        {
            "key": "straight",
            "label": "Victoires sèches (3–0 / 2–0)",
            "short": "3–0 / 2–0",
            "count": sec_cnt,
            "pct": round((sec_cnt / set_total) * 100.0, 1),
            "color": "#0B192C",
        },
        {
            "key": "four_sets",
            "label": "Matchs en 4 sets (3–1)",
            "short": "3–1",
            "count": disp_cnt,
            "pct": round((disp_cnt / set_total) * 100.0, 1),
            "color": "#1E5EB8",
        },
        {
            "key": "tiebreak",
            "label": "Tie-breaks décisifs (3–2 / 2–1)",
            "short": "Tie-break",
            "count": tb_cnt,
            "pct": round((tb_cnt / set_total) * 100.0, 1),
            "color": "#DC4A23",
        },
    ]

    # Echelon pyramid of played matches
    ech_rows = session.execute(
        select(PoolModel.echelon, func.count(MatchModel.id))
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(MatchModel.status == MatchStatus.PLAYED)
        .group_by(PoolModel.echelon)
    ).all()
    ech_meta = {
        "NATIONAL": ("National & Pro", "#DC4A23", 1),
        "REGIONAL": ("Régional", "#1E5EB8", 2),
        "DEPARTEMENTAL": ("Départemental", "#0F766E", 3),
    }
    ech_total = max(1, sum(int(cnt or 0) for _e, cnt in ech_rows))
    echelon_distribution = sorted(
        [
            {
                "key": e.value,
                "label": ech_meta.get(e.value, (e.value.title(), "#64748B", 9))[0],
                "count": int(cnt or 0),
                "pct": round((int(cnt or 0) / ech_total) * 100.0, 1),
                "color": ech_meta.get(e.value, (e.value.title(), "#64748B", 9))[1],
                "_order": ech_meta.get(e.value, (e.value.title(), "#64748B", 9))[2],
            }
            for e, cnt in ech_rows
        ],
        key=lambda x: x["_order"],
    )
    for item in echelon_distribution:
        item.pop("_order", None)

    return {
        "monthly_distribution": {
            "months": [lbl for _n, lbl in _HOME_SEASON_MONTHS],
            "seasons": seasons_payload,
            "aggregate": aggregate_list,
        },
        "set_distribution": set_distribution,
        "echelon_distribution": echelon_distribution,
    }


def _enrich_home_matches_and_competitions(
    session: Session, payload: dict[str, Any], news_items: list[dict[str, Any]]
) -> dict[str, Any]:
    """Attach live club logos, club colors, level metadata, Pro A latest matchday, and distributions."""
    from spyke.web.levels import get_level_meta
    from spyke.web.logos import club_public_logo_url

    featured = list(payload.get("featured_matches") or [])
    recent = list(payload.get("recent_matches") or [])
    ts_ids = {
        int(tid)
        for m in (featured + recent)
        for tid in (m.get("home_team_id"), m.get("away_team_id"))
        if tid is not None
    }
    club_by_ts: dict[int, ClubModel] = {}
    if ts_ids:
        for tid, club in session.execute(
            select(TeamSeasonModel.id, ClubModel)
            .join(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .where(TeamSeasonModel.id.in_(list(ts_ids)))
        ).all():
            club_by_ts[tid] = club

    for m in featured + recent:
        hc = club_by_ts.get(m.get("home_team_id")) if m.get("home_team_id") else None
        ac = club_by_ts.get(m.get("away_team_id")) if m.get("away_team_id") else None
        m["home_logo_url"] = club_public_logo_url(hc) if hc else None
        m["away_logo_url"] = club_public_logo_url(ac) if ac else None
        m["home_colors"] = parse_club_colors(hc.colors) if hc else []
        m["away_colors"] = parse_club_colors(ac.colors) if ac else []
        m["level_meta"] = get_level_meta(m.get("division")).to_dict()

    # Attach club logo URLs to news items
    news_club_ids = {int(n["club_id"]) for n in news_items if n.get("club_id") is not None}
    clubs_by_id: dict[int, ClubModel] = {}
    if news_club_ids:
        for cl in session.scalars(select(ClubModel).where(ClubModel.id.in_(list(news_club_ids)))).all():
            clubs_by_id[cl.id] = cl
    enriched_news = []
    for n in news_items:
        item = dict(n)
        cl = clubs_by_id.get(item.get("club_id")) if item.get("club_id") else None
        item["club_logo_url"] = club_public_logo_url(cl) if cl else None
        if cl and not (item.get("metadata") or {}).get("club_colors"):
            meta = dict(item.get("metadata") or {})
            meta["club_colors"] = parse_club_colors(cl.colors)
            item["metadata"] = meta
        enriched_news.append(item)

    # Fetch top 6 prestigious competitions for the latest season (kept for API compatibility)
    from spyke.web.directory import list_competitions

    latest_season_row = session.scalar(select(SeasonModel.code).order_by(desc(SeasonModel.start_year)).limit(1))
    top_comps: list[dict[str, Any]] = (
        list(
            list_competitions(session, season=latest_season_row, grouped=True, page=1, per_page=6).get("items", [])
        )
        if latest_season_row
        else []
    )

    # Ensure new distributions exist even when reading an older precomputed cache entry
    extra_dist: dict[str, Any] = {}
    if (
        "monthly_distribution" not in payload
        or "set_distribution" not in payload
        or "echelon_distribution" not in payload
    ):
        extra_dist = _compute_home_distributions(session)

    counts = dict(payload.get("counts") or {})
    if latest_season_row and "latest_season" not in counts:
        counts["latest_season"] = latest_season_row

    return {
        **payload,
        **extra_dist,
        "counts": counts,
        "featured_matches": featured[:3],
        "recent_matches": recent,
        "top_competitions": top_comps,
        "pro_a_latest": _compute_pro_a_latest(session),
        "enriched_news": enriched_news,
    }


def get_home_showcase(session: Session) -> dict[str, Any]:
    """Return cached or freshly computed home analytics merged with active recent news and Ligue A."""
    from spyke.application.database.precompute import PrecomputeService
    from spyke.application.news.registry import get_criteria_registry_summary
    from spyke.application.news.service import get_active_news

    payload = PrecomputeService(session).get_cached("home:default")
    if payload is None:
        payload = compute_home_showcase(session)

    news_digest = get_active_news(session, limit=24)
    enriched = _enrich_home_matches_and_competitions(session, payload, news_digest["items"])
    enriched_news = enriched.pop("enriched_news", news_digest["items"])
    return {
        **enriched,
        "news": enriched_news,
        "news_meta": {
            "count": news_digest["count"],
            "window_start": news_digest["window_start"],
            "window_end": news_digest["window_end"],
            "computed_at": news_digest["computed_at"],
        },
        "news_criteria": get_criteria_registry_summary(),
    }


def compute_home_showcase(session: Session) -> dict[str, Any]:
    """Build the home showcase with live DB counts, standout matches, and visual distributions."""
    latest_season_code = session.scalar(select(SeasonModel.code).order_by(desc(SeasonModel.start_year)).limit(1))
    counts = {
        "latest_season": latest_season_code,
        "seasons": int(session.scalar(select(func.count(SeasonModel.id))) or 0),
        "entities": int(session.scalar(select(func.count(EntityModel.id))) or 0),
        "clubs": int(session.scalar(select(func.count(ClubModel.id))) or 0),
        "teams": int(session.scalar(select(func.count(TeamSeasonModel.id))) or 0),
        "matches_total": int(session.scalar(select(func.count(MatchModel.id))) or 0),
        "matches_played": int(
            session.scalar(select(func.count(MatchModel.id)).where(MatchModel.status == MatchStatus.PLAYED)) or 0
        ),
        "matches_fdme": int(
            session.scalar(select(func.count(MatchModel.id)).where(MatchModel.has_fdme.is_(True))) or 0
        ),
        "sets_played": int(session.scalar(select(func.count(MatchSetModel.id))) or 0),
        "persons": int(session.scalar(select(func.count(PersonModel.id))) or 0),
        "players": int(session.scalar(select(func.count(PlayerCareerStatisticsModel.id))) or 0),
        "coaches": int(session.scalar(select(func.count(CoachCareerStatisticsModel.id))) or 0),
        "referees": int(session.scalar(select(func.count(RefereeCareerStatisticsModel.id))) or 0),
        "venues": int(session.scalar(select(func.count(VenueModel.id))) or 0),
        "total_rallies": int(session.scalar(select(func.sum(MatchStatisticsModel.total_rallies))) or 0),
    }

    base_match_opts = (
        selectinload(MatchModel.season),
        selectinload(MatchModel.pool),
        selectinload(MatchModel.home_team),
        selectinload(MatchModel.away_team),
        selectinload(MatchModel.sets),
    )

    featured_matches: list[dict[str, Any]] = []
    used_ids: set[int] = set()

    def _is_clean_featured(m: MatchModel) -> bool:
        if m.home_sets is None or m.away_sets is None:
            return False
        if max(m.home_sets, m.away_sets) not in (2, 3) or m.home_sets == m.away_sets:
            return False
        if m.home_team and m.away_team and m.home_team.club_id and m.home_team.club_id == m.away_team.club_id:
            return False
        return all(max(s_row.home_score, s_row.away_score) <= 45 for s_row in m.sets)

    # 1. Standout comeback (0-2 -> 3-2)
    comeback_rows = session.execute(
        select(MatchModel, MatchStatisticsModel)
        .join(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(
            MatchModel.status == MatchStatus.PLAYED,
            MatchStatisticsModel.comeback_match.is_(True),
            MatchStatisticsModel.lead_changes >= 3,
            MatchStatisticsModel.total_rallies.between(140, 260),
        )
        .options(*base_match_opts)
        .order_by(desc(MatchModel.scheduled_date), desc(MatchStatisticsModel.total_rallies))
        .limit(8)
    ).all()
    for m, ms in comeback_rows:
        if m.id in used_ids or not _is_clean_featured(m):
            continue
        used_ids.add(m.id)
        from_0_2 = bool(as_dict(ms.metrics).get("comeback_from_0_2"))
        featured_matches.append(
            _format_match_card(
                m,
                ms,
                tag="Remontada 0–2" if from_0_2 else "Renversement",
                highlight=f"{ms.total_rallies} pts · {ms.lead_changes} bascules",
            )
        )
        break

    # 2. Marathon tie-break match (clean 5-set battle)
    marathon_rows = session.execute(
        select(MatchModel, MatchStatisticsModel)
        .join(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(
            MatchModel.status == MatchStatus.PLAYED,
            MatchStatisticsModel.tiebreak_played.is_(True),
            MatchStatisticsModel.all_timelines_valid.is_(True),
            MatchStatisticsModel.total_rallies.between(170, 265),
            PoolModel.echelon.in_([Echelon.NATIONAL, Echelon.REGIONAL]),
        )
        .options(*base_match_opts)
        .order_by(desc(MatchStatisticsModel.total_rallies), desc(MatchModel.scheduled_date))
        .limit(8)
    ).all()
    for m, ms in marathon_rows:
        if m.id in used_ids or not _is_clean_featured(m):
            continue
        used_ids.add(m.id)
        dur_txt = f"{m.duration_minutes} min · " if m.duration_minutes and m.duration_minutes <= 210 else ""
        featured_matches.append(
            _format_match_card(
                m,
                ms,
                tag="Match Marathon",
                highlight=f"{dur_txt}{ms.total_rallies} échanges",
            )
        )
        break

    # 3. Highest service run match (National / Regional priority)
    run_rows = session.execute(
        select(MatchModel, MatchStatisticsModel)
        .join(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(
            MatchModel.status == MatchStatus.PLAYED,
            MatchStatisticsModel.all_timelines_valid.is_(True),
            MatchStatisticsModel.max_service_run.between(6, 20),
            PoolModel.echelon.in_([Echelon.NATIONAL, Echelon.REGIONAL]),
        )
        .options(*base_match_opts)
        .order_by(desc(MatchStatisticsModel.max_service_run), desc(MatchModel.scheduled_date))
        .limit(8)
    ).all()
    for m, ms in run_rows:
        if m.id in used_ids or not _is_clean_featured(m):
            continue
        used_ids.add(m.id)
        featured_matches.append(
            _format_match_card(
                m,
                ms,
                tag="Série au service",
                highlight=f"Série max {ms.max_service_run} services",
            )
        )
        break

    # 4. Recent played matches (used for API compatibility and fallback)
    recent_rows = session.execute(
        select(MatchModel, MatchStatisticsModel)
        .outerjoin(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .where(MatchModel.status == MatchStatus.PLAYED, MatchModel.scheduled_date.is_not(None))
        .options(*base_match_opts)
        .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
        .limit(6)
    ).all()
    recent_matches: list[dict[str, Any]] = []
    for m, ms in recent_rows:
        recent_matches.append(
            _format_match_card(
                m,
                ms,
                tag="Récent",
                highlight=f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else "Joué",
            )
        )
        if m.id not in used_ids and len(featured_matches) < 3:
            used_ids.add(m.id)
            featured_matches.append(
                _format_match_card(
                    m,
                    ms,
                    tag="Affiche récente",
                    highlight=f"Le {m.scheduled_date.strftime('%d/%m/%Y')}" if m.scheduled_date else "Récent",
                )
            )

    # Gender & category quick distribution
    gender_dist = [
        {"label": g.value, "count": int(cnt)}
        for g, cnt in session.execute(
            select(PoolModel.gender, func.count(PoolModel.id)).group_by(PoolModel.gender)
        ).all()
    ]
    category_dist = [
        {"label": c.value, "count": int(cnt)}
        for c, cnt in session.execute(
            select(PoolModel.category, func.count(PoolModel.id)).group_by(PoolModel.category)
        ).all()
    ]

    distributions = _compute_home_distributions(session)

    return {
        "counts": counts,
        "featured_matches": featured_matches[:3],
        "recent_matches": recent_matches[:6],
        "gender_distribution": gender_dist,
        "category_distribution": category_dist,
        **distributions,
    }


def get_notable_records(
    session: Session,
    *,
    entity_type: str = "players",
    season: str | None = None,
    gender: str | None = None,
    category: str | None = None,
    division: str | None = None,
    entity_id: int | None = None,
    min_sample: int | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Return notable records using precomputed snapshots for the default unfiltered view."""
    from spyke.application.database.precompute import PrecomputeService, build_records_cache_key

    cache_key = build_records_cache_key(
        entity_type=entity_type,
        season=season,
        gender=gender,
        category=category,
        division=division,
        entity_id=entity_id,
        min_sample=min_sample,
        limit=limit,
    )
    if cache_key is not None:
        cached = PrecomputeService(session).get_cached(cache_key)
        if cached is not None:
            return cached
    return compute_notable_records(
        session,
        entity_type=entity_type,
        season=season,
        gender=gender,
        category=category,
        division=division,
        entity_id=entity_id,
        min_sample=min_sample,
        limit=limit,
    )


def _fmt_minutes(minutes: float | int | None) -> str:
    """Format an aggregate minute duration into a compact human label (e.g. '42h 15min')."""
    if minutes is None:
        return "0 min"
    total = round(float(minutes))
    if total < 60:
        return f"{total} min"
    hours, mins = divmod(total, 60)
    return f"{hours}h {mins:02d}min"


def _resolve_high_level_youth_rows(
    session: Session,
    *,
    season: str | None = None,
    gen_enum: Gender | None = None,
    cat_enum: Category | None = None,
    div_enum: Division | None = None,
    entity_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return high-level (Pro/Élite/Nationale) players paired with youth-derived max-age estimates."""
    if div_enum is not None and div_enum not in HIGH_LEVEL_DIVISIONS:
        return []

    stmt = (
        select(
            PlayerSeasonStatisticsModel,
            PersonModel,
            SeasonModel.code,
            TeamSeasonModel.name,
            ClubModel.name,
            PoolModel,
        )
        .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
        .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .where(PoolModel.division.in_(HIGH_LEVEL_DIVISIONS))
    )
    if season:
        stmt = stmt.where(SeasonModel.code == season)
    if gen_enum:
        stmt = stmt.where(PoolModel.gender == gen_enum)
    if cat_enum:
        stmt = stmt.where(PoolModel.category == cat_enum)
    if div_enum:
        stmt = stmt.where(PoolModel.division == div_enum)
    if entity_id is not None:
        stmt = stmt.where(PoolModel.organizer_id == entity_id)

    cand_acc: dict[int, dict[str, Any]] = {}
    for pss, per, scode, ts_name, club_name, pool in session.execute(stmt).all():
        sm = as_dict(pss.metrics)
        lvl = get_level_meta(pool.division)
        entry = cand_acc.get(per.id)
        if entry is None:
            entry = {
                "id": per.id,
                "name": per.full_name,
                "sub": club_name or ts_name or per.licence or "",
                "matches_played": 0,
                "sets_played": 0,
                "rallies_played": 0,
                "court_time_minutes": 0.0,
                "best_rank": lvl.rank,
                "top_division": lvl.label,
                "ref_season": scode,
            }
            cand_acc[per.id] = entry
        entry["matches_played"] += int(pss.matches_played or 0)
        entry["sets_played"] += int(pss.sets_played or 0)
        entry["rallies_played"] += int(sm.get("rallies_played") or 0)
        if sm.get("court_time_minutes") is not None:
            entry["court_time_minutes"] += float(sm["court_time_minutes"])
        if lvl.rank < entry["best_rank"]:
            entry["best_rank"] = lvl.rank
            entry["top_division"] = lvl.label
            entry["sub"] = club_name or ts_name or entry["sub"]
        if scode > entry["ref_season"]:
            entry["ref_season"] = scode

    if not cand_acc:
        return []

    cand_pids = list(cand_acc.keys())
    age_by_pid: dict[int, tuple[int, dict[str, Any] | None]] = {}
    fallback_pids: list[int] = []
    for batch in chunked(cand_pids, 400):
        pcs_rows = session.execute(
            select(PlayerCareerStatisticsModel.person_id, PlayerCareerStatisticsModel.metrics).where(
                PlayerCareerStatisticsModel.person_id.in_(batch)
            )
        ).all()
        seen_batch: set[int] = set()
        for pid, metrics in pcs_rows:
            seen_batch.add(int(pid))
            m = as_dict(metrics)
            min_by = m.get("min_birth_year")
            if min_by is not None:
                age_by_pid[int(pid)] = (int(min_by), m.get("age_estimate_source"))
            elif m.get("statistics_version") != "2026.3":
                fallback_pids.append(int(pid))
        for pid in batch:
            if pid not in seen_batch:
                fallback_pids.append(pid)

    if fallback_pids:
        vet_pids: set[int] = set()
        raw_youth: list[tuple[int, int, int, str, str, str]] = []
        youth_match_ids: set[int] = set()
        for batch in chunked(fallback_pids, 400):
            mp_rows = session.execute(
                select(
                    MatchPlayerModel.person_id,
                    MatchPlayerModel.match_id,
                    PoolModel.category,
                    PoolModel.division,
                    PoolModel.name,
                    PoolModel.code,
                    CompetitionModel.name,
                    SeasonModel.code,
                    SeasonModel.start_year,
                )
                .join(MatchModel, MatchPlayerModel.match_id == MatchModel.id)
                .join(PoolModel, MatchModel.pool_id == PoolModel.id)
                .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
                .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
                .where(
                    MatchPlayerModel.person_id.in_(batch),
                    MatchModel.status == MatchStatus.PLAYED,
                )
            ).all()
            for pid, mid, cat, pdiv, pname, pcode, cname, scode, start_year in mp_rows:
                if cat == Category.VETERAN:
                    vet_pids.add(int(pid))
                    continue
                cutoff = infer_youth_max_age_cutoff(cat, pcode, pname, cname or "", pdiv)
                if cutoff is None:
                    continue
                cand_by = (int(start_year) + 1) - cutoff
                raw_youth.append((int(pid), int(mid), cand_by, cat.value, str(scode), pcode))
                youth_match_ids.add(int(mid))

        staff_pairs: set[tuple[int, int]] = set()
        if youth_match_ids:
            ymid_list = list(youth_match_ids)
            for batch in chunked(fallback_pids, 400):
                for model in (MatchCoachModel, MatchRefereeModel):
                    for spid, smid in session.execute(
                        select(model.person_id, model.match_id).where(
                            model.person_id.in_(batch),
                            model.match_id.in_(ymid_list),
                        )
                    ).all():
                        staff_pairs.add((int(spid), int(smid)))

        for pid, mid, cand_by, cat_val, scode, pcode in raw_youth:
            if pid in vet_pids or (pid, mid) in staff_pairs:
                continue
            prev = age_by_pid.get(pid)
            if prev is None or cand_by > prev[0]:
                age_by_pid[pid] = (cand_by, {"category": cat_val, "season": scode, "pool_code": pcode})

    out: list[dict[str, Any]] = []
    for pid, info in cand_acc.items():
        if pid not in age_by_pid:
            continue
        min_by, src = age_by_pid[pid]
        ref_year: int | None = None
        if season:
            try:
                ref_year = int(str(season).split("/")[0].split("-")[0]) + 1
            except (ValueError, IndexError):
                ref_year = None
        est_age = compute_estimated_max_age(min_by, reference_year=ref_year)
        if est_age < 10 or est_age > 35:
            continue
        out.append(
            {
                **info,
                "min_birth_year": min_by,
                "estimated_max_age": est_age,
                "age_source": src or {},
            }
        )
    return out


def compute_notable_records(
    session: Session,
    *,
    entity_type: str = "players",
    season: str | None = None,
    gender: str | None = None,
    category: str | None = None,
    division: str | None = None,
    entity_id: int | None = None,
    min_sample: int | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Compute filterable leaderboards and notable statistical records for any entity category."""
    gen_enum = parse_enum_param(Gender, gender)
    cat_enum = parse_enum_param(Category, category)
    div_enum = parse_enum_param(Division, division)
    lim = max(5, min(limit, 50))
    etype = entity_type.lower().strip()

    sections: list[dict[str, Any]] = []

    if etype == "players":
        min_srv = min_sample if min_sample is not None else 40
        has_scope = any([season, gen_enum, cat_enum, div_enum, entity_id is not None])
        rows_data: list[dict[str, Any]] = []

        if not has_scope:
            for pcs, per in session.execute(
                select(PlayerCareerStatisticsModel, PersonModel).join(
                    PersonModel, PlayerCareerStatisticsModel.person_id == PersonModel.id
                )
            ).all():
                m = as_dict(pcs.metrics)
                rows_data.append(
                    {
                        "id": per.id,
                        "name": per.full_name,
                        "sub": per.licence or "",
                        "matches_played": pcs.matches_played,
                        "sets_played": pcs.sets_played,
                        "serves_attempted": pcs.serves_attempted,
                        "points_won_serving": pcs.points_won_serving,
                        "break_point_pct": m.get("break_point_pct"),
                        "max_service_run": pcs.max_service_run,
                        "max_bp_run": int(m.get("max_bp_run", 0) or 0),
                        "team_point_diff": int(m.get("team_point_diff_when_started", 0) or 0),
                        "on_court_point_diff": int(m.get("on_court_point_diff", 0) or 0),
                        "captain_matches": int(m.get("captain_matches", 0) or 0),
                        "libero_matches": int(m.get("libero_matches", 0) or 0),
                        "five_set_matches": int(m.get("five_set_matches", 0) or 0),
                        "tiebreaks_won": int(m.get("tiebreaks_won", 0) or 0),
                        "tiebreaks_played": int(m.get("tiebreaks_played", 0) or 0),
                        "runs_5_plus": int(m.get("runs_5_plus", 0) or 0),
                        "serves_under_mp_saved": int(m.get("serves_under_mp_saved", 0) or 0),
                        "serves_under_mp_pressure": int(m.get("serves_under_mp_pressure", 0) or 0),
                        "court_time_minutes": float(m.get("court_time_minutes") or 0.0),
                        "rallies_played": int(m.get("rallies_played") or 0),
                    }
                )
        else:
            stmt = (
                select(PlayerSeasonStatisticsModel, PersonModel, ClubModel.name)
                .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
                .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
                .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
                .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
                .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            )
            if season:
                stmt = stmt.where(SeasonModel.code == season)
            if gen_enum:
                stmt = stmt.where(PoolModel.gender == gen_enum)
            if cat_enum:
                stmt = stmt.where(PoolModel.category == cat_enum)
            if div_enum:
                stmt = stmt.where(PoolModel.division == div_enum)
            if entity_id is not None:
                stmt = stmt.where(PoolModel.organizer_id == entity_id)

            acc: dict[int, dict[str, Any]] = {}
            for pss, per, cname in session.execute(stmt).all():
                sm = as_dict(pss.metrics)
                cur = acc.setdefault(
                    per.id,
                    {
                        "id": per.id,
                        "name": per.full_name,
                        "sub": cname or per.licence or "",
                        "matches_played": 0,
                        "sets_played": 0,
                        "serves_attempted": 0,
                        "points_won_serving": 0,
                        "max_service_run": 0,
                        "max_bp_run": 0,
                        "team_point_diff": 0,
                        "on_court_point_diff": 0,
                        "captain_matches": 0,
                        "libero_matches": 0,
                        "five_set_matches": 0,
                        "tiebreaks_won": 0,
                        "tiebreaks_played": 0,
                        "runs_5_plus": 0,
                        "serves_under_mp_saved": 0,
                        "serves_under_mp_pressure": 0,
                        "court_time_minutes": 0.0,
                        "rallies_played": 0,
                    },
                )
                cur["matches_played"] += pss.matches_played
                cur["sets_played"] += pss.sets_played
                cur["serves_attempted"] += int(sm.get("serves_attempted", 0) or 0)
                cur["points_won_serving"] += pss.points_won_serving
                cur["max_service_run"] = max(cur["max_service_run"], int(sm.get("max_service_run", 0) or 0))
                cur["max_bp_run"] = max(cur["max_bp_run"], int(sm.get("max_bp_run", 0) or 0))
                cur["team_point_diff"] += int(sm.get("team_point_diff_when_started", 0) or 0)
                cur["on_court_point_diff"] += int(sm.get("on_court_point_diff", 0) or 0)
                cur["captain_matches"] += int(sm.get("captain_matches", 0) or 0)
                cur["libero_matches"] += int(sm.get("libero_matches", 0) or 0)
                cur["five_set_matches"] += int(sm.get("five_set_matches", 0) or 0)
                cur["tiebreaks_won"] += int(sm.get("tiebreaks_won", 0) or 0)
                cur["tiebreaks_played"] += int(sm.get("tiebreaks_played", 0) or 0)
                cur["runs_5_plus"] += int(sm.get("runs_5_plus", 0) or 0)
                cur["serves_under_mp_saved"] += int(sm.get("serves_under_mp_saved", 0) or 0)
                cur["serves_under_mp_pressure"] += int(sm.get("serves_under_mp_pressure", 0) or 0)
                cur["rallies_played"] += int(sm.get("rallies_played", 0) or 0)
                if sm.get("court_time_minutes") is not None:
                    cur["court_time_minutes"] += float(sm["court_time_minutes"])
            for v in acc.values():
                v["break_point_pct"] = safe_pct(v["points_won_serving"], v["serves_attempted"])
                rows_data.append(v)

        for r in rows_data:
            r["best_diff"] = r["on_court_point_diff"] if r["on_court_point_diff"] != 0 else r["team_point_diff"]

        sections = [
            {
                "id": "most_matches",
                "title": "Joueurs les plus capés (matchs joués)",
                "subtitle": "Volume total de feuilles de match disputées comme joueur",
                "metric_label": "Matchs",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['matches_played']} M",
                        "extra": (
                            f"{r['sets_played']} sets · "
                            + (
                                _fmt_minutes(r["court_time_minutes"])
                                if r["court_time_minutes"] > 0
                                else f"{r['points_won_serving']} BP"
                            )
                        ),
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["matches_played"], -x["sets_played"]))[:lim]
                    if r["matches_played"] > 0
                ],
            },
            {
                "id": "court_time",
                "title": "Plus grand temps de présence sur le terrain",
                "subtitle": "Durée cumulée passée effectivement sur le parquet (hors banc)",
                "metric_label": "Temps jeu",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": _fmt_minutes(r["court_time_minutes"]),
                        "extra": f"{r['matches_played']} M · {r['rallies_played']} pts joués"
                        if r["rallies_played"] > 0
                        else f"{r['matches_played']} M · {r['sets_played']} sets",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["court_time_minutes"], -x["matches_played"]))[:lim]
                    if r["court_time_minutes"] > 0
                ],
            },
            {
                "id": "five_sets",
                "title": "Spécialistes des matchs en 5 sets",
                "subtitle": "Plus grand nombre de tie-breaks disputés",
                "metric_label": "Matchs 5 sets",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['five_set_matches']} M",
                        "extra": (
                            f"{r['tiebreaks_won']}/{r['tiebreaks_played']} TB gagnés · {r['matches_played']} M"
                            if r["tiebreaks_played"] > 0
                            else f"{r['matches_played']} M au total"
                        ),
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(
                        rows_data,
                        key=lambda x: (-x["five_set_matches"], -x["tiebreaks_won"], -x["matches_played"]),
                    )[:lim]
                    if r["five_set_matches"] > 0
                ],
            },
            {
                "id": "captains",
                "title": "Capitaines les plus présents",
                "subtitle": "Matchs disputés avec le brassard de capitaine",
                "metric_label": "Capitanats",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['captain_matches']} M",
                        "extra": f"{r['matches_played']} M joués · {r['sets_played']} sets",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["captain_matches"], -x["matches_played"]))[:lim]
                    if r["captain_matches"] > 0
                ],
            },
            {
                "id": "liberos",
                "title": "Libéros les plus expérimentés",
                "subtitle": "Apparitions officielles en tant que libéro (FDME)",
                "metric_label": "Matchs Libéro",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['libero_matches']} M",
                        "extra": f"{r['matches_played']} M joués · {r['sets_played']} sets",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["libero_matches"], -x["matches_played"]))[:lim]
                    if r["libero_matches"] > 0
                ],
            },
            {
                "id": "max_run",
                "title": "Plus longues séries au service",
                "subtitle": "Nombre maximal de services consécutifs réalisés par un même joueur (commence à 1)",
                "metric_label": "Série max",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['max_service_run']} srv",
                        "extra": f"max +{r['max_bp_run']} BP · {r['points_won_serving']} BP · {r['matches_played']} M",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["max_service_run"], -x["points_won_serving"]))[:lim]
                    if r["max_service_run"] > 0
                ],
            },
            {
                "id": "best_bp_pct",
                "title": f"Meilleur pourcentage de Break Points (min. {min_srv} services)",
                "subtitle": "Efficacité réelle au service (BP / services effectués)",
                "metric_label": "BP%",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['break_point_pct']:.1f}%",
                        "extra": f"{r['points_won_serving']}/{r['serves_attempted']} srv",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in rows_data if x["serves_attempted"] >= min_srv and x["break_point_pct"] is not None],
                        key=lambda x: (-float(x["break_point_pct"]), -x["points_won_serving"]),
                    )[:lim]
                ],
            },
            {
                "id": "total_bp",
                "title": "Meilleurs serveurs (total points gagnés au service)",
                "subtitle": "Production cumulée de break points sur propre service",
                "metric_label": "Break Points",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['points_won_serving']}",
                        "extra": f"{r['break_point_pct'] or 0:.1f}% · {r['sets_played']} sets",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["points_won_serving"], -x["matches_played"]))[:lim]
                    if r["points_won_serving"] > 0
                ],
            },
            {
                "id": "on_court_diff",
                "title": "Meilleur différentiel +/- sur le terrain",
                "subtitle": "Écart de points net pendant que le joueur est réellement présent sur le parquet",
                "metric_label": "+/- terrain",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['best_diff']:+d}",
                        "extra": f"{r['matches_played']} M · {r['sets_played']} sets",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(rows_data, key=lambda x: (-x["best_diff"], -x["matches_played"]))[:lim]
                    if r["best_diff"] > 0
                ],
            },
            {
                "id": "mp_pressure",
                "title": "Sang-froid sous pression (Balles de match)",
                "subtitle": "Services réussis en sauvant une balle de match adverse",
                "metric_label": "BM sauvées",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['serves_under_mp_saved']}/{r['serves_under_mp_pressure']}",
                        "extra": f"{r['matches_played']} M",
                        "route": f"/players/{r['id']}",
                    }
                    for r in sorted(
                        rows_data,
                        key=lambda x: (-x["serves_under_mp_saved"], -x["serves_under_mp_pressure"]),
                    )[:lim]
                    if r["serves_under_mp_saved"] > 0
                ],
            },
        ]

        # High-level young talents (Pro / Élite / Nationale 1-3) ranked by age & playing time
        hl_youth = _resolve_high_level_youth_rows(
            session,
            season=season,
            gen_enum=gen_enum,
            cat_enum=cat_enum,
            div_enum=div_enum,
            entity_id=entity_id,
        )
        if hl_youth:
            min_hl_m = min_sample if min_sample is not None else 1
            youngest_sorted = sorted(
                [x for x in hl_youth if x["matches_played"] >= min_hl_m and x["estimated_max_age"] <= 23],
                key=lambda x: (
                    x["estimated_max_age"],
                    x["best_rank"],
                    -x["rallies_played"],
                    -x["matches_played"],
                ),
            )[:lim]
            if youngest_sorted:
                sections.append(
                    {
                        "id": "young_high_level",
                        "title": "Plus jeunes joueurs en divisions élevées (Pro · Élite · Nationale)",
                        "subtitle": (
                            "Âge max estimé d'après les compétitions jeunes FFVB, "
                            "avec volume de jeu en division supérieure"
                        ),
                        "metric_label": "Âge max",
                        "rows": [
                            {
                                "id": r["id"],
                                "name": r["name"],
                                "sub": f"{r['top_division']} · {r['sub']}".strip(" ·"),
                                "value": f"≤ {r['estimated_max_age']} ans",
                                "extra": (
                                    f"{r['matches_played']} M · "
                                    + (
                                        f"{r['rallies_played']} pts joués"
                                        if r["rallies_played"] > 0
                                        else f"{r['sets_played']} sets"
                                    )
                                    + f" · né ≥ {r['min_birth_year']}"
                                ),
                                "route": f"/players/{r['id']}",
                            }
                            for r in youngest_sorted
                        ],
                    }
                )

            volume_youth = sorted(
                [x for x in hl_youth if x["estimated_max_age"] <= 21 and x["matches_played"] >= min_hl_m],
                key=lambda x: (
                    -(x["rallies_played"] if x["rallies_played"] > 0 else x["matches_played"] * 100),
                    -x["matches_played"],
                    x["estimated_max_age"],
                ),
            )[:lim]
            if volume_youth:
                sections.append(
                    {
                        "id": "young_high_level_volume",
                        "title": "Jeunes (≤ 21 ans) les plus utilisés en Pro / Élite / Nationale",
                        "subtitle": (
                            "Classement pondéré par les points joués sur le terrain "
                            "et le nombre de matchs à haut niveau"
                        ),
                        "metric_label": "Activité",
                        "rows": [
                            {
                                "id": r["id"],
                                "name": r["name"],
                                "sub": f"{r['top_division']} · {r['sub']}".strip(" ·"),
                                "value": (
                                    f"{r['rallies_played']} pts"
                                    if r["rallies_played"] > 0
                                    else f"{r['matches_played']} M"
                                ),
                                "extra": (
                                    f"≤ {r['estimated_max_age']} ans · "
                                    f"{r['matches_played']} M · {r['sets_played']} sets"
                                ),
                                "route": f"/players/{r['id']}",
                            }
                            for r in volume_youth
                        ],
                    }
                )

        # Multi-role persons (player + referee/coach) when global
        if not has_scope:
            multi_rows = session.execute(
                select(
                    PersonModel,
                    PlayerCareerStatisticsModel.matches_played,
                    CoachCareerStatisticsModel.matches_coached,
                    RefereeCareerStatisticsModel.matches_officiated,
                )
                .outerjoin(PlayerCareerStatisticsModel, PlayerCareerStatisticsModel.person_id == PersonModel.id)
                .outerjoin(CoachCareerStatisticsModel, CoachCareerStatisticsModel.person_id == PersonModel.id)
                .outerjoin(RefereeCareerStatisticsModel, RefereeCareerStatisticsModel.person_id == PersonModel.id)
                .where(
                    (PlayerCareerStatisticsModel.id.is_not(None) & CoachCareerStatisticsModel.id.is_not(None))
                    | (PlayerCareerStatisticsModel.id.is_not(None) & RefereeCareerStatisticsModel.id.is_not(None))
                    | (CoachCareerStatisticsModel.id.is_not(None) & RefereeCareerStatisticsModel.id.is_not(None))
                )
            ).all()
            multi_sorted = sorted(
                multi_rows,
                key=lambda r: -(int(r[1] or 0) + int(r[2] or 0) + int(r[3] or 0)),
            )[:lim]
            sections.append(
                {
                    "id": "polyvalent",
                    "title": "Acteurs les plus polyvalents (Joueur · Coach · Arbitre)",
                    "subtitle": "Licenciés cumulant plusieurs fonctions sur les feuilles de match",
                    "metric_label": "Matchs cumulés",
                    "rows": [
                        {
                            "id": p.id,
                            "name": p.full_name,
                            "sub": " · ".join(
                                part
                                for part in [
                                    f"{mp}M Joueur" if mp else "",
                                    f"{mc}M Coach" if mc else "",
                                    f"{mr}M Arbitre" if mr else "",
                                ]
                                if part
                            ),
                            "value": f"{int(mp or 0) + int(mc or 0) + int(mr or 0)}",
                            "extra": p.licence or "",
                            "route": f"/players/{p.id}" if mp else (f"/coaches/{p.id}" if mc else f"/referees/{p.id}"),
                        }
                        for p, mp, mc, mr in multi_sorted
                    ],
                }
            )

    elif etype == "matches":
        stmt = (
            select(MatchModel, MatchStatisticsModel, SeasonModel.code, PoolModel)
            .join(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .join(PoolModel, MatchModel.pool_id == PoolModel.id)
            .where(MatchModel.status == MatchStatus.PLAYED)
            .options(
                selectinload(MatchModel.home_team),
                selectinload(MatchModel.away_team),
                selectinload(MatchModel.sets),
                load_only(
                    MatchStatisticsModel.id,
                    MatchStatisticsModel.total_rallies,
                    MatchStatisticsModel.total_sets,
                    MatchStatisticsModel.max_service_run,
                    MatchStatisticsModel.lead_changes,
                    MatchStatisticsModel.ties_count,
                    MatchStatisticsModel.tiebreak_played,
                    MatchStatisticsModel.comeback_match,
                    MatchStatisticsModel.close_sets_count,
                ),
            )
        )
        if season:
            stmt = stmt.where(SeasonModel.code == season)
        if gen_enum:
            stmt = stmt.where(PoolModel.gender == gen_enum)
        if cat_enum:
            stmt = stmt.where(PoolModel.category == cat_enum)
        if div_enum:
            stmt = stmt.where(PoolModel.division == div_enum)
        if entity_id is not None:
            stmt = stmt.where(MatchModel.organizer_id == entity_id)

        m_rows = list(session.execute(stmt).all())

        def _m_entry(
            m: MatchModel, ms: MatchStatisticsModel, scode: str, pool: PoolModel, val: str, extra: str
        ) -> dict[str, Any]:
            h_name = m.home_team.name if m.home_team else "Dom."
            a_name = m.away_team.name if m.away_team else "Ext."
            return {
                "id": m.id,
                "name": f"{h_name} vs {a_name}",
                "sub": f"{m.code} · {scode} · {pool.code} ({m.home_sets}-{m.away_sets})",
                "value": val,
                "extra": extra,
                "route": f"/matches/{m.id}",
            }

        set_stmt = (
            select(MatchSetModel, MatchModel, SeasonModel.code, PoolModel)
            .join(MatchModel, MatchSetModel.match_id == MatchModel.id)
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .join(PoolModel, MatchModel.pool_id == PoolModel.id)
            .options(selectinload(MatchModel.home_team), selectinload(MatchModel.away_team))
        )
        if season:
            set_stmt = set_stmt.where(SeasonModel.code == season)
        if gen_enum:
            set_stmt = set_stmt.where(PoolModel.gender == gen_enum)
        if cat_enum:
            set_stmt = set_stmt.where(PoolModel.category == cat_enum)
        if div_enum:
            set_stmt = set_stmt.where(PoolModel.division == div_enum)
        if entity_id is not None:
            set_stmt = set_stmt.where(MatchModel.organizer_id == entity_id)

        top_sets = list(
            session.execute(
                set_stmt.order_by(desc(MatchSetModel.home_score + MatchSetModel.away_score)).limit(lim)
            ).all()
        )
        top_tiebreaks = list(
            session.execute(
                set_stmt.where(MatchSetModel.number == 5)
                .order_by(desc(MatchSetModel.home_score + MatchSetModel.away_score))
                .limit(lim)
            ).all()
        )

        sections = [
            {
                "id": "highest_rallies",
                "title": "Matchs les plus prolifiques en points",
                "subtitle": "Total de points cumulés des deux équipes",
                "metric_label": "Total pts",
                "rows": [
                    _m_entry(
                        m,
                        ms,
                        sc,
                        p,
                        f"{ms.total_rallies} pts",
                        ", ".join(f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)),
                    )
                    for m, ms, sc, p in sorted(m_rows, key=lambda r: -r[1].total_rallies)[:lim]
                ],
            },
            {
                "id": "longest_duration",
                "title": "Matchs les plus longs (durée)",
                "subtitle": "Durée officielle enregistrée sur la FDME",
                "metric_label": "Durée",
                "rows": [
                    _m_entry(
                        m,
                        ms,
                        sc,
                        p,
                        f"{m.duration_minutes} min",
                        f"{ms.total_sets} sets · {ms.total_rallies} pts",
                    )
                    for m, ms, sc, p in sorted(
                        [r for r in m_rows if r[0].duration_minutes and r[0].duration_minutes <= 300],
                        key=lambda r: -(r[0].duration_minutes or 0),
                    )[:lim]
                ],
            },
            {
                "id": "marathon_sets",
                "title": "Sets aux prolongations records",
                "subtitle": "Sets les plus serrés et disputés au-delà des 25 points",
                "metric_label": "Score du set",
                "rows": [
                    {
                        "id": m.id,
                        "name": (
                            f"{m.home_team.name if m.home_team else 'Dom.'}"
                            f" vs {m.away_team.name if m.away_team else 'Ext.'}"
                        ),
                        "sub": f"Set {s.number} · {m.code} ({sc} · {p.code})",
                        "value": f"{s.home_score}-{s.away_score}",
                        "extra": f"{s.duration_minutes} min" if s.duration_minutes else "",
                        "route": f"/matches/{m.id}",
                    }
                    for s, m, sc, p in top_sets
                ],
            },
            {
                "id": "marathon_tiebreaks",
                "title": "Tie-breaks (5e sets) les plus fous",
                "subtitle": "5e sets décisifs poussés le plus loin aux prolongations",
                "metric_label": "Score 5e set",
                "rows": [
                    {
                        "id": m.id,
                        "name": (
                            f"{m.home_team.name if m.home_team else 'Dom.'}"
                            f" vs {m.away_team.name if m.away_team else 'Ext.'}"
                        ),
                        "sub": f"{m.code} ({sc} · {p.code})",
                        "value": f"{s.home_score}-{s.away_score}",
                        "extra": (
                            f"Score final {m.home_sets}-{m.away_sets}"
                            + (f" · {s.duration_minutes} min" if s.duration_minutes else "")
                        ),
                        "route": f"/matches/{m.id}",
                    }
                    for s, m, sc, p in top_tiebreaks
                ],
            },
            {
                "id": "match_max_run",
                "title": "Plus grosses séries de service en match",
                "subtitle": "Série maximale enregistrée dans une même rencontre",
                "metric_label": "Série max",
                "rows": [
                    _m_entry(
                        m,
                        ms,
                        sc,
                        p,
                        f"{ms.max_service_run} srv",
                        f"{ms.total_sets} sets · {ms.total_rallies} pts",
                    )
                    for m, ms, sc, p in sorted(m_rows, key=lambda r: (-r[1].max_service_run, -r[1].total_rallies))[:lim]
                    if ms.max_service_run > 0
                ],
            },
            {
                "id": "comebacks",
                "title": "Remontadas historiques (mené 0-2, vainqueur 3-2)",
                "subtitle": "Matchs remportés après avoir concédé les deux premiers sets",
                "metric_label": "Points",
                "rows": [
                    _m_entry(
                        m,
                        ms,
                        sc,
                        p,
                        f"{m.home_sets}-{m.away_sets}",
                        ", ".join(f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)),
                    )
                    for m, ms, sc, p in sorted(
                        [r for r in m_rows if r[1].comeback_match],
                        key=lambda r: (-r[1].total_rallies, -r[1].lead_changes),
                    )[:lim]
                ],
            },
            {
                "id": "lead_changes",
                "title": "Matchs les plus indécis (changements de leader)",
                "subtitle": "Nombre total de bascules de score dans le match",
                "metric_label": "Bascules",
                "rows": [
                    _m_entry(
                        m,
                        ms,
                        sc,
                        p,
                        f"{ms.lead_changes}",
                        f"{ms.ties_count} égalités · {m.home_sets}-{m.away_sets}",
                    )
                    for m, ms, sc, p in sorted(m_rows, key=lambda r: (-r[1].lead_changes, -r[1].ties_count))[:lim]
                    if ms.lead_changes > 0
                ],
            },
            {
                "id": "fastest_wins",
                "title": "Victoires express en 3 sets secs",
                "subtitle": "Matchs en 3 sets les plus rapides (durée ≥ 25 min)",
                "metric_label": "Durée",
                "rows": [
                    _m_entry(
                        m,
                        ms,
                        sc,
                        p,
                        f"{m.duration_minutes} min",
                        ", ".join(f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)),
                    )
                    for m, ms, sc, p in sorted(
                        [
                            r
                            for r in m_rows
                            if r[0].duration_minutes and r[0].duration_minutes >= 25 and r[1].total_sets == 3
                        ],
                        key=lambda r: (r[0].duration_minutes or 999, r[1].total_rallies),
                    )[:lim]
                ],
            },
        ]

    elif etype == "teams":
        min_mj = min_sample if min_sample is not None else 5
        stmt = (
            select(TeamSeasonModel, TeamSeasonStatisticsModel, SeasonModel.code, PoolModel)
            .join(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        )
        if season:
            stmt = stmt.where(SeasonModel.code == season)
        if gen_enum:
            stmt = stmt.where(PoolModel.gender == gen_enum)
        if cat_enum:
            stmt = stmt.where(PoolModel.category == cat_enum)
        if div_enum:
            stmt = stmt.where(PoolModel.division == div_enum)
        if entity_id is not None:
            stmt = stmt.where(PoolModel.organizer_id == entity_id)

        t_rows: list[dict[str, Any]] = []
        for ts, st, scode, pool in session.execute(stmt).all():
            if st.matches_played < min_mj:
                continue
            m = as_dict(st.metrics)
            t_rows.append(
                {
                    "id": ts.id,
                    "name": ts.name,
                    "sub": f"{scode} · {pool.code} ({pool.division.value})",
                    "matches_played": st.matches_played,
                    "wins": st.wins,
                    "losses": st.losses,
                    "win_pct": m.get("win_pct"),
                    "break_point_pct": m.get("break_point_pct"),
                    "immediate_sideout_pct": m.get("immediate_sideout_pct"),
                    "best_win_streak": int(m.get("best_win_streak", 0) or 0),
                    "point_diff": st.points_for - st.points_against,
                    "tiebreaks_won": int(m.get("tiebreaks_won", 0) or 0),
                    "tiebreaks_played": int(m.get("tiebreaks_played", 0) or 0),
                    "comeback_matches": int(m.get("comeback_matches", 0) or 0),
                    "avg_timeout_rating": m.get("avg_timeout_rating"),
                    "timeouts_called": int(m.get("timeouts_called", 0) or 0),
                    "unique_players_used": int(m.get("unique_players_used", 0) or 0),
                    "unique_players_listed": int(m.get("unique_players_listed", 0) or 0),
                }
            )

        sections = [
            {
                "id": "team_win_pct",
                "title": f"Équipes les plus victorieuses (min. {min_mj} M)",
                "subtitle": "Meilleur pourcentage de victoires sur la saison",
                "metric_label": "Victoires %",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['win_pct']:.1f}%",
                        "extra": f"{r['wins']}V-{r['losses']}D · {r['point_diff']:+d} pts",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in t_rows if x["win_pct"] is not None],
                        key=lambda x: (-float(x["win_pct"]), -x["wins"], -x["point_diff"]),
                    )[:lim]
                ],
            },
            {
                "id": "team_bp",
                "title": f"Meilleures équipes au service (BP%, min. {min_mj} M)",
                "subtitle": "Pourcentage de points gagnés sur propre service",
                "metric_label": "BP%",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['break_point_pct']:.1f}%",
                        "extra": f"{r['wins']}V-{r['losses']}D",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in t_rows if x["break_point_pct"] is not None],
                        key=lambda x: -float(x["break_point_pct"]),
                    )[:lim]
                ],
            },
            {
                "id": "team_fbso",
                "title": f"Meilleures équipes en side-out immédiat (FBSO%, min. {min_mj} M)",
                "subtitle": "Capacité à récupérer le service dès le premier ballon",
                "metric_label": "FBSO%",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['immediate_sideout_pct']:.1f}%",
                        "extra": f"{r['wins']}V-{r['losses']}D",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in t_rows if x["immediate_sideout_pct"] is not None],
                        key=lambda x: -float(x["immediate_sideout_pct"]),
                    )[:lim]
                ],
            },
            {
                "id": "team_tm_rating",
                "title": "Équipes avec les meilleurs temps-morts (note /10, min. 5 TM)",
                "subtitle": "Inflexion positive entre tendance post et pré temps-mort",
                "metric_label": "Note TM",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['avg_timeout_rating']:.2f} /10",
                        "extra": f"{r['timeouts_called']} TM · {r['wins']}V-{r['losses']}D",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(
                        [
                            x
                            for x in t_rows
                            if x["avg_timeout_rating"] is not None and x["timeouts_called"] >= 5
                        ],
                        key=lambda x: (-float(x["avg_timeout_rating"]), -x["timeouts_called"]),
                    )[:lim]
                ],
            },
            {
                "id": "team_streak",
                "title": "Plus longues séries de victoires",
                "subtitle": "Victoires consécutives sur une saison",
                "metric_label": "Série V",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['best_win_streak']} V",
                        "extra": f"{r['wins']}V-{r['losses']}D ({r['win_pct'] or 0:.0f}%)",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(t_rows, key=lambda x: (-x["best_win_streak"], -x["wins"]))[:lim]
                    if r["best_win_streak"] > 0
                ],
            },
            {
                "id": "team_tiebreaks",
                "title": "Équipes reines du tie-break (5 sets)",
                "subtitle": "Plus grand nombre de matchs remportés au 5e set",
                "metric_label": "TB gagnés",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['tiebreaks_won']} V",
                        "extra": f"{r['tiebreaks_won']}/{r['tiebreaks_played']} TB · {r['wins']}V-{r['losses']}D",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(
                        t_rows,
                        key=lambda x: (
                            -x["tiebreaks_won"],
                            -(safe_pct(x["tiebreaks_won"], x["tiebreaks_played"]) or 0.0),
                        ),
                    )[:lim]
                    if r["tiebreaks_won"] > 0
                ],
            },
            {
                "id": "team_comebacks",
                "title": "Spécialistes des remontadas (0-2 → 3-2)",
                "subtitle": "Matchs renversés après avoir perdu les 2 premiers sets",
                "metric_label": "Remontées",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['comeback_matches']}",
                        "extra": f"{r['wins']}V-{r['losses']}D",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(t_rows, key=lambda x: (-x["comeback_matches"], -x["wins"]))[:lim]
                    if r["comeback_matches"] > 0
                ],
            },
            {
                "id": "team_pdiff",
                "title": "Plus forte domination (différentiel de points)",
                "subtitle": "Écart cumulé points marqués - points encaissés",
                "metric_label": "Diff pts",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['point_diff']:+d}",
                        "extra": f"{r['wins']}V-{r['losses']}D",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(t_rows, key=lambda x: -x["point_diff"])[:lim]
                ],
            },
            {
                "id": "team_roster_size",
                "title": "Effectifs les plus utilisés sur la saison",
                "subtitle": "Nombre de joueurs distincts entrés en jeu dans l'équipe",
                "metric_label": "Joueurs",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['unique_players_used']}",
                        "extra": f"{r['unique_players_listed']} inscrits · {r['matches_played']} M",
                        "route": f"/teams/{r['id']}",
                    }
                    for r in sorted(
                        t_rows,
                        key=lambda x: (-x["unique_players_used"], -x["unique_players_listed"]),
                    )[:lim]
                    if r["unique_players_used"] > 0
                ],
            },
        ]

    elif etype == "clubs":
        min_mj = min_sample if min_sample is not None else 10
        c_rows: list[dict[str, Any]] = []
        if season:
            stmt = (
                select(ClubSeasonStatisticsModel, ClubModel)
                .join(ClubModel, ClubSeasonStatisticsModel.club_id == ClubModel.id)
                .join(SeasonModel, ClubSeasonStatisticsModel.season_id == SeasonModel.id)
                .where(SeasonModel.code == season)
            )
            if entity_id is not None:
                stmt = stmt.where(ClubModel.league_id == entity_id)
            for css, c in session.execute(stmt).all():
                m = as_dict(css.metrics)
                c_rows.append(
                    {
                        "id": c.id,
                        "name": c.name,
                        "sub": f"{c.city or ''} ({normalize_department_code(c.department) or ''})",
                        "teams_count": css.teams_count,
                        "matches_played": css.matches_played,
                        "wins": css.wins,
                        "win_pct": m.get("win_pct"),
                        "break_point_pct": m.get("break_point_pct"),
                        "unique_players": css.unique_players or int(m.get("unique_players", 0) or 0),
                        "tiebreaks_won": int(m.get("tiebreaks_won", 0) or 0),
                    }
                )
        else:
            stmt = select(ClubStatisticsModel, ClubModel).join(ClubModel, ClubStatisticsModel.club_id == ClubModel.id)
            if entity_id is not None:
                stmt = stmt.where(ClubModel.league_id == entity_id)
            for cs, c in session.execute(stmt).all():
                m = as_dict(cs.metrics)
                c_rows.append(
                    {
                        "id": c.id,
                        "name": c.name,
                        "sub": f"{c.city or ''} ({normalize_department_code(c.department) or ''})",
                        "teams_count": cs.teams_count,
                        "matches_played": cs.matches_played,
                        "wins": cs.wins,
                        "win_pct": m.get("win_pct"),
                        "break_point_pct": m.get("break_point_pct"),
                        "unique_players": int(m.get("unique_players", 0) or 0),
                        "tiebreaks_won": int(m.get("tiebreaks_won", 0) or 0),
                    }
                )

        sections = [
            {
                "id": "club_size",
                "title": "Clubs les plus représentés (équipes engagées)",
                "subtitle": "Volume d'équipes en compétition",
                "metric_label": "Équipes",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['teams_count']}",
                        "extra": f"{r['matches_played']} M · {r['win_pct'] or 0:.0f}% V",
                        "route": f"/clubs/{r['id']}",
                    }
                    for r in sorted(c_rows, key=lambda x: (-x["teams_count"], -x["matches_played"]))[:lim]
                ],
            },
            {
                "id": "club_players",
                "title": "Plus grands viviers de joueurs (licenciés actifs)",
                "subtitle": "Nombre de joueurs distincts alignés sur les feuilles de match",
                "metric_label": "Joueurs",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['unique_players']}",
                        "extra": f"{r['teams_count']} éq. · {r['matches_played']} M",
                        "route": f"/clubs/{r['id']}",
                    }
                    for r in sorted(c_rows, key=lambda x: (-x["unique_players"], -x["matches_played"]))[:lim]
                    if r["unique_players"] > 0
                ],
            },
            {
                "id": "club_matches",
                "title": "Clubs les plus actifs (volume de matchs)",
                "subtitle": "Total de rencontres officielles disputées toutes équipes confondues",
                "metric_label": "Matchs",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['matches_played']} M",
                        "extra": f"{r['wins']} V ({r['win_pct'] or 0:.0f}%) · {r['teams_count']} éq.",
                        "route": f"/clubs/{r['id']}",
                    }
                    for r in sorted(c_rows, key=lambda x: (-x["matches_played"], -x["wins"]))[:lim]
                    if r["matches_played"] > 0
                ],
            },
            {
                "id": "club_win_pct",
                "title": f"Clubs les plus performants (% victoires, min. {min_mj} M)",
                "subtitle": "Taux de victoire global toutes équipes confondues",
                "metric_label": "Victoires %",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['win_pct']:.1f}%",
                        "extra": f"{r['wins']}/{r['matches_played']} M",
                        "route": f"/clubs/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in c_rows if x["matches_played"] >= min_mj and x["win_pct"] is not None],
                        key=lambda x: (-float(x["win_pct"]), -x["matches_played"]),
                    )[:lim]
                ],
            },
            {
                "id": "club_bp",
                "title": f"Meilleurs clubs au service (BP%, min. {min_mj} M)",
                "subtitle": "Efficacité collective au service sur l'ensemble du club",
                "metric_label": "BP%",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['break_point_pct']:.1f}%",
                        "extra": f"{r['matches_played']} M",
                        "route": f"/clubs/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in c_rows if x["matches_played"] >= min_mj and x["break_point_pct"] is not None],
                        key=lambda x: -float(x["break_point_pct"]),
                    )[:lim]
                ],
            },
            {
                "id": "club_tiebreaks",
                "title": "Clubs les plus solides en 5 sets",
                "subtitle": "Nombre cumulé de tie-breaks remportés par les équipes du club",
                "metric_label": "TB gagnés",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['tiebreaks_won']} V",
                        "extra": f"{r['matches_played']} M · {r['teams_count']} éq.",
                        "route": f"/clubs/{r['id']}",
                    }
                    for r in sorted(c_rows, key=lambda x: (-x["tiebreaks_won"], -x["wins"]))[:lim]
                    if r["tiebreaks_won"] > 0
                ],
            },
        ]

    elif etype == "coaches":
        min_mj = min_sample if min_sample is not None else 5
        has_scope = any([season, gen_enum, cat_enum, div_enum, entity_id is not None])
        co_rows: list[dict[str, Any]] = []
        if not has_scope:
            for ccs, per in session.execute(
                select(CoachCareerStatisticsModel, PersonModel).join(
                    PersonModel, CoachCareerStatisticsModel.person_id == PersonModel.id
                )
            ).all():
                m = as_dict(ccs.metrics)
                co_rows.append(
                    {
                        "id": per.id,
                        "name": per.full_name,
                        "sub": per.licence or "",
                        "matches_coached": ccs.matches_coached,
                        "wins": ccs.wins,
                        "losses": ccs.losses,
                        "win_pct": m.get("win_pct"),
                        "timeouts_called": ccs.timeouts_called,
                        "timeouts_effective": ccs.timeouts_effective,
                        "timeout_efficiency_pct": m.get("timeout_efficiency_pct"),
                        "avg_timeout_rating": m.get("avg_timeout_rating"),
                        "timeout_rating_count": int(m.get("timeout_rating_count", 0) or 0),
                        "tiebreaks_won": ccs.tiebreaks_won,
                        "tiebreaks_played": ccs.tiebreaks_played,
                        "substitutions_made": ccs.substitutions_made,
                    }
                )
        else:
            stmt = (
                select(CoachSeasonStatisticsModel, PersonModel, ClubModel.name)
                .join(PersonModel, CoachSeasonStatisticsModel.person_id == PersonModel.id)
                .join(SeasonModel, CoachSeasonStatisticsModel.season_id == SeasonModel.id)
                .join(TeamSeasonModel, CoachSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
                .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
                .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            )
            if season:
                stmt = stmt.where(SeasonModel.code == season)
            if gen_enum:
                stmt = stmt.where(PoolModel.gender == gen_enum)
            if cat_enum:
                stmt = stmt.where(PoolModel.category == cat_enum)
            if div_enum:
                stmt = stmt.where(PoolModel.division == div_enum)
            if entity_id is not None:
                stmt = stmt.where(PoolModel.organizer_id == entity_id)

            c_acc: dict[int, dict[str, Any]] = {}
            for css, per, cname in session.execute(stmt).all():
                sm = as_dict(css.metrics)
                cur = c_acc.setdefault(
                    per.id,
                    {
                        "id": per.id,
                        "name": per.full_name,
                        "sub": cname or per.licence or "",
                        "matches_coached": 0,
                        "wins": 0,
                        "losses": 0,
                        "timeouts_called": 0,
                        "timeouts_effective": 0,
                        "timeout_rating_sum": 0.0,
                        "timeout_rating_count": 0,
                        "tiebreaks_won": 0,
                        "tiebreaks_played": 0,
                        "substitutions_made": 0,
                    },
                )
                cur["matches_coached"] += css.matches_coached
                cur["wins"] += css.wins
                cur["losses"] += css.losses
                cur["timeouts_called"] += css.timeouts_called
                cur["timeouts_effective"] += css.timeouts_effective
                cur["timeout_rating_sum"] += float(sm.get("timeout_rating_sum", 0.0) or 0.0)
                cur["timeout_rating_count"] += int(sm.get("timeout_rating_count", 0) or 0)
                cur["tiebreaks_won"] += css.tiebreaks_won
                cur["tiebreaks_played"] += css.tiebreaks_played
                cur["substitutions_made"] += css.substitutions_made
            for v in c_acc.values():
                v["win_pct"] = safe_pct(v["wins"], v["matches_coached"])
                v["timeout_efficiency_pct"] = safe_pct(v["timeouts_effective"], v["timeouts_called"])
                v["avg_timeout_rating"] = (
                    round(v["timeout_rating_sum"] / v["timeout_rating_count"], 2)
                    if v["timeout_rating_count"] > 0
                    else None
                )
                co_rows.append(v)

        sections = [
            {
                "id": "coach_active",
                "title": "Coachs les plus actifs",
                "subtitle": "Nombre total de matchs dirigés sur le banc",
                "metric_label": "Matchs",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['matches_coached']}",
                        "extra": f"{r['wins']}V-{r['losses']}D ({r['win_pct'] or 0:.0f}%)",
                        "route": f"/coaches/{r['id']}",
                    }
                    for r in sorted(co_rows, key=lambda x: (-x["matches_coached"], -x["wins"]))[:lim]
                ],
            },
            {
                "id": "coach_win",
                "title": f"Coachs au meilleur taux de victoire (min. {min_mj} M)",
                "subtitle": "Pourcentage de matchs remportés sur le banc",
                "metric_label": "Victoires %",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['win_pct']:.1f}%",
                        "extra": f"{r['wins']}V-{r['losses']}D",
                        "route": f"/coaches/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in co_rows if x["matches_coached"] >= min_mj and x["win_pct"] is not None],
                        key=lambda x: (-float(x["win_pct"]), -x["matches_coached"]),
                    )[:lim]
                ],
            },
            {
                "id": "coach_tm_rating",
                "title": "Meilleurs notes de temps-morts (note /10, min. 5 TM)",
                "subtitle": "Inflexion moyenne des séries entre pré et post temps-mort",
                "metric_label": "Note TM",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['avg_timeout_rating']:.2f} /10",
                        "extra": f"{r['timeout_rating_count']} TM notés · {r['matches_coached']} M",
                        "route": f"/coaches/{r['id']}",
                    }
                    for r in sorted(
                        [
                            x
                            for x in co_rows
                            if x["avg_timeout_rating"] is not None and x["timeout_rating_count"] >= 5
                        ],
                        key=lambda x: (-float(x["avg_timeout_rating"]), -x["timeout_rating_count"]),
                    )[:lim]
                ],
            },
            {
                "id": "coach_tm",
                "title": "Rois du temps-mort (coup d'arrêt immédiat, min. 10 TM)",
                "subtitle": "Part des temps-morts provoquant immédiatement une perte de service adverse",
                "metric_label": "Eff. TM %",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['timeout_efficiency_pct']:.1f}%",
                        "extra": f"{r['timeouts_effective']}/{r['timeouts_called']} TM",
                        "route": f"/coaches/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in co_rows if x["timeouts_called"] >= 10 and x["timeout_efficiency_pct"] is not None],
                        key=lambda x: (-float(x["timeout_efficiency_pct"]), -x["timeouts_called"]),
                    )[:lim]
                ],
            },
            {
                "id": "coach_5sets",
                "title": "Maîtres des tie-breaks (5 sets)",
                "subtitle": "Coachs ayant remporté le plus de matchs décisifs au 5e set",
                "metric_label": "TB gagnés",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['tiebreaks_won']} V",
                        "extra": f"{r['tiebreaks_won']}/{r['tiebreaks_played']} TB · {r['matches_coached']} M",
                        "route": f"/coaches/{r['id']}",
                    }
                    for r in sorted(
                        co_rows,
                        key=lambda x: (
                            -x["tiebreaks_won"],
                            -(safe_pct(x["tiebreaks_won"], x["tiebreaks_played"]) or 0.0),
                        ),
                    )[:lim]
                    if r["tiebreaks_won"] > 0
                ],
            },
            {
                "id": "coach_subs",
                "title": "Gestion active du banc (changements)",
                "subtitle": "Nombre cumulé de remplacements opérés",
                "metric_label": "Rempl.",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['substitutions_made']}",
                        "extra": f"{r['matches_coached']} M · {r['timeouts_called']} TM",
                        "route": f"/coaches/{r['id']}",
                    }
                    for r in sorted(co_rows, key=lambda x: (-x["substitutions_made"], -x["matches_coached"]))[:lim]
                    if r["substitutions_made"] > 0
                ],
            },
        ]

    elif etype == "referees":
        min_mj = min_sample if min_sample is not None else 5
        has_fine_scope = any([gen_enum, cat_enum, div_enum, entity_id is not None])
        rf_rows: list[dict[str, Any]] = []
        if not season and not has_fine_scope:
            for rcs, per in session.execute(
                select(RefereeCareerStatisticsModel, PersonModel).join(
                    PersonModel, RefereeCareerStatisticsModel.person_id == PersonModel.id
                )
            ).all():
                m = as_dict(rcs.metrics)
                rf_rows.append(
                    {
                        "id": per.id,
                        "name": per.full_name,
                        "sub": per.licence or "",
                        "matches_officiated": rcs.matches_officiated,
                        "matches_first_ref": rcs.matches_first_ref,
                        "five_set_matches": rcs.five_set_matches,
                        "tiebreak_pct": m.get("tiebreak_pct"),
                        "total_duration_minutes": rcs.total_duration_minutes,
                        "avg_duration_minutes": m.get("avg_duration_minutes"),
                        "sanctions_issued": rcs.sanctions_issued,
                    }
                )
        elif season and not has_fine_scope:
            for rss, per in session.execute(
                select(RefereeSeasonStatisticsModel, PersonModel)
                .join(PersonModel, RefereeSeasonStatisticsModel.person_id == PersonModel.id)
                .join(SeasonModel, RefereeSeasonStatisticsModel.season_id == SeasonModel.id)
                .where(SeasonModel.code == season)
            ).all():
                m = as_dict(rss.metrics)
                rf_rows.append(
                    {
                        "id": per.id,
                        "name": per.full_name,
                        "sub": per.licence or "",
                        "matches_officiated": rss.matches_officiated,
                        "matches_first_ref": rss.matches_first_ref,
                        "five_set_matches": rss.five_set_matches,
                        "tiebreak_pct": m.get("tiebreak_pct"),
                        "total_duration_minutes": rss.total_duration_minutes,
                        "avg_duration_minutes": m.get("avg_duration_minutes"),
                        "sanctions_issued": rss.sanctions_issued,
                    }
                )
        else:
            r_stmt = (
                select(
                    MatchRefereeModel.person_id,
                    MatchRefereeModel.role,
                    MatchModel.id,
                    MatchModel.duration_minutes,
                    MatchModel.home_sets,
                    MatchModel.away_sets,
                    PersonModel.full_name,
                    PersonModel.licence,
                )
                .join(PersonModel, MatchRefereeModel.person_id == PersonModel.id)
                .join(MatchModel, MatchRefereeModel.match_id == MatchModel.id)
                .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
                .join(PoolModel, MatchModel.pool_id == PoolModel.id)
                .where(MatchModel.status == MatchStatus.PLAYED)
            )
            if season:
                r_stmt = r_stmt.where(SeasonModel.code == season)
            if gen_enum:
                r_stmt = r_stmt.where(PoolModel.gender == gen_enum)
            if cat_enum:
                r_stmt = r_stmt.where(PoolModel.category == cat_enum)
            if div_enum:
                r_stmt = r_stmt.where(PoolModel.division == div_enum)
            if entity_id is not None:
                r_stmt = r_stmt.where(MatchModel.organizer_id == entity_id)

            r_acc: dict[int, dict[str, Any]] = {}
            seen_rm: set[tuple[int, int]] = set()
            for pid, role, mid, dur, hs, aw, fname, lic in session.execute(r_stmt).all():
                cur = r_acc.setdefault(
                    pid,
                    {
                        "id": pid,
                        "name": fname,
                        "sub": lic or "",
                        "matches_officiated": 0,
                        "matches_first_ref": 0,
                        "five_set_matches": 0,
                        "total_duration_minutes": 0,
                        "sanctions_issued": 0,
                    },
                )
                if (pid, mid) not in seen_rm:
                    seen_rm.add((pid, mid))
                    cur["matches_officiated"] += 1
                    if hs + aw == 5:
                        cur["five_set_matches"] += 1
                    if dur and 0 < dur <= 300:
                        cur["total_duration_minutes"] += int(dur)
                if role and role.value == "FIRST":
                    cur["matches_first_ref"] += 1
            for v in r_acc.values():
                v["tiebreak_pct"] = safe_pct(v["five_set_matches"], v["matches_officiated"])
                v["avg_duration_minutes"] = (
                    round(v["total_duration_minutes"] / v["matches_officiated"], 1)
                    if v["matches_officiated"] > 0 and v["total_duration_minutes"] > 0
                    else None
                )
                rf_rows.append(v)

        sections = [
            {
                "id": "ref_active",
                "title": "Arbitres et officiels les plus sollicités",
                "subtitle": "Total de matchs officiés (1er, 2e arbitre ou marqueur)",
                "metric_label": "Matchs",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['matches_officiated']}",
                        "extra": f"{r['matches_first_ref']} en 1er · {r['five_set_matches']} tie-breaks",
                        "route": f"/referees/{r['id']}",
                    }
                    for r in sorted(rf_rows, key=lambda x: (-x["matches_officiated"], -x["matches_first_ref"]))[:lim]
                ],
            },
            {
                "id": "ref_first",
                "title": "Premiers arbitres les plus actifs",
                "subtitle": "Matchs dirigés depuis la chaise de 1er arbitre",
                "metric_label": "1er arbitre",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['matches_first_ref']} M",
                        "extra": f"{r['matches_officiated']} M au total",
                        "route": f"/referees/{r['id']}",
                    }
                    for r in sorted(rf_rows, key=lambda x: (-x["matches_first_ref"], -x["matches_officiated"]))[:lim]
                    if r["matches_first_ref"] > 0
                ],
            },
            {
                "id": "ref_5sets",
                "title": f"Spécialistes des matchs en 5 sets (min. {min_mj} M)",
                "subtitle": "Plus forte proportion de matchs poussés au tie-break",
                "metric_label": "% 5 sets",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['tiebreak_pct']:.1f}%",
                        "extra": f"{r['five_set_matches']}/{r['matches_officiated']} M",
                        "route": f"/referees/{r['id']}",
                    }
                    for r in sorted(
                        [x for x in rf_rows if x["matches_officiated"] >= min_mj and x["tiebreak_pct"] is not None],
                        key=lambda x: (-float(x["tiebreak_pct"]), -x["matches_officiated"]),
                    )[:lim]
                ],
            },
            {
                "id": "ref_duration",
                "title": "Heures cumulées au sifflet / à la table",
                "subtitle": "Temps total d'arbitrage enregistré sur les feuilles de match",
                "metric_label": "Durée tot.",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": _fmt_minutes(r["total_duration_minutes"]),
                        "extra": f"{r['matches_officiated']} M · moy. {r['avg_duration_minutes'] or 0:.0f} min",
                        "route": f"/referees/{r['id']}",
                    }
                    for r in sorted(
                        rf_rows,
                        key=lambda x: (-x["total_duration_minutes"], -x["matches_officiated"]),
                    )[:lim]
                    if r["total_duration_minutes"] > 0
                ],
            },
            {
                "id": "ref_sanctions",
                "title": "Discipline (sanctions officielles enregistrées)",
                "subtitle": "Nombre de cartons et sanctions consignés lors des matchs officiés",
                "metric_label": "Sanctions",
                "rows": [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "sub": r["sub"],
                        "value": f"{r['sanctions_issued']}",
                        "extra": f"{r['matches_officiated']} M officiés",
                        "route": f"/referees/{r['id']}",
                    }
                    for r in sorted(rf_rows, key=lambda x: (-x["sanctions_issued"], -x["matches_officiated"]))[:lim]
                    if r["sanctions_issued"] > 0
                ],
            },
        ]

    # Hide secondary empty sections while preserving at least the first primary section.
    if len(sections) > 1:
        non_empty = [s for s in sections if s["rows"]]
        sections = non_empty if non_empty else [sections[0]]

    return {
        "entity_type": etype,
        "sections": sections,
    }


def _venue_fallback_depts(session: Session) -> dict[int, str]:
    """Infer department codes for venues lacking postal_code via their resident/hosting clubs."""
    fallback: dict[int, str] = {}
    for vid, c_dept, c_code, c_city in session.execute(
        select(MatchModel.venue_id, ClubModel.department, ClubModel.code_ffvb, ClubModel.city)
        .join(TeamSeasonModel, MatchModel.home_team_id == TeamSeasonModel.id)
        .join(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .where(MatchModel.venue_id.is_not(None))
        .distinct()
    ).all():
        if vid is None or vid in fallback:
            continue
        resolved = resolve_club_department(c_dept, code_ffvb=c_code, city=c_city)
        if resolved:
            fallback[vid] = resolved
    return fallback


def _build_overseas_breakdown(by_dept: dict[str, dict[str, Any]], count_key: str) -> list[dict[str, Any]]:
    """Build sorted list of overseas territories with item counts and camera coordinates."""
    out: list[dict[str, Any]] = []
    for t in OVERSEAS_TERRITORIES:
        code = str(t["code"])
        dept_entry = by_dept.get(code)
        cnt = int(dept_entry[count_key]) if dept_entry else 0
        out.append(
            {
                "code": code,
                "name": t["name"],
                "lat": t["lat"],
                "lng": t["lng"],
                "zoom": t["zoom"],
                "count": cnt,
            }
        )
    out.sort(key=lambda item: (-int(item["count"]), str(item["code"])))
    return out


def get_clubs_map_data(
    session: Session,
    *,
    season: str | None = None,
    entity_id: int | None = None,
    department: str | None = None,
    region: str | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    q: str | None = None,
    include_venues: bool = False,
    territory: str = "all",
) -> dict[str, Any]:
    """Return geospatial club markers, department/region summaries, and optional venues for the interactive map."""
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)
    norm_dept = normalize_department_code(department)
    terr = (territory or "all").strip().lower()

    clubs = list(
        session.scalars(
            select(ClubModel).options(
                selectinload(ClubModel.league), selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD)
            )
        ).all()
    )
    overall_stats = {cs.club_id: cs for cs in session.scalars(select(ClubStatisticsModel)).all()}

    season_stats: dict[int, ClubSeasonStatisticsModel] = {}
    if season:
        for css in session.scalars(
            select(ClubSeasonStatisticsModel)
            .join(SeasonModel, ClubSeasonStatisticsModel.season_id == SeasonModel.id)
            .where(SeasonModel.code == season)
        ):
            season_stats[css.club_id] = css

    ts_stmt = (
        select(
            TeamSeasonModel.club_id,
            PoolModel.division,
            PoolModel.category,
            PoolModel.gender,
            TeamSeasonModel.home_venue_id,
        )
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .where(TeamSeasonModel.club_id.is_not(None))
    )
    if season:
        ts_stmt = ts_stmt.where(SeasonModel.code == season)

    club_divs: dict[int, set[str]] = defaultdict(set)
    club_cats: dict[int, set[str]] = defaultdict(set)
    club_gens: dict[int, set[str]] = defaultdict(set)
    club_venues: dict[int, Counter[int]] = defaultdict(Counter)
    club_filtered_teams: dict[int, int] = defaultdict(int)
    for cid, d, cat, g, hvid in session.execute(ts_stmt).all():
        if cid is None:
            continue
        club_divs[cid].add(d.value)
        club_cats[cid].add(cat.value)
        club_gens[cid].add(g.value)
        if hvid is not None:
            club_venues[cid][hvid] += 1
        if div_enum and d != div_enum:
            continue
        if cat_enum and cat != cat_enum:
            continue
        if gen_enum and g != gen_enum:
            continue
        club_filtered_teams[cid] += 1

    venue_names = dict(session.execute(select(VenueModel.id, VenueModel.name)).all())

    has_team_filter = any([season, div_enum, cat_enum, gen_enum])
    q_norm = q.strip().upper() if q and q.strip() else None

    markers: list[dict[str, Any]] = []
    by_department: dict[str, dict[str, Any]] = {}
    by_region: dict[str, dict[str, Any]] = {}
    exact_count = 0
    fallback_count = 0
    metropole_count = 0
    outre_mer_count = 0

    for c in clubs:
        if entity_id is not None and c.league_id != entity_id:
            continue
        addr = c.address
        c_dept = resolve_club_department(
            c.department,
            code_ffvb=c.code_ffvb,
            city=c.city or (addr.city if addr else None),
            postal_code=addr.postal_code if addr else None,
        )
        if norm_dept and c_dept != norm_dept:
            continue
        is_om = is_overseas_department(c_dept)
        if terr == "metropole" and is_om:
            continue
        if terr == "outre_mer" and not is_om:
            continue
        c_reg = resolve_region(c_dept, c.league.code_ffvb if c.league else None) or "Autre"
        if region and c_reg != region:
            continue
        if has_team_filter and club_filtered_teams.get(c.id, 0) == 0:
            continue
        if (
            q_norm
            and q_norm not in c.name.upper()
            and q_norm not in (c.city or "").upper()
            and q_norm not in c.code_ffvb.upper()
        ):
            continue

        lat, lng, prec = resolve_coordinates(
            latitude=addr.latitude if addr else None,
            longitude=addr.longitude if addr else None,
            department=c_dept,
            city=c.city or (addr.city if addr else None),
            seed_key=f"club:{c.code_ffvb}",
        )
        if lat is None or lng is None:
            continue
        if prec == "exact":
            exact_count += 1
        else:
            fallback_count += 1
        if is_om:
            outre_mer_count += 1
        else:
            metropole_count += 1

        ov = overall_stats.get(c.id)
        ss = season_stats.get(c.id) if season else None
        if season and ss is not None:
            teams_cnt = club_filtered_teams.get(c.id, ss.teams_count)
            matches_played = ss.matches_played
            wins = ss.wins
            win_pct = as_dict(ss.metrics).get("win_pct")
            unique_players = ss.unique_players
        elif ov is not None:
            teams_cnt = club_filtered_teams.get(c.id, ov.teams_count) if has_team_filter else ov.teams_count
            matches_played = ov.matches_played
            wins = ov.wins
            win_pct = as_dict(ov.metrics).get("win_pct")
            unique_players = None
        else:
            teams_cnt = club_filtered_teams.get(c.id, 0)
            matches_played = 0
            wins = 0
            win_pct = None
            unique_players = None

        d_info = department_info(c_dept)
        v_counter = club_venues.get(c.id)
        primary_vid = v_counter.most_common(1)[0][0] if v_counter else None

        markers.append(
            {
                "id": c.id,
                "code_ffvb": c.code_ffvb,
                "name": c.name,
                "city": c.city or (addr.city if addr else None),
                "department": c_dept,
                "department_name": d_info.name if d_info else None,
                "region": c_reg,
                "is_overseas": is_om,
                "league_id": c.league_id,
                "league": c.league.name if c.league else None,
                "primary_venue_id": primary_vid,
                "primary_venue_name": venue_names.get(primary_vid) if primary_vid else None,
                "venues_count": len(v_counter) if v_counter else 0,
                "latitude": lat,
                "longitude": lng,
                "precision": prec,
                "colors": parse_club_colors(c.colors),
                "teams_count": teams_cnt,
                "unique_players": unique_players,
                "matches_played": matches_played,
                "wins": wins,
                "win_pct": win_pct,
                "divisions": sorted(club_divs.get(c.id, set())),
                "categories": sorted(club_cats.get(c.id, set())),
                "genders": sorted(club_gens.get(c.id, set())),
            }
        )

        if c_dept:
            d_agg = by_department.setdefault(
                c_dept,
                {
                    "code": c_dept,
                    "name": d_info.name if d_info else f"Dép. {c_dept}",
                    "region": c_reg,
                    "is_overseas": is_om,
                    "lat": d_info.lat if d_info else lat,
                    "lng": d_info.lng if d_info else lng,
                    "clubs_count": 0,
                    "teams_count": 0,
                    "matches_played": 0,
                },
            )
            d_agg["clubs_count"] += 1
            d_agg["teams_count"] += teams_cnt
            d_agg["matches_played"] += matches_played

        r_agg = by_region.setdefault(
            c_reg,
            {"region": c_reg, "clubs_count": 0, "teams_count": 0, "matches_played": 0},
        )
        r_agg["clubs_count"] += 1
        r_agg["teams_count"] += teams_cnt
        r_agg["matches_played"] += matches_played

    venues_out: list[dict[str, Any]] = []
    if include_venues:
        v_counts = dict(
            session.execute(
                select(MatchModel.venue_id, func.count(MatchModel.id))
                .where(MatchModel.venue_id.is_not(None))
                .group_by(MatchModel.venue_id)
            ).all()
        )
        for v in session.scalars(
            select(VenueModel).options(SAFE_VENUE_LOAD, selectinload(VenueModel.address).options(SAFE_ADDRESS_LOAD))
        ).all():
            v_dept = resolve_venue_department(
                v.address.department if v.address else None,
                postal_code=v.postal_code,
                city=v.city,
            )
            if norm_dept and v_dept != norm_dept:
                continue
            v_om = is_overseas_department(v_dept)
            if terr == "metropole" and v_om:
                continue
            if terr == "outre_mer" and not v_om:
                continue
            v_reg = resolve_region(v_dept, None)
            if region and v_reg != region:
                continue
            v_lat, v_lng, v_prec = resolve_coordinates(
                latitude=v.latitude,
                longitude=v.longitude,
                department=v_dept,
                city=v.city,
                seed_key=f"venue:{v.id}",
            )
            if v_lat is None or v_lng is None:
                continue
            v_d_info = department_info(v_dept)
            venues_out.append(
                {
                    "id": v.id,
                    "name": v.name,
                    "city": v.city,
                    "postal_code": v.postal_code,
                    "department": v_dept,
                    "department_name": v_d_info.name if v_d_info else None,
                    "region": v_reg,
                    "is_overseas": v_om,
                    "latitude": v_lat,
                    "longitude": v_lng,
                    "precision": v_prec,
                    "matches_count": int(v_counts.get(v.id, 0) or 0),
                }
            )

    return {
        "clubs": markers,
        "venues": venues_out,
        "departments": sorted(by_department.values(), key=lambda d: -d["clubs_count"]),
        "regions": sorted(by_region.values(), key=lambda r: -r["clubs_count"]),
        "overseas_territories": _build_overseas_breakdown(by_department, "clubs_count"),
        "summary": {
            "total_clubs": len(markers),
            "total_teams": sum(m["teams_count"] for m in markers),
            "total_matches": sum(m["matches_played"] for m in markers),
            "exact_geocoded": exact_count,
            "centroid_fallback": fallback_count,
            "total_departments": len(by_department),
            "metropole_count": metropole_count,
            "outre_mer_count": outre_mer_count,
        },
    }


def get_venues_map_data(
    session: Session,
    *,
    season: str | None = None,
    entity_id: int | None = None,
    department: str | None = None,
    region: str | None = None,
    division: str | None = None,
    gender: str | None = None,
    q: str | None = None,
    min_matches: int = 0,
    territory: str = "all",
) -> dict[str, Any]:
    """Return geospatial venue/gymnasium markers with match activity, home win %, and resident clubs."""
    div_enum = parse_enum_param(Division, division)
    gen_enum = parse_enum_param(Gender, gender)
    norm_dept = normalize_department_code(department)
    terr = (territory or "all").strip().lower()
    q_norm = q.strip().upper() if q and q.strip() else None

    # Aggregate matches hosted per venue under optional scope filters
    m_stmt = (
        select(
            MatchModel.venue_id,
            MatchModel.status,
            MatchModel.winner_team_id,
            MatchModel.home_team_id,
            MatchModel.duration_minutes,
        )
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .where(MatchModel.venue_id.is_not(None))
    )
    if season:
        m_stmt = m_stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        m_stmt = m_stmt.where(MatchModel.organizer_id == entity_id)
    if div_enum:
        m_stmt = m_stmt.where(PoolModel.division == div_enum)
    if gen_enum:
        m_stmt = m_stmt.where(PoolModel.gender == gen_enum)

    has_match_scope = any([season, entity_id is not None, div_enum, gen_enum])
    v_total: dict[int, int] = defaultdict(int)
    v_played: dict[int, int] = defaultdict(int)
    v_home_wins: dict[int, int] = defaultdict(int)
    v_durs: dict[int, list[int]] = defaultdict(list)

    for vid, status, winner_id, home_id, dur in session.execute(m_stmt).all():
        if vid is None:
            continue
        v_total[vid] += 1
        if status == MatchStatus.PLAYED:
            v_played[vid] += 1
            if winner_id is not None and winner_id == home_id:
                v_home_wins[vid] += 1
            if dur and 20 <= dur <= 260:
                v_durs[vid].append(dur)

    # Resident clubs per venue
    res_stmt = (
        select(
            TeamSeasonModel.home_venue_id,
            ClubModel.id,
            ClubModel.name,
            ClubModel.colors,
        )
        .join(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .where(TeamSeasonModel.home_venue_id.is_not(None))
        .distinct()
    )
    v_clubs: dict[int, list[dict[str, Any]]] = defaultdict(list)
    v_club_seen: dict[int, set[int]] = defaultdict(set)
    for hvid, cid, cname, ccolors in session.execute(res_stmt).all():
        if hvid is None or cid in v_club_seen[hvid]:
            continue
        v_club_seen[hvid].add(cid)
        v_clubs[hvid].append({"id": cid, "name": cname, "colors": parse_club_colors(ccolors)})

    venues = list(
        session.scalars(
            select(VenueModel).options(SAFE_VENUE_LOAD, selectinload(VenueModel.address).options(SAFE_ADDRESS_LOAD))
        ).all()
    )
    venue_fallback_dept = _venue_fallback_depts(session)

    markers: list[dict[str, Any]] = []
    by_department: dict[str, dict[str, Any]] = {}
    by_region: dict[str, dict[str, Any]] = {}
    exact_count = 0
    fallback_count = 0
    metropole_count = 0
    outre_mer_count = 0

    for v in venues:
        mc = v_total.get(v.id, 0)
        if has_match_scope and mc == 0:
            continue
        if mc < min_matches:
            continue

        v_dept = resolve_venue_department(
            (v.address.department if v.address else None) or venue_fallback_dept.get(v.id),
            postal_code=v.postal_code,
            city=v.city,
        )
        if norm_dept and v_dept != norm_dept:
            continue
        is_om = is_overseas_department(v_dept)
        if terr == "metropole" and is_om:
            continue
        if terr == "outre_mer" and not is_om:
            continue
        v_reg = resolve_region(v_dept, None) or "Autre"
        if region and v_reg != region:
            continue

        if (
            q_norm
            and q_norm not in v.name.upper()
            and q_norm not in (v.city or "").upper()
            and q_norm not in (v.postal_code or "").upper()
        ):
            continue

        v_lat, v_lng, v_prec = resolve_coordinates(
            latitude=v.latitude,
            longitude=v.longitude,
            department=v_dept,
            city=v.city,
            seed_key=f"venue:{v.id}",
        )
        if v_lat is None or v_lng is None:
            continue

        if v_prec == "exact":
            exact_count += 1
        else:
            fallback_count += 1
        if is_om:
            outre_mer_count += 1
        else:
            metropole_count += 1

        played = v_played.get(v.id, 0)
        hw = v_home_wins.get(v.id, 0)
        durs = v_durs.get(v.id, [])
        d_info = department_info(v_dept)

        markers.append(
            {
                "id": v.id,
                "name": v.name,
                "city": v.city,
                "postal_code": v.postal_code,
                "department": v_dept,
                "department_name": d_info.name if d_info else None,
                "region": v_reg,
                "is_overseas": is_om,
                "surface": v.surface,
                "capacity": v.capacity,
                "transport": v.transport,
                "latitude": v_lat,
                "longitude": v_lng,
                "precision": v_prec,
                "matches_count": mc,
                "matches_played": played,
                "home_win_pct": safe_pct(hw, played),
                "avg_duration_minutes": safe_div(sum(durs), len(durs), 1),
                "resident_clubs": v_clubs.get(v.id, [])[:4],
                "resident_clubs_count": len(v_clubs.get(v.id, [])),
            }
        )

        if v_dept:
            d_agg = by_department.setdefault(
                v_dept,
                {
                    "code": v_dept,
                    "name": d_info.name if d_info else f"Dép. {v_dept}",
                    "region": v_reg,
                    "is_overseas": is_om,
                    "lat": d_info.lat if d_info else v_lat,
                    "lng": d_info.lng if d_info else v_lng,
                    "venues_count": 0,
                    "matches_count": 0,
                },
            )
            d_agg["venues_count"] += 1
            d_agg["matches_count"] += mc

        r_agg = by_region.setdefault(
            v_reg,
            {"region": v_reg, "venues_count": 0, "matches_count": 0},
        )
        r_agg["venues_count"] += 1
        r_agg["matches_count"] += mc

    markers.sort(key=lambda item: (-int(item["matches_count"]), str(item["name"])))

    return {
        "venues": markers,
        "departments": sorted(by_department.values(), key=lambda d: -d["venues_count"]),
        "regions": sorted(by_region.values(), key=lambda r: -r["venues_count"]),
        "overseas_territories": _build_overseas_breakdown(by_department, "venues_count"),
        "summary": {
            "total_venues": len(markers),
            "total_matches": sum(m["matches_count"] for m in markers),
            "exact_geocoded": exact_count,
            "centroid_fallback": fallback_count,
            "total_departments": len(by_department),
            "metropole_count": metropole_count,
            "outre_mer_count": outre_mer_count,
        },
    }


def get_matches_map_data(
    session: Session,
    *,
    season: str | None = None,
    entity_id: int | None = None,
    department: str | None = None,
    region: str | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    status: str | None = None,
    has_fdme: bool | None = None,
    tiebreak_only: bool = False,
    comeback_only: bool = False,
    q: str | None = None,
    territory: str = "all",
    limit: int = 2000,
) -> dict[str, Any]:
    """Return geospatial match markers with result-coded categories, travel distance, and entity links."""
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)
    st_enum = parse_enum_param(MatchStatus, status)
    norm_dept = normalize_department_code(department)
    terr = (territory or "all").strip().lower()
    safe_limit = max(50, min(limit, 4000))

    # 1. Preload venue & club geospatial lookups in memory for instant resolution
    venue_fallback_dept = _venue_fallback_depts(session)
    venue_geo: dict[int, dict[str, Any]] = {}
    for v in session.scalars(
        select(VenueModel).options(SAFE_VENUE_LOAD, selectinload(VenueModel.address).options(SAFE_ADDRESS_LOAD))
    ).all():
        v_dept = resolve_venue_department(
            (v.address.department if v.address else None) or venue_fallback_dept.get(v.id),
            postal_code=v.postal_code,
            city=v.city,
        )
        v_lat, v_lng, v_prec = resolve_coordinates(
            latitude=v.latitude,
            longitude=v.longitude,
            department=v_dept,
            city=v.city,
            seed_key=f"venue:{v.id}",
        )
        if v_lat is not None and v_lng is not None:
            v_reg = resolve_region(v_dept, None) or "Autre"
            venue_geo[v.id] = {
                "name": v.name,
                "city": v.city,
                "dept": v_dept,
                "region": v_reg,
                "is_overseas": is_overseas_department(v_dept),
                "lat": v_lat,
                "lng": v_lng,
                "precision": v_prec,
            }

    club_geo: dict[int, dict[str, Any]] = {}
    for c in session.scalars(
        select(ClubModel).options(
            selectinload(ClubModel.league), selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD)
        )
    ).all():
        addr = c.address
        c_dept = resolve_club_department(
            c.department,
            code_ffvb=c.code_ffvb,
            city=c.city or (addr.city if addr else None),
            postal_code=addr.postal_code if addr else None,
        )
        c_lat, c_lng, c_prec = resolve_coordinates(
            latitude=addr.latitude if addr else None,
            longitude=addr.longitude if addr else None,
            department=c_dept,
            city=c.city or (addr.city if addr else None),
            seed_key=f"club:{c.code_ffvb}",
        )
        c_reg = resolve_region(c_dept, c.league.code_ffvb if c.league else None) or "Autre"
        club_geo[c.id] = {
            "name": c.name,
            "city": c.city or (addr.city if addr else None),
            "dept": c_dept,
            "region": c_reg,
            "is_overseas": is_overseas_department(c_dept),
            "lat": c_lat,
            "lng": c_lng,
            "precision": c_prec,
            "colors": parse_club_colors(c.colors),
        }

    def _matches_geo_filter(info: dict[str, Any]) -> bool:
        if norm_dept and info["dept"] != norm_dept:
            return False
        if region and info["region"] != region:
            return False
        if terr == "outre_mer":
            return bool(info["is_overseas"])
        if terr == "metropole":
            return not bool(info["is_overseas"])
        return True

    # Pre-compute matching venue_ids & club_ids if geographic filters are active
    matching_venue_ids: set[int] | None = None
    matching_club_ids: set[int] | None = None
    if norm_dept or region or terr in {"metropole", "outre_mer"}:
        matching_venue_ids = {vid for vid, info in venue_geo.items() if _matches_geo_filter(info)}
        matching_club_ids = {
            cid for cid, info in club_geo.items() if info["lat"] is not None and _matches_geo_filter(info)
        }

    home_ts = aliased(TeamSeasonModel)
    away_ts = aliased(TeamSeasonModel)

    base_stmt = (
        select(
            MatchModel.id,
            MatchModel.code,
            MatchModel.scheduled_date,
            MatchModel.scheduled_time,
            MatchModel.status,
            MatchModel.has_fdme,
            MatchModel.home_sets,
            MatchModel.away_sets,
            MatchModel.winner_team_id,
            MatchModel.home_team_id,
            MatchModel.away_team_id,
            MatchModel.venue_id,
            MatchModel.duration_minutes,
            SeasonModel.code,
            PoolModel.id,
            PoolModel.code,
            PoolModel.division,
            PoolModel.category,
            PoolModel.gender,
            MatchStatisticsModel.tiebreak_played,
            MatchStatisticsModel.comeback_match,
            MatchStatisticsModel.lead_changes,
            MatchStatisticsModel.total_rallies,
            home_ts.name,
            home_ts.club_id,
            away_ts.name,
            away_ts.club_id,
        )
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .outerjoin(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .outerjoin(home_ts, MatchModel.home_team_id == home_ts.id)
        .outerjoin(away_ts, MatchModel.away_team_id == away_ts.id)
    )

    if season:
        base_stmt = base_stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        base_stmt = base_stmt.where(MatchModel.organizer_id == entity_id)
    if div_enum:
        base_stmt = base_stmt.where(PoolModel.division == div_enum)
    if cat_enum:
        base_stmt = base_stmt.where(PoolModel.category == cat_enum)
    if gen_enum:
        base_stmt = base_stmt.where(PoolModel.gender == gen_enum)
    if st_enum:
        base_stmt = base_stmt.where(MatchModel.status == st_enum)
    if has_fdme is not None:
        base_stmt = base_stmt.where(MatchModel.has_fdme.is_(has_fdme))
    if tiebreak_only:
        base_stmt = base_stmt.where(MatchStatisticsModel.tiebreak_played.is_(True))
    if comeback_only:
        base_stmt = base_stmt.where(MatchStatisticsModel.comeback_match.is_(True))
    if q and q.strip():
        like = f"%{q.strip()}%"
        base_stmt = base_stmt.where(
            or_(
                MatchModel.code.ilike(like),
                home_ts.name.ilike(like),
                away_ts.name.ilike(like),
            )
        )
    if matching_venue_ids is not None and matching_club_ids is not None:
        if not matching_venue_ids and not matching_club_ids:
            return {
                "matches": [],
                "departments": [],
                "regions": [],
                "overseas_territories": _build_overseas_breakdown({}, "matches_count"),
                "summary": {
                    "total_matching": 0,
                    "displayed_count": 0,
                    "played_count": 0,
                    "tiebreak_count": 0,
                    "comeback_count": 0,
                    "scheduled_count": 0,
                    "total_departments": 0,
                },
            }
        geo_clauses: list[Any] = []
        if matching_venue_ids:
            geo_clauses.append(MatchModel.venue_id.in_(matching_venue_ids))
        if matching_club_ids:
            geo_clauses.append(MatchModel.venue_id.is_(None) & home_ts.club_id.in_(matching_club_ids))
        base_stmt = base_stmt.where(or_(*geo_clauses))

    total_matching = int(session.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0)
    rows = session.execute(
        base_stmt.order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id)).limit(safe_limit)
    ).all()

    match_ids = [r[0] for r in rows]
    sets_by_match: dict[int, list[str]] = defaultdict(list)
    if match_ids:
        for chunk in chunked(match_ids):
            for mid, _num, hs, as_ in session.execute(
                select(MatchSetModel.match_id, MatchSetModel.number, MatchSetModel.home_score, MatchSetModel.away_score)
                .where(MatchSetModel.match_id.in_(chunk))
                .order_by(MatchSetModel.match_id, MatchSetModel.number)
            ).all():
                sets_by_match[mid].append(f"{hs}-{as_}")

    markers: list[dict[str, Any]] = []
    by_department: dict[str, dict[str, Any]] = {}
    by_region: dict[str, dict[str, Any]] = {}
    played_count = 0
    tiebreak_count = 0
    comeback_count = 0
    scheduled_count = 0

    for row in rows:
        (
            m_id,
            m_code,
            m_date,
            m_time,
            m_status,
            m_fdme,
            h_sets,
            a_sets,
            winner_id,
            h_tid,
            a_tid,
            v_id,
            dur,
            s_code,
            p_id,
            p_code,
            p_div,
            p_cat,
            p_gen,
            is_tb,
            is_cb,
            lead_ch,
            rallies,
            h_name,
            h_cid,
            a_name,
            a_cid,
        ) = row

        loc = venue_geo.get(v_id) if v_id is not None else None
        if loc is None and h_cid is not None:
            cg = club_geo.get(h_cid)
            if cg and cg["lat"] is not None:
                loc = {
                    "name": None,
                    "city": cg["city"],
                    "dept": cg["dept"],
                    "region": cg["region"],
                    "is_overseas": cg["is_overseas"],
                    "lat": cg["lat"],
                    "lng": cg["lng"],
                    "precision": cg["precision"],
                }
        if loc is None:
            continue

        h_club = club_geo.get(h_cid) if h_cid is not None else None
        a_club = club_geo.get(a_cid) if a_cid is not None else None
        travel_km: float | None = None
        if (
            a_club
            and a_club["lat"] is not None
            and a_club["lng"] is not None
            and loc["lat"] is not None
            and loc["lng"] is not None
        ):
            travel_km = haversine_km(
                float(a_club["lat"]),
                float(a_club["lng"]),
                float(loc["lat"]),
                float(loc["lng"]),
            )

        winner_side: str | None = None
        if m_status == MatchStatus.PLAYED:
            played_count += 1
            if winner_id is not None and winner_id == h_tid:
                winner_side = "HOME"
            elif winner_id is not None and winner_id == a_tid:
                winner_side = "AWAY"
        elif m_status == MatchStatus.SCHEDULED:
            scheduled_count += 1

        if is_tb:
            tiebreak_count += 1
        if is_cb:
            comeback_count += 1

        if is_cb:
            match_kind = "comeback"
        elif is_tb:
            match_kind = "tiebreak"
        elif m_status == MatchStatus.SCHEDULED:
            match_kind = "scheduled"
        elif m_status == MatchStatus.PLAYED and winner_side == "HOME":
            match_kind = "home_win"
        elif m_status == MatchStatus.PLAYED and winner_side == "AWAY":
            match_kind = "away_win"
        else:
            match_kind = "other"

        m_dept: str | None = loc["dept"]
        m_reg: str = str(loc["region"] or "Autre")
        d_info = department_info(m_dept)

        markers.append(
            {
                "id": m_id,
                "code": m_code,
                "date": m_date.isoformat() if m_date else None,
                "time": m_time.strftime("%H:%M") if m_time else None,
                "status": m_status.value,
                "has_fdme": bool(m_fdme),
                "season": s_code,
                "pool_id": p_id,
                "pool_code": p_code,
                "division": p_div.value,
                "category": p_cat.value,
                "gender": p_gen.value,
                "home_team_id": h_tid,
                "home_name": h_name or "Domicile",
                "home_club_id": h_cid,
                "home_colors": h_club["colors"] if h_club else [],
                "away_team_id": a_tid,
                "away_name": a_name or "Extérieur",
                "away_club_id": a_cid,
                "away_colors": a_club["colors"] if a_club else [],
                "home_sets": h_sets,
                "away_sets": a_sets,
                "set_scores": sets_by_match.get(m_id, []),
                "winner_side": winner_side,
                "tiebreak_played": bool(is_tb),
                "comeback_match": bool(is_cb),
                "lead_changes": int(lead_ch or 0),
                "total_rallies": int(rallies or 0),
                "duration_minutes": dur,
                "match_kind": match_kind,
                "travel_km": travel_km,
                "venue_id": v_id,
                "venue_name": loc["name"],
                "city": loc["city"],
                "department": m_dept,
                "department_name": d_info.name if d_info else None,
                "region": m_reg,
                "is_overseas": loc["is_overseas"],
                "latitude": loc["lat"],
                "longitude": loc["lng"],
                "precision": loc["precision"],
            }
        )

        if m_dept:
            d_agg = by_department.setdefault(
                m_dept,
                {
                    "code": m_dept,
                    "name": d_info.name if d_info else f"Dép. {m_dept}",
                    "region": m_reg,
                    "is_overseas": loc["is_overseas"],
                    "lat": d_info.lat if d_info else loc["lat"],
                    "lng": d_info.lng if d_info else loc["lng"],
                    "matches_count": 0,
                },
            )
            d_agg["matches_count"] += 1

        r_agg = by_region.setdefault(m_reg, {"region": m_reg, "matches_count": 0})
        r_agg["matches_count"] += 1

    return {
        "matches": markers,
        "departments": sorted(by_department.values(), key=lambda d: -d["matches_count"]),
        "regions": sorted(by_region.values(), key=lambda r: -r["matches_count"]),
        "overseas_territories": _build_overseas_breakdown(by_department, "matches_count"),
        "summary": {
            "total_matching": total_matching,
            "displayed_count": len(markers),
            "played_count": played_count,
            "tiebreak_count": tiebreak_count,
            "comeback_count": comeback_count,
            "scheduled_count": scheduled_count,
            "total_departments": len(by_department),
        },
    }


def get_france_overview(
    session: Session,
    *,
    season: str | None = None,
    entity_id: int | None = None,
    gender: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """Return France-wide volleyball overview using precomputed snapshots for the default view."""
    from spyke.application.database.precompute import PrecomputeService, build_france_cache_key

    cache_key = build_france_cache_key(
        season=season,
        entity_id=entity_id,
        gender=gender,
        category=category,
    )
    if cache_key is not None:
        cached = PrecomputeService(session).get_cached(cache_key)
        if cached is not None:
            return cached
    return compute_france_overview(
        session,
        season=season,
        entity_id=entity_id,
        gender=gender,
        category=category,
    )


def compute_france_overview(
    session: Session,
    *,
    season: str | None = None,
    entity_id: int | None = None,
    gender: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """Compute macro analytical studies of French volleyball across seasons, gender, age, level, and geography."""
    gen_enum = parse_enum_param(Gender, gender)
    cat_enum = parse_enum_param(Category, category)

    scope_filters: list[ColumnElement[bool]] = []
    if season:
        scope_filters.append(SeasonModel.code == season)
    if entity_id is not None:
        scope_filters.append(MatchModel.organizer_id == entity_id)
    if gen_enum:
        scope_filters.append(PoolModel.gender == gen_enum)
    if cat_enum:
        scope_filters.append(PoolModel.category == cat_enum)

    # 1. Load filtered match columns directly (no ORM hydration / unbounded IN lists)
    m_stmt = (
        select(
            MatchModel.id,
            MatchModel.status,
            MatchModel.winner_team_id,
            MatchModel.home_team_id,
            MatchModel.away_team_id,
            MatchModel.duration_minutes,
            MatchModel.has_fdme,
            MatchModel.home_sets,
            MatchModel.away_sets,
            MatchModel.scheduled_date,
            MatchStatisticsModel.tiebreak_played,
            MatchStatisticsModel.comeback_match,
            SeasonModel.code,
            SeasonModel.start_year,
            PoolModel.gender,
            PoolModel.category,
            PoolModel.division,
            EntityModel.id,
            EntityModel.name,
            EntityModel.code_ffvb,
        )
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .join(EntityModel, MatchModel.organizer_id == EntityModel.id)
        .outerjoin(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .where(*scope_filters)
    )
    match_rows = list(session.execute(m_stmt).all())

    # Sets & TeamMatchStatistics filtered via SQL JOINs (avoids huge IN (...) parameter lists)
    sets_by_match: dict[int, list[tuple[int, int, int, Side | None, Side | None]]] = defaultdict(list)
    sets_stmt = (
        select(
            MatchSetModel.match_id,
            MatchSetModel.number,
            MatchSetModel.home_score,
            MatchSetModel.away_score,
            MatchSetModel.first_serving_side,
            MatchSetModel.winner_side,
        )
        .join(MatchModel, MatchSetModel.match_id == MatchModel.id)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .join(EntityModel, MatchModel.organizer_id == EntityModel.id)
        .where(MatchModel.status == MatchStatus.PLAYED, *scope_filters)
        .order_by(MatchSetModel.match_id, MatchSetModel.number)
    )
    for mid, s_num, h_score, a_score, first_srv, s_winner in session.execute(sets_stmt):
        sets_by_match[mid].append((s_num, h_score, a_score, first_srv, s_winner))

    tms_by_match: dict[int, list[tuple[int, int, int, int, int, int, int]]] = defaultdict(list)
    tms_stmt = (
        select(
            TeamMatchStatisticsModel.match_id,
            TeamMatchStatisticsModel.serves_attempted,
            TeamMatchStatisticsModel.break_points,
            TeamMatchStatisticsModel.opponent_service_turns,
            TeamMatchStatisticsModel.immediate_sideouts,
            TeamMatchStatisticsModel.timeouts_called,
            TeamMatchStatisticsModel.timeouts_effective,
            TeamMatchStatisticsModel.substitutions_made,
        )
        .join(MatchModel, TeamMatchStatisticsModel.match_id == MatchModel.id)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .join(EntityModel, MatchModel.organizer_id == EntityModel.id)
        .where(MatchModel.status == MatchStatus.PLAYED, *scope_filters)
    )
    for mid, serves, bp, opp_turns, imm_so, to_called, to_eff, subs in session.execute(tms_stmt):
        tms_by_match[mid].append((serves, bp, opp_turns, imm_so, to_called, to_eff, subs))

    # Pool/Team counts per scope
    ts_stmt = (
        select(
            TeamSeasonModel.id,
            TeamSeasonModel.club_id,
            SeasonModel.code,
            SeasonModel.start_year,
            PoolModel.gender,
            PoolModel.category,
            PoolModel.division,
            EntityModel.id,
            EntityModel.name,
            EntityModel.code_ffvb,
        )
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
    )
    if season:
        ts_stmt = ts_stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        ts_stmt = ts_stmt.where(PoolModel.organizer_id == entity_id)
    if gen_enum:
        ts_stmt = ts_stmt.where(PoolModel.gender == gen_enum)
    if cat_enum:
        ts_stmt = ts_stmt.where(PoolModel.category == cat_enum)

    ts_rows = list(session.execute(ts_stmt).all())

    def _new_bucket() -> dict[str, Any]:
        return {
            "teams": set(),
            "clubs": set(),
            "matches_total": 0,
            "matches_played": 0,
            "fdme_count": 0,
            "home_wins": 0,
            "tiebreaks": 0,
            "comebacks": 0,
            "durations": [],
            "total_sets": 0,
            "close_sets": 0,
            "overtime_sets": 0,
            "serves": 0,
            "break_points": 0,
            "opp_turns": 0,
            "immediate_so": 0,
            "timeouts_called": 0,
            "timeouts_effective": 0,
            "subs": 0,
        }

    by_season: dict[str, dict[str, Any]] = {}
    by_gender: dict[str, dict[str, Any]] = {}
    by_category: dict[str, dict[str, Any]] = {}
    by_division: dict[str, dict[str, Any]] = {}
    by_entity: dict[str, dict[str, Any]] = {}
    global_bucket = _new_bucket()

    for ts_id, cid, scode, syear, gen, cat, div, eid, ename, ecode in ts_rows:
        for b_map, key in (
            (by_season, scode),
            (by_gender, gen.value),
            (by_category, cat.value),
            (by_division, div.value),
            (by_entity, ename),
        ):
            b = b_map.setdefault(key, _new_bucket())
            b["teams"].add(ts_id)
            if cid:
                b["clubs"].add(cid)
            if key == scode:
                b["start_year"] = syear
            if key == ename:
                b["entity_id"] = eid
                b["code_ffvb"] = ecode
        global_bucket["teams"].add(ts_id)
        if cid:
            global_bucket["clubs"].add(cid)

    # Game mechanics counters
    score_dist: Counter[str] = Counter()
    month_dist: Counter[str] = Counter()
    weekday_dist: Counter[int] = Counter()
    set_diff_dist: Counter[str] = Counter()
    first_set_won_match_total = 0
    first_set_won_match_wins = 0
    first_server_set_total = 0
    first_server_set_wins = 0

    for (
        m_id,
        m_status,
        m_winner_team_id,
        m_home_team_id,
        m_away_team_id,
        m_duration_minutes,
        m_has_fdme,
        m_home_sets,
        m_away_sets,
        m_scheduled_date,
        ms_tiebreak_played,
        ms_comeback_match,
        sea_code,
        sea_start_year,
        pool_gender,
        pool_category,
        pool_division,
        ent_id,
        ent_name,
        ent_code_ffvb,
    ) in match_rows:
        buckets = [
            global_bucket,
            by_season.setdefault(sea_code, {**_new_bucket(), "start_year": sea_start_year}),
            by_gender.setdefault(pool_gender.value, _new_bucket()),
            by_category.setdefault(pool_category.value, _new_bucket()),
            by_division.setdefault(pool_division.value, _new_bucket()),
            by_entity.setdefault(ent_name, {**_new_bucket(), "entity_id": ent_id, "code_ffvb": ent_code_ffvb}),
        ]
        is_played = m_status == MatchStatus.PLAYED
        is_home_win = bool(is_played and m_winner_team_id is not None and m_winner_team_id == m_home_team_id)
        is_tb = bool(ms_tiebreak_played)
        is_cb = bool(ms_comeback_match)

        for b in buckets:
            b["matches_total"] += 1
            if is_played:
                b["matches_played"] += 1
                if is_home_win:
                    b["home_wins"] += 1
                if is_tb:
                    b["tiebreaks"] += 1
                if is_cb:
                    b["comebacks"] += 1
                if m_duration_minutes and 20 <= m_duration_minutes <= 260:
                    b["durations"].append(m_duration_minutes)
            if m_has_fdme:
                b["fdme_count"] += 1

        if is_played:
            if m_home_sets is not None and m_away_sets is not None:
                hi, lo = max(m_home_sets, m_away_sets), min(m_home_sets, m_away_sets)
                score_dist[f"{hi}-{lo}"] += 1
            if m_scheduled_date:
                month_dist[m_scheduled_date.strftime("%Y-%m")] += 1
                weekday_dist[m_scheduled_date.weekday()] += 1

            ordered_sets = sets_by_match.get(m_id, ())
            for s_num, h_score, a_score, first_srv, s_winner in ordered_sets:
                diff = abs(h_score - a_score)
                top = max(h_score, a_score)
                is_close = diff <= 2
                is_ot = (top > 25 and s_num < 5) or (top > 15 and s_num == 5)
                for b in buckets:
                    b["total_sets"] += 1
                    if is_close:
                        b["close_sets"] += 1
                    if is_ot:
                        b["overtime_sets"] += 1
                if is_ot:
                    set_diff_dist["Prolongations (>25)"] += 1
                elif diff <= 2:
                    set_diff_dist["Serré (≤ 2 pts)"] += 1
                elif diff <= 5:
                    set_diff_dist["Disputé (3–5 pts)"] += 1
                elif diff <= 9:
                    set_diff_dist["Net (6–9 pts)"] += 1
                else:
                    set_diff_dist["Large (≥ 10 pts)"] += 1

                if first_srv is not None and s_winner is not None:
                    first_server_set_total += 1
                    if first_srv == s_winner:
                        first_server_set_wins += 1

            if ordered_sets and m_winner_team_id is not None and ordered_sets[0][4] is not None:
                s1_winner_id = m_home_team_id if ordered_sets[0][4] == Side.HOME else m_away_team_id
                if s1_winner_id is not None:
                    first_set_won_match_total += 1
                    if s1_winner_id == m_winner_team_id:
                        first_set_won_match_wins += 1

            for serves, bp, opp_turns, imm_so, to_called, to_eff, subs in tms_by_match.get(m_id, ()):
                for b in buckets:
                    b["serves"] += serves
                    b["break_points"] += bp
                    b["opp_turns"] += opp_turns
                    b["immediate_so"] += imm_so
                    b["timeouts_called"] += to_called
                    b["timeouts_effective"] += to_eff
                    b["subs"] += subs

    def _finalize_bucket(label: str, b: dict[str, Any]) -> dict[str, Any]:
        durs: list[int] = b["durations"]
        return {
            "label": label,
            "teams_count": len(b["teams"]),
            "clubs_count": len(b["clubs"]),
            "matches_total": b["matches_total"],
            "matches_played": b["matches_played"],
            "fdme_count": b["fdme_count"],
            "fdme_coverage_pct": safe_pct(b["fdme_count"], b["matches_total"]),
            "home_win_pct": safe_pct(b["home_wins"], b["matches_played"]),
            "tiebreak_pct": safe_pct(b["tiebreaks"], b["matches_played"]),
            "comeback_pct": safe_pct(b["comebacks"], b["matches_played"]),
            "avg_duration_minutes": safe_div(sum(durs), len(durs), 1),
            "total_sets": b["total_sets"],
            "close_sets_pct": safe_pct(b["close_sets"], b["total_sets"]),
            "overtime_sets_pct": safe_pct(b["overtime_sets"], b["total_sets"]),
            "break_point_pct": safe_pct(b["break_points"], b["serves"]),
            "immediate_sideout_pct": safe_pct(b["immediate_so"], b["opp_turns"]),
            "timeout_efficiency_pct": safe_pct(b["timeouts_effective"], b["timeouts_called"]),
            "subs_per_set": safe_div(b["subs"], b["total_sets"], 2),
            "timeouts_per_set": safe_div(b["timeouts_called"], b["total_sets"], 2),
        }

    # Unique players count across filtered scope
    p_stmt = (
        select(func.count(func.distinct(PlayerSeasonStatisticsModel.person_id)))
        .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
    )
    if season:
        p_stmt = p_stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        p_stmt = p_stmt.where(PoolModel.organizer_id == entity_id)
    if gen_enum:
        p_stmt = p_stmt.where(PoolModel.gender == gen_enum)
    if cat_enum:
        p_stmt = p_stmt.where(PoolModel.category == cat_enum)
    unique_players = int(session.scalar(p_stmt) or 0)

    # Department breakdown of clubs in scope
    dept_counts: dict[str, dict[str, Any]] = {}
    club_stmt = select(ClubModel)
    if entity_id is not None:
        club_stmt = club_stmt.where(ClubModel.league_id == entity_id)
    scope_club_ids = global_bucket["clubs"] if (season or gen_enum or cat_enum) else None
    for c in session.scalars(club_stmt).all():
        if scope_club_ids is not None and c.id not in scope_club_ids:
            continue
        dc = normalize_department_code(c.department)
        if not dc:
            continue
        di = department_info(dc)
        entry = dept_counts.setdefault(
            dc,
            {
                "code": dc,
                "name": di.name if di else f"Dép. {dc}",
                "region": di.region if di else "Autre",
                "clubs_count": 0,
            },
        )
        entry["clubs_count"] += 1

    cat_order = [c.value for c in Category]
    div_order = [d.value for d in Division]
    weekday_names = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]

    overview = _finalize_bucket("Global", global_bucket)
    overview["unique_players"] = unique_players

    return {
        "overview": overview,
        "seasons": [
            _finalize_bucket(k, v) for k, v in sorted(by_season.items(), key=lambda kv: int(kv[1].get("start_year", 0)))
        ],
        "by_gender": [
            _finalize_bucket(k, v) for k, v in sorted(by_gender.items(), key=lambda kv: -len(kv[1]["teams"]))
        ],
        "by_category": [
            _finalize_bucket(k, v)
            for k, v in sorted(
                by_category.items(),
                key=lambda kv: cat_order.index(kv[0]) if kv[0] in cat_order else 999,
            )
        ],
        "by_division": [
            _finalize_bucket(k, v)
            for k, v in sorted(
                by_division.items(),
                key=lambda kv: div_order.index(kv[0]) if kv[0] in div_order else 999,
            )
        ],
        "by_entity": [
            {
                **_finalize_bucket(k, v),
                "entity_id": v.get("entity_id"),
                "code_ffvb": v.get("code_ffvb"),
            }
            for k, v in sorted(by_entity.items(), key=lambda kv: -kv[1]["matches_total"])
        ],
        "by_department": sorted(dept_counts.values(), key=lambda d: -d["clubs_count"]),
        "mechanics": {
            "home_win_pct": overview["home_win_pct"],
            "first_set_win_match_pct": safe_pct(first_set_won_match_wins, first_set_won_match_total),
            "first_set_sample": first_set_won_match_total,
            "first_server_set_win_pct": safe_pct(first_server_set_wins, first_server_set_total),
            "first_server_sample": first_server_set_total,
            "timeout_efficiency_pct": overview["timeout_efficiency_pct"],
            "score_distribution": [
                {"label": k, "count": v} for k, v in sorted(score_dist.items(), key=lambda kv: -kv[1])
            ],
            "set_margin_distribution": [
                {"label": k, "count": set_diff_dist.get(k, 0)}
                for k in [
                    "Serré (≤ 2 pts)",
                    "Disputé (3–5 pts)",
                    "Net (6–9 pts)",
                    "Large (≥ 10 pts)",
                    "Prolongations (>25)",
                ]
            ],
            "by_month": [{"label": k, "count": v} for k, v in sorted(month_dist.items())],
            "by_weekday": [{"label": weekday_names[idx], "count": weekday_dist.get(idx, 0)} for idx in range(7)],
        },
    }


_KEEP = (AddressModel, FRENCH_DEPARTMENTS)
