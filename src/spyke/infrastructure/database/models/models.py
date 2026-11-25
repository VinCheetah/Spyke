"""SQLAlchemy models for Spyke's canonical volleyball data.

The database model deliberately uses English names.  French names belong to
the FFVB import boundary and should not leak into the persistence layer.
"""

from datetime import UTC, date, datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from spyke.domain.enums import Category, Division, Echelon, Gender, MatchStatus, Side
from spyke.infrastructure.database.models.base import Base, JsonValue


class SeasonModel(Base):
    __tablename__ = "season"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    start_year: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)

    competitions: Mapped[list["CompetitionModel"]] = relationship(back_populates="season")
    teams: Mapped[list["TeamSeasonModel"]] = relationship(back_populates="season")
    matches: Mapped[list["MatchModel"]] = relationship(back_populates="season")

    __table_args__ = (UniqueConstraint("start_year", name="uq_season_year"),)


class EntityFfvbDB(Base):
    """Entité organisatrice FFVB (ligue, comité, nationale)."""

    __tablename__ = "entites_ffvb"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, index=True)  # "ABCCS", "LIRA"
    name: Mapped[str] = mapped_column(String(200))
    code_number: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # "13", "09", "075"
    category: Mapped[Optional[Category]] = mapped_column(SAEnum(Category), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    website: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    address: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    president: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    related_entities_list: Mapped[list[str]] = mapped_column(JsonValue, nullable=True)  # List of related entity codes


class LeagueModel(Base):
    __tablename__ = "league"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    code_ffvb: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    echelon: Mapped[Echelon] = mapped_column(SAEnum(Echelon, native_enum=False), nullable=False)

    clubs: Mapped[list["ClubModel"]] = relationship(back_populates="league")
    competitions: Mapped[list["CompetitionModel"]] = relationship(back_populates="organizer")


# An FFVB entity is a league, committee, or national body.  Keep the semantic
# alias used by the import layer while exposing one canonical table.
EntityModel = LeagueModel


class AddressModel(Base):
    """A reusable postal and geographic address."""

    __tablename__ = "address"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    details: Mapped[str | None] = mapped_column(Text)
    street: Mapped[str | None] = mapped_column(String(255))
    postal_code: Mapped[str | None] = mapped_column(String(16))
    city: Mapped[str | None] = mapped_column(String(255))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    venues: Mapped[list["VenueModel"]] = relationship(back_populates="address")
    clubs: Mapped[list["ClubModel"]] = relationship(back_populates="address")


class ClubModel(Base):
    __tablename__ = "club"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    code_ffvb: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    city: Mapped[str | None] = mapped_column(String(255))
    department: Mapped[str | None] = mapped_column(String(16))
    league_id: Mapped[int | None] = mapped_column(ForeignKey("league.id"))
    address_id: Mapped[int | None] = mapped_column(ForeignKey("address.id"))
    headquarters_address: Mapped[str | None] = mapped_column(String(500))
    email: Mapped[str | None] = mapped_column(String(320))
    website: Mapped[str | None] = mapped_column(String(500))
    phone_number: Mapped[str | None] = mapped_column(String(32))
    colors: Mapped[list[str]] = mapped_column(JsonValue, nullable=False, default=list)

    league: Mapped[LeagueModel | None] = relationship(back_populates="clubs")
    address: Mapped[AddressModel | None] = relationship(back_populates="clubs")
    teams: Mapped[list["TeamModel"]] = relationship(back_populates="club")
    team_seasons: Mapped[list["TeamSeasonModel"]] = relationship(back_populates="club")

    @property
    def entity_id(self) -> int | None:
        return self.league_id

    @entity_id.setter
    def entity_id(self, value: int | None) -> None:
        self.league_id = value


class VenueModel(Base):
    __tablename__ = "venue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    address_id: Mapped[int | None] = mapped_column(ForeignKey("address.id"))
    address_text: Mapped[str | None] = mapped_column(String(500))
    postal_code: Mapped[str | None] = mapped_column(String(16))
    city: Mapped[str | None] = mapped_column(String(255))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    address: Mapped[AddressModel | None] = relationship(back_populates="venues")
    matches: Mapped[list["MatchModel"]] = relationship(back_populates="venue")

    @property
    def coordinate(self) -> dict[str, float] | None:
        if self.latitude is None or self.longitude is None:
            return None
        return {"latitude": self.latitude, "longitude": self.longitude}

    @coordinate.setter
    def coordinate(self, value: dict[str, float] | None) -> None:
        self.latitude = value.get("latitude") if value else None
        self.longitude = value.get("longitude") if value else None


class CompetitionModel(Base):
    __tablename__ = "competition"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id"), nullable=False)
    organizer_id: Mapped[int] = mapped_column(ForeignKey("league.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    code_competition: Mapped[str] = mapped_column(String(64), nullable=False)
    gender: Mapped[Gender] = mapped_column(SAEnum(Gender, native_enum=False), nullable=False)
    category: Mapped[Category] = mapped_column(SAEnum(Category, native_enum=False), nullable=False)
    echelon: Mapped[Echelon] = mapped_column(SAEnum(Echelon, native_enum=False), nullable=False)
    division: Mapped[Division] = mapped_column(SAEnum(Division, native_enum=False), nullable=False)

    season: Mapped[SeasonModel] = relationship(back_populates="competitions")
    organizer: Mapped[LeagueModel] = relationship(back_populates="competitions")
    teams: Mapped[list["TeamSeasonModel"]] = relationship(back_populates="competition")
    matches: Mapped[list["MatchModel"]] = relationship(back_populates="competition")

    __table_args__ = (UniqueConstraint("season_id", "code_competition", name="uq_competition_season_code"),)


class TeamModel(Base):
    __tablename__ = "team"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    club_id: Mapped[int | None] = mapped_column(ForeignKey("club.id"))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    club_code: Mapped[int | None] = mapped_column(BigInteger)
    coach: Mapped[str | None] = mapped_column(String(255))
    assistant_coach: Mapped[str | None] = mapped_column(String(255))
    venues: Mapped[list[dict[str, Any]]] = mapped_column(JsonValue, nullable=False, default=list)

    club: Mapped[ClubModel | None] = relationship(back_populates="teams")
    seasons: Mapped[list["TeamSeasonModel"]] = relationship(back_populates="team")

    __table_args__ = (UniqueConstraint("club_id", "name", name="uq_team_club_name"),)


class TeamSeasonModel(Base):
    __tablename__ = "team_season"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id"), nullable=False)
    competition_id: Mapped[int] = mapped_column(ForeignKey("competition.id"), nullable=False)
    club_id: Mapped[int] = mapped_column(ForeignKey("club.id"), nullable=False)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("team.id"))
    name: Mapped[str] = mapped_column(String(255), nullable=False)

    season: Mapped[SeasonModel] = relationship(back_populates="teams")
    competition: Mapped[CompetitionModel] = relationship(back_populates="teams")
    club: Mapped[ClubModel] = relationship(back_populates="team_seasons")
    team: Mapped[TeamModel | None] = relationship(back_populates="seasons")
    home_matches: Mapped[list["MatchModel"]] = relationship(
        back_populates="home_team", foreign_keys="MatchModel.home_team_id"
    )
    away_matches: Mapped[list["MatchModel"]] = relationship(
        back_populates="away_team", foreign_keys="MatchModel.away_team_id"
    )

    __table_args__ = (UniqueConstraint("season_id", "competition_id", "name", name="uq_team_season_name"),)


class MatchModel(Base):
    __tablename__ = "match"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id"), nullable=False)
    competition_id: Mapped[int] = mapped_column(ForeignKey("competition.id"), nullable=False)
    venue_id: Mapped[int | None] = mapped_column(ForeignKey("venue.id"))
    home_team_id: Mapped[int] = mapped_column(ForeignKey("team_season.id"), nullable=False)
    away_team_id: Mapped[int] = mapped_column(ForeignKey("team_season.id"), nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[MatchStatus] = mapped_column(
        SAEnum(MatchStatus, native_enum=False), nullable=False, default=MatchStatus.UNKNOWN
    )
    home_sets: Mapped[int | None] = mapped_column(Integer)
    away_sets: Mapped[int | None] = mapped_column(Integer)
    remarks: Mapped[str | None] = mapped_column(String(2000))

    season: Mapped[SeasonModel] = relationship(back_populates="matches")
    competition: Mapped[CompetitionModel] = relationship(back_populates="matches")
    venue: Mapped[VenueModel | None] = relationship(back_populates="matches")
    home_team: Mapped[TeamSeasonModel] = relationship(back_populates="home_matches", foreign_keys=[home_team_id])
    away_team: Mapped[TeamSeasonModel] = relationship(back_populates="away_matches", foreign_keys=[away_team_id])
    sets: Mapped[list["MatchSetModel"]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="MatchSetModel.number"
    )


class MatchSetModel(Base):
    __tablename__ = "match_set"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    home_score: Mapped[int] = mapped_column(Integer, nullable=False)
    away_score: Mapped[int] = mapped_column(Integer, nullable=False)
    serving_side: Mapped[Side | None] = mapped_column(SAEnum(Side, native_enum=False))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    match: Mapped[MatchModel] = relationship(back_populates="sets")
    __table_args__ = (UniqueConstraint("match_id", "number", name="uq_match_set_number"),)


class ExternalIdentifierModel(Base):
    __tablename__ = "external_identifier"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (
        UniqueConstraint("source_system", "entity_type", "external_id", name="uq_external_identifier_reference"),
    )


class EntityResolutionModel(Base):
    __tablename__ = "entity_resolution"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255))
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    canonical_entity_id: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255))


