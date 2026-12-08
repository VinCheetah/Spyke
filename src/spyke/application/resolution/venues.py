"""Multi-source venue normalization, deduplication, and hierarchical match resolution."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from spyke.application.cleaning.locations import (
    ParsedAddress,
    city_core_key,
    is_placeholder_venue_name,
    normalize_city_key,
    normalize_city_name,
    normalize_venue_key,
    parse_french_address,
    venue_core_key,
)
from spyke.application.cleaning.normalizers import clean_phones, clean_text

_GENERIC_CORE_NAMES: frozenset[str] = frozenset(
    {
        "GYMNASE",
        "GYMNASE MUNICIPAL",
        "GYMNASE INTERCOMMUNAL",
        "GYMNASE DU LYCEE",
        "GYMNASE DU COLLEGE",
        "COMPLEXE SPORTIF",
        "C SPORTIF",
        "CENTRE SPORTIF",
        "HALLE DES SPORTS",
        "HALLE DE SPORTS",
        "HALLE",
        "SALLE DES SPORTS",
        "SALLE OMNISPORT",
        "SALLE OMNISPORTS",
        "SALLE POLYVALENTE",
        "SALLE",
        "COSEC",
        "PALAIS DES SPORTS",
        "MAISON DES SPORTS",
        "STADE",
        "MUNICIPAL",
    }
)


def is_distinctive_core_name(core_name: str) -> bool:
    """Return True if ``core_name`` is specific enough to identify a facility within a city/club."""
    return bool(core_name) and len(core_name) >= 4 and core_name not in _GENERIC_CORE_NAMES


def _prefix_match(a: str, b: str, min_len: int = 25) -> bool:
    if len(a) < min_len or len(b) < min_len:
        return False
    return a.startswith(b) or b.startswith(a)


def _core_truncation_match(a_full: str, a_core: str, b_full: str, b_core: str) -> bool:
    """Match a 30-char FFVB-truncated venue name against a differently prefixed variant in the same city/club."""
    if not (is_distinctive_core_name(a_core) and is_distinctive_core_name(b_core)):
        return False
    if a_core == b_core:
        return True
    if max(len(a_full), len(b_full)) < 28:
        return False
    return min(len(a_core), len(b_core)) >= 8 and (a_core.startswith(b_core) or b_core.startswith(a_core))


@dataclass(slots=True)
class VenueDraft:
    """Canonical in-memory venue merged across Adressier and FDME sources."""

    name: str
    norm_name: str
    core_name: str
    city: str | None
    norm_city: str
    postal_code: str | None
    phone: str | None
    surface: str | None
    capacity: int | None
    transport: str | None
    parsed_address: ParsedAddress | None

    def merge_from(self, other: VenueDraft) -> None:
        """Enrich this draft with missing fields and prefer the richer/longer canonical name."""
        if len(other.name) > len(self.name) and "(" not in other.name:
            self.name = other.name
        if self.parsed_address is None or (
            other.parsed_address is not None
            and self.parsed_address.street is None
            and other.parsed_address.street is not None
        ):
            self.parsed_address = other.parsed_address
        if self.postal_code is None and other.postal_code is not None:
            self.postal_code = other.postal_code
        if self.phone is None and other.phone is not None:
            self.phone = other.phone
        if self.surface is None and other.surface is not None:
            self.surface = other.surface
        if self.capacity is None and other.capacity is not None:
            self.capacity = other.capacity
        if self.transport is None and other.transport is not None:
            self.transport = other.transport


@dataclass(slots=True)
class VenueCatalog:
    """Deduplicates multi-source venues and resolves venue references for teams and matches."""

    drafts: dict[tuple[str, str], VenueDraft] = field(default_factory=lambda: dict[tuple[str, str], VenueDraft]())
    aliases: dict[tuple[str, str], tuple[str, str]] = field(
        default_factory=lambda: dict[tuple[str, str], tuple[str, str]]()
    )
    _by_city: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: defaultdict(list))

    def add_observation(
        self,
        raw_name: str | None,
        *,
        raw_lines: Sequence[str] | None = None,
        raw_city: str | None = None,
        department_hint: str | None = None,
        raw_phone: str | None = None,
        raw_surface: str | None = None,
        capacity: int | None = None,
        raw_transport: str | None = None,
        require_city: bool = True,
    ) -> tuple[str, str] | None:
        """Normalize and merge a venue observation into the catalog, returning its canonical key."""
        if is_placeholder_venue_name(raw_name):
            return None
        name = clean_text(raw_name)
        if not name:
            return None
        norm_name = normalize_venue_key(name)
        if not norm_name:
            return None

        parsed_addr = parse_french_address(raw_lines, city_line=raw_city, department_hint=department_hint)
        city = parsed_addr.city if parsed_addr and parsed_addr.city else normalize_city_name(raw_city)
        norm_city = normalize_city_key(city)
        if require_city and not norm_city:
            return None

        phones = clean_phones([raw_phone]) if raw_phone else []
        phone = phones[0] if phones else None
        candidate = VenueDraft(
            name=name,
            norm_name=norm_name,
            core_name=venue_core_key(name),
            city=city,
            norm_city=norm_city,
            postal_code=parsed_addr.postal_code if parsed_addr else None,
            phone=phone,
            surface=clean_text(raw_surface),
            capacity=capacity,
            transport=clean_text(raw_transport),
            parsed_address=parsed_addr,
        )

        key = (norm_name, norm_city)
        if key in self.aliases:
            key = self.aliases[key]
        if key in self.drafts:
            self.drafts[key].merge_from(candidate)
            return key

        # Check intra-city deduplication (core name / 30-char truncation)
        if norm_city:
            for existing_key in self._by_city.get(norm_city, ()):
                ex = self.drafts[existing_key]
                if _core_truncation_match(norm_name, candidate.core_name, ex.norm_name, ex.core_name) or _prefix_match(
                    norm_name, ex.norm_name
                ):
                    ex.merge_from(candidate)
                    self.aliases[key] = existing_key
                    return existing_key

        # Check same postal_code or compatible city_core_key (commune fusions, VILLEFRANCHE/SAONE)
        cand_city_core = city_core_key(city)
        cand_street = (
            normalize_venue_key(candidate.parsed_address.street)
            if candidate.parsed_address and candidate.parsed_address.street
            else None
        )
        for existing_key, ex in self.drafts.items():
            if ex.norm_name != norm_name:
                continue
            same_cp = bool(candidate.postal_code and ex.postal_code and candidate.postal_code == ex.postal_code)
            conflicting_cp = bool(candidate.postal_code and ex.postal_code and candidate.postal_code != ex.postal_code)
            if conflicting_cp:
                continue
            same_street = bool(
                cand_street
                and ex.parsed_address is not None
                and ex.parsed_address.street is not None
                and normalize_venue_key(ex.parsed_address.street) == cand_street
            )
            same_city_core = bool(cand_city_core and ex.norm_city and city_core_key(ex.city) == cand_city_core)
            if (same_cp and same_street) or same_city_core:
                ex.merge_from(candidate)
                self.aliases[key] = existing_key
                return existing_key

        self.drafts[key] = candidate
        if norm_city:
            self._by_city[norm_city].append(key)
        return key


@dataclass(frozen=True, slots=True)
class IndexedVenue:
    """Lightweight index entry for a persisted ``VenueModel``."""

    id: int
    norm_name: str
    core_name: str
    norm_city: str
    city_core: str
    is_city_qualified: bool


class VenueResolver:
    """Hierarchical venue resolver supporting multi-source formats and team/pool context."""

    def __init__(
        self,
        venues: Iterable[tuple[int, str, str | None]],
        *,
        aliases: dict[tuple[str, str], tuple[str, str]] | None = None,
    ) -> None:
        self._by_key: dict[tuple[str, str], int] = {}
        self._aliases = dict(aliases or {})
        self._venues: dict[int, IndexedVenue] = {}
        self._qualified_by_norm_name: dict[str, list[int]] = defaultdict(list)
        self._qualified_by_core_name: dict[str, list[int]] = defaultdict(list)
        self._qualified_by_city: dict[str, list[int]] = defaultdict(list)
        self._qualified_by_city_core: dict[str, list[int]] = defaultdict(list)

        self._team_venues: dict[int, set[int]] = defaultdict(set)
        self._club_venues: dict[int, set[int]] = defaultdict(set)
        self._pool_venues: dict[int, set[int]] = defaultdict(set)

        for vid, raw_name, raw_city in venues:
            self.register_persisted_venue(vid, raw_name, raw_city)

    def register_persisted_venue(self, vid: int, raw_name: str, raw_city: str | None) -> None:
        """Index one persisted ``VenueModel`` row."""
        nv = normalize_venue_key(raw_name)
        nc = normalize_city_key(raw_city)
        cv = venue_core_key(raw_name)
        cc = city_core_key(raw_city)
        entry = IndexedVenue(
            id=vid,
            norm_name=nv,
            core_name=cv,
            norm_city=nc,
            city_core=cc,
            is_city_qualified=bool(nc),
        )
        self._venues[vid] = entry
        self._by_key[(nv, nc)] = vid
        if nc:
            self._qualified_by_norm_name[nv].append(vid)
            self._qualified_by_city[nc].append(vid)
            if cc:
                self._qualified_by_city_core[cc].append(vid)
            if is_distinctive_core_name(cv):
                self._qualified_by_core_name[cv].append(vid)

    def register_team_venue(
        self,
        *,
        venue_id: int | None,
        team_season_id: int | None = None,
        club_id: int | None = None,
        pool_id: int | None = None,
    ) -> None:
        """Record a known venue association for a team, its club, and its pool."""
        if venue_id is None:
            return
        if team_season_id is not None:
            self._team_venues[team_season_id].add(venue_id)
        if club_id is not None:
            self._club_venues[club_id].add(venue_id)
        if pool_id is not None:
            self._pool_venues[pool_id].add(venue_id)

    def register_pool_club(self, *, pool_id: int, club_id: int | None) -> None:
        """Propagate all known club venues into ``pool_id`` for plateau/tournament disambiguation."""
        if club_id is None:
            return
        for vid in self._club_venues.get(club_id, ()):
            self._pool_venues[pool_id].add(vid)

    def _match_within_candidates(self, nv: str, cv: str, candidate_ids: set[int]) -> int | None:
        if not candidate_ids:
            return None
        exact = [vid for vid in candidate_ids if self._venues[vid].norm_name == nv]
        if len(exact) == 1:
            return exact[0]
        if is_distinctive_core_name(cv):
            core_hits = [
                vid
                for vid in candidate_ids
                if _core_truncation_match(nv, cv, self._venues[vid].norm_name, self._venues[vid].core_name)
            ]
            if len(core_hits) == 1:
                return core_hits[0]
        prefix_hits = [vid for vid in candidate_ids if _prefix_match(nv, self._venues[vid].norm_name)]
        if len(prefix_hits) == 1:
            return prefix_hits[0]
        return None

    def resolve_with_city(self, venue_name: str | None, city_name: str | None) -> int | None:
        """Resolve a venue when city context (possibly with postal code) is supplied."""
        if is_placeholder_venue_name(venue_name):
            return None
        nv = normalize_venue_key(venue_name)
        if not nv:
            return None
        parsed_city = normalize_city_name(city_name)
        nc = normalize_city_key(parsed_city)
        cv = venue_core_key(venue_name)

        if nc:
            key = self._aliases.get((nv, nc), (nv, nc))
            if (vid := self._by_key.get(key)) is not None:
                return vid
            city_cands = set(self._qualified_by_city.get(nc, ()))
            if (vid := self._match_within_candidates(nv, cv, city_cands)) is not None:
                return vid
            cc = city_core_key(parsed_city)
            if cc:
                loose_cands = set(self._qualified_by_city_core.get(cc, ()))
                if (vid := self._match_within_candidates(nv, cv, loose_cands)) is not None:
                    return vid

        return self._resolve_unique_qualified(nv, cv)

    def _resolve_unique_qualified(self, nv: str, cv: str) -> int | None:
        exact = self._qualified_by_norm_name.get(nv, ())
        if len(exact) == 1:
            return exact[0]
        if is_distinctive_core_name(cv):
            core_hits = self._qualified_by_core_name.get(cv, ())
            if len(core_hits) == 1:
                return core_hits[0]
        return None

    def resolve_for_match(
        self,
        venue_name: str | None,
        city_name: str | None = None,
        *,
        home_team_id: int | None = None,
        away_team_id: int | None = None,
        home_club_id: int | None = None,
        away_club_id: int | None = None,
        pool_id: int | None = None,
    ) -> int | None:
        """Resolve a match's venue using city first, then home, away, pool, and unique global match."""
        if is_placeholder_venue_name(venue_name):
            return None
        nv = normalize_venue_key(venue_name)
        if not nv:
            return None
        cv = venue_core_key(venue_name)

        if (
            city_name
            and normalize_city_key(city_name)
            and (vid := self.resolve_with_city(venue_name, city_name)) is not None
        ):
            return vid

        # 1. Home team / home club venues
        home_cands: set[int] = set()
        if home_team_id is not None:
            home_cands |= self._team_venues.get(home_team_id, set())
        if home_club_id is not None:
            home_cands |= self._club_venues.get(home_club_id, set())
        if (vid := self._match_within_candidates(nv, cv, home_cands)) is not None:
            return vid

        # 2. Away team / away club venues
        away_cands: set[int] = set()
        if away_team_id is not None:
            away_cands |= self._team_venues.get(away_team_id, set())
        if away_club_id is not None:
            away_cands |= self._club_venues.get(away_club_id, set())
        if (vid := self._match_within_candidates(nv, cv, away_cands)) is not None:
            return vid

        # 3. Other participants in the pool (youth plateaux / tournaments)
        if pool_id is not None:
            pool_cands = self._pool_venues.get(pool_id, set())
            if (vid := self._match_within_candidates(nv, cv, pool_cands)) is not None:
                return vid

        # 4. Globally unique city-qualified venue
        if (vid := self._resolve_unique_qualified(nv, cv)) is not None:
            return vid

        # 5. Existing city-less fallback venue if any
        return self._by_key.get((nv, ""))
