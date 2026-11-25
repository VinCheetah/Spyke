from dataclasses import dataclass, field
from typing import Any

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Category, Echelon, Gender, RoleReferee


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
                        f"Attribute '{key}' already has a value and cannot be overwritten. (Current value: {getattr(self, key)!r}, New value: {value!r}) of {self.external_id}"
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
    date: str | None = None
    time: str | None = None
    journee: str | None = None
    venue: str | None = None
    referees: list[RefereeRecord] | None = None
    marqueurs: list[RefereeRecord] | None = None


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
    coach: str | None = None
    assistant_coach: str | None = None
    venues: list[VenueRecord] | None = None
    correspondant: str | None = None
    correspondant_address: list[str] | None = None
    correspondant_email: str | None = None
    correspondant_phone: str | None = None
    correspondant_portable: str | None = None



class TeamDataRecord(Record):
    is_A_team: bool
    is_Left_team: bool
    team_name: str | None = None
    players: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    liberos: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    coaches: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    
class TeamSetDataRecord(Record):
    formation: str | None = None
    first_server: bool | None = None
    timeouts: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])
    replacements: list[tuple[int, str, str]] = field(default_factory=list[tuple[int, str, str]])
    services: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])
        
class SetRecord(Record):
    number: int
    score: str | None = None
    left_team_data: TeamSetDataRecord | None = None
    right_team_data: TeamSetDataRecord | None = None
    begin_time: str | None = None
    end_time: str | None = None
    

@dataclass
class FdmeRecord(Record):
    code: str | None = None
    entity: str | None = None
    season: Season | None = None
    date: str | None = None
    time: str | None = None
    venue: str | None = None
    city: str | None = None
    journee: str | None = None
    gender: str | None = None
    category: str | None = None
    competition_name: str | None = None
    competition_entity: str | None = None
    
    team_data: list[TeamDataRecord] = field(default_factory=list["TeamDataRecord"])
    
    sets: list[SetRecord] = field(default_factory=list[SetRecord])
