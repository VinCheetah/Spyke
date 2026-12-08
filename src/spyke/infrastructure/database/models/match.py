"""Match, set, lineup, tactical event, referee, coach, and sanction ORM models."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, Time, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from spyke.domain.enums import MatchStatus, RoleCoach, RoleReferee, Side, TypeSanction
from spyke.infrastructure.database.models.base import Base, JsonValue, enum_values

if TYPE_CHECKING:
    from spyke.infrastructure.database.models.competition import CompetitionModel, PoolModel, TeamSeasonModel
    from spyke.infrastructure.database.models.core import EntityModel, SeasonModel, VenueModel
    from spyke.infrastructure.database.models.person import PersonModel


class MatchModel(Base):
    """Canonical volleyball match merging FFVB calendar fixtures and FDME match sheets."""

    __tablename__ = "match"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    organizer_id: Mapped[int] = mapped_column(ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False, index=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competition.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pool_id: Mapped[int] = mapped_column(ForeignKey("pool.id", ondelete="CASCADE"), nullable=False, index=True)
    venue_id: Mapped[int | None] = mapped_column(ForeignKey("venue.id", ondelete="SET NULL"), index=True)

    home_team_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    away_team_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    home_team_is_a: Mapped[bool | None] = mapped_column(Boolean)
    winner_team_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)

    journee: Mapped[int | None] = mapped_column(Integer)
    scheduled_date: Mapped[date | None] = mapped_column(Date, index=True)
    scheduled_time: Mapped[time | None] = mapped_column(Time)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    status: Mapped[MatchStatus] = mapped_column(
        SAEnum(MatchStatus, native_enum=False, values_callable=enum_values),
        nullable=False,
        default=MatchStatus.UNKNOWN,
        index=True,
    )
    calendar_result: Mapped[str | None] = mapped_column(String(16))
    home_sets: Mapped[int | None] = mapped_column(Integer)
    away_sets: Mapped[int | None] = mapped_column(Integer)
    home_total_points: Mapped[int | None] = mapped_column(Integer)
    away_total_points: Mapped[int | None] = mapped_column(Integer)

    is_forfeit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_penalty: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_exempt: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_fdme: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    started_at: Mapped[time | None] = mapped_column(Time)
    ended_at: Mapped[time | None] = mapped_column(Time)
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    home_timeouts: Mapped[int | None] = mapped_column(Integer)
    away_timeouts: Mapped[int | None] = mapped_column(Integer)
    home_substitutions: Mapped[int | None] = mapped_column(Integer)
    away_substitutions: Mapped[int | None] = mapped_column(Integer)
    remarks: Mapped[str | None] = mapped_column(Text)
    fdme_parsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    season: Mapped[SeasonModel] = relationship(back_populates="matches")
    organizer: Mapped[EntityModel] = relationship(back_populates="matches")
    competition: Mapped[CompetitionModel] = relationship(back_populates="matches")
    pool: Mapped[PoolModel] = relationship(back_populates="matches")
    venue: Mapped[VenueModel | None] = relationship(back_populates="matches")
    home_team: Mapped[TeamSeasonModel | None] = relationship(back_populates="home_matches", foreign_keys=[home_team_id])
    away_team: Mapped[TeamSeasonModel | None] = relationship(back_populates="away_matches", foreign_keys=[away_team_id])
    winner_team: Mapped[TeamSeasonModel | None] = relationship(foreign_keys=[winner_team_id])
    sets: Mapped[list[MatchSetModel]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="MatchSetModel.number"
    )
    players: Mapped[list[MatchPlayerModel]] = relationship(back_populates="match", cascade="all, delete-orphan")
    coaches: Mapped[list[MatchCoachModel]] = relationship(back_populates="match", cascade="all, delete-orphan")
    referees: Mapped[list[MatchRefereeModel]] = relationship(back_populates="match", cascade="all, delete-orphan")
    sanctions: Mapped[list[MatchSanctionModel]] = relationship(back_populates="match", cascade="all, delete-orphan")
    pro_data: Mapped[MatchProDataModel | None] = relationship(
        back_populates="match", uselist=False, cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("season_id", "organizer_id", "code", name="uq_match_season_org_code"),
        Index("ix_match_pool_journee", "pool_id", "journee"),
    )


class MatchSetModel(Base):
    """Single set played in a match (sets 1 to 5)."""

    __tablename__ = "match_set"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    home_score: Mapped[int] = mapped_column(Integer, nullable=False)
    away_score: Mapped[int] = mapped_column(Integer, nullable=False)
    winner_side: Mapped[Side | None] = mapped_column(SAEnum(Side, native_enum=False, values_callable=enum_values))
    first_serving_side: Mapped[Side | None] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values)
    )
    started_at: Mapped[time | None] = mapped_column(Time)
    ended_at: Mapped[time | None] = mapped_column(Time)
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    court_switch_home_score: Mapped[int | None] = mapped_column(Integer)
    court_switch_away_score: Mapped[int | None] = mapped_column(Integer)

    match: Mapped[MatchModel] = relationship(back_populates="sets")
    team_states: Mapped[list[MatchSetTeamModel]] = relationship(
        back_populates="match_set", cascade="all, delete-orphan"
    )
    substitutions: Mapped[list[MatchSetSubstitutionModel]] = relationship(
        back_populates="match_set", cascade="all, delete-orphan"
    )
    timeouts: Mapped[list[MatchSetTimeoutModel]] = relationship(
        back_populates="match_set", cascade="all, delete-orphan"
    )

    __table_args__ = (UniqueConstraint("match_id", "number", name="uq_match_set_number"),)


class MatchSetTeamModel(Base):
    """Per-set tactical state (starting formation I..VI, service turns, totals) for one team."""

    __tablename__ = "match_set_team"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_set_id: Mapped[int] = mapped_column(
        ForeignKey("match_set.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_season_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    side: Mapped[Side] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    is_team_a: Mapped[bool] = mapped_column(Boolean, nullable=False)
    points: Mapped[int | None] = mapped_column(Integer)
    won: Mapped[bool | None] = mapped_column(Boolean)
    first_server: Mapped[bool | None] = mapped_column(Boolean)
    had_initial_x: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    final_service_position: Mapped[int | None] = mapped_column(Integer)
    timeouts_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    substitutions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    pos_1_player_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    pos_2_player_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    pos_3_player_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    pos_4_player_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    pos_5_player_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    pos_6_player_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))

    formation: Mapped[dict[str, str]] = mapped_column(JsonValue, nullable=False, default=dict)
    services: Mapped[dict[str, list[int]]] = mapped_column(JsonValue, nullable=False, default=dict)

    match_set: Mapped[MatchSetModel] = relationship(back_populates="team_states")

    __table_args__ = (UniqueConstraint("match_set_id", "side", name="uq_match_set_team_side"),)


class MatchSetSubstitutionModel(Base):
    """Player substitution recorded during a set."""

    __tablename__ = "match_set_substitution"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_set_id: Mapped[int] = mapped_column(
        ForeignKey("match_set.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_season_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    side: Mapped[Side] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    player_in_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), index=True)
    player_out_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), index=True)
    player_in_jersey: Mapped[int | None] = mapped_column(Integer)
    player_out_jersey: Mapped[int | None] = mapped_column(Integer)
    team_score: Mapped[int | None] = mapped_column(Integer)
    opponent_score: Mapped[int | None] = mapped_column(Integer)
    is_closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    match_set: Mapped[MatchSetModel] = relationship(back_populates="substitutions")


class MatchSetTimeoutModel(Base):
    """Timeout requested by a team during a set."""

    __tablename__ = "match_set_timeout"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_set_id: Mapped[int] = mapped_column(
        ForeignKey("match_set.id", ondelete="CASCADE"), nullable=False, index=True
    )
    team_season_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    side: Mapped[Side] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    team_score: Mapped[int] = mapped_column(Integer, nullable=False)
    opponent_score: Mapped[int] = mapped_column(Integer, nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    match_set: Mapped[MatchSetModel] = relationship(back_populates="timeouts")


class MatchPlayerModel(Base):
    """Player listed on a team's match sheet roster."""

    __tablename__ = "match_player"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    side: Mapped[Side] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    jersey: Mapped[int | None] = mapped_column(Integer)
    is_captain: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_libero: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    match: Mapped[MatchModel] = relationship(back_populates="players")
    person: Mapped[PersonModel] = relationship()

    __table_args__ = (
        UniqueConstraint("match_id", "team_season_id", "person_id", name="uq_match_player_unique"),
        Index("ix_match_player_person_match", "person_id", "match_id"),
    )


