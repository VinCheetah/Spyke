"""Tests for the Spyke web API, geospatial helpers, SPA routing, and `spyke serve` CLI."""

from __future__ import annotations

from collections.abc import Sized
from typing import Any, cast
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, insert, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from typer.testing import CliRunner

from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.application.statistics import StatisticsEngine
from spyke.cli.app import app as cli_app
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Division, Echelon, MatchStatus, RoleReferee, Side
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    EntityModel,
    MatchModel,
    MatchSetModel,
    PersonModel,
    PoolModel,
    TeamMatchStatisticsModel,
    TeamSeasonModel,
    VenueModel,
)
from spyke.infrastructure.database.session import DEFAULT_IN_CHUNK_SIZE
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
    SetRecord,
    TeamDataRecord,
    TeamRecord,
    TeamSetDataRecord,
    VenueRecord,
)
from spyke.web.analytics import get_france_overview
from spyke.web.app import create_app
from spyke.web.common import parse_enum_param
from spyke.web.geo import (
    haversine_km,
    is_overseas_department,
    normalize_department_code,
    parse_club_colors,
    resolve_club_department,
    resolve_coordinates,
    resolve_region,
    resolve_venue_department,
)
from spyke.web.levels import (
    build_smart_level_ladder,
    competition_prestige_key,
    extract_competition_series,
    get_level_meta,
)


def _build_sample_dataset() -> IngestionDataset:
    s25 = Season(2025)
    entities = [
        EntityRecord(code_ffvb="PTRA69", name="RHONE", entity_type=Echelon.DEPARTEMENTAL, num_ffvb="069"),
    ]
    clubs = [
        ClubRecord(code_ffvb="0690001", name="AS LYON VB", committee_code="069", colors="BLEU BLANC"),
        ClubRecord(code_ffvb="0690002", name="VB BRON", committee_code="069", colors="ROUGE"),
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
    lyon_players = [
        PlayerRecord(name="CAPITAINE LEO", jersey="01", licence="1000001", is_captain=True),
        PlayerRecord(name="PASSEUR MAX", jersey="02", licence="1000002"),
        PlayerRecord(name="CENTRAL TOM", jersey="03", licence="1000003"),
        PlayerRecord(name="POINTU LUC", jersey="04", licence="1000004"),
        PlayerRecord(name="RECEP SAM", jersey="05", licence="1000005"),
        PlayerRecord(name="RECEP BEN", jersey="06", licence="1000006"),
    ]
    bron_players = [
        PlayerRecord(name="BRON UN", jersey="11", licence="2000001", is_captain=True),
        PlayerRecord(name="BRON DEUX", jersey="12", licence="2000002"),
        PlayerRecord(name="BRON TROIS", jersey="13", licence="2000003"),
        PlayerRecord(name="BRON QUATRE", jersey="14", licence="2000004"),
        PlayerRecord(name="BRON CINQ", jersey="15", licence="2000005"),
        PlayerRecord(name="BRON SIX", jersey="16", licence="2000006"),
    ]

    def _make_set(num: int, h_pts: int, a_pts: int) -> SetRecord:
        return SetRecord(
            number=num,
            score=(h_pts, a_pts),
            first_serving_side=Side.HOME,
            begin_time="20:00",
            end_time="20:24",
            duration_minutes=24,
            left_team_data=TeamSetDataRecord(
                is_A_team=True,
                formation={1: "01", 2: "02", 3: "03", 4: "04", 5: "05", 6: "06"},
                first_server=True,
                points=h_pts,
                won=True,
                services={1: [4, 15], 2: [7, 18], 3: [9, 20], 4: [10, 22], 5: [12, h_pts], 6: [13]},
            ),
            right_team_data=TeamSetDataRecord(
                is_A_team=False,
                formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
                first_server=False,
                had_initial_x=True,
                points=a_pts,
                won=False,
                services={2: [1, 10], 3: [3, 12], 4: [5, 13], 5: [7, 14], 6: [8, a_pts], 1: [9]},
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
            ),
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=False,
                team_name="VB BRON 1",
                players=bron_players,
                coaches=[CoachRecord(role="EA", name="COACH BRON", licence="9000002")],
            ),
        ],
        sets=[_make_set(1, 25, 18), _make_set(2, 25, 20), _make_set(3, 25, 15)],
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


