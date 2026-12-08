"""SQLAlchemy declarative base and shared portable column types."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, MetaData
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator, TypeEngine


def enum_values(enum_cls: type[StrEnum]) -> list[str]:
    """Persist StrEnum values consistently across SQLite and PostgreSQL."""
    # Deduplicate while preserving order in case an enum defines compatibility aliases.
    return list(dict.fromkeys(member.value for member in enum_cls))


class JsonValue(TypeDecorator[Any]):
    """Use JSONB on PostgreSQL while keeping JSON on SQLite."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class Base(DeclarativeBase):
    """Canonical declarative base for Spyke's main volleyball database."""

    __abstract__ = True

    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
