"""Global search and multi-filter directory queries for all Spyke entities."""

from __future__ import annotations

import contextlib
from collections import defaultdict
from datetime import date
from typing import Any, cast

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, aliased, load_only, selectinload

from spyke.domain.enums import (
    Category,
    Division,
    Echelon,
    Gender,
    MatchStatus,
    PlayFormat,
    RoleCoach,
    RolePlayer,
    RoleReferee,
)
from spyke.domain.rules.categorisation import compute_estimated_max_age
from spyke.domain.rules.competition_info import (
    default_match_format,
    format_match_format_label,
)
from spyke.infrastructure.database.models.analytics import PlayerRoleEstimateModel
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    ClubSeasonStatisticsModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CoachSeasonStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    EntityModel,
    EntityStatisticsModel,
    MatchCoachModel,
    MatchModel,
    MatchRefereeModel,
    MatchStatisticsModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    RefereeCareerStatisticsModel,
    RefereeSeasonStatisticsModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    VenueModel,
)
from spyke.web.common import (
    SAFE_ADDRESS_LOAD,
    SAFE_VENUE_LOAD,
    as_dict,
    paginate,
    parse_enum_param,
    safe_div,
    safe_pct,
)
from spyke.web.ffvb_links import (
    ffvb_club_results_url,
    ffvb_competition_url,
    ffvb_fdme_url,
    ffvb_pool_url,
)
from spyke.web.geo import (
    department_info,
    normalize_department_code,
    parse_club_colors,
    resolve_region,
)
from spyke.web.levels import (
    competition_prestige_key,
    extract_competition_series,
    get_level_meta,
)
from spyke.web.logos import club_public_logo_url


def global_search(session: Session, query: str, *, limit: int = 6) -> dict[str, Any]:
    """Search across persons, clubs, teams, matches, pools, competitions, venues, and entities."""
    q = query.strip()
    if not q:
        return {
            "query": "",
            "total": 0,
            "groups": {
                "persons": [],
                "clubs": [],
                "teams": [],
                "matches": [],
                "pools": [],
                "competitions": [],
                "venues": [],
                "entities": [],
            },
        }
    like = f"%{q}%"
    lim = max(1, min(limit, 30))

    # 1. Persons + roles detection
    person_rows = list(
        session.scalars(
            select(PersonModel)
            .where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
            .order_by(PersonModel.full_name)
            .limit(lim * 2)
        ).all()
    )
    person_ids = [p.id for p in person_rows]
    player_stats_map: dict[int, PlayerCareerStatisticsModel] = {}
    coach_stats_map: dict[int, CoachCareerStatisticsModel] = {}
    ref_stats_map: dict[int, RefereeCareerStatisticsModel] = {}
    if person_ids:
        for pcs in session.scalars(
            select(PlayerCareerStatisticsModel).where(PlayerCareerStatisticsModel.person_id.in_(person_ids))
        ):
            player_stats_map[pcs.person_id] = pcs
        for ccs in session.scalars(
            select(CoachCareerStatisticsModel).where(CoachCareerStatisticsModel.person_id.in_(person_ids))
        ):
            coach_stats_map[ccs.person_id] = ccs
        for rcs in session.scalars(
            select(RefereeCareerStatisticsModel).where(RefereeCareerStatisticsModel.person_id.in_(person_ids))
        ):
            ref_stats_map[rcs.person_id] = rcs

    persons_out: list[dict[str, Any]] = []
    for p in person_rows:
        roles: list[str] = []
        primary_route = "players"
        pcs = player_stats_map.get(p.id)
        ccs = coach_stats_map.get(p.id)
        rcs = ref_stats_map.get(p.id)
        if pcs:
            roles.append(f"Joueur ({pcs.matches_played} M)")
        if ccs:
            roles.append(f"Coach ({ccs.matches_coached} M)")
            if not pcs:
                primary_route = "coaches"
        if rcs:
            roles.append(f"Arbitre ({rcs.matches_officiated} M)")
            if not pcs and not ccs:
                primary_route = "referees"
        score_weight = (
            (pcs.matches_played if pcs else 0)
            + (ccs.matches_coached if ccs else 0)
            + (rcs.matches_officiated if rcs else 0)
        )
        persons_out.append(
            {
                "id": p.id,
                "full_name": p.full_name,
                "licence": p.licence,
                "roles": roles,
                "is_player": pcs is not None,
                "is_coach": ccs is not None,
                "is_referee": rcs is not None,
                "primary_route": primary_route,
                "_weight": score_weight,
            }
        )
    persons_out.sort(key=lambda item: (-int(item["_weight"]), str(item["full_name"])))
    persons_out = [{k: v for k, v in item.items() if k != "_weight"} for item in persons_out[:lim]]

    # 2. Clubs
    clubs_rows = list(
        session.scalars(
            select(ClubModel)
            .where(
                or_(
                    ClubModel.name.ilike(like),
                    ClubModel.code_ffvb.ilike(like),
                    ClubModel.city.ilike(like),
                )
            )
            .options(selectinload(ClubModel.league))
            .order_by(ClubModel.name)
            .limit(lim)
        ).all()
    )
    clubs_out = [
        {
            "id": c.id,
            "code_ffvb": c.code_ffvb,
            "name": c.name,
            "city": c.city,
            "department": normalize_department_code(c.department),
            "league": c.league.name if c.league else None,
            "colors": parse_club_colors(c.colors),
            "logo_url": club_public_logo_url(c),
        }
        for c in clubs_rows
    ]

    # 3. Teams
    teams_rows = list(
        session.scalars(
            select(TeamSeasonModel)
            .where(TeamSeasonModel.name.ilike(like))
            .options(
                selectinload(TeamSeasonModel.season),
                selectinload(TeamSeasonModel.pool),
                selectinload(TeamSeasonModel.club),
            )
            .order_by(desc(TeamSeasonModel.season_id), TeamSeasonModel.name)
            .limit(lim)
        ).all()
    )
    teams_out = [
        {
            "id": ts.id,
            "name": ts.name,
            "season": ts.season.code,
            "pool_code": ts.pool.code,
            "pool_name": ts.pool.name,
            "division": ts.pool.division.value,
            "gender": ts.pool.gender.value,
            "category": ts.pool.category.value,
            "club_name": ts.club.name if ts.club else None,
            "club_logo_url": club_public_logo_url(ts.club) if ts.club else None,
        }
        for ts in teams_rows
    ]

    # 4. Matches (by code or team name)
    home_ts = aliased(TeamSeasonModel)
    away_ts = aliased(TeamSeasonModel)
    match_rows = list(
        session.scalars(
            select(MatchModel)
            .outerjoin(home_ts, MatchModel.home_team_id == home_ts.id)
            .outerjoin(away_ts, MatchModel.away_team_id == away_ts.id)
            .where(
                or_(
                    MatchModel.code.ilike(like),
                    home_ts.name.ilike(like),
                    away_ts.name.ilike(like),
                )
            )
            .options(
                selectinload(MatchModel.season),
                selectinload(MatchModel.pool),
                selectinload(MatchModel.home_team),
                selectinload(MatchModel.away_team),
            )
            .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
            .limit(lim)
        ).all()
    )
    matches_out = [
        {
            "id": m.id,
            "code": m.code,
            "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
            "season": m.season.code,
            "pool_code": m.pool.code,
            "home_name": m.home_team.name if m.home_team else "Domicile",
            "away_name": m.away_team.name if m.away_team else "Extérieur",
            "home_sets": m.home_sets,
            "away_sets": m.away_sets,
            "status": m.status.value,
        }
        for m in match_rows
    ]

    # 5. Pools & Competitions
    pools_rows = list(
        session.scalars(
            select(PoolModel)
            .where(or_(PoolModel.code.ilike(like), PoolModel.name.ilike(like)))
            .options(selectinload(PoolModel.season), selectinload(PoolModel.competition))
            .order_by(desc(PoolModel.season_id), PoolModel.code)
            .limit(lim)
        ).all()
    )
    pools_out = [
        {
            "id": p.id,
            "code": p.code,
            "name": p.name,
            "season": p.season.code,
            "competition": p.competition.name,
            "division": p.division.value,
            "category": p.category.value,
            "gender": p.gender.value,
        }
        for p in pools_rows
    ]

    comp_rows = list(
        session.scalars(
            select(CompetitionModel)
            .where(CompetitionModel.name.ilike(like))
            .options(selectinload(CompetitionModel.season), selectinload(CompetitionModel.organizer))
            .order_by(desc(CompetitionModel.season_id), CompetitionModel.name)
            .limit(lim)
        ).all()
    )
    competitions_out = [
        {
            "id": c.id,
            "name": c.name,
            "season": c.season.code,
            "organizer": c.organizer.name,
            "echelon": c.echelon.value,
        }
        for c in comp_rows
    ]

    # 6. Venues & Entities
    venue_rows = list(
        session.scalars(
            select(VenueModel)
            .options(SAFE_VENUE_LOAD)
            .where(
                or_(
                    VenueModel.name.ilike(like),
                    VenueModel.city.ilike(like),
                    VenueModel.postal_code.ilike(like),
                )
            )
            .order_by(VenueModel.name)
            .limit(lim)
        ).all()
    )
    venues_out = [
        {
            "id": v.id,
            "name": v.name,
            "city": v.city,
            "postal_code": v.postal_code,
        }
        for v in venue_rows
    ]

    entity_rows = list(
        session.scalars(
            select(EntityModel)
            .where(or_(EntityModel.name.ilike(like), EntityModel.code_ffvb.ilike(like)))
            .order_by(EntityModel.name)
            .limit(lim)
        ).all()
    )
    entities_out = [
        {
            "id": e.id,
            "code_ffvb": e.code_ffvb,
            "name": e.name,
            "echelon": e.echelon.value,
        }
        for e in entity_rows
    ]

    groups = {
        "persons": persons_out,
        "clubs": clubs_out,
        "teams": teams_out,
        "matches": matches_out,
        "pools": pools_out,
        "competitions": competitions_out,
        "venues": venues_out,
        "entities": entities_out,
    }
    total = sum(len(v) for v in groups.values())
    return {"query": q, "total": total, "groups": groups}


