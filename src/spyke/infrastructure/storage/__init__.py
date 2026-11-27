"""Archive infrastructure: standalone database, canonical keys, and binary payload store."""

from spyke.infrastructure.storage.database import ARCHIVE_SCHEMA_VERSION, ArchiveDatabase
from spyke.infrastructure.storage.keys import ArchiveKey, build_archive_key, normalize_season_code, resolve_extension
from spyke.infrastructure.storage.models import ArchiveBase, ArchiveEntryModel, ArchiveSchemaMetaModel, ArchiveStatus
from spyke.infrastructure.storage.service import (
    ArchiveDeleteResult,
    ArchiveService,
    ArchiveStats,
    ArchiveVerificationReport,
    CategoryBreakdown,
    SeasonBreakdown,
)

__all__ = [
    "ARCHIVE_SCHEMA_VERSION",
    "ArchiveBase",
    "ArchiveDatabase",
    "ArchiveDeleteResult",
    "ArchiveEntryModel",
    "ArchiveKey",
    "ArchiveSchemaMetaModel",
    "ArchiveService",
    "ArchiveStats",
    "ArchiveStatus",
    "ArchiveVerificationReport",
    "CategoryBreakdown",
    "SeasonBreakdown",
    "build_archive_key",
    "normalize_season_code",
    "resolve_extension",
]
