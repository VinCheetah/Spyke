"""Tests for user accounts, Google/Microsoft OAuth, entity follows, and personalized news feeds."""

from __future__ import annotations

from datetime import date, time
from typing import Any, cast
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from spyke.application.accounts.oauth import build_oauth_authorize_url, exchange_oauth_callback
from spyke.application.accounts.security import (
    hash_password,
    sign_oauth_state,
    verify_oauth_state,
    verify_password,
)
from spyke.application.imports.ingestion import IngestionDataset, SpykeIngestionService
from spyke.application.statistics import StatisticsEngine
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, MatchStatus, RoleReferee, Side
from spyke.infrastructure.database.base import Base
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    EntityModel,
    MatchModel,
    PersonModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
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
    SetRecord,
    TeamDataRecord,
    TeamRecord,
    TeamSetDataRecord,
    VenueRecord,
)
from spyke.web.app import create_app


def _build_rich_dataset() -> IngestionDataset:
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
            score=("3", "2"),
            sets=[(25, 18), (20, 25), (22, 25), (25, 21), (19, 17)],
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

    def _make_set(num: int, h_pts: int, a_pts: int, *, big_run: bool = False) -> SetRecord:
        # Give player #1 a 6-point service run in set 1
        srv_1 = [1, 2, 3, 4, 5, 6, 15] if big_run else [4, 15]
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
                won=h_pts > a_pts,
                services={1: srv_1, 2: [8, 18], 3: [10, 20], 4: [12, 22], 5: [14, h_pts], 6: [13]},
            ),
            right_team_data=TeamSetDataRecord(
                is_A_team=False,
                formation={1: "11", 2: "12", 3: "13", 4: "14", 5: "15", 6: "16"},
                first_server=False,
                had_initial_x=True,
                points=a_pts,
                won=a_pts > h_pts,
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
        away_sets=2,
        start_time="20:00",
        end_time="22:05",
        total_duration_minutes=125,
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
        sets=[
            _make_set(1, 25, 18, big_run=True),
            _make_set(2, 20, 25),
            _make_set(3, 22, 25),
            _make_set(4, 25, 21),
            _make_set(5, 19, 17),
        ],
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


def _setup_client() -> tuple[Any, dict[str, int]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    dataset = _build_rich_dataset()
    with Session(engine) as session:
        SpykeIngestionService(session).ingest(dataset, import_type="test")
        StatisticsEngine(session).recompute_all()

        season = session.scalar(select(SeasonModel).limit(1))
        pool = session.scalar(select(PoolModel).where(PoolModel.code == "SMA"))
        comp = session.scalar(select(CompetitionModel).limit(1))
        ent = session.scalar(select(EntityModel).limit(1))
        lyon_ts = session.scalar(select(TeamSeasonModel).where(TeamSeasonModel.name == "AS LYON 1"))
        bron_ts = session.scalar(select(TeamSeasonModel).where(TeamSeasonModel.name == "VB BRON 1"))
        venue = session.scalar(select(VenueModel).limit(1))
        assert season and pool and comp and ent and lyon_ts and bron_ts

        # Add an upcoming scheduled match for calendar / agenda verification
        session.add(
            MatchModel(
                code="SMAA002",
                season_id=season.id,
                organizer_id=ent.id,
                competition_id=comp.id,
                pool_id=pool.id,
                venue_id=venue.id if venue else None,
                home_team_id=bron_ts.id,
                away_team_id=lyon_ts.id,
                journee=2,
                scheduled_date=date(2025, 11, 17),
                scheduled_time=time(20, 30),
                status=MatchStatus.SCHEDULED,
            )
        )
        session.commit()

        ids = {
            "player_id": int(session.scalar(select(PersonModel.id).where(PersonModel.licence == "1000001")) or 0),
            "coach_id": int(session.scalar(select(PersonModel.id).where(PersonModel.full_name == "COACH LYON")) or 0),
            "referee_id": int(session.scalar(select(PersonModel.id).where(PersonModel.full_name == "ARBITRE UN")) or 0),
            "club_id": int(session.scalar(select(ClubModel.id).where(ClubModel.code_ffvb == "0690001")) or 0),
            "team_id": lyon_ts.id,
            "pool_id": pool.id,
            "comp_id": comp.id,
            "venue_id": venue.id if venue else 0,
            "entity_id": ent.id,
        }

    app = create_app(engine=engine)
    return cast(Any, TestClient(app)), ids


def test_security_hashing_and_oauth_state() -> None:
    hashed = hash_password("VolleyPass2026!")
    assert hashed.startswith("scrypt$")
    assert verify_password("VolleyPass2026!", hashed) is True
    assert verify_password("WrongPass", hashed) is False
    assert verify_password("anything", None) is False

    signed = sign_oauth_state({"provider": "google", "next": "/following"}, "secret-key")
    decoded = verify_oauth_state(signed, "secret-key")
    assert decoded["provider"] == "google"
    assert decoded["next"] == "/following"


def test_email_account_lifecycle_and_auth() -> None:
    client, _ids = _setup_client()

    # Initially unauthenticated
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is False

    # Protected route requires auth
    assert client.get("/api/me/follows").status_code == 401

    # Validation errors on bad email / short password
    bad = client.post("/api/auth/register", json={"email": "not-an-email", "password": "password123"})
    assert bad.status_code == 400
    bad_pw = client.post("/api/auth/register", json={"email": "user@example.com", "password": "123"})
    assert bad_pw.status_code == 400

    # Register account
    reg = client.post(
        "/api/auth/register",
        json={"email": "Vincent.Test@Example.FR", "password": "MonSuperMotDePasse!", "display_name": "Vincent"},
    )
    assert reg.status_code == 201
    reg_body = reg.json()
    assert reg_body["authenticated"] is True
    assert reg_body["user"]["email"] == "vincent.test@example.fr"
    assert reg_body["user"]["display_name"] == "Vincent"
    assert reg_body["user"]["has_password"] is True

    # Duplicate email returns 409
    dup = client.post(
        "/api/auth/register",
        json={"email": "vincent.test@example.fr", "password": "AnotherPassword123"},
    )
    assert dup.status_code == 409

    # Update profile & preferences
    upd = client.patch(
        "/api/auth/me",
        json={"display_name": "Coach Vincent", "preferences": {"news_window_days": 30, "include_upcoming": True}},
    )
    assert upd.status_code == 200
    assert upd.json()["user"]["display_name"] == "Coach Vincent"
    assert upd.json()["user"]["preferences"]["news_window_days"] == 30

    # Change password
    cp_bad = client.post(
        "/api/auth/change-password",
        json={"current_password": "wrong", "new_password": "NewPassword123!"},
    )
    assert cp_bad.status_code == 401
    cp_ok = client.post(
        "/api/auth/change-password",
        json={"current_password": "MonSuperMotDePasse!", "new_password": "NewPassword123!"},
    )
    assert cp_ok.status_code == 200

    # Logout revokes session
    out = client.post("/api/auth/logout")
    assert out.status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is False
    assert client.get("/api/me/follows").status_code == 401

    # Login with new password
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "vincent.test@example.fr", "password": "MonSuperMotDePasse!"},
    )
    assert bad_login.status_code == 401

    good_login = client.post(
        "/api/auth/login",
        json={"email": "vincent.test@example.fr", "password": "NewPassword123!"},
    )
    assert good_login.status_code == 200
    assert good_login.json()["user"]["display_name"] == "Coach Vincent"

    # Delete account
    deleted = client.delete("/api/auth/me")
    assert deleted.status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is False


