"""Unit and API tests for competition classification, formats, CDF Jeunes, Supercoupe, Club & Player views."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from spyke.application.cleaning.competitions import reclassify_pools_in_db
from spyke.domain.enums import (
    Category,
    Division,
    Echelon,
    Gender,
    MatchStatus,
    PlayFormat,
)
from spyke.domain.rules.competition_info import (
    determine_category,
    determine_competition_info,
    format_match_format_label,
    infer_pool_match_format,
)
from spyke.infrastructure.database.models.models import (
    Base,
    ClubModel,
    ClubStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    EntityModel,
    MatchModel,
    MatchSetModel,
    PersonModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    SeasonModel,
    TeamModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
)
from spyke.web.app import create_app
from spyke.web.levels import LEVEL_META_MAP, get_level_meta


def test_pro_volstar_supercoupe_youth_and_competlib_classification() -> None:
    """Verify updated Pro Volstar, Supercoupe, Pro labels, youth formats, and Compet'Lib rules."""
    assert LEVEL_META_MAP[Division.PRO_A].label == "Pro A"
    assert LEVEL_META_MAP[Division.PRO_B].label == "Pro B"
    assert "Ligue" not in get_level_meta(Division.PRO_A).label
    assert "Ligue" not in get_level_meta(Division.PRO_B).label
    assert get_level_meta(Division.SUPERCOUPE).label == "Supercoupe"

    pro_m = determine_competition_info(
        Echelon.NATIONAL,
        Category.SENIOR,
        "D1M - ALTERNA VOLSTAR - 1ERE DIVISION MASCULINE",
        "D1M - ALTERNA VOLSTAR",
        "D1M",
        entity_code="AALNV",
    )
    assert pro_m.division == Division.PRO_A
    assert pro_m.gender == Gender.MASCULIN
    assert (pro_m.sets_to_win, pro_m.points_per_set, pro_m.tiebreak_points) == (3, 25, 15)

    pro_b = determine_competition_info(
        Echelon.NATIONAL,
        Category.SENIOR,
        "D2M - VOLSTAR MASCULINE 2 - 2EME DIVISION MASCULINE",
        "D2M - VOLSTAR MASCULINE 2",
        "D2M",
        entity_code="AALNV",
    )
    assert pro_b.division == Division.PRO_B
    assert pro_b.gender == Gender.MASCULIN

    sc_f = determine_competition_info(
        Echelon.NATIONAL,
        Category.SENIOR,
        "SCF - SUPERCOUPE FEMININE",
        "SUPERCOUPE FEMININE",
        "SCF",
        entity_code="AALNV",
    )
    assert sc_f.division == Division.SUPERCOUPE
    assert sc_f.gender == Gender.FEMININ

    # Compet'Lib in regional league must classify as LOISIR + SENIOR even if raw_category was polluted
    cl_cat = determine_category(
        "FRC FINALE REGIONALE COMPETLIB",
        "FRC FINALE REGIONALE COMPETLIB",
        "FRC",
        raw_category="M21",
        entity_code="LICA",
    )
    assert cl_cat == Category.SENIOR
    cl_info = determine_competition_info(
        Echelon.REGIONAL,
        cl_cat,
        "FRC FINALE REGIONALE COMPETLIB",
        "FRC FINALE REGIONALE COMPETLIB",
        "FRC",
        entity_code="LICA",
    )
    assert cl_info.division == Division.LOISIR

    # Youth BRASSAGE and regional cups must NOT falsely become LOISIR
    br_info = determine_competition_info(
        Echelon.DEPARTEMENTAL,
        Category.M13,
        "BFA M13 FEMININ BRASSAGE 4/4 - POULE A",
        "BFA M13 FEMININ BRASSAGE",
        "BFA",
        entity_code="PTCA83",
    )
    assert br_info.division == Division.JEUNES_DEPARTEMENTALE
    assert br_info.format == PlayFormat.FOUR_VS_FOUR
    assert (br_info.sets_to_win, br_info.points_per_set) == (2, 25)

    # Coupe de France Jeunes defaults: M11 = 2x2 21pts TB12, M13 = 4x4 25pts TB15
    cdf_m11 = determine_competition_info(
        Echelon.NATIONAL,
        Category.M11,
        "PFA - COUPE DE FRANCE M11 FEMININ - POULE A",
        "COUPE DE FRANCE M11 FEMININ",
        "PFA",
        entity_code="ACJEUNES",
    )
    assert cdf_m11.division == Division.COUPE_DE_FRANCE_JEUNES
    assert cdf_m11.format == PlayFormat.TWO_VS_TWO
    assert (cdf_m11.sets_to_win, cdf_m11.points_per_set, cdf_m11.tiebreak_points) == (2, 21, 12)
    assert (
        format_match_format_label(cdf_m11.format, cdf_m11.sets_to_win, cdf_m11.points_per_set, cdf_m11.tiebreak_points)
        == "2×2 · 2 sets gagnants · 21 pts (TB 12)"
    )

    # Observed deuce 19-17 in 5th set must keep 15-pt tiebreak target rather than jumping to 19
    fmt, stw, pps, tb = infer_pool_match_format(
        base_format=PlayFormat.SIX_VS_SIX,
        base_sets_to_win=3,
        base_points_per_set=25,
        base_tiebreak_points=15,
        match_scores=[(3, 2, [(1, 25, 20), (2, 20, 25), (3, 25, 22), (4, 22, 25), (5, 19, 17)])],
        max_fdme_starters=6,
    )
    assert (fmt, stw, pps, tb) == (PlayFormat.SIX_VS_SIX, 3, 25, 15)


