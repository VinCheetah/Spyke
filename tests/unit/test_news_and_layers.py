"""Unit and integration tests for recent news curation, multi-facet DB reporting, precomputation, CLI, and Web API."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from typer.testing import CliRunner

from spyke.application.database.layers import DatabaseLayerManager, upsert_layer_state
from spyke.application.database.precompute import PrecomputeService
from spyke.application.news.registry import NEWS_CRITERIA_REGISTRY, get_criteria_registry_summary
from spyke.application.news.service import NewsGenerationService, get_active_news
from spyke.application.statistics.engine import StatisticsEngine
from spyke.cli.app import app as cli_app
from spyke.domain.enums import Category, Division, Echelon, Gender, MatchStatus, PlayFormat, Side
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    CompetitionModel,
    DatabaseLayerStateModel,
    EntityModel,
    MatchModel,
    MatchPlayerModel,
    MatchSetModel,
    MatchSetTeamModel,
    NewsItemModel,
    PersonModel,
    PlayerRoleEstimateModel,
    PoolModel,
    PrecomputedAnalyticsModel,
    SeasonModel,
    TeamModel,
    TeamSeasonModel,
)
from spyke.infrastructure.database.session import init_database
from spyke.web.app import create_app


def _seed_rich_recent_world(session: Session) -> dict[str, int]:
    """Create played recent matches triggering several distinct news criteria plus a future typo match."""
    today = date.today()
    d_recent = today - timedelta(days=2)
    d_week_ago = today - timedelta(days=9)

    season = SeasonModel(
        code="2025/2026",
        start_year=2025,
        start_date=date(2025, 9, 1),
        end_date=date(2026, 6, 30),
    )
    entity = EntityModel(code_ffvb="LIRA", name="Ligue Auvergne-Rhône-Alpes", echelon=Echelon.REGIONAL)
    session.add_all([season, entity])
    session.flush()

    comp = CompetitionModel(
        season_id=season.id,
        organizer_id=entity.id,
        name="Régionale 1",
        normalized_name="regionale 1",
        echelon=Echelon.REGIONAL,
    )
    session.add(comp)
    session.flush()

    pool = PoolModel(
        competition_id=comp.id,
        season_id=season.id,
        organizer_id=entity.id,
        code="R1M1",
        name="R1 Masculine Poule A",
        gender=Gender.MASCULIN,
        category=Category.SENIOR,
        echelon=Echelon.REGIONAL,
        division=Division.REGIONALE_1,
        play_format=PlayFormat.SIX_VS_SIX,
    )
    addr = AddressModel(
        raw_address="10 Rue du Volley, 69000 Lyon",
        city="Lyon",
        postal_code="69000",
        department="69",
        latitude=45.76,
        longitude=4.83,
    )
    session.add_all([pool, addr])
    session.flush()

    clubs: list[ClubModel] = []
    teams: list[TeamSeasonModel] = []
    for i in range(6):
        c = ClubModel(
            code_ffvb=f"CLB{i}",
            name=f"Volley Club {i}",
            address_id=addr.id,
            city="Lyon",
            department="69",
            logo_status="MATCHED" if i < 3 else "UNCHECKED",
            logo_path=f"logos/clb{i}.png" if i < 3 else None,
        )
        session.add(c)
        session.flush()
        tm = TeamModel(name=f"VC {i} 1", normalized_name=f"vc {i} 1", club_id=c.id)
        session.add(tm)
        session.flush()
        ts = TeamSeasonModel(
            season_id=season.id,
            competition_id=comp.id,
            pool_id=pool.id,
            club_id=c.id,
            team_id=tm.id,
            name=f"VC {i} 1",
            normalized_name=f"vc {i} 1",
        )
        session.add(ts)
        clubs.append(c)
        teams.append(ts)
    session.flush()

    # Star players on team 0 and team 5
    star_p = PersonModel(full_name="LUCAS SERVEUR", normalized_name="lucas serveur", licence="900001")
    other_players = [
        PersonModel(full_name=f"JOUEUR {k}", normalized_name=f"joueur {k}", licence=f"9001{k:02d}")
        for k in range(1, 12)
    ]
    session.add_all([star_p, *other_players])
    session.flush()

    def _add_match(
        code: str,
        dt: date,
        h_idx: int,
        a_idx: int,
        sets_scores: list[tuple[int, int]],
        *,
        with_star: bool = False,
        run_len: int = 3,
    ) -> MatchModel:
        h_sets = sum(1 for hs, as_ in sets_scores if hs > as_)
        a_sets = len(sets_scores) - h_sets
        w_id = teams[h_idx].id if h_sets > a_sets else teams[a_idx].id
        m = MatchModel(
            code=code,
            season_id=season.id,
            organizer_id=entity.id,
            competition_id=comp.id,
            pool_id=pool.id,
            home_team_id=teams[h_idx].id,
            away_team_id=teams[a_idx].id,
            winner_team_id=w_id,
            status=MatchStatus.PLAYED,
            scheduled_date=dt,
            home_sets=h_sets,
            away_sets=a_sets,
            home_total_points=sum(hs for hs, _ in sets_scores),
            away_total_points=sum(as_ for _, as_ in sets_scores),
            has_fdme=True,
        )
        session.add(m)
        session.flush()
        for s_num, (hs, as_) in enumerate(sets_scores, start=1):
            st = MatchSetModel(
                match_id=m.id,
                number=s_num,
                home_score=hs,
                away_score=as_,
                winner_side=Side.HOME if hs > as_ else Side.AWAY,
                first_serving_side=Side.HOME,
            )
            session.add(st)
            session.flush()
            # Provide services & lineup on Set 1 if star runs requested
            h_pids = [star_p.id if (with_star and j == 0) else other_players[j].id for j in range(6)]
            a_pids = [other_players[5 + j].id for j in range(6)]
            h_srv = {"1": [run_len, hs]} if hs >= run_len else {"1": [hs]}
            a_srv = {"1": [as_]}
            session.add(
                MatchSetTeamModel(
                    match_set_id=st.id,
                    team_season_id=teams[h_idx].id,
                    side=Side.HOME,
                    is_team_a=True,
                    points=hs,
                    won=hs > as_,
                    first_server=True,
                    had_initial_x=False,
                    pos_1_player_id=h_pids[0],
                    pos_2_player_id=h_pids[1],
                    pos_3_player_id=h_pids[2],
                    pos_4_player_id=h_pids[3],
                    pos_5_player_id=h_pids[4],
                    pos_6_player_id=h_pids[5],
                    formation={str(j + 1): str(j + 1) for j in range(6)},
                    services=h_srv,
                )
            )
            session.add(
                MatchSetTeamModel(
                    match_set_id=st.id,
                    team_season_id=teams[a_idx].id,
                    side=Side.AWAY,
                    is_team_a=False,
                    points=as_,
                    won=as_ > hs,
                    first_server=False,
                    had_initial_x=True,
                    pos_1_player_id=a_pids[0],
                    pos_2_player_id=a_pids[1],
                    pos_3_player_id=a_pids[2],
                    pos_4_player_id=a_pids[3],
                    pos_5_player_id=a_pids[4],
                    pos_6_player_id=a_pids[5],
                    formation={str(j + 1): str(10 + j) for j in range(6)},
                    services=a_srv,
                )
            )
        if with_star:
            for j in range(6):
                pid = star_p.id if j == 0 else other_players[j].id
                session.add(
                    MatchPlayerModel(
                        match_id=m.id, team_season_id=teams[h_idx].id, person_id=pid, side=Side.HOME, jersey=j + 1
                    )
                )
            for j in range(6):
                session.add(
                    MatchPlayerModel(
                        match_id=m.id,
                        team_season_id=teams[a_idx].id,
                        person_id=other_players[5 + j].id,
                        side=Side.AWAY,
                        jersey=j + 1,
                    )
                )
        return m

    # Team 0 builds a 6-match win streak (early history + recent), Team 5 struggles then pulls an upset over Team 0?
    # Build 5 earlier wins for team 0 & 4 losses for team 5 so standings have clear top/bottom separation
    for idx in range(1, 5):
        _add_match(
            f"HIST_0_{idx}",
            today - timedelta(days=30 - idx),
            0,
            idx,
            [(25, 18), (25, 19), (25, 20)],
            with_star=True,
            run_len=4,
        )
        _add_match(f"HIST_5_{idx}", today - timedelta(days=35 - idx), 5, idx, [(18, 25), (19, 25), (20, 25)])

    # Marathon 5-set nail-biter with overtime set (34-32) + big service run on recent date!
    featured_m = _add_match(
        "RECENT_MARATHON",
        d_recent,
        0,
        1,
        [(23, 25), (34, 32), (24, 26), (25, 22), (16, 14)],
        with_star=True,
        run_len=11,
    )
    # 5-match recent win streak match for team 0 too
    _add_match("RECENT_STREAK", d_week_ago, 0, 2, [(25, 17), (25, 18), (25, 21)], with_star=True, run_len=9)

    # Bottom-placed Team 5 beats top-placed Team 1 on recent weekend!
    _add_match("RECENT_UPSET", d_recent, 5, 0, [(25, 22), (25, 21), (26, 24)])

    # Stray future FFVB calendar typo date that must NOT hijack the anchor window
    _add_match("FUTURE_TYPO", today + timedelta(days=400), 2, 3, [(25, 20), (25, 20), (25, 20)])

    session.commit()
    StatisticsEngine(session).recompute_all()
    session.commit()
    return {"match_id": featured_m.id, "player_id": star_p.id, "club_id": clubs[0].id}


def test_news_registry_diversity_and_future_typo_guard() -> None:
    """Recent news honors criteria registry, ignores future typo dates, and enforces diversity caps."""
    engine = create_engine("sqlite:///:memory:")
    init_database(engine)

    reg = get_criteria_registry_summary()
    assert len(reg) >= 12
    assert any(c.code == "MATCH_MARATHON" for c in NEWS_CRITERIA_REGISTRY)

    with Session(engine) as session:
        _seed_rich_recent_world(session)
        rep = NewsGenerationService(session).compute_recent_news(window_days=14, max_items=12)
        session.commit()

        assert rep.window_end is not None
        assert rep.window_end <= date.today()
        assert rep.items_selected > 0
        assert len(rep.by_category) >= 2
        assert len(rep.by_criterion) >= 2

        digest = get_active_news(session, limit=12)
        assert digest["count"] == rep.items_selected
        # Check no news came from the stray +400 days future typo match
        for item in digest["items"]:
            if item["event_date"]:
                assert date.fromisoformat(item["event_date"]) <= date.today()

        stored = session.scalars(select(NewsItemModel).where(NewsItemModel.is_active.is_(True))).all()
        assert len(stored) == rep.items_selected


def test_precompute_service_facets_and_web_endpoints() -> None:
    """PrecomputeService speeds up endpoints, invalidates properly, and Web API exposes facets, news, & roles."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_database(engine)

    with Session(engine) as session:
        ids = _seed_rich_recent_world(session)
        NewsGenerationService(session).compute_recent_news(window_days=14, max_items=12)
        # Seed a role estimate to verify role API + UI exposure cleanly
        session.add(
            PlayerRoleEstimateModel(
                person_id=ids["player_id"],
                primary_role="PASSEUR",
                confidence=0.91,
                role_scores={
                    "PASSEUR": 0.91,
                    "POINTU": 0.04,
                    "RECEPTIONNEUR_ATTAQUANT": 0.03,
                    "CENTRAL": 0.02,
                    "LIBERO": 0.0,
                },
                roles_summary=[{"role": "PASSEUR", "score": 0.91}],
                team_roles={"1": {"role": "PASSEUR", "confidence": 0.91, "matches": 5}},
                evidence_summary={"double_sub_inversion": 2},
                matches_analyzed=5,
            )
        )
        session.commit()

        pre = PrecomputeService(session)
        assert pre.get_cached("home:default") is None
        pre_rep = pre.precompute_all()
        session.commit()
        assert pre_rep.snapshots_written == 7
        assert pre.get_cached("home:default") is not None
        assert pre.get_cached("filters:default") is not None

        layers = DatabaseLayerManager(session).get_all_layers()
        assert len(layers["layers"]) == 6
        assert set(layers["by_key"].keys()) == {"data", "global_stats", "geocoding", "logos", "news", "player_roles"}
        assert layers["by_key"]["global_stats"]["metrics"]["precomputed_snapshots_valid"] == 7
        assert layers["summary"]["total_layers"] == 6

        cleared = pre.invalidate_all()
        session.commit()
        assert cleared == 7
        assert pre.get_cached("home:default") is None
        st = session.scalar(select(DatabaseLayerStateModel).where(DatabaseLayerStateModel.layer == "global_analytics"))
        assert st is not None
        assert st.status == "STALE"

        pre.precompute_all()
        session.commit()
        assert (
            session.scalar(
                select(PrecomputedAnalyticsModel).where(PrecomputedAnalyticsModel.cache_key == "home:default")
            )
            is not None
        )

    client: Any = TestClient(create_app(engine=engine))
    home = client.get("/api/home")
    assert home.status_code == 200
    assert len(home.json()["news"]) > 0
    assert len(home.json()["news_criteria"]) >= 12

    news_res = client.get("/api/news")
    assert news_res.status_code == 200
    assert news_res.json()["count"] > 0

    crit_res = client.get("/api/news/criteria")
    assert crit_res.status_code == 200
    assert crit_res.json()["count"] == len(NEWS_CRITERIA_REGISTRY)

    layers_res = client.get("/api/db/layers")
    assert layers_res.status_code == 200
    assert len(layers_res.json()["layers"]) == 6

    players_res = client.get("/api/players", params={"role": "PASSEUR"})
    assert players_res.status_code == 200
    assert players_res.json()["pagination"]["total"] == 1
    assert players_res.json()["items"][0]["estimated_role"] == "PASSEUR"

    p_detail = client.get(f"/api/players/{ids['player_id']}")
    assert p_detail.status_code == 200
    assert p_detail.json()["role_estimation"]["primary_role"] == "PASSEUR"

    spa_db = client.get("/database")
    assert spa_db.status_code == 200


