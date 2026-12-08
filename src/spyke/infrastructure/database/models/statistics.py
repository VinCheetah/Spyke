"""Derived analytical statistics ORM models across all volleyball entities and scopes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from spyke.domain.enums import Side
from spyke.infrastructure.database.models.base import Base, JsonValue, enum_values


class MatchStatisticsModel(Base):
    """Immutable match & set-flow analytical profile derived from canonical FDME facts."""

    __tablename__ = "match_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, unique=True)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    total_sets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeline_valid_sets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    all_timelines_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    total_rallies: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_service_run: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lead_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ties_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreak_played: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    comeback_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    close_sets_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class TeamMatchStatisticsModel(Base):
    """Immutable per-team analytical metrics for a single match."""

    __tablename__ = "team_match_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="CASCADE"), index=True)
    side: Mapped[Side] = mapped_column(SAEnum(Side, native_enum=False, values_callable=enum_values), nullable=False)
    won: Mapped[bool | None] = mapped_column(Boolean)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_for: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_against: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    serves_attempted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    break_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sideouts_earned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    immediate_sideouts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    opponent_service_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    opponent_serves_attempted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_service_run: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeouts_called: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeouts_effective: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    substitutions_made: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("match_id", "side", name="uq_team_match_statistics_side"),
        Index("ix_team_match_stats_ts_match", "team_season_id", "match_id"),
    )


class PlayerMatchStatisticsModel(Base):
    """Atomic player metrics for one match derived from FDME sheets."""

    __tablename__ = "player_match_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    sets_started: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_subbed_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_won_serving: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_service_run: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)

    __table_args__ = (
        UniqueConstraint("match_id", "team_season_id", "person_id", name="uq_player_match_statistics"),
        Index("ix_player_match_stats_person_match", "person_id", "match_id"),
    )


class PlayerSeasonStatisticsModel(Base):
    """Derived player metrics scoped to a season and team_season."""

    __tablename__ = "player_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    matches_listed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_won_serving: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)

    __table_args__ = (UniqueConstraint("season_id", "team_season_id", "person_id", name="uq_player_season_statistics"),)


class PlayerCareerStatisticsModel(Base):
    """Cross-season career player rollup aggregated from match statistics."""

    __tablename__ = "player_career_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, unique=True)
    seasons_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clubs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_listed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_started: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_subbed_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    serves_attempted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_won_serving: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_service_run: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class TeamSeasonStatisticsModel(Base):
    """Derived team standings and performance metrics for a competition pool/season."""

    __tablename__ = "team_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    forfeits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_for: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_against: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)

    __table_args__ = (UniqueConstraint("season_id", "team_season_id", name="uq_team_season_statistics"),)


class TeamStatisticsModel(Base):
    """Cross-season rollup for a canonical club team identity."""

    __tablename__ = "team_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id", ondelete="CASCADE"), nullable=False, unique=True)
    seasons_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    forfeits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_for: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_against: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class CoachSeasonStatisticsModel(Base):
    """Derived coach/staff metrics scoped to a season and team_season."""

    __tablename__ = "coach_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    matches_coached: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreaks_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreaks_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeouts_called: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeouts_effective: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    substitutions_made: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (UniqueConstraint("season_id", "team_season_id", "person_id", name="uq_coach_season_statistics"),)


class CoachCareerStatisticsModel(Base):
    """Cross-season career rollup for a coach/staff person."""

    __tablename__ = "coach_career_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, unique=True)
    seasons_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clubs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_coached: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreaks_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreaks_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeouts_called: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeouts_effective: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    substitutions_made: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class RefereeSeasonStatisticsModel(Base):
    """Derived referee/official activity metrics scoped to one season."""

    __tablename__ = "referee_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    matches_officiated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_first_ref: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_second_ref: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_scorer: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    five_set_matches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_issued: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (UniqueConstraint("season_id", "person_id", name="uq_referee_season_statistics"),)


class RefereeCareerStatisticsModel(Base):
    """Cross-season career rollup for a referee/official."""

    __tablename__ = "referee_career_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, unique=True)
    seasons_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_officiated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_first_ref: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_second_ref: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_scorer: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    five_set_matches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sanctions_issued: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class ClubSeasonStatisticsModel(Base):
    """Seasonal club rollup across all its engaged teams."""

    __tablename__ = "club_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    club_id: Mapped[int] = mapped_column(ForeignKey("club.id", ondelete="CASCADE"), nullable=False, index=True)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_players: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_coaches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    forfeits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_for: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_against: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (UniqueConstraint("season_id", "club_id", name="uq_club_season_statistics"),)


class ClubStatisticsModel(Base):
    """Cross-season club rollup derived from match facts."""

    __tablename__ = "club_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    club_id: Mapped[int] = mapped_column(ForeignKey("club.id", ondelete="CASCADE"), nullable=False, index=True)
    seasons_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (UniqueConstraint("club_id", name="uq_club_statistics"),)


class PoolStatisticsModel(Base):
    """Derived analytical summary and benchmarks for a competition pool."""

    __tablename__ = "pool_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pool_id: Mapped[int] = mapped_column(ForeignKey("pool.id", ondelete="CASCADE"), nullable=False, unique=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fdme_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreak_matches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    forfeits_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_duration_minutes: Mapped[float | None] = mapped_column(Float)
    total_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class CompetitionStatisticsModel(Base):
    """Derived analytical summary across all pools of a competition."""

    __tablename__ = "competition_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competition.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    pools_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clubs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fdme_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tiebreak_matches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_players: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class EntitySeasonStatisticsModel(Base):
    """Derived governing entity (league/committee) metrics scoped to one season."""

    __tablename__ = "entity_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entity.id", ondelete="CASCADE"), nullable=False, index=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    competitions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pools_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clubs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fdme_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_players: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (UniqueConstraint("entity_id", "season_id", name="uq_entity_season_statistics"),)


class EntityStatisticsModel(Base):
    """Cross-season governing entity rollup."""

    __tablename__ = "entity_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entity.id", ondelete="CASCADE"), nullable=False, unique=True)
    seasons_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    competitions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pools_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clubs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    teams_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fdme_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_players: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


PlayerMatchStatsDB = PlayerMatchStatisticsModel
ClubStatsDB = ClubStatisticsModel
