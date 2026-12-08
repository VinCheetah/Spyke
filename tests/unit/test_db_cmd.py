from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from pathlib import Path

from typer.testing import CliRunner

from spyke.cli.app import app
from spyke.domain.enums import (
    Category,
    Division,
    Echelon,
    Gender,
    MatchStatus,
    PlayFormat,
    PlayVariant,
    RoleCoach,
    RoleReferee,
    Side,
)
from spyke.infrastructure.database.models.models import (
    ClubModel,
    ClubStatisticsModel,
    CompetitionModel,
    EntityModel,
    ImportRunModel,
    ImportStepModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchRefereeModel,
    MatchSetModel,
    PersonModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    VenueModel,
)
from spyke.infrastructure.database.session import DatabaseSession, get_engine, init_database

runner = CliRunner()


def _seed_db(db_path: Path) -> str:
    url = f"sqlite:///{db_path}"
    engine = get_engine(url)
    try:
        init_database(engine)
        with DatabaseSession(engine) as session:
            season = SeasonModel(
                start_year=2025,
                code="2025/2026",
                start_date=date(2025, 9, 1),
                end_date=date(2026, 8, 31),
            )
            entity = EntityModel(code_ffvb="LIRA", num_ffvb="01", name="Ligue AURA", echelon=Echelon.REGIONAL)
            club_a = ClubModel(
                code_ffvb="0690001",
                name="ASUL Lyon",
                city="Lyon",
                department="69",
                league=entity,
            )
            club_b = ClubModel(
                code_ffvb="0010002",
                name="VC Meximieux",
                city="Meximieux",
                department="01",
                league=entity,
            )
            comp = CompetitionModel(
                season=season,
                organizer=entity,
                name="Regionale 1 Masculine",
                normalized_name="REGIONALE 1 MASCULINE",
                echelon=Echelon.REGIONAL,
            )
            pool = PoolModel(
                competition=comp,
                season=season,
                organizer=entity,
                code="R1M",
                name="R1M Poule A",
                gender=Gender.MASCULIN,
                category=Category.SENIOR,
                echelon=Echelon.REGIONAL,
                division=Division.REGIONALE_1,
                play_format=PlayFormat.SIX_VS_SIX,
                play_variant=PlayVariant.STANDARD,
            )
            venue = VenueModel(
                name="Gymnase Petit Palais",
                normalized_name="GYMNASE PETIT PALAIS",
                city="Lyon",
                normalized_city="LYON",
                postal_code="69007",
                latitude=45.74,
                longitude=4.84,
            )
            team_a = TeamSeasonModel(
                season=season,
                competition=comp,
                pool=pool,
                club=club_a,
                name="ASUL Lyon 1",
                normalized_name="ASUL LYON 1",
                coach_name="MARTIN PAUL",
                home_venue=venue,
            )
            team_b = TeamSeasonModel(
                season=season,
                competition=comp,
                pool=pool,
                club=club_b,
                name="VC Meximieux 1",
                normalized_name="VC MEXIMIEUX 1",
            )
            player = PersonModel(
                licence="2597074",
                full_name="DUPONT JEAN",
                normalized_name="DUPONT JEAN",
                default_league_code="LIRA",
            )
            coach = PersonModel(
                licence="1758260",
                full_name="MARTIN PAUL",
                normalized_name="MARTIN PAUL",
                default_league_code="LIRA",
            )
            referee = PersonModel(
                licence="2544473",
                full_name="ANCENAY FLAVIE",
                normalized_name="ANCENAY FLAVIE",
                default_league_code="LIRA",
            )
            m1 = MatchModel(
                code="R1MA001",
                season=season,
                organizer=entity,
                competition=comp,
                pool=pool,
                venue=venue,
                home_team=team_a,
                away_team=team_b,
                winner_team=team_a,
                journee=1,
                scheduled_date=date(2026, 1, 10),
                scheduled_time=time(20, 0),
                scheduled_at=datetime(2026, 1, 10, 19, tzinfo=UTC),
                status=MatchStatus.PLAYED,
                home_sets=3,
                away_sets=1,
                home_total_points=97,
                away_total_points=82,
                has_fdme=True,
                duration_minutes=95,
                sets=[
                    MatchSetModel(number=1, home_score=25, away_score=20, winner_side=Side.HOME, duration_minutes=24),
                    MatchSetModel(number=2, home_score=22, away_score=25, winner_side=Side.AWAY, duration_minutes=26),
                ],
            )
            m2 = MatchModel(
                code="R1MA002",
                season=season,
                organizer=entity,
                competition=comp,
                pool=pool,
                home_team=team_b,
                away_team=team_a,
                journee=2,
                scheduled_date=date(2026, 1, 17),
                status=MatchStatus.SCHEDULED,
                has_fdme=False,
            )
            run = ImportRunModel(
                source_system="ffvb",
                import_type="archive_ingest",
                status="DONE",
                started_at=datetime(2026, 1, 11, 10, 0, tzinfo=UTC),
                finished_at=datetime(2026, 1, 11, 10, 0, 5, tzinfo=UTC),
                seen_count=2,
                success_count=2,
                warning_count=0,
                error_count=0,
            )
            session.add_all([player, coach, referee, m1, m2, run])
            session.flush()
            session.add_all(
                [
                    MatchPlayerModel(
                        match_id=m1.id,
                        team_season_id=team_a.id,
                        person_id=player.id,
                        side=Side.HOME,
                        jersey=7,
                        is_captain=True,
                    ),
                    MatchCoachModel(
                        match_id=m1.id,
                        team_season_id=team_a.id,
                        person_id=coach.id,
                        side=Side.HOME,
                        role=RoleCoach.EA,
                    ),
                    MatchRefereeModel(
                        match_id=m1.id,
                        person_id=referee.id,
                        role=RoleReferee.PREMIER,
                        league_code="LIRA",
                    ),
                    TeamSeasonStatisticsModel(
                        season_id=season.id,
                        team_season_id=team_a.id,
                        matches_played=1,
                        wins=1,
                        losses=0,
                        sets_won=3,
                        sets_lost=1,
                        points_for=97,
                        points_against=82,
                    ),
                    PlayerSeasonStatisticsModel(
                        season_id=season.id,
                        team_season_id=team_a.id,
                        person_id=player.id,
                        matches_listed=1,
                        matches_played=1,
                        sets_played=2,
                        service_turns=5,
                        points_won_serving=3,
                    ),
                    ClubStatisticsModel(
                        club_id=club_a.id,
                        seasons_played=1,
                        teams_count=1,
                        matches_played=1,
                        wins=1,
                        losses=0,
                        sets_won=3,
                        sets_lost=1,
                    ),
                    ImportStepModel(
                        import_run_id=run.id,
                        name="matches",
                        status="DONE",
                        started_at=datetime(2026, 1, 11, 10, 0, tzinfo=UTC),
                        finished_at=datetime(2026, 1, 11, 10, 0, 2, tzinfo=UTC),
                        processed_count=2,
                    ),
                ]
            )
            session.commit()
    finally:
        engine.dispose()
    return url