def test_google_oauth_flow_and_account_linking() -> None:
    client, _ids = _setup_client()

    # Unconfigured provider returns 503
    unconf = client.get("/api/auth/oauth/google/login", follow_redirects=False)
    assert unconf.status_code == 503

    with (
        patch("spyke.application.accounts.oauth.settings.google_client_id", "google-cid"),
        patch("spyke.application.accounts.oauth.settings.google_client_secret", "google-csec"),
        patch("spyke.application.accounts.oauth.settings.secret_key", "test-secret"),
    ):
        prov = client.get("/api/auth/providers").json()
        google_prov = next(p for p in prov["providers"] if p["provider"] == "google")
        assert google_prov["enabled"] is True

        # Authorize URL redirects to Google with PKCE & state (verifier kept out of URL)
        auth_url, state, verifier = build_oauth_authorize_url(
            "google",
            redirect_uri="http://testserver/api/auth/oauth/google/callback",
            next_path="/following",
        )
        assert "accounts.google.com" in auth_url
        assert "code_challenge_method=S256" in auth_url
        assert verifier not in state

        # Mock token + userinfo HTTP exchange via httpx.MockTransport
        def _handler(request: httpx.Request) -> httpx.Response:
            if "oauth2.googleapis.com/token" in str(request.url):
                return httpx.Response(200, json={"access_token": "ya29.mock-token"})
            if "openidconnect.googleapis.com/v1/userinfo" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "sub": "google-sub-12345",
                        "email": "joueur.gmail@gmail.com",
                        "email_verified": True,
                        "name": "Léo Gmail",
                        "picture": "https://example.com/avatar.png",
                    },
                )
            return httpx.Response(404)

        with httpx.Client(transport=httpx.MockTransport(_handler)) as mock_http:
            info, next_path = exchange_oauth_callback(
                "google",
                code="mock-auth-code",
                state=state,
                redirect_uri="http://testserver/api/auth/oauth/google/callback",
                code_verifier=verifier,
                http_client=mock_http,
            )
            assert info.email == "joueur.gmail@gmail.com"
            assert info.email_verified is True
            assert next_path == "/following"

        # Callback without CSRF cookie is rejected
        bad_cb = client.get(
            "/api/auth/oauth/google/callback",
            params={"code": "mock-code", "state": state},
            follow_redirects=False,
        )
        assert bad_cb.status_code == 302
        assert "oauth_error=" in bad_cb.headers["location"]

        # Simulate browser starting OAuth login (sets HttpOnly state/verifier cookie) then hitting callback
        login_res = client.get("/api/auth/oauth/google/login", follow_redirects=False)
        assert login_res.status_code == 302
        from urllib.parse import parse_qs, urlparse

        cookie_state = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]
        with patch(
            "spyke.web.auth.exchange_oauth_callback",
            return_value=(info, "/following"),
        ):
            cb = client.get(
                "/api/auth/oauth/google/callback",
                params={"code": "mock-code", "state": cookie_state},
                follow_redirects=False,
            )
            assert cb.status_code == 302
            assert cb.headers["location"] == "/following"

        me = client.get("/api/auth/me").json()
        assert me["authenticated"] is True
        assert me["user"]["email"] == "joueur.gmail@gmail.com"
        assert me["user"]["email_verified"] is True
        assert me["user"]["has_password"] is False
        assert me["user"]["oauth_providers"] == ["google"]

        # OAuth user can set a password without providing a current_password
        set_pw = client.post("/api/auth/change-password", json={"new_password": "AddedPassword123!"})
        assert set_pw.status_code == 200
        assert client.get("/api/auth/me").json()["user"]["has_password"] is True


