"""Core organizational, geographical, and facility ORM models."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from spyke.domain.enums import AddressCategory, Echelon
from spyke.infrastructure.database.models.base import Base, JsonValue, enum_values

if TYPE_CHECKING:
    from spyke.infrastructure.database.models.competition import (
        CompetitionModel,
        PoolModel,
        TeamModel,
        TeamSeasonModel,
    )
    from spyke.infrastructure.database.models.match import MatchModel


class SeasonModel(Base):
    """Sports season (September 1st to August 31st)."""

    __tablename__ = "season"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    start_year: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    code: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    competitions: Mapped[list[CompetitionModel]] = relationship(back_populates="season")
    pools: Mapped[list[PoolModel]] = relationship(back_populates="season")
    team_seasons: Mapped[list[TeamSeasonModel]] = relationship(back_populates="season")
    matches: Mapped[list[MatchModel]] = relationship(back_populates="season")


class AddressModel(Base):
    """Normalized French postal and geographic address."""

    __tablename__ = "address"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    raw_address: Mapped[str | None] = mapped_column(Text)
    street: Mapped[str | None] = mapped_column(String(255))
    complement: Mapped[str | None] = mapped_column(String(255))
    po_box: Mapped[str | None] = mapped_column(String(64))
    cedex: Mapped[str | None] = mapped_column(String(64))
    postal_code: Mapped[str | None] = mapped_column(String(16), index=True)
    city: Mapped[str | None] = mapped_column(String(255), index=True)
    department: Mapped[str | None] = mapped_column(String(8), index=True)
    insee_code: Mapped[str | None] = mapped_column(String(16), index=True)
    category: Mapped[AddressCategory | None] = mapped_column(
        SAEnum(AddressCategory, native_enum=False, values_callable=enum_values),
    )
    normalized_key: Mapped[str | None] = mapped_column(String(512), index=True)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    geocoded_label: Mapped[str | None] = mapped_column(String(512))
    geocoder: Mapped[str | None] = mapped_column(String(32))
    geocoder_score: Mapped[float | None] = mapped_column(Float)
    geocoder_precision: Mapped[str | None] = mapped_column(String(32))
    geocoded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    entities: Mapped[list[EntityModel]] = relationship(back_populates="address")
    clubs: Mapped[list[ClubModel]] = relationship(back_populates="address")
    venues: Mapped[list[VenueModel]] = relationship(back_populates="address")


class EntityModel(Base):
    """FFVB governing body (national commission, regional league, departmental committee)."""

    __tablename__ = "entity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_ffvb: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    num_ffvb: Mapped[str | None] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    echelon: Mapped[Echelon] = mapped_column(
        SAEnum(Echelon, native_enum=False, values_callable=enum_values),
        nullable=False,
    )
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("entity.id", ondelete="SET NULL"), index=True)
    address_id: Mapped[int | None] = mapped_column(ForeignKey("address.id", ondelete="SET NULL"))
    email: Mapped[str | None] = mapped_column(String(320))
    website: Mapped[str | None] = mapped_column(String(500))
    phone: Mapped[str | None] = mapped_column(String(64))
    phones: Mapped[list[str]] = mapped_column(JsonValue, nullable=False, default=list)
    president: Mapped[str | None] = mapped_column(String(255))

    parent: Mapped[EntityModel | None] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list[EntityModel]] = relationship(back_populates="parent")
    address: Mapped[AddressModel | None] = relationship(back_populates="entities")
    league_clubs: Mapped[list[ClubModel]] = relationship(back_populates="league", foreign_keys="ClubModel.league_id")
    committee_clubs: Mapped[list[ClubModel]] = relationship(
        back_populates="committee", foreign_keys="ClubModel.committee_id"
    )
    competitions: Mapped[list[CompetitionModel]] = relationship(back_populates="organizer")
    pools: Mapped[list[PoolModel]] = relationship(back_populates="organizer")
    matches: Mapped[list[MatchModel]] = relationship(back_populates="organizer")


# Compatibility alias
LeagueModel = EntityModel


class ClubModel(Base):
    """Affiliated FFVB volleyball club."""

    __tablename__ = "club"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_ffvb: Mapped[str] = mapped_column(String(16), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    league_id: Mapped[int | None] = mapped_column(ForeignKey("entity.id", ondelete="SET NULL"), index=True)
    committee_id: Mapped[int | None] = mapped_column(ForeignKey("entity.id", ondelete="SET NULL"), index=True)
    address_id: Mapped[int | None] = mapped_column(ForeignKey("address.id", ondelete="SET NULL"))
    city: Mapped[str | None] = mapped_column(String(255))
    department: Mapped[str | None] = mapped_column(String(16), index=True)
    email: Mapped[str | None] = mapped_column(String(320))
    website: Mapped[str | None] = mapped_column(String(500))
    phone: Mapped[str | None] = mapped_column(String(64))
    phones: Mapped[list[str]] = mapped_column(JsonValue, nullable=False, default=list)
    correspondent: Mapped[str | None] = mapped_column(String(255))
    president: Mapped[str | None] = mapped_column(String(255))
    colors: Mapped[list[str]] = mapped_column(JsonValue, nullable=False, default=list)
    logo_path: Mapped[str | None] = mapped_column(String(500))
    logo_url: Mapped[str | None] = mapped_column(String(1000))
    logo_source: Mapped[str | None] = mapped_column(String(32), index=True)
    logo_status: Mapped[str | None] = mapped_column(String(32), index=True)
    logo_confidence: Mapped[float | None] = mapped_column(Float)
    logo_match_reason: Mapped[str | None] = mapped_column(String(255))
    logo_external_id: Mapped[str | None] = mapped_column(String(128))
    logo_external_name: Mapped[str | None] = mapped_column(String(255))
    logo_width: Mapped[int | None] = mapped_column(Integer)
    logo_height: Mapped[int | None] = mapped_column(Integer)
    logo_mime: Mapped[str | None] = mapped_column(String(64))
    logo_candidates: Mapped[list[dict[str, Any]]] = mapped_column(JsonValue, nullable=False, default=list)
    logo_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    league: Mapped[EntityModel | None] = relationship(back_populates="league_clubs", foreign_keys=[league_id])
    committee: Mapped[EntityModel | None] = relationship(back_populates="committee_clubs", foreign_keys=[committee_id])
    address: Mapped[AddressModel | None] = relationship(back_populates="clubs")
    teams: Mapped[list[TeamModel]] = relationship(back_populates="club")
    team_seasons: Mapped[list[TeamSeasonModel]] = relationship(back_populates="club")

    @property
    def entity_id(self) -> int | None:
        return self.league_id

    @entity_id.setter
    def entity_id(self, value: int | None) -> None:
        self.league_id = value


class VenueModel(Base):
    """Volleyball gymnasium / sports hall."""

    __tablename__ = "venue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    address_id: Mapped[int | None] = mapped_column(ForeignKey("address.id", ondelete="SET NULL"))
    city: Mapped[str | None] = mapped_column(String(255))
    normalized_city: Mapped[str] = mapped_column(String(255), nullable=False, default="", index=True)
    postal_code: Mapped[str | None] = mapped_column(String(16))
    phone: Mapped[str | None] = mapped_column(String(64))
    surface: Mapped[str | None] = mapped_column(String(128))
    capacity: Mapped[int | None] = mapped_column(Integer)
    transport: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    geocoder_precision: Mapped[str | None] = mapped_column(String(32))

    address: Mapped[AddressModel | None] = relationship(back_populates="venues")
    matches: Mapped[list[MatchModel]] = relationship(back_populates="venue")

    __table_args__ = (
        UniqueConstraint("normalized_name", "normalized_city", name="uq_venue_norm_name_city"),
        Index("ix_venue_postal_code", "postal_code"),
    )
