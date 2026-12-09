"""FastAPI web server and REST API for Spyke data exploration and volleyball analytics."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Table, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from spyke.application.news.personalized import PersonalizedNewsService
from spyke.application.statistics.queries import get_data_anomalies_summary
from spyke.config import settings
from spyke.infrastructure.database.models.models import (
    Base,
    ErrorReportCategoryModel,
    ErrorReportModel,
    UserAccountModel,
    UserFollowModel,
    UserOAuthIdentityModel,
    UserSessionModel,
)
from spyke.infrastructure.database.session import get_engine, get_session_factory
from spyke.web.analytics import (
    get_clubs_map_data,
    get_france_overview,
    get_home_showcase,
    get_matches_map_data,
    get_notable_records,
    get_venues_map_data,
)
from spyke.web.auth import get_optional_user, register_auth_routes
from spyke.web.common import get_filter_options
from spyke.web.directory import (
    global_search,
    list_clubs,
    list_coaches,
    list_competitions,
    list_entities,
    list_matches,
    list_players,
    list_pools,
    list_referees,
    list_teams,
    list_venues,
)
from spyke.web.error_reports import ensure_default_error_categories, register_error_report_routes
from spyke.web.logos import resolve_club_logo_file
from spyke.web.profiles import (
    get_club_detail,
    get_coach_detail,
    get_competition_detail,
    get_entity_detail,
    get_match_detail,
    get_player_detail,
    get_player_match_detail,
    get_pool_detail,
    get_referee_detail,
    get_team_detail,
    get_venue_detail,
)

STATIC_DIR = Path(__file__).parent / "static"


def _get_db(request: Request) -> Iterator[Session]:
    factory = cast(sessionmaker[Session], request.app.state.session_maker)
    session = factory()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(_get_db)]


def create_app(
    *,
    engine: Engine | None = None,
    database_url: str | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    """Create and configure the Spyke FastAPI web application."""
    if settings.is_production and settings.secret_key == "dev-secret-key-change-in-production":
        raise RuntimeError("SPYKE_SECRET_KEY doit être défini en production.")
    bound_engine = engine or get_engine(database_url)
    Base.metadata.create_all(
        bound_engine,
        tables=[
            cast(Table, UserAccountModel.__table__),
            cast(Table, UserOAuthIdentityModel.__table__),
            cast(Table, UserSessionModel.__table__),
            cast(Table, UserFollowModel.__table__),
            cast(Table, ErrorReportCategoryModel.__table__),
            cast(Table, ErrorReportModel.__table__),
        ],
        checkfirst=True,
    )
    session_maker = get_session_factory(bound_engine)
    with session_maker() as init_session:
        ensure_default_error_categories(init_session)
    logos_data_dir = data_dir or settings.data_dir

    app = FastAPI(
        title="Spyke — Exploration & Analytique Volleyball FFVB",
        version="0.1.0",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.session_maker = session_maker
    app.state.data_dir = logos_data_dir
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    register_auth_routes(app)
    register_error_report_routes(app)

    # ── Meta & Showcase ────────────────────────────────────────────────────

    @app.get("/api/health")
    def api_health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/filters")
    def api_filters(session: DbSession) -> dict[str, Any]:
        return get_filter_options(session)

    @app.get("/api/home")
    def api_home(request: Request, session: DbSession) -> dict[str, Any]:
        from spyke.infrastructure.database.models.models import ClubModel
        from spyke.web.logos import club_public_logo_url

        payload = get_home_showcase(session)
        user = get_optional_user(request, session)
        if user is None:
            payload["personalized"] = {
                "authenticated": False,
                "followed_count": 0,
                "items": [],
                "summary": {"highlights": 0, "results": 0, "upcoming": 0, "total": 0},
            }
        else:
            prefs = user.preferences or {}
            win_days = int(prefs.get("news_window_days", 14) or 14)
            feed = PersonalizedNewsService(session).get_feed(
                user.id,
                window_days=win_days,
                include_results=bool(prefs.get("include_results", True)),
                include_upcoming=bool(prefs.get("include_upcoming", True)),
                limit=10,
            )
            items = list(feed["items"])
            p_club_ids = {int(it["club_id"]) for it in items if it.get("club_id") is not None}
            if p_club_ids:
                clubs_map = {
                    cl.id: club_public_logo_url(cl)
                    for cl in session.scalars(select(ClubModel).where(ClubModel.id.in_(list(p_club_ids)))).all()
                }
                for it in items:
                    cid = it.get("club_id")
                    it["club_logo_url"] = clubs_map.get(int(cid)) if cid is not None else None
            payload["personalized"] = {
                "authenticated": True,
                "followed_count": feed["followed_count"],
                "window_days": feed["window_days"],
                "items": items,
                "upcoming": feed["upcoming"][:5],
                "summary": feed["summary"],
            }
        return payload

    @app.get("/api/news")
    def api_news(
        session: DbSession,
        limit: Annotated[int, Query(ge=1, le=100)] = 24,
    ) -> dict[str, Any]:
        from spyke.application.news.service import get_active_news

        return get_active_news(session, limit=limit)

    @app.get("/api/news/criteria")
    def api_news_criteria() -> dict[str, Any]:
        from spyke.application.news.registry import get_criteria_registry_summary

        items = get_criteria_registry_summary()
        return {"count": len(items), "criteria": items}

    @app.get("/api/db/layers")
    def api_db_layers(session: DbSession) -> dict[str, Any]:
        from spyke.application.database.layers import DatabaseLayerManager

        return DatabaseLayerManager(session).get_all_layers()

    @app.get("/api/search")
    def api_search(
        session: DbSession,
        q: Annotated[str, Query(description="Terme de recherche global")] = "",
        limit: Annotated[int, Query(ge=1, le=30)] = 8,
    ) -> dict[str, Any]:
        return global_search(session, q, limit=limit)

    # ── Directories / Search Pages ─────────────────────────────────────────

    @app.get("/api/players")
    def api_players(
        session: DbSession,
        q: str | None = None,
        season: str | None = None,
        gender: str | None = None,
        category: str | None = None,
        division: str | None = None,
        echelon: str | None = None,
        entity_id: int | None = None,
        club_id: int | None = None,
        position: Annotated[int | None, Query(ge=1, le=6)] = None,
        role: str | None = None,
        is_captain: bool | None = None,
        is_libero: bool | None = None,
        min_matches: Annotated[int, Query(ge=0)] = 0,
        min_serves: Annotated[int, Query(ge=0)] = 0,
        sort_by: str = "points_won_serving",
        sort_dir: str = "desc",
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_players(
            session,
            q=q,
            season=season,
            gender=gender,
            category=category,
            division=division,
            echelon=echelon,
            entity_id=entity_id,
            club_id=club_id,
            position=position,
            role=role,
            is_captain=is_captain,
            is_libero=is_libero,
            min_matches=min_matches,
            min_serves=min_serves,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/clubs")
    def api_clubs(
        session: DbSession,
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
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_clubs(
            session,
            q=q,
            entity_id=entity_id,
            department=department,
            region=region,
            season=season,
            division=division,
            category=category,
            gender=gender,
            active_only=active_only,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/teams")
    def api_teams(
        session: DbSession,
        q: str | None = None,
        season: str | None = None,
        entity_id: int | None = None,
        club_id: int | None = None,
        division: str | None = None,
        category: str | None = None,
        gender: str | None = None,
        echelon: str | None = None,
        min_matches: Annotated[int, Query(ge=0)] = 0,
        sort_by: str = "ranking_points",
        sort_dir: str = "desc",
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_teams(
            session,
            q=q,
            season=season,
            entity_id=entity_id,
            club_id=club_id,
            division=division,
            category=category,
            gender=gender,
            echelon=echelon,
            min_matches=min_matches,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/matches")
    def api_matches(
        session: DbSession,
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
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_matches(
            session,
            q=q,
            season=season,
            entity_id=entity_id,
            competition_id=competition_id,
            pool_id=pool_id,
            club_id=club_id,
            division=division,
            category=category,
            gender=gender,
            status=status,
            has_fdme=has_fdme,
            tiebreak_only=tiebreak_only,
            comeback_only=comeback_only,
            date_from=date_from,
            date_to=date_to,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/competitions")
    def api_competitions(
        session: DbSession,
        q: str | None = None,
        season: str | None = None,
        entity_id: int | None = None,
        echelon: str | None = None,
        division: str | None = None,
        category: str | None = None,
        gender: str | None = None,
        region: str | None = None,
        grouped: bool = False,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_competitions(
            session,
            q=q,
            season=season,
            entity_id=entity_id,
            echelon=echelon,
            division=division,
            category=category,
            gender=gender,
            region=region,
            grouped=grouped,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/pools")
    def api_pools(
        session: DbSession,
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
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_pools(
            session,
            q=q,
            season=season,
            entity_id=entity_id,
            competition_id=competition_id,
            division=division,
            category=category,
            gender=gender,
            play_format=play_format,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/coaches")
    def api_coaches(
        session: DbSession,
        q: str | None = None,
        season: str | None = None,
        role: str | None = None,
        club_id: int | None = None,
        division: str | None = None,
        gender: str | None = None,
        category: str | None = None,
        min_matches: Annotated[int, Query(ge=0)] = 0,
        sort_by: str = "matches_coached",
        sort_dir: str = "desc",
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_coaches(
            session,
            q=q,
            season=season,
            role=role,
            club_id=club_id,
            division=division,
            gender=gender,
            category=category,
            min_matches=min_matches,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/referees")
    def api_referees(
        session: DbSession,
        q: str | None = None,
        season: str | None = None,
        role: str | None = None,
        min_matches: Annotated[int, Query(ge=0)] = 0,
        sort_by: str = "matches_officiated",
        sort_dir: str = "desc",
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_referees(
            session,
            q=q,
            season=season,
            role=role,
            min_matches=min_matches,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/venues")
    def api_venues(
        session: DbSession,
        q: str | None = None,
        department: str | None = None,
        geocoded_only: bool = False,
        min_matches: Annotated[int, Query(ge=0)] = 0,
        sort_by: str = "matches_count",
        sort_dir: str = "desc",
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        return list_venues(
            session,
            q=q,
            department=department,
            geocoded_only=geocoded_only,
            min_matches=min_matches,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
        )

    @app.get("/api/entities")
    def api_entities(session: DbSession) -> dict[str, Any]:
        return {"items": list_entities(session)}

    # ── Entity Profiles ────────────────────────────────────────────────────

    @app.get("/api/players/{person_id}")
    def api_player_detail(
        person_id: int,
        session: DbSession,
        season: str | None = None,
        team_season_id: int | None = None,
        min_team_matches: Annotated[int | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        data = get_player_detail(
            session,
            person_id,
            season=season,
            team_season_id=team_season_id,
            min_team_matches=min_team_matches,
        )
        if data is None:
            raise HTTPException(status_code=404, detail="Joueur introuvable")
        return data

    @app.get("/api/clubs/{club_id}")
    def api_club_detail(
        club_id: int,
        session: DbSession,
        season: str | None = None,
        gender: str | None = None,
        category: str | None = None,
        division: str | None = None,
        min_matches: Annotated[int | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        data = get_club_detail(
            session,
            club_id,
            season=season,
            gender=gender,
            category=category,
            division=division,
            min_matches=min_matches,
        )
        if data is None:
            raise HTTPException(status_code=404, detail="Club introuvable")
        return data

    @app.get("/api/teams/{team_season_id}")
    def api_team_detail(
        team_season_id: int,
        session: DbSession,
        side: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        data = get_team_detail(session, team_season_id, side=side, status=status)
        if data is None:
            raise HTTPException(status_code=404, detail="Équipe introuvable")
        return data

    @app.get("/api/matches/{match_id}")
    def api_match_detail(match_id: int, session: DbSession) -> dict[str, Any]:
        data = get_match_detail(session, match_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Match introuvable")
        return data

    @app.get("/api/matches/{match_id}/players/{person_id}")
    def api_player_match_detail(match_id: int, person_id: int, session: DbSession) -> dict[str, Any]:
        data = get_player_match_detail(session, match_id, person_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Statistiques joueur-match introuvables")
        return data

    @app.get("/api/pools/{pool_id}")
    def api_pool_detail(
        pool_id: int,
        session: DbSession,
        journee: int | None = None,
        team_season_id: int | None = None,
    ) -> dict[str, Any]:
        data = get_pool_detail(session, pool_id, journee=journee, team_season_id=team_season_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Poule introuvable")
        return data

    @app.get("/api/competitions/{competition_id}")
    def api_competition_detail(competition_id: int, session: DbSession) -> dict[str, Any]:
        data = get_competition_detail(session, competition_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Compétition introuvable")
        return data

    @app.get("/api/coaches/{person_id}")
    def api_coach_detail(
        person_id: int,
        session: DbSession,
        season: str | None = None,
    ) -> dict[str, Any]:
        data = get_coach_detail(session, person_id, season=season)
        if data is None:
            raise HTTPException(status_code=404, detail="Coach introuvable")
        return data

    @app.get("/api/referees/{person_id}")
    def api_referee_detail(
        person_id: int,
        session: DbSession,
        season: str | None = None,
    ) -> dict[str, Any]:
        data = get_referee_detail(session, person_id, season=season)
        if data is None:
            raise HTTPException(status_code=404, detail="Arbitre introuvable")
        return data

    @app.get("/api/venues/{venue_id}")
    def api_venue_detail(
        venue_id: int,
        session: DbSession,
        season: str | None = None,
    ) -> dict[str, Any]:
        data = get_venue_detail(session, venue_id, season=season)
        if data is None:
            raise HTTPException(status_code=404, detail="Gymnase introuvable")
        return data

    @app.get("/api/entities/{entity_id}")
    def api_entity_detail(
        entity_id: int,
        session: DbSession,
        season: str | None = None,
    ) -> dict[str, Any]:
        data = get_entity_detail(session, entity_id, season=season)
        if data is None:
            raise HTTPException(status_code=404, detail="Entité introuvable")
        return data

    # ── Records, Map & France Macro Analytics ──────────────────────────────

    @app.get("/api/records")
    def api_records(
        session: DbSession,
        entity_type: str = "players",
        season: str | None = None,
        gender: str | None = None,
        category: str | None = None,
        division: str | None = None,
        entity_id: int | None = None,
        min_sample: Annotated[int | None, Query(ge=0)] = None,
        limit: Annotated[int, Query(ge=5, le=50)] = 15,
    ) -> dict[str, Any]:
        return get_notable_records(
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

    @app.get("/api/map/clubs")
    def api_map_clubs(
        session: DbSession,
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
        return get_clubs_map_data(
            session,
            season=season,
            entity_id=entity_id,
            department=department,
            region=region,
            division=division,
            category=category,
            gender=gender,
            q=q,
            include_venues=include_venues,
            territory=territory,
        )

    @app.get("/api/map/venues")
    def api_map_venues(
        session: DbSession,
        season: str | None = None,
        entity_id: int | None = None,
        department: str | None = None,
        region: str | None = None,
        division: str | None = None,
        gender: str | None = None,
        q: str | None = None,
        min_matches: Annotated[int, Query(ge=0)] = 0,
        territory: str = "all",
    ) -> dict[str, Any]:
        return get_venues_map_data(
            session,
            season=season,
            entity_id=entity_id,
            department=department,
            region=region,
            division=division,
            gender=gender,
            q=q,
            min_matches=min_matches,
            territory=territory,
        )

    @app.get("/api/map/matches")
    def api_map_matches(
        session: DbSession,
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
        limit: Annotated[int, Query(ge=50, le=4000)] = 2000,
    ) -> dict[str, Any]:
        return get_matches_map_data(
            session,
            season=season,
            entity_id=entity_id,
            department=department,
            region=region,
            division=division,
            category=category,
            gender=gender,
            status=status,
            has_fdme=has_fdme,
            tiebreak_only=tiebreak_only,
            comeback_only=comeback_only,
            q=q,
            territory=territory,
            limit=limit,
        )

    @app.get("/api/analytics/france")
    def api_france_overview(
        session: DbSession,
        season: str | None = None,
        entity_id: int | None = None,
        gender: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any]:
        return get_france_overview(
            session,
            season=season,
            entity_id=entity_id,
            gender=gender,
            category=category,
        )

    @app.get("/api/anomalies")
    def api_anomalies(
        session: DbSession,
        category: str | None = None,
        status: str | None = None,
        severity: str | None = None,
        season: str | None = None,
        source: str | None = None,
        q: str | None = None,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=200)] = 40,
    ) -> dict[str, Any]:
        return get_data_anomalies_summary(
            session,
            category=category,
            status=status,
            severity=severity,
            season=season,
            source=source,
            q=q,
            page=page,
            per_page=per_page,
        )

    # ── Public Club Logo Asset ─────────────────────────────────────────────

    @app.get("/api/clubs/{club_id}/logo")
    def api_club_logo_file(club_id: int, session: DbSession, request: Request) -> FileResponse:
        resolved = resolve_club_logo_file(session, club_id, data_dir=cast(Path, request.app.state.data_dir))
        if resolved is None:
            raise HTTPException(status_code=404, detail=f"Logo indisponible pour le club #{club_id}")
        file_path, mime = resolved
        headers = {
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        }
        if mime == "image/svg+xml":
            headers["Content-Security-Policy"] = "sandbox"
        return FileResponse(
            str(file_path),
            media_type=mime,
            headers=headers,
        )

    @app.get("/api/{unknown:path}")
    def api_not_found(unknown: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"Endpoint introuvable: /api/{unknown}"})

    # ── Static assets & SPA routing ────────────────────────────────────────

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/{full_path:path}")
    def spa_index(full_path: str) -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend non compilé / introuvable.")
        return FileResponse(str(index_path))

    return app
