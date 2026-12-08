"""Shared query helpers, pagination, safe math, and filter metadata for Spyke web API."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, cast

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, load_only

from spyke.domain.enums import Category, Division, Echelon, Gender, MatchStatus, PlayFormat, RoleCoach, RoleReferee
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    EntityModel,
    PoolModel,
    SeasonModel,
    VenueModel,
)
from spyke.web.geo import department_info, normalize_department_code, resolve_region

SAFE_ADDRESS_LOAD = load_only(
    AddressModel.id,
    AddressModel.raw_address,
    AddressModel.street,
    AddressModel.complement,
    AddressModel.postal_code,
    AddressModel.city,
    AddressModel.department,
    AddressModel.latitude,
    AddressModel.longitude,
)

SAFE_VENUE_LOAD = load_only(
    VenueModel.id,
    VenueModel.name,
    VenueModel.address_id,
    VenueModel.city,
    VenueModel.postal_code,
    VenueModel.phone,
    VenueModel.surface,
    VenueModel.capacity,
    VenueModel.transport,
    VenueModel.latitude,
    VenueModel.longitude,
)


def as_dict(value: Any) -> dict[str, Any]:
    """Safely coerce a nullable JSON mapping to a typed dict."""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def safe_pct(num: int | float | None, den: int | float | None, digits: int = 1) -> float | None:
    """Compute a percentage safely, returning None when denominator is zero or missing."""
    if num is None or den is None or den <= 0:
        return None
    return round(float(num) / float(den) * 100.0, digits)


def safe_div(num: int | float | None, den: int | float | None, digits: int = 2) -> float | None:
    """Compute a quotient safely, returning None when denominator is zero or missing."""
    if num is None or den is None or den <= 0:
        return None
    return round(float(num) / float(den), digits)


def paginate(items: list[Any], page: int, per_page: int) -> dict[str, Any]:
    """Slice an in-memory sequence and wrap with pagination metadata."""
    total = len(items)
    safe_per_page = max(1, min(per_page, 100))
    total_pages = max(1, (total + safe_per_page - 1) // safe_per_page)
    safe_page = max(1, min(page, total_pages))
    start = (safe_page - 1) * safe_per_page
    return {
        "items": items[start : start + safe_per_page],
        "pagination": {
            "total": total,
            "page": safe_page,
            "per_page": safe_per_page,
            "total_pages": total_pages,
        },
    }


def parse_enum_param[E: StrEnum](enum_cls: type[E], raw: str | None) -> E | None:
    """Resolve a query string value against a StrEnum (matching value or member name)."""
    if not raw or not raw.strip():
        return None
    val = raw.strip()
    for member in enum_cls:
        if member.value.upper() == val.upper() or member.name.upper() == val.upper():
            return member
    return None


def get_filter_options(session: Session) -> dict[str, Any]:
    """Return all active filter facets available in the current database."""
    from spyke.application.database.precompute import PrecomputeService

    cached = PrecomputeService(session).get_cached("filters:default")
    if cached is not None:
        return cached
    return compute_filter_options(session)


def compute_filter_options(session: Session) -> dict[str, Any]:
    """Compute all active filter facets available in the current database."""
    seasons = [
        {"id": s.id, "code": s.code, "start_year": s.start_year}
        for s in session.scalars(select(SeasonModel).order_by(desc(SeasonModel.start_year))).all()
    ]
    entities = [
        {
            "id": e.id,
            "code_ffvb": e.code_ffvb,
            "name": e.name,
            "echelon": e.echelon.value,
            "region": resolve_region(None, e.code_ffvb),
        }
        for e in session.scalars(select(EntityModel).order_by(EntityModel.name)).all()
    ]
    raw_divisions = list(session.scalars(select(PoolModel.division).distinct()).all())
    divisions = sorted({d.value for d in raw_divisions})

    raw_categories = list(session.scalars(select(PoolModel.category).distinct()).all())
    cat_order = [c.value for c in Category]
    categories = sorted(
        {c.value for c in raw_categories},
        key=lambda v: cat_order.index(v) if v in cat_order else 999,
    )

    raw_genders = list(session.scalars(select(PoolModel.gender).distinct()).all())
    genders = sorted({g.value for g in raw_genders})

    raw_formats = list(session.scalars(select(PoolModel.play_format).distinct()).all())
    play_formats = sorted({pf.value for pf in raw_formats})

    raw_depts = list(
        session.scalars(select(ClubModel.department).where(ClubModel.department.is_not(None)).distinct()).all()
    )
    departments: list[dict[str, str]] = []
    seen_depts: set[str] = set()
    regions_set: set[str] = set()
    for d in raw_depts:
        norm = normalize_department_code(d)
        if not norm or norm in seen_depts:
            continue
        seen_depts.add(norm)
        info = department_info(norm)
        reg = info.region if info else "Autre"
        regions_set.add(reg)
        departments.append(
            {
                "code": norm,
                "name": info.name if info else f"Département {norm}",
                "region": reg,
            }
        )
    departments.sort(key=lambda item: item["code"])

    return {
        "seasons": seasons,
        "entities": entities,
        "divisions": divisions or [d.value for d in Division if d != Division.UNKNOWN],
        "categories": categories or [c.value for c in Category],
        "genders": genders or [g.value for g in Gender],
        "echelons": [e.value for e in Echelon],
        "play_formats": play_formats or [p.value for p in PlayFormat],
        "departments": departments,
        "regions": sorted(regions_set),
        "match_statuses": [s.value for s in MatchStatus],
        "referee_roles": [r.value for r in RoleReferee],
        "coach_roles": [r.value for r in RoleCoach],
    }
