"""Shared AddressModel persistence and deduplication helpers for ingestion and importers."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from spyke.application.cleaning.locations import ParsedAddress
from spyke.infrastructure.database.models.models import AddressModel


def address_payload(parsed: ParsedAddress) -> dict[str, Any]:
    """Convert a ``ParsedAddress`` into column values for ``AddressModel``."""
    return {
        "raw_address": parsed.raw_address,
        "street": parsed.street,
        "complement": parsed.complement,
        "po_box": parsed.po_box,
        "cedex": parsed.cedex,
        "postal_code": parsed.postal_code,
        "city": parsed.city,
        "department": parsed.department,
        "category": parsed.category,
        "normalized_key": parsed.normalized_key,
    }


def create_address_model(parsed: ParsedAddress) -> AddressModel:
    """Instantiate an ``AddressModel`` from a ``ParsedAddress``."""
    return AddressModel(**address_payload(parsed))


def find_or_create_address(session: Session, parsed: ParsedAddress) -> AddressModel:
    """Return an existing ``AddressModel`` matching ``parsed.normalized_key`` or create one."""
    if parsed.normalized_key:
        existing = session.scalar(
            select(AddressModel).where(AddressModel.normalized_key == parsed.normalized_key)
        )
        if existing is not None:
            return existing
    model = create_address_model(parsed)
    session.add(model)
    session.flush()
    return model
