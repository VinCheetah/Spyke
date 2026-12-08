"""Unit and integration tests for the iterative factor-graph PlayerRoleEstimator."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from spyke.application.roles import PlayerRoleEstimator, get_signal_registry_summary
from spyke.domain.enums import (
    Category,
    Division,
    Echelon,
    Gender,
    MatchStatus,
    PlayFormat,
    RolePlayer,
    Side,
)
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    DatabaseFacetStateModel,
    EntityModel,
    MatchModel,
    MatchPlayerModel,
    MatchSetModel,
    MatchSetSubstitutionModel,
    MatchSetTeamModel,
    PersonModel,
    PlayerMatchRoleModel,
    PlayerRoleEstimateModel,
    PoolModel,
    SeasonModel,
    TeamModel,
    TeamSeasonModel,
)
from spyke.infrastructure.database.session import init_database
from spyke.web.app import create_app


def _make_person(session: Session, name: str, idx: int) -> PersonModel:
    p = PersonModel(full_name=name, normalized_name=name.lower(), licence=f"LIC{idx:05d}")
    session.add(p)
    session.flush()
    return p


def _make_base_env(session: Session, *, code_suffix: str = "1") -> dict[str, int]:
    season = SeasonModel(
        code="2025/2026",
        start_year=2025,
        start_date=date(2025, 9, 1),
        end_date=date(2026, 6, 30),
    )
    entity = EntityModel(code_ffvb=f"L{code_suffix}", name=f"Ligue {code_suffix}", echelon=Echelon.REGIONAL)
    session.add_all([season, entity])
    session.flush()

    comp = CompetitionModel(
        season_id=season.id,
        organizer_id=entity.id,
        name=f"Championnat {code_suffix}",
        normalized_name=f"championnat {code_suffix}",
        echelon=Echelon.REGIONAL,
    )
    session.add(comp)
    session.flush()

    pool = PoolModel(
        competition_id=comp.id,
        season_id=season.id,
        organizer_id=entity.id,
        code=f"RFA{code_suffix}",
        name=f"Poule {code_suffix}",
        gender=Gender.FEMININ,
        category=Category.SENIOR,
        echelon=Echelon.REGIONAL,
        division=Division.REGIONALE_1,
        play_format=PlayFormat.SIX_VS_SIX,
    )
    club = ClubModel(code_ffvb=f"C{code_suffix}", name=f"Club {code_suffix}")
    team = TeamModel(name=f"Equipe {code_suffix}", normalized_name=f"equipe {code_suffix}", club_id=club.id)
    session.add_all([pool, club, team])
    session.flush()
    return {
        "season_id": season.id,
        "entity_id": entity.id,
        "comp_id": comp.id,
        "pool_id": pool.id,
        "club_id": club.id,
    }


def _make_team_season(session: Session, env: dict[str, int], name: str) -> TeamSeasonModel:
    t = TeamModel(name=name, normalized_name=name.lower(), club_id=env["club_id"])
    session.add(t)
    session.flush()
    ts = TeamSeasonModel(
        season_id=env["season_id"],
        competition_id=env["comp_id"],
        pool_id=env["pool_id"],
        club_id=env["club_id"],
        team_id=t.id,
        name=name,
        normalized_name=name.lower(),
    )
    session.add(ts)
    session.flush()
    return ts


def _add_played_set_with_valid_timeline(
    session: Session,
    *,
    match: MatchModel,
    set_number: int,
    home_ts_id: int,
    away_ts_id: int,
    home_lineup: list[int],
    away_lineup: list[int],
    home_subs: list[tuple[int, int, int, int, int, bool, int]] | None = None,
    home_first_server: bool = True,
) -> MatchSetModel:
    """Create a 25-22 set with consistent service turns and optional substitutions."""
    st = MatchSetModel(
        match_id=match.id,
        number=set_number,
        home_score=25,
        away_score=22,
        winner_side=Side.HOME,
        first_serving_side=Side.HOME if home_first_server else Side.AWAY,
    )
    session.add(st)
    session.flush()

    home_services = {"1": [2, 15], "2": [4, 18], "3": [6, 20], "4": [8, 22], "5": [10, 25], "6": [12]}
    away_services = {"1": [10], "2": [1, 12], "3": [2, 14], "4": [4, 16], "5": [6, 22], "6": [8]}

    for side, ts_id, lineup, is_first, srv_dict in (
        (
            Side.HOME,
            home_ts_id,
            home_lineup,
            home_first_server,
            home_services if home_first_server else away_services,
        ),
        (
            Side.AWAY,
            away_ts_id,
            away_lineup,
            not home_first_server,
            away_services if home_first_server else home_services,
        ),
    ):
        session.add(
            MatchSetTeamModel(
                match_set_id=st.id,
                team_season_id=ts_id,
                side=side,
                is_team_a=is_first,
                points=25 if side == Side.HOME else 22,
                won=side == Side.HOME,
                first_server=is_first,
                had_initial_x=not is_first,
                pos_1_player_id=lineup[0],
                pos_2_player_id=lineup[1],
                pos_3_player_id=lineup[2],
                pos_4_player_id=lineup[3],
                pos_5_player_id=lineup[4],
                pos_6_player_id=lineup[5],
                formation={str(i + 1): str(i + 1) for i in range(6)},
                services=srv_dict,
            )
        )

    if home_subs:
        for idx, (pos, pin_id, pout_id, ts_score, opp_score, closed, ord_idx) in enumerate(home_subs):
            session.add(
                MatchSetSubstitutionModel(
                    match_set_id=st.id,
                    team_season_id=home_ts_id,
                    side=Side.HOME,
                    position=pos,
                    player_in_id=pin_id,
                    player_out_id=pout_id,
                    team_score=ts_score,
                    opponent_score=opp_score,
                    is_closed=closed,
                    order_index=ord_idx if ord_idx >= 0 else idx,
                )
            )
    session.flush()
    return st


def test_double_sub_identifies_roles_with_closing_and_libero_and_bench() -> None:
    """Double-sub breaks S/OPP via front/back zones, closing confirms without flipping, libero & bench stay clean."""
    engine = create_engine("sqlite:///:memory:")
    init_database(engine)

    with Session(engine) as session:
        env = _make_base_env(session)
        ts_h = _make_team_season(session, env, "Team Home")
        ts_a = _make_team_season(session, env, "Team Away")

        h_starters = [_make_person(session, f"H{i}", i) for i in range(1, 7)]
        h_opp_sub = _make_person(session, "H_OPP_SUB", 7)
        h_s_sub = _make_person(session, "H_S_SUB", 8)
        h_lib = _make_person(session, "H_LIB", 9)
        h_bench = _make_person(session, "H_BENCH", 10)
        a_starters = [_make_person(session, f"A{i}", 100 + i) for i in range(1, 7)]

        match = MatchModel(
            code="M_DOUBLE_1",
            season_id=env["season_id"],
            organizer_id=env["entity_id"],
            competition_id=env["comp_id"],
            pool_id=env["pool_id"],
            home_team_id=ts_h.id,
            away_team_id=ts_a.id,
            winner_team_id=ts_h.id,
            status=MatchStatus.PLAYED,
            scheduled_date=date(2026, 2, 10),
            home_sets=3,
            away_sets=0,
            has_fdme=True,
        )
        session.add(match)
        session.flush()

        for idx, p in enumerate(h_starters, start=1):
            session.add(
                MatchPlayerModel(match_id=match.id, team_season_id=ts_h.id, person_id=p.id, side=Side.HOME, jersey=idx)
            )
        session.add(
            MatchPlayerModel(
                match_id=match.id, team_season_id=ts_h.id, person_id=h_opp_sub.id, side=Side.HOME, jersey=7
            )
        )
        session.add(
            MatchPlayerModel(match_id=match.id, team_season_id=ts_h.id, person_id=h_s_sub.id, side=Side.HOME, jersey=8)
        )
        session.add(
            MatchPlayerModel(
                match_id=match.id, team_season_id=ts_h.id, person_id=h_lib.id, side=Side.HOME, jersey=9, is_libero=True
            )
        )
        session.add(
            MatchPlayerModel(match_id=match.id, team_season_id=ts_h.id, person_id=h_bench.id, side=Side.HOME, jersey=10)
        )
        for idx, p in enumerate(a_starters, start=1):
            session.add(
                MatchPlayerModel(match_id=match.id, team_season_id=ts_a.id, person_id=p.id, side=Side.AWAY, jersey=idx)
            )

        # At 10-6, HOME rot 5 puts P1 at Zone 3 (FRONT -> S out, OPP in) & P4 at Zone 6 (BACK -> OPP out, S in).
        # Both close at 15-10 with FFVB-style order_index grouping by position.
        double_sub_events = [
            (1, h_opp_sub.id, h_starters[0].id, 10, 6, True, 0),
            (1, h_starters[0].id, h_opp_sub.id, 15, 10, True, 1),
            (4, h_s_sub.id, h_starters[3].id, 10, 6, True, 2),
            (4, h_starters[3].id, h_s_sub.id, 15, 10, True, 3),
        ]
        _add_played_set_with_valid_timeline(
            session,
            match=match,
            set_number=1,
            home_ts_id=ts_h.id,
            away_ts_id=ts_a.id,
            home_lineup=[p.id for p in h_starters],
            away_lineup=[p.id for p in a_starters],
            home_subs=double_sub_events,
        )
        session.commit()

        rep = PlayerRoleEstimator(session).estimate_all()
        assert rep.double_subs_detected == 1

        est_by_pid = {e.person_id: e for e in session.scalars(select(PlayerRoleEstimateModel)).all()}
        assert est_by_pid[h_starters[0].id].primary_role == RolePlayer.PASSEUR
        assert est_by_pid[h_starters[0].id].confidence >= 0.70
        assert est_by_pid[h_starters[3].id].primary_role == RolePlayer.POINTU
        assert est_by_pid[h_opp_sub.id].primary_role == RolePlayer.POINTU
        assert est_by_pid[h_s_sub.id].primary_role == RolePlayer.PASSEUR

        # Cyclic propagation extends to P2/P5 (R4) and P3/P6 (MB); symmetric Away stays INDETERMINE
        assert est_by_pid[h_starters[1].id].primary_role == RolePlayer.RECEPTIONNEUR_ATTAQUANT
        assert est_by_pid[h_starters[4].id].primary_role == RolePlayer.RECEPTIONNEUR_ATTAQUANT
        assert est_by_pid[h_starters[2].id].primary_role == RolePlayer.CENTRAL
        assert est_by_pid[h_starters[5].id].primary_role == RolePlayer.CENTRAL
        assert est_by_pid[h_lib.id].primary_role == RolePlayer.LIBERO
        assert est_by_pid[h_bench.id].primary_role == RolePlayer.INDETERMINE

        # Away team had zero symmetry-breaking cues -> honest INDETERMINE!
        for ap in a_starters:
            assert est_by_pid[ap.id].primary_role == RolePlayer.INDETERMINE


def test_cross_team_transition_and_incremental_integration() -> None:
    """R4<->Pointu evidence propagates across teams to lock teammates and incremental runs integrate new matches."""
    engine = create_engine("sqlite:///:memory:")
    init_database(engine)

    with Session(engine) as session:
        env = _make_base_env(session, code_suffix="CROSS")
        ts_1 = _make_team_season(session, env, "Team Alpha")
        ts_2 = _make_team_season(session, env, "Team Beta")
        ts_opp = _make_team_season(session, env, "Team Opponent")

        bridge = _make_person(session, "BRIDGE_OH_OPP", 1)
        alpha_others = [_make_person(session, f"AL_{i}", 10 + i) for i in range(5)]  # + bridge makes 6
        al_opp_sub = _make_person(session, "AL_OPP_SUB", 20)
        al_s_sub = _make_person(session, "AL_S_SUB", 21)

        beta_others = [_make_person(session, f"BE_{i}", 30 + i) for i in range(5)]
        be_opp_sub = _make_person(session, "BE_OPP_SUB", 40)
        be_s_sub = _make_person(session, "BE_S_SUB", 41)
        opp_players = [_make_person(session, f"OP_{i}", 50 + i) for i in range(6)]

        # Match 1: Alpha puts bridge in P2 (R4) while Beta puts bridge in P4 (OPP).
        # In Alpha: starters = [AL_0(S at P1), bridge(P2), AL_1(P3), AL_2(OPP at P4), AL_3(P5), AL_4(P6)]
        m1 = MatchModel(
            code="M_CROSS_1",
            season_id=env["season_id"],
            organizer_id=env["entity_id"],
            competition_id=env["comp_id"],
            pool_id=env["pool_id"],
            home_team_id=ts_1.id,
            away_team_id=ts_opp.id,
            winner_team_id=ts_1.id,
            status=MatchStatus.PLAYED,
            scheduled_date=date(2026, 2, 1),
            home_sets=3,
            away_sets=0,
            has_fdme=True,
        )
        m2 = MatchModel(
            code="M_CROSS_2",
            season_id=env["season_id"],
            organizer_id=env["entity_id"],
            competition_id=env["comp_id"],
            pool_id=env["pool_id"],
            home_team_id=ts_2.id,
            away_team_id=ts_opp.id,
            winner_team_id=ts_2.id,
            status=MatchStatus.PLAYED,
            scheduled_date=date(2026, 2, 2),
            home_sets=3,
            away_sets=0,
            has_fdme=True,
        )
        session.add_all([m1, m2])
        session.flush()

        # Add 3 unrelated matches in DB so 1 new match is <= 25% of DB (triggers incremental subgraph mode)
        for bg_idx in range(3):
            m_bg = MatchModel(
                code=f"M_BG_{bg_idx}",
                season_id=env["season_id"],
                organizer_id=env["entity_id"],
                competition_id=env["comp_id"],
                pool_id=env["pool_id"],
                home_team_id=ts_opp.id,
                away_team_id=ts_2.id,
                winner_team_id=ts_opp.id,
                status=MatchStatus.PLAYED,
                scheduled_date=date(2026, 1, 10 + bg_idx),
                home_sets=3,
                away_sets=0,
                has_fdme=True,
            )
            session.add(m_bg)
            session.flush()
            for idx, p in enumerate(opp_players, start=1):
                session.add(
                    MatchPlayerModel(
                        match_id=m_bg.id, team_season_id=ts_opp.id, person_id=p.id, side=Side.HOME, jersey=idx
                    )
                )
            _add_played_set_with_valid_timeline(
                session,
                match=m_bg,
                set_number=1,
                home_ts_id=ts_opp.id,
                away_ts_id=ts_2.id,
                home_lineup=[p.id for p in opp_players],
                away_lineup=[
                    beta_others[0].id,
                    beta_others[1].id,
                    beta_others[2].id,
                    bridge.id,
                    beta_others[3].id,
                    beta_others[4].id,
                ],
            )

        # Alpha lineup: P1=AL_0(S), P2=bridge, P3=AL_1, P4=AL_2(OPP), P5=AL_3, P6=AL_4
        alpha_lineup = [
            alpha_others[0].id,
            bridge.id,
            alpha_others[1].id,
            alpha_others[2].id,
            alpha_others[3].id,
            alpha_others[4].id,
        ]
        for idx, pid in enumerate(alpha_lineup, start=1):
            session.add(
                MatchPlayerModel(match_id=m1.id, team_season_id=ts_1.id, person_id=pid, side=Side.HOME, jersey=idx)
            )
        session.add(
            MatchPlayerModel(match_id=m1.id, team_season_id=ts_1.id, person_id=al_opp_sub.id, side=Side.HOME, jersey=7)
        )
        session.add(
            MatchPlayerModel(match_id=m1.id, team_season_id=ts_1.id, person_id=al_s_sub.id, side=Side.HOME, jersey=8)
        )
        for idx, p in enumerate(opp_players, start=1):
            session.add(
                MatchPlayerModel(match_id=m1.id, team_season_id=ts_opp.id, person_id=p.id, side=Side.AWAY, jersey=idx)
            )
        _add_played_set_with_valid_timeline(
            session,
            match=m1,
            set_number=1,
            home_ts_id=ts_1.id,
            away_ts_id=ts_opp.id,
            home_lineup=alpha_lineup,
            away_lineup=[p.id for p in opp_players],
            home_subs=[
                (1, al_opp_sub.id, alpha_others[0].id, 10, 6, True, 0),
                (4, al_s_sub.id, alpha_others[2].id, 10, 6, True, 1),
            ],
        )

        # Beta lineup: bridge starts at P4 (OPP!) -> double sub directly identifies bridge as POINTU!
        beta_lineup = [
            beta_others[0].id,
            beta_others[1].id,
            beta_others[2].id,
            bridge.id,
            beta_others[3].id,
            beta_others[4].id,
        ]
        for idx, pid in enumerate(beta_lineup, start=1):
            session.add(
                MatchPlayerModel(match_id=m2.id, team_season_id=ts_2.id, person_id=pid, side=Side.HOME, jersey=idx)
            )
        session.add(
            MatchPlayerModel(match_id=m2.id, team_season_id=ts_2.id, person_id=be_opp_sub.id, side=Side.HOME, jersey=7)
        )
        session.add(
            MatchPlayerModel(match_id=m2.id, team_season_id=ts_2.id, person_id=be_s_sub.id, side=Side.HOME, jersey=8)
        )
        for idx, p in enumerate(opp_players, start=1):
            session.add(
                MatchPlayerModel(match_id=m2.id, team_season_id=ts_opp.id, person_id=p.id, side=Side.AWAY, jersey=idx)
            )
        _add_played_set_with_valid_timeline(
            session,
            match=m2,
            set_number=1,
            home_ts_id=ts_2.id,
            away_ts_id=ts_opp.id,
            home_lineup=beta_lineup,
            away_lineup=[p.id for p in opp_players],
            home_subs=[
                (1, be_opp_sub.id, beta_others[0].id, 10, 6, True, 0),
                (4, be_s_sub.id, bridge.id, 10, 6, True, 1),
            ],
        )
        session.commit()

        rep1 = PlayerRoleEstimator(session).estimate_all()
        assert rep1.double_subs_detected == 2
        session.commit()

        # Bridge played R4 on Alpha & OPP on Beta -> should have high scores in both (POLYVALENT or strong OPP/OH mix)
        bridge_est = session.scalar(
            select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id == bridge.id)
        )
        assert bridge_est is not None
        assert bridge_est.role_scores["POINTU"] >= 0.25
        assert bridge_est.role_scores["RECEPTIONNEUR_ATTAQUANT"] >= 0.25
        assert len(bridge_est.team_roles) == 2

        # Incremental test: add a new match for Team Alpha (without a double-sub this time!) + single-sub bench newcomer
        al_single_sub = _make_person(session, "AL_SINGLE_SUB", 99)
        m3 = MatchModel(
            code="M_CROSS_3",
            season_id=env["season_id"],
            organizer_id=env["entity_id"],
            competition_id=env["comp_id"],
            pool_id=env["pool_id"],
            home_team_id=ts_1.id,
            away_team_id=ts_opp.id,
            winner_team_id=ts_1.id,
            status=MatchStatus.PLAYED,
            scheduled_date=date(2026, 2, 1) + timedelta(days=14),
            home_sets=3,
            away_sets=0,
            has_fdme=True,
        )
        session.add(m3)
        session.flush()
        for idx, pid in enumerate(alpha_lineup, start=1):
            session.add(
                MatchPlayerModel(match_id=m3.id, team_season_id=ts_1.id, person_id=pid, side=Side.HOME, jersey=idx)
            )
        session.add(
            MatchPlayerModel(
                match_id=m3.id, team_season_id=ts_1.id, person_id=al_single_sub.id, side=Side.HOME, jersey=11
            )
        )
        for idx, p in enumerate(opp_players, start=1):
            session.add(
                MatchPlayerModel(match_id=m3.id, team_season_id=ts_opp.id, person_id=p.id, side=Side.AWAY, jersey=idx)
            )
        _add_played_set_with_valid_timeline(
            session,
            match=m3,
            set_number=1,
            home_ts_id=ts_1.id,
            away_ts_id=ts_opp.id,
            home_lineup=alpha_lineup,
            away_lineup=[p.id for p in opp_players],
            # Single sub replacing AL_0 (known PASSEUR from team season ts_1!)
            home_subs=[(1, al_single_sub.id, alpha_others[0].id, 18, 12, False, 0)],
        )
        session.commit()

        rep_inc = PlayerRoleEstimator(session).estimate_incremental([m3.id])
        session.commit()
        assert rep_inc.mode == "incremental"
        assert rep_inc.match_roles_written >= 6

        # Without a double sub in m3, AL_0 keeps PASSEUR via ts_1 and AL_SINGLE_SUB inherits PASSEUR bias
        m3_setter = session.scalar(
            select(PlayerMatchRoleModel).where(
                PlayerMatchRoleModel.match_id == m3.id,
                PlayerMatchRoleModel.person_id == alpha_others[0].id,
            )
        )
        assert m3_setter is not None
        assert m3_setter.estimated_role == RolePlayer.PASSEUR

        sub_role = session.scalar(
            select(PlayerMatchRoleModel).where(
                PlayerMatchRoleModel.match_id == m3.id,
                PlayerMatchRoleModel.person_id == al_single_sub.id,
            )
        )
        assert sub_role is not None
        assert sub_role.role_scores["PASSEUR"] > sub_role.role_scores["CENTRAL"]

        facet = session.scalar(select(DatabaseFacetStateModel).where(DatabaseFacetStateModel.facet == "player_roles"))
        assert facet is not None
        assert facet.status == "READY"


def test_serve_receive_shift_stability_and_match_role_detection_api() -> None:
    """Serve/receive +1 rotation shift identifies S/OPP without subs, keeps within-team roles stable, and feeds API."""
    reg = get_signal_registry_summary()
    assert any(s["code"] == "serve_receive_shift" for s in reg)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_database(engine)

    with Session(engine) as session:
        env = _make_base_env(session, code_suffix="SHIFT")
        ts_h = _make_team_season(session, env, "Shift Home")
        ts_a = _make_team_season(session, env, "Shift Away")

        h_starters = [_make_person(session, f"SH_H_{i}", 300 + i) for i in range(1, 7)]
        a_starters = [_make_person(session, f"SH_A_{i}", 400 + i) for i in range(1, 7)]

        # Match 1: Set 1 first_server=True -> [A,B,C,D,E,F]; Set 2 first_server=False shifted +1 -> [F,A,B,C,D,E]
        m1 = MatchModel(
            code="M_SHIFT_1",
            season_id=env["season_id"],
            organizer_id=env["entity_id"],
            competition_id=env["comp_id"],
            pool_id=env["pool_id"],
            home_team_id=ts_h.id,
            away_team_id=ts_a.id,
            winner_team_id=ts_h.id,
            status=MatchStatus.PLAYED,
            scheduled_date=date(2026, 3, 1),
            home_sets=3,
            away_sets=0,
            has_fdme=True,
        )
        session.add(m1)
        session.flush()
        for idx, p in enumerate(h_starters, start=1):
            session.add(
                MatchPlayerModel(match_id=m1.id, team_season_id=ts_h.id, person_id=p.id, side=Side.HOME, jersey=idx)
            )
        for idx, p in enumerate(a_starters, start=1):
            session.add(
                MatchPlayerModel(match_id=m1.id, team_season_id=ts_a.id, person_id=p.id, side=Side.AWAY, jersey=idx)
            )

        lineup_srv = [p.id for p in h_starters]
        lineup_rcv = [h_starters[-1].id, *[p.id for p in h_starters[:-1]]]
        _add_played_set_with_valid_timeline(
            session,
            match=m1,
            set_number=1,
            home_ts_id=ts_h.id,
            away_ts_id=ts_a.id,
            home_lineup=lineup_srv,
            away_lineup=[p.id for p in a_starters],
            home_first_server=True,
        )
        _add_played_set_with_valid_timeline(
            session,
            match=m1,
            set_number=2,
            home_ts_id=ts_h.id,
            away_ts_id=ts_a.id,
            home_lineup=lineup_rcv,
            away_lineup=[p.id for p in a_starters],
            home_first_server=False,
        )
        session.commit()

        rep = PlayerRoleEstimator(session).estimate_all()
        session.commit()
        assert rep.serve_receive_shifts_detected == 1
        assert "signals" in rep.stage_timings

        est = {e.person_id: e for e in session.scalars(select(PlayerRoleEstimateModel)).all()}
        assert est[h_starters[0].id].primary_role == RolePlayer.PASSEUR
        assert est[h_starters[3].id].primary_role == RolePlayer.POINTU
        # Within-team role should remain strictly non-POLYVALENT when all sets point to the same role
        assert est[h_starters[0].id].primary_role != RolePlayer.POLYVALENT

        mr_setter = session.scalar(
            select(PlayerMatchRoleModel).where(
                PlayerMatchRoleModel.match_id == m1.id,
                PlayerMatchRoleModel.person_id == h_starters[0].id,
            )
        )
        assert mr_setter is not None
        assert mr_setter.evidence_source == "serve_receive_shift"
        assert len(mr_setter.evidence_details["signals"]) >= 1
        assert any(s["code"] == "serve_receive_shift" for s in mr_setter.evidence_details["signals"])
        assert sum(ch["weight_pct"] for ch in mr_setter.evidence_details["channels"].values()) > 99.0

        client: Any = TestClient(create_app(engine=engine))
        res = client.get(f"/api/matches/{m1.id}")
        assert res.status_code == 200
        payload = res.json()
        rd = payload["role_detection"]
        assert rd["has_match_roles"] is True
        assert rd["version"] == "2026.2"
        assert len(rd["signals_registry"]) >= 6
        assert rd["home"]["players_resolved"] == 6
        assert len(rd["home"]["channels_summary"]) >= 1
        assert any(s["code"] == "serve_receive_shift" for s in rd["home"]["signals_used"])
        home_p0 = next(p for p in payload["players"] if p["person_id"] == h_starters[0].id)
        assert home_p0["role_evidence_details"]["channels"]

