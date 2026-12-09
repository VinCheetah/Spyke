from dataclasses import dataclass, field
from typing import Any

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, RoleReferee, Side, TypeSanction


class Record:
    """Base class for all records representing data from the FFVB."""

    @property
    def external_id(self) -> str:
        """Return the external identifier for the record."""
        raise NotImplementedError("Subclasses must implement the external_id property.")

    def enrich(self, **kwargs: Any) -> None:
        """Enrich the record with additional attributes."""
        for key, value in kwargs.items():
            if value is None:
                continue
            if hasattr(self, key):
                if getattr(self, key) is None:
                    setattr(self, key, value)
                else:
                    raise ValueError(
                        f"Attribute '{key}' already has a value and cannot be overwritten. "
                        f"(Current value: {getattr(self, key)!r}, New value: {value!r}) of {self.external_id}"
                    )
            else:
                raise AttributeError(f"Attribute '{key}' does not exist on {self.__class__.__name__}.")


@dataclass
class RefereeRecord(Record):
    """Official identity as reported by the FFVB calendar export."""

    licence: str | None
    name: str
    entity: str | None = None
    department: str | None = None
    role: RoleReferee | None = None


@dataclass
class EntityRecord(Record):
    code_ffvb: str
    name: str
    entity_type: Echelon
    num_ffvb: str | None = None
    email: str | None = None
    website: str | None = None
    phone_numbers: list[str] | None = None
    headquarters_address: list[str] | None = None
    president: str | None = None
    parents_code: list[str] | None = None
    children_codes: list[str] | None = None
    clubs_code: list[str] | None = None

    @property
    def external_id(self) -> str:
        """Return the external identifier for the entity record."""
        return f"{self.code_ffvb} ({self.name})"


@dataclass
class ClubRecord(Record):
    code_ffvb: str
    name: str
    committee_code: str | None = None
    league_code: str | None = None
    correspondant: str | None = None
    email: str | None = None
    website: str | None = None
    phone_numbers: list[str] | None = None
    headquarters_address: list[str] | None = None
    colors: str | None = None


@dataclass
class PouleRecord(Record):
    name: str
    code: str | None = None
    division: str | None = None
    tour: str | None = None


@dataclass
class PoolHeaderRecord(Record):
    """Age category, gender, and official label extracted from a 3-char blank FDME PDF."""

    season_code: str
    entity_code: str
    pool_code: str
    competition_name: str | None = None
    category: str | None = None
    gender: str | None = None
    competition_entity: str | None = None

    @property
    def external_id(self) -> str:
        return f"{self.season_code}:{self.entity_code}:{self.pool_code}"


@dataclass
class CompetitionRecord(Record):
    name: str
    entity_code: str
    season_start: int
    pools: list[PouleRecord] = field(default_factory=list[PouleRecord])


@dataclass
class MatchRecord(Record):
    code: str
    entity: str
    season: Season
    a_team: str | None
    b_team: str | None
    a_club_code: str | None
    b_club_code: str | None
    score: tuple[str, str] | None = None
    sets: list[tuple[int, int]] | None = None
    total_points: tuple[int, int] | None = None
    date: str | None = None
    time: str | None = None
    journee: str | None = None
    venue: str | None = None
    referees: list[RefereeRecord] | None = None
    marqueurs: list[RefereeRecord] | None = None
    line_judges: list[RefereeRecord] | None = None
    supervisors: list[RefereeRecord] | None = None


@dataclass
class VenueRecord(Record):
    name: str
    address: list[str] | None = None
    city: str | None = None
    phone_number: str | None = None
    surface: str | None = None
    capacity: int | None = None
    transport: str | None = None


@dataclass
class TeamRecord(Record):
    club_code: str | None = None
    name: str | None = None
    entity_code: str | None = None
    poule_code: str | None = None
    position: int | None = None
    president: str | None = None
    colors: str | None = None
    coach: str | None = None
    assistant_coach: str | None = None
    venues: list[VenueRecord] | None = None
    correspondant: str | None = None
    correspondant_address: list[str] | None = None
    correspondant_email: str | None = None
    correspondant_phone: str | None = None
    correspondant_portable: str | None = None


