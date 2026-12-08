"""Tests for the redesigned Spyke home showcase API (Pro A matchday, monthly & intensity distributions, news)."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from spyke.domain.enums import (
    Category,
    Division,
    Echelon,
    Gender,
    MatchStatus,
    Side,
)
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    EntityModel,
    MatchModel,
    MatchSetModel,
    NewsItemModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
)
from spyke.web.analytics import _compute_home_distributions, _compute_pro_a_latest
from spyke.web.app import create_app


def _build_home_test_db() -> tuple[TestClient, Any]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    with Session(engine) as s:
        s26 = SeasonModel(
            code="2026/2027",
            start_year=2026,
            start_date=date(2026, 9, 1),
            end_date=date(2027, 8, 31),
        )
        ent = EntityModel(code_ffvb="LNV", name="Ligue Nationale de Volley", echelon=Echelon.NATIONAL)
        s.add_all([s26, ent])
        s.flush()

        c_tours = ClubModel(
            code_ffvb="0370001",
            name="TOURS Volley-Ball",
            league_id=ent.id,
            colors=["BLEU", "BLANC"],
            logo_path="tours.png",
            logo_status="VERIFIED",
        )
        c_paris = ClubModel(code_ffvb="0750001", name="PARIS Volley", league_id=ent.id, colors=["ROUGE"])
        c_cannes = ClubModel(
            code_ffvb="0060001",
            name="RC CANNES",
            league_id=ent.id,
            logo_path="cannes.png",
            logo_status="AUTO",
        )
        c_nantes = ClubModel(code_ffvb="0440001", name="NEPTUNES de NANTES", league_id=ent.id)
        s.add_all([c_tours, c_paris, c_cannes, c_nantes])
        s.flush()

        comp_m = CompetitionModel(
            season_id=s26.id,
            organizer_id=ent.id,
            name="1ERE DIVISION MASCULINE",
            normalized_name="1ERE DIVISION MASCULINE",
            echelon=Echelon.NATIONAL,
        )
        comp_f = CompetitionModel(
            season_id=s26.id,
            organizer_id=ent.id,
            name="1ERE DIVISION FEMININE",
            normalized_name="1ERE DIVISION FEMININE",
            echelon=Echelon.NATIONAL,
        )
        s.add_all([comp_m, comp_f])
        s.flush()

        pool_m = PoolModel(
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_m.id,
            code="D1M",
            name="D1M - ALTERNA VOLSTAR",
            category=Category.SENIOR,
            gender=Gender.MASCULIN,
            division=Division.PRO_A,
            echelon=Echelon.NATIONAL,
        )
        pool_f = PoolModel(
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_f.id,
            code="D1F",
            name="D1F - SAFORELLE VOLSTAR",
            category=Category.SENIOR,
            gender=Gender.FEMININ,
            division=Division.PRO_A,
            echelon=Echelon.NATIONAL,
        )
        s.add_all([pool_m, pool_f])
        s.flush()

        tm_paris = TeamSeasonModel(
            season_id=s26.id,
            competition_id=comp_m.id,
            club_id=c_paris.id,
            pool_id=pool_m.id,
            name="PARIS Volley",
            normalized_name="PARIS VOLLEY",
        )
        tm_tours = TeamSeasonModel(
            season_id=s26.id,
            competition_id=comp_m.id,
            club_id=c_tours.id,
            pool_id=pool_m.id,
            name="TOURS Volley-Ball",
            normalized_name="TOURS VOLLEY BALL",
        )
        tf_cannes = TeamSeasonModel(
            season_id=s26.id,
            competition_id=comp_f.id,
            club_id=c_cannes.id,
            pool_id=pool_f.id,
            name="RC CANNES",
            normalized_name="RC CANNES",
        )
        tf_nantes = TeamSeasonModel(
            season_id=s26.id,
            competition_id=comp_f.id,
            club_id=c_nantes.id,
            pool_id=pool_f.id,
            name="NEPTUNES de NANTES",
            normalized_name="NEPTUNES DE NANTES",
        )
        s.add_all([tm_paris, tm_tours, tf_cannes, tf_nantes])
        s.flush()

        # J8 older match + J9 latest match in D1M
        m_old = MatchModel(
            code="D1M001",
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_m.id,
            pool_id=pool_m.id,
            home_team_id=tm_tours.id,
            away_team_id=tm_paris.id,
            journee=8,
            scheduled_date=date(2026, 11, 28),
            status=MatchStatus.PLAYED,
            home_sets=3,
            away_sets=0,
        )
        m_j9 = MatchModel(
            code="D1M010",
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_m.id,
            pool_id=pool_m.id,
            home_team_id=tm_paris.id,
            away_team_id=tm_tours.id,
            journee=9,
            scheduled_date=date(2026, 12, 5),
            status=MatchStatus.PLAYED,
            home_sets=1,
            away_sets=3,
        )
        # J11 tie-break in D1F
        f_j11 = MatchModel(
            code="D1F011",
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_f.id,
            pool_id=pool_f.id,
            home_team_id=tf_cannes.id,
            away_team_id=tf_nantes.id,
            journee=11,
            scheduled_date=date(2026, 12, 5),
            status=MatchStatus.PLAYED,
            home_sets=3,
            away_sets=2,
        )
        # Future scheduled match + outlier typo date (year 2525) that must be ignored
        m_sched = MatchModel(
            code="D1M020",
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_m.id,
            pool_id=pool_m.id,
            home_team_id=tm_tours.id,
            away_team_id=tm_paris.id,
            journee=10,
            scheduled_date=date(2027, 1, 16),
            status=MatchStatus.SCHEDULED,
        )
        m_typo = MatchModel(
            code="D1M999",
            season_id=s26.id,
            organizer_id=ent.id,
            competition_id=comp_m.id,
            pool_id=pool_m.id,
            home_team_id=tm_tours.id,
            away_team_id=tm_paris.id,
            journee=12,
            scheduled_date=date(2525, 3, 1),
            status=MatchStatus.PLAYED,
            home_sets=3,
            away_sets=0,
        )
        s.add_all([m_old, m_j9, f_j11, m_sched, m_typo])
        s.flush()

        s.add_all(
            [
                MatchSetModel(match_id=m_j9.id, number=1, home_score=25, away_score=22, winner_side=Side.HOME),
                MatchSetModel(match_id=m_j9.id, number=2, home_score=19, away_score=25, winner_side=Side.AWAY),
                MatchSetModel(match_id=m_j9.id, number=3, home_score=21, away_score=25, winner_side=Side.AWAY),
                MatchSetModel(match_id=m_j9.id, number=4, home_score=18, away_score=25, winner_side=Side.AWAY),
                MatchSetModel(match_id=f_j11.id, number=1, home_score=25, away_score=20, winner_side=Side.HOME),
                MatchSetModel(match_id=f_j11.id, number=2, home_score=22, away_score=25, winner_side=Side.AWAY),
                MatchSetModel(match_id=f_j11.id, number=3, home_score=25, away_score=23, winner_side=Side.HOME),
                MatchSetModel(match_id=f_j11.id, number=4, home_score=19, away_score=25, winner_side=Side.AWAY),
                MatchSetModel(match_id=f_j11.id, number=5, home_score=15, away_score=12, winner_side=Side.HOME),
            ]
        )

        s.add(
            NewsItemModel(
                criterion_code="UPSET_STANDINGS",
                category="upset",
                entity_scope="team",
                title="Surprise du classement",
                headline="PARIS Volley accroche TOURS",
                summary="D1M · Match intense.",
                highlight_value="3–1",
                route=f"/matches/{m_j9.id}",
                match_id=m_j9.id,
                club_id=c_tours.id,
                event_date=date(2026, 12, 5),
                score=2.0,
                window_start=date(2026, 11, 21),
                window_end=date(2026, 12, 5),
                is_active=True,
                metadata_json={"club_name": "TOURS Volley-Ball"},
            )
        )
        s.commit()

    app = create_app(engine=engine)
    return TestClient(app), engine


def test_pro_a_latest_and_home_distributions() -> None:
    client, engine = _build_home_test_db()

    with Session(engine) as s:
        pro_a = _compute_pro_a_latest(s)
        assert pro_a["masculin"] is not None
        assert pro_a["masculin"]["journee"] == 9
        assert len(pro_a["masculin"]["matches"]) == 1
        m_row = pro_a["masculin"]["matches"][0]
        assert m_row["winner_side"] == "AWAY"
        assert m_row["away_logo_url"] is not None and "/api/clubs/" in m_row["away_logo_url"]
        assert m_row["home_logo_url"] is None
        assert m_row["set_scores"] == ["25-22", "19-25", "21-25", "18-25"]

        assert pro_a["feminin"] is not None
        assert pro_a["feminin"]["journee"] == 11
        f_row = pro_a["feminin"]["matches"][0]
        assert f_row["winner_side"] == "HOME"
        assert f_row["is_tiebreak"] is True
        assert f_row["home_logo_url"] is not None

        dists = _compute_home_distributions(s)
        seasons = dists["monthly_distribution"]["seasons"]
        assert len(seasons) == 1
        assert seasons[0]["season"] == "2026/2027"
        # Outlier 2525-03 must be excluded (only Nov 1, Dec 2, Jan 1 scheduled = 4 total)
        assert seasons[0]["total"] == 4
        assert seasons[0]["played"] == 3
        assert seasons[0]["scheduled"] == 1

    home = cast(dict[str, Any], client.get("/api/home").json())
    assert home["pro_a_latest"]["masculin"]["journee"] == 9
    assert home["pro_a_latest"]["feminin"]["journee"] == 11
    assert home["monthly_distribution"]["months"][0] == "Sept"
    assert len(home["set_distribution"]) == 3
    assert len(home["echelon_distribution"]) >= 1
    assert home["news"][0]["club_logo_url"] is not None
    assert home["personalized"]["authenticated"] is False

    # Authenticated user receives personalized payload and can still load home
    reg = client.post(
        "/api/auth/register",
        json={"email": "home_user@example.com", "password": "password123", "display_name": "Alex"},
    )
    assert reg.status_code in (200, 201)
    auth_home = cast(dict[str, Any], client.get("/api/home").json())
    assert auth_home["personalized"]["authenticated"] is True

    # Static assets load cleanly
    for path in ("/", "/static/views_analytics.js", "/static/charts.js", "/static/styles.css"):
        resp = client.get(path)
        assert resp.status_code == 200
