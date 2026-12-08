"""Domain-aware database queries and Rich renderers for ``spyke db list`` and ``spyke db show``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rich import box
from rich.console import Console, RenderableType
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session, selectinload
from sqlalchemy.sql.elements import ColumnElement

from spyke.application.statistics.queries import analyze_match_from_db
from spyke.cli.shared.db_inspector import serialize_value
from spyke.domain.enums import MatchStatus, Side
from spyke.infrastructure.database.models.models import (
    ClubModel,
    ClubStatisticsModel,
    CompetitionModel,
    EntityModel,
    ImportErrorModel,
    ImportRunModel,
    ImportStepModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchRefereeModel,
    PersonModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    VenueModel,
)
from spyke.infrastructure.database.session import chunked
from spyke.infrastructure.storage.keys import normalize_season_code

RESOURCE_ALIASES: dict[str, str] = {
    "season": "seasons",
    "seasons": "seasons",
    "saison": "seasons",
    "saisons": "seasons",
    "entity": "entities",
    "entities": "entities",
    "entite": "entities",
    "entites": "entities",
    "club": "clubs",
    "clubs": "clubs",
    "competition": "competitions",
    "competitions": "competitions",
    "comp": "competitions",
    "pool": "pools",
    "pools": "pools",
    "poule": "pools",
    "poules": "pools",
    "team": "teams",
    "teams": "teams",
    "equipe": "teams",
    "equipes": "teams",
    "match": "matches",
    "matches": "matches",
    "matchs": "matches",
    "person": "persons",
    "persons": "persons",
    "personne": "persons",
    "personnes": "persons",
    "player": "persons",
    "players": "persons",
    "venue": "venues",
    "venues": "venues",
    "salle": "venues",
    "salles": "venues",
    "run": "runs",
    "runs": "runs",
    "import": "runs",
    "imports": "runs",
}

CANONICAL_RESOURCES: tuple[str, ...] = (
    "seasons",
    "entities",
    "clubs",
    "competitions",
    "pools",
    "teams",
    "matches",
    "persons",
    "venues",
    "runs",
)

SHOW_RESOURCES: tuple[str, ...] = (
    "entities",
    "clubs",
    "competitions",
    "pools",
    "teams",
    "matches",
    "persons",
    "venues",
    "runs",
)

_RIGHT_ALIGNED_COLS = frozenset(
    {
        "ID",
        "Compétitions",
        "Poules",
        "Équipes",
        "Matchs",
        "FDME",
        "Engagements",
        "Joueur",
        "Coach",
        "Arbitre",
        "Vus",
        "Succès",
        "Warnings",
        "Erreurs",
    }
)

_MATCH_STATUS_STYLES: dict[MatchStatus, str] = {
    MatchStatus.PLAYED: "green",
    MatchStatus.SCHEDULED: "cyan",
    MatchStatus.POSTPONED: "yellow",
    MatchStatus.CANCELLED: "red",
    MatchStatus.FORFEIT: "magenta",
    MatchStatus.DOUBLE_FORFEIT: "bold red",
    MatchStatus.PENALTY: "yellow",
    MatchStatus.EXEMPT: "dim",
    MatchStatus.UNKNOWN: "dim",
}


class AmbiguousResourceError(Exception):
    """Raised when a ``show`` query matches multiple records."""

    def __init__(self, query: str, candidates: list[str]) -> None:
        super().__init__(query)
        self.query = query
        self.candidates = candidates


class ResourceNotFoundError(Exception):
    """Raised when a ``show`` query finds no matching record."""


@dataclass(frozen=True, slots=True)
class ListFilter:
    season: str | None = None
    entity: str | None = None
    pool: str | None = None
    club: str | None = None
    status: str | None = None
    has_fdme: bool | None = None
    search: str | None = None
    limit: int | None = 30
    offset: int = 0


@dataclass(frozen=True, slots=True)
class DomainListPayload:
    resource: str
    title: str
    columns: list[str]
    rows: list[list[str]]
    json_items: list[dict[str, Any]]
    total: int
    offset: int


@dataclass(frozen=True, slots=True)
class DomainShowPayload:
    resource: str
    renderables: list[RenderableType]
    json_data: dict[str, Any]


def resolve_resource_name(raw: str, *, for_show: bool = False) -> str:
    """Normalize a singular/plural/French resource name into its canonical form."""
    key = raw.strip().lower()
    canonical = RESOURCE_ALIASES.get(key)
    allowed = SHOW_RESOURCES if for_show else CANONICAL_RESOURCES
    if canonical is None or canonical not in allowed:
        raise ValueError(f"Ressource inconnue : {raw!r}. Valeurs acceptées : {', '.join(allowed)}.")
    return canonical


def _status_badge(status: MatchStatus) -> str:
    style = _MATCH_STATUS_STYLES.get(status, "white")
    return f"[{style}]{status.value}[/{style}]"


def _run_status_badge(status: str) -> str:
    low = status.upper()
    if low == "DONE":
        return f"[green]{escape(status)}[/green]"
    if low in {"RUNNING", "STARTED"}:
        return f"[cyan]{escape(status)}[/cyan]"
    if low in {"FAILED", "ERROR"}:
        return f"[red]{escape(status)}[/red]"
    return escape(status)


def _fmt_dt(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "—"


def _fmt_duration(started: datetime | None, finished: datetime | None) -> str:
    if started is None or finished is None:
        return "—"
    secs = max(0.0, (finished - started).total_seconds())
    if secs < 60:
        return f"{secs:.1f} s"
    mins, rem = divmod(int(secs), 60)
    return f"{mins}m{rem:02d}s"


def _paginate_scalars[TModel](
    session: Session,
    stmt: Select[TModel],
    count_stmt: Select[int],
    flt: ListFilter,
) -> tuple[list[TModel], int]:
    total = int(session.scalar(count_stmt) or 0)
    if flt.offset > 0:
        stmt = stmt.offset(flt.offset)
    if flt.limit is not None:
        stmt = stmt.limit(flt.limit)
    items = list(session.scalars(stmt).all())
    return items, total


def _count_by(
    session: Session,
    col: InstrumentedAttribute[Any],
    *,
    ids: list[int] | None = None,
    extra_pred: ColumnElement[bool] | None = None,
) -> dict[int, int]:
    if ids is not None and not ids:
        return {}
    base = select(col, func.count()).group_by(col)
    if extra_pred is not None:
        base = base.where(extra_pred)
    if ids is None:
        return {int(k): int(v) for k, v in session.execute(base).all() if k is not None}
    counts: dict[int, int] = {}
    for chunk in chunked(ids):
        for k, v in session.execute(base.where(col.in_(chunk))).all():
            if k is not None:
                counts[int(k)] = counts.get(int(k), 0) + int(v)
    return counts


def _season_filter_code(raw: str | None) -> str | None:
    return normalize_season_code(raw) if raw else None


# ── LIST QUERIES ───────────────────────────────────────────────────────────


def _list_seasons(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = select(SeasonModel).order_by(SeasonModel.start_year.desc())
    count_stmt = select(func.count(SeasonModel.id))
    season_code = _season_filter_code(flt.season)
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
        count_stmt = count_stmt.where(SeasonModel.code == season_code)
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        stmt = stmt.where(SeasonModel.code.ilike(pat))
        count_stmt = count_stmt.where(SeasonModel.code.ilike(pat))

    seasons, total = _paginate_scalars(session, stmt, count_stmt, flt)
    comp_counts = _count_by(session, CompetitionModel.season_id)
    pool_counts = _count_by(session, PoolModel.season_id)
    team_counts = _count_by(session, TeamSeasonModel.season_id)
    match_counts = _count_by(session, MatchModel.season_id)
    fdme_counts = _count_by(session, MatchModel.season_id, extra_pred=MatchModel.has_fdme.is_(True))

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for s in seasons:
        cc = comp_counts.get(s.id, 0)
        pc = pool_counts.get(s.id, 0)
        tc = team_counts.get(s.id, 0)
        mc = match_counts.get(s.id, 0)
        fc = fdme_counts.get(s.id, 0)
        rows.append(
            [
                str(s.id),
                escape(s.code),
                s.start_date.isoformat(),
                s.end_date.isoformat(),
                f"{cc:,}",
                f"{pc:,}",
                f"{tc:,}",
                f"{mc:,}",
                f"{fc:,}",
            ]
        )
        json_items.append(
            {
                "id": s.id,
                "code": s.code,
                "start_year": s.start_year,
                "start_date": s.start_date.isoformat(),
                "end_date": s.end_date.isoformat(),
                "competitions": cc,
                "pools": pc,
                "teams": tc,
                "matches": mc,
                "fdme_matches": fc,
            }
        )
    return DomainListPayload(
        resource="seasons",
        title="Saisons",
        columns=["ID", "Code", "Début", "Fin", "Compétitions", "Poules", "Équipes", "Matchs", "FDME"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_entities(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = (
        select(EntityModel)
        .options(selectinload(EntityModel.parent))
        .order_by(EntityModel.echelon, EntityModel.code_ffvb)
    )
    count_stmt = select(func.count(EntityModel.id))
    if flt.entity:
        code = flt.entity.strip().upper()
        stmt = stmt.where(EntityModel.code_ffvb == code)
        count_stmt = count_stmt.where(EntityModel.code_ffvb == code)
    if flt.status:
        echelon = flt.status.strip().upper()
        stmt = stmt.where(EntityModel.echelon == echelon)
        count_stmt = count_stmt.where(EntityModel.echelon == echelon)
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(EntityModel.code_ffvb.ilike(pat), EntityModel.name.ilike(pat))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    entities, total = _paginate_scalars(session, stmt, count_stmt, flt)
    comp_counts = _count_by(session, CompetitionModel.organizer_id)
    match_counts = _count_by(session, MatchModel.organizer_id)

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for e in entities:
        cc = comp_counts.get(e.id, 0)
        mc = match_counts.get(e.id, 0)
        parent_code = e.parent.code_ffvb if e.parent else "—"
        rows.append(
            [
                escape(e.code_ffvb),
                escape(e.num_ffvb or "—"),
                escape(e.name),
                escape(e.echelon.value),
                escape(parent_code),
                f"{cc:,}",
                f"{mc:,}",
            ]
        )
        json_items.append(
            {
                "id": e.id,
                "code_ffvb": e.code_ffvb,
                "num_ffvb": e.num_ffvb,
                "name": e.name,
                "echelon": e.echelon.value,
                "parent_code": e.parent.code_ffvb if e.parent else None,
                "competitions": cc,
                "matches": mc,
            }
        )
    return DomainListPayload(
        resource="entities",
        title="Entités FFVB",
        columns=["Code", "N°", "Nom", "Échelon", "Parent", "Compétitions", "Matchs"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_clubs(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = (
        select(ClubModel)
        .options(selectinload(ClubModel.league), selectinload(ClubModel.committee))
        .order_by(ClubModel.name)
    )
    count_stmt = select(func.count(ClubModel.id))
    if flt.entity:
        code = flt.entity.strip().upper()
        ent_subq = select(EntityModel.id).where(EntityModel.code_ffvb == code)
        cond = or_(ClubModel.league_id.in_(ent_subq), ClubModel.committee_id.in_(ent_subq))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if flt.club:
        cpat = f"%{flt.club.strip()}%"
        cond = or_(ClubModel.code_ffvb == flt.club.strip(), ClubModel.name.ilike(cpat))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(
            ClubModel.code_ffvb.ilike(pat),
            ClubModel.name.ilike(pat),
            ClubModel.city.ilike(pat),
            ClubModel.department.ilike(pat),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    clubs, total = _paginate_scalars(session, stmt, count_stmt, flt)
    club_ids = [c.id for c in clubs]
    stats_map: dict[int, ClubStatisticsModel] = {}
    if club_ids:
        for st in session.scalars(select(ClubStatisticsModel).where(ClubStatisticsModel.club_id.in_(club_ids))):
            stats_map[st.club_id] = st
    team_counts = _count_by(session, TeamSeasonModel.club_id, ids=club_ids)

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for c in clubs:
        st = stats_map.get(c.id)
        tc = team_counts.get(c.id, 0)
        record_str = f"{st.wins}V-{st.losses}D ({st.matches_played}m)" if st and st.matches_played else "—"
        rows.append(
            [
                escape(c.code_ffvb),
                escape(c.name),
                escape(c.city or "—"),
                escape(c.department or "—"),
                escape(c.league.code_ffvb if c.league else "—"),
                escape(c.committee.code_ffvb if c.committee else "—"),
                f"{tc:,}",
                record_str,
            ]
        )
        json_items.append(
            {
                "id": c.id,
                "code_ffvb": c.code_ffvb,
                "name": c.name,
                "city": c.city,
                "department": c.department,
                "league": c.league.code_ffvb if c.league else None,
                "committee": c.committee.code_ffvb if c.committee else None,
                "team_seasons": tc,
                "matches_played": st.matches_played if st else 0,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
            }
        )
    return DomainListPayload(
        resource="clubs",
        title="Clubs FFVB",
        columns=["Code", "Nom", "Ville", "Dép.", "Ligue", "Comité", "Engagements", "Bilan"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_competitions(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = (
        select(CompetitionModel)
        .join(SeasonModel, CompetitionModel.season_id == SeasonModel.id)
        .join(EntityModel, CompetitionModel.organizer_id == EntityModel.id)
        .options(selectinload(CompetitionModel.season), selectinload(CompetitionModel.organizer))
        .order_by(SeasonModel.start_year.desc(), EntityModel.code_ffvb, CompetitionModel.name)
    )
    count_stmt = (
        select(func.count(CompetitionModel.id))
        .join(SeasonModel, CompetitionModel.season_id == SeasonModel.id)
        .join(EntityModel, CompetitionModel.organizer_id == EntityModel.id)
    )
    season_code = _season_filter_code(flt.season)
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
        count_stmt = count_stmt.where(SeasonModel.code == season_code)
    if flt.entity:
        code = flt.entity.strip().upper()
        stmt = stmt.where(EntityModel.code_ffvb == code)
        count_stmt = count_stmt.where(EntityModel.code_ffvb == code)
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        stmt = stmt.where(CompetitionModel.name.ilike(pat))
        count_stmt = count_stmt.where(CompetitionModel.name.ilike(pat))

    comps, total = _paginate_scalars(session, stmt, count_stmt, flt)
    comp_ids = [c.id for c in comps]
    pool_counts = _count_by(session, PoolModel.competition_id, ids=comp_ids)
    match_counts = _count_by(session, MatchModel.competition_id, ids=comp_ids)

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for c in comps:
        pc = pool_counts.get(c.id, 0)
        mc = match_counts.get(c.id, 0)
        rows.append(
            [
                str(c.id),
                escape(c.season.code),
                escape(c.organizer.code_ffvb),
                escape(c.name),
                escape(c.echelon.value),
                f"{pc:,}",
                f"{mc:,}",
            ]
        )
        json_items.append(
            {
                "id": c.id,
                "season": c.season.code,
                "organizer": c.organizer.code_ffvb,
                "name": c.name,
                "echelon": c.echelon.value,
                "pools": pc,
                "matches": mc,
            }
        )
    return DomainListPayload(
        resource="competitions",
        title="Compétitions",
        columns=["ID", "Saison", "Entité", "Nom", "Échelon", "Poules", "Matchs"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_pools(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = (
        select(PoolModel)
        .join(SeasonModel, PoolModel.season_id == SeasonModel.id)
        .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
        .options(
            selectinload(PoolModel.season),
            selectinload(PoolModel.organizer),
            selectinload(PoolModel.competition),
        )
        .order_by(SeasonModel.start_year.desc(), EntityModel.code_ffvb, PoolModel.code)
    )
    count_stmt = (
        select(func.count(PoolModel.id))
        .join(SeasonModel, PoolModel.season_id == SeasonModel.id)
        .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
    )
    season_code = _season_filter_code(flt.season)
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
        count_stmt = count_stmt.where(SeasonModel.code == season_code)
    if flt.entity:
        code = flt.entity.strip().upper()
        stmt = stmt.where(EntityModel.code_ffvb == code)
        count_stmt = count_stmt.where(EntityModel.code_ffvb == code)
    if flt.pool:
        pcode = flt.pool.strip().upper()
        stmt = stmt.where(PoolModel.code == pcode)
        count_stmt = count_stmt.where(PoolModel.code == pcode)
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(PoolModel.code.ilike(pat), PoolModel.name.ilike(pat))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    pools, total = _paginate_scalars(session, stmt, count_stmt, flt)
    pool_ids = [p.id for p in pools]
    team_counts = _count_by(session, TeamSeasonModel.pool_id, ids=pool_ids)
    match_counts = _count_by(session, MatchModel.pool_id, ids=pool_ids)

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for p in pools:
        tc = team_counts.get(p.id, 0)
        mc = match_counts.get(p.id, 0)
        rows.append(
            [
                str(p.id),
                escape(p.code),
                escape(p.season.code),
                escape(p.organizer.code_ffvb),
                escape(p.name),
                escape(p.category.value),
                escape(p.gender.value),
                escape(p.division.value),
                f"{tc:,}",
                f"{mc:,}",
            ]
        )
        json_items.append(
            {
                "id": p.id,
                "code": p.code,
                "season": p.season.code,
                "organizer": p.organizer.code_ffvb,
                "competition": p.competition.name,
                "name": p.name,
                "category": p.category.value,
                "gender": p.gender.value,
                "division": p.division.value,
                "play_format": p.play_format.value,
                "teams": tc,
                "matches": mc,
            }
        )
    return DomainListPayload(
        resource="pools",
        title="Poules",
        columns=["ID", "Code", "Saison", "Entité", "Nom", "Catégorie", "Genre", "Division", "Équipes", "Matchs"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_teams(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = (
        select(TeamSeasonModel)
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
        .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
        .options(
            selectinload(TeamSeasonModel.season),
            selectinload(TeamSeasonModel.pool).selectinload(PoolModel.organizer),
            selectinload(TeamSeasonModel.club),
            selectinload(TeamSeasonModel.home_venue),
        )
        .order_by(SeasonModel.start_year.desc(), PoolModel.code, TeamSeasonModel.name)
    )
    count_stmt = (
        select(func.count(TeamSeasonModel.id))
        .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
        .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
    )
    season_code = _season_filter_code(flt.season)
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
        count_stmt = count_stmt.where(SeasonModel.code == season_code)
    if flt.entity:
        code = flt.entity.strip().upper()
        stmt = stmt.where(EntityModel.code_ffvb == code)
        count_stmt = count_stmt.where(EntityModel.code_ffvb == code)
    if flt.pool:
        pcode = flt.pool.strip().upper()
        stmt = stmt.where(PoolModel.code == pcode)
        count_stmt = count_stmt.where(PoolModel.code == pcode)
    if flt.club:
        cpat = f"%{flt.club.strip()}%"
        cond = or_(ClubModel.code_ffvb == flt.club.strip(), ClubModel.name.ilike(cpat))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(TeamSeasonModel.name.ilike(pat), TeamSeasonModel.coach_name.ilike(pat))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    teams, total = _paginate_scalars(session, stmt, count_stmt, flt)
    ts_ids = [t.id for t in teams]
    stats_map: dict[int, TeamSeasonStatisticsModel] = {}
    if ts_ids:
        for st in session.scalars(
            select(TeamSeasonStatisticsModel).where(TeamSeasonStatisticsModel.team_season_id.in_(ts_ids))
        ):
            stats_map[st.team_season_id] = st

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for t in teams:
        st = stats_map.get(t.id)
        bilan = f"{st.wins}V-{st.losses}D ({st.sets_won}:{st.sets_lost})" if st and st.matches_played else "—"
        club_label = f"{t.club.code_ffvb} {t.club.name}" if t.club else "—"
        rows.append(
            [
                str(t.id),
                escape(t.season.code),
                escape(t.pool.organizer.code_ffvb),
                escape(t.pool.code),
                escape(t.name),
                escape(club_label),
                escape(t.coach_name or "—"),
                escape(t.home_venue.name if t.home_venue else "—"),
                bilan,
            ]
        )
        json_items.append(
            {
                "id": t.id,
                "season": t.season.code,
                "organizer": t.pool.organizer.code_ffvb,
                "pool": t.pool.code,
                "name": t.name,
                "club_code": t.club.code_ffvb if t.club else None,
                "club_name": t.club.name if t.club else None,
                "coach": t.coach_name,
                "venue": t.home_venue.name if t.home_venue else None,
                "matches_played": st.matches_played if st else 0,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
            }
        )
    return DomainListPayload(
        resource="teams",
        title="Équipes engagées",
        columns=["ID", "Saison", "Entité", "Poule", "Équipe", "Club", "Coach", "Salle", "Bilan"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_matches(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = (
        select(MatchModel)
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(EntityModel, MatchModel.organizer_id == EntityModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
        .options(
            selectinload(MatchModel.season),
            selectinload(MatchModel.organizer),
            selectinload(MatchModel.pool),
            selectinload(MatchModel.home_team),
            selectinload(MatchModel.away_team),
            selectinload(MatchModel.sets),
            selectinload(MatchModel.venue),
        )
        .order_by(MatchModel.scheduled_date.desc(), MatchModel.scheduled_time.desc(), MatchModel.code)
    )
    count_stmt = (
        select(func.count(MatchModel.id))
        .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
        .join(EntityModel, MatchModel.organizer_id == EntityModel.id)
        .join(PoolModel, MatchModel.pool_id == PoolModel.id)
    )
    season_code = _season_filter_code(flt.season)
    if season_code:
        stmt = stmt.where(SeasonModel.code == season_code)
        count_stmt = count_stmt.where(SeasonModel.code == season_code)
    if flt.entity:
        code = flt.entity.strip().upper()
        stmt = stmt.where(EntityModel.code_ffvb == code)
        count_stmt = count_stmt.where(EntityModel.code_ffvb == code)
    if flt.pool:
        pcode = flt.pool.strip().upper()
        stmt = stmt.where(PoolModel.code == pcode)
        count_stmt = count_stmt.where(PoolModel.code == pcode)
    if flt.club:
        cpat = f"%{flt.club.strip()}%"
        club_ts = (
            select(TeamSeasonModel.id)
            .join(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
            .where(or_(ClubModel.code_ffvb == flt.club.strip(), ClubModel.name.ilike(cpat)))
        )
        cond = or_(MatchModel.home_team_id.in_(club_ts), MatchModel.away_team_id.in_(club_ts))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if flt.status:
        st_val = flt.status.strip().upper()
        stmt = stmt.where(MatchModel.status == st_val)
        count_stmt = count_stmt.where(MatchModel.status == st_val)
    if flt.has_fdme is not None:
        stmt = stmt.where(MatchModel.has_fdme.is_(flt.has_fdme))
        count_stmt = count_stmt.where(MatchModel.has_fdme.is_(flt.has_fdme))
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        matching_ts = select(TeamSeasonModel.id).where(TeamSeasonModel.name.ilike(pat))
        cond = or_(
            MatchModel.code.ilike(pat),
            MatchModel.home_team_id.in_(matching_ts),
            MatchModel.away_team_id.in_(matching_ts),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    matches, total = _paginate_scalars(session, stmt, count_stmt, flt)
    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for m in matches:
        dt_str = m.scheduled_date.isoformat() if m.scheduled_date else "—"
        if m.scheduled_time:
            dt_str = f"{dt_str} {m.scheduled_time.strftime('%H:%M')}"
        if m.home_sets is not None and m.away_sets is not None:
            score_str = f"[bold]{m.home_sets}-{m.away_sets}[/bold]"
            if m.sets:
                ordered_sets = sorted(m.sets, key=lambda x: x.number)
                sets_detail = ", ".join(f"{s.home_score}-{s.away_score}" for s in ordered_sets)
                score_str += f" [dim]({sets_detail})[/dim]"
        elif m.calendar_result:
            score_str = escape(m.calendar_result)
        else:
            score_str = "[dim]—[/dim]"

        home_name = m.home_team.name if m.home_team else "—"
        away_name = m.away_team.name if m.away_team else "—"
        rows.append(
            [
                escape(m.code),
                dt_str,
                escape(m.season.code),
                escape(m.pool.code),
                escape(home_name),
                score_str,
                escape(away_name),
                _status_badge(m.status),
                "[green]✓[/green]" if m.has_fdme else "[dim]—[/dim]",
            ]
        )
        json_items.append(
            {
                "id": m.id,
                "code": m.code,
                "season": m.season.code,
                "organizer": m.organizer.code_ffvb,
                "pool": m.pool.code,
                "scheduled_date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "scheduled_time": m.scheduled_time.strftime("%H:%M") if m.scheduled_time else None,
                "home_team": m.home_team.name if m.home_team else None,
                "away_team": m.away_team.name if m.away_team else None,
                "home_sets": m.home_sets,
                "away_sets": m.away_sets,
                "sets": [
                    {"number": s.number, "home_score": s.home_score, "away_score": s.away_score}
                    for s in sorted(m.sets, key=lambda x: x.number)
                ],
                "status": m.status.value,
                "has_fdme": m.has_fdme,
                "venue": m.venue.name if m.venue else None,
            }
        )
    return DomainListPayload(
        resource="matches",
        title="Matchs",
        columns=["Code", "Date", "Saison", "Poule", "Domicile", "Score", "Extérieur", "Statut", "FDME"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_persons(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = select(PersonModel).order_by(PersonModel.full_name, PersonModel.id)
    count_stmt = select(func.count(PersonModel.id))
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(
            PersonModel.full_name.ilike(pat),
            PersonModel.licence.ilike(pat),
            PersonModel.default_league_code.ilike(pat),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if flt.entity:
        pat = f"%{flt.entity.strip()}%"
        stmt = stmt.where(PersonModel.default_league_code.ilike(pat))
        count_stmt = count_stmt.where(PersonModel.default_league_code.ilike(pat))

    persons, total = _paginate_scalars(session, stmt, count_stmt, flt)
    pids = [p.id for p in persons]
    p_counts = _count_by(session, MatchPlayerModel.person_id, ids=pids)
    c_counts = _count_by(session, MatchCoachModel.person_id, ids=pids)
    r_counts = _count_by(session, MatchRefereeModel.person_id, ids=pids)

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for p in persons:
        pc = p_counts.get(p.id, 0)
        cc = c_counts.get(p.id, 0)
        rc = r_counts.get(p.id, 0)
        rows.append(
            [
                str(p.id),
                escape(p.licence or "—"),
                escape(p.full_name),
                escape(p.default_league_code or "—"),
                f"{pc:,}",
                f"{cc:,}",
                f"{rc:,}",
            ]
        )
        json_items.append(
            {
                "id": p.id,
                "licence": p.licence,
                "full_name": p.full_name,
                "default_league_code": p.default_league_code,
                "player_matches": pc,
                "coach_matches": cc,
                "referee_matches": rc,
            }
        )
    return DomainListPayload(
        resource="persons",
        title="Licenciés & Officiels",
        columns=["ID", "Licence", "Nom complet", "Ligue", "Joueur", "Coach", "Arbitre"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_venues(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = select(VenueModel).order_by(VenueModel.city, VenueModel.name)
    count_stmt = select(func.count(VenueModel.id))
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(
            VenueModel.name.ilike(pat),
            VenueModel.city.ilike(pat),
            VenueModel.postal_code.ilike(pat),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    venues, total = _paginate_scalars(session, stmt, count_stmt, flt)
    vids = [v.id for v in venues]
    m_counts = _count_by(session, MatchModel.venue_id, ids=vids)

    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for v in venues:
        mc = m_counts.get(v.id, 0)
        has_gps = v.latitude is not None and v.longitude is not None
        rows.append(
            [
                str(v.id),
                escape(v.name),
                escape(v.city or "—"),
                escape(v.postal_code or "—"),
                escape(v.phone or "—"),
                f"{mc:,}",
                "[green]✓[/green]" if has_gps else "[dim]—[/dim]",
            ]
        )
        json_items.append(
            {
                "id": v.id,
                "name": v.name,
                "city": v.city,
                "postal_code": v.postal_code,
                "phone": v.phone,
                "matches": mc,
                "latitude": v.latitude,
                "longitude": v.longitude,
            }
        )
    return DomainListPayload(
        resource="venues",
        title="Gymnases & Salles",
        columns=["ID", "Nom", "Ville", "CP", "Téléphone", "Matchs", "GPS"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


def _list_runs(session: Session, flt: ListFilter) -> DomainListPayload:
    stmt = select(ImportRunModel).order_by(ImportRunModel.id.desc())
    count_stmt = select(func.count(ImportRunModel.id))
    if flt.status:
        stmt = stmt.where(ImportRunModel.status.ilike(flt.status.strip()))
        count_stmt = count_stmt.where(ImportRunModel.status.ilike(flt.status.strip()))
    if flt.search:
        pat = f"%{flt.search.strip()}%"
        cond = or_(ImportRunModel.source_system.ilike(pat), ImportRunModel.import_type.ilike(pat))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    runs, total = _paginate_scalars(session, stmt, count_stmt, flt)
    rows: list[list[str]] = []
    json_items: list[dict[str, Any]] = []
    for r in runs:
        rows.append(
            [
                str(r.id),
                escape(r.source_system),
                escape(r.import_type),
                _run_status_badge(r.status),
                _fmt_dt(r.started_at),
                _fmt_duration(r.started_at, r.finished_at),
                f"{r.seen_count:,}",
                f"{r.success_count:,}",
                f"{r.warning_count:,}",
                f"{r.error_count:,}",
            ]
        )
        json_items.append(
            {
                "id": r.id,
                "source_system": r.source_system,
                "import_type": r.import_type,
                "status": r.status,
                "started_at": serialize_value(r.started_at),
                "finished_at": serialize_value(r.finished_at),
                "seen_count": r.seen_count,
                "success_count": r.success_count,
                "warning_count": r.warning_count,
                "error_count": r.error_count,
            }
        )
    return DomainListPayload(
        resource="runs",
        title="Historique des ingestions",
        columns=["ID", "Source", "Type", "Statut", "Début", "Durée", "Vus", "Succès", "Warnings", "Erreurs"],
        rows=rows,
        json_items=json_items,
        total=total,
        offset=flt.offset,
    )


_LIST_HANDLERS = {
    "seasons": _list_seasons,
    "entities": _list_entities,
    "clubs": _list_clubs,
    "competitions": _list_competitions,
    "pools": _list_pools,
    "teams": _list_teams,
    "matches": _list_matches,
    "persons": _list_persons,
    "venues": _list_venues,
    "runs": _list_runs,
}


def list_domain_resource(session: Session, resource: str, flt: ListFilter) -> DomainListPayload:
    """Query a domain resource with joins and return formatted table rows + JSON payload."""
    canonical = resolve_resource_name(resource)
    return _LIST_HANDLERS[canonical](session, flt)


def render_domain_list(console: Console, payload: DomainListPayload) -> None:
    """Render a DomainListPayload as a Rich table."""
    if not payload.rows:
        console.print(f"[yellow]Aucun enregistrement trouvé pour {payload.title.lower()}.[/yellow]")
        return

    start = payload.offset + 1
    end = payload.offset + len(payload.rows)
    table = Table(
        title=f"{payload.title} ({start}–{end} sur {payload.total:,})",
        box=box.SIMPLE_HEAVY,
        expand=True,
    )
    for idx, col_name in enumerate(payload.columns):
        justify = "right" if col_name in _RIGHT_ALIGNED_COLS else "left"
        style = "bold cyan" if idx == 0 else None
        table.add_column(col_name, justify=justify, style=style)

    for row in payload.rows:
        table.add_row(*row)
    console.print(table)


# ── SHOW / INSPECT SINGLE RECORD ───────────────────────────────────────────


def _show_match(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(MatchModel).options(
        selectinload(MatchModel.season),
        selectinload(MatchModel.organizer),
        selectinload(MatchModel.competition),
        selectinload(MatchModel.pool),
        selectinload(MatchModel.venue),
        selectinload(MatchModel.home_team),
        selectinload(MatchModel.away_team),
        selectinload(MatchModel.winner_team),
        selectinload(MatchModel.sets),
        selectinload(MatchModel.players).selectinload(MatchPlayerModel.person),
        selectinload(MatchModel.coaches).selectinload(MatchCoachModel.person),
        selectinload(MatchModel.referees).selectinload(MatchRefereeModel.person),
        selectinload(MatchModel.sanctions),
    )
    matches = list(session.scalars(stmt.where(MatchModel.code == q.upper())).all())
    if not matches and q.isdigit():
        by_id = session.scalar(stmt.where(MatchModel.id == int(q)))
        if by_id is not None:
            matches = [by_id]

    if not matches:
        raise ResourceNotFoundError(f"Aucun match trouvé pour {query!r}.")
    if len(matches) > 1:
        candidates = [
            f"id={m.id} · {m.code} ({m.season.code}, {m.organizer.code_ffvb}) : "
            f"{m.home_team.name if m.home_team else '?'} vs {m.away_team.name if m.away_team else '?'}"
            for m in matches
        ]
        raise AmbiguousResourceError(query, candidates)

    m = matches[0]
    home_name = m.home_team.name if m.home_team else "—"
    away_name = m.away_team.name if m.away_team else "—"
    score_display = (
        f"{m.home_sets} - {m.away_sets}"
        if m.home_sets is not None and m.away_sets is not None
        else (m.calendar_result or "—")
    )

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID / Code :", f"#{m.id} · [bold]{escape(m.code)}[/bold]")
    grid.add_row("Rencontre :", f"[bold]{escape(home_name)}[/bold]  vs  [bold]{escape(away_name)}[/bold]")
    score_markup = (
        f"[bold green]{escape(score_display)}[/bold green]" if m.status == MatchStatus.PLAYED else escape(score_display)
    )
    grid.add_row("Score :", score_markup)
    fdme_txt = "[green]Oui[/green]" if m.has_fdme else "[dim]Non[/dim]"
    grid.add_row("Statut :", f"{_status_badge(m.status)} · FDME : {fdme_txt}")
    comp_line = f"{escape(m.season.code)} · {escape(m.organizer.code_ffvb)} · {escape(m.competition.name)}"
    grid.add_row("Compétition :", comp_line)
    journee_suffix = f" (J{m.journee})" if m.journee else ""
    grid.add_row("Poule / Journée :", f"{escape(m.pool.code)} — {escape(m.pool.name)}{journee_suffix}")

    dt_txt = m.scheduled_date.isoformat() if m.scheduled_date else "—"
    if m.scheduled_time:
        dt_txt += f" à {m.scheduled_time.strftime('%H:%M')}"
    grid.add_row("Date prévue :", dt_txt)

    if m.started_at or m.ended_at or m.duration_minutes:
        dur = f"{m.duration_minutes} min" if m.duration_minutes is not None else "—"
        start_s = m.started_at.strftime("%H:%M") if m.started_at else "?"
        end_s = m.ended_at.strftime("%H:%M") if m.ended_at else "?"
        grid.add_row("Horaires réels :", f"{start_s} → {end_s} ({dur})")
    if m.venue:
        v_loc = f" ({m.venue.city})" if m.venue.city else ""
        grid.add_row("Salle :", f"{escape(m.venue.name)}{escape(v_loc)}")
    if m.home_total_points is not None or m.away_total_points is not None:
        grid.add_row("Points totaux :", f"{m.home_total_points or 0} - {m.away_total_points or 0}")

    match_analysis = analyze_match_from_db(session, m) if m.sets else None
    if match_analysis is not None and match_analysis.timeline_valid_sets > 0:
        ht, at = match_analysis.home_team, match_analysis.away_team
        h_bp = f"{ht.break_point_pct:.1f}%" if ht.break_point_pct is not None else "—"
        a_bp = f"{at.break_point_pct:.1f}%" if at.break_point_pct is not None else "—"
        h_so = f"{ht.immediate_sideout_pct:.1f}%" if ht.immediate_sideout_pct is not None else "—"
        a_so = f"{at.immediate_sideout_pct:.1f}%" if at.immediate_sideout_pct is not None else "—"
        grid.add_row(
            "Efficacité service :",
            f"BP% {h_bp} vs {a_bp} · FBSO% {h_so} vs {a_so} · Max série {ht.max_service_run} / {at.max_service_run}",
        )
    if m.remarks:
        grid.add_row("Remarques :", escape(m.remarks))

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]🏐 Match {escape(m.code)}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]

    if m.sets:
        set_analysis_map = {sa.set_number: sa for sa in match_analysis.sets} if match_analysis else {}
        set_tbl = Table(title="Détail des sets", box=box.SIMPLE_HEAVY, expand=True)
        set_tbl.add_column("Set", style="bold cyan", justify="right")
        set_tbl.add_column(escape(home_name), justify="right")
        set_tbl.add_column(escape(away_name), justify="right")
        set_tbl.add_column("Vainqueur")
        set_tbl.add_column("1er service")
        set_tbl.add_column("BP% D/E", justify="right")
        set_tbl.add_column("Max Run", justify="right")
        set_tbl.add_column("Durée", justify="right")
        for s in sorted(m.sets, key=lambda x: x.number):
            winner = home_name if s.winner_side == Side.HOME else (away_name if s.winner_side == Side.AWAY else "—")
            srv = (
                home_name
                if s.first_serving_side == Side.HOME
                else (away_name if s.first_serving_side == Side.AWAY else "—")
            )
            sa = set_analysis_map.get(s.number)
            if sa and sa.timeline.timeline_valid:
                h_sbp = f"{sa.home.break_point_pct:.0f}%" if sa.home.break_point_pct is not None else "—"
                a_sbp = f"{sa.away.break_point_pct:.0f}%" if sa.away.break_point_pct is not None else "—"
                bp_txt = f"{h_sbp}/{a_sbp}"
                run_txt = f"{sa.home.max_service_run}/{sa.away.max_service_run}"
            else:
                bp_txt = "—"
                run_txt = "—"
            set_tbl.add_row(
                f"Set {s.number}",
                str(s.home_score),
                str(s.away_score),
                escape(winner),
                escape(srv),
                bp_txt,
                run_txt,
                f"{s.duration_minutes} min" if s.duration_minutes is not None else "—",
            )
        renderables.append(set_tbl)

    if m.players or m.coaches:
        roster_tbl = Table(title="Feuille d'équipes (Joueurs & Staff)", box=box.SIMPLE_HEAVY, expand=True)
        roster_tbl.add_column("Côté", style="bold")
        roster_tbl.add_column("N° / Rôle", justify="right", style="cyan")
        roster_tbl.add_column("Nom")
        roster_tbl.add_column("Licence", style="dim")
        roster_tbl.add_column("Badges")

        for side, label in ((Side.HOME, f"DOM · {home_name}"), (Side.AWAY, f"EXT · {away_name}")):
            side_players = sorted(
                (p for p in m.players if p.side == side),
                key=lambda x: (x.jersey if x.jersey is not None else 999, x.person.full_name),
            )
            for p in side_players:
                badges: list[str] = []
                if p.is_captain:
                    badges.append("[yellow]C[/yellow]")
                if p.is_libero:
                    badges.append("[cyan]L[/cyan]")
                roster_tbl.add_row(
                    escape(label),
                    str(p.jersey) if p.jersey is not None else "—",
                    escape(p.person.full_name),
                    escape(p.person.licence or "—"),
                    " ".join(badges) or "—",
                )
            side_coaches = sorted((c for c in m.coaches if c.side == side), key=lambda x: x.role.value)
            for c in side_coaches:
                roster_tbl.add_row(
                    escape(label),
                    escape(c.role.value),
                    escape(c.person.full_name),
                    escape(c.person.licence or "—"),
                    "[dim]Staff[/dim]",
                )
        renderables.append(roster_tbl)

    if m.referees:
        ref_tbl = Table(title="Corps arbitral", box=box.SIMPLE_HEAVY, expand=True)
        ref_tbl.add_column("Rôle", style="bold cyan")
        ref_tbl.add_column("Nom")
        ref_tbl.add_column("Licence", style="dim")
        ref_tbl.add_column("Ligue / Dép.")
        for r in m.referees:
            loc = " / ".join(x for x in (r.league_code, r.department) if x) or "—"
            ref_tbl.add_row(
                escape(r.role.value), escape(r.person.full_name), escape(r.person.licence or "—"), escape(loc)
            )
        renderables.append(ref_tbl)

    if m.sanctions:
        sanc_tbl = Table(title="Sanctions", box=box.SIMPLE_HEAVY, expand=True)
        sanc_tbl.add_column("Set", justify="right")
        sanc_tbl.add_column("Côté")
        sanc_tbl.add_column("Type", style="red")
        sanc_tbl.add_column("Maillot")
        sanc_tbl.add_column("Score")
        for sc in m.sanctions:
            score_s = f"{sc.team_score}-{sc.opponent_score}" if sc.team_score is not None else "—"
            sanc_tbl.add_row(
                str(sc.set_number),
                sc.side.value,
                sc.sanction_type.value,
                sc.player_jersey or "—",
                score_s,
            )
        renderables.append(sanc_tbl)

    json_data: dict[str, Any] = {
        "id": m.id,
        "code": m.code,
        "season": m.season.code,
        "organizer": m.organizer.code_ffvb,
        "competition": m.competition.name,
        "pool": {"id": m.pool.id, "code": m.pool.code, "name": m.pool.name},
        "home_team": {"id": m.home_team.id, "name": m.home_team.name} if m.home_team else None,
        "away_team": {"id": m.away_team.id, "name": m.away_team.name} if m.away_team else None,
        "status": m.status.value,
        "has_fdme": m.has_fdme,
        "scheduled_date": serialize_value(m.scheduled_date),
        "scheduled_time": serialize_value(m.scheduled_time),
        "home_sets": m.home_sets,
        "away_sets": m.away_sets,
        "venue": m.venue.name if m.venue else None,
        "sets": [
            {
                "number": s.number,
                "home_score": s.home_score,
                "away_score": s.away_score,
                "winner_side": s.winner_side.value if s.winner_side else None,
                "duration_minutes": s.duration_minutes,
            }
            for s in sorted(m.sets, key=lambda x: x.number)
        ],
        "players": [
            {
                "side": p.side.value,
                "jersey": p.jersey,
                "full_name": p.person.full_name,
                "licence": p.person.licence,
                "is_captain": p.is_captain,
                "is_libero": p.is_libero,
            }
            for p in m.players
        ],
        "coaches": [
            {"side": c.side.value, "role": c.role.value, "full_name": c.person.full_name, "licence": c.person.licence}
            for c in m.coaches
        ],
        "referees": [
            {"role": r.role.value, "full_name": r.person.full_name, "licence": r.person.licence} for r in m.referees
        ],
    }
    return DomainShowPayload(resource="matches", renderables=renderables, json_data=json_data)


def _show_pool(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(PoolModel).options(
        selectinload(PoolModel.season),
        selectinload(PoolModel.organizer),
        selectinload(PoolModel.competition),
    )
    pools = list(session.scalars(stmt.where(PoolModel.code == q.upper())).all())
    if not pools and q.isdigit():
        by_id = session.scalar(stmt.where(PoolModel.id == int(q)))
        if by_id is not None:
            pools = [by_id]
    if not pools:
        pools = list(session.scalars(stmt.where(PoolModel.name.ilike(f"%{q}%")).limit(15)).all())

    if not pools:
        raise ResourceNotFoundError(f"Aucune poule trouvée pour {query!r}.")
    if len(pools) > 1:
        candidates = [f"id={p.id} · {p.code} ({p.season.code}, {p.organizer.code_ffvb}) — {p.name}" for p in pools]
        raise AmbiguousResourceError(query, candidates)

    p = pools[0]
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID / Code :", f"#{p.id} · [bold]{escape(p.code)}[/bold]")
    grid.add_row("Nom :", escape(p.name))
    grid.add_row("Saison / Entité :", f"{escape(p.season.code)} · {escape(p.organizer.code_ffvb)}")
    grid.add_row("Compétition :", escape(p.competition.name))
    grid.add_row(
        "Catégorie / Genre :",
        f"{escape(p.category.value)} · {escape(p.gender.value)} · {escape(p.division.value)}",
    )
    fmt_line = f"{escape(p.play_format.value)} · {escape(p.play_variant.value)} · {escape(p.echelon.value)}"
    grid.add_row("Format :", fmt_line)

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]🏆 Poule {escape(p.code)}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]

    team_seasons = list(
        session.scalars(
            select(TeamSeasonModel)
            .where(TeamSeasonModel.pool_id == p.id)
            .options(selectinload(TeamSeasonModel.club))
            .order_by(TeamSeasonModel.name)
        ).all()
    )
    ts_ids = [t.id for t in team_seasons]
    stats_map: dict[int, TeamSeasonStatisticsModel] = {}
    if ts_ids:
        for st in session.scalars(
            select(TeamSeasonStatisticsModel).where(TeamSeasonStatisticsModel.team_season_id.in_(ts_ids))
        ):
            stats_map[st.team_season_id] = st

    def _standings_key(ts: TeamSeasonModel) -> tuple[int, int, int, int, str]:
        st = stats_map.get(ts.id)
        if not st:
            return (0, 0, 0, 0, ts.name)
        r_pts = int((st.metrics or {}).get("ranking_points", st.wins * 3))
        return (-r_pts, -st.wins, -(st.sets_won - st.sets_lost), -(st.points_for - st.points_against), ts.name)

    team_seasons.sort(key=_standings_key)
    standings_tbl = Table(title=f"Équipes & Classement ({len(team_seasons)})", box=box.SIMPLE_HEAVY, expand=True)
    standings_tbl.add_column("#", justify="right", style="dim")
    standings_tbl.add_column("Équipe", style="bold")
    standings_tbl.add_column("Club")
    standings_tbl.add_column("Pts", justify="right", style="bold cyan")
    standings_tbl.add_column("MJ", justify="right")
    standings_tbl.add_column("V", justify="right", style="green")
    standings_tbl.add_column("D", justify="right", style="red")
    standings_tbl.add_column("Sets", justify="right")
    standings_tbl.add_column("Points", justify="right")

    standings_json: list[dict[str, Any]] = []
    for idx, ts in enumerate(team_seasons, start=1):
        st = stats_map.get(ts.id)
        club_txt = f"{ts.club.code_ffvb} {ts.club.name}" if ts.club else "—"
        r_pts = (st.metrics or {}).get("ranking_points", st.wins * 3) if st else 0
        standings_tbl.add_row(
            str(idx),
            escape(ts.name),
            escape(club_txt),
            str(r_pts),
            str(st.matches_played if st else 0),
            str(st.wins if st else 0),
            str(st.losses if st else 0),
            f"{st.sets_won}:{st.sets_lost}" if st else "0:0",
            f"{st.points_for}:{st.points_against}" if st else "0:0",
        )
        standings_json.append(
            {
                "rank": idx,
                "team_season_id": ts.id,
                "team": ts.name,
                "club_code": ts.club.code_ffvb if ts.club else None,
                "ranking_points": r_pts,
                "matches_played": st.matches_played if st else 0,
                "wins": st.wins if st else 0,
                "losses": st.losses if st else 0,
                "sets_won": st.sets_won if st else 0,
                "sets_lost": st.sets_lost if st else 0,
            }
        )
    if team_seasons:
        renderables.append(standings_tbl)

    recent_matches = list(
        session.scalars(
            select(MatchModel)
            .where(MatchModel.pool_id == p.id)
            .options(selectinload(MatchModel.home_team), selectinload(MatchModel.away_team))
            .order_by(MatchModel.scheduled_date.desc(), MatchModel.code)
            .limit(15)
        ).all()
    )
    if recent_matches:
        mtbl = Table(title="Derniers matchs (max 15)", box=box.SIMPLE_HEAVY, expand=True)
        mtbl.add_column("Code", style="cyan")
        mtbl.add_column("Date")
        mtbl.add_column("Domicile")
        mtbl.add_column("Score")
        mtbl.add_column("Extérieur")
        mtbl.add_column("Statut")
        for m in recent_matches:
            sc = f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else (m.calendar_result or "—")
            mtbl.add_row(
                escape(m.code),
                m.scheduled_date.isoformat() if m.scheduled_date else "—",
                escape(m.home_team.name if m.home_team else "—"),
                escape(sc),
                escape(m.away_team.name if m.away_team else "—"),
                _status_badge(m.status),
            )
        renderables.append(mtbl)

    return DomainShowPayload(
        resource="pools",
        renderables=renderables,
        json_data={
            "id": p.id,
            "code": p.code,
            "name": p.name,
            "season": p.season.code,
            "organizer": p.organizer.code_ffvb,
            "competition": p.competition.name,
            "category": p.category.value,
            "gender": p.gender.value,
            "division": p.division.value,
            "standings": standings_json,
        },
    )


def _show_club(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(ClubModel).options(
        selectinload(ClubModel.league),
        selectinload(ClubModel.committee),
        selectinload(ClubModel.address),
    )
    clubs = list(session.scalars(stmt.where(ClubModel.code_ffvb == q)).all())
    if not clubs and q.isdigit():
        by_id = session.scalar(stmt.where(ClubModel.id == int(q)))
        if by_id is not None:
            clubs = [by_id]
    if not clubs:
        clubs = list(session.scalars(stmt.where(ClubModel.name.ilike(f"%{q}%")).limit(15)).all())

    if not clubs:
        raise ResourceNotFoundError(f"Aucun club trouvé pour {query!r}.")
    if len(clubs) > 1:
        candidates = [f"id={c.id} · {c.code_ffvb} — {c.name} ({c.city or '?'})" for c in clubs]
        raise AmbiguousResourceError(query, candidates)

    c = clubs[0]
    club_stats = session.scalar(select(ClubStatisticsModel).where(ClubStatisticsModel.club_id == c.id))
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID / Code FFVB :", f"#{c.id} · [bold]{escape(c.code_ffvb)}[/bold]")
    grid.add_row("Nom :", f"[bold]{escape(c.name)}[/bold]")
    league_txt = escape(c.league.code_ffvb if c.league else "—")
    committee_txt = escape(c.committee.code_ffvb if c.committee else "—")
    grid.add_row("Ligue / Comité :", f"{league_txt} · {committee_txt}")
    grid.add_row("Ville / Dép. :", f"{escape(c.city or '—')} ({escape(c.department or '—')})")
    if c.address and c.address.raw_address:
        grid.add_row("Adresse :", escape(c.address.raw_address))
    if c.email:
        grid.add_row("Email :", escape(c.email))
    if c.phone or c.phones:
        grid.add_row("Téléphone :", escape(c.phone or ", ".join(c.phones)))
    if c.website:
        grid.add_row("Site web :", escape(c.website))
    if c.president:
        grid.add_row("Président :", escape(c.president))
    if c.correspondent:
        grid.add_row("Correspondant :", escape(c.correspondent))
    if c.colors:
        grid.add_row("Couleurs :", escape(", ".join(c.colors)))
    if club_stats:
        bilan_txt = (
            f"{club_stats.matches_played:,} matchs · "
            f"[green]{club_stats.wins}V[/green] / [red]{club_stats.losses}D[/red] · "
            f"Sets {club_stats.sets_won}:{club_stats.sets_lost}"
        )
        grid.add_row("Bilan global :", bilan_txt)

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]🏛 Club {escape(c.code_ffvb)}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]

    team_seasons = list(
        session.scalars(
            select(TeamSeasonModel)
            .where(TeamSeasonModel.club_id == c.id)
            .options(
                selectinload(TeamSeasonModel.season),
                selectinload(TeamSeasonModel.pool),
                selectinload(TeamSeasonModel.home_venue),
            )
            .order_by(TeamSeasonModel.season_id.desc(), TeamSeasonModel.name)
        ).all()
    )
    if team_seasons:
        ttbl = Table(title=f"Équipes engagées ({len(team_seasons)})", box=box.SIMPLE_HEAVY, expand=True)
        ttbl.add_column("ID", style="dim", justify="right")
        ttbl.add_column("Saison")
        ttbl.add_column("Poule", style="cyan")
        ttbl.add_column("Équipe", style="bold")
        ttbl.add_column("Division")
        ttbl.add_column("Coach")
        ttbl.add_column("Salle")
        for ts in team_seasons:
            ttbl.add_row(
                str(ts.id),
                escape(ts.season.code),
                escape(ts.pool.code),
                escape(ts.name),
                escape(ts.pool.division.value),
                escape(ts.coach_name or "—"),
                escape(ts.home_venue.name if ts.home_venue else "—"),
            )
        renderables.append(ttbl)

    return DomainShowPayload(
        resource="clubs",
        renderables=renderables,
        json_data={
            "id": c.id,
            "code_ffvb": c.code_ffvb,
            "name": c.name,
            "city": c.city,
            "department": c.department,
            "league": c.league.code_ffvb if c.league else None,
            "committee": c.committee.code_ffvb if c.committee else None,
            "email": c.email,
            "website": c.website,
            "president": c.president,
            "team_seasons": [
                {"id": ts.id, "season": ts.season.code, "pool": ts.pool.code, "name": ts.name} for ts in team_seasons
            ],
        },
    )


def _show_team(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(TeamSeasonModel).options(
        selectinload(TeamSeasonModel.season),
        selectinload(TeamSeasonModel.competition),
        selectinload(TeamSeasonModel.pool),
        selectinload(TeamSeasonModel.club),
        selectinload(TeamSeasonModel.home_venue),
    )
    teams: list[TeamSeasonModel] = []
    if q.isdigit():
        by_id = session.scalar(stmt.where(TeamSeasonModel.id == int(q)))
        if by_id is not None:
            teams = [by_id]
    if not teams:
        teams = list(session.scalars(stmt.where(TeamSeasonModel.name.ilike(f"%{q}%")).limit(15)).all())

    if not teams:
        raise ResourceNotFoundError(f"Aucune équipe trouvée pour {query!r}.")
    if len(teams) > 1:
        candidates = [f"id={t.id} · {t.name} ({t.season.code}, poule {t.pool.code})" for t in teams]
        raise AmbiguousResourceError(query, candidates)

    t = teams[0]
    st = session.scalar(select(TeamSeasonStatisticsModel).where(TeamSeasonStatisticsModel.team_season_id == t.id))
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID :", f"#{t.id}")
    grid.add_row("Équipe :", f"[bold]{escape(t.name)}[/bold]")
    grid.add_row("Saison / Poule :", f"{escape(t.season.code)} · {escape(t.pool.code)} — {escape(t.pool.name)}")
    grid.add_row("Compétition :", escape(t.competition.name))
    grid.add_row("Club :", f"{escape(t.club.code_ffvb)} — {escape(t.club.name)}" if t.club else "—")
    if t.coach_name or t.assistant_coach_name:
        grid.add_row("Coach(s) :", escape(", ".join(x for x in (t.coach_name, t.assistant_coach_name) if x)))
    if t.home_venue:
        grid.add_row("Salle :", escape(t.home_venue.name))
    if st:
        tm_m = st.metrics or {}
        r_pts = tm_m.get("ranking_points")
        pts_suffix = f" · {r_pts} pts" if r_pts is not None else ""
        grid.add_row(
            "Statistiques :",
            f"{st.matches_played} joués · [green]{st.wins}V[/green] / [red]{st.losses}D[/red]{pts_suffix} · "
            f"Sets {st.sets_won}:{st.sets_lost} · Pts {st.points_for}:{st.points_against}",
        )
        bp_pct = tm_m.get("break_point_pct")
        fbso_pct = tm_m.get("immediate_sideout_pct")
        if bp_pct is not None or fbso_pct is not None:
            bp_s = f"{bp_pct:.1f}%" if bp_pct is not None else "—"
            so_s = f"{fbso_pct:.1f}%" if fbso_pct is not None else "—"
            grid.add_row(
                "Service / Réc. :",
                f"BP% {bp_s} · FBSO% {so_s} · Max série {tm_m.get('max_service_run', 0)}",
            )

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]👕 Équipe {escape(t.name)}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]

    player_rows = session.execute(
        select(
            PersonModel.id,
            PersonModel.licence,
            PersonModel.full_name,
            func.count(MatchPlayerModel.id).label("matches"),
        )
        .join(MatchPlayerModel, MatchPlayerModel.person_id == PersonModel.id)
        .where(MatchPlayerModel.team_season_id == t.id)
        .group_by(PersonModel.id, PersonModel.licence, PersonModel.full_name)
        .order_by(func.count(MatchPlayerModel.id).desc(), PersonModel.full_name)
    ).all()
    if player_rows:
        ptbl = Table(title=f"Joueurs recensés ({len(player_rows)})", box=box.SIMPLE_HEAVY, expand=True)
        ptbl.add_column("ID", style="dim", justify="right")
        ptbl.add_column("Licence", style="cyan")
        ptbl.add_column("Nom")
        ptbl.add_column("Feuilles de match", justify="right", style="green")
        for pid, lic, fname, cnt in player_rows:
            ptbl.add_row(str(pid), escape(lic or "—"), escape(fname), str(cnt))
        renderables.append(ptbl)

    return DomainShowPayload(
        resource="teams",
        renderables=renderables,
        json_data={
            "id": t.id,
            "name": t.name,
            "season": t.season.code,
            "pool": t.pool.code,
            "club": t.club.code_ffvb if t.club else None,
            "players": [
                {"id": pid, "licence": lic, "full_name": fname, "matches": cnt} for pid, lic, fname, cnt in player_rows
            ],
        },
    )


def _show_person(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    persons = list(session.scalars(select(PersonModel).where(PersonModel.licence == q)).all())
    if not persons and q.isdigit():
        by_id = session.scalar(select(PersonModel).where(PersonModel.id == int(q)))
        if by_id is not None:
            persons = [by_id]
    if not persons:
        stmt = select(PersonModel).where(PersonModel.full_name.ilike(f"%{q}%")).limit(15)
        persons = list(session.scalars(stmt).all())

    if not persons:
        raise ResourceNotFoundError(f"Aucune personne trouvée pour {query!r}.")
    if len(persons) > 1:
        candidates = [f"id={p.id} · licence={p.licence or '—'} — {p.full_name}" for p in persons]
        raise AmbiguousResourceError(query, candidates)

    p = persons[0]
    p_cnt = int(session.scalar(select(func.count(MatchPlayerModel.id)).where(MatchPlayerModel.person_id == p.id)) or 0)
    c_cnt = int(session.scalar(select(func.count(MatchCoachModel.id)).where(MatchCoachModel.person_id == p.id)) or 0)
    r_cnt = int(
        session.scalar(select(func.count(MatchRefereeModel.id)).where(MatchRefereeModel.person_id == p.id)) or 0
    )

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID :", f"#{p.id}")
    grid.add_row("Nom complet :", f"[bold]{escape(p.full_name)}[/bold]")
    grid.add_row("Licence :", escape(p.licence or "—"))
    grid.add_row("Ligue par défaut :", escape(p.default_league_code or "—"))
    grid.add_row("Apparitions :", f"{p_cnt:,} joueur · {c_cnt:,} coach · {r_cnt:,} arbitre")

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]👤 {escape(p.full_name)}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]

    season_stats = list(
        session.execute(
            select(PlayerSeasonStatisticsModel, SeasonModel.code, TeamSeasonModel.name, PoolModel.code)
            .join(SeasonModel, PlayerSeasonStatisticsModel.season_id == SeasonModel.id)
            .join(TeamSeasonModel, PlayerSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
            .where(PlayerSeasonStatisticsModel.person_id == p.id)
            .order_by(SeasonModel.start_year.desc())
        ).all()
    )
    if season_stats:
        stbl = Table(title="Statistiques par saison", box=box.SIMPLE_HEAVY, expand=True)
        stbl.add_column("Saison")
        stbl.add_column("Poule", style="cyan")
        stbl.add_column("Équipe")
        stbl.add_column("Listé", justify="right")
        stbl.add_column("Joués", justify="right")
        stbl.add_column("Sets", justify="right")
        stbl.add_column("Tours", justify="right")
        stbl.add_column("BP", justify="right", style="green")
        stbl.add_column("BP%", justify="right")
        stbl.add_column("Max", justify="right")
        for st, scode, tname, pcode in season_stats:
            sm = st.metrics or {}
            bp_pct = sm.get("break_point_pct")
            stbl.add_row(
                escape(scode),
                escape(pcode),
                escape(tname),
                str(st.matches_listed),
                str(st.matches_played),
                str(st.sets_played),
                str(st.service_turns),
                str(st.points_won_serving),
                f"{bp_pct:.1f}%" if bp_pct is not None else "—",
                str(sm.get("max_service_run", 0)),
            )
        renderables.append(stbl)

    recent_player = list(
        session.scalars(
            select(MatchPlayerModel)
            .where(MatchPlayerModel.person_id == p.id)
            .options(
                selectinload(MatchPlayerModel.match).selectinload(MatchModel.home_team),
                selectinload(MatchPlayerModel.match).selectinload(MatchModel.away_team),
                selectinload(MatchPlayerModel.match).selectinload(MatchModel.pool),
            )
            .order_by(MatchPlayerModel.id.desc())
            .limit(15)
        ).all()
    )
    if recent_player:
        mtbl = Table(title="Derniers matchs (joueur)", box=box.SIMPLE_HEAVY, expand=True)
        mtbl.add_column("Code", style="cyan")
        mtbl.add_column("Date")
        mtbl.add_column("Poule")
        mtbl.add_column("N°", justify="right")
        mtbl.add_column("Rencontre")
        mtbl.add_column("Score")
        for mp in recent_player:
            m = mp.match
            sc = f"{m.home_sets}-{m.away_sets}" if m.home_sets is not None else "—"
            vs = f"{m.home_team.name if m.home_team else '?'} vs {m.away_team.name if m.away_team else '?'}"
            mtbl.add_row(
                escape(m.code),
                m.scheduled_date.isoformat() if m.scheduled_date else "—",
                escape(m.pool.code),
                str(mp.jersey) if mp.jersey is not None else "—",
                escape(vs),
                sc,
            )
        renderables.append(mtbl)

    return DomainShowPayload(
        resource="persons",
        renderables=renderables,
        json_data={
            "id": p.id,
            "licence": p.licence,
            "full_name": p.full_name,
            "default_league_code": p.default_league_code,
            "season_stats": [
                {
                    "season": scode,
                    "pool": pcode,
                    "team": tname,
                    "matches_listed": st.matches_listed,
                    "matches_played": st.matches_played,
                    "sets_played": st.sets_played,
                    "service_turns": st.service_turns,
                    "points_won_serving": st.points_won_serving,
                }
                for st, scode, tname, pcode in season_stats
            ],
        },
    )


def _show_entity(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(EntityModel).options(
        selectinload(EntityModel.parent),
        selectinload(EntityModel.children),
        selectinload(EntityModel.address),
    )
    entities = list(session.scalars(stmt.where(EntityModel.code_ffvb == q.upper())).all())
    if not entities and q.isdigit():
        by_id = session.scalar(stmt.where(EntityModel.id == int(q)))
        if by_id is not None:
            entities = [by_id]
    if not entities:
        entities = list(session.scalars(stmt.where(EntityModel.name.ilike(f"%{q}%")).limit(15)).all())

    if not entities:
        raise ResourceNotFoundError(f"Aucune entité trouvée pour {query!r}.")
    if len(entities) > 1:
        candidates = [f"id={e.id} · {e.code_ffvb} — {e.name} ({e.echelon.value})" for e in entities]
        raise AmbiguousResourceError(query, candidates)

    e = entities[0]
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID / Code :", f"#{e.id} · [bold]{escape(e.code_ffvb)}[/bold]")
    grid.add_row("Nom :", f"[bold]{escape(e.name)}[/bold]")
    grid.add_row("Échelon / Num :", f"{escape(e.echelon.value)} · N° {escape(e.num_ffvb or '—')}")
    grid.add_row("Parent :", f"{escape(e.parent.code_ffvb)} — {escape(e.parent.name)}" if e.parent else "—")
    if e.email:
        grid.add_row("Email :", escape(e.email))
    if e.phone or e.phones:
        grid.add_row("Téléphone :", escape(e.phone or ", ".join(e.phones)))
    if e.website:
        grid.add_row("Site web :", escape(e.website))
    if e.president:
        grid.add_row("Président :", escape(e.president))

    title = f"[bold cyan]🏢 Entité {escape(e.code_ffvb)}[/bold cyan]"
    renderables: list[RenderableType] = [Panel(grid, title=title, border_style="cyan", box=box.ROUNDED)]

    if e.children:
        ctbl = Table(title=f"Sous-entités ({len(e.children)})", box=box.SIMPLE_HEAVY, expand=True)
        ctbl.add_column("Code", style="cyan")
        ctbl.add_column("Nom")
        ctbl.add_column("Échelon")
        for ch in sorted(e.children, key=lambda x: x.code_ffvb):
            ctbl.add_row(escape(ch.code_ffvb), escape(ch.name), escape(ch.echelon.value))
        renderables.append(ctbl)

    comps = list(
        session.scalars(
            select(CompetitionModel)
            .where(CompetitionModel.organizer_id == e.id)
            .options(selectinload(CompetitionModel.season))
            .order_by(CompetitionModel.season_id.desc(), CompetitionModel.name)
            .limit(25)
        ).all()
    )
    if comps:
        cmptbl = Table(title="Compétitions organisées (max 25)", box=box.SIMPLE_HEAVY, expand=True)
        cmptbl.add_column("ID", style="dim", justify="right")
        cmptbl.add_column("Saison")
        cmptbl.add_column("Nom")
        cmptbl.add_column("Échelon")
        for cp in comps:
            cmptbl.add_row(str(cp.id), escape(cp.season.code), escape(cp.name), escape(cp.echelon.value))
        renderables.append(cmptbl)

    return DomainShowPayload(
        resource="entities",
        renderables=renderables,
        json_data={
            "id": e.id,
            "code_ffvb": e.code_ffvb,
            "num_ffvb": e.num_ffvb,
            "name": e.name,
            "echelon": e.echelon.value,
            "parent": e.parent.code_ffvb if e.parent else None,
            "children": [ch.code_ffvb for ch in e.children],
        },
    )


def _show_competition(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(CompetitionModel).options(
        selectinload(CompetitionModel.season),
        selectinload(CompetitionModel.organizer),
        selectinload(CompetitionModel.pools),
    )
    comps: list[CompetitionModel] = []
    if q.isdigit():
        by_id = session.scalar(stmt.where(CompetitionModel.id == int(q)))
        if by_id is not None:
            comps = [by_id]
    if not comps:
        comps = list(session.scalars(stmt.where(CompetitionModel.name.ilike(f"%{q}%")).limit(15)).all())

    if not comps:
        raise ResourceNotFoundError(f"Aucune compétition trouvée pour {query!r}.")
    if len(comps) > 1:
        candidates = [f"id={c.id} · {c.name} ({c.season.code}, {c.organizer.code_ffvb})" for c in comps]
        raise AmbiguousResourceError(query, candidates)

    c = comps[0]
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID :", f"#{c.id}")
    grid.add_row("Nom :", f"[bold]{escape(c.name)}[/bold]")
    grid.add_row("Saison / Entité :", f"{escape(c.season.code)} · {escape(c.organizer.code_ffvb)}")
    grid.add_row("Échelon :", escape(c.echelon.value))

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]🥇 Compétition #{c.id}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]
    if c.pools:
        ptbl = Table(title=f"Poules ({len(c.pools)})", box=box.SIMPLE_HEAVY, expand=True)
        ptbl.add_column("ID", style="dim", justify="right")
        ptbl.add_column("Code", style="cyan")
        ptbl.add_column("Nom")
        ptbl.add_column("Catégorie")
        ptbl.add_column("Genre")
        ptbl.add_column("Division")
        for pl in sorted(c.pools, key=lambda x: x.code):
            ptbl.add_row(
                str(pl.id),
                escape(pl.code),
                escape(pl.name),
                escape(pl.category.value),
                escape(pl.gender.value),
                escape(pl.division.value),
            )
        renderables.append(ptbl)

    return DomainShowPayload(
        resource="competitions",
        renderables=renderables,
        json_data={
            "id": c.id,
            "name": c.name,
            "season": c.season.code,
            "organizer": c.organizer.code_ffvb,
            "echelon": c.echelon.value,
            "pools": [{"id": pl.id, "code": pl.code, "name": pl.name} for pl in c.pools],
        },
    )


def _show_venue(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    stmt = select(VenueModel).options(selectinload(VenueModel.address))
    venues: list[VenueModel] = []
    if q.isdigit():
        by_id = session.scalar(stmt.where(VenueModel.id == int(q)))
        if by_id is not None:
            venues = [by_id]
    if not venues:
        venues = list(
            session.scalars(
                stmt.where(or_(VenueModel.name.ilike(f"%{q}%"), VenueModel.city.ilike(f"%{q}%"))).limit(15)
            ).all()
        )
    if not venues:
        raise ResourceNotFoundError(f"Aucune salle trouvée pour {query!r}.")
    if len(venues) > 1:
        candidates = [f"id={v.id} · {v.name} ({v.city or '?'})" for v in venues]
        raise AmbiguousResourceError(query, candidates)

    v = venues[0]
    m_count = int(session.scalar(select(func.count(MatchModel.id)).where(MatchModel.venue_id == v.id)) or 0)
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("ID :", f"#{v.id}")
    grid.add_row("Nom :", f"[bold]{escape(v.name)}[/bold]")
    grid.add_row("Ville / CP :", f"{escape(v.city or '—')} ({escape(v.postal_code or '—')})")
    if v.address and v.address.raw_address:
        grid.add_row("Adresse :", escape(v.address.raw_address))
    if v.phone:
        grid.add_row("Téléphone :", escape(v.phone))
    if v.surface or v.capacity:
        grid.add_row("Sol / Capacité :", f"{escape(v.surface or '—')} · {v.capacity or '—'}")
    if v.latitude is not None and v.longitude is not None:
        grid.add_row("Coordonnées GPS :", f"{v.latitude:.5f}, {v.longitude:.5f}")
    grid.add_row("Matchs enregistrés :", f"{m_count:,}")

    panel = Panel(grid, title=f"[bold cyan]🏟 Salle #{v.id}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    return DomainShowPayload(
        resource="venues",
        renderables=[panel],
        json_data={
            "id": v.id,
            "name": v.name,
            "city": v.city,
            "postal_code": v.postal_code,
            "phone": v.phone,
            "latitude": v.latitude,
            "longitude": v.longitude,
            "matches_count": m_count,
        },
    )


def _show_run(session: Session, query: str) -> DomainShowPayload:
    q = query.strip()
    if not q.isdigit():
        raise ResourceNotFoundError(f"Identifiant d'ingestion numérique attendu (reçu : {query!r}).")
    run = session.scalar(select(ImportRunModel).where(ImportRunModel.id == int(q)))
    if run is None:
        raise ResourceNotFoundError(f"Aucune exécution d'import #{q}.")

    steps = list(
        session.scalars(
            select(ImportStepModel).where(ImportStepModel.import_run_id == run.id).order_by(ImportStepModel.id)
        ).all()
    )
    errors = list(
        session.scalars(
            select(ImportErrorModel)
            .where(ImportErrorModel.import_run_id == run.id)
            .order_by(ImportErrorModel.id)
            .limit(50)
        ).all()
    )

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()
    grid.add_row("Run ID :", f"#{run.id}")
    grid.add_row("Source / Type :", f"{escape(run.source_system)} · {escape(run.import_type)}")
    grid.add_row("Statut :", _run_status_badge(run.status))
    grid.add_row("Début :", _fmt_dt(run.started_at))
    grid.add_row("Fin :", _fmt_dt(run.finished_at))
    grid.add_row("Durée :", _fmt_duration(run.started_at, run.finished_at))
    counters_txt = (
        f"vus={run.seen_count:,} · succès={run.success_count:,} · "
        f"warnings={run.warning_count:,} · erreurs={run.error_count:,}"
    )
    grid.add_row("Compteurs :", counters_txt)

    renderables: list[RenderableType] = [
        Panel(grid, title=f"[bold cyan]📥 Import Run #{run.id}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
    ]

    if steps:
        stbl = Table(title=f"Étapes ({len(steps)})", box=box.SIMPLE_HEAVY, expand=True)
        stbl.add_column("Étape", style="bold cyan")
        stbl.add_column("Statut")
        stbl.add_column("Traités", justify="right", style="green")
        stbl.add_column("Durée", justify="right")
        for st in steps:
            stbl.add_row(
                escape(st.name),
                _run_status_badge(st.status),
                f"{st.processed_count:,}",
                _fmt_duration(st.started_at, st.finished_at),
            )
        renderables.append(stbl)

    if errors:
        etbl = Table(title=f"Erreurs / Avertissements ({len(errors)} max 50)", box=box.SIMPLE_HEAVY, expand=True)
        etbl.add_column("Type")
        etbl.add_column("ID externe")
        etbl.add_column("Message")
        for err in errors:
            etbl.add_row(
                escape(err.entity_type or "—"),
                escape(err.external_id or err.archive_key or "—"),
                escape(err.message),
            )
        renderables.append(etbl)

    return DomainShowPayload(
        resource="runs",
        renderables=renderables,
        json_data={
            "id": run.id,
            "source_system": run.source_system,
            "import_type": run.import_type,
            "status": run.status,
            "started_at": serialize_value(run.started_at),
            "finished_at": serialize_value(run.finished_at),
            "seen_count": run.seen_count,
            "success_count": run.success_count,
            "warning_count": run.warning_count,
            "error_count": run.error_count,
            "steps": [
                {
                    "name": st.name,
                    "status": st.status,
                    "processed_count": st.processed_count,
                    "started_at": serialize_value(st.started_at),
                    "finished_at": serialize_value(st.finished_at),
                }
                for st in steps
            ],
            "errors": [
                {
                    "entity_type": err.entity_type,
                    "external_id": err.external_id,
                    "archive_key": err.archive_key,
                    "message": err.message,
                }
                for err in errors
            ],
        },
    )


_SHOW_HANDLERS = {
    "entities": _show_entity,
    "clubs": _show_club,
    "competitions": _show_competition,
    "pools": _show_pool,
    "teams": _show_team,
    "matches": _show_match,
    "persons": _show_person,
    "venues": _show_venue,
    "runs": _show_run,
}


def show_domain_resource(session: Session, resource: str, query: str) -> DomainShowPayload:
    """Inspect a single domain entity and its relationships."""
    canonical = resolve_resource_name(resource, for_show=True)
    return _SHOW_HANDLERS[canonical](session, query)
