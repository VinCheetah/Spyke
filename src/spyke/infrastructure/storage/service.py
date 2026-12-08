"""Application service for Spyke's raw document archive and SQLAlchemy index."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self, cast

from sqlalchemy import ColumnElement, func, select

from spyke.config import settings
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.database.session import chunked
from spyke.infrastructure.ffvb.validators import is_file_valid_pdf
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.database import ArchiveDatabase
from spyke.infrastructure.storage.keys import (
    ArchiveKey,
    build_archive_key,
    normalize_season_code,
    resolve_extension,
)
from spyke.infrastructure.storage.models import ArchiveEntryModel, ArchiveStatus

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _CachedArchiveItem:
    file_path: str
    file_size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class CategoryBreakdown:
    """Aggregated counts and size for one ``RawDataCategory``."""

    category: RawDataCategory
    counts: dict[ArchiveStatus, int]
    total_entries: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class SeasonBreakdown:
    """Aggregated counts and size for one sports season."""

    season: str
    archived_count: int
    other_count: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class ArchiveStats:
    """Comprehensive overview of the archive database and disk storage."""

    archive_dir: Path
    database_url: str
    database_path: Path | None
    database_size_bytes: int
    schema_version: str | None
    journal_mode: str
    total_entries: int
    total_archived: int
    total_bytes: int
    by_category: list[CategoryBreakdown]
    by_season: list[SeasonBreakdown]
    status_counts: dict[ArchiveStatus, int]


@dataclass(frozen=True, slots=True)
class ArchiveDeleteResult:
    """Summary of a delete or cleanup operation."""

    matched_entries: int
    deleted_entries: int
    deleted_files: int
    freed_bytes: int
    dry_run: bool


@dataclass(slots=True)
class ArchiveVerificationReport:
    """Result of verifying archive DB consistency against files on disk."""

    db_integrity: list[str]
    checked_entries: int
    valid_entries: int
    missing_files: list[str] = field(default_factory=lambda: list[str]())
    size_mismatches: list[str] = field(default_factory=lambda: list[str]())
    hash_mismatches: list[str] = field(default_factory=lambda: list[str]())
    invalid_pdfs: list[str] = field(default_factory=lambda: list[str]())
    orphan_files: list[Path] = field(default_factory=lambda: list[Path]())
    orphan_bytes: int = 0
    fixed_entries: int = 0
    removed_orphans: int = 0
    removed_empty_dirs: int = 0
    dry_run: bool = False

    @property
    def is_clean(self) -> bool:
        return (
            self.db_integrity == ["ok"]
            and not self.missing_files
            and not self.size_mismatches
            and not self.hash_mismatches
            and not self.invalid_pdfs
            and not self.orphan_files
        )


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return {str(k): _json_safe(v) for k, v in mapping.items()}
    if isinstance(value, list | tuple | set):
        items = cast(list[object] | tuple[object, ...] | set[object], value)
        return [_json_safe(v) for v in items]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


class ArchiveService:
    """Binary-safe document archive backed by a dedicated SQLAlchemy database and O(1) cache."""

    archive_dir: Path
    db: ArchiveDatabase

    def __init__(
        self,
        archive_dir: Path = settings.archive_dir,
        *,
        db_url: str | None = None,
    ) -> None:
        self.archive_dir = archive_dir.expanduser().resolve()
        self.archive_dir.mkdir(parents=True, exist_ok=True)

        resolved_db_url = self._resolve_db_url(archive_dir=self.archive_dir, db_url=db_url)
        self.db = ArchiveDatabase(resolved_db_url)
        self._cache_lock = threading.RLock()
        self._archived_cache: dict[str, _CachedArchiveItem] = {}
        self._reload_cache()

    @staticmethod
    def _resolve_db_url(*, archive_dir: Path, db_url: str | None) -> str:
        if db_url is not None:
            return db_url
        env_url = os.getenv("SPYKE_ARCHIVE_DATABASE_URL")
        if env_url:
            return env_url
        default_dir = settings.archive_dir.expanduser().resolve()
        if archive_dir == default_dir and settings.archive_database_url:
            return settings.archive_database_url
        return f"sqlite:///{archive_dir / 'archive.db'}"

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the archive database connection pool."""
        self.db.close()

    def _reload_cache(self) -> None:
        with self._cache_lock, self.db.session() as session:
            rows = session.execute(
                select(
                    ArchiveEntryModel.key,
                    ArchiveEntryModel.file_path,
                    ArchiveEntryModel.file_size,
                    ArchiveEntryModel.sha256,
                ).where(ArchiveEntryModel.status == ArchiveStatus.ARCHIVED)
            ).all()
            self._archived_cache = {
                str(key): _CachedArchiveItem(
                    file_path=str(file_path or ""),
                    file_size=int(file_size or 0),
                    sha256=str(sha256 or ""),
                )
                for key, file_path, file_size, sha256 in rows
                if file_path
            }

    def resolve_path(self, relative_path: str) -> Path:
        """Resolve ``relative_path`` within ``archive_dir``, guarding against path traversal."""
        candidate = (self.archive_dir / relative_path).resolve()
        try:
            candidate.relative_to(self.archive_dir)
        except ValueError as error:
            raise ValueError(f"Archive path must stay inside {self.archive_dir}: {relative_path!r}") from error
        return candidate

    def _resolve_path(self, relative_path: str) -> Path:
        return self.resolve_path(relative_path)

    @staticmethod
    def _atomic_write(path: Path, data: bytes, *, fsync: bool = False) -> None:
        """Atomically write ``data`` to ``path`` without leaving partial files."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                if fsync:
                    file.flush()
                    os.fsync(file.fileno())
            os.replace(temporary_path, path)

            if fsync and os.name == "posix":
                directory_fd = os.open(
                    path.parent,
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
                )
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            with contextlib.suppress(OSError):
                temporary_path.unlink(missing_ok=True)

    def build_key_info(self, category: RawDataCategory, params: Mapping[str, Any] | None = None) -> ArchiveKey:
        """Return the canonical ``ArchiveKey`` and structured metadata for ``category`` and ``params``."""
        return build_archive_key(category, params)

    def build_key(self, category: RawDataCategory, params: Mapping[str, Any] | None = None) -> str:
        """Return the canonical string key for ``category`` and ``params``."""
        return build_archive_key(category, params).key

    def body_path_for(
        self,
        *,
        category: RawDataCategory,
        params: Mapping[str, Any],
        content_type: str | None = None,
    ) -> Path:
        """Return the target payload path on disk for ``category`` and ``params``."""
        key_info = self.build_key_info(category, params)
        extension = resolve_extension(category, content_type)
        return self._resolve_path(f"{key_info.key}{extension}")

    def has_archived_key(self, key: str) -> bool:
        """Return ``True`` in O(1) if ``key`` is indexed with status ``archived``."""
        with self._cache_lock:
            return key in self._archived_cache

    def get_archived_size_by_key(self, key: str) -> int | None:
        """Return the cached payload size in O(1) for an archived ``key``."""
        with self._cache_lock:
            item = self._archived_cache.get(key)
            return item.file_size if item is not None else None

    def get_archived_size(self, *, category: RawDataCategory, params: Mapping[str, Any]) -> int | None:
        """Return the cached payload size in O(1) for ``category`` and ``params``."""
        key = self.build_key(category, params)
        return self.get_archived_size_by_key(key)

    def get_sha256(self, *, category: RawDataCategory, params: Mapping[str, Any]) -> str | None:
        """Return the cached SHA-256 hex digest in O(1) if archived."""
        key = self.build_key(category, params)
        with self._cache_lock:
            item = self._archived_cache.get(key)
            return item.sha256 if item is not None and item.sha256 else None

    def get_by_key(self, key: str) -> ArchiveEntryModel | None:
        """Fetch the database row for ``key`` if present."""
        with self.db.session() as session:
            return session.scalar(select(ArchiveEntryModel).where(ArchiveEntryModel.key == key))

    def get_entry(
        self,
        *,
        category: RawDataCategory,
        params: Mapping[str, Any],
    ) -> ArchiveEntryModel | None:
        """Fetch the database row for ``category`` and ``params`` if present."""
        key = self.build_key(category, params)
        return self.get_by_key(key)

    def is_archived(
        self,
        *,
        category: RawDataCategory,
        params: Mapping[str, Any],
        verify_disk: bool = False,
        verify_pdf: bool = False,
    ) -> bool:
        """Check whether a valid payload is already archived (O(1) unless ``verify_disk=True``)."""
        key = self.build_key(category, params)
        with self._cache_lock:
            cached = self._archived_cache.get(key)
        if cached is None:
            return False
        if not verify_disk:
            return True
        path = self._resolve_path(cached.file_path)
        if not path.is_file():
            return False
        return not (verify_pdf and not is_file_valid_pdf(path))

    def save(
        self,
        *,
        document: HttpDocument,
        category: RawDataCategory,
        params: Mapping[str, Any] | None = None,
        fsync: bool = False,
    ) -> tuple[Path | None, str]:
        """Atomically persist an HTTP payload and upsert its metadata in ``archive.db``."""
        if not 200 <= document.status_code < 300 or document.status_code == 204:
            return None, ""

        resolved_params = dict(params or {})
        key_info = self.build_key_info(category, resolved_params)
        extension = resolve_extension(category, document.content_type)
        relative_path = f"{key_info.key}{extension}"
        body_path = self._resolve_path(relative_path)
        sha256 = hashlib.sha256(document.body).hexdigest()
        body_size = len(document.body)
        now = datetime.now(UTC)

        with self._cache_lock:
            cached = self._archived_cache.get(key_info.key)

        old_path_to_remove: Path | None = None
        unchanged_on_disk = (
            cached is not None and cached.sha256 == sha256 and cached.file_path == relative_path and body_path.is_file()
        )

        if not unchanged_on_disk:
            if cached is not None and cached.file_path and cached.file_path != relative_path:
                old_candidate = self._resolve_path(cached.file_path)
                if old_candidate.is_file():
                    old_path_to_remove = old_candidate
            self._atomic_write(body_path, document.body, fsync=fsync)
            if old_path_to_remove is not None:
                with contextlib.suppress(OSError):
                    old_path_to_remove.unlink(missing_ok=True)

        stored_params = _json_safe(document.params or resolved_params)
        with self.db.begin() as session:
            entry = session.scalar(select(ArchiveEntryModel).where(ArchiveEntryModel.key == key_info.key))
            if entry is None:
                entry = ArchiveEntryModel(
                    key=key_info.key,
                    category=category,
                    status=ArchiveStatus.ARCHIVED,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            elif entry.file_path and entry.file_path != relative_path:
                old_db_path = self._resolve_path(entry.file_path)
                if old_db_path.is_file():
                    with contextlib.suppress(OSError):
                        old_db_path.unlink(missing_ok=True)

            entry.category = category
            entry.status = ArchiveStatus.ARCHIVED
            entry.season = key_info.season
            entry.entity_code = key_info.entity_code
            entry.competition_code = key_info.competition_code
            entry.match_code = key_info.match_code
            entry.club_id = key_info.club_id
            entry.entity_type = key_info.entity_type
            entry.file_path = relative_path
            entry.file_size = body_size
            entry.sha256 = sha256
            entry.url = document.url
            entry.http_status = document.status_code
            entry.content_type = document.content_type
            entry.etag = document.etag
            entry.last_modified = document.last_modified
            entry.params = stored_params if isinstance(stored_params, dict) else {}
            entry.detail = None
            entry.updated_at = now
            entry.fetched_at = now

        with self._cache_lock:
            self._archived_cache[key_info.key] = _CachedArchiveItem(
                file_path=relative_path,
                file_size=body_size,
                sha256=sha256,
            )

        return body_path, sha256

    def record_status(
        self,
        *,
        category: RawDataCategory,
        params: Mapping[str, Any],
        status: ArchiveStatus | str,
        url: str = "",
        http_status: int = 0,
        detail: str | None = None,
    ) -> None:
        """Record a non-archived outcome (e.g. ``not_found``, ``blank_template``, ``invalid``)."""
        resolved_status = status if isinstance(status, ArchiveStatus) else ArchiveStatus(status)
        if resolved_status == ArchiveStatus.ARCHIVED:
            raise ValueError("Use save() to record ARCHIVED documents with their payload.")

        resolved_params = dict(params)
        key_info = self.build_key_info(category, resolved_params)
        now = datetime.now(UTC)
        stored_params = _json_safe(resolved_params)

        with self.db.begin() as session:
            entry = session.scalar(select(ArchiveEntryModel).where(ArchiveEntryModel.key == key_info.key))
            if entry is None:
                entry = ArchiveEntryModel(
                    key=key_info.key,
                    category=category,
                    status=resolved_status,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            elif entry.file_path:
                stale_file = self._resolve_path(entry.file_path)
                if stale_file.is_file():
                    with contextlib.suppress(OSError):
                        stale_file.unlink(missing_ok=True)

            entry.category = category
            entry.status = resolved_status
            entry.season = key_info.season
            entry.entity_code = key_info.entity_code
            entry.competition_code = key_info.competition_code
            entry.match_code = key_info.match_code
            entry.club_id = key_info.club_id
            entry.entity_type = key_info.entity_type
            entry.file_path = None
            entry.file_size = 0
            entry.sha256 = None
            entry.url = url
            entry.http_status = http_status
            entry.content_type = None
            entry.etag = None
            entry.last_modified = None
            entry.params = stored_params if isinstance(stored_params, dict) else {}
            entry.detail = detail
            entry.updated_at = now

        with self._cache_lock:
            self._archived_cache.pop(key_info.key, None)

    def is_fresh(
        self,
        *,
        category: RawDataCategory,
        params: Mapping[str, Any],
        ttl_seconds: float,
    ) -> bool:
        """Return ``True`` if an archived entry exists and was fetched less than ``ttl_seconds`` ago."""
        if ttl_seconds <= 0:
            return False
        entry = self.get_entry(category=category, params=params)
        if entry is None or entry.status != ArchiveStatus.ARCHIVED or not entry.file_path:
            return False
        fetched_at = entry.fetched_at or entry.updated_at
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=UTC)
        return (datetime.now(UTC) - fetched_at).total_seconds() < ttl_seconds

    def touch_fetched(
        self,
        *,
        category: RawDataCategory,
        params: Mapping[str, Any],
    ) -> None:
        """Refresh ``fetched_at`` on an archived entry after confirming unchanged remote content."""
        key = self.build_key(category, params)
        now = datetime.now(UTC)
        with self.db.begin() as session:
            entry = session.scalar(select(ArchiveEntryModel).where(ArchiveEntryModel.key == key))
            if entry is not None:
                entry.fetched_at = now

    def load(self, *, category: RawDataCategory, params: Mapping[str, Any]) -> HttpDocument | None:
        """Load an archived ``HttpDocument`` from ``archive.db`` and disk."""
        entry = self.get_entry(category=category, params=params)
        if entry is None or entry.status != ArchiveStatus.ARCHIVED or not entry.file_path:
            return None

        body_path = self._resolve_path(entry.file_path)
        if not body_path.is_file():
            return None

        body = body_path.read_bytes()
        return HttpDocument(
            url=entry.url,
            body=body,
            status_code=entry.http_status or 200,
            content_type=entry.content_type,
            etag=entry.etag,
            params=entry.params,
            last_modified=entry.last_modified,
        )

    # ── Management, querying, verification & maintenance ──────────────────────

    @staticmethod
    def _build_filters(
        *,
        category: RawDataCategory | None = None,
        status: ArchiveStatus | Sequence[ArchiveStatus] | None = None,
        season: str | None = None,
        entity_code: str | None = None,
        competition_code: str | None = None,
        search: str | None = None,
        older_than_days: int | None = None,
    ) -> list[ColumnElement[bool]]:
        clauses: list[ColumnElement[bool]] = []
        if category is not None:
            clauses.append(ArchiveEntryModel.category == category)
        if status is not None:
            if isinstance(status, ArchiveStatus):
                clauses.append(ArchiveEntryModel.status == status)
            elif len(status) > 0:
                clauses.append(ArchiveEntryModel.status.in_(list(status)))
        if season is not None:
            clauses.append(ArchiveEntryModel.season == normalize_season_code(season))
        if entity_code is not None:
            clauses.append(ArchiveEntryModel.entity_code == entity_code)
        if competition_code is not None:
            clauses.append(ArchiveEntryModel.competition_code == competition_code)
        if search:
            pattern = f"%{search.strip()}%"
            clauses.append(
                ArchiveEntryModel.key.ilike(pattern)
                | ArchiveEntryModel.match_code.ilike(pattern)
                | ArchiveEntryModel.club_id.ilike(pattern)
                | ArchiveEntryModel.url.ilike(pattern)
            )
        if older_than_days is not None:
            cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
            clauses.append(ArchiveEntryModel.updated_at < cutoff)
        return clauses

    def list_entries(
        self,
        *,
        category: RawDataCategory | None = None,
        status: ArchiveStatus | Sequence[ArchiveStatus] | None = None,
        season: str | None = None,
        entity_code: str | None = None,
        competition_code: str | None = None,
        search: str | None = None,
        limit: int | None = 50,
        offset: int = 0,
    ) -> tuple[list[ArchiveEntryModel], int]:
        """Query archive entries with filters and pagination, returning ``(items, total_count)``."""
        clauses = self._build_filters(
            category=category,
            status=status,
            season=season,
            entity_code=entity_code,
            competition_code=competition_code,
            search=search,
        )
        with self.db.session() as session:
            count_stmt = select(func.count(ArchiveEntryModel.id))
            data_stmt = select(ArchiveEntryModel).order_by(ArchiveEntryModel.updated_at.desc(), ArchiveEntryModel.id)
            if clauses:
                count_stmt = count_stmt.where(*clauses)
                data_stmt = data_stmt.where(*clauses)
            total = int(session.scalar(count_stmt) or 0)
            if offset > 0:
                data_stmt = data_stmt.offset(offset)
            if limit is not None and limit > 0:
                data_stmt = data_stmt.limit(limit)
            items = list(session.scalars(data_stmt).all())
            return items, total

    def find_matching_entries(self, query: str, *, limit: int = 20) -> list[ArchiveEntryModel]:
        """Find entries by exact key, match code, club ID, or substring match."""
        q = query.strip()
        if not q:
            return []
        with self.db.session() as session:
            exact = session.scalar(select(ArchiveEntryModel).where(ArchiveEntryModel.key == q))
            if exact is not None:
                return [exact]
            stmt = (
                select(ArchiveEntryModel)
                .where(
                    (ArchiveEntryModel.match_code == q)
                    | (ArchiveEntryModel.club_id == q)
                    | ArchiveEntryModel.key.ilike(f"%{q}%")
                )
                .order_by(ArchiveEntryModel.key)
                .limit(limit)
            )
            return list(session.scalars(stmt).all())

    def get_stats(self) -> ArchiveStats:
        """Compute full statistics grouped by category, status, and season."""
        with self.db.session() as session:
            rows = session.execute(
                select(
                    ArchiveEntryModel.category,
                    ArchiveEntryModel.status,
                    func.count(ArchiveEntryModel.id),
                    func.coalesce(func.sum(ArchiveEntryModel.file_size), 0),
                ).group_by(ArchiveEntryModel.category, ArchiveEntryModel.status)
            ).all()

            season_rows = session.execute(
                select(
                    ArchiveEntryModel.season,
                    ArchiveEntryModel.status,
                    func.count(ArchiveEntryModel.id),
                    func.coalesce(func.sum(ArchiveEntryModel.file_size), 0),
                )
                .where(ArchiveEntryModel.season.is_not(None))
                .group_by(ArchiveEntryModel.season, ArchiveEntryModel.status)
            ).all()

        cat_map: dict[RawDataCategory, dict[ArchiveStatus, int]] = {}
        cat_bytes: dict[RawDataCategory, int] = {}
        status_totals: dict[ArchiveStatus, int] = {}
        total_entries = 0
        total_bytes = 0

        for cat, st, count, size in rows:
            c = int(count)
            b = int(size or 0)
            cat_map.setdefault(cat, {})[st] = c
            cat_bytes[cat] = cat_bytes.get(cat, 0) + b
            status_totals[st] = status_totals.get(st, 0) + c
            total_entries += c
            total_bytes += b

        by_category = [
            CategoryBreakdown(
                category=cat,
                counts=counts,
                total_entries=sum(counts.values()),
                total_bytes=cat_bytes.get(cat, 0),
            )
            for cat, counts in sorted(cat_map.items(), key=lambda item: item[0].value)
        ]

        season_archived: dict[str, int] = {}
        season_other: dict[str, int] = {}
        season_bytes: dict[str, int] = {}
        for season_val, st, count, size in season_rows:
            if not season_val:
                continue
            s = str(season_val)
            c = int(count)
            b = int(size or 0)
            if st == ArchiveStatus.ARCHIVED:
                season_archived[s] = season_archived.get(s, 0) + c
            else:
                season_other[s] = season_other.get(s, 0) + c
            season_bytes[s] = season_bytes.get(s, 0) + b

        all_seasons = sorted(set(season_archived) | set(season_other), reverse=True)
        by_season = [
            SeasonBreakdown(
                season=s,
                archived_count=season_archived.get(s, 0),
                other_count=season_other.get(s, 0),
                total_bytes=season_bytes.get(s, 0),
            )
            for s in all_seasons
        ]

        return ArchiveStats(
            archive_dir=self.archive_dir,
            database_url=self.db.url,
            database_path=self.db.db_file_path(),
            database_size_bytes=self.db.db_file_size(),
            schema_version=self.db.get_schema_version(),
            journal_mode=self.db.get_journal_mode(),
            total_entries=total_entries,
            total_archived=status_totals.get(ArchiveStatus.ARCHIVED, 0),
            total_bytes=total_bytes,
            by_category=by_category,
            by_season=by_season,
            status_counts=status_totals,
        )

    def _delete_entries(
        self,
        entries: Sequence[ArchiveEntryModel],
        *,
        delete_files: bool,
        dry_run: bool,
    ) -> ArchiveDeleteResult:
        if not entries:
            return ArchiveDeleteResult(0, 0, 0, 0, dry_run)

        deleted_files = 0
        freed_bytes = 0
        keys_to_delete: list[str] = []

        for entry in entries:
            keys_to_delete.append(entry.key)
            if delete_files and entry.file_path:
                target = self._resolve_path(entry.file_path)
                if target.is_file():
                    file_size = target.stat().st_size
                    if not dry_run:
                        with contextlib.suppress(OSError):
                            target.unlink(missing_ok=True)
                    deleted_files += 1
                    freed_bytes += file_size

        if dry_run:
            return ArchiveDeleteResult(
                matched_entries=len(entries),
                deleted_entries=0,
                deleted_files=deleted_files,
                freed_bytes=freed_bytes,
                dry_run=True,
            )

        with self.db.begin() as session:
            # Chunk deletes to stay well below SQLite's bind parameter limit
            for chunk in chunked(keys_to_delete):
                for row in session.scalars(select(ArchiveEntryModel).where(ArchiveEntryModel.key.in_(chunk))).all():
                    session.delete(row)

        with self._cache_lock:
            for key in keys_to_delete:
                self._archived_cache.pop(key, None)

        if delete_files:
            self.remove_empty_dirs()

        return ArchiveDeleteResult(
            matched_entries=len(entries),
            deleted_entries=len(entries),
            deleted_files=deleted_files,
            freed_bytes=freed_bytes,
            dry_run=False,
        )

    def delete_by_keys(
        self,
        keys: Sequence[str],
        *,
        delete_files: bool = True,
        dry_run: bool = False,
    ) -> ArchiveDeleteResult:
        """Delete explicit archive entries by their canonical key."""
        normalized_keys = [k.strip().strip("/") for k in keys if k.strip()]
        if not normalized_keys:
            return ArchiveDeleteResult(0, 0, 0, 0, dry_run)
        entries: list[ArchiveEntryModel] = []
        with self.db.session() as session:
            for chunk in chunked(normalized_keys):
                entries.extend(session.scalars(select(ArchiveEntryModel).where(ArchiveEntryModel.key.in_(chunk))).all())
        return self._delete_entries(entries, delete_files=delete_files, dry_run=dry_run)

    def delete_where(
        self,
        *,
        category: RawDataCategory | None = None,
        status: ArchiveStatus | Sequence[ArchiveStatus] | None = None,
        season: str | None = None,
        entity_code: str | None = None,
        competition_code: str | None = None,
        older_than_days: int | None = None,
        delete_files: bool = True,
        dry_run: bool = False,
    ) -> ArchiveDeleteResult:
        """Delete all archive entries matching the supplied filter criteria."""
        clauses = self._build_filters(
            category=category,
            status=status,
            season=season,
            entity_code=entity_code,
            competition_code=competition_code,
            older_than_days=older_than_days,
        )
        with self.db.session() as session:
            stmt = select(ArchiveEntryModel)
            if clauses:
                stmt = stmt.where(*clauses)
            entries = list(session.scalars(stmt).all())
        return self._delete_entries(entries, delete_files=delete_files, dry_run=dry_run)

    def _reserved_db_files(self) -> set[Path]:
        db_path = self.db.db_file_path()
        if db_path is None:
            return set()
        return {
            db_path,
            Path(f"{db_path}-wal"),
            Path(f"{db_path}-shm"),
            Path(f"{db_path}-journal"),
        }

    def find_unindexed_files(self) -> list[Path]:
        """Return all files inside ``archive_dir`` not referenced by ``archive.db``."""
        reserved = self._reserved_db_files()
        with self.db.session() as session:
            indexed_rel = {
                str(fp)
                for fp in session.scalars(
                    select(ArchiveEntryModel.file_path).where(ArchiveEntryModel.file_path.is_not(None))
                ).all()
                if fp
            }
        indexed_abs = {self._resolve_path(rel) for rel in indexed_rel}

        orphans: list[Path] = []
        for dirpath, _, filenames in os.walk(self.archive_dir):
            current = Path(dirpath)
            for name in filenames:
                candidate = (current / name).resolve()
                if candidate in reserved or candidate in indexed_abs:
                    continue
                orphans.append(candidate)
        orphans.sort()
        return orphans

    def clean_orphans(self, *, dry_run: bool = False) -> tuple[list[Path], int]:
        """Delete unindexed files inside ``archive_dir`` and prune empty directories."""
        orphans = self.find_unindexed_files()
        freed = 0
        for path in orphans:
            with contextlib.suppress(OSError):
                freed += path.stat().st_size
            if not dry_run:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        if not dry_run:
            self.remove_empty_dirs()
        return orphans, freed

    def remove_empty_dirs(self) -> int:
        """Remove empty subdirectories below ``archive_dir`` bottom-up."""
        removed = 0
        for dirpath, _, _ in os.walk(self.archive_dir, topdown=False):
            current = Path(dirpath).resolve()
            if current == self.archive_dir:
                continue
            try:
                if not any(current.iterdir()):
                    current.rmdir()
                    removed += 1
            except OSError:
                continue
        return removed

    def verify(
        self,
        *,
        category: RawDataCategory | None = None,
        season: str | None = None,
        entity_code: str | None = None,
        check_hashes: bool = False,
        check_pdfs: bool = False,
        fix: bool = False,
        dry_run: bool = False,
    ) -> ArchiveVerificationReport:
        """Verify database integrity, disk payloads, checksums, PDFs, and orphan files."""
        db_integrity = self.db.integrity_check()
        clauses = self._build_filters(
            category=category,
            status=ArchiveStatus.ARCHIVED,
            season=season,
            entity_code=entity_code,
        )
        with self.db.session() as session:
            entries = list(session.scalars(select(ArchiveEntryModel).where(*clauses)).all())

        report = ArchiveVerificationReport(
            db_integrity=db_integrity,
            checked_entries=len(entries),
            valid_entries=0,
            dry_run=dry_run,
        )
        broken_keys: list[str] = []

        for entry in entries:
            if not entry.file_path:
                report.missing_files.append(entry.key)
                broken_keys.append(entry.key)
                continue

            disk_path = self._resolve_path(entry.file_path)
            if not disk_path.is_file():
                report.missing_files.append(entry.key)
                broken_keys.append(entry.key)
                continue

            actual_size = disk_path.stat().st_size
            if actual_size != entry.file_size:
                report.size_mismatches.append(entry.key)
                broken_keys.append(entry.key)
                continue

            if check_hashes and entry.sha256:
                actual_sha = hashlib.sha256(disk_path.read_bytes()).hexdigest()
                if actual_sha != entry.sha256:
                    report.hash_mismatches.append(entry.key)
                    broken_keys.append(entry.key)
                    continue

            if check_pdfs and entry.category == RawDataCategory.FDME and not is_file_valid_pdf(disk_path):
                report.invalid_pdfs.append(entry.key)
                broken_keys.append(entry.key)
                continue

            report.valid_entries += 1

        if category is None and season is None and entity_code is None:
            orphans = self.find_unindexed_files()
            report.orphan_files = orphans
            for path in orphans:
                with contextlib.suppress(OSError):
                    report.orphan_bytes += path.stat().st_size

        if fix:
            if broken_keys:
                delete_res = self.delete_by_keys(broken_keys, delete_files=True, dry_run=dry_run)
                report.fixed_entries = delete_res.deleted_entries if not dry_run else delete_res.matched_entries
            if report.orphan_files:
                if not dry_run:
                    for path in report.orphan_files:
                        with contextlib.suppress(OSError):
                            path.unlink(missing_ok=True)
                    report.removed_empty_dirs = self.remove_empty_dirs()
                report.removed_orphans = len(report.orphan_files)
            elif not dry_run:
                report.removed_empty_dirs = self.remove_empty_dirs()
            if not dry_run:
                self.db.checkpoint()

        return report

    def vacuum(self) -> tuple[int, int]:
        """Compact ``archive.db`` and clean empty directories."""
        self.remove_empty_dirs()
        return self.db.vacuum()

    def reset(self, *, db_only: bool = False) -> None:
        """Reset the archive database and optionally delete all archived files on disk."""
        if not db_only:
            reserved = self._reserved_db_files()
            for dirpath, _, filenames in os.walk(self.archive_dir):
                current = Path(dirpath)
                for name in filenames:
                    candidate = (current / name).resolve()
                    if candidate in reserved:
                        continue
                    with contextlib.suppress(OSError):
                        candidate.unlink(missing_ok=True)
            self.remove_empty_dirs()

        self.db.reset_schema()
        with self._cache_lock:
            self._archived_cache.clear()
