"""Compatibility exports for the database base types."""

from spyke.infrastructure.database.models.base import Base, JsonValue

GeoPoint = JsonValue

__all__ = ["Base", "GeoPoint", "JsonValue"]
