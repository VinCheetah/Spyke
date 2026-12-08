"""Unit and integration tests for match analysis, statistics engine, queries, and CLI."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.application.statistics import (
    StatisticsEngine,
    analyze_match_from_db,
    apply_database_anomaly_fixes,
    get_club_summary,
    get_coach_summary,
    get_competition_summary,
    get_data_anomalies_summary,
    get_entity_summary,
    get_player_summary,
    get_pool_summary,
    get_referee_summary,
    get_team_season_summary,
)
from spyke.cli.app import app
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, MatchStatus, RoleReferee, Side
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    DataAnomalyModel,
    EntityModel,
    MatchModel,
    PersonModel,
    PoolModel,
    TeamSeasonModel,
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


def _build_rich_dataset() -> IngestionDataset:
    s25 = Season(2025)
    entities = [
        EntityRecord(code_ffvb="PTRA69", name="RHONE", entity_type=Echelon.DEPARTEMENTAL, num_ffvb="069"),
    ]
    clubs = [
        ClubRecord(code_ffvb="0690001", name="AS LYON VB", committee_code="069"),
        ClubRecord(code_ffvb="0690002", name="VB BRON", committee_code="069"),
    ]
    competitions = [
        CompetitionRecord(
            name="SENIORS MASCULINS D1",
            entity_code="PTRA69",
            season_start=2025,
            pools=[PouleRecord(name="SMA POULE A", code="SMA")],
        )
    ]
    teams = [
        TeamRecord(
            club_code="0690001",
            name="AS LYON 1",
            entity_code="PTRA69",
            poule_code="SMA",
            venues=[VenueRecord(name="GYMNASE LYON", city="LYON")],
        ),
        TeamRecord(
            club_code="0690002",
            name="VB BRON 1",
            entity_code="PTRA69",
            poule_code="SMA",
            venues=[VenueRecord(name="HALLE BRON", city="BRON")],
        ),
    ]
    matches = [
        MatchRecord(
            code="SMAA001",
            entity="PTRA69",
            season=s25,
            a_team="AS LYON 1",
            b_team="VB BRON 1",
            a_club_code="0690001",
            b_club_code="0690002",
            score=("3", "0"),
            sets=[(25, 18), (25, 20), (25, 15)],
            date="2025-11-10",
            time="20:00",
            journee="01",
        ),
    ]
    # Build deterministic 1-set detailed FDME (or 3-set) for SMAA001
    lyon_players = [
        PlayerRecord(name="CAPITAINE LEO", jersey="01", licence="1000001", is_captain=True),
        PlayerRecord(name="PASSEUR MAX", jersey="02", licence="1000002"),
        PlayerRecord(name="CENTRAL TOM", jersey="03", licence="1000003"),
        PlayerRecord(name="POINTU LUC", jersey="04", licence="1000004"),
        PlayerRecord(name="RECEP SAM", jersey="05", licence="1000005"),
        PlayerRecord(name="RECEP BEN", jersey="06", licence="1000006"),
        PlayerRecord(name="REMPLACANT ZOE", jersey="07", licence="1000007"),
    ]
    bron_players = [
        PlayerRecord(name="BRON UN", jersey="11", licence="2000001", is_captain=True),
        PlayerRecord(name="BRON DEUX", jersey="12", licence="2000002"),
        PlayerRecord(name="BRON TROIS", jersey="13", licence="2000003"),
        PlayerRecord(name="BRON QUATRE", jersey="14", licence="2000004"),
        PlayerRecord(name="BRON CINQ", jersey="15", licence="2000005"),
        PlayerRecord(name="BRON SIX", jersey="16", licence="2000006"),
    ]
    set1 = SetRecord(
        number=1,
        score=(25, 18),
        first_serving_side=Side.HOME,
        begin_time="20:00",
        end_time="20:24",
        duration_minutes=24,
        left_team_data=TeamSetDataRecord(
            is_A_team=True,
            formation={1: "01", 2: "02", 3: "03", 4: "04", 5: "05", 6: "06"},
            first_server=True,
            points=25,
            won=True,
            services={1: [3, 12], 2: [5, 15], 3: [7, 18], 4: [8, 21], 5: [9, 25], 6: [11]},
            replacements=[ReplacementRecord("07", "05", 5, 18, 14, False)],
            timeouts=[TimeoutRecord(12, 11)],
        ),
        right_team_data=TeamSetDataRecord(
            is_A_team=False,
            formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
            first_server=False,
            had_initial_x=True,
            points=18,
            won=False,
            services={2: [2, 11], 3: [4, 13], 4: [6, 14], 5: [7, 18], 6: [9], 1: [10]},
            timeouts=[TimeoutRecord(14, 19)],
        ),
    )
    set2 = SetRecord(
        number=2,
        score=(25, 20),
        first_serving_side=Side.AWAY,
        begin_time="20:27",
        end_time="20:52",
        duration_minutes=25,
        left_team_data=TeamSetDataRecord(
            is_A_team=True,
            formation={1: "01", 2: "02", 3: "03", 4: "04", 5: "05", 6: "06"},
            first_server=False,
            had_initial_x=True,
            points=25,
            won=True,
            services={2: [2, 15], 3: [5, 18], 4: [8, 20], 5: [10, 22], 6: [11, 25], 1: [14]},
        ),
        right_team_data=TeamSetDataRecord(
            is_A_team=False,
            formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
            first_server=True,
            points=20,
            won=False,
            services={1: [1, 10], 2: [3, 13], 3: [5, 15], 4: [6, 17], 5: [8, 20], 6: [9]},
        ),
    )
    set3 = SetRecord(
        number=3,
        score=(25, 15),
        first_serving_side=Side.HOME,
        begin_time="20:55",
        end_time="21:15",
        duration_minutes=20,
        left_team_data=TeamSetDataRecord(
            is_A_team=True,
            formation={1: "01", 2: "02", 3: "03", 4: "04", 5: "05", 6: "06"},
            first_server=True,
            points=25,
            won=True,
            services={1: [4, 15], 2: [7, 18], 3: [9, 20], 4: [10, 22], 5: [12, 25], 6: [13]},
        ),
        right_team_data=TeamSetDataRecord(
            is_A_team=False,
            formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
            first_server=False,
            had_initial_x=True,
            points=15,
            won=False,
            services={2: [1, 10], 3: [3, 12], 4: [5, 13], 5: [7, 15], 6: [8], 1: [9]},
        ),
    )
    fdme = FdmeRecord(
        code="SMAA001",
        entity="PTRA69",
        season=s25,
        date="2025-11-10",
        time="20:00",
        played=True,
        home_sets=3,
        away_sets=0,
        start_time="20:00",
        end_time="21:15",
        total_duration_minutes=69,
        team_data=[
            TeamDataRecord(
                is_A_team=True,
                is_Left_team=True,
                team_name="AS LYON 1",
                players=lyon_players,
                coaches=[CoachRecord(role="EA", name="COACH LYON", licence="9000001")],
                total_timeouts=1,
                total_replacements=1,
            ),
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=False,
                team_name="VB BRON 1",
                players=bron_players,
                coaches=[CoachRecord(role="EA", name="COACH BRON", licence="9000002")],
                total_timeouts=1,
                total_replacements=0,
            ),
        ],
        sets=[set1, set2, set3],
        referees=[
            RefereeRecord(licence="8000001", name="ARBITRE UN", entity="LIRA", role=RoleReferee.PREMIER),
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


def test_full_and_incremental_statistics_parity_and_queries() -> None:
    """Verify full computation, incremental scope parity, and all entity query summaries."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        SpykeIngestionService(session).ingest(_build_rich_dataset(), import_type="test")
        session.commit()

        match = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA001"))
        assert match is not None

        an = analyze_match_from_db(session, match)
        assert an.all_timelines_valid is True
        assert an.home_team.break_points > 0
        assert an.home_team.max_service_run >= 4

        # Player #05 ("RECEP SAM") started all 3 sets; subbed out in set 1 at 18:14 before 2nd turn of P5!
        sam = session.scalar(select(PersonModel).where(PersonModel.licence == "1000005"))
        zoe = session.scalar(select(PersonModel).where(PersonModel.licence == "1000007"))
        assert sam is not None and zoe is not None

        sam_sum = get_player_summary(session, sam.id)
        zoe_sum = get_player_summary(session, zoe.id)
        assert sam_sum["career"]["sets_started"] == 3
        assert zoe_sum["career"]["sets_subbed_in"] == 1
        # In Set 1, Zoe subbed in at 18:14 and served P5 turn 2 from 22 -> 25 (3 BP!)
        assert zoe_sum["career"]["points_won_serving"] >= 2

        coach = session.scalar(select(PersonModel).where(PersonModel.licence == "9000001"))
        assert coach is not None
        coach_sum = get_coach_summary(session, coach.id)
        assert coach_sum["career"]["wins"] == 1
        assert coach_sum["career"]["timeouts_called"] == 1

        ref = session.scalar(select(PersonModel).where(PersonModel.licence == "8000001"))
        assert ref is not None
        ref_sum = get_referee_summary(session, ref.id)
        assert ref_sum["career"]["matches_officiated"] == 1
        assert ref_sum["career"]["matches_first_ref"] == 1

        pool = session.scalar(select(PoolModel).where(PoolModel.code == "SMA"))
        assert pool is not None
        pool_sum = get_pool_summary(session, pool.id)
        assert pool_sum["stats"]["matches_played"] == 1
        assert pool_sum["standings"][0]["ranking_points"] == 3

        comp = session.scalar(select(CompetitionModel))
        assert comp is not None
        assert get_competition_summary(session, comp.id)["stats"]["unique_players"] == 13

        ent = session.scalar(select(EntityModel))
        assert ent is not None
        assert get_entity_summary(session, ent.id)["overall"]["matches_played"] == 1

        club = session.scalar(select(ClubModel).where(ClubModel.code_ffvb == "0690001"))
        assert club is not None
        assert get_club_summary(session, club.id)["overall"]["wins"] == 1

        ts = session.scalar(select(TeamSeasonModel).where(TeamSeasonModel.name == "AS LYON 1"))
        assert ts is not None
        assert get_team_season_summary(session, ts.id)["season_stats"]["metrics"]["ranking_points"] == 3

        # Incremental recompute must produce identical counts
        inc_report = StatisticsEngine(session).recompute_incremental([match.id])
        assert inc_report.matches_analyzed == 1
        assert get_player_summary(session, sam.id)["career"]["sets_started"] == 3