@dataclass
class PlayerRecord(Record):
    """Player listed on an FFVB FDME team sheet."""

    name: str
    jersey: str | None = None
    licence: str | None = None
    is_captain: bool = False
    is_libero: bool = False

    @property
    def external_id(self) -> str:
        return self.licence or f"{self.jersey or '?'}:{self.name}"


@dataclass
class CoachRecord(Record):
    """Team staff official listed on an FFVB FDME sheet (EA, EB, EC, ME, SO, etc.)."""

    role: str
    name: str
    licence: str | None = None

    @property
    def external_id(self) -> str:
        return self.licence or f"{self.role}:{self.name}"


@dataclass
class TeamDataRecord(Record):
    """Team roster, staff, and aggregate match stats extracted from an FDME."""

    is_A_team: bool
    is_Left_team: bool
    team_name: str | None = None
    captain_jersey: str | None = None
    players: list[PlayerRecord] = field(default_factory=list[PlayerRecord])
    liberos: list[PlayerRecord] = field(default_factory=list[PlayerRecord])
    coaches: list[CoachRecord] = field(default_factory=list[CoachRecord])
    total_timeouts: int | None = None
    total_replacements: int | None = None
    sets_won: int | None = None
    total_points: int | None = None

    @property
    def external_id(self) -> str:
        return self.team_name or ("A" if self.is_A_team else "B")


@dataclass
class TimeoutRecord(Record):
    """Timeout taken during a set, with score (team_score, opponent_score)."""

    team_score: int
    opponent_score: int


@dataclass
class ReplacementRecord(Record):
    """Player substitution recorded on a set position box."""

    player_in: str | None
    player_out: str | None
    position: int
    team_score: int | None = None
    opponent_score: int | None = None
    is_closed: bool = False


@dataclass
class TeamSetDataRecord(Record):
    """Detailed per-team events and rotations for a single set."""

    is_A_team: bool = True
    formation: dict[int, str] = field(default_factory=dict[int, str])
    first_server: bool | None = None
    points: int | None = None
    won: bool | None = None
    timeouts: list[TimeoutRecord] = field(default_factory=list[TimeoutRecord])
    replacements: list[ReplacementRecord] = field(default_factory=list[ReplacementRecord])
    services: dict[int, list[int]] = field(default_factory=dict[int, list[int]])
    had_initial_x: bool = False
    final_service_position: int | None = None
    timeouts_count: int | None = None
    replacements_count: int | None = None


@dataclass
class SetRecord(Record):
    """Full data for one set (teams mapped to match left/home and right/away)."""

    number: int
    score: tuple[int, int] | None = None
    score_a: int | None = None
    score_b: int | None = None
    left_team_data: TeamSetDataRecord | None = None
    right_team_data: TeamSetDataRecord | None = None
    first_serving_side: Side | None = None
    begin_time: str | None = None
    end_time: str | None = None
    duration_minutes: int | None = None
    court_switch_score: tuple[int, int] | None = None


@dataclass
class SanctionRecord(Record):
    """Sanction recorded in the FDME sanctions table."""

    sanction_type: TypeSanction
    team: str
    set_number: int
    score: tuple[int, int] | None = None
    player_jersey: str | None = None


@dataclass
class FdmeRecord(Record):
    """Complete structured data extracted from an FFVB FDME match sheet PDF."""

    code: str | None = None
    entity: str | None = None
    season: Season | None = None
    date: str | None = None
    raw_date: str | None = None
    time: str | None = None
    venue: str | None = None
    city: str | None = None
    journee: str | None = None
    gender: str | None = None
    category: str | None = None
    competition_name: str | None = None
    competition_entity: str | None = None

    played: bool = False
    forfeit: bool = False
    winner: str | None = None
    score_final: str | None = None
    sets_a: int | None = None
    sets_b: int | None = None
    home_sets: int | None = None
    away_sets: int | None = None
    start_time: str | None = None
    end_time: str | None = None
    duration: str | None = None
    total_duration_minutes: int | None = None

    team_data: list[TeamDataRecord] = field(default_factory=list[TeamDataRecord])
    sets: list[SetRecord] = field(default_factory=list[SetRecord])
    referees: list[RefereeRecord] = field(default_factory=list[RefereeRecord])
    sanctions: list[SanctionRecord] = field(default_factory=list[SanctionRecord])
    remarks: str | None = None

    @property
    def external_id(self) -> str:
        return self.code or ""
