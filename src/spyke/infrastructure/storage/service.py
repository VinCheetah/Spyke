"""Application service combining raw source storage and fast SQLite WAL indexing."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import mimetypes
import os
import tempfile
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from spyke.config import settings
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.ffvb.validators import is_file_valid_pdf
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.index import ArchiveEntry, ArchiveIndex

logger = logging.getLogger(__name__)

_MIME_EXTENSIONS = {
    "text/html": ".html",
    "text/csv": ".csv",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/plain": ".txt",
}


class ArchiveService:
    """Binary-safe document archive backed by an in-memory/SQLite WAL index.

    Compatible with legacy ``.json`` sidecar files stored under ``archive_dir``,
    while avoiding per-file ``fsync`` stalls and redundant sidecar writes during
    bulk downloads.
    """

    archive_dir: Path
    index: ArchiveIndex

    def __init__(self, archive_dir: Path = settings.archive_dir) -> None:
        self.archive_dir = archive_dir.expanduser().resolve()
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.index = ArchiveIndex(self.archive_dir / "archive_index.sqlite3")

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
        """Close the underlying SQLite archive index."""
        self.index.close()

    @staticmethod
    def _atomic_write(path: Path, data: bytes, *, fsync: bool = False) -> None:
        """Atomically replace a file with the supplied bytes."""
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

    @staticmethod
    def _resolve_extension(category: RawDataCategory, content_type: str | None) -> str:
        mime = (content_type or "").split(";")[0].strip().lower()
        if mime:
            ext = _MIME_EXTENSIONS.get(mime) or mimetypes.guess_extension(mime)
            if ext:
                return ext
        if category == RawDataCategory.FDME:
            return ".pdf"
        if category == RawDataCategory.CALENDAR:
            return ".csv"
        return ".bin"

    def build_key(self, category: RawDataCategory, params: dict[str, Any] | None = None) -> str:
        """Return the canonical storage key for ``category`` and ``params``."""
        return HttpDocument.build_storage_key(category, params or {})

    def _backfill_from_legacy_sidecar(
        self,
        *,
        storage_key: str,
        category: RawDataCategory,
        verify_pdf: bool = False,
    ) -> ArchiveEntry | None:
        path = self.archive_dir / storage_key
        metadata_path = path.with_suffix(".json")
        if not metadata_path.is_file():
            return None
        try:
            with metadata_path.open("rb") as f:
                metadata = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

        body_file = metadata.get("body_file")
        if not body_file:
            return None
        body_path = path.with_name(str(body_file))
        if not body_path.is_file():
            return None
        if verify_pdf and not is_file_valid_pdf(body_path):
            return None

        body_size = int(metadata.get("body_size") or body_path.stat().st_size)
        sha256 = str(metadata.get("body_sha256") or "")
        if not sha256:
            sha256 = hashlib.sha256(body_path.read_bytes()).hexdigest()

        self.index.upsert(
            storage_key=storage_key,
            category=category.value,
            status="archived",
            body_file=str(body_file),
            body_size=body_size,
            sha256=sha256,
            content_type=metadata.get("content_type"),
            url=str(metadata.get("url", "")),
            params=metadata.get("params") if isinstance(metadata.get("params"), dict) else {},
            etag=metadata.get("etag"),
            last_modified=metadata.get("last_modified"),
            status_code=int(metadata.get("status_code") or 200),
        )
        return self.index.get(storage_key)

    def get_entry(
        self,
        *,
        category: RawDataCategory,
        params: dict[str, Any],
        verify_pdf: bool = False,
    ) -> ArchiveEntry | None:
        """Return indexed archive metadata, falling back to legacy ``.json`` sidecars."""
        storage_key = self.build_key(category, params)
        entry = self.index.get(storage_key)
        if entry is not None:
            return entry
        return self._backfill_from_legacy_sidecar(
            storage_key=storage_key,
            category=category,
            verify_pdf=verify_pdf,
        )

    def is_archived(
        self,
        *,
        category: RawDataCategory,
        params: dict[str, Any],
        verify_pdf: bool = False,
        verify_disk: bool = False,
    ) -> bool:
        """Fast O(1) check whether a valid payload is already archived."""
        storage_key = self.build_key(category, params)
        if self.index.has_archived(storage_key):
            if not verify_disk:
                return True
            entry = self.index.get(storage_key)
            if entry is not None and entry.body_file:
                body_path = (self.archive_dir / storage_key).with_name(entry.body_file)
                if body_path.is_file():
                    return is_file_valid_pdf(body_path) if verify_pdf else True
            return False

        # Fallback for pre-index legacy files on disk (e.g. from older Spyke runs)
        if verify_pdf:
            dest_pdf = (self.archive_dir / storage_key).with_suffix(".pdf")
            if dest_pdf.is_file() and is_file_valid_pdf(dest_pdf):
                backfilled = self._backfill_from_legacy_sidecar(
                    storage_key=storage_key,
                    category=category,
                    verify_pdf=True,
                )
                if backfilled is None:
                    data = dest_pdf.read_bytes()
                    self.index.upsert(
                        storage_key=storage_key,
                        category=category.value,
                        status="archived",
                        body_file=dest_pdf.name,
                        body_size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                        content_type="application/pdf",
                        params=params,
                        status_code=200,
                    )
                return True

        entry = self._backfill_from_legacy_sidecar(
            storage_key=storage_key,
            category=category,
            verify_pdf=verify_pdf,
        )
        return entry is not None and entry.status == "archived"

    def get_sha256(self, *, category: RawDataCategory, params: dict[str, Any]) -> str | None:
        """Return the cached SHA-256 hex digest if the entry is archived."""
        entry = self.get_entry(category=category, params=params)
        if entry is None or entry.status != "archived" or not entry.sha256:
            return None
        return entry.sha256

    def body_path_for(
        self,
        *,
        category: RawDataCategory,
        params: dict[str, Any],
        content_type: str | None = None,
    ) -> Path:
        """Return the target payload file path for ``category`` and ``params``."""
        storage_key = self.build_key(category, params)
        extension = self._resolve_extension(category, content_type)
        return (self.archive_dir / storage_key).with_suffix(extension)

    def save(
        self,
        *,
        document: HttpDocument,
        category: RawDataCategory,
        params: dict[str, Any] | None = None,
        write_sidecar: bool = True,
        fsync: bool = False,
    ) -> tuple[Path | None, str]:
        """Store a successful HTTP document atomically, skipping rewrite if SHA-256 is unchanged."""
        if not 200 <= document.status_code < 300 or document.status_code == 204:
            return None, ""

        resolved_params = params or {}
        storage_key = document.storage_key(category, resolved_params)
        path = self.archive_dir / storage_key
        extension = self._resolve_extension(category, document.content_type)
        body_path = path.with_suffix(extension)
        sha256 = hashlib.sha256(document.body).hexdigest()

        existing = self.index.get(storage_key)
        unchanged_on_disk = (
            existing is not None
            and existing.status == "archived"
            and existing.sha256 == sha256
            and existing.body_file == body_path.name
            and body_path.is_file()
        )

        if not unchanged_on_disk:
            self._atomic_write(body_path, document.body, fsync=fsync)

        if write_sidecar and not unchanged_on_disk:
            metadata = {
                "url": document.url,
                "status_code": document.status_code,
                "content_type": document.content_type,
                "etag": document.etag,
                "params": document.params,
                "last_modified": document.last_modified,
                "body_file": body_path.name,
                "body_size": len(document.body),
                "body_sha256": sha256,
            }
            self._atomic_write(
                path.with_suffix(".json"),
                json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"),
                fsync=fsync,
            )

        self.index.upsert(
            storage_key=storage_key,
            category=category.value,
            status="archived",
            body_file=body_path.name,
            body_size=len(document.body),
            sha256=sha256,
            content_type=document.content_type,
            url=document.url,
            params=dict(document.params),
            etag=document.etag,
            last_modified=document.last_modified,
            status_code=document.status_code,
        )
        return body_path, sha256

    def record_status(
        self,
        *,
        category: RawDataCategory,
        params: dict[str, Any],
        status: str,
        url: str = "",
        status_code: int = 0,
    ) -> None:
        """Record a non-archived outcome (e.g. ``not_found``, ``blank_template``) in the index."""
        storage_key = self.build_key(category, params)
        self.index.upsert(
            storage_key=storage_key,
            category=category.value,
            status=status,
            url=url,
            params=params,
            status_code=status_code,
        )

    def load(self, *, category: RawDataCategory, params: dict[str, Any]) -> HttpDocument | None:
        """Load an archived ``HttpDocument`` using the fast SQLite index or legacy ``.json``."""
        storage_key = self.build_key(category, params)
        entry = self.index.get(storage_key)
        if entry is None:
            entry = self._backfill_from_legacy_sidecar(storage_key=storage_key, category=category)
        if entry is None or entry.status != "archived" or not entry.body_file:
            return None

        body_path = (self.archive_dir / storage_key).with_name(entry.body_file)
        if not body_path.is_file():
            return None

        body = body_path.read_bytes()
        return HttpDocument(
            url=entry.url,
            body=body,
            status_code=entry.status_code or 200,
            content_type=entry.content_type,
            etag=entry.etag,
            params=entry.params,
            last_modified=entry.last_modified,
        )
