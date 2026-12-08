"""Canonical archive key construction and file extension resolution."""

from __future__ import annotations

import mimetypes
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from spyke.domain.enums import RawDataCategory

_MIME_EXTENSIONS: dict[str, str] = {
    "text/html": ".html",
    "text/csv": ".csv",
    "application/vnd.ms-excel": ".xls",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/plain": ".txt",
}


@dataclass(frozen=True, slots=True)
class ArchiveKey:
    """Canonical archive identifier paired with structured domain attributes."""

    key: str
    category: RawDataCategory
    season: str | None = None
    entity_code: str | None = None
    competition_code: str | None = None
    match_code: str | None = None
    club_id: str | None = None
    entity_type: str | None = None


def safe_component(value: str) -> str:
    """Normalize one path segment into a safe filesystem component."""
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip(".-")
    if not normalized or normalized in {".", ".."}:
        raise ValueError(f"Archive key component must contain a visible name: {value!r}")
    return normalized


def normalize_season_code(value: Any) -> str:
    """Normalize season inputs like ``Season(2025)``, ``'2025-2026'``, or ``'2025/2026'`` to ``'YYYY/YYYY'``."""
    raw = str(value).strip()
    if re.fullmatch(r"\d{4}[-/]\d{4}", raw):
        start, end = raw[:4], raw[5:]
        return f"{start}/{end}"
    if re.fullmatch(r"\d{2}[-/]\d{2}", raw):
        start, end = raw[:2], raw[3:]
        return f"20{start}/20{end}"
    return raw


def _require_param(params: Mapping[str, Any], name: str) -> str:
    value = params.get(name)
    if value is None or str(value).strip() == "":
        raise ValueError(f"Missing required archive parameter: {name!r}")
    return str(value).strip()


def build_archive_key(category: RawDataCategory, params: Mapping[str, Any] | None = None) -> ArchiveKey:
    """Build a canonical, trailing-slash-free archive key and structured metadata."""
    resolved = params or {}

    match category:
        case RawDataCategory.ENTITIES:
            return ArchiveKey(key="entities/detection", category=category)

        case RawDataCategory.ENTITIES_CODE:
            return ArchiveKey(key="entities/code", category=category)

        case RawDataCategory.ENTITY:
            entity_type = _require_param(resolved, "entity_type")
            entity_code = _require_param(resolved, "entity_code")
            key = f"entities/{safe_component(entity_type)}/{safe_component(entity_code)}"
            return ArchiveKey(
                key=key,
                category=category,
                entity_type=entity_type,
                entity_code=entity_code,
            )

        case RawDataCategory.CLUBS:
            club_id = _require_param(resolved, "id_club")
            key = f"clubs/{safe_component(club_id)}"
            return ArchiveKey(key=key, category=category, club_id=club_id)

        case RawDataCategory.COMPETITIONS:
            season = normalize_season_code(_require_param(resolved, "season"))
            entity_code = _require_param(resolved, "entity_code")
            key = f"competitions/{safe_component(season)}/{safe_component(entity_code)}"
            return ArchiveKey(
                key=key,
                category=category,
                season=season,
                entity_code=entity_code,
            )

        case RawDataCategory.CALENDAR:
            season = normalize_season_code(_require_param(resolved, "season"))
            entity_code = _require_param(resolved, "entity_code")
            pool_code = str(resolved["pool_code"]).strip() if resolved.get("pool_code") else None
            parts = ["calendar", safe_component(season), safe_component(entity_code)]
            if pool_code:
                parts.append(safe_component(pool_code))
            return ArchiveKey(
                key="/".join(parts),
                category=category,
                season=season,
                entity_code=entity_code,
                competition_code=pool_code,
            )

        case RawDataCategory.ADDRESSIER:
            season = normalize_season_code(_require_param(resolved, "season"))
            entity_code = _require_param(resolved, "entity_code")
            key = f"adressier/{safe_component(season)}/{safe_component(entity_code)}"
            return ArchiveKey(
                key=key,
                category=category,
                season=season,
                entity_code=entity_code,
            )

        case RawDataCategory.FDME:
            season = normalize_season_code(_require_param(resolved, "season"))
            entity_code = _require_param(resolved, "entity_code")
            competition = _require_param(resolved, "competition")
            match_code = _require_param(resolved, "match_code")
            key = "/".join(
                (
                    "fdme",
                    safe_component(season),
                    safe_component(entity_code),
                    safe_component(competition),
                    safe_component(match_code),
                )
            )
            return ArchiveKey(
                key=key,
                category=category,
                season=season,
                entity_code=entity_code,
                competition_code=competition,
                match_code=match_code,
            )

        case RawDataCategory.LNV_STATS:
            season = normalize_season_code(_require_param(resolved, "season"))
            entity_code = _require_param(resolved, "entity_code")
            competition = _require_param(resolved, "competition")
            match_code = _require_param(resolved, "match_code")
            key = "/".join(
                (
                    "lnv_stats",
                    safe_component(season),
                    safe_component(entity_code),
                    safe_component(competition),
                    safe_component(match_code),
                )
            )
            return ArchiveKey(
                key=key,
                category=category,
                season=season,
                entity_code=entity_code,
                competition_code=competition,
                match_code=match_code,
            )

        case RawDataCategory.POOL_FDME:
            season = normalize_season_code(_require_param(resolved, "season"))
            entity_code = _require_param(resolved, "entity_code")
            pool_code = _require_param(resolved, "pool_code")
            key = "/".join(
                (
                    "pool_fdme",
                    safe_component(season),
                    safe_component(entity_code),
                    safe_component(pool_code),
                )
            )
            return ArchiveKey(
                key=key,
                category=category,
                season=season,
                entity_code=entity_code,
                competition_code=pool_code,
            )


def resolve_extension(category: RawDataCategory, content_type: str | None) -> str:
    """Resolve the canonical payload file extension from MIME type and category."""
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime:
        ext = _MIME_EXTENSIONS.get(mime) or mimetypes.guess_extension(mime)
        if ext:
            return ext
    if category in (RawDataCategory.FDME, RawDataCategory.POOL_FDME):
        return ".pdf"
    if category == RawDataCategory.LNV_STATS:
        return ".json"
    if category in (RawDataCategory.CALENDAR, RawDataCategory.ADDRESSIER):
        return ".csv"
    return ".bin"