class SourceDocumentModel(Base):
    __tablename__ = "source_document"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(128))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ImportRunModel(Base):
    __tablename__ = "import_run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False)
    import_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ImportStepModel(Base):
    __tablename__ = "import_step"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_run_id: Mapped[int] = mapped_column(ForeignKey("import_run.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ImportErrorModel(Base):
    __tablename__ = "import_error"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_run_id: Mapped[int] = mapped_column(ForeignKey("import_run.id", ondelete="CASCADE"))
    source_document_id: Mapped[int | None] = mapped_column(ForeignKey("source_document.id"))
    entity_type: Mapped[str | None] = mapped_column(String(64))
    external_id: Mapped[str | None] = mapped_column(String(255))
    message: Mapped[str] = mapped_column(Text, nullable=False)


class PlayerMatchStatisticsModel(Base):
    """Atomic player metrics for one match; no season/career duplication."""

    __tablename__ = "player_match_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("match.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("team_season.id"), nullable=False)
    player_external_id: Mapped[str | None] = mapped_column(String(64))
    sets_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    serves: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_points_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    aces: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)

    __table_args__ = (UniqueConstraint("match_id", "team_id", "player_external_id", name="uq_player_match_statistics"),)


class PlayerSeasonStatisticsModel(Base):
    """Derived player metrics scoped to a season and team."""

    __tablename__ = "player_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False)
    player_external_id: Mapped[str] = mapped_column(String(64), nullable=False)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)

    __table_args__ = (
        UniqueConstraint("season_id", "team_id", "player_external_id", name="uq_player_season_statistics"),
    )


class TeamSeasonStatisticsModel(Base):
    """Derived team metrics for a competition season."""

    __tablename__ = "team_season_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("season.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("team_season.id", ondelete="CASCADE"), nullable=False)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_won: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sets_lost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_for: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_against: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)

    __table_args__ = (UniqueConstraint("season_id", "team_id", name="uq_team_season_statistics"),)


class ClubStatisticsModel(Base):
    """Cross-season club rollup, kept separate from season facts."""

    __tablename__ = "club_statistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    club_id: Mapped[int] = mapped_column(ForeignKey("club.id", ondelete="CASCADE"), nullable=False)
    seasons_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JsonValue, nullable=False, default=dict)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (UniqueConstraint("club_id", name="uq_club_statistics"),)


# Compatibility aliases for callers still using the explicit database suffix.
PlayerMatchStatsDB = PlayerMatchStatisticsModel
ClubStatsDB = ClubStatisticsModel