def test_incremental_statistics_multi_entity_exact_parity() -> None:
    """Verify scoped incremental recompute matches recompute_all across multiple entities and pools."""
    from spyke.infrastructure.database.models.models import (
        ClubSeasonStatisticsModel,
        ClubStatisticsModel,
        CoachCareerStatisticsModel,
        CoachSeasonStatisticsModel,
        CompetitionStatisticsModel,
        EntitySeasonStatisticsModel,
        EntityStatisticsModel,
        PlayerCareerStatisticsModel,
        PlayerSeasonStatisticsModel,
        PoolStatisticsModel,
        RefereeCareerStatisticsModel,
        RefereeSeasonStatisticsModel,
        TeamSeasonStatisticsModel,
        TeamStatisticsModel,
    )

    ds = _build_rich_dataset()
    # Add a second entity/competition/pool/club/match that shares nothing with PTRA69
    s25 = Season(2025)
    ds.entities.append(EntityRecord(code_ffvb="LIRA", name="AURA", entity_type=Echelon.REGIONAL, num_ffvb="33"))
    ds.clubs.extend(
        [
            ClubRecord(code_ffvb="0380001", name="GRENOBLE VB", league_code="33"),
            ClubRecord(code_ffvb="0380002", name="VOIRON VB", league_code="33"),
        ]
    )
    ds.competitions.append(
        CompetitionRecord(
            name="REG 1",
            entity_code="LIRA",
            season_start=2025,
            pools=[PouleRecord(name="R1M POULE B", code="R1M")],
        )
    )
    ds.teams.extend(
        [
            TeamRecord(club_code="0380001", name="GRENOBLE 1", entity_code="LIRA", poule_code="R1M"),
            TeamRecord(club_code="0380002", name="VOIRON 1", entity_code="LIRA", poule_code="R1M"),
        ]
    )
    ds.matches.append(
        MatchRecord(
            code="R1MA001",
            entity="LIRA",
            season=s25,
            a_team="GRENOBLE 1",
            b_team="VOIRON 1",
            a_club_code="0380001",
            b_club_code="0380002",
            score=("3", "1"),
            sets=[(25, 20), (20, 25), (25, 18), (25, 22)],
            date="2025-11-12",
            time="20:30",
            journee="01",
        )
    )

    def _snapshot(sess: Session) -> dict[str, list[str]]:
        import json

        models = (
            TeamSeasonStatisticsModel,
            TeamStatisticsModel,
            PlayerSeasonStatisticsModel,
            PlayerCareerStatisticsModel,
            CoachSeasonStatisticsModel,
            CoachCareerStatisticsModel,
            RefereeSeasonStatisticsModel,
            RefereeCareerStatisticsModel,
            ClubSeasonStatisticsModel,
            ClubStatisticsModel,
            PoolStatisticsModel,
            CompetitionStatisticsModel,
            EntitySeasonStatisticsModel,
            EntityStatisticsModel,
        )
        snap: dict[str, list[str]] = {}
        for m in models:
            rows = sorted(
                json.dumps(
                    {
                        k: v
                        for k, v in vars(obj).items()
                        if not k.startswith("_") and k not in {"id", "computed_at"}
                    },
                    sort_keys=True,
                    default=str,
                )
                for obj in sess.scalars(select(m)).all()
            )
            snap[m.__tablename__] = rows
        return snap

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        SpykeIngestionService(session).ingest(ds, import_type="test")
        session.commit()
        full_snap = _snapshot(session)

        m_ptra = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA001"))
        assert m_ptra is not None
        StatisticsEngine(session).recompute_incremental([m_ptra.id])
        session.commit()
        inc_snap = _snapshot(session)

        assert inc_snap == full_snap


