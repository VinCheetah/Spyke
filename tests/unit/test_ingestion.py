"""Integration tests for the end-to-end bulk database ingestion pipeline."""

from __future__ import annotations

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, MatchStatus, RoleReferee, Side
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import (
    ClubModel,
    EntityModel,
    MatchModel,
    MatchPlayerModel,
    MatchRefereeModel,
    MatchSetModel,
    PersonModel,
    PoolModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    VenueModel,
)
from spyke.infrastructure.ffvb.dto import (
    ClubRecord,
    CoachRecord,
    CompetitionRecord,
    EntityRecord,
    FdmeRecord,
    MatchRecord,
    PlayerRecord,
    PouleRecord,
    RefereeRecord,
    ReplacementRecord,
    SetRecord,
    TeamDataRecord,
    TeamRecord,
    TeamSetDataRecord,
    TimeoutRecord,
    VenueRecord,
)


def _build_sample_dataset() -> IngestionDataset:
    s25 = Season(2025)
    entities = [
        EntityRecord(
            code_ffvb="LIRA",
            name="AUVERGNE-RHÔNE-ALPES",
            entity_type=Echelon.REGIONAL,
            num_ffvb="33",
            children_codes=["069"],
        ),
        EntityRecord(
            code_ffvb="PTRA69",
            name="RHÔNE MÉTROPOLE DE LYON",
            entity_type=Echelon.DEPARTEMENTAL,
            num_ffvb="069",
            parents_code=["33"],
        ),
    ]
    clubs = [
        ClubRecord(
            code_ffvb="0690044",
            name="VOLLEY VAL DE SAONE",
            league_code="33",
            committee_code="069",
            headquarters_address=["MAIRIE", "1 RUE DE LA REPUBLIQUE", "69250 MONTANAY"],
            colors="MARINE / JAUNE",
        ),
        ClubRecord(
            code_ffvb="0695668",
            name="VBALL BRON LYON",
            league_code="33",
            committee_code="069",
            headquarters_address=["44 RUE JEAN BOUIN", "69500 BRON"],
        ),
    ]
    competitions = [
        CompetitionRecord(
            name="SENIORS MASCULINS",
            entity_code="PTRA69",
            season_start=2025,
            pools=[PouleRecord(name="SMA SENIORS MASCULINS D1", code="SMA")],
        )
    ]
    teams = [
        TeamRecord(
            club_code="0690044",
            name="VOLLEY VAL DE SAONE",
            entity_code="PTRA69",
            poule_code="SMA",
            coach="COACH PRINCIPAL",
            venues=[VenueRecord(name="SALLE DES SPORTS", address=["671 ROUTE DES ECHETS"], city="69250 MONTANAY")],
        )
    ]
    matches = [
        MatchRecord(
            code="SMAA001",
            entity="PTRA69",
            season=s25,
            a_team="VV SAONE 1",
            b_team="VBALL 1",
            a_club_code="0690044",
            b_club_code="0695668",
            score=("3", "P"),
            sets=[(25, 0), (25, 0), (25, 0)],
            date="2025-11-15",
            time="20:00",
            journee="01",
            venue="SALLE DES SPORTS",
            referees=[
                RefereeRecord(
                    licence="1111111", name="ARB UN", entity="ARA", department="Rhône", role=RoleReferee.PREMIER
                )
            ],
        ),
        MatchRecord(
            code="SMAA002",
            entity="PTRA69",
            season=s25,
            a_team="VV SAONE 1",
            b_team="xxxxx",
            a_club_code="0690044",
            b_club_code=None,
            date="2025-11-22",
            time="00:00",
            journee="02",
        ),
    ]
    fdme = FdmeRecord(
        code="SMAA001",
        entity="PTRA69",
        season=s25,
        date="2025-11-15",
        time="20:00",
        venue="SALLE DES SPORTS",
        city="MONTANAY",
        played=True,
        forfeit=False,
        home_sets=3,
        away_sets=1,
        start_time="20:02",
        end_time="21:35",
        total_duration_minutes=93,
        team_data=[
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=True,
                team_name="VV SAONE 1",
                players=[
                    PlayerRecord(name="DUPONT LEO", jersey="04", licence="2222222", is_captain=True),
                    PlayerRecord(name="REMPLACANT TOM", jersey="09", licence="3333333"),
                ],
                coaches=[CoachRecord(role="EA", name="COACH PRINCIPAL", licence="1111111")],
                total_timeouts=1,
                total_replacements=1,
            ),
            TeamDataRecord(
                is_A_team=True,
                is_Left_team=False,
                team_name="VBALL 1",
                players=[PlayerRecord(name="MARTIN PAUL", jersey="07", licence="4444444", is_captain=True)],
                total_timeouts=0,
                total_replacements=0,
            ),
        ],
        sets=[
            SetRecord(
                number=1,
                score=(25, 20),
                first_serving_side=Side.HOME,
                begin_time="20:02",
                end_time="20:26",
                duration_minutes=24,
                left_team_data=TeamSetDataRecord(
                    is_A_team=False,
                    formation={1: "04"},
                    points=25,
                    won=True,
                    timeouts=[TimeoutRecord(12, 10)],
                    replacements=[ReplacementRecord("09", "04", 1, 18, 15, True)],
                    services={1: [5, 14, 25]},
                ),
                right_team_data=TeamSetDataRecord(is_A_team=True, formation={1: "07"}, points=20, won=False),
            ),
        ],
        referees=[
            RefereeRecord(licence="1111111", name="ARB UN", entity="ARA", role=RoleReferee.PREMIER),
            RefereeRecord(licence="5555555", name="ARB DEUX", entity="ARA", role=RoleReferee.SECOND),
        ],
    )
    return IngestionDataset(
        entities=entities,
        clubs=clubs,
        competitions=competitions,
        teams=teams,
        matches=matches,
        fdmes={("2025/2026", "PTRA69", "SMAA001"): fdme},
    )