def test_follows_suggestions_personalized_feed_and_ics() -> None:
    client, ids = _setup_client()

    reg = client.post(
        "/api/auth/register",
        json={"email": "supporter@volley.fr", "password": "SupporterPassword1!"},
    )
    assert reg.status_code == 201

    # Invalid type or missing ID
    assert client.post("/api/me/follows", json={"entity_type": "invalid", "entity_id": 1}).status_code == 400
    assert client.post("/api/me/follows", json={"entity_type": "club", "entity_id": 999999}).status_code == 404

    # Follow player first -> should generate contextual suggestions (club & team)
    r_player = client.post(
        "/api/me/follows",
        json={"entity_type": "player", "entity_id": ids["player_id"], "is_pinned": True, "note": "Mon passeur"},
    )
    assert r_player.status_code == 201
    assert r_player.json()["item"]["is_pinned"] is True
    assert r_player.json()["item"]["note"] == "Mon passeur"

    follows_list = client.get("/api/me/follows").json()
    assert follows_list["total"] == 1
    assert any(s["entity_type"] in {"club", "team"} for s in follows_list["suggestions"])

    # Follow all remaining entity types
    for et, key in (
        ("club", "club_id"),
        ("team", "team_id"),
        ("coach", "coach_id"),
        ("referee", "referee_id"),
        ("pool", "pool_id"),
        ("competition", "comp_id"),
        ("venue", "venue_id"),
        ("entity", "entity_id"),
    ):
        resp = client.post("/api/me/follows", json={"entity_type": et, "entity_id": ids[key]})
        assert resp.status_code == 201, f"Failed to follow {et}: {resp.text}"

    all_follows = client.get("/api/me/follows").json()
    assert all_follows["total"] == 9

    # Update follow metadata (pin & note)
    patched = client.patch(
        f"/api/me/follows/club/{ids['club_id']}",
        json={"is_pinned": True, "note": "Club favori"},
    )
    assert patched.status_code == 200
    assert patched.json()["item"]["is_pinned"] is True
    assert patched.json()["item"]["note"] == "Club favori"

    # Personalized feed contains highlights (5-set tiebreak, overtime set 19-17, service run), results, and upcoming
    feed = client.get("/api/me/feed", params={"window_days": 30}).json()
    assert feed["followed_count"] == 9
    assert feed["summary"]["highlights"] >= 1
    assert feed["summary"]["results"] >= 1
    assert feed["summary"]["upcoming"] >= 1
    assert any(item["matched_entities"] for item in feed["items"])

    # Filter feed down to single entity & kind
    player_feed = client.get(
        "/api/me/feed",
        params={"entity_type": "player", "entity_id": ids["player_id"], "kind": "highlight"},
    ).json()
    assert all(item["kind"] == "highlight" for item in player_feed["items"])

    # Home endpoint includes personalized block for logged-in user
    home = cast(dict[str, Any], client.get("/api/home").json())
    assert home["personalized"]["authenticated"] is True
    assert home["personalized"]["followed_count"] == 9
    assert len(home["personalized"]["items"]) >= 1

    # iCalendar export includes upcoming match
    ics_resp = client.get("/api/me/calendar.ics")
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]
    assert "BEGIN:VCALENDAR" in ics_resp.text
    assert "BEGIN:VEVENT" in ics_resp.text
    assert "VB BRON 1 vs AS LYON 1" in ics_resp.text

    # Unfollow one entity
    del_resp = client.delete(f"/api/me/follows/venue/{ids['venue_id']}")
    assert del_resp.status_code == 200
    assert del_resp.json()["following"] is False
    assert client.get("/api/me/follows").json()["total"] == 8