def test_cli_stats_commands(tmp_path: Path) -> None:
    """Verify ``spyke stats`` CLI commands render and emit valid JSON."""
    db_path = tmp_path / "stats_cli.db"
    db_url = f"sqlite:///{db_path}"
    engine = create_engine(db_url)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        SpykeIngestionService(session).ingest(_build_rich_dataset(), import_type="test")
        session.commit()
    engine.dispose()

    runner = CliRunner()
    for args in (
        ["stats", "--url", db_url, "compute", "--json"],
        ["stats", "--url", db_url, "match", "SMAA001", "--timeline"],
        ["stats", "--url", db_url, "match", "SMAA001", "--json"],
        ["stats", "--url", db_url, "player", "1000001", "--json"],
        ["stats", "--url", db_url, "coach", "9000001", "--json"],
        ["stats", "--url", db_url, "referee", "8000001", "--json"],
        ["stats", "--url", db_url, "team", "AS LYON 1", "--json"],
        ["stats", "--url", db_url, "club", "0690001", "--json"],
        ["stats", "--url", db_url, "pool", "SMA", "--json"],
        ["stats", "--url", db_url, "competition", "SENIORS", "--json"],
        ["stats", "--url", db_url, "entity", "PTRA69", "--json"],
        ["stats", "--url", db_url, "anomalies", "--json"],
        ["db", "--url", db_url, "show", "match", "SMAA001"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 0, f"Command {args} failed: {res.output}"


def test_presence_libero_exclusion_clutch_rotations_and_anomalies(tmp_path: Path) -> None:
    """Verify court presence %, libero exclusion, clutch SP/MP, P1..P6 +/-, summary-only guard, and anomaly log."""
    base_ds = _build_rich_dataset()
    # Enrich SMAA001 roster with a Libero (#08) and a DNP bench player (#09)
    fdme1 = base_ds.fdmes[("2025/2026", "PTRA69", "SMAA001")]
    fdme1.team_data[0].players.extend(
        [
            PlayerRecord(name="LIBERO LOU", jersey="08", licence="1000008", is_libero=True),
            PlayerRecord(name="BANC NOE", jersey="09", licence="1000009"),
        ]
    )

    # Add a summary-only match (SMAA002) with FFVB placeholder date "03/01/2000" and fake 0-0 -> 18-0 -> 18-25 set
    sum_set = SetRecord(
        number=1,
        score=(18, 25),
        first_serving_side=Side.HOME,
        duration_minutes=2,
        left_team_data=TeamSetDataRecord(
            is_A_team=True,
            formation={1: "01", 2: "02", 3: "03", 4: "04", 5: "05", 6: "06"},
            first_server=True,
            points=18,
            won=False,
            services={2: [18]},
        ),
        right_team_data=TeamSetDataRecord(
            is_A_team=False,
            formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
            first_server=False,
            had_initial_x=True,
            points=25,
            won=True,
            services={1: [0], 2: [25]},
        ),
    )
    fdme2 = FdmeRecord(
        code="SMAA002",
        entity="PTRA69",
        season=Season(2025),
        date="2000-01-03",
        played=True,
        home_sets=0,
        away_sets=1,
        team_data=[
            TeamDataRecord(
                is_A_team=True,
                is_Left_team=True,
                team_name="AS LYON 1",
                players=fdme1.team_data[0].players,
            ),
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=False,
                team_name="VB BRON 1",
                players=fdme1.team_data[1].players,
            ),
        ],
        sets=[sum_set],
    )
    base_ds.matches.extend(
        [
            MatchRecord(
                code="SMAA002",
                entity="PTRA69",
                season=Season(2025),
                a_team="AS LYON 1",
                b_team="VB BRON 1",
                a_club_code="0690001",
                b_club_code="0690002",
                score=("0", "1"),
                sets=[(18, 25)],
                date="2000-01-03",
                journee="02",
            ),
            MatchRecord(
                code="SMAA003",
                entity="PTRA69",
                season=Season(2025),
                a_team="AS LYON 1",
                b_team="VB BRON 1",
                a_club_code="0690001",
                b_club_code="0690002",
                score=("0", "0"),
                sets=[],
                date="2025-12-01",
                journee="03",
            ),
        ]
    )
    base_ds.fdmes[("2025/2026", "PTRA69", "SMAA002")] = fdme2

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        SpykeIngestionService(session).ingest(base_ds, import_type="test")
        session.commit()

        # SMAA003 (0/0 score) must stay SCHEDULED, never PLAYED
        m3 = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA003"))
        assert m3 is not None
        assert m3.status == MatchStatus.SCHEDULED

        # SMAA002 placeholder date 2000-01-03 was nulled during ingestion
        m2 = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA002"))
        assert m2 is not None
        assert m2.scheduled_date is None

        # SMAA002 summary-only analysis yields NO fake turns/service runs
        an2 = analyze_match_from_db(session, m2)
        assert an2.has_flow_data is False
        assert an2.all_timelines_valid is False
        assert an2.home_team.service_turns == 0
        assert an2.away_team.service_turns == 0
        assert an2.home_team.max_service_run == 0
        assert an2.away_team.max_service_run == 0
        assert any(a.category == "SUMMARY_ONLY_FLOW" for a in an2.anomalies)

        # SMAA001 full analysis verifies clutch SP/MP, P1..P6 +/-, 1-based service runs, presence & liberos
        m1 = session.scalar(select(MatchModel).where(MatchModel.code == "SMAA001"))
        assert m1 is not None
        an1 = analyze_match_from_db(session, m1)
        assert an1.has_flow_data is True
        assert an1.home_team.set_points_for >= 3
        assert an1.home_team.set_points_converted == 3
        assert an1.home_team.match_points_for >= 1
        assert an1.home_team.match_points_converted == 1
        assert "1" in an1.home_team.service_run_distribution
        assert "0" not in an1.home_team.service_run_distribution
        assert an1.home_team.avg_service_run is not None and an1.home_team.avg_service_run >= 1.0
        rot1 = an1.home_team.rotation_stats[1]
        assert rot1.receptions_faced > 0
        assert rot1.point_diff == (
            rot1.break_points + rot1.sideouts_earned - rot1.points_lost_serving - rot1.points_lost_receiving
        )
        assert rot1.sideout_pct is not None

        # Stats computation + query checks
        leo = session.scalar(select(PersonModel).where(PersonModel.licence == "1000001"))  # ever-present starter
        sam = session.scalar(select(PersonModel).where(PersonModel.licence == "1000005"))  # subbed out set 1
        zoe = session.scalar(select(PersonModel).where(PersonModel.licence == "1000007"))  # sub in set 1
        lou = session.scalar(select(PersonModel).where(PersonModel.licence == "1000008"))  # LIBERO
        noe = session.scalar(select(PersonModel).where(PersonModel.licence == "1000009"))  # DNP
        assert leo and sam and zoe and lou and noe

        leo_m = get_player_summary(session, leo.id)["career"]["metrics"]
        sam_m = get_player_summary(session, sam.id)["career"]["metrics"]
        zoe_m = get_player_summary(session, zoe.id)["career"]["metrics"]
        lou_m = get_player_summary(session, lou.id)["career"]["metrics"]
        noe_m = get_player_summary(session, noe.id)["career"]["metrics"]

        # Note: Leo started SMAA001 AND SMAA002 (summary-only, no flow rallies for SMAA002 so rallies come from SMAA001)
        assert leo_m["court_presence_pct"] == 100.0
        assert leo_m["court_time_minutes"] == 69.0
        assert sam_m["court_presence_pct"] is not None and 0.0 < sam_m["court_presence_pct"] < 100.0
        assert sam_m["sets_subbed_out"] >= 1
        assert zoe_m["subs_in"] == 1 and zoe_m["closed_subs"] == 0
        assert zoe_m["avg_entry_score_diff"] == 4.0
        # Libero strictly excluded!
        assert lou_m["libero_matches"] == 2
        assert lou_m["court_presence_pct"] is None
        assert lou_m["court_time_minutes"] is None
        # Bench non-libero listed on SMAA001/002 with 0 plays
        assert noe_m["matches_dnp"] >= 1
        assert noe_m["court_presence_pct"] == 0.0

        # Anomaly log has persisted categories from both ingestion & stats compute
        anom_summary = get_data_anomalies_summary(session, per_page=50)
        cats = {c["category"] for c in anom_summary["summary"]["by_category"]}
        assert "DATE_OUTSIDE_SEASON" in cats
        assert "ZERO_SCORE_MARKED_PLAYED" in cats
        assert "SUMMARY_ONLY_FLOW" in cats
        assert "INVALID_DURATION" in cats

        # Test manual DB repair helper + CLI command on synthetic dirty rows
        bad_m = MatchModel(
            code="BAD001",
            season_id=m3.season_id,
            organizer_id=m3.organizer_id,
            competition_id=m3.competition_id,
            pool_id=m3.pool_id,
            home_team_id=m3.home_team_id,
            away_team_id=m3.away_team_id,
            scheduled_date=date(2000, 1, 3),
            status=MatchStatus.PLAYED,
            calendar_result="0/0",
            home_sets=0,
            away_sets=0,
            has_fdme=False,
        )
        session.add(bad_m)
        session.flush()
        fixes = apply_database_anomaly_fixes(session)
        assert fixes["zero_score_fixed"] >= 1
        assert fixes["dummy_dates_fixed"] >= 1
        assert bad_m.status == MatchStatus.SCHEDULED
        assert bad_m.scheduled_date is None
        assert session.scalar(select(DataAnomalyModel).where(DataAnomalyModel.entity_id == bad_m.id)) is not None

    # Ensure anomaly CLI command with --apply-fixes runs cleanly on SQLite file
    db_file = tmp_path / "anom_fixes.db"
    db_url = f"sqlite:///{db_file}"
    f_eng = create_engine(db_url)
    Base.metadata.create_all(f_eng)
    with Session(f_eng) as session:
        SpykeIngestionService(session).ingest(base_ds, import_type="test")
        session.commit()
    f_eng.dispose()
    res = CliRunner().invoke(app, ["stats", "--url", db_url, "anomalies", "--apply-fixes", "--json"])
    assert res.exit_code == 0, res.output


def test_youth_age_estimation_exclusions_and_high_level_records() -> None:
    """Verify youth age bounds, senior/loisir/veteran exclusions, rotation stats, and records."""
    from spyke.domain.enums import Category
    from spyke.domain.rules.categorisation import compute_estimated_max_age, infer_youth_max_age_cutoff
    from spyke.web.analytics import compute_notable_records

    # Unit checks for youth category inference
    assert infer_youth_max_age_cutoff(Category.M18, "JMA", "POULE A M18M", "COUPE DE FRANCE M18") == 18
    assert infer_youth_max_age_cutoff(Category.M21, "JM1", "POULE A", "CHAMPIONNAT M21") == 21
    assert infer_youth_max_age_cutoff(Category.M21, "CLM", "COMPET'LIB POULE A (SENIOR/M21)", "COMPET'LIB") is None
    assert infer_youth_max_age_cutoff(Category.M21, "LOM", "TOURNOI LOISIR MIXTE", "LOISIR") is None
    assert compute_estimated_max_age(2007, reference_year=2025) == 18

    # End-to-end DB check: same youth player plays M18 AND Nationale 2, another plays M18 + Veteran (excluded).
    s25 = Season(2025)
    ds = _build_rich_dataset()
    ds.entities.append(EntityRecord(code_ffvb="ABCCS", name="FEDERATION", entity_type=Echelon.NATIONAL, num_ffvb="000"))
    ds.clubs.append(ClubRecord(code_ffvb="0690009", name="LYON ELITE", committee_code="069"))
    ds.competitions.extend(
        [
            CompetitionRecord(
                name="CHAMPIONNAT DE FRANCE M18",
                entity_code="ABCCS",
                season_start=2025,
                pools=[PouleRecord(name="M18 MASCULIN POULE A", code="JMA")],
            ),
            CompetitionRecord(
                name="NATIONALE 2 MASCULINE",
                entity_code="ABCCS",
                season_start=2025,
                pools=[PouleRecord(name="N2M POULE A", code="2MA")],
            ),
            CompetitionRecord(
                name="VETERANS AURA",
                entity_code="PTRA69",
                season_start=2025,
                pools=[PouleRecord(name="VETERAN LOISIR", code="VMA")],
            ),
        ]
    )
    ds.teams.extend(
        [
            TeamRecord(club_code="0690001", name="AS LYON M18", entity_code="ABCCS", poule_code="JMA"),
            TeamRecord(club_code="0690009", name="LYON ELITE M18", entity_code="ABCCS", poule_code="JMA"),
            TeamRecord(club_code="0690001", name="AS LYON N2", entity_code="ABCCS", poule_code="2MA"),
            TeamRecord(club_code="0690009", name="LYON ELITE N2", entity_code="ABCCS", poule_code="2MA"),
            TeamRecord(club_code="0690001", name="AS LYON VET", entity_code="PTRA69", poule_code="VMA"),
            TeamRecord(club_code="0690009", name="LYON VET B", entity_code="PTRA69", poule_code="VMA"),
        ]
    )
    ds.matches.extend(
        [
            MatchRecord(
                code="JMA001",
                entity="ABCCS",
                season=s25,
                a_team="AS LYON M18",
                b_team="LYON ELITE M18",
                a_club_code="0690001",
                b_club_code="0690009",
                score=("3", "0"),
                sets=[(25, 18), (25, 19), (25, 20)],
                date="2025-10-12",
                time="15:00",
                journee="01",
            ),
            MatchRecord(
                code="2MA001",
                entity="ABCCS",
                season=s25,
                a_team="AS LYON N2",
                b_team="LYON ELITE N2",
                a_club_code="0690001",
                b_club_code="0690009",
                score=("3", "0"),
                sets=[(25, 18), (25, 20), (25, 21)],
                date="2025-10-19",
                time="19:00",
                journee="01",
            ),
            MatchRecord(
                code="VMA001",
                entity="PTRA69",
                season=s25,
                a_team="AS LYON VET",
                b_team="LYON VET B",
                a_club_code="0690001",
                b_club_code="0690009",
                score=("3", "0"),
                sets=[(25, 15), (25, 15), (25, 15)],
                date="2025-10-20",
                time="20:00",
                journee="01",
            ),
        ]
    )
    leo_p = PlayerRecord(name="CAPITAINE LEO", jersey="01", licence="1000001")
    vet_p = PlayerRecord(name="VET EX", jersey="02", licence="2000099")
    opp1 = PlayerRecord(name="ELITE UN", jersey="11", licence="2000101")
    n2_set = SetRecord(
        number=1,
        score=(25, 18),
        first_serving_side=Side.HOME,
        begin_time="19:00",
        end_time="19:22",
        duration_minutes=22,
        left_team_data=TeamSetDataRecord(
            is_A_team=True,
            formation={1: "01", 2: "02", 3: "01", 4: "02", 5: "01", 6: "02"},
            first_server=True,
            points=25,
            won=True,
            services={1: [3], 2: [6], 3: [10], 4: [14], 5: [19], 6: [25]},
        ),
        right_team_data=TeamSetDataRecord(
            is_A_team=False,
            formation={1: "11", 2: "11", 3: "11", 4: "11", 5: "11", 6: "11"},
            first_server=False,
            had_initial_x=True,
            points=18,
            won=False,
            services={2: [3], 3: [6], 4: [10], 5: [14], 6: [18]},
        ),
    )
    ds.fdmes[("2025/2026", "ABCCS", "JMA001")] = FdmeRecord(
        code="JMA001",
        entity="ABCCS",
        season=s25,
        date="2025-10-12",
        time="15:00",
        played=True,
        home_sets=3,
        away_sets=0,
        team_data=[
            TeamDataRecord(is_A_team=True, is_Left_team=True, team_name="AS LYON M18", players=[leo_p, vet_p]),
            TeamDataRecord(is_A_team=False, is_Left_team=False, team_name="LYON ELITE M18", players=[opp1]),
        ],
        sets=[],
    )
    ds.fdmes[("2025/2026", "ABCCS", "2MA001")] = FdmeRecord(
        code="2MA001",
        entity="ABCCS",
        season=s25,
        date="2025-10-19",
        time="19:00",
        played=True,
        home_sets=3,
        away_sets=0,
        team_data=[
            TeamDataRecord(is_A_team=True, is_Left_team=True, team_name="AS LYON N2", players=[leo_p, vet_p]),
            TeamDataRecord(is_A_team=False, is_Left_team=False, team_name="LYON ELITE N2", players=[opp1]),
        ],
        sets=[n2_set],
    )
    ds.fdmes[("2025/2026", "PTRA69", "VMA001")] = FdmeRecord(
        code="VMA001",
        entity="PTRA69",
        season=s25,
        date="2025-10-20",
        time="20:00",
        played=True,
        home_sets=3,
        away_sets=0,
        team_data=[
            TeamDataRecord(is_A_team=True, is_Left_team=True, team_name="AS LYON VET", players=[vet_p]),
            TeamDataRecord(is_A_team=False, is_Left_team=False, team_name="LYON VET B", players=[opp1]),
        ],
        sets=[],
    )

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        SpykeIngestionService(session).ingest(ds, import_type="test")
        StatisticsEngine(session).recompute_all()
        session.flush()

        leo = session.scalar(select(PersonModel).where(PersonModel.licence == "1000001"))
        vet = session.scalar(select(PersonModel).where(PersonModel.licence == "2000099"))
        assert leo and vet

        leo_m = get_player_summary(session, leo.id)["career"]["metrics"]
        vet_m = get_player_summary(session, vet.id)["career"]["metrics"]
        assert "primary_position" not in leo_m
        assert "1" in leo_m["rotation_stats"]
        assert leo_m["rotation_stats"]["1"]["rallies_played"] > 0
        assert leo_m["min_birth_year"] == 2008  # (2025 + 1) - 18
        assert "min_birth_year" not in vet_m  # Excluded because also played VETERAN

        rec_players = compute_notable_records(session, entity_type="players", min_sample=1)
        sec_ids = {s["id"]: s for s in rec_players["sections"]}
        assert "most_matches" in sec_ids
        assert "young_high_level" in sec_ids
        yh_ids = {r["id"] for r in sec_ids["young_high_level"]["rows"]}
        assert leo.id in yh_ids
        assert vet.id not in yh_ids

        # Enriched records work cleanly across all 6 entity categories
        for etype in ("matches", "teams", "clubs", "coaches", "referees"):
            rec = compute_notable_records(session, entity_type=etype, min_sample=1)
            assert len(rec["sections"]) >= 1
