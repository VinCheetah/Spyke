"""High-speed SQLite WAL index for Spyke's raw document archive."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast


@dataclass(frozen=True, slots=True)
class ArchiveEntry:
    """Indexed metadata for one archived or attempted document."""

    storage_key: str
    category: str
    status: str
    body_file: str
    body_size: int
    sha256: str
    content_type: str | None
    url: str
    params: dict[str, Any]
    etag: str | None
    last_modified: str | None
    status_code: int
    updated_at: float


class ArchiveIndex:
    """SQLite WAL index with O(1) in-memory cache of archived storage keys."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            autocommit=True,
            check_same_thread=False,
        )
        self._archived_sizes: dict[str, int] = {}
        self._init_schema()

    def _init_schema(self) -> None:
        assert self._conn is not None
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA temp_store=MEMORY;")
            self._conn.execute("PRAGMA cache_size=-32000;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS archive_entries (
                    storage_key TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL,
                    body_file TEXT NOT NULL DEFAULT '',
                    body_size INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    content_type TEXT,
                    url TEXT NOT NULL DEFAULT '',
                    params_json TEXT NOT NULL DEFAULT '{}',
                    etag TEXT,
                    last_modified TEXT,
                    status_code INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_archive_category_status ON archive_entries(category, status);"
            )
            cursor = self._conn.execute(
                "SELECT storage_key, body_size FROM archive_entries WHERE status = 'archived';"
            )
            self._archived_sizes = {str(row[0]): int(row[1]) for row in cursor.fetchall()}

    def has_archived(self, storage_key: str) -> bool:
        """Return True in O(1) if ``storage_key`` is indexed as ``archived``."""
        return storage_key in self._archived_sizes

    def get_archived_size(self, storage_key: str) -> int | None:
        """Return the cached byte size in O(1) if ``storage_key`` is archived."""
        return self._archived_sizes.get(storage_key)

    def get(self, storage_key: str) -> ArchiveEntry | None:
        """Fetch full indexed metadata for ``storage_key`` if present."""
        if self._conn is None:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT storage_key, category, status, body_file, body_size, sha256,
                       content_type, url, params_json, etag, last_modified, status_code, updated_at
                FROM archive_entries
                WHERE storage_key = ?
                """,
                (storage_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            raw_params: object = json.loads(row[8]) if row[8] else {}
        except json.JSONDecodeError:
            raw_params = {}
        params: dict[str, Any] = (
            {str(k): v for k, v in cast(dict[object, object], raw_params).items()}
            if isinstance(raw_params, dict)
            else {}
        )
        return ArchiveEntry(
            storage_key=str(row[0]),
            category=str(row[1]),
            status=str(row[2]),
            body_file=str(row[3]),
            body_size=int(row[4]),
            sha256=str(row[5]),
            content_type=str(row[6]) if row[6] is not None else None,
            url=str(row[7]),
            params=params,
            etag=str(row[9]) if row[9] is not None else None,
            last_modified=str(row[10]) if row[10] is not None else None,
            status_code=int(row[11]),
            updated_at=float(row[12]),
        )

    def upsert(
        self,
        *,
        storage_key: str,
        category: str,
        status: str,
        body_file: str = "",
        body_size: int = 0,
        sha256: str = "",
        content_type: str | None = None,
        url: str = "",
        params: dict[str, Any] | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        status_code: int = 0,
    ) -> None:
        """Insert or update an entry in the SQLite index and in-memory set."""
        if self._conn is None:
            return
        now = time.time()
        params_json = json.dumps(params or {}, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO archive_entries (
                    storage_key, category, status, body_file, body_size, sha256,
                    content_type, url, params_json, etag, last_modified, status_code, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(storage_key) DO UPDATE SET
                    category = excluded.category,
                    status = excluded.status,
                    body_file = excluded.body_file,
                    body_size = excluded.body_size,
                    sha256 = excluded.sha256,
                    content_type = excluded.content_type,
                    url = excluded.url,
                    params_json = excluded.params_json,
                    etag = excluded.etag,
                    last_modified = excluded.last_modified,
                    status_code = excluded.status_code,
                    updated_at = excluded.updated_at;
                """,
                (
                    storage_key,
                    category,
                    status,
                    body_file,
                    body_size,
                    sha256,
                    content_type,
                    url,
                    params_json,
                    etag,
                    last_modified,
                    status_code,
                    now,
                ),
            )
            if status == "archived":
                self._archived_sizes[storage_key] = body_size
            else:
                self._archived_sizes.pop(storage_key, None)

    def get_stats(self, category: str | None = None) -> dict[str, int]:
        """Return counts grouped by status, optionally filtered by category."""
        if self._conn is None:
            return {}
        with self._lock:
            if category is not None:
                cursor = self._conn.execute(
                    "SELECT status, COUNT(*) FROM archive_entries WHERE category = ? GROUP BY status",
                    (category,),
                )
            else:
                cursor = self._conn.execute(
                    "SELECT status, COUNT(*) FROM archive_entries GROUP BY status"
                )
            return {str(row[0]): int(row[1]) for row in cursor.fetchall()}

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
