"""Dedicated SQLAlchemy database engine and session management for the archive."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from spyke.infrastructure.storage.models import ArchiveBase, ArchiveSchemaMetaModel

ARCHIVE_SCHEMA_VERSION = "1"


def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.execute("PRAGMA cache_size=-32000;")
        cursor.execute("PRAGMA busy_timeout=30000;")
        cursor.execute("PRAGMA foreign_keys=ON;")
    finally:
        cursor.close()


class ArchiveDatabase:
    """Manages the standalone SQLAlchemy database backing Spyke's raw archive."""

    def __init__(self, url: str) -> None:
        self.url = url
        parsed = make_url(url)
        self._is_sqlite = parsed.get_backend_name() == "sqlite"
        self._db_path: Path | None = None

        connect_args: dict[str, Any] = {}
        if self._is_sqlite:
            connect_args["check_same_thread"] = False
            connect_args["timeout"] = 30.0
            if parsed.database and parsed.database != ":memory:":
                self._db_path = Path(parsed.database).expanduser().resolve()
                self._db_path.parent.mkdir(parents=True, exist_ok=True)

        self.engine: Engine = create_engine(
            url,
            connect_args=connect_args,
            pool_pre_ping=True,
        )
        if self._is_sqlite:
            event.listen(self.engine, "connect", _configure_sqlite_connection)

        self.session_factory: sessionmaker[Session] = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        self._closed = False
        self._init_schema()

    def _init_schema(self) -> None:
        ArchiveBase.metadata.create_all(self.engine)
        with self.begin() as session:
            existing = session.scalar(
                select(ArchiveSchemaMetaModel).where(ArchiveSchemaMetaModel.key == "schema_version")
            )
            if existing is None:
                session.add(
                    ArchiveSchemaMetaModel(
                        key="schema_version",
                        value=ARCHIVE_SCHEMA_VERSION,
                        updated_at=datetime.now(UTC),
                    )
                )

    @contextmanager
    def session(self) -> Generator[Session]:
        """Yield a read/write SQLAlchemy session closed cleanly on exit."""
        session = self.session_factory()
        try:
            yield session
        finally:
            session.close()

    @contextmanager
    def begin(self) -> Generator[Session]:
        """Yield a transactional session that commits on success and rolls back on error."""
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def db_file_path(self) -> Path | None:
        """Return the resolved SQLite database file path if file-backed."""
        return self._db_path

    def db_file_size(self) -> int:
        """Return total size in bytes of the database file (including WAL/SHM if present)."""
        if self._db_path is None or not self._db_path.exists():
            return 0
        total = self._db_path.stat().st_size
        for suffix in ("-wal", "-shm"):
            side = Path(f"{self._db_path}{suffix}")
            if side.exists():
                total += side.stat().st_size
        return total

    def get_schema_version(self) -> str | None:
        """Return the recorded archive schema version."""
        with self.session() as session:
            return session.scalar(
                select(ArchiveSchemaMetaModel.value).where(ArchiveSchemaMetaModel.key == "schema_version")
            )

    def get_journal_mode(self) -> str:
        """Return the active SQLite journal mode (or backend name)."""
        if not self._is_sqlite:
            return make_url(self.url).get_backend_name()
        with self.engine.connect() as conn:
            result = conn.execute(text("PRAGMA journal_mode;")).scalar()
            return str(result or "unknown")

    def integrity_check(self) -> list[str]:
        """Run SQLite ``PRAGMA integrity_check`` and return the diagnostic messages."""
        if not self._is_sqlite:
            return ["ok"]
        with self.engine.connect() as conn:
            rows = conn.execute(text("PRAGMA integrity_check;")).scalars().all()
            return [str(row) for row in rows]

    def checkpoint(self) -> None:
        """Flush and truncate the SQLite WAL file."""
        if not self._is_sqlite:
            return
        with self.engine.connect() as conn:
            conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE);"))

    def vacuum(self) -> tuple[int, int]:
        """Checkpoint WAL, run ``VACUUM`` + ``ANALYZE``, and return ``(size_before, size_after)``."""
        size_before = self.db_file_size()
        if self._is_sqlite:
            self.checkpoint()
            with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text("VACUUM;"))
                conn.execute(text("ANALYZE;"))
            self.checkpoint()
        size_after = self.db_file_size()
        return size_before, size_after

    def reset_schema(self) -> None:
        """Drop and recreate all archive tables cleanly."""
        ArchiveBase.metadata.drop_all(self.engine)
        self._init_schema()

    def close(self) -> None:
        """Idempotently dispose the underlying SQLAlchemy engine."""
        if not self._closed:
            self.engine.dispose()
            self._closed = True
