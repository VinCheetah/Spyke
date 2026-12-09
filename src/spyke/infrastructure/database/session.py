"""Database engine, SQLite WAL/pragma tuning, and session management for Spyke."""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import TracebackType
from typing import Any

from sqlalchemy import create_engine, delete, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import InstrumentedAttribute, sessionmaker
from sqlalchemy.orm import Session as SQLAlchemySession

from spyke.config import settings
from spyke.infrastructure.database.models.base import Base

Session = SQLAlchemySession

# Stay safely below SQLite's bind-parameter limits (999 on older builds, 32766 on >=3.32)
# as well as PostgreSQL's 65535 wire-protocol parameter cap.
DEFAULT_IN_CHUNK_SIZE = 500

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def chunked[T](items: Iterable[T], size: int = DEFAULT_IN_CHUNK_SIZE) -> Iterator[list[T]]:
    """Yield lists of at most ``size`` elements to keep SQL ``IN (...)`` clauses bounded."""
    if size <= 0:
        raise ValueError("chunk size must be positive")
    batch: list[T] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def delete_in_chunks(
    session: SQLAlchemySession,
    model: type[Any],
    column: InstrumentedAttribute[Any],
    ids: Iterable[Any],
    *,
    chunk_size: int = DEFAULT_IN_CHUNK_SIZE,
) -> None:
    """Delete rows matching ``column IN ids`` in bounded parameter batches."""
    for chunk in chunked(ids, size=chunk_size):
        session.execute(delete(model).where(column.in_(chunk)))


def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
    """Apply high-throughput SQLite WAL pragmas and enforce foreign keys."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA wal_autocheckpoint=1000;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.execute("PRAGMA cache_size=-64000;")
        cursor.execute("PRAGMA mmap_size=268435456;")
        cursor.execute("PRAGMA busy_timeout=30000;")
        cursor.execute("PRAGMA foreign_keys=ON;")
    finally:
        cursor.close()


def database_url() -> str:
    """Return the configured main database URL."""
    return os.getenv("SPYKE_DATABASE_URL") or settings.database_url


def create_database_engine(url: str | None = None) -> Engine:
    """Create a SQLAlchemy engine with tuned connection settings."""
    target_url = url or database_url()
    parsed = make_url(target_url)
    is_sqlite = parsed.get_backend_name() == "sqlite"

    connect_args: dict[str, Any] = {}
    if is_sqlite:
        connect_args["check_same_thread"] = False
        connect_args["timeout"] = 30.0
        if parsed.database and parsed.database != ":memory:" and not parsed.database.startswith("file:"):
            Path(parsed.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(target_url, connect_args=connect_args, pool_pre_ping=True)
    if is_sqlite:
        event.listen(engine, "connect", _configure_sqlite_connection)
    return engine


def init_database(engine: Engine | None = None) -> Engine:
    """Ensure all canonical tables exist in the target database."""
    import spyke.infrastructure.database.models  # noqa: F401  # pyright: ignore[reportUnusedImport]

    target = engine or get_engine()
    Base.metadata.create_all(target)
    return target


def checkpoint_database(engine: Engine | None = None) -> None:
    """Flush and truncate the SQLite WAL file (no-op on non-SQLite backends)."""
    target = engine or get_engine()
    if target.dialect.name != "sqlite":
        return
    with target.connect() as conn:
        conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE);"))


def vacuum_database(engine: Engine | None = None) -> None:
    """Checkpoint WAL, run ``VACUUM`` and ``ANALYZE`` on SQLite (``ANALYZE`` on PostgreSQL)."""
    target = engine or get_engine()
    if target.dialect.name == "sqlite":
        checkpoint_database(target)
        with target.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("VACUUM;"))
            conn.execute(text("ANALYZE;"))
        checkpoint_database(target)
    else:
        with target.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("ANALYZE;"))


def reset_database(engine: Engine | None = None) -> Engine:
    """Drop and recreate all canonical tables cleanly."""
    import spyke.infrastructure.database.models  # noqa: F401  # pyright: ignore[reportUnusedImport]

    target = engine or get_engine()
    Base.metadata.drop_all(target)
    Base.metadata.create_all(target)
    return target


def get_engine(url: str | None = None) -> Engine:
    """Return a lazily created singleton engine, or build one for a custom URL."""
    global _engine

    if url is not None:
        return create_database_engine(url)

    if _engine is None:
        _engine = create_database_engine()

    return _engine


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Return the configured SQLAlchemy session factory."""
    global _SessionLocal

    if engine is not None:
        return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

    return _SessionLocal


def session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Compatibility wrapper for the session factory."""
    return get_session_factory(engine)


class DatabaseSession:
    """Context manager that yields a SQLAlchemy session."""

    def __init__(self, engine: Engine | None = None, *, ensure_schema: bool = False):
        if ensure_schema:
            init_database(engine)
        self.session = get_session_factory(engine)()

    def __enter__(self) -> Session:
        return self.session

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self.session.rollback()
        self.session.close()