def test_db_status_tables_and_schema(tmp_path: Path) -> None:
    url = _seed_db(tmp_path / "spyke.db")

    res_status = runner.invoke(app, ["db", "--url", url, "status", "--json"])
    assert res_status.exit_code == 0, res_status.output
    status_data = json.loads(res_status.output)
    assert status_data["seasons"] == ["2025/2026"]
    assert status_data["tables"]["match"] == 2
    assert status_data["tables"]["import_run"] == 1

    res_tables = runner.invoke(app, ["db", "--url", url, "tables", "--non-empty", "--json"])
    assert res_tables.exit_code == 0, res_tables.output
    tables_data = json.loads(res_tables.output)
    assert all(t["row_count"] > 0 for t in tables_data["tables"])
    assert any(t["name"] == "match" and t["row_count"] == 2 for t in tables_data["tables"])

    res_schema = runner.invoke(app, ["db", "--url", url, "schema", "match", "--json"])
    assert res_schema.exit_code == 0, res_schema.output
    schema_data = json.loads(res_schema.output)
    assert schema_data["name"] == "match"
    assert any(c["name"] == "code" for c in schema_data["columns"])
    assert "match_set.match_id" in schema_data["referenced_by"]

    res_bad_schema = runner.invoke(app, ["db", "--url", url, "schema", "nonexistent_table"])
    assert res_bad_schema.exit_code == 1