def test_ingestion_pipeline_is_accurate_and_idempotent() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    dataset = _build_sample_dataset()
    with Session(engine) as session:
        service = SpykeIngestionService(session)
        r1 = service.ingest(dataset, import_type="test")
        assert r1.counts["matches"] == 2

        # Run a second time to verify idempotency
        service.ingest(dataset, import_type="test")

        assert session.scalar(select(func.count(EntityModel.id))) == 2
        ptra69 = session.scalar(select(EntityModel).where(EntityModel.code_ffvb == "PTRA69"))
        lira = session.scalar(select(EntityModel).where(EntityModel.code_ffvb == "LIRA"))
        assert ptra69 is not None and lira is not None and ptra69.parent_id == lira.id

        assert session.scalar(select(func.count(ClubModel.id))) == 2
        assert session.scalar(select(func.count(PoolModel.id))) == 1
        assert session.scalar(select(func.count(VenueModel.id))) == 1
        assert session.scalar(select(func.count(TeamSeasonModel.id))) == 2  # 'xxxxx' is NOT a team

        # Person 1111111 appeared as referee AND coach -> deduplicated into 1 Person row!
        assert session.scalar(select(func.count(PersonModel.id))) == 5
        assert session.scalar(select(func.count(MatchModel.id))) == 2

        m1 = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA001"))
        m2 = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA002"))
        assert m1 is not None and m2 is not None
        assert m1.status == MatchStatus.PENALTY
        assert m1.calendar_result == "3/P"
        assert m1.home_sets == 3 and m1.away_sets == 0
        assert m1.home_total_points == 25 and m1.away_total_points == 20
        assert m1.home_team_is_a is False
        assert m2.status == MatchStatus.EXEMPT and m2.away_team_id is None

        assert session.scalar(select(func.count(MatchSetModel.id))) == 1
        assert session.scalar(select(func.count(MatchPlayerModel.id))) == 3
        assert session.scalar(select(func.count(MatchRefereeModel.id))) == 2

        ts_stats = session.scalars(select(TeamSeasonStatisticsModel)).all()
        assert len(ts_stats) == 2


def test_incremental_ingestion_preserves_existing_fdme_and_reports_stage_starts() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    full_ds = _build_sample_dataset()
    # Add a third match in a second pool so incremental ingestion exercises a strict subset of matches
    s25 = Season(2025)
    full_ds.competitions[0].pools.append(PouleRecord(name="SFA POULE A", code="SFA"))
    full_ds.matches.append(
        MatchRecord(
            code="SFAA001",
            entity="PTRA69",
            season=s25,
            a_team="VV SAONE F",
            b_team="VBALL F",
            a_club_code="0690044",
            b_club_code="0695668",
            score=("3", "1"),
            sets=[(25, 20), (20, 25), (25, 19), (25, 17)],
            date="2025-11-16",
            time="16:00",
            journee="01",
        )
    )

    started_stages: list[str] = []
    finished_stages: list[str] = []

    with Session(engine) as session:
        service = SpykeIngestionService(session)
        service.ingest(
            full_ds,
            import_type="full",
            on_stage_start=started_stages.append,
            on_stage=lambda name, _cnt, _dur: finished_stages.append(name),
        )
        assert started_stages == finished_stages
        assert started_stages[-2:] == ["match_details", "statistics"]

        m1 = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA001"))
        assert m1 is not None and m1.has_fdme is True
        players_before = session.scalar(select(func.count(MatchPlayerModel.id)))
        assert players_before == 3

        # Simulate a calendar-only / --limit / --skip-fdme re-import touching SMAA001 without FDME + updating SFAA001
        partial_ds = IngestionDataset(
            entities=full_ds.entities,
            clubs=full_ds.clubs,
            competitions=full_ds.competitions,
            teams=full_ds.teams,
            matches=[full_ds.matches[0], full_ds.matches[2]],
            fdmes={},
        )
        service.ingest(partial_ds, import_type="partial")

        m1_after = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA001"))
        assert m1_after is not None
        assert m1_after.has_fdme is True
        assert m1_after.home_sets == 3
        assert m1_after.away_sets == 0
        assert session.scalar(select(func.count(MatchPlayerModel.id))) == 3

        # Incremental statistics kept all 4 team_seasons (2 in SMA, 2 in SFA) intact
        ts_stats = session.scalars(select(TeamSeasonStatisticsModel)).all()
        assert len(ts_stats) == 4
