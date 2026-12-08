"""Competition, pool, and team ORM models."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Enum as SAEnum
from sqlalchemy import ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from spyke.domain.enums import Category, Division, Echelon, Gender, PlayFormat, PlayVariant
from spyke.infrastructure.database.models.base import Base, enum_values

if TYPE_CHECKING:
    from spyke.infrastructure.database.models.core import ClubModel, EntityModel, SeasonModel, VenueModel
    from spyke.infrastructure.database.models.match import MatchModel


class CompetitionModel(Base):
    """Top-level FFVB competition group for a given season and organizer."""

    __tablename__ = "competition"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    organizer_id: Mapped[int] = mapped_column(ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    echelon: Mapped[Echelon] = mapped_column(
        SAEnum(Echelon, native_enum=False, values_callable=enum_values),
        nullable=False,
    )

    season: Mapped[SeasonModel] = relationship(back_populates="competitions")
    organizer: Mapped[EntityModel] = relationship(back_populates="competitions")
    pools: Mapped[list[PoolModel]] = relationship(back_populates="competition", cascade="all, delete-orphan")
    team_seasons: Mapped[list[TeamSeasonModel]] = relationship(back_populates="competition")
    matches: Mapped[list[MatchModel]] = relationship(back_populates="competition")

    __table_args__ = (
        UniqueConstraint("season_id", "organizer_id", "normalized_name", name="uq_competition_season_org_name"),
    )


class PoolModel(Base):
    """Specific FFVB pool/division inside a competition (e.g., SMA, BM1, BFA, LCi)."""

    __tablename__ = "pool"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competition.id", ondelete="CASCADE"), nullable=False, index=True
    )
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    organizer_id: Mapped[int] = mapped_column(ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    division_code: Mapped[str | None] = mapped_column(String(32))
    tour: Mapped[str | None] = mapped_column(String(16))
    gender: Mapped[Gender] = mapped_column(
        SAEnum(Gender, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    category: Mapped[Category] = mapped_column(
        SAEnum(Category, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    echelon: Mapped[Echelon] = mapped_column(
        SAEnum(Echelon, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    division: Mapped[Division] = mapped_column(
        SAEnum(Division, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    play_format: Mapped[PlayFormat] = mapped_column(
        SAEnum(PlayFormat, native_enum=False, values_callable=enum_values),
        nullable=False,
        default=PlayFormat.SIX_VS_SIX,
    )
    play_variant: Mapped[PlayVariant] = mapped_column(
        SAEnum(PlayVariant, native_enum=False, values_callable=enum_values),
        nullable=False,
        default=PlayVariant.STANDARD,
    )
    sets_to_win: Mapped[int | None] = mapped_column(Integer, nullable=True)
    points_per_set: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tiebreak_points: Mapped[int | None] = mapped_column(Integer, nullable=True)

    competition: Mapped[CompetitionModel] = relationship(back_populates="pools")
    season: Mapped[SeasonModel] = relationship(back_populates="pools")
    organizer: Mapped[EntityModel] = relationship(back_populates="pools")
    team_seasons: Mapped[list[TeamSeasonModel]] = relationship(back_populates="pool", cascade="all, delete-orphan")
    matches: Mapped[list[MatchModel]] = relationship(back_populates="pool")

    __table_args__ = (
        UniqueConstraint("season_id", "organizer_id", "code", name="uq_pool_season_org_code"),
        Index("ix_pool_category_gender", "category", "gender"),
        Index("ix_pool_division", "division"),
    )


class TeamModel(Base):
    """Canonical club team identity across pools and seasons."""

    __tablename__ = "team"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    club_id: Mapped[int | None] = mapped_column(ForeignKey("club.id", ondelete="SET NULL"), index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)

    club: Mapped[ClubModel | None] = relationship(back_populates="teams")
    seasons: Mapped[list[TeamSeasonModel]] = relationship(back_populates="team")

    __table_args__ = (UniqueConstraint("club_id", "normalized_name", name="uq_team_club_norm_name"),)


class TeamSeasonModel(Base):
    """A team's participation in one pool/competition for a season."""

    __tablename__ = "team_season"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False, index=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competition.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pool_id: Mapped[int] = mapped_column(ForeignKey("pool.id", ondelete="CASCADE"), nullable=False, index=True)
    club_id: Mapped[int | None] = mapped_column(ForeignKey("club.id", ondelete="SET NULL"), index=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("team.id", ondelete="SET NULL"), index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    coach_name: Mapped[str | None] = mapped_column(String(255))
    assistant_coach_name: Mapped[str | None] = mapped_column(String(255))
    correspondent_name: Mapped[str | None] = mapped_column(String(255))
    correspondent_email: Mapped[str | None] = mapped_column(String(320))
    correspondent_phone: Mapped[str | None] = mapped_column(String(64))
    home_venue_id: Mapped[int | None] = mapped_column(ForeignKey("venue.id", ondelete="SET NULL"))
    secondary_venue_id: Mapped[int | None] = mapped_column(ForeignKey("venue.id", ondelete="SET NULL"))

    season: Mapped[SeasonModel] = relationship(back_populates="team_seasons")
    competition: Mapped[CompetitionModel] = relationship(back_populates="team_seasons")
    pool: Mapped[PoolModel] = relationship(back_populates="team_seasons")
    club: Mapped[ClubModel | None] = relationship(back_populates="team_seasons")
    team: Mapped[TeamModel | None] = relationship(back_populates="seasons")
    home_venue: Mapped[VenueModel | None] = relationship(foreign_keys=[home_venue_id])
    secondary_venue: Mapped[VenueModel | None] = relationship(foreign_keys=[secondary_venue_id])
    home_matches: Mapped[list[MatchModel]] = relationship(
        back_populates="home_team", foreign_keys="MatchModel.home_team_id"
    )
    away_matches: Mapped[list[MatchModel]] = relationship(
        back_populates="away_team", foreign_keys="MatchModel.away_team_id"
    )

    __table_args__ = (
        UniqueConstraint("pool_id", "normalized_name", name="uq_team_season_pool_norm_name"),
        Index("ix_team_season_club_season", "club_id", "season_id"),
    )
