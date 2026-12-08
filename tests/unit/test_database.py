from datetime import UTC, date, datetime, time
from pathlib import Path

from alembic import command
from alembic.config import Config
from pytest import MonkeyPatch
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from spyke.domain.enums import Category, Division, Echelon, Gender, MatchStatus, PlayFormat, PlayVariant, Side
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    EntityModel,
    MatchModel,
    MatchPlayerModel,
    MatchSetModel,
    PersonModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
    VenueModel,
)


def test_schema_can_be_created_and_relations_persist_on_sqlite() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        season = SeasonModel(
            start_year=2025,
            code="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 8, 31),
        )
        entity = EntityModel(name="Ligue test", code_ffvb="TEST", echelon=Echelon.REGIONAL)
        club = ClubModel(name="Club test", code_ffvb="0123456", league=entity)
        competition = CompetitionModel(
            season=season,
            organizer=entity,
            name="R1 masculine",
            normalized_name="R1 MASCULINE",
            echelon=Echelon.REGIONAL,
        )
        pool = PoolModel(
            competition=competition,
            season=season,
            organizer=entity,
            code="R1M",
            name="R1M POULE A",
            gender=Gender.MASCULIN,
            category=Category.SENIOR,
            echelon=Echelon.REGIONAL,
            division=Division.REGIONALE_1,
            play_format=PlayFormat.SIX_VS_SIX,
            play_variant=PlayVariant.STANDARD,
        )
        home = TeamSeasonModel(
            season=season,
            competition=competition,
            pool=pool,
            club=club,
            name="Club A",
            normalized_name="CLUB A",
        )
        away = TeamSeasonModel(
            season=season,
            competition=competition,
            pool=pool,
            club=club,
            name="Club B",
            normalized_name="CLUB B",
        )
        venue = VenueModel(
            name="Gymnase",
            normalized_name="GYMNASE",
            city="Lyon",
            normalized_city="LYON",
            latitude=45.76,
            longitude=4.83,
        )
        person = PersonModel(licence="2597074", full_name="DUPONT JEAN", normalized_name="DUPONT JEAN")
        match = MatchModel(
            code="R1MA001",
            season=season,
            organizer=entity,
            competition=competition,
            pool=pool,
            venue=venue,
            home_team=home,
            away_team=away,
            scheduled_date=date(2026, 1, 10),
            scheduled_time=time(20, 0),
            scheduled_at=datetime(2026, 1, 10, 19, tzinfo=UTC),
            status=MatchStatus.PLAYED,
            home_sets=3,
            away_sets=1,
            sets=[MatchSetModel(number=1, home_score=25, away_score=20, winner_side=Side.HOME)],
        )
        session.add_all([person, match])
        session.flush()
        session.add(
            MatchPlayerModel(
                match_id=match.id,
                team_season_id=home.id,
                person_id=person.id,
                side=Side.HOME,
                jersey=7,
                is_captain=True,
            )
        )
        session.commit()

        stored = session.scalar(select(MatchModel).where(MatchModel.code == "R1MA001"))
        assert stored is not None
        assert stored.home_team is not None
        assert stored.home_team.name == "Club A"
        assert stored.sets[0].home_score == 25
        assert stored.players[0].person.full_name == "DUPONT JEAN"


def test_database_constraints_prevent_duplicate_external_codes() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add_all(
            [
                EntityModel(name="A", code_ffvb="DUP", echelon=Echelon.REGIONAL),
                EntityModel(name="B", code_ffvb="DUP", echelon=Echelon.REGIONAL),
            ]
        )
        try:
            session.commit()
        except Exception:
            session.rollback()
            assert session.query(EntityModel).count() == 0
        else:
            raise AssertionError("duplicate FFVB codes must be rejected")


def test_division_enum_values_round_trip_and_migrate_from_legacy_values(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    db_path = tmp_path / "migration_test.db"
    db_url = f"sqlite:///{db_path}"
    monkeypatch.setenv("SPYKE_DATABASE_URL", db_url)

    alembic_cfg = Config("alembic.ini")
    command.upgrade(alembic_cfg, "f1a2b3c4d5e6")

    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO season (id, start_year, code, start_date, end_date) "
                "VALUES (1, 2025, '2025/2026', '2025-09-01', '2026-08-31')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO entity (id, name, code_ffvb, echelon, phones) "
                "VALUES (1, 'Ligue Test', 'LIRA', 'REGIONAL', '[]')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO competition (id, season_id, organizer_id, name, normalized_name, echelon) "
                "VALUES (1, 1, 1, 'Comp Test', 'COMP TEST', 'REGIONAL')"
            )
        )
        for idx, (code, raw_div) in enumerate(
            [("PNM", "PRE_NATIONALE"), ("PRF", "PRE_REGIONALE"), ("UNK", "UNKNOW")],
            start=1,
        ):
            conn.execute(
                text(
                    "INSERT INTO pool (id, competition_id, season_id, organizer_id, code, name, "
                    "gender, category, echelon, division, play_format, play_variant) "
                    "VALUES (:id, 1, 1, 1, :code, :code, 'MASCULIN', 'SENIOR', 'REGIONAL', "
                    ":division, '6x6', 'Standard')"
                ),
                {"id": idx, "code": code, "division": raw_div},
            )

    command.upgrade(alembic_cfg, "head")

    with Session(engine) as session:
        divisions_by_code = {
            p.code: p.division for p in session.scalars(select(PoolModel).order_by(PoolModel.id)).all()
        }
    engine.dispose()

    assert divisions_by_code == {
        "PNM": Division.PRE_NATIONALE,
        "PRF": Division.PRE_REGIONALE,
        "UNK": Division.UNKNOWN,
    }
    assert Division.PRE_NATIONALE.value == "PRE NATIONALE"
    assert Division.PRE_REGIONALE.value == "PRE REGIONALE"
    assert Division.UNKNOWN.value == "UNKNOWN"
