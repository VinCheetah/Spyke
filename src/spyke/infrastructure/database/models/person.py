"""Canonical person ORM model shared across players, coaches, and referees."""

from __future__ import annotations

from sqlalchemy import Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from spyke.infrastructure.database.models.base import Base


class PersonModel(Base):
    """Canonical licensed or unlicensed person across all volleyball roles."""

    __tablename__ = "person"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    licence: Mapped[str | None] = mapped_column(String(32), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    default_league_code: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (Index("ix_person_norm_name_licence", "normalized_name", "licence"),)
