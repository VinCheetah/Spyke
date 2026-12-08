"""Centralized query and match-analysis helpers for Spyke statistics."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, selectinload

from spyke.application.statistics.match_analyzer import (
    MatchAnalysis,
    MatchPlayerInput,
    SetInput,
    analyze_match,
)
from spyke.domain.enums import MatchStatus, Side
from spyke.domain.rules.service_timeline import SanctionInput, SetTeamInput, SubstitutionInput, TimeoutInput
from spyke.infrastructure.database.models.models import (
    ClubModel,
    ClubSeasonStatisticsModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CoachSeasonStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    DataAnomalyModel,
    EntityModel,
    EntitySeasonStatisticsModel,
    EntityStatisticsModel,
    MatchModel,
    MatchPlayerModel,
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
    RefereeCareerStatisticsModel,
    RefereeSeasonStatisticsModel,
    SeasonModel,
    TeamMatchStatisticsModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    TeamStatisticsModel,
)
from spyke.infrastructure.ffvb.dto import FdmeRecord


def analyze_fdme_record(fdme: FdmeRecord) -> MatchAnalysis:
    """Run full match & set analysis directly on an in-memory ``FdmeRecord`` (without database)."""
    team_left = fdme.team_data[0] if len(fdme.team_data) >= 1 else None
    team_right = fdme.team_data[1] if len(fdme.team_data) >= 2 else None

    players: list[MatchPlayerInput] = []
    jersey_pid: dict[tuple[Side, str], int] = {}
    synthetic_pid = 1
    for side, td in ((Side.HOME, team_left), (Side.AWAY, team_right)):
        if td is None:
            continue
        for pl in td.players:
            pid = synthetic_pid
            synthetic_pid += 1
            j_int = int(pl.jersey) if pl.jersey and pl.jersey.isdigit() else None
            if pl.jersey:
                jersey_pid[(side, pl.jersey.lstrip("0") or pl.jersey)] = pid
                jersey_pid[(side, pl.jersey)] = pid
            players.append(
                MatchPlayerInput(
                    person_id=pid,
                    team_season_id=None,
                    side=side,
                    jersey=j_int,
                    is_captain=pl.is_captain,
                    is_libero=pl.is_libero,
                )
            )

    def _lookup_pid(side: Side, jersey: str | None) -> int | None:
        if not jersey:
            return None
        return jersey_pid.get((side, jersey)) or jersey_pid.get((side, jersey.lstrip("0") or jersey))

    sets_in: list[SetInput] = []
    for s in fdme.sets:
        if s.score is not None:
            hs, as_ = s.score
        elif (
            s.left_team_data
            and s.right_team_data
            and s.left_team_data.points is not None
            and s.right_team_data.points is not None
        ):
            hs, as_ = s.left_team_data.points, s.right_team_data.points
        else:
            continue

        def _make_side(side: Side, td_set: Any | None) -> SetTeamInput:
            if td_set is None:
                return SetTeamInput(side=side)
            pids = {pos: _lookup_pid(side, j_str) for pos, j_str in td_set.formation.items()}
            subs = [
                SubstitutionInput(
                    side=side,
                    position=sub.position,
                    player_in_jersey=sub.player_in,
                    player_out_jersey=sub.player_out,
                    player_in_id=_lookup_pid(side, sub.player_in),
                    player_out_id=_lookup_pid(side, sub.player_out),
                    team_score=sub.team_score,
                    opponent_score=sub.opponent_score,
                    is_closed=sub.is_closed,
                    order_index=idx,
                )
                for idx, sub in enumerate(td_set.replacements)
            ]
            tos = [
                TimeoutInput(
                    side=side,
                    team_score=to.team_score,
                    opponent_score=to.opponent_score,
                    order_index=idx,
                )
                for idx, to in enumerate(td_set.timeouts)
            ]
            return SetTeamInput(
                side=side,
                formation=dict(td_set.formation),
                player_ids=pids,
                services=dict(td_set.services),
                first_server=td_set.first_server,
                had_initial_x=td_set.had_initial_x,
                final_service_position=td_set.final_service_position,
                substitutions=subs,
                timeouts=tos,
            )

        sets_in.append(
            SetInput(
                number=s.number,
                home_score=hs,
                away_score=as_,
                first_serving_side=s.first_serving_side,
                duration_minutes=s.duration_minutes,
                court_switch_home_score=s.court_switch_score[0] if s.court_switch_score else None,
                court_switch_away_score=s.court_switch_score[1] if s.court_switch_score else None,
                home=_make_side(Side.HOME, s.left_team_data),
                away=_make_side(Side.AWAY, s.right_team_data),
            )
        )

    left_is_a = team_left.is_A_team if team_left is not None else True
    sanctions_in: list[SanctionInput] = []
    for sc in fdme.sanctions:
        is_a = sc.team.upper() == "A"
        side = Side.HOME if (is_a == left_is_a) else Side.AWAY
        sanctions_in.append(
            SanctionInput(
                side=side,
                sanction_type=sc.sanction_type,
                player_jersey=sc.player_jersey,
                person_id=_lookup_pid(side, sc.player_jersey),
                team_score=sc.score[0] if sc.score else None,
                opponent_score=sc.score[1] if sc.score else None,
            )
        )

    h_sets = fdme.home_sets
    a_sets = fdme.away_sets
    winner_side: Side | None = None
    if h_sets is not None and a_sets is not None and h_sets != a_sets:
        winner_side = Side.HOME if h_sets > a_sets else Side.AWAY

    return analyze_match(
        match_id=None,
        code=fdme.code or "",
        has_fdme=True,
        home_team_season_id=None,
        away_team_season_id=None,
        winner_side=winner_side,
        home_sets_override=h_sets,
        away_sets_override=a_sets,
        duration_minutes=fdme.total_duration_minutes,
        sets=sets_in,
        players=players,
        sanctions=sanctions_in,
    )


def analyze_match_from_db(session: Session, match: MatchModel) -> MatchAnalysis:
    """Run full match & set analysis (including complete service-turn timelines) from a DB ``MatchModel``."""
    sets_in: list[SetInput] = []
    ordered_sets = sorted(match.sets, key=lambda s: s.number)
    set_ids = [s.id for s in ordered_sets]

    team_states_by_set: dict[tuple[int, Side], MatchSetTeamModel] = {}
    subs_by_set_side: dict[tuple[int, Side], list[SubstitutionInput]] = {}
    tos_by_set_side: dict[tuple[int, Side], list[TimeoutInput]] = {}

    if set_ids:
        for mst in session.scalars(select(MatchSetTeamModel).where(MatchSetTeamModel.match_set_id.in_(set_ids))):
            team_states_by_set[(mst.match_set_id, mst.side)] = mst
        for sub in session.scalars(
            select(MatchSetSubstitutionModel)
            .where(MatchSetSubstitutionModel.match_set_id.in_(set_ids))
            .order_by(MatchSetSubstitutionModel.order_index)
        ):
            subs_by_set_side.setdefault((sub.match_set_id, sub.side), []).append(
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
        for to in session.scalars(
            select(MatchSetTimeoutModel)
            .where(MatchSetTimeoutModel.match_set_id.in_(set_ids))
            .order_by(MatchSetTimeoutModel.order_index)
        ):
            tos_by_set_side.setdefault((to.match_set_id, to.side), []).append(
                TimeoutInput(
                    side=to.side,
                    team_score=to.team_score,
                    opponent_score=to.opponent_score,
                    order_index=to.order_index,
                )
            )

    def _build_side(s_id: int, side: Side) -> SetTeamInput:
        mst = team_states_by_set.get((s_id, side))
        subs = subs_by_set_side.get((s_id, side), ())
        tos = tos_by_set_side.get((s_id, side), ())
        if mst is None:
            return SetTeamInput(side=side, substitutions=subs, timeouts=tos)
        form_int = {int(k): str(v) for k, v in (mst.formation or {}).items() if str(k).isdigit()}
        srv_int = {int(k): [int(x) for x in v] for k, v in (mst.services or {}).items() if str(k).isdigit()}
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

    for s in ordered_sets:
        sets_in.append(
            SetInput(
                number=s.number,
                home_score=s.home_score,
                away_score=s.away_score,
                first_serving_side=s.first_serving_side,
                duration_minutes=s.duration_minutes,
                court_switch_home_score=s.court_switch_home_score,
                court_switch_away_score=s.court_switch_away_score,
                home=_build_side(s.id, Side.HOME),
                away=_build_side(s.id, Side.AWAY),
            )
        )

    players_in = [
        MatchPlayerInput(
            person_id=mp.person_id,
            team_season_id=mp.team_season_id,
            side=mp.side,
            jersey=mp.jersey,
            is_captain=mp.is_captain,
            is_libero=mp.is_libero,
        )
        for mp in match.players
    ]
    sanctions_in = [
        SanctionInput(
            side=sc.side,
            sanction_type=sc.sanction_type,
            player_jersey=sc.player_jersey,
            person_id=sc.person_id,
            team_score=sc.team_score,
            opponent_score=sc.opponent_score,
        )
        for sc in match.sanctions
    ]

    winner_side: Side | None = None
    if match.winner_team_id is not None:
        if match.winner_team_id == match.home_team_id:
            winner_side = Side.HOME
        elif match.winner_team_id == match.away_team_id:
            winner_side = Side.AWAY

    return analyze_match(
        match_id=match.id,
        code=match.code,
        has_fdme=match.has_fdme,
        home_team_season_id=match.home_team_id,
        away_team_season_id=match.away_team_id,
        winner_side=winner_side,
        home_sets_override=match.home_sets,
        away_sets_override=match.away_sets,
        duration_minutes=match.duration_minutes,
        sets=sets_in,
        players=players_in,
        sanctions=sanctions_in,
    )


def get_player_summary(
    session: Session,
    person_id: int,
    *,
    season_code: str | None = None,
) -> dict[str, Any]:
    """Return career and per-season/team statistics for a player."""
    person = session.scalar(select(PersonModel).where(PersonModel.id == person_id))
    if person is None:
        return {}
    career = session.scalar(
        select(PlayerCareerStatisticsModel).where(PlayerCareerStatisticsModel.person_id == person_id)
    )

    stmt = (
        select(PlayerSeasonStatisticsModel, SeasonModel.code, TeamSeasonModel.name, PoolModel.code, PoolModel.name)
        .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .where(PlayerSeasonStatisticsModel.person_id == person_id)
        .order_by(desc(SeasonModel.start_year), PoolModel.code)
    )
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
    season_rows = list(session.execute(stmt).all())

    recent_matches = list(
        session.execute(
            select(PlayerMatchStatisticsModel, MatchModel, MatchPlayerModel.jersey)
            .join(MatchModel, PlayerMatchStatisticsModel.match_id == MatchModel.id)
            .join(
                MatchPlayerModel,
                (MatchPlayerModel.match_id == PlayerMatchStatisticsModel.match_id)
                & (MatchPlayerModel.person_id == PlayerMatchStatisticsModel.person_id)
                & (MatchPlayerModel.team_season_id == PlayerMatchStatisticsModel.team_season_id),
            )
            .where(PlayerMatchStatisticsModel.person_id == person_id)
            .options(selectinload(MatchModel.home_team), selectinload(MatchModel.away_team))
            .order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id))
            .limit(15)
        ).all()
    )

    return {
        "person": {
            "id": person.id,
            "full_name": person.full_name,
            "licence": person.licence,
            "default_league_code": person.default_league_code,
        },
        "career": (
            {
                "seasons_played": career.seasons_played,
                "teams_count": career.teams_count,
                "clubs_count": career.clubs_count,
                "matches_listed": career.matches_listed,
                "matches_played": career.matches_played,
                "sets_started": career.sets_started,
                "sets_subbed_in": career.sets_subbed_in,
                "sets_played": career.sets_played,
                "wins": career.wins,
                "losses": career.losses,
                "service_turns": career.service_turns,
                "serves_attempted": career.serves_attempted,
                "points_won_serving": career.points_won_serving,
                "max_service_run": career.max_service_run,
                "sanctions_count": career.sanctions_count,
                "metrics": career.metrics,
            }
            if career
            else None
        ),
        "seasons": [
            {
                "season": scode,
                "team_season_id": pss.team_season_id,
                "team": tname,
                "pool_code": pcode,
                "pool_name": pname,
                "matches_listed": pss.matches_listed,
                "matches_played": pss.matches_played,
                "sets_played": pss.sets_played,
                "service_turns": pss.service_turns,
                "points_won_serving": pss.points_won_serving,
                "metrics": pss.metrics,
            }
            for pss, scode, tname, pcode, pname in season_rows
        ],
        "recent_matches": [
            {
                "match_id": m.id,
                "code": m.code,
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "home": m.home_team.name if m.home_team else None,
                "away": m.away_team.name if m.away_team else None,
                "score": f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else None,
                "jersey": jersey,
                "sets_started": pms.sets_started,
                "sets_subbed_in": pms.sets_subbed_in,
                "sets_played": pms.sets_played,
                "service_turns": pms.service_turns,
                "points_won_serving": pms.points_won_serving,
                "max_service_run": pms.max_service_run,
                "metrics": pms.metrics,
            }
            for pms, m, jersey in recent_matches
        ],
    }


def get_coach_summary(
    session: Session,
    person_id: int,
    *,
    season_code: str | None = None,
) -> dict[str, Any]:
    """Return career and seasonal statistics for a coach / staff official."""
    person = session.scalar(select(PersonModel).where(PersonModel.id == person_id))
    if person is None:
        return {}
    career = session.scalar(select(CoachCareerStatisticsModel).where(CoachCareerStatisticsModel.person_id == person_id))
    stmt = (
        select(CoachSeasonStatisticsModel, SeasonModel.code, TeamSeasonModel.name, PoolModel.code)
        .join(SeasonModel, CoachSeasonStatisticsModel.season_id == SeasonModel.id)
        .join(TeamSeasonModel, CoachSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .where(CoachSeasonStatisticsModel.person_id == person_id)
        .order_by(desc(SeasonModel.start_year), PoolModel.code)
    )
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
    rows = list(session.execute(stmt).all())
    return {
        "person": {"id": person.id, "full_name": person.full_name, "licence": person.licence},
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
                "metrics": career.metrics,
            }
            if career
            else None
        ),
        "seasons": [
            {
                "season": scode,
                "team": tname,
                "pool_code": pcode,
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
                "sanctions_count": css.sanctions_count,
                "metrics": css.metrics,
            }
            for css, scode, tname, pcode in rows
        ],
    }


def get_referee_summary(
    session: Session,
    person_id: int,
    *,
    season_code: str | None = None,
) -> dict[str, Any]:
    """Return career and seasonal statistics for a referee / match official."""
    person = session.scalar(select(PersonModel).where(PersonModel.id == person_id))
    if person is None:
        return {}
    career = session.scalar(
        select(RefereeCareerStatisticsModel).where(RefereeCareerStatisticsModel.person_id == person_id)
    )
    stmt = (
        select(RefereeSeasonStatisticsModel, SeasonModel.code)
        .join(SeasonModel, RefereeSeasonStatisticsModel.season_id == SeasonModel.id)
        .where(RefereeSeasonStatisticsModel.person_id == person_id)
        .order_by(desc(SeasonModel.start_year))
    )
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
    rows = list(session.execute(stmt).all())
    return {
        "person": {"id": person.id, "full_name": person.full_name, "licence": person.licence},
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
                "metrics": career.metrics,
            }
            if career
            else None
        ),
        "seasons": [
            {
                "season": scode,
                "matches_officiated": rss.matches_officiated,
                "matches_first_ref": rss.matches_first_ref,
                "matches_second_ref": rss.matches_second_ref,
                "matches_scorer": rss.matches_scorer,
                "five_set_matches": rss.five_set_matches,
                "total_duration_minutes": rss.total_duration_minutes,
                "sanctions_issued": rss.sanctions_issued,
                "metrics": rss.metrics,
            }
            for rss, scode in rows
        ],
    }


def get_team_season_summary(session: Session, team_season_id: int) -> dict[str, Any]:
    """Return detailed team season stats, multi-season team stats, and player leaderboard."""
    ts = session.scalar(
        select(TeamSeasonModel)
        .where(TeamSeasonModel.id == team_season_id)
        .options(
            selectinload(TeamSeasonModel.season),
            selectinload(TeamSeasonModel.pool),
            selectinload(TeamSeasonModel.competition),
            selectinload(TeamSeasonModel.club),
        )
    )
    if ts is None:
        return {}
    tss = session.scalar(
        select(TeamSeasonStatisticsModel).where(TeamSeasonStatisticsModel.team_season_id == team_season_id)
    )
    team_career = (
        session.scalar(select(TeamStatisticsModel).where(TeamStatisticsModel.team_id == ts.team_id))
        if ts.team_id is not None
        else None
    )
    player_stats = list(
        session.execute(
            select(PlayerSeasonStatisticsModel, PersonModel.full_name, PersonModel.licence)
            .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
            .where(PlayerSeasonStatisticsModel.team_season_id == team_season_id)
            .order_by(
                desc(PlayerSeasonStatisticsModel.points_won_serving),
                desc(PlayerSeasonStatisticsModel.sets_played),
            )
        ).all()
    )
    return {
        "team_season": {
            "id": ts.id,
            "name": ts.name,
            "season": ts.season.code,
            "pool_code": ts.pool.code,
            "pool_name": ts.pool.name,
            "competition": ts.competition.name,
            "club": ts.club.name if ts.club else None,
        },
        "season_stats": (
            {
                "matches_played": tss.matches_played,
                "wins": tss.wins,
                "losses": tss.losses,
                "forfeits": tss.forfeits,
                "sets_won": tss.sets_won,
                "sets_lost": tss.sets_lost,
                "points_for": tss.points_for,
                "points_against": tss.points_against,
                "metrics": tss.metrics,
            }
            if tss
            else None
        ),
        "career_stats": (
            {
                "seasons_played": team_career.seasons_played,
                "matches_played": team_career.matches_played,
                "wins": team_career.wins,
                "losses": team_career.losses,
                "sets_won": team_career.sets_won,
                "sets_lost": team_career.sets_lost,
                "metrics": team_career.metrics,
            }
            if team_career
            else None
        ),
        "players": [
            {
                "person_id": pss.person_id,
                "full_name": fname,
                "licence": lic,
                "matches_listed": pss.matches_listed,
                "matches_played": pss.matches_played,
                "sets_played": pss.sets_played,
                "service_turns": pss.service_turns,
                "points_won_serving": pss.points_won_serving,
                "metrics": pss.metrics,
            }
            for pss, fname, lic in player_stats
        ],
    }


def get_club_summary(session: Session, club_id: int, *, season_code: str | None = None) -> dict[str, Any]:
    """Return global and seasonal club statistics."""
    club = session.scalar(select(ClubModel).where(ClubModel.id == club_id))
    if club is None:
        return {}
    overall = session.scalar(select(ClubStatisticsModel).where(ClubStatisticsModel.club_id == club_id))
    stmt = (
        select(ClubSeasonStatisticsModel, SeasonModel.code)
        .join(SeasonModel, ClubSeasonStatisticsModel.season_id == SeasonModel.id)
        .where(ClubSeasonStatisticsModel.club_id == club_id)
        .order_by(desc(SeasonModel.start_year))
    )
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
    season_rows = list(session.execute(stmt).all())
    return {
        "club": {"id": club.id, "code_ffvb": club.code_ffvb, "name": club.name, "city": club.city},
        "overall": (
            {
                "seasons_played": overall.seasons_played,
                "teams_count": overall.teams_count,
                "matches_played": overall.matches_played,
                "wins": overall.wins,
                "losses": overall.losses,
                "sets_won": overall.sets_won,
                "sets_lost": overall.sets_lost,
                "metrics": overall.metrics,
            }
            if overall
            else None
        ),
        "seasons": [
            {
                "season": scode,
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
                "metrics": cs.metrics,
            }
            for cs, scode in season_rows
        ],
    }


def get_pool_summary(session: Session, pool_id: int) -> dict[str, Any]:
    """Return pool analytical summary, standings, and top servers."""
    pool = session.scalar(
        select(PoolModel)
        .where(PoolModel.id == pool_id)
        .options(selectinload(PoolModel.season), selectinload(PoolModel.competition), selectinload(PoolModel.organizer))
    )
    if pool is None:
        return {}
    pstats = session.scalar(select(PoolStatisticsModel).where(PoolStatisticsModel.pool_id == pool_id))
    standings = list(
        session.execute(
            select(TeamSeasonModel, TeamSeasonStatisticsModel)
            .outerjoin(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .where(TeamSeasonModel.pool_id == pool_id)
        ).all()
    )
    standings.sort(
        key=lambda pair: (
            -(int((pair[1].metrics or {}).get("ranking_points", pair[1].wins * 3)) if pair[1] else 0),
            -(pair[1].wins if pair[1] else 0),
            -((pair[1].sets_won - pair[1].sets_lost) if pair[1] else 0),
            -((pair[1].points_for - pair[1].points_against) if pair[1] else 0),
            pair[0].name,
        )
    )
    top_servers = list(
        session.execute(
            select(PlayerSeasonStatisticsModel, PersonModel.full_name, TeamSeasonModel.name)
            .join(PersonModel, PlayerSeasonStatisticsModel.person_id == PersonModel.id)
            .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .where(TeamSeasonModel.pool_id == pool_id)
            .order_by(desc(PlayerSeasonStatisticsModel.points_won_serving))
            .limit(10)
        ).all()
    )
    return {
        "pool": {
            "id": pool.id,
            "code": pool.code,
            "name": pool.name,
            "season": pool.season.code,
            "organizer": pool.organizer.code_ffvb,
            "competition": pool.competition.name,
            "division": pool.division.value,
            "category": pool.category.value,
            "gender": pool.gender.value,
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
                "metrics": pstats.metrics,
            }
            if pstats
            else None
        ),
        "standings": [
            {
                "rank": idx,
                "team_season_id": ts.id,
                "team": ts.name,
                "ranking_points": (st.metrics or {}).get("ranking_points", 0) if st else 0,
                "matches_played": st.matches_played if st else 0,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
                "sets_won": st.sets_won if st else 0,
                "sets_lost": st.sets_lost if st else 0,
                "points_for": st.points_for if st else 0,
                "points_against": st.points_against if st else 0,
                "metrics": st.metrics if st else {},
            }
            for idx, (ts, st) in enumerate(standings, start=1)
        ],
        "top_servers": [
            {
                "person_id": pss.person_id,
                "full_name": fname,
                "team": tname,
                "sets_played": pss.sets_played,
                "service_turns": pss.service_turns,
                "points_won_serving": pss.points_won_serving,
                "metrics": pss.metrics,
            }
            for pss, fname, tname in top_servers
        ],
    }


def get_competition_summary(session: Session, competition_id: int) -> dict[str, Any]:
    """Return competition-level statistics and pool breakdown."""
    comp = session.scalar(
        select(CompetitionModel)
        .where(CompetitionModel.id == competition_id)
        .options(selectinload(CompetitionModel.season), selectinload(CompetitionModel.organizer))
    )
    if comp is None:
        return {}
    cstats = session.scalar(
        select(CompetitionStatisticsModel).where(CompetitionStatisticsModel.competition_id == competition_id)
    )
    return {
        "competition": {
            "id": comp.id,
            "name": comp.name,
            "season": comp.season.code,
            "organizer": comp.organizer.code_ffvb,
            "echelon": comp.echelon.value,
        },
        "stats": (
            {
                "pools_count": cstats.pools_count,
                "teams_count": cstats.teams_count,
                "clubs_count": cstats.clubs_count,
                "matches_total": cstats.matches_total,
                "matches_played": cstats.matches_played,
                "fdme_count": cstats.fdme_count,
                "tiebreak_matches": cstats.tiebreak_matches,
                "unique_players": cstats.unique_players,
                "metrics": cstats.metrics,
            }
            if cstats
            else None
        ),
    }


def get_entity_summary(session: Session, entity_id: int, *, season_code: str | None = None) -> dict[str, Any]:
    """Return overall and seasonal statistics for a governing entity."""
    entity = session.scalar(select(EntityModel).where(EntityModel.id == entity_id))
    if entity is None:
        return {}
    overall = session.scalar(select(EntityStatisticsModel).where(EntityStatisticsModel.entity_id == entity_id))
    stmt = (
        select(EntitySeasonStatisticsModel, SeasonModel.code)
        .join(SeasonModel, EntitySeasonStatisticsModel.season_id == SeasonModel.id)
        .where(EntitySeasonStatisticsModel.entity_id == entity_id)
        .order_by(desc(SeasonModel.start_year))
    )
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
    season_rows = list(session.execute(stmt).all())
    return {
        "entity": {
            "id": entity.id,
            "code_ffvb": entity.code_ffvb,
            "name": entity.name,
            "echelon": entity.echelon.value,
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
                "metrics": overall.metrics,
            }
            if overall
            else None
        ),
        "seasons": [
            {
                "season": scode,
                "competitions_count": es.competitions_count,
                "pools_count": es.pools_count,
                "clubs_count": es.clubs_count,
                "teams_count": es.teams_count,
                "matches_total": es.matches_total,
                "matches_played": es.matches_played,
                "fdme_count": es.fdme_count,
                "unique_players": es.unique_players,
                "metrics": es.metrics,
            }
            for es, scode in season_rows
        ],
    }


def get_match_stats_snapshot(session: Session, match_id: int) -> MatchStatisticsModel | None:
    """Fetch precomputed ``MatchStatisticsModel`` if present."""
    return session.scalar(select(MatchStatisticsModel).where(MatchStatisticsModel.match_id == match_id))


def get_team_match_stats_snapshots(session: Session, match_id: int) -> list[TeamMatchStatisticsModel]:
    """Fetch precomputed ``TeamMatchStatisticsModel`` rows for a match."""
    return list(
        session.scalars(select(TeamMatchStatisticsModel).where(TeamMatchStatisticsModel.match_id == match_id)).all()
    )


def get_data_anomalies_summary(
    session: Session,
    *,
    category: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    season: str | None = None,
    source: str | None = None,
    q: str | None = None,
    page: int = 1,
    per_page: int = 40,
) -> dict[str, Any]:
    """Return aggregated counts and paginated rows of detected data inconsistencies & corrections."""
    by_category = [
        {"category": cat, "count": int(cnt)}
        for cat, cnt in session.execute(
            select(DataAnomalyModel.category, func.count(DataAnomalyModel.id))
            .group_by(DataAnomalyModel.category)
            .order_by(desc(func.count(DataAnomalyModel.id)))
        ).all()
    ]
    by_status = {
        st: int(cnt)
        for st, cnt in session.execute(
            select(DataAnomalyModel.status, func.count(DataAnomalyModel.id)).group_by(DataAnomalyModel.status)
        ).all()
    }
    by_severity = {
        sev: int(cnt)
        for sev, cnt in session.execute(
            select(DataAnomalyModel.severity, func.count(DataAnomalyModel.id)).group_by(DataAnomalyModel.severity)
        ).all()
    }
    seasons_available = [
        sc
        for sc in session.scalars(
            select(DataAnomalyModel.season_code)
            .where(DataAnomalyModel.season_code.is_not(None))
            .distinct()
            .order_by(desc(DataAnomalyModel.season_code))
        ).all()
        if sc
    ]

    stmt = select(DataAnomalyModel)
    if category:
        stmt = stmt.where(DataAnomalyModel.category == category)
    if status:
        stmt = stmt.where(DataAnomalyModel.status == status)
    if severity:
        stmt = stmt.where(DataAnomalyModel.severity == severity)
    if season:
        stmt = stmt.where(DataAnomalyModel.season_code == season)
    if source:
        stmt = stmt.where(DataAnomalyModel.source == source)
    if q and q.strip():
        pat = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                DataAnomalyModel.match_code.ilike(pat),
                DataAnomalyModel.description.ilike(pat),
                DataAnomalyModel.original_value.ilike(pat),
                DataAnomalyModel.corrected_value.ilike(pat),
            )
        )

    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    lim = max(1, min(per_page, 200))
    pg = max(1, page)
    rows = list(
        session.scalars(
            stmt.order_by(desc(DataAnomalyModel.detected_at), desc(DataAnomalyModel.id))
            .offset((pg - 1) * lim)
            .limit(lim)
        ).all()
    )

    return {
        "total": total,
        "page": pg,
        "per_page": lim,
        "pages": max(1, (total + lim - 1) // lim),
        "summary": {
            "total_all": sum(by_status.values()),
            "by_category": by_category,
            "by_status": by_status,
            "by_severity": by_severity,
            "seasons_available": seasons_available,
        },
        "items": [
            {
                "id": a.id,
                "entity_type": a.entity_type,
                "entity_id": a.entity_id,
                "match_code": a.match_code,
                "season_code": a.season_code,
                "organizer_code": a.organizer_code,
                "category": a.category,
                "severity": a.severity,
                "status": a.status,
                "field_name": a.field_name,
                "original_value": a.original_value,
                "corrected_value": a.corrected_value,
                "description": a.description,
                "source": a.source,
                "detected_at": a.detected_at.isoformat() if a.detected_at else None,
            }
            for a in rows
        ],
    }


def apply_database_anomaly_fixes(session: Session) -> dict[str, int]:
    """Repair known FFVB placeholder dates & 0/0 status bugs in an existing database and log corrections."""
    now_utc = datetime.now(UTC)
    fixed_zero = 0
    fixed_dates = 0

    zero_matches = list(
        session.scalars(
            select(MatchModel)
            .where(
                MatchModel.status == MatchStatus.PLAYED,
                MatchModel.calendar_result == "0/0",
                MatchModel.home_sets == 0,
                MatchModel.away_sets == 0,
            )
            .options(selectinload(MatchModel.sets), selectinload(MatchModel.season), selectinload(MatchModel.organizer))
        ).all()
    )
    for m in zero_matches:
        if m.sets:
            continue
        m.status = MatchStatus.SCHEDULED
        m.home_sets = None
        m.away_sets = None
        m.winner_team_id = None
        fixed_zero += 1
        session.add(
            DataAnomalyModel(
                entity_type="MATCH",
                entity_id=m.id,
                match_code=m.code,
                season_code=m.season.code if m.season else None,
                organizer_code=m.organizer.code_ffvb if m.organizer else None,
                category="ZERO_SCORE_MARKED_PLAYED",
                severity="FIXED",
                status="CORRECTED",
                field_name="status",
                original_value="0/0 (PLAYED)",
                corrected_value="SCHEDULED",
                description="Match au score 0/0 corrigé de PLAYED vers SCHEDULED.",
                source="audit_fix",
                detected_at=now_utc,
            )
        )

    cutoff = date(2005, 1, 1)
    dummy_date_matches = list(
        session.scalars(
            select(MatchModel)
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .where(
                SeasonModel.start_year >= 2010,
                MatchModel.scheduled_date.is_not(None),
                MatchModel.scheduled_date < cutoff,
            )
            .options(selectinload(MatchModel.season), selectinload(MatchModel.organizer))
        ).all()
    )
    for m in dummy_date_matches:
        orig = m.scheduled_date.isoformat() if m.scheduled_date else None
        m.scheduled_date = None
        m.scheduled_at = None
        fixed_dates += 1
        session.add(
            DataAnomalyModel(
                entity_type="MATCH",
                entity_id=m.id,
                match_code=m.code,
                season_code=m.season.code if m.season else None,
                organizer_code=m.organizer.code_ffvb if m.organizer else None,
                category="DATE_OUTSIDE_SEASON",
                severity="FIXED",
                status="CORRECTED",
                field_name="scheduled_date",
                original_value=orig,
                corrected_value="NULL",
                description=f"Date factice FFVB ({orig}) supprimée pour la saison {m.season.code if m.season else ''}.",
                source="audit_fix",
                detected_at=now_utc,
            )
        )

    session.flush()
    return {"zero_score_fixed": fixed_zero, "dummy_dates_fixed": fixed_dates}