def _setup_test_client() -> tuple[TestClient, dict[str, int]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    dataset = _build_sample_dataset()
    with Session(engine) as session:
        SpykeIngestionService(session).ingest(dataset, import_type="test")
        StatisticsEngine(session).recompute_all()
        session.commit()

        ids = {
            "player_id": int(session.scalar(select(PersonModel.id).where(PersonModel.licence == "1000001")) or 0),
            "coach_id": int(session.scalar(select(PersonModel.id).where(PersonModel.full_name == "COACH LYON")) or 0),
            "referee_id": int(session.scalar(select(PersonModel.id).where(PersonModel.full_name == "ARBITRE UN")) or 0),
            "club_id": int(session.scalar(select(ClubModel.id).where(ClubModel.code_ffvb == "0690001")) or 0),
            "team_id": int(session.scalar(select(TeamSeasonModel.id).where(TeamSeasonModel.name == "AS LYON 1")) or 0),
            "match_id": int(session.scalar(select(MatchModel.id).where(MatchModel.code == "SMAA001")) or 0),
            "pool_id": int(session.scalar(select(PoolModel.id).where(PoolModel.code == "SMA")) or 0),
            "comp_id": int(session.scalar(select(CompetitionModel.id)) or 0),
            "venue_id": int(session.scalar(select(VenueModel.id)) or 0),
            "entity_id": int(session.scalar(select(EntityModel.id)) or 0),
        }

    app = create_app(engine=engine)
    return TestClient(app), ids


def _get_resp(client: TestClient, path: str, **params: Any) -> Any:
    return cast(Any, client).get(path, params=params or None)


def _get_json(client: TestClient, path: str, **params: Any) -> dict[str, Any]:
    resp = _get_resp(client, path, **params)
    assert resp.status_code == 200, f"{path} failed with {resp.status_code}: {resp.text}"
    return cast(dict[str, Any], resp.json())


def test_geo_helpers_and_colors() -> None:
    assert normalize_department_code("4") == "04"
    assert normalize_department_code("2a") == "2A"
    assert resolve_region("44") == "Pays de la Loire"
    assert resolve_region(None, "LIRA") == "Auvergne-Rhône-Alpes"

    lat, lng, mode = resolve_coordinates(
        latitude=None,
        longitude=None,
        department="69",
        city="LYON",
        seed_key="club:0690001",
    )
    assert mode == "department_centroid"
    assert lat is not None and 45.0 < lat < 46.5
    assert lng is not None and 4.0 < lng < 5.5

    ex_lat, ex_lng, ex_mode = resolve_coordinates(
        latitude=45.75,
        longitude=4.85,
        department="69",
        city="LYON",
        seed_key="club:0690001",
    )
    assert (ex_lat, ex_lng, ex_mode) == (45.75, 4.85, "exact")

    colors = parse_club_colors(["BLEU BLANC ROUGE", "NOIR"])
    assert [c["label"] for c in colors] == ["Bleu", "Blanc", "Rouge", "Noir"]


def test_web_api_home_search_and_directories() -> None:
    client, _ids = _setup_test_client()

    assert _get_json(client, "/api/health") == {"status": "ok"}

    filters = _get_json(client, "/api/filters")
    assert len(filters["seasons"]) == 1
    assert filters["seasons"][0]["code"] == "2025/2026"

    home = _get_json(client, "/api/home")
    assert home["counts"]["matches_played"] == 1
    assert home["counts"]["clubs"] == 2
    assert len(home["recent_matches"]) == 1

    search = _get_json(client, "/api/search", q="LYON")
    assert search["total"] >= 2
    assert len(search["groups"]["clubs"]) >= 1
    assert len(search["groups"]["teams"]) >= 1

    players = _get_json(client, "/api/players", season="2025/2026", min_matches=1)
    assert players["pagination"]["total"] >= 6

    clubs = _get_json(client, "/api/clubs", q="LYON")
    assert clubs["pagination"]["total"] == 1

    teams = _get_json(client, "/api/teams", gender="MASCULIN")
    assert teams["pagination"]["total"] == 2

    matches = _get_json(client, "/api/matches", has_fdme=True)
    assert matches["pagination"]["total"] == 1
    assert matches["items"][0]["code"] == "SMAA001"

    assert _get_json(client, "/api/pools")["pagination"]["total"] == 1
    assert _get_json(client, "/api/competitions")["pagination"]["total"] == 1
    assert _get_json(client, "/api/coaches")["pagination"]["total"] >= 1
    assert _get_json(client, "/api/referees")["pagination"]["total"] >= 1
    assert _get_json(client, "/api/venues")["pagination"]["total"] >= 1
    assert len(_get_json(client, "/api/entities")["items"]) == 1


def test_web_api_profiles_and_404s() -> None:
    client, ids = _setup_test_client()

    p = _get_json(client, f"/api/players/{ids['player_id']}")
    assert p["person"]["full_name"] == "CAPITAINE LEO"
    assert p["filtered_summary"]["matches_played"] == 1
    assert len(p["matches"]) == 1
    assert p["matches"][0]["division"] is not None
    assert p["matches"][0]["won"] in (True, False, None)
    assert "seniority" in p and p["seniority"]["seasons_count"] == 1
    assert "level_summary" in p and "chart_levels" in p["level_summary"]
    assert "jerseys" in p and len(p["jerseys"]) >= 1
    assert "latitude" in p["matches"][0]

    c = _get_json(client, f"/api/clubs/{ids['club_id']}")
    assert c["club"]["name"] == "AS LYON VB"
    assert len(c["teams"]) == 1

    t = _get_json(client, f"/api/teams/{ids['team_id']}")
    assert t["team"]["name"] == "AS LYON 1"
    assert t["season_stats"]["wins"] == 1

    m = _get_json(client, f"/api/matches/{ids['match_id']}")
    assert m["match"]["code"] == "SMAA001"
    assert len(m["sets"]) == 3
    assert len(m["sets"][0]["timeline"]["turns"]) > 0
    assert "HOME" in m["sets"][0]["formations"]

    pool = _get_json(client, f"/api/pools/{ids['pool_id']}")
    assert len(pool["standings"]) == 2
    assert "standings_evolution" in pool
    assert "by_journee" in pool["standings_evolution"]
    assert "by_date" in pool["standings_evolution"]
    assert "format_analysis" in pool
    assert "sibling_pools" in pool

    comp = _get_json(client, f"/api/competitions/{ids['comp_id']}")
    assert len(comp["pools"]) == 1

    grouped_comps = _get_json(client, "/api/competitions", grouped=True)
    assert grouped_comps["pagination"]["total"] == 1
    assert "level_meta" in grouped_comps["items"][0]

    home = _get_json(client, "/api/home")
    assert "top_competitions" in home

    coach = _get_json(client, f"/api/coaches/{ids['coach_id']}")
    assert coach["career"]["matches_coached"] == 1

    ref = _get_json(client, f"/api/referees/{ids['referee_id']}")
    assert ref["career"]["matches_officiated"] == 1

    venue = _get_json(client, f"/api/venues/{ids['venue_id']}")
    assert venue["venue"]["id"] == ids["venue_id"]

    ent = _get_json(client, f"/api/entities/{ids['entity_id']}")
    assert ent["entity"]["code_ffvb"] == "PTRA69"

    assert _get_resp(client, "/api/players/999999").status_code == 404
    assert _get_resp(client, "/api/matches/999999").status_code == 404
    assert _get_resp(client, "/api/unknown-endpoint").status_code == 404


def test_web_api_records_map_france_and_spa() -> None:
    client, ids = _setup_test_client()

    for etype in ("players", "matches", "teams", "clubs", "coaches", "referees"):
        rec = _get_json(client, "/api/records", entity_type=etype)
        assert rec["entity_type"] == etype
        assert len(rec["sections"]) >= 1

    map_data = _get_json(client, "/api/map/clubs", include_venues=True)
    assert len(map_data["clubs"]) == 2
    assert map_data["summary"]["total_clubs"] == 2

    france = _get_json(client, "/api/analytics/france")
    assert france["overview"]["matches_played"] == 1
    assert france["mechanics"]["home_win_pct"] == 100.0
    assert france["mechanics"]["first_set_win_match_pct"] == 100.0

    for path in ("/", "/players", "/map", "/france", "/records", "/anomalies", "/matches/1"):
        res = _get_resp(client, path)
        assert res.status_code == 200
        assert "SPYKE" in res.text

    anom = _get_json(client, "/api/anomalies")
    assert "summary" in anom and "items" in anom

    p = _get_json(client, f"/api/players/{ids['player_id']}")
    assert "court_presence_pct" in p["filtered_summary"]
    dist = p["filtered_summary"]["service_run_distribution"]
    assert dist and "0" not in dist and all(int(k) >= 1 for k in dist)

    m = _get_json(client, f"/api/matches/{ids['match_id']}")
    assert m["match"]["has_flow_data"] is True
    assert "set_points_converted" in m["home_stats"]
    assert "1" in m["home_stats"]["rotation_stats"]
    assert "point_diff" in m["home_stats"]["rotation_stats"]["1"]

    assert _get_resp(client, "/static/app.js").status_code == 200
    assert _get_resp(client, "/static/styles.css").status_code == 200
    assert _get_resp(client, "/static/charts.js").status_code == 200
    assert _get_resp(client, "/static/map.js").status_code == 200


def test_cli_serve_command() -> None:
    runner = CliRunner()
    help_res = runner.invoke(cli_app, ["serve", "--help"])
    assert help_res.exit_code == 0
    assert "--host" in help_res.stdout
    assert "--port" in help_res.stdout

    captured: dict[str, Any] = {}

    def _fake_run(app_obj: Any, **kwargs: Any) -> None:
        captured["app"] = app_obj
        captured["kwargs"] = kwargs

    with patch("spyke.cli.commands.serve_cmd.uvicorn.run", side_effect=_fake_run):
        res = runner.invoke(cli_app, ["serve", "--host", "0.0.0.0", "--port", "8123", "--url", "sqlite:///:memory:"])
        assert res.exit_code == 0
        assert captured["kwargs"]["host"] == "0.0.0.0"
        assert captured["kwargs"]["port"] == 8123


def test_parse_enum_param_handles_updated_division_values() -> None:
    assert parse_enum_param(Division, "PRE NATIONALE") is Division.PRE_NATIONALE
    assert parse_enum_param(Division, "PRE_NATIONALE") is Division.PRE_NATIONALE


def test_smart_level_ladder_and_prestige_helpers() -> None:
    # 1. Numbered departmental D2 -> PR fills D1 in between without inventing regional or D3
    ladder_d2_pr = build_smart_level_ladder([Division.DEPARTEMENTALE_2, Division.PRE_REGIONALE])
    divs_d2_pr = [row["division"] for row in ladder_d2_pr]
    assert divs_d2_pr == ["DEPARTEMENTALE 2", "DEPARTEMENTALE 1", "PRE REGIONALE"]

    # 2. Generic REGIONALE + PRE NATIONALE does NOT invent R1/R2 when league uses generic REGIONALE
    ladder_reg_pn = build_smart_level_ladder(
        [Division.REGIONALE, Division.PRE_NATIONALE],
        league_divisions={Division.REGIONALE, Division.PRE_NATIONALE, Division.DEPARTEMENTALE},
    )
    divs_reg_pn = [row["division"] for row in ladder_reg_pn]
    assert divs_reg_pn == ["REGIONALE", "PRE NATIONALE"]

    # 3. Numbered REGIONALE 2 -> NATIONALE 3 fills R1 and PN without D1 or N2
    ladder_r2_n3 = build_smart_level_ladder(
        [Division.REGIONALE_2, Division.NATIONALE_3],
        league_divisions={
            Division.REGIONALE_2,
            Division.REGIONALE_1,
            Division.PRE_NATIONALE,
            Division.NATIONALE_3,
        },
    )
    divs_r2_n3 = [row["division"] for row in ladder_r2_n3]
    assert divs_r2_n3 == ["REGIONALE 2", "REGIONALE 1", "PRE NATIONALE", "NATIONALE 3"]

    # 4. Generic NATIONALE + PRE NATIONALE must not invent N1/N2/N3
    ladder_nat = build_smart_level_ladder([Division.PRE_NATIONALE, Division.NATIONALE])
    assert [r["division"] for r in ladder_nat] == ["PRE NATIONALE", "NATIONALE"]

    # 5. Prestige ordering: Pro A < Pro B < CDF Pro < N1 < CDF Jeunes M18 < R1 < D2
    k_pro_a = competition_prestige_key("Ligue A Masculine", ["PRO A"], Echelon.NATIONAL, "AALNV")
    k_pro_b = competition_prestige_key("Ligue B Masculine", ["PRO B"], Echelon.NATIONAL, "AALNV")
    k_cdf_pro = competition_prestige_key("Coupe de France Pro", ["COUPE DE FRANCE"], Echelon.NATIONAL, "ABCCS")
    k_n1 = competition_prestige_key("Nationale 1", ["NATIONALE 1"], Echelon.NATIONAL, "ABCCS")
    k_cdf_j = competition_prestige_key(
        "BFA - COUPE DE FRANCE M18M POULE A", ["COUPE DE FRANCE"], Echelon.NATIONAL, "ACJEUNES"
    )
    k_r1 = competition_prestige_key("Régionale 1", ["REGIONALE 1"], Echelon.REGIONAL, "LIFL")
    k_d2 = competition_prestige_key("Départementale 2", ["DEPARTEMENTALE 2"], Echelon.DEPARTEMENTAL, "PTRA69")
    assert k_pro_a < k_pro_b < k_cdf_pro < k_n1 < k_cdf_j < k_r1 < k_d2

    # 6. Series extraction merges split CDF Jeunes pools
    s1 = extract_competition_series("BFA - COUPE DE FRANCE M18M POULE A", "ACJEUNES", "2025/2026")
    s2 = extract_competition_series("ZAA - COUPE DE FRANCE M18M POULE B", "ACJEUNES", "2025/2026")
    assert s1[0] is not None and s1 == s2
    assert "M18" in (s1[1] or "")
    assert get_level_meta("PRO A").prestige < get_level_meta("DEPARTEMENTALE 2").prestige
    assert parse_enum_param(Division, "PRE REGIONALE") is Division.PRE_REGIONALE
    assert parse_enum_param(Division, "PRE_REGIONALE") is Division.PRE_REGIONALE
    assert parse_enum_param(Division, "UNKNOWN") is Division.UNKNOWN


def test_overseas_geo_resolution_and_multi_entity_map_endpoints() -> None:
    assert is_overseas_department("974") is True
    assert is_overseas_department("988") is True
    assert is_overseas_department("69") is False
    assert resolve_club_department("97", code_ffvb="9722543") == "972"
    assert resolve_club_department("980", code_ffvb="9800086", city="NOUMEA") == "988"
    assert resolve_club_department("980", code_ffvb="0062701", city="MONACO") == "980"
    assert resolve_venue_department(None, postal_code="97400") == "974"
    assert resolve_venue_department(None, postal_code="20200") == "2B"
    assert 390.0 < haversine_km(48.8566, 2.3522, 45.7640, 4.8357) < 400.0

    client, ids = _setup_test_client()

    clubs_metro = _get_json(client, "/api/map/clubs", territory="metropole")
    assert clubs_metro["summary"]["total_clubs"] == 2
    assert clubs_metro["summary"]["metropole_count"] == 2
    assert clubs_metro["summary"]["outre_mer_count"] == 0
    assert len(clubs_metro["overseas_territories"]) >= 10

    clubs_om = _get_json(client, "/api/map/clubs", territory="outre_mer")
    assert clubs_om["summary"]["total_clubs"] == 0

    venues_map = _get_json(client, "/api/map/venues", territory="metropole")
    assert "venues" in venues_map and "summary" in venues_map

    matches_map = _get_json(client, "/api/map/matches", territory="metropole")
    assert matches_map["summary"]["total_matching"] == 1
    assert matches_map["matches"][0]["code"] == "SMAA001"
    assert matches_map["matches"][0]["match_kind"] == "home_win"

    # Enriched profile map payloads
    m = _get_json(client, f"/api/matches/{ids['match_id']}")
    assert m["home_club_geo"]["id"] == ids["club_id"]
    assert m["away_club_geo"] is not None
    assert m["travel_distance_km"] is not None

    t = _get_json(client, f"/api/teams/{ids['team_id']}")
    assert "map_context" in t and len(t["map_context"]["match_points"]) == 1

    ent = _get_json(client, f"/api/entities/{ids['entity_id']}")
    assert len(ent["club_markers"]) == 2

    # Map assets & GeoJSONs
    for asset in (
        "/static/vendor/maplibre-gl.js",
        "/static/vendor/maplibre-gl.css",
        "/static/geo/style-spyke.json",
        "/static/geo/regions.geojson",
        "/static/geo/regions-labels.geojson",
        "/static/geo/departements.geojson",
        "/static/geo/departements-labels.geojson",
    ):
        assert _get_resp(client, asset).status_code == 200


def test_france_overview_and_incremental_stats_bound_sql_parameters() -> None:
    """Verify macro analytics and incremental recompute never emit unbounded IN (...) parameter lists."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        SpykeIngestionService(session).ingest(_build_sample_dataset(), import_type="test")
        session.commit()

        base_match = session.scalar(select(MatchModel))
        assert base_match is not None
        team_ids = list(session.scalars(select(TeamSeasonModel.id).order_by(TeamSeasonModel.id)).all())
        home_id, away_id = team_ids[0], team_ids[1]

        extra_count = 600
        match_rows = [
            {
                "season_id": base_match.season_id,
                "organizer_id": base_match.organizer_id,
                "competition_id": base_match.competition_id,
                "pool_id": base_match.pool_id,
                "code": f"BULK{i:04d}",
                "home_team_id": home_id,
                "away_team_id": away_id,
                "winner_team_id": home_id,
                "home_sets": 3,
                "away_sets": 0,
                "status": MatchStatus.PLAYED,
                "has_fdme": False,
            }
            for i in range(extra_count)
        ]
        session.execute(insert(MatchModel), match_rows)
        session.commit()

        all_match_ids = list(session.scalars(select(MatchModel.id).order_by(MatchModel.id)).all())
        assert len(all_match_ids) == extra_count + 1

        # Add one set and two TeamMatchStatistics rows per extra match so both queries have >500 match IDs.
        extra_ids = [mid for mid in all_match_ids if mid != base_match.id]
        session.execute(
            insert(MatchSetModel),
            [
                {
                    "match_id": mid,
                    "number": 1,
                    "home_score": 25,
                    "away_score": 18,
                    "winner_side": Side.HOME,
                }
                for mid in extra_ids
            ],
        )
        session.execute(
            insert(TeamMatchStatisticsModel),
            [
                {
                    "match_id": mid,
                    "team_season_id": home_id,
                    "side": Side.HOME,
                    "serves_attempted": 10,
                    "break_points": 5,
                    "opponent_service_turns": 8,
                    "immediate_sideouts": 4,
                    "timeouts_called": 1,
                    "timeouts_effective": 1,
                    "substitutions_made": 2,
                }
                for mid in extra_ids
            ],
        )
        session.commit()

        param_counts: list[int] = []

        def _record_params(
            _conn: Any,
            _cursor: Any,
            _statement: str,
            parameters: Any,
            _context: Any,
            executemany: bool,
        ) -> None:
            if not executemany and isinstance(parameters, Sized):
                param_counts.append(len(parameters))

        event.listen(engine, "before_cursor_execute", _record_params)
        try:
            overview = get_france_overview(session)
            assert overview["overview"]["matches_played"] == extra_count + 1
            assert overview["overview"]["total_sets"] == extra_count + 3
            assert max(param_counts, default=0) <= 10

            param_counts.clear()
            inc_report = StatisticsEngine(session).recompute_incremental(all_match_ids)
            assert inc_report.matches_analyzed == extra_count + 1
            assert max(param_counts, default=0) <= DEFAULT_IN_CHUNK_SIZE + 10
        finally:
            event.remove(engine, "before_cursor_execute", _record_params)

    engine.dispose()


def test_match_simulation_events_player_match_detail_and_ffvb_links() -> None:
    """Verify match events/simulation payload, player-match deep dive, and FFVB verification URLs."""
    client, ids = _setup_test_client()

    # 1. Match detail includes events, substitutions/timeouts keys, and FFVB links
    match_data = _get_json(client, f"/api/matches/{ids['match_id']}")
    assert match_data["ffvb_links"]["fdme_url"] is not None
    assert "ffvolley_fdme.php" in match_data["ffvb_links"]["fdme_url"]
    assert "codmatch=SMAA001" in match_data["ffvb_links"]["fdme_url"]
    assert "vbspo_calendrier.php" in match_data["ffvb_links"]["pool_url"]
    assert "planning_club.php" in match_data["ffvb_links"]["home_club_url"]
    assert len(match_data["ffvb_links"]["items"]) == 1
    assert match_data["ffvb_links"]["items"][0]["kind"] == "fdme"

    assert len(match_data["sets"]) == 3
    s1 = match_data["sets"][0]
    assert s1["events"][0]["type"] == "SET_START"
    assert s1["events"][-1]["type"] == "SET_END"
    rally_events = [e for e in s1["events"] if e["type"] == "RALLY"]
    assert len(rally_events) == 25 + 18
    assert rally_events[-1]["home_score"] == 25
    assert rally_events[-1]["away_score"] == 18
    assert "1" in rally_events[0]["home_lineup"]
    assert any(pl["has_detailed_stats"] for pl in match_data["players"])

    # 2. Player-match deep dive endpoint
    pm = _get_json(client, f"/api/matches/{ids['match_id']}/players/{ids['player_id']}")
    assert pm["has_sufficient_data"] is True
    assert pm["player"]["person_id"] == ids["player_id"]
    assert pm["player"]["is_captain"] is True
    assert len(pm["set_presence"]) == 3
    assert pm["set_presence"][0]["started"] is True
    assert pm["set_presence"][0]["starting_pos"] == 1
    assert pm["set_presence"][0]["presence_pct"] == 100.0
    assert len(pm["service_turns"]) >= 3
    assert len(pm["position_stats"]) == 6
    p1_stats = pm["position_stats"][0]
    assert p1_stats["position"] == 1
    assert p1_stats["rallies_played"] > 0
    assert p1_stats["points_won"] + p1_stats["points_lost"] == p1_stats["rallies_played"]
    assert p1_stats["serves_attempted"] > 0
    assert "win_loss_ratio" in p1_stats
    assert "ffvolley_fdme.php" in pm["ffvb_links"]["fdme_url"]

    # Unknown player-match pair returns 404
    assert _get_resp(client, f"/api/matches/{ids['match_id']}/players/999999").status_code == 404

    # 3. Player profile includes rotation_stats, age_estimate (None without youth), has_detailed_stats & FFVB links
    player = _get_json(client, f"/api/players/{ids['player_id']}")
    assert "primary_position" not in player["filtered_summary"]
    assert "rotation_stats" in player["filtered_summary"]
    assert "1" in player["filtered_summary"]["rotation_stats"]
    assert player["age_estimate"] is None
    assert player["matches"][0]["has_detailed_stats"] is True
    assert "ffvolley_fdme.php" in player["matches"][0]["ffvb_fdme_url"]
    assert "planning_club.php" in player["clubs"][0]["ffvb_url"]

    # 4. Club, Team, Pool, Competition, Entity profiles include ONLY page-specific FFVB links
    club = _get_json(client, f"/api/clubs/{ids['club_id']}")
    assert len(club["club"]["ffvb_links"]) == 1
    assert club["club"]["ffvb_links"][0]["kind"] == "club_results"
    assert "planning_club.php" in club["club"]["ffvb_links"][0]["url"]

    team = _get_json(client, f"/api/teams/{ids['team_id']}")
    assert len(team["team"]["ffvb_links"]) == 1
    assert team["team"]["ffvb_links"][0]["kind"] == "pool"
    assert "vbspo_calendrier.php" in team["team"]["ffvb_links"][0]["url"]

    pool = _get_json(client, f"/api/pools/{ids['pool_id']}")
    assert len(pool["pool"]["ffvb_links"]) == 1
    assert pool["pool"]["ffvb_links"][0]["kind"] == "pool"
    assert "vbspo_calendrier.php" in pool["pool"]["ffvb_links"][0]["url"]

    comp = _get_json(client, f"/api/competitions/{ids['comp_id']}")
    assert len(comp["competition"]["ffvb_links"]) == 1
    assert comp["competition"]["ffvb_links"][0]["kind"] == "competition"
    assert "vbspo_home.php" in comp["competition"]["ffvb_links"][0]["url"]

    ent = _get_json(client, f"/api/entities/{ids['entity_id']}")
    assert len(ent["entity"]["ffvb_links"]) == 1
    assert ent["entity"]["ffvb_links"][0]["kind"] == "competition"
    assert "vbspo_home.php" in ent["entity"]["ffvb_links"][0]["url"]

    matches_list = _get_json(client, "/api/matches")
    assert "ffvolley_fdme.php" in matches_list["items"][0]["ffvb_fdme_url"]
    clubs_list = _get_json(client, "/api/clubs")
    assert "planning_club.php" in clubs_list["items"][0]["ffvb_url"]
    pools_list = _get_json(client, "/api/pools")
    assert "vbspo_calendrier.php" in pools_list["items"][0]["ffvb_url"]
    comps_list = _get_json(client, "/api/competitions")
    assert "vbspo_home.php" in comps_list["items"][0]["ffvb_url"]
    entities_list = _get_json(client, "/api/entities")
    assert "vbspo_home.php" in entities_list["items"][0]["ffvb_url"]

    # SPA route for player-match page serves index.html
    assert _get_resp(client, f"/matches/{ids['match_id']}/players/{ids['player_id']}").status_code == 200
    assert _get_resp(client, "/static/views_match.js").status_code == 200
    assert _get_resp(client, "/static/error_report_ui.js").status_code == 200


def test_error_reporting_categories_and_crud() -> None:
    """Verify predefined + custom error categories and error report lifecycle."""
    client, ids = _setup_test_client()

    # 1. Predefined categories are seeded and ordered contextually for clubs
    cats_club = _get_json(client, "/api/error-reports/categories", entity_type="club")
    slugs = [c["slug"] for c in cats_club["categories"]]
    assert "WRONG_LOGO" in slugs
    assert "WRONG_LEVEL_CLASSIFICATION" in slugs
    assert cats_club["categories"][0]["recommended"] is True
    assert slugs[-1] == "OTHER"

    # 2. Submit report using a predefined category (anonymous)
    wrong_logo = next(c for c in cats_club["categories"] if c["slug"] == "WRONG_LOGO")
    res_create = client.post(
        "/api/error-reports",
        json={
            "category_id": wrong_logo["id"],
            "entity_type": "club",
            "entity_id": ids["club_id"],
            "entity_label": "Lyon Volley",
            "page_url": f"/clubs/{ids['club_id']}",
            "message": "Le logo affiché correspond à un autre club du Rhône.",
            "expected_value": "https://exemple.fr/bon-logo.png",
        },
    )
    assert res_create.status_code == 201
    created_payload = res_create.json()
    assert created_payload["created_category"] is False
    report_1 = created_payload["report"]
    assert report_1["category_slug"] == "WRONG_LOGO"
    assert report_1["status"] == "OPEN"
    assert report_1["entity_type"] == "club"

    # 3. Submit report while creating a new custom category on the fly
    res_custom = client.post(
        "/api/error-reports",
        json={
            "new_category_label": "Horaire de gymnase erroné",
            "entity_type": "match",
            "entity_id": ids["match_id"],
            "entity_label": "SMAA001",
            "page_url": f"/matches/{ids['match_id']}",
            "season_code": "2025/2026",
            "message": "Le match a démarré à 20h30 et non 19h00.",
        },
    )
    assert res_custom.status_code == 201
    custom_payload = res_custom.json()
    assert custom_payload["created_category"] is True
    assert custom_payload["category"]["is_predefined"] is False
    assert custom_payload["category"]["label"] == "Horaire de gymnase erroné"
    report_2 = custom_payload["report"]

    # 4. Unauthenticated mutations on categories/reports are rejected (401)
    assert client.post("/api/error-reports/categories", json={"label": "Test"}).status_code == 401
    assert client.patch(f"/api/error-reports/{report_1['id']}", json={"status": "RESOLVED"}).status_code == 401
    assert client.delete(f"/api/error-reports/{report_2['id']}").status_code == 401

    # Sign in to manage categories & reports
    reg = client.post(
        "/api/auth/register",
        json={"email": "moderator@spyke.fr", "password": "ModeratorPassword123!"},
    )
    assert reg.status_code == 201

    # Creating the same custom category (case/accent insensitive) reuses existing one
    res_dup = client.post(
        "/api/error-reports/categories",
        json={"label": "  horaire de gymnase errone "},
    )
    assert res_dup.status_code == 201
    assert res_dup.json()["created"] is False
    assert res_dup.json()["category"]["id"] == custom_payload["category"]["id"]

    # 5. List & filter error reports
    all_reports = _get_json(client, "/api/error-reports")
    assert all_reports["summary"]["total_all"] == 2
    assert all_reports["summary"]["open_count"] == 2

    club_reports = _get_json(client, "/api/error-reports", entity_type="club", q="Rhône")
    assert club_reports["total"] == 1
    assert club_reports["items"][0]["id"] == report_1["id"]

    # 6. Update status -> RESOLVED, then reopen -> OPEN
    res_patch = client.patch(
        f"/api/error-reports/{report_1['id']}",
        json={"status": "RESOLVED", "resolution_note": "Logo corrigé via studio."},
    )
    assert res_patch.status_code == 200
    assert res_patch.json()["report"]["status"] == "RESOLVED"
    assert res_patch.json()["report"]["resolved_at"] is not None

    res_reopen = client.patch(
        f"/api/error-reports/{report_1['id']}",
        json={"status": "OPEN"},
    )
    assert res_reopen.status_code == 200
    assert res_reopen.json()["report"]["resolved_at"] is None

    # 7. Delete report
    res_del = client.delete(f"/api/error-reports/{report_2['id']}")
    assert res_del.status_code == 200
    assert res_del.json()["deleted"] is True
    after_del = _get_json(client, "/api/error-reports")
    assert after_del["summary"]["total_all"] == 1

    # 8. Validation rejects empty message or missing category
    bad_res = client.post(
        "/api/error-reports",
        json={"page_url": "/france", "message": "Erreur sans catégorie"},
    )
    assert bad_res.status_code == 400


def test_page_specific_ffvb_links() -> None:
    """Verify each detail page exposes only its own page-specific FFVB verification link(s)."""
    client, ids = _setup_test_client()

    match_data = _get_json(client, f"/api/matches/{ids['match_id']}")
    assert len(match_data["ffvb_links"]["items"]) == 1
    assert match_data["ffvb_links"]["items"][0]["kind"] == "fdme"
    assert "ffvolley_fdme.php" in match_data["ffvb_links"]["items"][0]["url"]

    pm = _get_json(client, f"/api/matches/{ids['match_id']}/players/{ids['player_id']}")
    assert len(pm["ffvb_links"]["items"]) == 1
    assert pm["ffvb_links"]["items"][0]["kind"] == "fdme"

    club = _get_json(client, f"/api/clubs/{ids['club_id']}")
    assert len(club["club"]["ffvb_links"]) == 1
    assert club["club"]["ffvb_links"][0]["kind"] == "club_results"
    assert "planning_club.php" in club["club"]["ffvb_links"][0]["url"]

    team = _get_json(client, f"/api/teams/{ids['team_id']}")
    assert len(team["team"]["ffvb_links"]) == 1
    assert team["team"]["ffvb_links"][0]["kind"] == "pool"
    assert "vbspo_calendrier.php" in team["team"]["ffvb_links"][0]["url"]

    pool = _get_json(client, f"/api/pools/{ids['pool_id']}")
    assert len(pool["pool"]["ffvb_links"]) == 1
    assert pool["pool"]["ffvb_links"][0]["kind"] == "pool"
    assert "vbspo_calendrier.php" in pool["pool"]["ffvb_links"][0]["url"]

    comp = _get_json(client, f"/api/competitions/{ids['comp_id']}")
    assert len(comp["competition"]["ffvb_links"]) == 1
    assert comp["competition"]["ffvb_links"][0]["kind"] == "competition"
    assert "vbspo_home.php" in comp["competition"]["ffvb_links"][0]["url"]

    ent = _get_json(client, f"/api/entities/{ids['entity_id']}")
    assert len(ent["entity"]["ffvb_links"]) == 1
    assert ent["entity"]["ffvb_links"][0]["kind"] == "competition"
    assert "vbspo_home.php" in ent["entity"]["ffvb_links"][0]["url"]

    assert _get_resp(client, "/static/error_report_ui.js").status_code == 200
