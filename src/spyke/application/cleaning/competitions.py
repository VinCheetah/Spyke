"""Reclassification and match-format backfill for stored FFVB pools."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from spyke.domain.enums import MatchStatus
from spyke.domain.rules.competition_info import (
    determine_category,
    determine_competition_info,
    infer_pool_match_format,
)
from spyke.infrastructure.database.models.models import (
    CompetitionModel,
    EntityModel,
    MatchModel,
    MatchSetModel,
    MatchSetTeamModel,
    PoolModel,
    PrecomputedAnalyticsModel,
)


def reclassify_pools_in_db(session: Session) -> dict[str, int]:
    """Recompute division, category, gender, play_format, and set/point formats for all pools in DB."""
    pool_rows = list(
        session.execute(
            select(PoolModel, CompetitionModel.name, EntityModel.code_ffvb)
            .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
            .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
        ).all()
    )
    if not pool_rows:
        return {"pools_scanned": 0, "pools_updated": 0}

    matches_by_pool: dict[int, list[tuple[int, int | None, int | None]]] = defaultdict(list)
    for m_id, p_id, hs, as_ in session.execute(
        select(MatchModel.id, MatchModel.pool_id, MatchModel.home_sets, MatchModel.away_sets).where(
            MatchModel.status == MatchStatus.PLAYED
        )
    ).all():
        matches_by_pool[p_id].append((m_id, hs, as_))

    sets_by_match: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for m_id, num, hs, as_ in session.execute(
        select(MatchSetModel.match_id, MatchSetModel.number, MatchSetModel.home_score, MatchSetModel.away_score)
    ).all():
        sets_by_match[m_id].append((num, hs, as_))

    starters_expr = (
        case((MatchSetTeamModel.pos_1_player_id.is_not(None), 1), else_=0)
        + case((MatchSetTeamModel.pos_2_player_id.is_not(None), 1), else_=0)
        + case((MatchSetTeamModel.pos_3_player_id.is_not(None), 1), else_=0)
        + case((MatchSetTeamModel.pos_4_player_id.is_not(None), 1), else_=0)
        + case((MatchSetTeamModel.pos_5_player_id.is_not(None), 1), else_=0)
        + case((MatchSetTeamModel.pos_6_player_id.is_not(None), 1), else_=0)
    )
    max_starters_by_pool: dict[int, int] = {
        p_id: int(mx or 0)
        for p_id, mx in session.execute(
            select(MatchModel.pool_id, func.max(starters_expr))
            .select_from(MatchSetTeamModel)
            .join(MatchSetModel, MatchSetTeamModel.match_set_id == MatchSetModel.id)
            .join(MatchModel, MatchSetModel.match_id == MatchModel.id)
            .group_by(MatchModel.pool_id)
        ).all()
    }

    updated = 0
    for pool, comp_name, org_code in pool_rows:
        cat = determine_category(
            comp_name,
            pool.name,
            pool.code,
            raw_category=pool.category.value,
            entity_code=org_code,
        )
        info = determine_competition_info(
            pool.echelon,
            cat,
            pool.name,
            comp_name,
            pool.code,
            raw_gender=pool.gender.value,
            entity_code=org_code,
        )
        txt = f"{comp_name} {pool.name}".upper()
        has_explicit_fmt = any(
            tok in txt
            for tok in ("2X2", "3X3", "4X4", "6X6", "2/2", "3/3", "4/4", "6/6", "2*2", "3*3", "4*4", "6*6")
        )
        p_matches = matches_by_pool.get(pool.id, [])
        match_scores = [(hs, as_, sets_by_match.get(m_id, [])) for m_id, hs, as_ in p_matches]
        max_st = max_starters_by_pool.get(pool.id, 0)
        new_fmt, new_stw, new_pps, new_tb = infer_pool_match_format(
            base_format=info.format,
            base_sets_to_win=info.sets_to_win,
            base_points_per_set=info.points_per_set,
            base_tiebreak_points=info.tiebreak_points,
            match_scores=match_scores,
            max_fdme_starters=max_st if max_st > 0 else None,
            has_explicit_play_format=has_explicit_fmt,
        )
        changed = False
        updates: dict[str, Any] = {
            "division": info.division,
            "category": info.category,
            "gender": info.gender,
            "play_format": new_fmt,
            "play_variant": info.variant,
            "sets_to_win": new_stw,
            "points_per_set": new_pps,
            "tiebreak_points": new_tb,
        }
        for attr, val in updates.items():
            if getattr(pool, attr) != val:
                setattr(pool, attr, val)
                changed = True
        if changed:
            updated += 1

    if updated:
        # Invalidate cached filter/home snapshots so new Divisions (e.g. SUPERCOUPE) appear right away
        session.execute(delete(PrecomputedAnalyticsModel))
    session.flush()
    return {"pools_scanned": len(pool_rows), "pools_updated": updated}