def list_players(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    gender: str | None = None,
    category: str | None = None,
    division: str | None = None,
    echelon: str | None = None,
    entity_id: int | None = None,
    club_id: int | None = None,
    position: int | None = None,
    role: str | None = None,
    is_captain: bool | None = None,
    is_libero: bool | None = None,
    min_matches: int = 0,
    min_serves: int = 0,
    sort_by: str = "points_won_serving",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter players with dynamic season/competition aggregation."""
    gender_enum = parse_enum_param(Gender, gender)
    category_enum = parse_enum_param(Category, category)
    division_enum = parse_enum_param(Division, division)
    echelon_enum = parse_enum_param(Echelon, echelon)

    has_scope_filter = any(
        [season, gender_enum, category_enum, division_enum, echelon_enum, entity_id is not None, club_id is not None]
    )

    items: list[dict[str, Any]] = []

    # Map each person to latest club & team name for rich directory cards
    club_links: dict[int, list[str]] = defaultdict(list)
    club_rows = session.execute(
        select(PlayerSeasonStatisticsModel.person_id, ClubModel.name)
        .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .distinct()
    ).all()
    for pid, cname in club_rows:
        if cname and cname not in club_links[pid]:
            club_links[pid].append(cname)

    if not has_scope_filter:
        stmt = select(PlayerCareerStatisticsModel, PersonModel).join(
            PersonModel, PlayerCareerStatisticsModel.person_id == PersonModel.id
        )
        if q and q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
        for pcs, person in session.execute(stmt).all():
            m = as_dict(pcs.metrics)
            cap_m = int(m.get("captain_matches", 0) or 0)
            lib_m = int(m.get("libero_matches", 0) or 0)
            if is_captain is True and cap_m == 0:
                continue
            if is_libero is True and lib_m == 0:
                continue
            if pcs.matches_played < min_matches or pcs.serves_attempted < min_serves:
                continue
            items.append(
                {
                    "id": person.id,
                    "full_name": person.full_name,
                    "licence": person.licence,
                    "clubs": club_links.get(person.id, [])[:3],
                    "seasons_played": pcs.seasons_played,
                    "teams_count": pcs.teams_count,
                    "matches_listed": pcs.matches_listed,
                    "matches_played": pcs.matches_played,
                    "sets_played": pcs.sets_played,
                    "sets_started": pcs.sets_started,
                    "sets_subbed_in": pcs.sets_subbed_in,
                    "wins": pcs.wins,
                    "losses": pcs.losses,
                    "win_pct": m.get("win_pct"),
                    "service_turns": pcs.service_turns,
                    "serves_attempted": pcs.serves_attempted,
                    "points_won_serving": pcs.points_won_serving,
                    "break_point_pct": m.get("break_point_pct"),
                    "max_service_run": pcs.max_service_run,
                    "team_point_diff": int(m.get("team_point_diff_when_started", 0) or 0),
                    "is_captain": cap_m > 0,
                    "is_libero": lib_m > 0,
                    "sanctions_count": pcs.sanctions_count,
                }
            )
    else:
        stmt = (
            select(
                PlayerSeasonStatisticsModel,
                PersonModel,
                SeasonModel.code,
                TeamSeasonModel.club_id,
                ClubModel.name,
            )
            .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
            .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
            .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        )
        if q and q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
        if season:
            stmt = stmt.where(SeasonModel.code == season)
        if gender_enum:
            stmt = stmt.where(PoolModel.gender == gender_enum)
        if category_enum:
            stmt = stmt.where(PoolModel.category == category_enum)
        if division_enum:
            stmt = stmt.where(PoolModel.division == division_enum)
        if echelon_enum:
            stmt = stmt.where(PoolModel.echelon == echelon_enum)
        if entity_id is not None:
            stmt = stmt.where(PoolModel.organizer_id == entity_id)
        if club_id is not None:
            stmt = stmt.where(TeamSeasonModel.club_id == club_id)

        grouped: dict[int, dict[str, Any]] = {}
        for pss, person, scode, _cid, cname in session.execute(stmt).all():
            sm = as_dict(pss.metrics)
            acc = grouped.setdefault(
                person.id,
                {
                    "id": person.id,
                    "full_name": person.full_name,
                    "licence": person.licence,
                    "clubs_set": set(),
                    "seasons_set": set(),
                    "teams_set": set(),
                    "matches_listed": 0,
                    "matches_played": 0,
                    "sets_played": 0,
                    "sets_started": 0,
                    "sets_subbed_in": 0,
                    "wins": 0,
                    "losses": 0,
                    "service_turns": 0,
                    "serves_attempted": 0,
                    "points_won_serving": 0,
                    "max_service_run": 0,
                    "team_point_diff": 0,
                    "cap_matches": 0,
                    "lib_matches": 0,
                    "sanctions_count": 0,
                },
            )
            if cname:
                acc["clubs_set"].add(cname)
            acc["seasons_set"].add(scode)
            acc["teams_set"].add(pss.team_season_id)
            acc["matches_listed"] += pss.matches_listed
            acc["matches_played"] += pss.matches_played
            acc["sets_played"] += pss.sets_played
            acc["sets_started"] += int(sm.get("sets_started", 0) or 0)
            acc["sets_subbed_in"] += int(sm.get("sets_subbed_in", 0) or 0)
            acc["wins"] += int(sm.get("wins", 0) or 0)
            acc["losses"] += int(sm.get("losses", 0) or 0)
            acc["service_turns"] += pss.service_turns
            acc["serves_attempted"] += int(sm.get("serves_attempted", 0) or 0)
            acc["points_won_serving"] += pss.points_won_serving
            acc["max_service_run"] = max(acc["max_service_run"], int(sm.get("max_service_run", 0) or 0))
            acc["team_point_diff"] += int(sm.get("team_point_diff_when_started", 0) or 0)
            acc["cap_matches"] += int(sm.get("captain_matches", 0) or 0)
            acc["lib_matches"] += int(sm.get("libero_matches", 0) or 0)
            acc["sanctions_count"] += int(sm.get("sanctions_count", 0) or 0)

        for acc in grouped.values():
            if is_captain is True and acc["cap_matches"] == 0:
                continue
            if is_libero is True and acc["lib_matches"] == 0:
                continue
            if acc["matches_played"] < min_matches or acc["serves_attempted"] < min_serves:
                continue
            decided = acc["wins"] + acc["losses"]
            items.append(
                {
                    "id": acc["id"],
                    "full_name": acc["full_name"],
                    "licence": acc["licence"],
                    "clubs": sorted(acc["clubs_set"])[:3] or club_links.get(acc["id"], [])[:3],
                    "seasons_played": len(acc["seasons_set"]),
                    "teams_count": len(acc["teams_set"]),
                    "matches_listed": acc["matches_listed"],
                    "matches_played": acc["matches_played"],
                    "sets_played": acc["sets_played"],
                    "sets_started": acc["sets_started"],
                    "sets_subbed_in": acc["sets_subbed_in"],
                    "wins": acc["wins"],
                    "losses": acc["losses"],
                    "win_pct": safe_pct(acc["wins"], decided),
                    "service_turns": acc["service_turns"],
                    "serves_attempted": acc["serves_attempted"],
                    "points_won_serving": acc["points_won_serving"],
                    "break_point_pct": safe_pct(acc["points_won_serving"], acc["serves_attempted"]),
                    "max_service_run": acc["max_service_run"],
                    "team_point_diff": acc["team_point_diff"],
                    "is_captain": acc["cap_matches"] > 0,
                    "is_libero": acc["lib_matches"] > 0,
                    "sanctions_count": acc["sanctions_count"],
                }
            )

    reverse = sort_dir.lower() != "asc"
    if role:
        role_enum = parse_enum_param(RolePlayer, role)
        if role_enum is None:
            items = []
        else:
            allowed_role_pids = set(
                session.scalars(
                    select(PlayerRoleEstimateModel.person_id).where(
                        (PlayerRoleEstimateModel.primary_role == role_enum)
                        | (PlayerRoleEstimateModel.secondary_role == role_enum)
                    )
                ).all()
            )
            items = [row for row in items if row["id"] in allowed_role_pids]

    if sort_by == "name":
        items.sort(key=lambda x: str(x["full_name"]).upper(), reverse=reverse)
    else:
        key_map = {
            "points_won_serving": "points_won_serving",
            "break_point_pct": "break_point_pct",
            "max_service_run": "max_service_run",
            "matches_played": "matches_played",
            "sets_played": "sets_played",
            "win_pct": "win_pct",
            "team_point_diff": "team_point_diff",
        }
        field = key_map.get(sort_by, "points_won_serving")
        items.sort(
            key=lambda x: (
                x[field] is not None,
                float(x[field]) if x[field] is not None else -1e9,
                x["points_won_serving"],
            ),
            reverse=reverse,
        )
    page_res = paginate(items, page, per_page)
    page_items = page_res.get("items", [])
    page_pids = [int(row["id"]) for row in page_items if row.get("id") is not None]
    if page_pids:
        est_map = {
            est.person_id: est
            for est in session.scalars(
                select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id.in_(page_pids))
            ).all()
        }
        # Enrich current page with latest club logo & max division played
        club_meta_by_pid: dict[int, tuple[int, str | None, list[dict[str, str]]]] = {}
        max_div_by_pid: dict[int, Division] = {}
        meta_rows = session.execute(
            select(PlayerSeasonStatisticsModel.person_id, ClubModel, PoolModel.division, SeasonModel.start_year)
            .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
            .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .where(PlayerSeasonStatisticsModel.person_id.in_(page_pids))
            .order_by(desc(SeasonModel.start_year), desc(PlayerSeasonStatisticsModel.matches_played))
        ).all()
        for pid, club_obj, div_obj, _sy in meta_rows:
            club_opt = cast(ClubModel | None, club_obj)
            if club_opt is not None and pid not in club_meta_by_pid:
                club_meta_by_pid[pid] = (
                    club_opt.id,
                    club_public_logo_url(club_opt),
                    parse_club_colors(club_opt.colors),
                )
            if div_obj != Division.UNKNOWN:
                prev = max_div_by_pid.get(pid)
                if prev is None or get_level_meta(div_obj).rank > get_level_meta(prev).rank:
                    max_div_by_pid[pid] = div_obj

        career_age_by_pid: dict[int, int] = {}
        for pid_c, c_met in session.execute(
            select(PlayerCareerStatisticsModel.person_id, PlayerCareerStatisticsModel.metrics).where(
                PlayerCareerStatisticsModel.person_id.in_(page_pids)
            )
        ).all():
            mby = as_dict(c_met).get("min_birth_year")
            if mby is not None:
                career_age_by_pid[int(pid_c)] = int(mby)

        for row in page_items:
            pid = int(row["id"])
            mby = career_age_by_pid.get(pid)
            row["min_birth_year"] = mby
            row["estimated_max_age"] = compute_estimated_max_age(mby) if mby is not None else None
            est = est_map.get(pid)
            if est is not None:
                row["estimated_role"] = est.primary_role.value
                row["secondary_role"] = est.secondary_role.value if est.secondary_role else None
                row["role_confidence"] = est.confidence
                row["roles_summary"] = est.roles_summary
            else:
                row["estimated_role"] = None
                row["secondary_role"] = None
                row["role_confidence"] = None
                row["roles_summary"] = []
            cm = club_meta_by_pid.get(pid)
            row["club_id"] = cm[0] if cm else None
            row["club_logo_url"] = cm[1] if cm else None
            row["club_colors"] = cm[2] if cm else []
            md = max_div_by_pid.get(pid)
            row["max_division"] = md.value if md else None
            row["level_meta"] = get_level_meta(md).to_dict() if md else None
    return page_res


def list_clubs(
    session: Session,
    *,
    q: str | None = None,
    entity_id: int | None = None,
    department: str | None = None,
    region: str | None = None,
    season: str | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    active_only: bool = False,
    sort_by: str = "teams_count",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter clubs with overall or seasonal statistics."""
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)
    norm_dept = normalize_department_code(department)

    stmt = select(ClubModel).options(
        selectinload(ClubModel.league), selectinload(ClubModel.address).options(SAFE_ADDRESS_LOAD)
    )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                ClubModel.name.ilike(like),
                ClubModel.code_ffvb.ilike(like),
                ClubModel.city.ilike(like),
            )
        )
    if entity_id is not None:
        stmt = stmt.where(ClubModel.league_id == entity_id)

    clubs = list(session.scalars(stmt).all())

    overall_stats = {cs.club_id: cs for cs in session.scalars(select(ClubStatisticsModel)).all()}
    season_stats: dict[int, ClubSeasonStatisticsModel] = {}
    if season:
        for css in session.scalars(
            select(ClubSeasonStatisticsModel)
            .join(SeasonModel, ClubSeasonStatisticsModel.season_id == SeasonModel.id)
            .where(SeasonModel.code == season)
        ):
            season_stats[css.club_id] = css

    # Determine which clubs have matching teams when pool filters are specified
    ts_stmt = (
        select(
            TeamSeasonModel.club_id,
            PoolModel.division,
            PoolModel.category,
            PoolModel.gender,
            SeasonModel.code,
        )
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .where(TeamSeasonModel.club_id.is_not(None))
    )
    if season:
        ts_stmt = ts_stmt.where(SeasonModel.code == season)

    club_divisions: dict[int, set[str]] = defaultdict(set)
    club_categories: dict[int, set[str]] = defaultdict(set)
    club_genders: dict[int, set[str]] = defaultdict(set)
    club_team_counts_filtered: dict[int, int] = defaultdict(int)
    for cid, div, cat, gen, _sc in session.execute(ts_stmt).all():
        if cid is None:
            continue
        club_divisions[cid].add(div.value)
        club_categories[cid].add(cat.value)
        club_genders[cid].add(gen.value)
        if div_enum and div != div_enum:
            continue
        if cat_enum and cat != cat_enum:
            continue
        if gen_enum and gen != gen_enum:
            continue
        club_team_counts_filtered[cid] += 1

    has_team_filter = any([season, div_enum, cat_enum, gen_enum])
    items: list[dict[str, Any]] = []
    for c in clubs:
        c_dept = normalize_department_code(c.department)
        if norm_dept and c_dept != norm_dept:
            continue
        c_region = resolve_region(c_dept, c.league.code_ffvb if c.league else None)
        if region and c_region != region:
            continue
        if has_team_filter and club_team_counts_filtered.get(c.id, 0) == 0:
            continue

        ov = overall_stats.get(c.id)
        ss = season_stats.get(c.id) if season else None
        if season and ss is not None:
            m = as_dict(ss.metrics)
            teams_cnt = club_team_counts_filtered.get(c.id, ss.teams_count)
            matches_played = ss.matches_played
            wins = ss.wins
            losses = ss.losses
            win_pct = m.get("win_pct")
            bp_pct = m.get("break_point_pct")
            unique_players = ss.unique_players
        elif ov is not None:
            m = as_dict(ov.metrics)
            teams_cnt = club_team_counts_filtered.get(c.id, ov.teams_count) if has_team_filter else ov.teams_count
            matches_played = ov.matches_played
            wins = ov.wins
            losses = ov.losses
            win_pct = m.get("win_pct")
            bp_pct = m.get("break_point_pct")
            unique_players = None
        else:
            teams_cnt = club_team_counts_filtered.get(c.id, 0)
            matches_played = 0
            wins = 0
            losses = 0
            win_pct = None
            bp_pct = None
            unique_players = None

        if active_only and matches_played == 0 and teams_cnt == 0:
            continue

        d_info = department_info(c_dept)
        items.append(
            {
                "id": c.id,
                "code_ffvb": c.code_ffvb,
                "name": c.name,
                "city": c.city or (c.address.city if c.address else None),
                "department": c_dept,
                "department_name": d_info.name if d_info else None,
                "region": c_region,
                "league": c.league.name if c.league else None,
                "league_code": c.league.code_ffvb if c.league else None,
                "colors": parse_club_colors(c.colors),
                "logo_url": club_public_logo_url(c),
                "logo_status": c.logo_status,
                "has_geocoding": bool(c.address and c.address.latitude is not None),
                "teams_count": teams_cnt,
                "unique_players": unique_players,
                "matches_played": matches_played,
                "wins": wins,
                "losses": losses,
                "win_pct": win_pct,
                "break_point_pct": bp_pct,
                "divisions": sorted(club_divisions.get(c.id, set())),
                "categories": sorted(club_categories.get(c.id, set())),
                "genders": sorted(club_genders.get(c.id, set())),
                "ffvb_url": ffvb_club_results_url(c.code_ffvb),
            }
        )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "name":
        items.sort(key=lambda x: str(x["name"]).upper(), reverse=reverse)
    else:
        field = (
            sort_by
            if sort_by in {"teams_count", "matches_played", "win_pct", "break_point_pct", "wins"}
            else "teams_count"
        )
        items.sort(
            key=lambda x: (
                x[field] is not None,
                float(x[field]) if x[field] is not None else -1e9,
                x["matches_played"],
            ),
            reverse=reverse,
        )
    return paginate(items, page, per_page)


