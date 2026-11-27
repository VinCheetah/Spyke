"""SQLAlchemy ORM models for Spyke's independent raw document archive database."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, MetaData, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from spyke.domain.enums import RawDataCategory


def _enum_values(enum_cls: type[StrEnum]) -> list[str]:
    return [member.value for member in enum_cls]


class ArchiveStatus(StrEnum):
    """Lifecycle status of an entry in the archive database."""

    ARCHIVED = "archived"
    NOT_FOUND = "not_found"
    BLANK_TEMPLATE = "blank_template"
    INVALID = "invalid"
    RATE_LIMITED = "rate_limited"
    ERROR = "error"


class ArchiveBase(DeclarativeBase):
    """Dedicated SQLAlchemy declarative base isolated from the main volley database."""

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


class ArchiveSchemaMetaModel(ArchiveBase):
    """Key-value metadata for archive database schema versioning and diagnostics."""

    __tablename__ = "archive_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class ArchiveEntryModel(ArchiveBase):
    """Catalog entry for an archived or attempted FFVB source document."""

    __tablename__ = "archive_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    category: Mapped[RawDataCategory] = mapped_column(
        SAEnum(RawDataCategory, native_enum=False, values_callable=_enum_values),
        nullable=False,
    )
    status: Mapped[ArchiveStatus] = mapped_column(
        SAEnum(ArchiveStatus, native_enum=False, values_callable=_enum_values),
        nullable=False,
    )

    # Structured domain metadata for clean SQL filtering and CLI exploration
    season: Mapped[str | None] = mapped_column(String(16))
    entity_code: Mapped[str | None] = mapped_column(String(32))
    competition_code: Mapped[str | None] = mapped_column(String(32))
    match_code: Mapped[str | None] = mapped_column(String(64))
    club_id: Mapped[str | None] = mapped_column(String(32))
    entity_type: Mapped[str | None] = mapped_column(String(32))

    # Disk payload metadata (relative to archive_dir)
    file_path: Mapped[str | None] = mapped_column(String(600))
    file_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64))

    # HTTP response metadata
    url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    http_status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_type: Mapped[str | None] = mapped_column(String(128))
    etag: Mapped[str | None] = mapped_column(String(255))
    last_modified: Mapped[str | None] = mapped_column(String(255))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    detail: Mapped[str | None] = mapped_column(Text)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_archive_entries_category_status", "category", "status"),
        Index("ix_archive_entries_season_entity", "season", "entity_code"),
        Index("ix_archive_entries_competition_code", "competition_code"),
        Index("ix_archive_entries_match_code", "match_code"),
        Index("ix_archive_entries_club_id", "club_id"),
        Index("ix_archive_entries_sha256", "sha256"),
        Index("ix_archive_entries_file_path", "file_path"),
    )