def test_cdf_reused_pools_supercoupe_club_and_player_palmares_api() -> None:
    """Verify full stack: CDF tour isolation, phase finale bracket, Supercoupe card, Club H/F sort, Player palmarès."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    with Session(engine) as s:
        sea = SeasonModel(code="2025/2026", start_year=2025, start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
        ent_acj = EntityModel(code_ffvb="ACJEUNES", name="AC Jeunes FFVB", echelon=Echelon.NATIONAL)
        ent_lnv = EntityModel(code_ffvb="AALNV", name="LNV", echelon=Echelon.NATIONAL)
        ent_reg = EntityModel(code_ffvb="LIIDF", name="Ligue IDF", echelon=Echelon.REGIONAL)
        s.add_all([sea, ent_acj, ent_lnv, ent_reg])
        s.flush()

        clubs = [
            ClubModel(code_ffvb="0920001", name="PLESSIS-ROBINSON VB"),
            ClubModel(code_ffvb="0590001", name="TOURCOING VB"),
            ClubModel(code_ffvb="0750001", name="PARIS VOLLEY"),
            ClubModel(code_ffvb="0690001", name="ASUL LYON"),
        ]
        s.add_all(clubs)
        s.flush()
        c_pr, c_tc, c_pa, c_ly = clubs

        # Supercoupe competition + 1 match pool (initially misclassified to verify reclassify_pools_in_db too)
        comp_sc = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_lnv.id,
            name="SCM - SUPERCOUPE MASCULINE",
            normalized_name="SCM - SUPERCOUPE MASCULINE",
            echelon=Echelon.NATIONAL,
        )
        # Senior + Youth + Compet'Lib competitions for Club c_pr
        comp_pr_pro = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_lnv.id,
            name="D1M - ALTERNA VOLSTAR",
            normalized_name="D1M - ALTERNA VOLSTAR",
            echelon=Echelon.NATIONAL,
        )
        comp_pr_r1f = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            name="R1F REGIONALE 1 FEMININE",
            normalized_name="R1F REGIONALE 1 FEMININE",
            echelon=Echelon.REGIONAL,
        )
        comp_pr_m18 = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            name="CMF M18 FEMININ",
            normalized_name="CMF M18 FEMININ",
            echelon=Echelon.REGIONAL,
        )
        comp_pr_m11 = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            name="PMF M11 FEMININ",
            normalized_name="PMF M11 FEMININ",
            echelon=Echelon.REGIONAL,
        )
        comp_pr_lib = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            name="FRC FINALE COMPETLIB MIXTE",
            normalized_name="FRC FINALE COMPETLIB MIXTE",
            echelon=Echelon.REGIONAL,
        )
        # CDF M13 Feminin (reused pool code BFA across Tour 1 & Tour 2, plus Phase Finale BFF)
        comp_cdf_bfa = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            name="COUPE DE FRANCE M13 FEMININ",
            normalized_name="COUPE DE FRANCE M13 FEMININ",
            echelon=Echelon.NATIONAL,
        )
        comp_cdf_bff = CompetitionModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            name="COUPE DE FRANCE M13 FEMININ PHASE FINALE",
            normalized_name="COUPE DE FRANCE M13 FEMININ PHASE FINALE",
            echelon=Echelon.NATIONAL,
        )
        s.add_all(
            [comp_sc, comp_pr_pro, comp_pr_r1f, comp_pr_m18, comp_pr_m11, comp_pr_lib, comp_cdf_bfa, comp_cdf_bff]
        )
        s.flush()

        p_sc = PoolModel(
            season_id=sea.id,
            organizer_id=ent_lnv.id,
            competition_id=comp_sc.id,
            code="SCM",
            name="SCM - SUPERCOUPE MASCULINE",
            gender=Gender.MASCULIN,
            category=Category.SENIOR,
            echelon=Echelon.NATIONAL,
            division=Division.UNKNOWN,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        p_pro = PoolModel(
            season_id=sea.id,
            organizer_id=ent_lnv.id,
            competition_id=comp_pr_pro.id,
            code="D1M",
            name="D1M - ALTERNA VOLSTAR",
            gender=Gender.MASCULIN,
            category=Category.SENIOR,
            echelon=Echelon.NATIONAL,
            division=Division.UNKNOWN,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        p_r1f = PoolModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            competition_id=comp_pr_r1f.id,
            code="R1F",
            name="R1F REGIONALE 1 FEMININE",
            gender=Gender.FEMININ,
            category=Category.SENIOR,
            echelon=Echelon.REGIONAL,
            division=Division.REGIONALE_1,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        p_m18 = PoolModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            competition_id=comp_pr_m18.id,
            code="CMFA",
            name="CMF M18 FEMININ POULE A",
            gender=Gender.FEMININ,
            category=Category.M18,
            echelon=Echelon.REGIONAL,
            division=Division.JEUNES_REGIONALE,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        p_m11 = PoolModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            competition_id=comp_pr_m11.id,
            code="PMFA",
            name="PMF M11 FEMININ POULE A",
            gender=Gender.FEMININ,
            category=Category.M11,
            echelon=Echelon.REGIONAL,
            division=Division.JEUNES_REGIONALE,
            play_format=PlayFormat.TWO_VS_TWO,
        )
        p_lib = PoolModel(
            season_id=sea.id,
            organizer_id=ent_reg.id,
            competition_id=comp_pr_lib.id,
            code="FRC",
            name="FRC FINALE COMPETLIB MIXTE",
            gender=Gender.MIXTE,
            category=Category.M21,
            echelon=Echelon.REGIONAL,
            division=Division.REGIONALE,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        p_bfa = PoolModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bfa.id,
            code="BFA",
            name="BFA - COUPE DE FRANCE M13 FEMININ POULE A",
            gender=Gender.FEMININ,
            category=Category.M13,
            echelon=Echelon.NATIONAL,
            division=Division.COUPE_DE_FRANCE_JEUNES,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        p_bff = PoolModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bff.id,
            code="BFF",
            name="BFF - COUPE DE FRANCE M13 FEMININ PHASE FINALE",
            gender=Gender.FEMININ,
            category=Category.M13,
            echelon=Echelon.NATIONAL,
            division=Division.COUPE_DE_FRANCE_JEUNES,
            play_format=PlayFormat.FOUR_VS_FOUR,
        )
        s.add_all([p_sc, p_pro, p_r1f, p_m18, p_m11, p_lib, p_bfa, p_bff])
        s.flush()

        team_cache: dict[tuple[int, str], TeamModel] = {}

        def _mk_team(pool: PoolModel, club: ClubModel, name: str | None = None) -> TeamSeasonModel:
            nm = name or club.name
            t = team_cache.get((club.id, nm))
            if t is None:
                t = TeamModel(club_id=club.id, name=nm, normalized_name=nm)
                s.add(t)
                s.flush()
                team_cache[(club.id, nm)] = t
            ts = TeamSeasonModel(
                team_id=t.id,
                season_id=sea.id,
                pool_id=pool.id,
                competition_id=pool.competition_id,
                club_id=club.id,
                name=nm,
                normalized_name=nm,
            )
            s.add(ts)
            s.flush()
            return ts

        # Supercoupe teams & match
        sc_pr = _mk_team(p_sc, c_pr, "PLESSIS-ROBINSON")
        sc_tc = _mk_team(p_sc, c_tc, "TOURCOING")
        m_sc = MatchModel(
            season_id=sea.id,
            organizer_id=ent_lnv.id,
            competition_id=comp_sc.id,
            pool_id=p_sc.id,
            code="SCM001",
            journee=1,
            scheduled_date=date(2025, 10, 12),
            home_team_id=sc_pr.id,
            away_team_id=sc_tc.id,
            winner_team_id=sc_pr.id,
            home_sets=3,
            away_sets=1,
            status=MatchStatus.PLAYED,
            has_fdme=True,
        )
        s.add(m_sc)
        s.flush()
        s.add_all(
            [
                MatchSetModel(match_id=m_sc.id, number=1, home_score=25, away_score=20),
                MatchSetModel(match_id=m_sc.id, number=2, home_score=22, away_score=25),
                MatchSetModel(match_id=m_sc.id, number=3, home_score=25, away_score=18),
                MatchSetModel(match_id=m_sc.id, number=4, home_score=25, away_score=21),
            ]
        )

        # Club c_pr other teams (for Club ordering & H/F split test)
        ts_pro = _mk_team(p_pro, c_pr, "PLESSIS-ROBINSON PRO")
        ts_r1f = _mk_team(p_r1f, c_pr, "PLESSIS-ROBINSON R1F")
        _mk_team(p_m11, c_pr, "PLESSIS M11 F")
        _mk_team(p_m18, c_pr, "PLESSIS M18 F")
        _mk_team(p_lib, c_pr, "PLESSIS COMPETLIB")

        # CDF M13 Tour 1 (BFA: c_pr vs c_tc vs c_pa) & Tour 2 (BFA reused code: c_pr vs c_ly!)
        cdf_pr_t1 = _mk_team(p_bfa, c_pr, "LE PLESSIS-ROBINSON M13")
        cdf_tc_t1 = _mk_team(p_bfa, c_tc, "TOURCOING M13")
        cdf_pa_t1 = _mk_team(p_bfa, c_pa, "PARIS M13")
        cdf_ly_t2 = _mk_team(p_bfa, c_ly, "LYON M13")

        m_cdf1 = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bfa.id,
            pool_id=p_bfa.id,
            code="BFA001",
            journee=1,
            scheduled_date=date(2025, 11, 9),
            home_team_id=cdf_pr_t1.id,
            away_team_id=cdf_tc_t1.id,
            winner_team_id=cdf_pr_t1.id,
            home_sets=2,
            away_sets=0,
            status=MatchStatus.PLAYED,
        )
        m_cdf2 = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bfa.id,
            pool_id=p_bfa.id,
            code="BFA002",
            journee=1,
            scheduled_date=date(2025, 11, 9),
            home_team_id=cdf_pr_t1.id,
            away_team_id=cdf_pa_t1.id,
            winner_team_id=cdf_pr_t1.id,
            home_sets=2,
            away_sets=0,
            status=MatchStatus.PLAYED,
        )
        # Tour 2 reuses BFA code with LYON instead of PARIS
        m_cdf3 = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bfa.id,
            pool_id=p_bfa.id,
            code="BFA003",
            journee=2,
            scheduled_date=date(2025, 12, 7),
            home_team_id=cdf_pr_t1.id,
            away_team_id=cdf_ly_t2.id,
            winner_team_id=cdf_pr_t1.id,
            home_sets=2,
            away_sets=1,
            status=MatchStatus.PLAYED,
        )
        # Phase Finale BFF (4 teams SF + Finale/3e so 1..4 ranks resolve cleanly!)
        pf_pr = _mk_team(p_bff, c_pr, "PLESSIS-ROBINSON VB")
        pf_tc = _mk_team(p_bff, c_tc, "TOURCOING VB")
        pf_pa = _mk_team(p_bff, c_pa, "PARIS VOLLEY")
        pf_ly = _mk_team(p_bff, c_ly, "ASUL LYON")
        m_sf1 = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bff.id,
            pool_id=p_bff.id,
            code="BFF001",
            journee=99,
            scheduled_date=date(2026, 5, 16),
            home_team_id=pf_pr.id,
            away_team_id=pf_pa.id,
            winner_team_id=pf_pr.id,
            home_sets=2,
            away_sets=0,
            status=MatchStatus.PLAYED,
        )
        m_sf2 = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bff.id,
            pool_id=p_bff.id,
            code="BFF002",
            journee=99,
            scheduled_date=date(2026, 5, 16),
            home_team_id=pf_tc.id,
            away_team_id=pf_ly.id,
            winner_team_id=pf_tc.id,
            home_sets=2,
            away_sets=0,
            status=MatchStatus.PLAYED,
        )
        m_fin = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bff.id,
            pool_id=p_bff.id,
            code="BFF003",
            journee=99,
            scheduled_date=date(2026, 5, 17),
            home_team_id=pf_pr.id,
            away_team_id=pf_tc.id,
            winner_team_id=pf_pr.id,
            home_sets=2,
            away_sets=0,
            status=MatchStatus.PLAYED,
        )
        m_3e = MatchModel(
            season_id=sea.id,
            organizer_id=ent_acj.id,
            competition_id=comp_cdf_bff.id,
            pool_id=p_bff.id,
            code="BFF004",
            journee=99,
            scheduled_date=date(2026, 5, 17),
            home_team_id=pf_pa.id,
            away_team_id=pf_ly.id,
            winner_team_id=pf_pa.id,
            home_sets=2,
            away_sets=1,
            status=MatchStatus.PLAYED,
        )
        s.add_all([m_cdf1, m_cdf2, m_cdf3, m_sf1, m_sf2, m_fin, m_3e])
        s.flush()
        for m_y in (m_cdf1, m_cdf2, m_cdf3, m_sf1, m_sf2, m_fin, m_3e):
            s.add(MatchSetModel(match_id=m_y.id, number=1, home_score=25, away_score=18))
            s.add(MatchSetModel(match_id=m_y.id, number=2, home_score=25, away_score=20))

        # Statistics rows
        s.add(ClubStatisticsModel(club_id=c_pr.id, seasons_played=1, teams_count=6, matches_played=8, wins=8, losses=0))
        s.add(
            CompetitionStatisticsModel(
                competition_id=comp_sc.id,
                season_id=sea.id,
                pools_count=1,
                teams_count=2,
                clubs_count=2,
                matches_total=1,
                matches_played=1,
            )
        )
        s.add(
            CompetitionStatisticsModel(
                competition_id=comp_cdf_bfa.id,
                season_id=sea.id,
                pools_count=1,
                teams_count=4,
                clubs_count=4,
                matches_total=3,
                matches_played=3,
            )
        )
        s.add(
            CompetitionStatisticsModel(
                competition_id=comp_cdf_bff.id,
                season_id=sea.id,
                pools_count=1,
                teams_count=4,
                clubs_count=4,
                matches_total=4,
                matches_played=4,
            )
        )
        s.add(PoolStatisticsModel(pool_id=p_sc.id, season_id=sea.id, teams_count=2, matches_total=1, matches_played=1))
        s.add(PoolStatisticsModel(pool_id=p_bfa.id, season_id=sea.id, teams_count=4, matches_total=3, matches_played=3))
        s.add(PoolStatisticsModel(pool_id=p_bff.id, season_id=sea.id, teams_count=4, matches_total=4, matches_played=4))
        s.add(
            TeamSeasonStatisticsModel(
                team_season_id=sc_pr.id,
                season_id=sea.id,
                matches_played=1,
                wins=1,
                losses=0,
                sets_won=3,
                sets_lost=1,
                metrics={"ranking_points": 3, "win_pct": 100.0},
            )
        )
        s.add(
            TeamSeasonStatisticsModel(
                team_season_id=ts_pro.id,
                season_id=sea.id,
                matches_played=1,
                wins=1,
                losses=0,
                metrics={"ranking_points": 3},
            )
        )
        s.add(
            TeamSeasonStatisticsModel(
                team_season_id=ts_r1f.id,
                season_id=sea.id,
                matches_played=1,
                wins=1,
                losses=0,
                metrics={"ranking_points": 3},
            )
        )

        # Player with CDF Jeunes across BFA + BFF (testing weighted court_presence_pct consolidation!)
        person = PersonModel(full_name="DUPONT CLARA", normalized_name="DUPONT CLARA", licence="2000001")
        s.add(person)
        s.flush()
        s.add_all(
            [
                PlayerSeasonStatisticsModel(
                    person_id=person.id,
                    season_id=sea.id,
                    team_season_id=cdf_pr_t1.id,
                    matches_listed=3,
                    matches_played=3,
                    sets_played=6,
                    service_turns=12,
                    points_won_serving=8,
                    metrics={
                        "wins": 3,
                        "losses": 0,
                        "serves_attempted": 20,
                        "rallies_played": 60,
                        "match_rallies_known": 100,
                        "court_presence_pct": 60.0,
                    },
                ),
                PlayerSeasonStatisticsModel(
                    person_id=person.id,
                    season_id=sea.id,
                    team_season_id=pf_pr.id,
                    matches_listed=2,
                    matches_played=2,
                    sets_played=4,
                    service_turns=10,
                    points_won_serving=6,
                    metrics={
                        "wins": 2,
                        "losses": 0,
                        "serves_attempted": 15,
                        "rallies_played": 90,
                        "match_rallies_known": 100,
                        "court_presence_pct": 90.0,
                    },
                ),
                PlayerSeasonStatisticsModel(
                    person_id=person.id,
                    season_id=sea.id,
                    team_season_id=ts_r1f.id,
                    matches_listed=1,
                    matches_played=1,
                    sets_played=3,
                    service_turns=8,
                    points_won_serving=4,
                    metrics={
                        "wins": 1,
                        "losses": 0,
                        "serves_attempted": 10,
                        "rallies_played": 50,
                        "match_rallies_known": 100,
                        "court_presence_pct": 50.0,
                    },
                ),
            ]
        )
        s.commit()

        # Test reclassify_pools_in_db fixes initial UNKNOWN / wrong M21 CompetLib / 6x6 CDF M13
        reclass = reclassify_pools_in_db(s)
        s.commit()
        assert reclass["pools_updated"] >= 3
        s.refresh(p_sc)
        s.refresh(p_pro)
        s.refresh(p_lib)
        s.refresh(p_bfa)
        assert p_sc.division == Division.SUPERCOUPE
        assert p_pro.division == Division.PRO_A
        assert p_lib.division == Division.LOISIR and p_lib.category == Category.SENIOR
        assert p_bfa.play_format == PlayFormat.FOUR_VS_FOUR
        assert (p_bfa.sets_to_win, p_bfa.points_per_set) == (2, 25)

        sc_comp_id = comp_sc.id
        sc_pool_id = p_sc.id
        cdf_comp_id = comp_cdf_bfa.id
        cdf_pool_id = p_bfa.id
        cdf_ts_id = pf_pr.id
        club_id = c_pr.id
        c_tc_id = c_tc.id
        c_pa_id = c_pa.id
        person_id = person.id

    app = create_app(engine=engine)
    client: Any = TestClient(app)

    # 1. Grouped competitions: ACJEUNES BFA + BFF merged into 1 entry with 4 distinct clubs (NOT 8!)
    comps = client.get("/api/competitions", params={"grouped": "true"}).json()
    cdf_items = [x for x in comps["items"] if "COUPE DE FRANCE M13 FEMININ" in x["name"]]
    assert len(cdf_items) == 1
    assert cdf_items[0]["teams_count"] == 4
    assert cdf_items[0]["clubs_count"] == 4

    # 2. Supercoupe single-match hero card (no round_robin table / H2H matrix)
    sc_comp = client.get(f"/api/competitions/{sc_comp_id}").json()
    assert sc_comp["single_match"] is not None
    assert sc_comp["single_match"]["home_sets"] == 3
    sc_pool = client.get(f"/api/pools/{sc_pool_id}").json()
    assert sc_pool["format_analysis"]["type"] == "single_match"
    assert sc_pool["format_analysis"]["h2h_matrix"] is None
    assert sc_pool["pool"]["match_format_label"] == ""  # Basic 6x6 3s 25pts TB15 omitted

    # 3. CDF Jeunes competition detail: isolated Tour 1 (3 teams) vs Tour 2 (2 teams),
    # Phase Finale bracket + 1..4 ranking
    cdf_comp = client.get(f"/api/competitions/{cdf_comp_id}").json()
    tv = cdf_comp["cdf_tournament"]
    assert tv is not None
    assert tv["teams_count"] == 4
    assert len(tv["preliminary_tours"]) == 2
    assert tv["preliminary_tours"][0]["teams_count"] == 3
    assert tv["preliminary_tours"][1]["teams_count"] == 2
    assert [r["club_id"] for r in tv["phase_finale"]["final_ranking"]][:3] == [club_id, c_tc_id, c_pa_id]

    # 4. BFA pool detail has tour_breakdown isolating Tour 1 vs Tour 2
    cdf_pool = client.get(f"/api/pools/{cdf_pool_id}").json()
    assert cdf_pool["tour_breakdown"]["is_multi_tour_pool"] is True
    assert len(cdf_pool["tour_breakdown"]["tours"]) == 2

    # 5. Club detail separates Seniors / CDF Jeunes (1 entry!) / Jeunes (M18 before M11) / Loisir & Homme/Femme
    club_data = client.get(f"/api/clubs/{club_id}").json()
    cr = club_data["competition_results"][0]
    assert len(cr["seniors"]["MASCULIN"]) == 2  # Volstar PRO A + Supercoupe
    assert cr["seniors"]["MASCULIN"][0]["division"] == "PRO A"
    assert cr["seniors"]["MASCULIN"][1]["division"] == "SUPERCOUPE"
    assert len(cr["seniors"]["FEMININ"]) == 1  # R1F
    assert len(cr["cdf_jeunes"]["FEMININ"]) == 1  # Consolidated 1 entry!
    assert "Vainqueur" in cr["cdf_jeunes"]["FEMININ"][0]["result_label"]
    assert [x["category"] for x in cr["jeunes"]["FEMININ"]] == ["M18", "M11"]  # Age descending
    assert len(cr["loisir_autres"]["MIXTE"]) == 1

    # 6. Team CDF detail shows consolidated campaign
    team_data = client.get(f"/api/teams/{cdf_ts_id}").json()
    assert team_data["cdf_campaign"] is not None
    assert len(team_data["cdf_campaign"]["tour_results"]) >= 1
    assert "standings" in team_data["cdf_campaign"]["tour_results"][0]
    assert "matches" in team_data["cdf_campaign"]["tour_results"][0]
    assert team_data["cdf_campaign"]["phase_finale_journey"] is not None
    assert team_data["team"]["match_format_label"] == "4×4 · 2 sets gagnants"
    assert "Vainqueur" in team_data["team"]["tournament_result_label"]

    # 7. Player detail consolidates CDF Jeunes in palmarès with exact weighted presence (60+90)/200 = 75.0%
    p_data = client.get(f"/api/players/{person_id}").json()
    assert len(p_data["palmares"]) == 2  # 1 consolidated CDF M13 + 1 R1F
    cdf_pal = next(r for r in p_data["palmares"] if r["is_cdf_consolidated"])
    assert cdf_pal["court_presence_pct"] == 75.0
    assert cdf_pal["player_matches_played"] == 5
    assert "Vainqueur" in cdf_pal["result_label"]
    assert p_data["palmares_summary"]["titles_count"] >= 1


def test_palmares_filters_past_seasons_pool_formats_and_youth_journey() -> None:
    """Verify min_team_matches filters, non-provisional past seasons, pool format detection, and youth journey."""
    # Standard 6x6 3-set 25-pt (TB 15) must return empty label, while non-standard omits only default 25-pt/TB15
    assert format_match_format_label(PlayFormat.SIX_VS_SIX, 3, 25, 15) == ""
    assert format_match_format_label(PlayFormat.FOUR_VS_FOUR, 2, 25, 15) == "4×4 · 2 sets gagnants"
    assert format_match_format_label(PlayFormat.SIX_VS_SIX, 3, 21, 15) == "21 pts (TB 15)"

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    with Session(engine) as s:
        sea_old = SeasonModel(
            code="2023/2024",
            start_year=2023,
            start_date=date(2023, 9, 1),
            end_date=date(2024, 6, 30),
        )
        sea_curr = SeasonModel(
            code="2026/2027",
            start_year=2026,
            start_date=date(2026, 9, 1),
            end_date=date(2027, 6, 30),
        )
        ent = EntityModel(code_ffvb="LIIDF", name="Ligue IDF", echelon=Echelon.REGIONAL)
        c1 = ClubModel(code_ffvb="0920001", name="CLUB A")
        c2 = ClubModel(code_ffvb="0920002", name="CLUB B")
        c3 = ClubModel(code_ffvb="0920003", name="CLUB C")
        c4 = ClubModel(code_ffvb="0920004", name="CLUB D")
        s.add_all([sea_old, sea_curr, ent, c1, c2, c3, c4])
        s.flush()

        comp_old_rr = CompetitionModel(
            season_id=sea_old.id,
            organizer_id=ent.id,
            name="R1M POULE UNIQUE",
            normalized_name="R1M POULE UNIQUE",
            echelon=Echelon.REGIONAL,
        )
        comp_two_leg = CompetitionModel(
            season_id=sea_old.id,
            organizer_id=ent.id,
            name="BARRAGE ALLER RETOUR",
            normalized_name="BARRAGE ALLER RETOUR",
            echelon=Echelon.REGIONAL,
        )
        comp_ko = CompetitionModel(
            season_id=sea_old.id,
            organizer_id=ent.id,
            name="FINALES JEUNES M18",
            normalized_name="FINALES JEUNES M18",
            echelon=Echelon.REGIONAL,
        )
        comp_multi = CompetitionModel(
            season_id=sea_curr.id,
            organizer_id=ent.id,
            name="BRASSAGE M15 PLATEAUX",
            normalized_name="BRASSAGE M15 PLATEAUX",
            echelon=Echelon.REGIONAL,
        )
        s.add_all([comp_old_rr, comp_two_leg, comp_ko, comp_multi])
        s.flush()

        # 1. Past season single round-robin (3 teams, 2/3 matches played -> must NOT be provisional!)
        p_single_rr = PoolModel(
            season_id=sea_old.id,
            organizer_id=ent.id,
            competition_id=comp_old_rr.id,
            code="1MA",
            name="R1M POULE A",
            gender=Gender.MASCULIN,
            category=Category.SENIOR,
            echelon=Echelon.REGIONAL,
            division=Division.REGIONALE_1,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        # 2. Two-legged tie (Aller-Retour)
        p_two_leg = PoolModel(
            season_id=sea_old.id,
            organizer_id=ent.id,
            competition_id=comp_two_leg.id,
            code="BAR",
            name="BARRAGE ACCESSION",
            gender=Gender.MASCULIN,
            category=Category.SENIOR,
            echelon=Echelon.REGIONAL,
            division=Division.REGIONALE_1,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        # 3. 4-team Youth Knockout + 3rd place match (past season)
        p_ko = PoolModel(
            season_id=sea_old.id,
            organizer_id=ent.id,
            competition_id=comp_ko.id,
            code="F18",
            name="PHASE FINALE M18",
            gender=Gender.FEMININ,
            category=Category.M18,
            echelon=Echelon.REGIONAL,
            division=Division.JEUNES_REGIONALE,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        # 4. Youth Multi-tour plateau (repeating 3+ meetings across journees)
        p_multi = PoolModel(
            season_id=sea_curr.id,
            organizer_id=ent.id,
            competition_id=comp_multi.id,
            code="M15P",
            name="M15 TOURNOI MULTITOURS",
            gender=Gender.FEMININ,
            category=Category.M15,
            echelon=Echelon.REGIONAL,
            division=Division.JEUNES_REGIONALE,
            play_format=PlayFormat.SIX_VS_SIX,
        )
        s.add_all([p_single_rr, p_two_leg, p_ko, p_multi])
        s.flush()

        def _mk_ts(pool: PoolModel, sea: SeasonModel, club: ClubModel, nm: str) -> TeamSeasonModel:
            tm = TeamModel(club_id=club.id, name=nm, normalized_name=nm)
            s.add(tm)
            s.flush()
            ts = TeamSeasonModel(
                team_id=tm.id,
                season_id=sea.id,
                pool_id=pool.id,
                competition_id=pool.competition_id,
                club_id=club.id,
                name=nm,
                normalized_name=nm,
            )
            s.add(ts)
            s.flush()
            return ts

        # Single RR teams + 3 scheduled/played matches (one scheduled -> past season still not provisional)
        r1 = _mk_ts(p_single_rr, sea_old, c1, "A R1")
        r2 = _mk_ts(p_single_rr, sea_old, c2, "B R1")
        r3 = _mk_ts(p_single_rr, sea_old, c3, "C R1")

        def _mk_match(
            pool: PoolModel,
            sea: SeasonModel,
            code: str,
            j: int,
            d: date,
            h: TeamSeasonModel,
            a: TeamSeasonModel,
            *,
            win: TeamSeasonModel | None = None,
            hs: int | None = None,
            as_: int | None = None,
            st: MatchStatus = MatchStatus.PLAYED,
        ) -> MatchModel:
            return MatchModel(
                season_id=sea.id,
                organizer_id=ent.id,
                competition_id=pool.competition_id,
                pool_id=pool.id,
                code=code,
                journee=j,
                scheduled_date=d,
                home_team_id=h.id,
                away_team_id=a.id,
                winner_team_id=win.id if win else None,
                home_sets=hs,
                away_sets=as_,
                status=st,
            )

        s.add_all(
            [
                _mk_match(p_single_rr, sea_old, "R01", 1, date(2023, 10, 1), r1, r2, win=r1, hs=3, as_=0),
                _mk_match(p_single_rr, sea_old, "R02", 2, date(2023, 10, 8), r2, r3, win=r2, hs=3, as_=1),
                _mk_match(p_single_rr, sea_old, "R03", 3, date(2023, 10, 15), r3, r1, st=MatchStatus.SCHEDULED),
            ]
        )
        s.add(
            PoolStatisticsModel(
                pool_id=p_single_rr.id, season_id=sea_old.id, teams_count=3, matches_total=3, matches_played=2
            )
        )
        s.add(
            TeamSeasonStatisticsModel(
                team_season_id=r1.id,
                season_id=sea_old.id,
                matches_played=1,
                wins=1,
                losses=0,
                sets_won=3,
                sets_lost=0,
                metrics={"ranking_points": 3},
            )
        )

        # Two-legged teams
        b1, b2 = _mk_ts(p_two_leg, sea_old, c1, "A BAR"), _mk_ts(p_two_leg, sea_old, c2, "B BAR")
        s.add_all(
            [
                _mk_match(p_two_leg, sea_old, "B01", 1, date(2024, 5, 1), b1, b2, win=b1, hs=3, as_=1),
                _mk_match(p_two_leg, sea_old, "B02", 2, date(2024, 5, 8), b2, b1, win=b2, hs=3, as_=2),
            ]
        )
        s.add(
            PoolStatisticsModel(
                pool_id=p_two_leg.id, season_id=sea_old.id, teams_count=2, matches_total=2, matches_played=2
            )
        )
        s.add(
            TeamSeasonStatisticsModel(
                team_season_id=b1.id,
                season_id=sea_old.id,
                matches_played=2,
                wins=1,
                losses=1,
                sets_won=5,
                sets_lost=4,
                metrics={"ranking_points": 4},
            )
        )

        # 4-team KO + 3rd place match
        k1 = _mk_ts(p_ko, sea_old, c1, "A KO")
        k2 = _mk_ts(p_ko, sea_old, c2, "B KO")
        k3 = _mk_ts(p_ko, sea_old, c3, "C KO")
        k4 = _mk_ts(p_ko, sea_old, c4, "D KO")
        s.add_all(
            [
                _mk_match(p_ko, sea_old, "K01", 1, date(2024, 5, 12), k1, k2, win=k1, hs=3, as_=0),
                _mk_match(p_ko, sea_old, "K02", 1, date(2024, 5, 12), k3, k4, win=k3, hs=3, as_=1),
                _mk_match(p_ko, sea_old, "K03", 2, date(2024, 5, 19), k1, k3, win=k1, hs=3, as_=2),
                _mk_match(p_ko, sea_old, "K04", 2, date(2024, 5, 19), k2, k4, win=k2, hs=3, as_=0),
            ]
        )
        s.add(
            PoolStatisticsModel(pool_id=p_ko.id, season_id=sea_old.id, teams_count=4, matches_total=4, matches_played=4)
        )

        # Multi-tour youth pool (3 meetings between same pair)
        m1, m2 = _mk_ts(p_multi, sea_curr, c1, "A M15"), _mk_ts(p_multi, sea_curr, c2, "B M15")
        s.add_all(
            [
                _mk_match(p_multi, sea_curr, "M01", 1, date(2026, 10, 1), m1, m2, win=m1, hs=2, as_=0),
                _mk_match(p_multi, sea_curr, "M02", 2, date(2026, 11, 1), m2, m1, win=m1, hs=0, as_=2),
                _mk_match(p_multi, sea_curr, "M03", 3, date(2026, 12, 1), m1, m2, win=m1, hs=2, as_=1),
            ]
        )
        s.add(
            PoolStatisticsModel(
                pool_id=p_multi.id, season_id=sea_curr.id, teams_count=2, matches_total=3, matches_played=3
            )
        )
        s.add(
            TeamSeasonStatisticsModel(
                team_season_id=m1.id,
                season_id=sea_curr.id,
                matches_played=3,
                wins=3,
                losses=0,
                sets_won=6,
                sets_lost=1,
                metrics={"ranking_points": 9},
            )
        )

        # Player present in m1 (3 matches, libero), b1 (2 matches), r1 (1 match)
        player = PersonModel(full_name="Test Libero", normalized_name="TEST LIBERO", licence="1234567")
        s.add(player)
        s.flush()
        s.add_all(
            [
                PlayerSeasonStatisticsModel(
                    person_id=player.id,
                    season_id=sea_curr.id,
                    team_season_id=m1.id,
                    matches_listed=3,
                    matches_played=3,
                    sets_played=6,
                    metrics={"wins": 3, "losses": 0, "libero_matches": 3},
                ),
                PlayerSeasonStatisticsModel(
                    person_id=player.id,
                    season_id=sea_old.id,
                    team_season_id=b1.id,
                    matches_listed=2,
                    matches_played=1,
                    sets_played=3,
                    metrics={
                        "wins": 1,
                        "losses": 1,
                        "rallies_played": 45,
                        "match_rallies_known": 90,
                        "court_presence_pct": 50.0,
                    },
                ),
                PlayerSeasonStatisticsModel(
                    person_id=player.id,
                    season_id=sea_old.id,
                    team_season_id=r1.id,
                    matches_listed=1,
                    matches_played=1,
                    sets_played=3,
                    metrics={"wins": 1, "losses": 0},
                ),
            ]
        )
        s.commit()
        ids = {
            "rr": p_single_rr.id,
            "tl": p_two_leg.id,
            "ko": p_ko.id,
            "multi": p_multi.id,
            "m1": m1.id,
            "c1": c1.id,
            "player": player.id,
        }

    app = create_app(engine=engine)
    client: Any = TestClient(app)

    # Past season unfinished pool must NEVER be marked provisional
    rr_res = client.get(f"/api/pools/{ids['rr']}").json()
    assert rr_res["pool"]["is_provisional"] is False
    assert rr_res["format_analysis"]["type"] == "round_robin_single"

    # Two-legged tie detection & winner (b1 won 5-4 sets after 1-1 split!)
    tl_res = client.get(f"/api/pools/{ids['tl']}").json()
    assert tl_res["format_analysis"]["type"] == "two_legged"
    assert tl_res["two_legged"] is not None
    assert tl_res["two_legged"]["team1"]["sets_won"] == 5

    # Knockout detection with structured bracket_sections & feeds_match_id
    ko_res = client.get(f"/api/pools/{ids['ko']}").json()
    assert ko_res["format_analysis"]["type"] == "knockout"
    assert len(ko_res["format_analysis"]["bracket_sections"]) == 1
    sec = ko_res["format_analysis"]["bracket_sections"][0]
    assert sec["champion"]["team_name"] == "A KO"
    assert sec["third_place_match"] is not None
    assert any(m.get("feeds_match_id") is not None for rd in sec["rounds"] for m in rd["matches"])

    # Multi-tour youth pool detection & non-CDF team_journey
    multi_res = client.get(f"/api/pools/{ids['multi']}").json()
    assert multi_res["format_analysis"]["type"] == "round_robin_multi"
    team_res = client.get(f"/api/teams/{ids['m1']}").json()
    assert team_res["team"]["pool_format_type"] == "round_robin_multi"
    assert team_res["team_journey"] is not None
    assert len(team_res["team_journey"]["rounds"]) == 3

    # Player min_team_matches filtering + dual match_presence_pct / libero_matches
    p_all = client.get(f"/api/players/{ids['player']}").json()
    assert len(p_all["palmares"]) == 3
    p_min3 = client.get(f"/api/players/{ids['player']}", params={"min_team_matches": 3}).json()
    assert len(p_min3["palmares"]) == 1
    assert p_min3["palmares"][0]["libero_matches"] == 3
    assert p_min3["palmares"][0]["match_presence_pct"] == 100.0
    for row in p_all["palmares"]:
        if row["season"] == "2023/2024":
            assert row["pool_is_provisional"] is False

    # Club min_matches filter (r1=1M, b1=2M, m1=3M + c1 KO team=0M in stats)
    club_min3 = client.get(f"/api/clubs/{ids['c1']}", params={"min_matches": 3}).json()
    assert len(club_min3["teams"]) == 1
    assert club_min3["teams"][0]["id"] == ids["m1"]