def list_teams(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    entity_id: int | None = None,
    club_id: int | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    echelon: str | None = None,
    min_matches: int = 0,
    sort_by: str = "ranking_points",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter team-seasons with standings and tactical metrics."""
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)
    ech_enum = parse_enum_param(Echelon, echelon)

    stmt = (
        select(TeamSeasonModel, TeamSeasonStatisticsModel, SeasonModel.code, PoolModel, ClubModel)
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
    )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(TeamSeasonModel.name.ilike(like), ClubModel.name.ilike(like), PoolModel.code.ilike(like)))
    if season:
        stmt = stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        stmt = stmt.where(PoolModel.organizer_id == entity_id)
    if club_id is not None:
        stmt = stmt.where(TeamSeasonModel.club_id == club_id)
    if div_enum:
        stmt = stmt.where(PoolModel.division == div_enum)
    if cat_enum:
        stmt = stmt.where(PoolModel.category == cat_enum)
    if gen_enum:
        stmt = stmt.where(PoolModel.gender == gen_enum)
    if ech_enum:
        stmt = stmt.where(PoolModel.echelon == ech_enum)

    items: list[dict[str, Any]] = []
    for ts, st, scode, pool, club in session.execute(stmt).all():
        mj = st.matches_played if st else 0
        if mj < min_matches:
            continue
        m = as_dict(st.metrics) if st else {}
        items.append(
            {
                "id": ts.id,
                "team_id": ts.team_id,
                "name": ts.name,
                "season": scode,
                "pool_id": pool.id,
                "pool_code": pool.code,
                "pool_name": pool.name,
                "division": pool.division.value,
                "level_meta": get_level_meta(pool.division).to_dict(),
                "category": pool.category.value,
                "gender": pool.gender.value,
                "echelon": pool.echelon.value,
                "club_id": club.id if club else None,
                "club_name": club.name if club else None,
                "club_logo_url": club_public_logo_url(club) if club else None,
                "club_colors": parse_club_colors(club.colors) if club else [],
                "matches_played": mj,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
                "ranking_points": m.get("ranking_points", 0),
                "win_pct": m.get("win_pct"),
                "sets_won": st.sets_won if st else 0,
                "sets_lost": st.sets_lost if st else 0,
                "set_diff": (st.sets_won - st.sets_lost) if st else 0,
                "point_diff": (st.points_for - st.points_against) if st else 0,
                "break_point_pct": m.get("break_point_pct"),
                "immediate_sideout_pct": m.get("immediate_sideout_pct"),
                "max_service_run": m.get("max_service_run", 0),
                "best_win_streak": m.get("best_win_streak", 0),
            }
        )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "name":
        items.sort(key=lambda x: str(x["name"]).upper(), reverse=reverse)
    else:
        valid_sorts = {
            "ranking_points",
            "win_pct",
            "wins",
            "matches_played",
            "break_point_pct",
            "immediate_sideout_pct",
            "set_diff",
            "point_diff",
        }
        field = sort_by if sort_by in valid_sorts else "ranking_points"
        items.sort(
            key=lambda x: (x[field] is not None, float(x[field]) if x[field] is not None else -1e9, x["wins"]),
            reverse=reverse,
        )
    return paginate(items, page, per_page)


def list_matches(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    entity_id: int | None = None,
    competition_id: int | None = None,
    pool_id: int | None = None,
    club_id: int | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    status: str | None = None,
    has_fdme: bool | None = None,
    tiebreak_only: bool = False,
    comeback_only: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "scheduled_date",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter matches with analytical highlights."""
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)
    status_enum = parse_enum_param(MatchStatus, status)

    home_ts = aliased(TeamSeasonModel)
    away_ts = aliased(TeamSeasonModel)

    stmt = (
        select(MatchModel, MatchStatisticsModel, SeasonModel.code, PoolModel)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .outerjoin(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
        .outerjoin(VenueModel, MatchModel.venue_id == VenueModel.id)
        .outerjoin(home_ts, MatchModel.home_team_id == home_ts.id)
        .outerjoin(away_ts, MatchModel.away_team_id == away_ts.id)
        .options(
            selectinload(MatchModel.home_team),
            selectinload(MatchModel.away_team),
            selectinload(MatchModel.sets),
            selectinload(MatchModel.venue).options(SAFE_VENUE_LOAD),
            load_only(
                MatchStatisticsModel.id,
                MatchStatisticsModel.tiebreak_played,
                MatchStatisticsModel.comeback_match,
                MatchStatisticsModel.max_service_run,
                MatchStatisticsModel.lead_changes,
                MatchStatisticsModel.total_rallies,
                MatchStatisticsModel.all_timelines_valid,
            ),
        )
    )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                MatchModel.code.ilike(like),
                home_ts.name.ilike(like),
                away_ts.name.ilike(like),
                VenueModel.name.ilike(like),
                VenueModel.city.ilike(like),
            )
        )
    if season:
        stmt = stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        stmt = stmt.where(MatchModel.organizer_id == entity_id)
    if competition_id is not None:
        stmt = stmt.where(MatchModel.competition_id == competition_id)
    if pool_id is not None:
        stmt = stmt.where(MatchModel.pool_id == pool_id)
    if club_id is not None:
        stmt = stmt.where(or_(home_ts.club_id == club_id, away_ts.club_id == club_id))
    if div_enum:
        stmt = stmt.where(PoolModel.division == div_enum)
    if cat_enum:
        stmt = stmt.where(PoolModel.category == cat_enum)
    if gen_enum:
        stmt = stmt.where(PoolModel.gender == gen_enum)
    if status_enum:
        stmt = stmt.where(MatchModel.status == status_enum)
    if has_fdme is True:
        stmt = stmt.where(MatchModel.has_fdme.is_(True))
    elif has_fdme is False:
        stmt = stmt.where(MatchModel.has_fdme.is_(False))
    if tiebreak_only:
        stmt = stmt.where(MatchStatisticsModel.tiebreak_played.is_(True))
    if comeback_only:
        stmt = stmt.where(MatchStatisticsModel.comeback_match.is_(True))
    if date_from:
        with contextlib.suppress(ValueError):
            stmt = stmt.where(MatchModel.scheduled_date >= date.fromisoformat(date_from))
    if date_to:
        with contextlib.suppress(ValueError):
            stmt = stmt.where(MatchModel.scheduled_date <= date.fromisoformat(date_to))

    items: list[dict[str, Any]] = []
    for m, ms, scode, pool in session.execute(stmt).all():
        venue = m.venue
        set_scores = [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)]
        items.append(
            {
                "id": m.id,
                "code": m.code,
                "season": scode,
                "organizer_id": m.organizer_id,
                "pool_id": pool.id,
                "pool_code": pool.code,
                "pool_division_code": pool.division_code,
                "pool_tour": pool.tour,
                "pool_name": pool.name,
                "division": pool.division.value,
                "category": pool.category.value,
                "gender": pool.gender.value,
                "journee": m.journee,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "time": m.scheduled_time.strftime("%H:%M") if m.scheduled_time else None,
                "status": m.status.value,
                "home_team_id": m.home_team_id,
                "home_name": m.home_team.name if m.home_team else "Domicile",
                "away_team_id": m.away_team_id,
                "away_name": m.away_team.name if m.away_team else "Extérieur",
                "winner_team_id": m.winner_team_id,
                "home_sets": m.home_sets,
                "away_sets": m.away_sets,
                "set_scores": set_scores,
                "duration_minutes": m.duration_minutes,
                "has_fdme": m.has_fdme,
                "venue_id": venue.id if venue else None,
                "venue_name": venue.name if venue else None,
                "venue_city": venue.city if venue else None,
                "tiebreak_played": bool(ms.tiebreak_played) if ms else False,
                "comeback_match": bool(ms.comeback_match) if ms else False,
                "max_service_run": ms.max_service_run if ms else 0,
                "lead_changes": ms.lead_changes if ms else 0,
                "total_rallies": ms.total_rallies if ms else 0,
                "all_timelines_valid": bool(ms.all_timelines_valid) if ms else False,
            }
        )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "code":
        items.sort(key=lambda x: str(x["code"]), reverse=reverse)
    elif sort_by == "scheduled_date":
        items.sort(key=lambda x: (x["date"] or "", int(x["id"])), reverse=reverse)
    else:
        valid_sorts = {"duration_minutes", "max_service_run", "lead_changes", "total_rallies"}
        field = sort_by if sort_by in valid_sorts else "scheduled_date"
        items.sort(
            key=lambda x: (x[field] is not None, int(x[field]) if x[field] is not None else -1),
            reverse=reverse,
        )
    page_res = paginate(items, page, per_page)
    page_items = page_res.get("items", [])
    org_ids = {int(row["organizer_id"]) for row in page_items if row.get("organizer_id") is not None}
    org_code_by_id: dict[int, str] = {}
    if org_ids:
        for oid, ocode in session.execute(
            select(EntityModel.id, EntityModel.code_ffvb).where(EntityModel.id.in_(list(org_ids)))
        ).all():
            org_code_by_id[int(oid)] = ocode
    ts_ids = {
        int(tid)
        for row in page_items
        for tid in (row.get("home_team_id"), row.get("away_team_id"))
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
    for row in page_items:
        hc = club_by_ts.get(row["home_team_id"]) if row.get("home_team_id") else None
        ac = club_by_ts.get(row["away_team_id"]) if row.get("away_team_id") else None
        row["home_logo_url"] = club_public_logo_url(hc) if hc else None
        row["away_logo_url"] = club_public_logo_url(ac) if ac else None
        row["home_colors"] = parse_club_colors(hc.colors) if hc else []
        row["away_colors"] = parse_club_colors(ac.colors) if ac else []
        row["level_meta"] = get_level_meta(row.get("division")).to_dict()
        ocode = org_code_by_id.get(int(row["organizer_id"])) if row.get("organizer_id") else None
        row["ffvb_fdme_url"] = ffvb_fdme_url(row.get("season"), ocode, row.get("code")) if row.get("has_fdme") else None
        row["ffvb_pool_url"] = ffvb_pool_url(
            row.get("season"),
            ocode,
            row.get("pool_code"),
            division_code=row.get("pool_division_code"),
            tour=row.get("pool_tour"),
        )
    return page_res


def list_competitions(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    entity_id: int | None = None,
    echelon: str | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    region: str | None = None,
    grouped: bool = False,
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List competitions ordered by prestige with pool, club, team, and match metrics."""
    ech_enum = parse_enum_param(Echelon, echelon)
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)

    stmt = (
        select(CompetitionModel, CompetitionStatisticsModel, SeasonModel.code, SeasonModel.start_year, EntityModel)
        .join(SeasonModel, CompetitionModel.season_id == SeasonModel.id)
        .join(EntityModel, CompetitionModel.organizer_id == EntityModel.id)
        .outerjoin(CompetitionStatisticsModel, CompetitionStatisticsModel.competition_id == CompetitionModel.id)
    )
    if q and q.strip():
        stmt = stmt.where(CompetitionModel.name.ilike(f"%{q.strip()}%"))
    if season:
        stmt = stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        stmt = stmt.where(CompetitionModel.organizer_id == entity_id)
    if ech_enum:
        stmt = stmt.where(CompetitionModel.echelon == ech_enum)

    rows = list(session.execute(stmt).all())
    comp_ids = [comp.id for comp, _cs, _sc, _sy, _ent in rows]
    comp_divs: dict[int, set[str]] = defaultdict(set)
    comp_cats: dict[int, set[str]] = defaultdict(set)
    comp_gens: dict[int, set[str]] = defaultdict(set)
    comp_pool_codes: dict[int, set[str]] = defaultdict(set)
    if comp_ids:
        for cid, div, cat, gen, pcode in session.execute(
            select(
                PoolModel.competition_id,
                PoolModel.division,
                PoolModel.category,
                PoolModel.gender,
                PoolModel.code,
            )
            .where(PoolModel.competition_id.in_(comp_ids))
            .distinct()
        ).all():
            comp_divs[cid].add(div.value)
            comp_cats[cid].add(cat.value)
            comp_gens[cid].add(gen.value)
            if pcode:
                comp_pool_codes[cid].add(pcode)

    parent_codes = {
        e.id: e.code_ffvb
        for e in session.scalars(select(EntityModel)).all()
    }

    raw_items: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for comp, cs, scode, syear, ent in rows:
        divs = sorted(comp_divs.get(comp.id, set()))
        cats = sorted(comp_cats.get(comp.id, set()))
        gens = sorted(comp_gens.get(comp.id, set()))
        dept_hint: str | None = None
        if ent.num_ffvb:
            nf = ent.num_ffvb.strip().upper()
            dept_hint = nf[1:] if len(nf) == 3 and nf.startswith("0") else nf
        parent_code = parent_codes.get(ent.parent_id) if ent.parent_id else None
        ent_region = resolve_region(
            dept_hint if ent.echelon == Echelon.DEPARTEMENTAL else None,
            parent_code or ent.code_ffvb,
        )
        if div_enum and div_enum.value not in divs:
            continue
        if cat_enum and cat_enum.value not in cats:
            continue
        if gen_enum and gen_enum.value not in gens:
            continue
        if region and ent_region != region:
            continue

        m = as_dict(cs.metrics) if cs else {}
        pk = competition_prestige_key(comp.name, divs, comp.echelon, ent.code_ffvb)
        best_div = min(divs, key=lambda d: get_level_meta(d).prestige) if divs else None
        lvl_meta = get_level_meta(best_div)
        series_key, series_title = extract_competition_series(
            comp.name,
            ent.code_ffvb,
            scode,
            divisions=divs,
            pool_codes=sorted(comp_pool_codes.get(comp.id, set())),
        )
        raw_items.append(
            (
                (-syear, pk),
                {
                    "id": comp.id,
                    "name": comp.name,
                    "season": scode,
                    "start_year": syear,
                    "entity_id": ent.id,
                    "organizer": ent.name,
                    "organizer_code": ent.code_ffvb,
                    "organizer_region": ent_region,
                    "echelon": comp.echelon.value,
                    "divisions": divs,
                    "categories": cats,
                    "genders": gens,
                    "level_meta": lvl_meta.to_dict(),
                    "prestige_rank": pk[0],
                    "series_key": series_key,
                    "series_title": series_title,
                    "pools_count": cs.pools_count if cs else 0,
                    "teams_count": cs.teams_count if cs else 0,
                    "clubs_count": cs.clubs_count if cs else 0,
                    "matches_total": cs.matches_total if cs else 0,
                    "matches_played": cs.matches_played if cs else 0,
                    "fdme_count": cs.fdme_count if cs else 0,
                    "unique_players": cs.unique_players if cs else 0,
                    "tiebreak_matches": cs.tiebreak_matches if cs else 0,
                    "tiebreak_pct": m.get("tiebreak_pct"),
                    "fdme_coverage_pct": m.get("fdme_coverage_pct"),
                    "ffvb_url": ffvb_competition_url(ent.code_ffvb, scode),
                },
            )
        )

    if grouped:
        grouped_map: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
        series_comp_ids: dict[str, list[int]] = defaultdict(list)
        ungrouped: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        for sort_k, it in raw_items:
            skey = it.get("series_key")
            if not skey:
                ungrouped.append((sort_k, it))
                continue
            series_comp_ids[skey].append(int(it["id"]))
            if skey not in grouped_map:
                copy_it = dict(it)
                copy_it["name"] = it["series_title"] or it["name"]
                copy_it["sub_competitions_count"] = 1
                grouped_map[skey] = (sort_k, copy_it)
            else:
                prev_k, acc = grouped_map[skey]
                # Prefer the entry whose name matches series_title directly or has pools
                if it["name"].upper() == (it["series_title"] or "").upper():
                    acc["id"] = it["id"]
                acc["pools_count"] += it["pools_count"]
                acc["teams_count"] += it["teams_count"]
                acc["matches_total"] += it["matches_total"]
                acc["matches_played"] += it["matches_played"]
                acc["fdme_count"] += it["fdme_count"]
                acc["tiebreak_matches"] += it["tiebreak_matches"]
                acc["clubs_count"] = max(acc["clubs_count"], it["clubs_count"])
                acc["unique_players"] = max(acc["unique_players"], it["unique_players"])
                acc["sub_competitions_count"] += 1
                acc["divisions"] = sorted(set(acc["divisions"]) | set(it["divisions"]))
                acc["categories"] = sorted(set(acc["categories"]) | set(it["categories"]))
                acc["genders"] = sorted(set(acc["genders"]) | set(it["genders"]))
                if sort_k < prev_k:
                    grouped_map[skey] = (sort_k, acc)

        # For CDF Jeunes / ACJEUNES series, compute exact distinct clubs (= 1 team per club)
        # instead of summing team participations across reused pool codes and tours.
        cdf_cids_to_lookup: list[int] = []
        comp_to_skey: dict[int, str] = {}
        for skey, (_sk, acc) in grouped_map.items():
            if acc.get("organizer_code") == "ACJEUNES":
                for cid in series_comp_ids.get(skey, []):
                    cdf_cids_to_lookup.append(cid)
                    comp_to_skey[cid] = skey
        if cdf_cids_to_lookup:
            skey_clubs: dict[str, set[int]] = defaultdict(set)
            for cid, club_id in session.execute(
                select(PoolModel.competition_id, TeamSeasonModel.club_id)
                .join(TeamSeasonModel, TeamSeasonModel.pool_id == PoolModel.id)
                .where(
                    PoolModel.competition_id.in_(cdf_cids_to_lookup),
                    TeamSeasonModel.club_id.is_not(None),
                )
                .distinct()
            ).all():
                skey = comp_to_skey.get(cid)
                if skey and club_id is not None:
                    skey_clubs[skey].add(int(club_id))
            for skey, (_sk, acc) in grouped_map.items():
                if acc.get("organizer_code") == "ACJEUNES" and skey in skey_clubs:
                    cnt = len(skey_clubs[skey])
                    acc["clubs_count"] = cnt
                    acc["teams_count"] = cnt
        combined = ungrouped + list(grouped_map.values())
    else:
        combined = raw_items

    combined.sort(key=lambda pair: pair[0])
    items = [it for _k, it in combined]
    return paginate(items, page, per_page)


def list_pools(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    entity_id: int | None = None,
    competition_id: int | None = None,
    division: str | None = None,
    category: str | None = None,
    gender: str | None = None,
    play_format: str | None = None,
    sort_by: str = "matches_played",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter pools with volleyball benchmarks."""
    div_enum = parse_enum_param(Division, division)
    cat_enum = parse_enum_param(Category, category)
    gen_enum = parse_enum_param(Gender, gender)
    pf_enum = parse_enum_param(PlayFormat, play_format)

    stmt = (
        select(PoolModel, PoolStatisticsModel, SeasonModel.code, CompetitionModel.name, EntityModel)
        .join(SeasonModel, PoolModel.season_id == SeasonModel.id)
        .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
        .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
        .outerjoin(PoolStatisticsModel, PoolStatisticsModel.pool_id == PoolModel.id)
    )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(PoolModel.name.ilike(like), PoolModel.code.ilike(like), CompetitionModel.name.ilike(like))
        )
    if season:
        stmt = stmt.where(SeasonModel.code == season)
    if entity_id is not None:
        stmt = stmt.where(PoolModel.organizer_id == entity_id)
    if competition_id is not None:
        stmt = stmt.where(PoolModel.competition_id == competition_id)
    if div_enum:
        stmt = stmt.where(PoolModel.division == div_enum)
    if cat_enum:
        stmt = stmt.where(PoolModel.category == cat_enum)
    if gen_enum:
        stmt = stmt.where(PoolModel.gender == gen_enum)
    if pf_enum:
        stmt = stmt.where(PoolModel.play_format == pf_enum)

    items: list[dict[str, Any]] = []
    for pool, ps, scode, comp_name, ent in session.execute(stmt).all():
        m = as_dict(ps.metrics) if ps else {}
        s_win = pool.sets_to_win
        p_set = pool.points_per_set
        tb_pts = pool.tiebreak_points
        if s_win is None or p_set is None:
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
        items.append(
            {
                "id": pool.id,
                "code": pool.code,
                "name": pool.name,
                "season": scode,
                "competition_id": pool.competition_id,
                "competition": comp_name,
                "organizer_code": ent.code_ffvb,
                "organizer_name": ent.name,
                "division": pool.division.value,
                "level_meta": get_level_meta(pool.division).to_dict(),
                "category": pool.category.value,
                "gender": pool.gender.value,
                "echelon": pool.echelon.value,
                "play_format": pool.play_format.value,
                "sets_to_win": s_win,
                "points_per_set": p_set,
                "tiebreak_points": tb_pts,
                "match_format_label": format_match_format_label(
                    pool.play_format, s_win, p_set, tb_pts
                ),
                "teams_count": ps.teams_count if ps else 0,
                "matches_total": ps.matches_total if ps else 0,
                "matches_played": ps.matches_played if ps else 0,
                "fdme_count": ps.fdme_count if ps else 0,
                "tiebreak_matches": ps.tiebreak_matches if ps else 0,
                "avg_duration_minutes": ps.avg_duration_minutes if ps else None,
                "unique_players": m.get("unique_players", 0),
                "tiebreak_pct": m.get("tiebreak_pct"),
                "home_win_pct": m.get("home_win_pct"),
                "avg_break_point_pct": m.get("avg_break_point_pct"),
                "avg_immediate_sideout_pct": m.get("avg_immediate_sideout_pct"),
                "max_service_run": m.get("max_service_run", 0),
                "ffvb_url": ffvb_pool_url(
                    scode,
                    ent.code_ffvb,
                    pool.code,
                    division_code=pool.division_code,
                    tour=pool.tour,
                ),
            }
        )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "code":
        items.sort(key=lambda x: str(x["code"]), reverse=reverse)
    else:
        field = (
            sort_by
            if sort_by in {"matches_played", "teams_count", "tiebreak_pct", "avg_break_point_pct", "unique_players"}
            else "matches_played"
        )
        items.sort(
            key=lambda x: (x[field] is not None, float(x[field]) if x[field] is not None else -1e9),
            reverse=reverse,
        )
    return paginate(items, page, per_page)


def list_coaches(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    role: str | None = None,
    club_id: int | None = None,
    division: str | None = None,
    gender: str | None = None,
    category: str | None = None,
    min_matches: int = 0,
    sort_by: str = "matches_coached",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter coaches/staff officials."""
    role_enum = parse_enum_param(RoleCoach, role)
    div_enum = parse_enum_param(Division, division)
    gen_enum = parse_enum_param(Gender, gender)
    cat_enum = parse_enum_param(Category, category)

    has_scope = any([season, club_id is not None, div_enum, gen_enum, cat_enum])

    club_links: dict[int, list[str]] = defaultdict(list)
    for pid, cname in session.execute(
        select(CoachSeasonStatisticsModel.person_id, ClubModel.name)
        .join(TeamSeasonModel, CoachSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .distinct()
    ).all():
        if cname and cname not in club_links[pid]:
            club_links[pid].append(cname)

    items: list[dict[str, Any]] = []
    if not has_scope:
        stmt = select(CoachCareerStatisticsModel, PersonModel).join(
            PersonModel, CoachCareerStatisticsModel.person_id == PersonModel.id
        )
        if q and q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
        for ccs, person in session.execute(stmt).all():
            m = as_dict(ccs.metrics)
            roles = as_dict(m.get("roles"))
            if role_enum and role_enum.value not in roles:
                continue
            if ccs.matches_coached < min_matches:
                continue
            items.append(
                {
                    "id": person.id,
                    "full_name": person.full_name,
                    "licence": person.licence,
                    "clubs": club_links.get(person.id, [])[:3],
                    "seasons_played": ccs.seasons_played,
                    "teams_count": ccs.teams_count,
                    "matches_coached": ccs.matches_coached,
                    "wins": ccs.wins,
                    "losses": ccs.losses,
                    "win_pct": m.get("win_pct"),
                    "tiebreaks_played": ccs.tiebreaks_played,
                    "tiebreaks_won": ccs.tiebreaks_won,
                    "timeouts_called": ccs.timeouts_called,
                    "timeouts_effective": ccs.timeouts_effective,
                    "timeout_efficiency_pct": m.get("timeout_efficiency_pct"),
                    "avg_timeout_rating": m.get("avg_timeout_rating"),
                    "substitutions_made": ccs.substitutions_made,
                    "roles": roles,
                }
            )
    else:
        stmt = (
            select(CoachSeasonStatisticsModel, PersonModel, SeasonModel.code, ClubModel.name)
            .join(PersonModel, CoachSeasonStatisticsModel.person_id == PersonModel.id)
            .join(SeasonModel, CoachSeasonStatisticsModel.season_id == SeasonModel.id)
            .join(TeamSeasonModel, CoachSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
            .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        )
        if q and q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
        if season:
            stmt = stmt.where(SeasonModel.code == season)
        if club_id is not None:
            stmt = stmt.where(TeamSeasonModel.club_id == club_id)
        if div_enum:
            stmt = stmt.where(PoolModel.division == div_enum)
        if gen_enum:
            stmt = stmt.where(PoolModel.gender == gen_enum)
        if cat_enum:
            stmt = stmt.where(PoolModel.category == cat_enum)

        grouped: dict[int, dict[str, Any]] = {}
        for css, person, scode, cname in session.execute(stmt).all():
            sm = as_dict(css.metrics)
            acc = grouped.setdefault(
                person.id,
                {
                    "id": person.id,
                    "full_name": person.full_name,
                    "licence": person.licence,
                    "clubs_set": set(),
                    "seasons_set": set(),
                    "teams_set": set(),
                    "matches_coached": 0,
                    "wins": 0,
                    "losses": 0,
                    "tiebreaks_played": 0,
                    "tiebreaks_won": 0,
                    "timeouts_called": 0,
                    "timeouts_effective": 0,
                    "timeout_rating_sum": 0.0,
                    "timeout_rating_count": 0,
                    "substitutions_made": 0,
                    "roles": defaultdict(int),
                },
            )
            if cname:
                acc["clubs_set"].add(cname)
            acc["seasons_set"].add(scode)
            acc["teams_set"].add(css.team_season_id)
            acc["matches_coached"] += css.matches_coached
            acc["wins"] += css.wins
            acc["losses"] += css.losses
            acc["tiebreaks_played"] += css.tiebreaks_played
            acc["tiebreaks_won"] += css.tiebreaks_won
            acc["timeouts_called"] += css.timeouts_called
            acc["timeouts_effective"] += css.timeouts_effective
            acc["timeout_rating_sum"] += float(sm.get("timeout_rating_sum", 0.0) or 0.0)
            acc["timeout_rating_count"] += int(sm.get("timeout_rating_count", 0) or 0)
            acc["substitutions_made"] += css.substitutions_made
            for rk, rv in as_dict(sm.get("roles")).items():
                acc["roles"][str(rk)] += int(rv or 0)

        for acc in grouped.values():
            roles_dict = dict(acc["roles"])
            if role_enum and role_enum.value not in roles_dict:
                continue
            if acc["matches_coached"] < min_matches:
                continue
            decided = acc["wins"] + acc["losses"]
            items.append(
                {
                    "id": acc["id"],
                    "full_name": acc["full_name"],
                    "licence": acc["licence"],
                    "clubs": sorted(acc["clubs_set"])[:3] or club_links.get(acc["id"], [])[:3],
                    "seasons_played": len(acc["seasons_set"]),
                    "teams_count": len(acc["teams_set"]),
                    "matches_coached": acc["matches_coached"],
                    "wins": acc["wins"],
                    "losses": acc["losses"],
                    "win_pct": safe_pct(acc["wins"], decided),
                    "tiebreaks_played": acc["tiebreaks_played"],
                    "tiebreaks_won": acc["tiebreaks_won"],
                    "timeouts_called": acc["timeouts_called"],
                    "timeouts_effective": acc["timeouts_effective"],
                    "timeout_efficiency_pct": safe_pct(acc["timeouts_effective"], acc["timeouts_called"]),
                    "avg_timeout_rating": (
                        round(acc["timeout_rating_sum"] / acc["timeout_rating_count"], 2)
                        if acc["timeout_rating_count"] > 0
                        else None
                    ),
                    "substitutions_made": acc["substitutions_made"],
                    "roles": roles_dict,
                }
            )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "name":
        items.sort(key=lambda x: str(x["full_name"]).upper(), reverse=reverse)
    else:
        valid = {"matches_coached", "win_pct", "wins", "timeout_efficiency_pct", "avg_timeout_rating", "tiebreaks_won"}
        field = sort_by if sort_by in valid else "matches_coached"
        items.sort(
            key=lambda x: (
                x[field] is not None,
                float(x[field]) if x[field] is not None else -1e9,
                x["matches_coached"],
            ),
            reverse=reverse,
        )
    return paginate(items, page, per_page)


def list_referees(
    session: Session,
    *,
    q: str | None = None,
    season: str | None = None,
    role: str | None = None,
    min_matches: int = 0,
    sort_by: str = "matches_officiated",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter referees / match officials."""
    role_enum = parse_enum_param(RoleReferee, role)
    items: list[dict[str, Any]] = []

    if not season:
        stmt = select(RefereeCareerStatisticsModel, PersonModel).join(
            PersonModel, RefereeCareerStatisticsModel.person_id == PersonModel.id
        )
        if q and q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
        for rcs, person in session.execute(stmt).all():
            m = as_dict(rcs.metrics)
            roles = as_dict(m.get("roles"))
            if role_enum and role_enum.value not in roles:
                continue
            if rcs.matches_officiated < min_matches:
                continue
            items.append(
                {
                    "id": person.id,
                    "full_name": person.full_name,
                    "licence": person.licence,
                    "default_league_code": person.default_league_code,
                    "seasons_played": rcs.seasons_played,
                    "matches_officiated": rcs.matches_officiated,
                    "matches_first_ref": rcs.matches_first_ref,
                    "matches_second_ref": rcs.matches_second_ref,
                    "matches_scorer": rcs.matches_scorer,
                    "five_set_matches": rcs.five_set_matches,
                    "tiebreak_pct": m.get("tiebreak_pct"),
                    "avg_duration_minutes": m.get("avg_duration_minutes"),
                    "home_win_pct": m.get("home_win_pct"),
                    "sanctions_issued": rcs.sanctions_issued,
                    "roles": roles,
                }
            )
    else:
        stmt = (
            select(RefereeSeasonStatisticsModel, PersonModel)
            .join(PersonModel, RefereeSeasonStatisticsModel.person_id == PersonModel.id)
            .join(SeasonModel, RefereeSeasonStatisticsModel.season_id == SeasonModel.id)
            .where(SeasonModel.code == season)
        )
        if q and q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(PersonModel.full_name.ilike(like), PersonModel.licence.ilike(like)))
        for rss, person in session.execute(stmt).all():
            m = as_dict(rss.metrics)
            roles = as_dict(m.get("roles"))
            if role_enum and role_enum.value not in roles:
                continue
            if rss.matches_officiated < min_matches:
                continue
            items.append(
                {
                    "id": person.id,
                    "full_name": person.full_name,
                    "licence": person.licence,
                    "default_league_code": person.default_league_code,
                    "seasons_played": 1,
                    "matches_officiated": rss.matches_officiated,
                    "matches_first_ref": rss.matches_first_ref,
                    "matches_second_ref": rss.matches_second_ref,
                    "matches_scorer": rss.matches_scorer,
                    "five_set_matches": rss.five_set_matches,
                    "tiebreak_pct": m.get("tiebreak_pct"),
                    "avg_duration_minutes": m.get("avg_duration_minutes"),
                    "home_win_pct": m.get("home_win_pct"),
                    "sanctions_issued": rss.sanctions_issued,
                    "roles": roles,
                }
            )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "name":
        items.sort(key=lambda x: str(x["full_name"]).upper(), reverse=reverse)
    else:
        valid = {
            "matches_officiated",
            "matches_first_ref",
            "five_set_matches",
            "avg_duration_minutes",
            "sanctions_issued",
        }
        field = sort_by if sort_by in valid else "matches_officiated"
        items.sort(
            key=lambda x: (
                x[field] is not None,
                float(x[field]) if x[field] is not None else -1e9,
                x["matches_officiated"],
            ),
            reverse=reverse,
        )
    return paginate(items, page, per_page)


def list_venues(
    session: Session,
    *,
    q: str | None = None,
    department: str | None = None,
    geocoded_only: bool = False,
    min_matches: int = 0,
    sort_by: str = "matches_count",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 30,
) -> dict[str, Any]:
    """List and filter volleyball gymnasiums / sports halls."""
    norm_dept = normalize_department_code(department)
    match_counts = dict(
        session.execute(
            select(MatchModel.venue_id, func.count(MatchModel.id))
            .where(MatchModel.venue_id.is_not(None))
            .group_by(MatchModel.venue_id)
        ).all()
    )
    stmt = select(VenueModel).options(SAFE_VENUE_LOAD, selectinload(VenueModel.address).options(SAFE_ADDRESS_LOAD))
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(VenueModel.name.ilike(like), VenueModel.city.ilike(like), VenueModel.postal_code.ilike(like))
        )
    if geocoded_only:
        stmt = stmt.where(VenueModel.latitude.is_not(None), VenueModel.longitude.is_not(None))

    items: list[dict[str, Any]] = []
    for v in session.scalars(stmt).all():
        dept = normalize_department_code(
            (v.address.department if v.address else None)
            or (v.postal_code[:2] if v.postal_code and len(v.postal_code) >= 2 else None)
        )
        if norm_dept and dept != norm_dept:
            continue
        cnt = int(match_counts.get(v.id, 0) or 0)
        if cnt < min_matches:
            continue
        items.append(
            {
                "id": v.id,
                "name": v.name,
                "city": v.city,
                "postal_code": v.postal_code,
                "department": dept,
                "surface": v.surface,
                "capacity": v.capacity,
                "has_geocoding": v.latitude is not None and v.longitude is not None,
                "matches_count": cnt,
            }
        )

    reverse = sort_dir.lower() != "asc"
    if sort_by == "name":
        items.sort(key=lambda x: str(x["name"]).upper(), reverse=reverse)
    elif sort_by == "city":
        items.sort(key=lambda x: str(x["city"] or "").upper(), reverse=reverse)
    else:
        field = sort_by if sort_by in {"matches_count", "capacity"} else "matches_count"
        items.sort(
            key=lambda x: (x[field] is not None, int(x[field]) if x[field] is not None else -1),
            reverse=reverse,
        )
    return paginate(items, page, per_page)


