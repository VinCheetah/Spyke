"""ORM models for precomputed analytics snapshots, database facet states, news digests, and player role estimates."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from spyke.domain.enums import RolePlayer
from spyke.infrastructure.database.models.base import Base, JsonValue, enum_values


class PrecomputedAnalyticsModel(Base):
    """Persisted JSON snapshot for heavy global analytical views (France overview, home showcase, filters, records)."""

    __tablename__ = "precomputed_analytics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    statistics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.2")
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class DatabaseFacetStateModel(Base):
    """Tracked execution status, freshness, and coverage metrics for each database management facet."""

    __tablename__ = "database_facet_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    facet: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="READY")
    last_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    duration_s: Mapped[float | None] = mapped_column(Float)
    items_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_covered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    coverage_pct: Mapped[float | None] = mapped_column(Float)
    version: Mapped[str | None] = mapped_column(String(32))
    details: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)


class NewsItemModel(Base):
    """Curated recent volleyball highlight extracted from the last 1–2 weeks of played matches."""

    __tablename__ = "news_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    criterion_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    entity_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    headline: Mapped[str] = mapped_column(String(280), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    highlight_value: Mapped[str] = mapped_column(String(64), nullable=False)
    route: Mapped[str] = mapped_column(String(160), nullable=False)
    match_id: Mapped[int | None] = mapped_column(ForeignKey("match.id", ondelete="SET NULL"), index=True)
    club_id: Mapped[int | None] = mapped_column(ForeignKey("club.id", ondelete="SET NULL"), index=True)
    team_season_id: Mapped[int | None] = mapped_column(ForeignKey("team_season.id", ondelete="SET NULL"), index=True)
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), index=True)
    pool_id: Mapped[int | None] = mapped_column(ForeignKey("pool.id", ondelete="SET NULL"), index=True)
    event_date: Mapped[date | None] = mapped_column(Date, index=True)
    window_start: Mapped[date | None] = mapped_column(Date)
    window_end: Mapped[date | None] = mapped_column(Date)
    score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class PlayerRoleEstimateModel(Base):
    """Cross-match / career tactical role estimation for a player via factor-graph belief propagation."""

    __tablename__ = "player_role_estimate"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, unique=True)
    primary_role: Mapped[RolePlayer] = mapped_column(
        SAEnum(RolePlayer, native_enum=False, values_callable=enum_values),
        nullable=False,
        default=RolePlayer.INDETERMINE,
        index=True,
    )
    secondary_role: Mapped[RolePlayer | None] = mapped_column(
        SAEnum(RolePlayer, native_enum=False, values_callable=enum_values),
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    role_scores: Mapped[dict[str, float]] = mapped_column(JsonValue, nullable=False, default=dict)
    roles_summary: Mapped[list[dict[str, Any]]] = mapped_column(JsonValue, nullable=False, default=list)
    team_roles: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    evidence_summary: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    matches_analyzed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimation_version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class PlayerMatchRoleModel(Base):
    """Per-match inferred tactical role for a player in one match sheet."""

    __tablename__ = "player_match_role"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    team_season_id: Mapped[int] = mapped_column(
        ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True)
    estimated_role: Mapped[RolePlayer] = mapped_column(
        SAEnum(RolePlayer, native_enum=False, values_callable=enum_values),
        nullable=False,
        default=RolePlayer.INDETERMINE,
        index=True,
    )
    secondary_role: Mapped[RolePlayer | None] = mapped_column(
        SAEnum(RolePlayer, native_enum=False, values_callable=enum_values),
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    role_scores: Mapped[dict[str, float]] = mapped_column(JsonValue, nullable=False, default=dict)
    evidence_source: Mapped[str] = mapped_column(String(64), nullable=False, default="insufficient_evidence")
    evidence_details: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("match_id", "team_season_id", "person_id", name="uq_player_match_role"),
        Index("ix_player_match_role_person_match", "person_id", "match_id"),
    )