class MatchCoachModel(Base):
    """Team staff official listed on a match sheet (EA, EB, EC, ME, SO)."""

    __tablename__ = "match_coach"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    side: Mapped[Side] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    role: Mapped[RoleCoach] = mapped_column(
        SAEnum(RoleCoach, native_enum=False, values_callable=enum_values),
        nullable=False,
    )

    match: Mapped[MatchModel] = relationship(back_populates="coaches")
    person: Mapped[PersonModel] = relationship()

    __table_args__ = (
        UniqueConstraint("match_id", "team_season_id", "person_id", "role", name="uq_match_coach_unique"),
    )


class MatchRefereeModel(Base):
    """Match official (1st/2nd referee, scorer, assistant scorer, venue supervisor, line judge)."""

    __tablename__ = "match_referee"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[RoleReferee] = mapped_column(
        SAEnum(RoleReferee, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    league_code: Mapped[str | None] = mapped_column(String(64))
    department: Mapped[str | None] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="fdme")

    match: Mapped[MatchModel] = relationship(back_populates="referees")
    person: Mapped[PersonModel] = relationship()

    __table_args__ = (UniqueConstraint("match_id", "person_id", "role", name="uq_match_referee_unique"),)


class MatchSanctionModel(Base):
    """Disciplinary sanction recorded on an FDME match sheet."""

    __tablename__ = "match_sanction"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    side: Mapped[Side] = mapped_column(
        SAEnum(Side, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    set_number: Mapped[int] = mapped_column(Integer, nullable=False)
    sanction_type: Mapped[TypeSanction] = mapped_column(
        SAEnum(TypeSanction, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    player_jersey: Mapped[str | None] = mapped_column(String(8))
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    team_score: Mapped[int | None] = mapped_column(Integer)
    opponent_score: Mapped[int | None] = mapped_column(Integer)

    match: Mapped[MatchModel] = relationship(back_populates="sanctions")


class MatchProDataModel(Base):
    """Canonical professional LNV DataProject enrichment (scouting stats, rallies, MVP, attendance)."""

    __tablename__ = "match_pro_data"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, unique=True)
    dataproject_match_id: Mapped[int | None] = mapped_column(Integer, index=True)
    comp_id: Mapped[int | None] = mapped_column(Integer)
    cid: Mapped[int | None] = mapped_column(Integer)
    pid: Mapped[int | None] = mapped_column(Integer)
    dataproject_url: Mapped[str | None] = mapped_column(String(500))
    scoresheet_pdf_url: Mapped[str | None] = mapped_column(String(500))
    datavolley_pdf_url: Mapped[str | None] = mapped_column(String(500))
    spectators: Mapped[int | None] = mapped_column(Integer)
    mvp_name: Mapped[str | None] = mapped_column(String(255))
    mvp_person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), index=True)
    home_coach_name: Mapped[str | None] = mapped_column(String(255))
    away_coach_name: Mapped[str | None] = mapped_column(String(255))
    partial_scores: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    set_durations: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    home_players_stats: Mapped[list[dict[str, Any]]] = mapped_column(JsonValue, nullable=False, default=list)
    away_players_stats: Mapped[list[dict[str, Any]]] = mapped_column(JsonValue, nullable=False, default=list)
    rallies_by_set: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    match: Mapped[MatchModel] = relationship(back_populates="pro_data")