def list_entities(session: Session) -> list[dict[str, Any]]:
    """Return all governing entities (leagues/committees) with aggregated statistics."""
    rows = session.execute(
        select(EntityModel, EntityStatisticsModel)
        .outerjoin(EntityStatisticsModel, EntityStatisticsModel.entity_id == EntityModel.id)
        .order_by(EntityModel.name)
    ).all()
    out: list[dict[str, Any]] = []
    for ent, st in rows:
        m = as_dict(st.metrics) if st else {}
        out.append(
            {
                "id": ent.id,
                "code_ffvb": ent.code_ffvb,
                "name": ent.name,
                "echelon": ent.echelon.value,
                "region": resolve_region(None, ent.code_ffvb),
                "president": ent.president,
                "website": ent.website,
                "email": ent.email,
                "seasons_count": st.seasons_count if st else 0,
                "competitions_count": st.competitions_count if st else 0,
                "pools_count": st.pools_count if st else 0,
                "clubs_count": st.clubs_count if st else 0,
                "teams_count": st.teams_count if st else 0,
                "matches_total": st.matches_total if st else 0,
                "matches_played": st.matches_played if st else 0,
                "fdme_count": st.fdme_count if st else 0,
                "unique_players": st.unique_players if st else 0,
                "fdme_coverage_pct": m.get("fdme_coverage_pct"),
                "tiebreak_pct": m.get("tiebreak_pct"),
                "home_win_pct": m.get("home_win_pct"),
                "ffvb_url": ffvb_competition_url(ent.code_ffvb),
            }
        )
    return out


# Keep unused helper imports clean if needed
_KEEP = (AddressModel, MatchCoachModel, MatchRefereeModel, safe_div)
