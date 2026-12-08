"""Automated data quality & normalization audit across addresses, venues, matches, and pools."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from spyke.application.cleaning.locations import (
    is_placeholder_venue_name,
    normalize_city_key,
    venue_core_key,
)
from spyke.application.resolution.venues import is_distinctive_core_name
from spyke.domain.enums import Gender
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    EntityModel,
    MatchModel,
    PoolModel,
    VenueModel,
)
from spyke.infrastructure.database.session import chunked


@dataclass(slots=True)
class DataQualityReport:
    """Comprehensive diagnostic report on location, venue, and classification quality."""

    addresses_total: int = 0
    addresses_by_category: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    addresses_missing_postal_code: int = 0
    addresses_missing_coords: int = 0
    addresses_cedex: int = 0

    clubs_total: int = 0
    clubs_with_address: int = 0
    clubs_with_coords: int = 0

    entities_total: int = 0
    entities_with_address: int = 0
    entities_with_coords: int = 0

    venues_total: int = 0
    venues_city_qualified: int = 0
    venues_city_less: int = 0
    venues_with_coords: int = 0
    venues_placeholder_count: int = 0
    venues_potential_duplicates: list[tuple[str, list[str]]] = field(
        default_factory=lambda: list[tuple[str, list[str]]]()
    )

    matches_total: int = 0
    matches_with_venue: int = 0
    matches_with_city_qualified_venue: int = 0
    matches_with_city_less_venue: int = 0
    matches_without_venue: int = 0

    pools_total: int = 0
    pools_by_gender: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    pools_by_category: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    pools_suspect_gender: list[tuple[str, str, str]] = field(default_factory=lambda: list[tuple[str, str, str]]())


def audit_database_quality(session: Session) -> DataQualityReport:
    """Inspect the database and compute data-quality metrics across locations, venues, and pools."""
    report = DataQualityReport()

    # Addresses
    addrs = list(session.scalars(select(AddressModel)).all())
    report.addresses_total = len(addrs)
    cat_counts: Counter[str] = Counter()
    addr_coords: dict[int, bool] = {}
    for a in addrs:
        cat_counts[a.category.value if a.category else "UNCLASSIFIED"] += 1
        if not a.postal_code:
            report.addresses_missing_postal_code += 1
        has_gps = a.latitude is not None and a.longitude is not None
        addr_coords[a.id] = has_gps
        if not has_gps:
            report.addresses_missing_coords += 1
        if a.cedex:
            report.addresses_cedex += 1
    report.addresses_by_category = dict(cat_counts)

    # Clubs & Entities
    clubs = list(session.execute(select(ClubModel.id, ClubModel.address_id)).all())
    report.clubs_total = len(clubs)
    report.clubs_with_address = sum(1 for _cid, aid in clubs if aid is not None)
    report.clubs_with_coords = sum(1 for _cid, aid in clubs if aid is not None and addr_coords.get(aid, False))

    entities = list(session.execute(select(EntityModel.id, EntityModel.address_id)).all())
    report.entities_total = len(entities)
    report.entities_with_address = sum(1 for _eid, aid in entities if aid is not None)
    report.entities_with_coords = sum(1 for _eid, aid in entities if aid is not None and addr_coords.get(aid, False))

    # Venues
    venues = list(session.scalars(select(VenueModel)).all())
    report.venues_total = len(venues)
    city_core_groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    city_less_ids: set[int] = set()
    for v in venues:
        nc = normalize_city_key(v.city)
        if nc:
            report.venues_city_qualified += 1
            cv = venue_core_key(v.name)
            if is_distinctive_core_name(cv):
                city_core_groups[(nc, cv)].append(v.name)
        else:
            report.venues_city_less += 1
            city_less_ids.add(v.id)
        if v.latitude is not None and v.longitude is not None:
            report.venues_with_coords += 1
        if is_placeholder_venue_name(v.name):
            report.venues_placeholder_count += 1

    for (nc, cv), names in sorted(city_core_groups.items()):
        if len(names) > 1:
            report.venues_potential_duplicates.append((f"{cv} ({nc})", sorted(set(names))))

    # Matches
    report.matches_total = int(session.scalar(select(func.count(MatchModel.id))) or 0)
    report.matches_without_venue = int(
        session.scalar(select(func.count(MatchModel.id)).where(MatchModel.venue_id.is_(None))) or 0
    )
    report.matches_with_venue = report.matches_total - report.matches_without_venue
    if city_less_ids:
        report.matches_with_city_less_venue = sum(
            int(session.scalar(select(func.count(MatchModel.id)).where(MatchModel.venue_id.in_(chunk))) or 0)
            for chunk in chunked(city_less_ids)
        )
    report.matches_with_city_qualified_venue = report.matches_with_venue - report.matches_with_city_less_venue

    # Pools
    pools = list(session.scalars(select(PoolModel)).all())
    report.pools_total = len(pools)
    g_counts: Counter[str] = Counter()
    c_counts: Counter[str] = Counter()
    for p in pools:
        g_counts[p.gender.value] += 1
        c_counts[p.category.value] += 1
        up_name = p.name.upper()
        if p.code.startswith(("BM", "M3")) and p.gender == Gender.FEMININ and "FEM" not in up_name:
            report.pools_suspect_gender.append((p.code, p.name, p.gender.value))
    report.pools_by_gender = dict(g_counts)
    report.pools_by_category = dict(c_counts)

    return report