def test_cli_db_layers_precompute_news_roles_refresh(tmp_path: Path) -> None:
    """``spyke db`` layer & refresh subcommands return valid JSON reports, smart-skip fresh layers, and honor --only."""
    db_file = tmp_path / "cli_test.db"
    url = f"sqlite:///{db_file}"
    engine = create_engine(url)
    init_database(engine)
    with Session(engine) as session:
        _seed_rich_recent_world(session)
    engine.dispose()

    runner = CliRunner()

    res_crit = runner.invoke(cli_app, ["db", "--url", url, "news", "--show-criteria", "--json"])
    assert res_crit.exit_code == 0, res_crit.output
    assert len(json.loads(res_crit.output)) >= 12

    res_refresh = runner.invoke(cli_app, ["db", "--url", url, "refresh", "--skip-ingest", "--offline", "--json"])
    assert res_refresh.exit_code == 0, res_refresh.output
    refresh_data = json.loads(res_refresh.output)
    assert list(refresh_data.keys()) == ["statistics", "player_roles", "news", "precompute"]
    assert refresh_data["precompute"]["snapshots_written"] == 7
    assert refresh_data["news"]["items_selected"] > 0
    assert refresh_data["player_roles"]["players_estimated"] > 0

    # Second run without --force should smart-skip all already-fresh layers
    res_skip = runner.invoke(cli_app, ["db", "--url", url, "refresh", "--skip-ingest", "--offline", "--json"])
    assert res_skip.exit_code == 0, res_skip.output
    skip_data = json.loads(res_skip.output)
    assert skip_data["statistics"]["status"] == "SKIPPED"
    assert skip_data["player_roles"]["status"] == "SKIPPED"
    assert skip_data["news"]["status"] == "SKIPPED"
    assert skip_data["precompute"]["status"] == "SKIPPED"

    # --only with --force recomputes just the selected steps in dependency order
    res_only = runner.invoke(cli_app, ["db", "--url", url, "refresh", "--only", "precompute,news", "--force", "--json"])
    assert res_only.exit_code == 0, res_only.output
    only_data = json.loads(res_only.output)
    assert list(only_data.keys()) == ["news", "precompute"]
    assert only_data["news"]["status"] == "DONE"
    assert only_data["precompute"]["status"] == "DONE"

    res_layers = runner.invoke(cli_app, ["db", "--url", url, "layers", "--json"])
    assert res_layers.exit_code == 0, res_layers.output
    layers_data = json.loads(res_layers.output)
    assert set(layers_data["by_key"].keys()) == {"data", "global_stats", "geocoding", "logos", "news", "player_roles"}
    assert layers_data["by_key"]["global_stats"]["status"] == "READY"

    res_layers_det = runner.invoke(cli_app, ["db", "--url", url, "layers", "--details"])
    assert res_layers_det.exit_code == 0, res_layers_det.output
    assert "Détail des temps par sous-étape" in res_layers_det.output
    assert "global_stats" in res_layers_det.output
    assert res_layers_det.output.count("home:default") == 1

    res_refresh_pretty = runner.invoke(cli_app, ["db", "--url", url, "refresh", "--skip-ingest", "--offline"])
    assert res_refresh_pretty.exit_code == 0, res_refresh_pretty.output
    assert "Actualisation complète terminée" in res_refresh_pretty.output

    res_stats = runner.invoke(cli_app, ["stats", "--url", url, "compute", "--precompute"])
    assert res_stats.exit_code == 0, res_stats.output
    assert "Statistiques calculées" in res_stats.output
    assert "Temps par sous-étape" in res_stats.output


def test_layer_staleness_detection(tmp_path: Path) -> None:
    """``DatabaseLayerManager`` detects cross-layer staleness when ingestion is newer than stats."""
    from datetime import UTC, datetime, timedelta

    db_file = tmp_path / "layer_staleness.db"
    engine = create_engine(f"sqlite:///{db_file}")
    init_database(engine)

    with Session(engine) as session:
        _seed_rich_recent_world(session)
        now = datetime.now(UTC)
        upsert_layer_state(session, layer="ingestion", status="READY", last_run_at=now)
        upsert_layer_state(
            session,
            layer="statistics",
            status="READY",
            last_run_at=now - timedelta(minutes=10),
        )
        session.commit()

        payload = DatabaseLayerManager(session).get_all_layers()
        assert payload["by_key"]["global_stats"]["status"] == "STALE"
        assert payload["by_key"]["global_stats"]["stale_reason"] is not None
    engine.dispose()