def test_db_browse_filters_and_row_view(tmp_path: Path) -> None:
    url = _seed_db(tmp_path / "spyke.db")

    res = runner.invoke(
        app,
        [
            "db",
            "--url",
            url,
            "browse",
            "match",
            "-c",
            "id,code,status,has_fdme",
            "-w",
            "status=PLAYED",
            "-w",
            "has_fdme=true",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["total"] == 1
    assert payload["rows"][0]["code"] == "R1MA001"
    assert payload["rows"][0]["has_fdme"] is True

    res_search = runner.invoke(app, ["db", "--url", url, "browse", "club", "-q", "Meximieux", "--json"])
    assert res_search.exit_code == 0, res_search.output
    assert json.loads(res_search.output)["total"] == 1

    res_row = runner.invoke(app, ["db", "--url", url, "browse", "match", "--id", "1"])
    assert res_row.exit_code == 0, res_row.output
    assert "R1MA001" in res_row.output

    res_missing = runner.invoke(app, ["db", "--url", url, "browse", "match", "--id", "999"])
    assert res_missing.exit_code == 1

    res_bad_where = runner.invoke(app, ["db", "--url", url, "browse", "match", "-w", "bad_col=1"])
    assert res_bad_where.exit_code == 1


def test_db_query_readonly_and_exports(tmp_path: Path) -> None:
    url = _seed_db(tmp_path / "spyke.db")

    res_json = runner.invoke(
        app,
        ["db", "--url", url, "query", "SELECT code, home_sets FROM match ORDER BY code", "--json"],
    )
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.output)
    assert data["count"] == 2
    assert data["rows"][0]["code"] == "R1MA001"

    res_csv = runner.invoke(
        app,
        ["db", "--url", url, "query", "SELECT code, status FROM match ORDER BY code", "--csv"],
    )
    assert res_csv.exit_code == 0, res_csv.output
    assert "code,status\nR1MA001,PLAYED" in res_csv.output.replace("\r\n", "\n")

    res_cte = runner.invoke(
        app,
        ["db", "--url", url, "query", "WITH m AS (SELECT code FROM match) SELECT COUNT(*) AS n FROM m", "--json"],
    )
    assert res_cte.exit_code == 0, res_cte.output
    assert json.loads(res_cte.output)["rows"][0]["n"] == 2

    for forbidden in (
        "DELETE FROM match",
        "DROP TABLE match",
        "SELECT 1; DROP TABLE match",
        "UPDATE match SET status = 'CANCELLED'",
    ):
        res_bad = runner.invoke(app, ["db", "--url", url, "query", forbidden])
        assert res_bad.exit_code == 2, f"Expected write query to fail: {forbidden}"


def test_db_list_and_show_domain_resources(tmp_path: Path) -> None:
    url = _seed_db(tmp_path / "spyke.db")

    # Test all domain list resources (including aliases & filters)
    all_resources = (
        "seasons",
        "entities",
        "clubs",
        "competitions",
        "pools",
        "teams",
        "matches",
        "persons",
        "venues",
        "runs",
    )
    for resource in all_resources:
        res = runner.invoke(app, ["db", "--url", url, "list", resource, "--json"])
        assert res.exit_code == 0, f"list {resource} failed: {res.output}"
        payload = json.loads(res.output)
        assert payload["total"] >= 1

    res_filtered = runner.invoke(
        app,
        ["db", "--url", url, "list", "match", "-s", "25/26", "-e", "LIRA", "--pool", "R1M", "--fdme", "--json"],
    )
    assert res_filtered.exit_code == 0, res_filtered.output
    m_data = json.loads(res_filtered.output)
    assert m_data["total"] == 1
    assert m_data["items"][0]["code"] == "R1MA001"

    # Test rich show commands (table rendering and JSON)
    show_cases = [
        ("match", "R1MA001", "DUPONT JEAN"),
        ("pool", "R1M", "ASUL Lyon 1"),
        ("club", "0690001", "ASUL Lyon"),
        ("team", "ASUL Lyon 1", "DUPONT JEAN"),
        ("person", "2597074", "DUPONT JEAN"),
        ("entity", "LIRA", "Ligue AURA"),
        ("competition", "Regionale 1", "R1M"),
        ("venue", "Petit Palais", "Lyon"),
        ("run", "1", "archive_ingest"),
    ]
    for resource, query, expected_text in show_cases:
        res_rich = runner.invoke(app, ["db", "--url", url, "show", resource, query])
        assert res_rich.exit_code == 0, f"show {resource} {query} failed: {res_rich.output}"
        assert expected_text in res_rich.output

        res_json = runner.invoke(app, ["db", "--url", url, "show", resource, query, "--json"])
        assert res_json.exit_code == 0, f"show {resource} {query} --json failed: {res_json.output}"
        json.loads(res_json.output)

    res_by_id = runner.invoke(app, ["db", "--url", url, "show", "team", "1"])
    assert res_by_id.exit_code == 0
    res_not_found = runner.invoke(app, ["db", "--url", url, "show", "team", "unknown_team_xyz"])
    assert res_not_found.exit_code == 1

    # Ambiguous person matching multiple persons ("A" matches MARTIN PAUL and ANCENAY FLAVIE)
    res_multi_person = runner.invoke(app, ["db", "--url", url, "show", "person", "A"])
    assert res_multi_person.exit_code == 1
    assert "correspondent" in res_multi_person.output

    # Invalid resource
    res_invalid = runner.invoke(app, ["db", "--url", url, "list", "unknown_resource"])
    assert res_invalid.exit_code == 2
