import pytest
from sqlalchemy import Integer, create_engine, insert, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from spyke.infrastructure.database import session as database_session


class _TempBase(DeclarativeBase):
    pass


class _DummyRow(_TempBase):
    __tablename__ = "dummy_rows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


def test_database_session_factory_and_context_manager_work() -> None:
    factory = database_session.get_session_factory()
    assert callable(factory)

    db = database_session.DatabaseSession()
    session = db.__enter__()
    try:
        assert isinstance(session, Session)
        assert session.bind is not None
        assert session.execute(select(1)).scalar_one() == 1
    finally:
        db.__exit__(None, None, None)


def test_chunked_and_delete_in_chunks_handle_above_sqlite_variable_limit() -> None:
    empty_items: list[int] = []
    assert list(database_session.chunked(empty_items, 500)) == []
    assert list(database_session.chunked({1, 2, 3, 4, 5}, 2)) == [[1, 2], [3, 4], [5]]
    with pytest.raises(ValueError, match="positive"):
        list(database_session.chunked([1], 0))

    engine = create_engine("sqlite:///:memory:")
    _TempBase.metadata.create_all(engine)
    with Session(engine) as session:
        session.execute(insert(_DummyRow), [{"id": i} for i in range(1, 40_006)])
        session.commit()

        # 40,000 IDs exceeds SQLite's 32,766 SQLITE_MAX_VARIABLE_NUMBER; must succeed cleanly.
        database_session.delete_in_chunks(session, _DummyRow, _DummyRow.id, range(1, 40_001))
        session.commit()

        remaining = list(session.scalars(select(_DummyRow.id).order_by(_DummyRow.id)).all())
        assert remaining == [40_001, 40_002, 40_003, 40_004, 40_005]
    engine.dispose()
