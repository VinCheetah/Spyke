"""Structured tournament reconstruction and club/player campaign consolidation for Coupes de France Jeunes."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from spyke.application.statistics.engine import _ffvb_ranking_points  # pyright: ignore[reportPrivateUsage]
from spyke.domain.enums import MatchStatus
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    MatchModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
)
from spyke.web.common import safe_pct
from spyke.web.geo import parse_club_colors
from spyke.web.levels import (
    acjeunes_prefixes_for_series_title,
    extract_competition_series,
)
from spyke.web.logos import club_public_logo_url

_DIRECT_TOURNAMENT_PREFIXES = frozenset({"PF", "PM", "VF", "VM", "YF", "YM"})
_PLACEHOLDER_FEDERAL_CLUB_CODES = frozenset({"9990001"})


def _is_usable_club(club: ClubModel | None) -> bool:
    return club is not None and (club.code_ffvb or "").strip() not in _PLACEHOLDER_FEDERAL_CLUB_CODES


def _team_canonical_key(
    ts: TeamSeasonModel | None,
    name_to_club_id: dict[str, int] | None = None,
) -> tuple[str, Any] | None:
    if ts is None:
        return None
    if ts.club_id is not None and (ts.club is None or _is_usable_club(ts.club)):
        return ("club", int(ts.club_id))
    if name_to_club_id and ts.normalized_name in name_to_club_id:
        return ("club", int(name_to_club_id[ts.normalized_name]))
    return ("name", ts.normalized_name)


def _natural_pool_sort_key(code: str, name: str) -> tuple[int, int, str]:
    up_code = (code or "").upper()
    up_name = (name or "").upper()
    # Extract trailing number or letter for natural ordering (A..Z then 1..99)
    import re

    if m := re.search(r"POULE\s+(\d+)\b", up_name):
        return (1, int(m.group(1)), up_code)
    if m := re.search(r"POULE\s+([A-Z])\b", up_name):
        return (0, ord(m.group(1)), up_code)
    if len(up_code) >= 3:
        tail = up_code[2:]
        if tail.isdigit():
            return (1, int(tail), up_code)
        if tail.isalpha():
            return (0, ord(tail[0]), up_code)
    return (2, 0, up_code)


def _mini_pool_label(pool_code: str, pool_name: str, *, is_phase_finale: bool = False) -> str:
    import re

    up = (pool_name or "").upper()
    if m := re.search(r"POULE\s+([A-Z0-9]+)\b", up):
        lbl = f"Poule {m.group(1)}"
    elif len(pool_code) >= 3:
        lbl = f"Poule {pool_code[2:].upper()}"
    else:
        lbl = pool_code
    if "PLACES" in up:
        if m_pl := re.search(r"(PLACES?\s+\d+\s*(?:[ÀA]|->|-|>)\s*\d+)", up):
            return f"{lbl} · {m_pl.group(1).title()}"
    if is_phase_finale:
        return f"Brassage — {lbl}"
    return lbl


def _serialize_match_compact(
    m: MatchModel,
    name_to_club_id: dict[str, int] | None = None,
) -> dict[str, Any]:
    h_club = m.home_team.club if m.home_team else None
    a_club = m.away_team.club if m.away_team else None
    h_key = _team_canonical_key(m.home_team, name_to_club_id)
    a_key = _team_canonical_key(m.away_team, name_to_club_id)
    win_key: tuple[str, Any] | None = None
    if m.winner_team_id is not None:
        if m.winner_team_id == m.home_team_id:
            win_key = h_key
        elif m.winner_team_id == m.away_team_id:
            win_key = a_key
    return {
        "id": m.id,
        "code": m.code,
        "journee": m.journee,
        "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
        "status": m.status.value,
        "home_team_id": m.home_team_id,
        "home_club_id": m.home_team.club_id if m.home_team else (h_key[1] if h_key and h_key[0] == "club" else None),
        "home_key": f"{h_key[0]}:{h_key[1]}" if h_key else None,
        "home_name": m.home_team.name if m.home_team else ("Exempt / Bye" if m.away_team_id else "À déterminer"),
        "home_logo_url": club_public_logo_url(h_club) if h_club else None,
        "home_colors": parse_club_colors(h_club.colors) if h_club else [],
        "away_team_id": m.away_team_id,
        "away_club_id": m.away_team.club_id if m.away_team else (a_key[1] if a_key and a_key[0] == "club" else None),
        "away_key": f"{a_key[0]}:{a_key[1]}" if a_key else None,
        "away_name": m.away_team.name if m.away_team else ("Exempt / Bye" if m.home_team_id else "À déterminer"),
        "away_logo_url": club_public_logo_url(a_club) if a_club else None,
        "away_colors": parse_club_colors(a_club.colors) if a_club else [],
        "home_sets": m.home_sets,
        "away_sets": m.away_sets,
        "winner_team_id": m.winner_team_id,
        "winner_key": f"{win_key[0]}:{win_key[1]}" if win_key else None,
        "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
    }


def compute_mini_pool_standings(
    matches: list[MatchModel],
    *,
    qualified_keys: set[tuple[str, Any]] | None = None,
    name_to_club_id: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Compute standings strictly from the matches of one isolated tour/mini-pool."""
    acc: dict[tuple[str, Any], dict[str, Any]] = {}

    def _ensure_team(ts: TeamSeasonModel | None) -> tuple[str, Any] | None:
        key = _team_canonical_key(ts, name_to_club_id)
        if key is None or ts is None:
            return None
        if key not in acc:
            club = ts.club
            acc[key] = {
                "key": key,
                "key_str": f"{key[0]}:{key[1]}",
                "team_season_id": ts.id,
                "team_name": ts.name,
                "club_id": club.id if club else (key[1] if key[0] == "club" else None),
                "club_name": club.name if club else None,
                "club_logo_url": club_public_logo_url(club) if club else None,
                "club_colors": parse_club_colors(club.colors) if club else [],
                "ranking_points": 0,
                "matches_played": 0,
                "wins": 0,
                "losses": 0,
                "sets_won": 0,
                "sets_lost": 0,
                "points_for": 0,
                "points_against": 0,
                "qualified": bool(qualified_keys and key in qualified_keys),
            }
        elif acc[key]["club_logo_url"] is None and ts.club is not None:
            acc[key]["club_logo_url"] = club_public_logo_url(ts.club)
            acc[key]["club_colors"] = parse_club_colors(ts.club.colors)
            acc[key]["club_name"] = ts.club.name
        return key

    for m in matches:
        hk = _ensure_team(m.home_team)
        ak = _ensure_team(m.away_team)
        is_played = m.status in (
            MatchStatus.PLAYED,
            MatchStatus.FORFEIT,
            MatchStatus.PENALTY,
            MatchStatus.DOUBLE_FORFEIT,
        )
        if not is_played:
            continue
        hs = m.home_sets or 0
        as_ = m.away_sets or 0
        hp = m.home_total_points or sum(s.home_score for s in m.sets)
        ap = m.away_total_points or sum(s.away_score for s in m.sets)

        if hk is not None:
            h_won = (m.winner_team_id == m.home_team_id) if m.winner_team_id is not None else None
            st = acc[hk]
            st["matches_played"] += 1
            if h_won is True:
                st["wins"] += 1
            elif h_won is False or m.status == MatchStatus.DOUBLE_FORFEIT:
                st["losses"] += 1
            st["sets_won"] += hs
            st["sets_lost"] += as_
            st["points_for"] += hp
            st["points_against"] += ap
            st["ranking_points"] += _ffvb_ranking_points(hs, as_, won=h_won, is_forfeit=m.is_forfeit)

        if ak is not None:
            a_won = (m.winner_team_id == m.away_team_id) if m.winner_team_id is not None else None
            st = acc[ak]
            st["matches_played"] += 1
            if a_won is True:
                st["wins"] += 1
            elif a_won is False or m.status == MatchStatus.DOUBLE_FORFEIT:
                st["losses"] += 1
            st["sets_won"] += as_
            st["sets_lost"] += hs
            st["points_for"] += ap
            st["points_against"] += hp
            st["ranking_points"] += _ffvb_ranking_points(as_, hs, won=a_won, is_forfeit=m.is_forfeit)

    ordered = sorted(
        acc.values(),
        key=lambda st: (
            -st["ranking_points"],
            -st["wins"],
            -(st["sets_won"] - st["sets_lost"]),
            -(st["points_for"] - st["points_against"]),
            st["team_name"],
        ),
    )
    for idx, row in enumerate(ordered, start=1):
        row["rank"] = idx
    return ordered


def _placement_label_fr(rank: int) -> str:
    if rank == 1:
        return "🏆 Vainqueur (1er)"
    if rank == 2:
        return "🥈 Finaliste (2e)"
    if rank == 3:
        return "🥉 3e place"
    return f"{rank}e place"


def _ko_round_label_by_count(cnt: int, *, is_final_round: bool = False, lo: int = 1, hi: int = 0) -> str:
    """Return a clean French knockout round label based on match count and rank range."""
    if is_final_round or cnt == 1:
        if lo == 1:
            return "Finale"
        if lo == 3:
            return "Petite Finale (3e–4e)"
        return f"Finale ({lo}e–{hi}e)" if hi > lo else "Finale"
    suffix = f" (Places {lo}–{hi})" if hi > lo > 1 else ""
    if cnt == 2:
        return f"Demi-finales{suffix}"
    if cnt == 4:
        return f"Quarts de finale{suffix}"
    if cnt == 8:
        return f"8es de finale{suffix}"
    if cnt == 16:
        return f"16es de finale{suffix}"
    return f"Tour ({cnt} matchs){suffix}"


def _wire_tree_rounds(
    round_lists: list[tuple[str, list[dict[str, Any]]]],
    *,
    single_elim: bool = True,
) -> list[dict[str, Any]]:
    """Order each round in feeder-pair order (top-down from Finale) and attach ``feeds_match_id``."""
    if not round_lists:
        return []
    ordered_rounds: list[list[dict[str, Any]]] = [[] for _ in round_lists]
    # Start from the last round
    ordered_rounds[-1] = list(round_lists[-1][1])
    for r_i in range(len(round_lists) - 2, -1, -1):
        parents = ordered_rounds[r_i + 1]
        children = list(round_lists[r_i][1])
        used_ids: set[int] = set()
        new_order: list[dict[str, Any]] = []

        def _find_feeder(
            team_key: str | None,
            ch_list: list[dict[str, Any]] = children,
            u_ids: set[int] = used_ids,
        ) -> dict[str, Any] | None:
            if not team_key:
                return None
            for cm in ch_list:
                if cm["id"] in u_ids:
                    continue
                if cm.get("home_key") == team_key or cm.get("away_key") == team_key:
                    return cm
            return None

        for pm in parents:
            for side_key in (pm.get("home_key"), pm.get("away_key")):
                f = _find_feeder(side_key)
                if f is not None:
                    f["feeds_match_id"] = pm["id"]
                    used_ids.add(f["id"])
                    new_order.append(f)

        # Any remaining children (e.g. scheduled/unlinked or partial brackets)
        for cm in children:
            if cm["id"] not in used_ids:
                if single_elim and parents:
                    # Try matching winner_key if available
                    wkey = cm.get("winner_key")
                    for pm in parents:
                        if wkey and wkey in (pm.get("home_key"), pm.get("away_key")):
                            cm["feeds_match_id"] = pm["id"]
                            break
                new_order.append(cm)
        ordered_rounds[r_i] = new_order

    return [
        {
            "key": round_lists[idx][0],
            "label": round_lists[idx][0],
            "matches": ordered_rounds[idx],
        }
        for idx in range(len(round_lists))
        if ordered_rounds[idx]
    ]


def _bitval(sig: tuple[bool, ...]) -> int:
    """Convert a Win/Loss boolean tuple (True=win=0, False=loss=1) into 0-based bracket index."""
    val = 0
    for won in sig:
        val = (val << 1) | (0 if won else 1)
    return val


def build_structured_bracket(
    knockout_matches: list[MatchModel],
    *,
    rank_offset: int = 0,
    brassage_ranks: dict[tuple[str, Any], int] | None = None,
    intermediate_ranks: dict[tuple[str, Any], int] | None = None,
    name_to_club_id: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[tuple[str, Any], int]]:
    """Reconstruct connected bracket trees, classification rounds, and final ranks.

    Returns ``(bracket_rounds, bracket_sections, ranks)`` where:
    - ``bracket_rounds`` is the flat list of rounds (backward-compatible).
    - ``bracket_sections`` groups matches into connected elimination trees (main + classification)
      with ``feeds_match_id`` links, ``third_place_match``, and ``champion`` metadata.
    - ``ranks`` maps canonical team keys to resolved final ranks.
    """
    if not knockout_matches:
        return [], [], {}

    ordered = sorted(
        knockout_matches,
        key=lambda m: (m.journee or 0, m.scheduled_date.isoformat() if m.scheduled_date else "", m.code, m.id),
    )

    is_single_pool = len({m.pool_id for m in ordered}) == 1

    def _graph_key(ts: TeamSeasonModel | None) -> tuple[str, Any] | None:
        if ts is None:
            return None
        if is_single_pool:
            return ("ts", int(ts.id))
        return _team_canonical_key(ts, name_to_club_id)

    # 1. Partition matches into connected components on the team graph
    parent_uf: dict[tuple[str, Any], tuple[str, Any]] = {}

    def _find(x: tuple[str, Any]) -> tuple[str, Any]:
        while parent_uf.get(x, x) != x:
            parent_uf[x] = parent_uf.get(parent_uf[x], parent_uf[x])
            x = parent_uf[x]
        return x

    def _union(a: tuple[str, Any], b: tuple[str, Any]) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent_uf[rb] = ra

    match_keys: dict[int, tuple[tuple[str, Any] | None, tuple[str, Any] | None]] = {}
    graph_to_canonical: dict[tuple[str, Any], tuple[str, Any]] = {}
    for m in ordered:
        hk = _graph_key(m.home_team)
        ak = _graph_key(m.away_team)
        if hk is not None and m.home_team is not None:
            ck_h = _team_canonical_key(m.home_team, name_to_club_id)
            if ck_h is not None:
                graph_to_canonical[hk] = ck_h
        if ak is not None and m.away_team is not None:
            ck_a = _team_canonical_key(m.away_team, name_to_club_id)
            if ck_a is not None:
                graph_to_canonical[ak] = ck_a
        match_keys[m.id] = (hk, ak)
        if hk is not None:
            parent_uf.setdefault(hk, hk)
        if ak is not None:
            parent_uf.setdefault(ak, ak)
        if hk is not None and ak is not None:
            _union(hk, ak)

    comp_buckets: dict[Any, list[MatchModel]] = defaultdict(list)
    for m in ordered:
        hk, ak = match_keys[m.id]
        anchor = hk if hk is not None else ak
        comp_id: Any = _find(anchor) if anchor is not None else ("isolated", m.id)
        comp_buckets[comp_id].append(m)

    # Sort components so top-tier brackets (lowest pre-rank, largest size, highest final journee) come first
    def _comp_sort_key(ms: list[MatchModel]) -> tuple[float, int, int, str]:
        tkeys: set[tuple[str, Any]] = set()
        for m in ms:
            hk, ak = match_keys[m.id]
            if hk:
                tkeys.add(graph_to_canonical.get(hk, hk))
            if ak:
                tkeys.add(graph_to_canonical.get(ak, ak))
        iranks = [intermediate_ranks[tk] for tk in tkeys if intermediate_ranks and tk in intermediate_ranks]
        branks = [brassage_ranks[tk] for tk in tkeys if brassage_ranks and tk in brassage_ranks]
        if iranks:
            avg_r = sum(iranks) / len(iranks)
        elif branks:
            avg_r = sum(branks) / len(branks)
        else:
            avg_r = 999.0
        # Bucket top-half vs bottom-half when pre-ranks exist
        rank_bucket = round(avg_r, 2)
        max_j = max((int(m.journee or 0) for m in ms), default=0)
        max_code = max((m.code for m in ms), default="")
        return (rank_bucket, -len(ms), -max_j, "" if max_code == "" else f"{max_code}")

    # Note: for PFP/PFO without intermediate_ranks difference, higher leaf journee/code is higher rank (1-2 is last)
    sorted_comps = sorted(comp_buckets.values(), key=_comp_sort_key)
    # If multiple components have identical rank_bucket (e.g. 999.0), sort descending by max_j and max_code
    if len(sorted_comps) > 1 and all(_comp_sort_key(c)[0] == _comp_sort_key(sorted_comps[0])[0] for c in sorted_comps):
        sorted_comps.sort(
            key=lambda ms: (
                -len({tk for m in ms for tk in match_keys[m.id] if tk is not None}),
                -max((int(m.journee or 0) for m in ms), default=0),
                "" if not ms else min(m.code for m in ms),
            )
        )
        distinct_pools = {m.pool_id for ms in sorted_comps for m in ms}
        if len(distinct_pools) == 1:
            sorted_comps.sort(
                key=lambda ms: (
                    -len(ms),
                    -max((int(m.journee or 0) for m in ms), default=0),
                )
            )

    # Special case: 1-round disjoint pairings (e.g. MFA 2 matches, CFL 7 matches) -> render as a single round
    if len(sorted_comps) >= 2 and all(len(c) == 1 for c in sorted_comps):
        round_lbl = _ko_round_label_by_count(len(ordered), is_final_round=False, lo=1, hi=0)
        if round_lbl.startswith("Tour ("):
            round_lbl = "Matchs du tour"
        ser_all: list[dict[str, Any]] = []
        for m in ordered:
            d = _serialize_match_compact(m, name_to_club_id)
            d["feeds_match_id"] = None
            ser_all.append(d)
        r_obj: dict[str, Any] = {"key": "tour_1", "label": round_lbl, "tier": "main", "matches": ser_all}
        s_obj: dict[str, Any] = {
            "key": "se_disjoint",
            "title": round_lbl,
            "tier": "main",
            "rank_range": None,
            "rounds": [{"key": "tour_1", "label": round_lbl, "matches": ser_all}],
            "third_place_match": None,
            "placement_matches": [],
            "champion": None,
        }
        return [r_obj], [s_obj], {}

    ranks: dict[tuple[str, Any], int] = {}
    rounds_out: list[dict[str, Any]] = []
    sections_out: list[dict[str, Any]] = []
    running_offset = rank_offset

    for comp_idx, comp_ms in enumerate(sorted_comps):
        comp_ordered = sorted(
            comp_ms,
            key=lambda m: (m.journee or 0, m.scheduled_date.isoformat() if m.scheduled_date else "", m.code, m.id),
        )
        comp_teams = {tk for m in comp_ordered for tk in match_keys[m.id] if tk is not None}

        # Check if journees represent true sequential rounds in this component
        by_j: dict[int, list[MatchModel]] = defaultdict(list)
        for m in comp_ordered:
            by_j[int(m.journee or 0)].append(m)

        def _journees_are_clean_rounds(
            grouped_j: dict[int, list[MatchModel]] = by_j,
        ) -> bool:
            if len(grouped_j) < 2 or 99 in grouped_j:
                return False
            singleton_cnt = sum(1 for ms in grouped_j.values() if len(ms) == 1)
            if singleton_cnt > 2:
                return False
            for ms in grouped_j.values():
                seen_in_j: set[tuple[str, Any]] = set()
                for m in ms:
                    hk, ak = match_keys[m.id]
                    for tk in (hk, ak):
                        if tk is not None:
                            if tk in seen_in_j:
                                return False
                            seen_in_j.add(tk)
            return True

        match_round: dict[int, int] = {}
        if _journees_are_clean_rounds():
            j_to_r = {j: idx + 1 for idx, j in enumerate(sorted(by_j))}
            for m in comp_ordered:
                match_round[m.id] = j_to_r[int(m.journee or 0)]
        else:
            # Topological round assignment (chronological / code order)
            comp_chrono = sorted(
                comp_ordered,
                key=lambda m: (m.scheduled_date.isoformat() if m.scheduled_date else "", m.journee or 0, m.code, m.id),
            )
            comp_ordered = comp_chrono
            team_last_r: dict[tuple[str, Any], int] = defaultdict(int)
            for m in comp_ordered:
                hk, ak = match_keys[m.id]
                r_idx = max(team_last_r[hk] if hk else 0, team_last_r[ak] if ak else 0) + 1
                match_round[m.id] = r_idx
                if hk is not None:
                    team_last_r[hk] = r_idx
                if ak is not None:
                    team_last_r[ak] = r_idx

        max_r = max(match_round.values(), default=0)

        # Compute prior Win/Loss sequences inside this component
        prior_wl: dict[tuple[int, tuple[str, Any]], tuple[bool, ...]] = {}
        running_wl: dict[tuple[str, Any], list[bool]] = defaultdict(list)
        for m in sorted(comp_ordered, key=lambda x: (match_round[x.id], x.code, x.id)):
            hk, ak = match_keys[m.id]
            if hk is not None:
                prior_wl[(m.id, hk)] = tuple(running_wl[hk])
            if ak is not None:
                prior_wl[(m.id, ak)] = tuple(running_wl[ak])
            if m.winner_team_id is not None:
                if hk is not None:
                    running_wl[hk].append(m.winner_team_id == m.home_team_id)
                if ak is not None:
                    running_wl[ak].append(m.winner_team_id == m.away_team_id)

        # Detect whether this component is a placement bracket (losers keep playing) or pure single-elimination
        has_loser_continuations = False
        for m in comp_ordered:
            r_idx = match_round[m.id]
            if r_idx < max_r:
                hk, ak = match_keys[m.id]
                hwl = prior_wl.get((m.id, hk), ()) if hk else ()
                awl = prior_wl.get((m.id, ak), ()) if ak else ()
                if (False in hwl) or (False in awl):
                    has_loser_continuations = True
                    break
        # Also if last round has >2 matches or 2 matches where both are placement finals (in 2+ round bracket)
        last_round_ms = [m for m in comp_ordered if match_round[m.id] == max_r]
        if max_r >= 3 and len(last_round_ms) >= 3:
            has_loser_continuations = True

        # Serialize helper with match_round attached
        def _ser(m: MatchModel, placement_lbl: str | None = None) -> dict[str, Any]:
            d = _serialize_match_compact(m, name_to_club_id)
            d["feeds_match_id"] = None
            if placement_lbl:
                d["placement_label"] = placement_lbl
            return d

        def _record_pair_rank(m: MatchModel, r_win: int, r_lose: int) -> None:
            hk, ak = match_keys[m.id]
            ck_h = graph_to_canonical.get(hk, hk) if hk else None
            ck_a = graph_to_canonical.get(ak, ak) if ak else None
            if m.winner_team_id is not None:
                if m.winner_team_id == m.home_team_id:
                    if ck_h:
                        ranks[ck_h] = r_win
                    if ck_a:
                        ranks[ck_a] = r_lose
                elif m.winner_team_id == m.away_team_id:
                    if ck_a:
                        ranks[ck_a] = r_win
                    if ck_h:
                        ranks[ck_h] = r_lose

        def _champion_from_match(m_dict: dict[str, Any] | None) -> dict[str, Any] | None:
            if not m_dict or not m_dict.get("winner_team_id"):
                return None
            if m_dict["winner_team_id"] == m_dict.get("home_team_id"):
                return {
                    "team_season_id": m_dict.get("home_team_id"),
                    "team_name": m_dict.get("home_name"),
                    "club_logo_url": m_dict.get("home_logo_url"),
                    "club_colors": m_dict.get("home_colors", []),
                    "key_str": m_dict.get("home_key"),
                }
            return {
                "team_season_id": m_dict.get("away_team_id"),
                "team_name": m_dict.get("away_name"),
                "club_logo_url": m_dict.get("away_logo_url"),
                "club_colors": m_dict.get("away_colors", []),
                "key_str": m_dict.get("away_key"),
            }

        if has_loser_continuations and max_r >= 2:
            # Placement bracket: classify every match by its exact W/L signature
            match_sig: dict[int, tuple[bool, ...]] = {}
            by_sig: dict[tuple[bool, ...], list[MatchModel]] = defaultdict(list)
            for m in comp_ordered:
                r_idx = match_round[m.id]
                hk, ak = match_keys[m.id]
                hwl = prior_wl.get((m.id, hk), ()) if hk else ()
                awl = prior_wl.get((m.id, ak), ()) if ak else ()
                sig_raw = hwl if len(hwl) >= len(awl) else awl
                sig = sig_raw[: r_idx - 1]
                # Pad if a match has fewer recorded prior matches (unplayed earlier match)
                if len(sig) < r_idx - 1:
                    sig = sig + (True,) * (r_idx - 1 - len(sig))
                match_sig[m.id] = sig
                by_sig[sig].append(m)

            # Determine rank span of this component (2**max_r or len(comp_teams))
            comp_span = max(len(comp_teams), 1 << max_r)
            if comp_span % 2 == 1:
                comp_span += 1
            comp_lo = running_offset + 1
            comp_hi = running_offset + comp_span

            # Assign ranks for all final-round placement matches
            final_sigs = [s for s in by_sig if len(s) == max_r - 1]
            for sig in final_sigs:
                pair_rk = running_offset + 1 + 2 * _bitval(sig)
                for m in by_sig[sig]:
                    _record_pair_rank(m, pair_rk, pair_rk + 1)

            # Build connected sub-bracket sections:
            # 1) Main winners path (prefix = ())
            # 2) Each classification root prefix ending in False with >= 2 rounds remaining (len(prefix) <= max_r - 2)
            def _build_sub_tree(
                prefix: tuple[bool, ...],
                *,
                is_main_section: bool,
                c_idx: int = comp_idx,
                c_lo: int = comp_lo,
                c_hi: int = comp_hi,
                m_r: int = max_r,
                r_off: int = running_offset,
                sig_map: dict[tuple[bool, ...], list[MatchModel]] = by_sig,
            ) -> dict[str, Any] | None:
                p_len = len(prefix)
                rem_rounds = m_r - p_len
                if rem_rounds < 1:
                    return None
                sub_lo = r_off + 1 + 2 * (_bitval(prefix) << max(0, rem_rounds - 1))
                sub_hi = r_off + 2 * ((_bitval(prefix) + 1) << max(0, rem_rounds - 1))

                round_lists: list[tuple[str, list[dict[str, Any]]]] = []
                for step in range(rem_rounds):
                    sig_step = prefix + (True,) * step
                    ms_step = sig_map.get(sig_step, [])
                    if not ms_step:
                        continue
                    is_fin = step == rem_rounds - 1
                    lbl = _ko_round_label_by_count(
                        len(ms_step),
                        is_final_round=is_fin,
                        lo=sub_lo,
                        hi=sub_hi if is_fin else (r_off + (1 << m_r) if prefix == () else sub_hi),
                    )
                    if prefix == () and not is_fin:
                        lbl = _ko_round_label_by_count(len(ms_step), is_final_round=False, lo=c_lo, hi=c_hi)
                    elif is_fin:
                        lbl = (
                            "Finale (1er – 2e)"
                            if sub_lo == 1
                            else f"Match {sub_lo}e – {sub_lo + 1}e place"
                        )
                    round_lists.append((lbl, [_ser(m) for m in ms_step]))

                if not round_lists:
                    return None

                wired = _wire_tree_rounds(round_lists, single_elim=True)

                # Attach loser final (3rd-place equivalent of this sub-bracket) if rem_rounds >= 2
                third_m_dict: dict[str, Any] | None = None
                if rem_rounds >= 2:
                    third_sig = prefix + (True,) * (rem_rounds - 2) + (False,)
                    third_ms = sig_map.get(third_sig, [])
                    if third_ms:
                        t_rk = r_off + 1 + 2 * _bitval(third_sig)
                        t_lbl = "Petite Finale (3e – 4e)" if t_rk == 3 else f"Match {t_rk}e – {t_rk + 1}e place"
                        third_m_dict = _ser(third_ms[0], placement_lbl=t_lbl)

                fin_match = wired[-1]["matches"][0] if wired and wired[-1]["matches"] else None
                champ = _champion_from_match(fin_match) if is_main_section and sub_lo == 1 else None
                if is_main_section:
                    sec_title = (
                        f"Tableau Principal (Places {c_lo}–{c_hi})"
                        if c_lo == 1
                        else f"Tableau Places {c_lo}–{c_hi}"
                    )
                else:
                    sec_title = f"Tableau de classement (Places {sub_lo}–{sub_hi})"

                return {
                    "key": f"sec_{c_idx}_{'_'.join('W' if b else 'L' for b in prefix) or 'main'}",
                    "title": sec_title,
                    "tier": "main" if (is_main_section and c_lo == 1) else "classification",
                    "rank_range": [sub_lo, sub_hi],
                    "rounds": wired,
                    "third_place_match": third_m_dict,
                    "placement_matches": [],
                    "champion": champ,
                }

            main_sec = _build_sub_tree((), is_main_section=True)
            if main_sec:
                sections_out.append(main_sec)
            # Add classification branches (BFS by prefix length then bitval)
            class_prefixes: list[tuple[bool, ...]] = []
            for p_len in range(1, max_r - 1):
                for sig in sorted(by_sig):
                    if len(sig) == p_len and sig[-1] is False:
                        class_prefixes.append(sig)
            class_prefixes.sort(key=lambda s: (len(s), _bitval(s)))
            for pref in class_prefixes:
                c_sec = _build_sub_tree(pref, is_main_section=False)
                if c_sec:
                    sections_out.append(c_sec)

            # Flat backward-compatible rounds_out
            for s_item in sorted(
                by_sig,
                key=lambda s: (len(s), _bitval(s)),
            ):
                ms_s = by_sig[s_item]
                r_len = len(s_item)
                is_fin = r_len == max_r - 1
                if is_fin:
                    p_rk = running_offset + 1 + 2 * _bitval(s_item)
                    if p_rk == 1:
                        lbl = "Finale (1er – 2e)"
                    elif p_rk == 3:
                        lbl = "Petite Finale (3e – 4e)"
                    else:
                        lbl = f"Match {p_rk}e – {p_rk + 1}e place"
                    tier = "main" if p_rk <= 3 else "classification"
                else:
                    block = 1 << (max_r - r_len)
                    b_lo = running_offset + 1 + _bitval(s_item) * block
                    b_hi = b_lo + block - 1
                    lbl = _ko_round_label_by_count(len(ms_s), is_final_round=False, lo=b_lo, hi=b_hi)
                    tier = "main" if b_lo == 1 else "classification"
                rounds_out.append(
                    {
                        "key": f"c{comp_idx}_{'_'.join('W' if b else 'L' for b in s_item) or 'r1'}",
                        "label": lbl,
                        "tier": tier,
                        "matches": [_ser(m) for m in ms_s],
                    }
                )

            running_offset += comp_span

        else:
            # Pure Single-Elimination component (with optional 3rd-place match)
            third_ms: list[MatchModel] = []
            elim_by_r: dict[int, list[MatchModel]] = defaultdict(list)
            for m in comp_ordered:
                r_idx = match_round[m.id]
                hk, ak = match_keys[m.id]
                hwl = prior_wl.get((m.id, hk), ()) if hk else ()
                awl = prior_wl.get((m.id, ak), ()) if ak else ()
                if r_idx == max_r and (False in hwl or False in awl):
                    third_ms.append(m)
                else:
                    elim_by_r[r_idx].append(m)

            round_lists_se: list[tuple[str, list[dict[str, Any]]]] = []
            sorted_rs = sorted(elim_by_r)
            for idx_r, r_idx in enumerate(sorted_rs):
                ms_r = elim_by_r[r_idx]
                is_fin = idx_r == len(sorted_rs) - 1 and len(ms_r) == 1
                if is_fin and running_offset > 0:
                    lbl = f"Match {running_offset + 1}e – {running_offset + 2}e place"
                elif idx_r == 0 and len(sorted_rs) >= 2 and len(ms_r) <= len(elim_by_r[sorted_rs[1]]):
                    lbl = "Tour préliminaire"
                else:
                    lbl = _ko_round_label_by_count(
                        len(ms_r),
                        is_final_round=is_fin,
                        lo=running_offset + 1,
                        hi=running_offset + 2,
                    )
                round_lists_se.append((lbl, [_ser(m) for m in ms_r]))

            wired_se = _wire_tree_rounds(round_lists_se, single_elim=True)

            # Record ranks if single final exists
            if sorted_rs and len(elim_by_r[sorted_rs[-1]]) == 1:
                fin_m = elim_by_r[sorted_rs[-1]][0]
                _record_pair_rank(fin_m, running_offset + 1, running_offset + 2)
            third_dict_se: dict[str, Any] | None = None
            if third_ms:
                _record_pair_rank(third_ms[0], running_offset + 3, running_offset + 4)
                t_lbl = (
                    "Petite Finale (3e – 4e)"
                    if running_offset == 0
                    else f"Match {running_offset + 3}e – {running_offset + 4}e place"
                )
                third_dict_se = _ser(third_ms[0], placement_lbl=t_lbl)

            fin_m_dict = wired_se[-1]["matches"][0] if wired_se and len(wired_se[-1]["matches"]) == 1 else None
            champ_se = _champion_from_match(fin_m_dict) if running_offset == 0 else None

            if wired_se:
                sec_tier = "main" if running_offset == 0 else "classification"
                sec_title = (
                    "Tableau à élimination directe"
                    if running_offset == 0
                    else f"Match {running_offset + 1}e – {running_offset + 2}e place"
                )
                sections_out.append(
                    {
                        "key": f"se_{comp_idx}",
                        "title": sec_title,
                        "tier": sec_tier,
                        "rank_range": [running_offset + 1, running_offset + max(2, len(comp_teams))],
                        "rounds": wired_se,
                        "third_place_match": third_dict_se,
                        "placement_matches": [],
                        "champion": champ_se,
                    }
                )
                for rd in wired_se:
                    rounds_out.append(
                        {
                            "key": f"se_{comp_idx}_{rd['label']}",
                            "label": rd["label"],
                            "tier": sec_tier,
                            "matches": rd["matches"],
                        }
                    )
            if third_dict_se is not None:
                rounds_out.append(
                    {
                        "key": f"se_{comp_idx}_3rd",
                        "label": third_dict_se.get("placement_label", "Petite Finale (3e – 4e)"),
                        "tier": "main" if running_offset == 0 else "classification",
                        "matches": [third_dict_se],
                    }
                )
            running_offset += max(2, len(comp_teams))

    return rounds_out, sections_out, ranks


def reconstruct_knockout_phase(
    knockout_matches: list[MatchModel],
    *,
    rank_offset: int = 0,
    brassage_ranks: dict[tuple[str, Any], int] | None = None,
    name_to_club_id: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[tuple[str, Any], int]]:
    """Backward-compatible wrapper returning ``(bracket_rounds, ko_ranks)``."""
    rounds_out, _sections_out, ranks = build_structured_bracket(
        knockout_matches,
        rank_offset=rank_offset,
        brassage_ranks=brassage_ranks,
        name_to_club_id=name_to_club_id,
    )
    return rounds_out, ranks


def load_series_pools_and_matches(
    session: Session,
    *,
    season_id: int,
    organizer_id: int,
    organizer_code: str,
    series_title: str,
) -> tuple[list[PoolModel], list[MatchModel]]:
    """Fetch all pools and matches (with teams, clubs, sets) belonging to one CDF Jeunes tournament series."""
    prefixes = acjeunes_prefixes_for_series_title(series_title) if organizer_code == "ACJEUNES" else ()
    stmt = (
        select(PoolModel)
        .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
        .where(
            PoolModel.season_id == season_id,
            PoolModel.organizer_id == organizer_id,
        )
        .options(selectinload(PoolModel.competition))
    )
    if prefixes:
        stmt = stmt.where(or_(*[PoolModel.code.like(f"{pref}%") for pref in prefixes]))
    else:
        stmt = stmt.where(CompetitionModel.name.ilike(f"%{series_title}%"))

    pools = list(session.scalars(stmt.order_by(PoolModel.code)).all())
    pool_ids = [p.id for p in pools]
    if not pool_ids:
        return [], []

    matches: list[MatchModel] = []
    for idx in range(0, len(pool_ids), 450):
        chunk_pids = pool_ids[idx : idx + 450]
        matches.extend(
            session.scalars(
                select(MatchModel)
                .where(MatchModel.pool_id.in_(chunk_pids))
                .options(
                    selectinload(MatchModel.home_team).selectinload(TeamSeasonModel.club),
                    selectinload(MatchModel.away_team).selectinload(TeamSeasonModel.club),
                    selectinload(MatchModel.sets),
                )
                .order_by(MatchModel.journee, MatchModel.scheduled_date, MatchModel.code, MatchModel.id)
            ).all()
        )
    return pools, matches


def build_cdf_tournament_view(
    session: Session,
    *,
    season_id: int,
    season_code: str,
    organizer_id: int,
    organizer_code: str,
    series_title: str,
) -> dict[str, Any] | None:
    """Build complete structured tournament view for a CDF Jeunes / Challenge / Volleyades series."""
    pools, matches = load_series_pools_and_matches(
        session,
        season_id=season_id,
        organizer_id=organizer_id,
        organizer_code=organizer_code,
        series_title=series_title,
    )
    if not matches:
        return None

    pool_by_id = {p.id: p for p in pools}
    sea_obj = session.scalar(select(SeasonModel).where(SeasonModel.id == season_id))
    is_season_finished = bool(sea_obj and sea_obj.end_date and sea_obj.end_date < date.today())
    is_direct_tournament = any(p.code[:2].upper() in _DIRECT_TOURNAMENT_PREFIXES for p in pools if len(p.code) >= 2)

    # Map normalized team name -> club_id so occasional missing club_id on final-phase CSV rows still merges cleanly
    name_to_club_id: dict[str, int] = {}
    for m in matches:
        for ts in (m.home_team, m.away_team):
            if ts is not None and ts.club_id is not None and _is_usable_club(ts.club):
                name_to_club_id.setdefault(ts.normalized_name, int(ts.club_id))

    # Identify all unique teams/clubs and the tours they participated in
    team_meta: dict[tuple[str, Any], dict[str, Any]] = {}
    team_tours_seen: dict[tuple[str, Any], set[int]] = defaultdict(set)
    team_agg: dict[tuple[str, Any], dict[str, Any]] = defaultdict(
        lambda: {
            "matches_played": 0,
            "wins": 0,
            "losses": 0,
            "sets_won": 0,
            "sets_lost": 0,
            "points_for": 0,
            "points_against": 0,
            "tour_results": [],
        }
    )

    def _register_team(ts: TeamSeasonModel | None, tour_num: int) -> tuple[str, Any] | None:
        key = _team_canonical_key(ts, name_to_club_id)
        if key is None or ts is None:
            return None
        team_tours_seen[key].add(tour_num)
        if key not in team_meta:
            club = ts.club
            team_meta[key] = {
                "key": key,
                "key_str": f"{key[0]}:{key[1]}",
                "team_season_id": ts.id,
                "team_name": ts.name,
                "club_id": club.id if club else (key[1] if key[0] == "club" else None),
                "club_name": club.name if club else None,
                "club_logo_url": club_public_logo_url(club) if club else None,
                "club_colors": parse_club_colors(club.colors) if club else [],
            }
        elif team_meta[key]["club_logo_url"] is None and ts.club is not None:
            team_meta[key]["club_logo_url"] = club_public_logo_url(ts.club)
            team_meta[key]["club_colors"] = parse_club_colors(ts.club.colors)
            team_meta[key]["club_name"] = ts.club.name
        return key

    for m in matches:
        t_num = int(m.journee or 1)
        _register_team(m.home_team, t_num)
        _register_team(m.away_team, t_num)

    # Partition matches into preliminary tours vs phase finale
    prelim_by_tour_pool: dict[int, dict[int, list[MatchModel]]] = defaultdict(lambda: defaultdict(list))
    pf_matches_by_pool: dict[int, list[MatchModel]] = defaultdict(list)

    if is_direct_tournament:
        for m in matches:
            pf_matches_by_pool[m.pool_id].append(m)
    else:
        for m in matches:
            j = int(m.journee or 1)
            if j == 99:
                pf_matches_by_pool[m.pool_id].append(m)
            else:
                prelim_by_tour_pool[j][m.pool_id].append(m)

    sorted_prelim_tours = sorted(prelim_by_tour_pool)
    prelim_tours_out: list[dict[str, Any]] = []

    for idx_t, t_num in enumerate(sorted_prelim_tours):
        later_tours = set(sorted_prelim_tours[idx_t + 1 :])
        if pf_matches_by_pool:
            later_tours.add(99)
        qualified_set = {
            k for k, seen in team_tours_seen.items() if bool(seen & later_tours)
        }
        tour_pools_list: list[dict[str, Any]] = []
        dates_in_tour: list[str] = []
        tour_matches_cnt = 0
        tour_matches_played = 0
        for pid, p_matches in prelim_by_tour_pool[t_num].items():
            pool = pool_by_id[pid]
            standings = compute_mini_pool_standings(
                p_matches, qualified_keys=qualified_set, name_to_club_id=name_to_club_id
            )
            tour_matches_cnt += len(p_matches)
            tour_matches_played += sum(
                1
                for m in p_matches
                if m.status
                in (MatchStatus.PLAYED, MatchStatus.FORFEIT, MatchStatus.PENALTY, MatchStatus.DOUBLE_FORFEIT)
            )
            pool_dates: list[str] = []
            for m in p_matches:
                if m.scheduled_date:
                    d_iso = m.scheduled_date.isoformat()
                    dates_in_tour.append(d_iso)
                    pool_dates.append(d_iso)
            for s_row in standings:
                t_key = s_row["key"]
                agg = team_agg[t_key]
                agg["matches_played"] += s_row["matches_played"]
                agg["wins"] += s_row["wins"]
                agg["losses"] += s_row["losses"]
                agg["sets_won"] += s_row["sets_won"]
                agg["sets_lost"] += s_row["sets_lost"]
                agg["points_for"] += s_row["points_for"]
                agg["points_against"] += s_row["points_against"]
                agg["tour_results"].append(
                    {
                        "tour": t_num,
                        "label": f"Tour {t_num}",
                        "date": min(pool_dates) if pool_dates else None,
                        "pool_id": pool.id,
                        "pool_code": pool.code,
                        "pool_label": _mini_pool_label(pool.code, pool.name),
                        "rank": s_row["rank"],
                        "teams_count": len(standings),
                        "matches_played": s_row["matches_played"],
                        "wins": s_row["wins"],
                        "losses": s_row["losses"],
                        "qualified": s_row["qualified"],
                    }
                )
            tour_pools_list.append(
                {
                    "pool_id": pool.id,
                    "pool_code": pool.code,
                    "label": _mini_pool_label(pool.code, pool.name),
                    "date": min(pool_dates) if pool_dates else None,
                    "standings": [
                        {k: v for k, v in sr.items() if k != "key"} for sr in standings
                    ],
                    "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                }
            )
        tour_pools_list.sort(key=lambda item: _natural_pool_sort_key(item["pool_code"], item["label"]))
        prelim_tours_out.append(
            {
                "tour": t_num,
                "label": f"Tour {t_num}",
                "date": min(dates_in_tour) if dates_in_tour else None,
                "pools_count": len(tour_pools_list),
                "teams_count": sum(len(tp["standings"]) for tp in tour_pools_list),
                "matches_count": tour_matches_cnt,
                "matches_total": tour_matches_cnt,
                "matches_played": tour_matches_played,
                "pools": tour_pools_list,
            }
        )

    # Phase Finale reconstruction
    phase_finale_out: dict[str, Any] | None = None
    final_ranks: dict[tuple[str, Any], int] = {}

    if pf_matches_by_pool:
        brassage_pools: list[dict[str, Any]] = []
        intermediate_pools: list[dict[str, Any]] = []
        placement_pools: list[dict[str, Any]] = []
        knockout_pools: list[tuple[PoolModel, list[MatchModel]]] = []
        brassage_ranks_map: dict[tuple[str, Any], int] = {}
        intermediate_ranks_map: dict[tuple[str, Any], int] = {}
        pf_dates: list[str] = []

        for pid, p_matches in pf_matches_by_pool.items():
            pool = pool_by_id[pid]
            for m in p_matches:
                if m.scheduled_date:
                    pf_dates.append(m.scheduled_date.isoformat())
            code_up = pool.code.upper()
            tail = code_up[2:] if len(code_up) >= 3 else code_up
            name_up = pool.name.upper()

            if is_direct_tournament:
                if "PHASE FINALE" in name_up or "PHASES FINALES" in name_up or tail in {"P", "O"}:
                    knockout_pools.append((pool, p_matches))
                elif tail in {"A", "B", "C", "D", "E", "F", "G", "H"}:
                    st = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
                    for sr in st:
                        brassage_ranks_map[sr["key"]] = sr["rank"]
                    brassage_pools.append(
                        {
                            "pool_id": pool.id,
                            "pool_code": pool.code,
                            "label": _mini_pool_label(pool.code, pool.name, is_phase_finale=True),
                            "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                            "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                        }
                    )
                elif "17" in name_up or tail in {"M", "N"} or (tail in {"I", "J"} and len(p_matches) == 6):
                    st = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
                    placement_pools.append(
                        {
                            "pool_id": pool.id,
                            "pool_code": pool.code,
                            "label": _mini_pool_label(pool.code, pool.name),
                            "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                            "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                        }
                    )
                else:
                    st = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
                    for sr in st:
                        intermediate_ranks_map[sr["key"]] = sr["rank"]
                    intermediate_pools.append(
                        {
                            "pool_id": pool.id,
                            "pool_code": pool.code,
                            "label": _mini_pool_label(pool.code, pool.name),
                            "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                            "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                        }
                    )
            else:
                # 12-team (A..D brassage, E 9-12, F 1-8) or Challenge 8-team (A..B brassage, C+D knockout)
                is_challenge = code_up.startswith(("RF", "RM", "NF", "NM"))
                if is_challenge:
                    if tail in {"A", "B"}:
                        st = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
                        for sr in st:
                            brassage_ranks_map[sr["key"]] = sr["rank"]
                        brassage_pools.append(
                            {
                                "pool_id": pool.id,
                                "pool_code": pool.code,
                                "label": _mini_pool_label(pool.code, pool.name, is_phase_finale=True),
                                "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                                "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                            }
                        )
                    else:
                        knockout_pools.append((pool, p_matches))
                else:
                    if tail in {"A", "B", "C", "D"}:
                        st = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
                        for sr in st:
                            brassage_ranks_map[sr["key"]] = sr["rank"]
                        brassage_pools.append(
                            {
                                "pool_id": pool.id,
                                "pool_code": pool.code,
                                "label": _mini_pool_label(pool.code, pool.name, is_phase_finale=True),
                                "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                                "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                            }
                        )
                    elif tail == "E":
                        st = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
                        for sr in st:
                            final_ranks[sr["key"]] = 8 + sr["rank"]
                        placement_pools.append(
                            {
                                "pool_id": pool.id,
                                "pool_code": pool.code,
                                "label": "Poule E · Classement Places 9–12",
                                "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                                "matches": [_serialize_match_compact(m, name_to_club_id) for m in p_matches],
                            }
                        )
                    else:
                        knockout_pools.append((pool, p_matches))

            # Accumulate PF matches into team_agg
            st_pf = compute_mini_pool_standings(p_matches, name_to_club_id=name_to_club_id)
            for s_row in st_pf:
                agg = team_agg[s_row["key"]]
                agg["matches_played"] += s_row["matches_played"]
                agg["wins"] += s_row["wins"]
                agg["losses"] += s_row["losses"]
                agg["sets_won"] += s_row["sets_won"]
                agg["sets_lost"] += s_row["sets_lost"]
                agg["points_for"] += s_row["points_for"]
                agg["points_against"] += s_row["points_against"]

        brassage_pools.sort(key=lambda item: _natural_pool_sort_key(item["pool_code"], item["label"]))
        intermediate_pools.sort(key=lambda item: _natural_pool_sort_key(item["pool_code"], item["label"]))
        placement_pools.sort(key=lambda item: _natural_pool_sort_key(item["pool_code"], item["label"]))

        combined_ko_matches = [m for _p, ms in knockout_pools for m in ms]
        bracket_rounds, bracket_sections, ko_ranks = build_structured_bracket(
            combined_ko_matches,
            brassage_ranks=brassage_ranks_map,
            intermediate_ranks=intermediate_ranks_map or None,
            name_to_club_id=name_to_club_id,
        )
        for tk, rk in ko_ranks.items():
            final_ranks[tk] = rk

        pf_teams_set = {
            k for m in [m for ms in pf_matches_by_pool.values() for m in ms]
            for k in (
                _team_canonical_key(m.home_team, name_to_club_id),
                _team_canonical_key(m.away_team, name_to_club_id),
            )
            if k is not None
        }

        final_ranking_rows: list[dict[str, Any]] = []
        for tk, rk in sorted(final_ranks.items(), key=lambda kv: (kv[1], team_meta[kv[0]]["team_name"])):
            meta = team_meta[tk]
            agg = team_agg[tk]
            final_ranking_rows.append(
                {
                    "rank": rk,
                    "label": _placement_label_fr(rk),
                    "team_season_id": meta["team_season_id"],
                    "team_name": meta["team_name"],
                    "club_id": meta["club_id"],
                    "club_name": meta["club_name"],
                    "club_logo_url": meta["club_logo_url"],
                    "club_colors": meta["club_colors"],
                    "matches_played": agg["matches_played"],
                    "wins": agg["wins"],
                    "losses": agg["losses"],
                    "sets_won": agg["sets_won"],
                    "sets_lost": agg["sets_lost"],
                }
            )

        main_rounds = [r for r in bracket_rounds if r["tier"] == "main"]
        class_rounds = [r for r in bracket_rounds if r["tier"] != "main"]
        phase_finale_out = {
            "date_start": min(pf_dates) if pf_dates else None,
            "date_end": max(pf_dates) if pf_dates else None,
            "teams_count": len(pf_teams_set),
            "brassage_pools": brassage_pools,
            "intermediate_pools": intermediate_pools,
            "placement_pools": placement_pools,
            "main_rounds": main_rounds,
            "classification_rounds": class_rounds,
            "bracket_rounds": bracket_rounds,
            "bracket_sections": bracket_sections,
            "final_ranking": final_ranking_rows,
        }

    # Build consolidated club/team campaign table (1 row per club/team!)
    club_campaigns: list[dict[str, Any]] = []
    for tk, meta in team_meta.items():
        agg = team_agg[tk]
        rk = final_ranks.get(tk)
        tours_list = sorted(team_tours_seen.get(tk, set()))
        max_tour = max(tours_list) if tours_list else 1
        reached_pf = (99 in tours_list) or (is_direct_tournament and tk in final_ranks)
        if rk is not None:
            res_label = _placement_label_fr(rk)
        elif reached_pf:
            res_label = "Phase finale"
        else:
            last_tr = agg["tour_results"][-1] if agg["tour_results"] else None
            if last_tr:
                if last_tr.get("matches_played", 0) == 0 and not is_season_finished:
                    res_label = f"En cours — Tour {last_tr['tour']}"
                elif last_tr.get("matches_played", 0) == 0:
                    res_label = f"Tour {last_tr['tour']}"
                else:
                    res_label = f"Tour {last_tr['tour']} ({last_tr['rank']}e/{last_tr['teams_count']})"
            else:
                res_label = f"Tour {max_tour}"
        club_campaigns.append(
            {
                "key_str": meta["key_str"],
                "team_season_id": meta["team_season_id"],
                "team_name": meta["team_name"],
                "club_id": meta["club_id"],
                "club_name": meta["club_name"],
                "club_logo_url": meta["club_logo_url"],
                "club_colors": meta["club_colors"],
                "final_rank": rk,
                "result_label": res_label,
                "reached_phase_finale": reached_pf,
                "furthest_tour": 99 if reached_pf else max_tour,
                "tours_played": len(agg["tour_results"]) + (1 if reached_pf and not is_direct_tournament else 0),
                "matches_played": agg["matches_played"],
                "wins": agg["wins"],
                "losses": agg["losses"],
                "win_pct": safe_pct(agg["wins"], agg["wins"] + agg["losses"]),
                "sets_won": agg["sets_won"],
                "sets_lost": agg["sets_lost"],
                "points_for": agg["points_for"],
                "points_against": agg["points_against"],
                "tour_results": agg["tour_results"],
            }
        )

    club_campaigns.sort(
        key=lambda c: (
            c["final_rank"] is None,
            c["final_rank"] if c["final_rank"] is not None else 999,
            -c["furthest_tour"],
            -c["wins"],
            -(c["sets_won"] - c["sets_lost"]),
            c["team_name"],
        )
    )

    return {
        "series_title": series_title,
        "season": season_code,
        "is_direct_tournament": is_direct_tournament,
        "teams_count": len(club_campaigns),
        "preliminary_tours": prelim_tours_out,
        "phase_finale": phase_finale_out,
        "club_campaigns": club_campaigns,
        "has_phase_finale": phase_finale_out is not None,
    }


def compute_club_cdf_campaign_summaries(
    session: Session,
    *,
    club_id: int,
    team_seasons: list[tuple[TeamSeasonModel, SeasonModel, PoolModel, CompetitionModel]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Consolidate CDF Jeunes participations for a club, returning one rich summary per ``(season, series_key)``."""
    grouped: dict[tuple[str, str], list[tuple[TeamSeasonModel, SeasonModel, PoolModel, CompetitionModel]]] = defaultdict(list)
    for ts, sea, pool, comp in team_seasons:
        org_code = pool.organizer.code_ffvb if pool.organizer else ""
        skey, stitle = extract_competition_series(
            comp.name,
            org_code,
            sea.code,
            divisions=[pool.division.value],
            pool_codes=[pool.code],
        )
        if skey and stitle:
            grouped[(sea.code, skey)].append((ts, sea, pool, comp))

    out: dict[tuple[str, str], dict[str, Any]] = {}
    for (scode, skey), items in grouped.items():
        _first_ts, first_sea, first_pool, first_comp = items[0]
        org_code = first_pool.organizer.code_ffvb if first_pool.organizer else "ACJEUNES"
        _, stitle = extract_competition_series(
            first_comp.name,
            org_code,
            scode,
            divisions=[first_pool.division.value],
            pool_codes=[first_pool.code],
        )
        tourney = build_cdf_tournament_view(
            session,
            season_id=first_sea.id,
            season_code=scode,
            organizer_id=first_pool.organizer_id,
            organizer_code=org_code,
            series_title=stitle or first_comp.name,
        )
        club_key_str = f"club:{club_id}"
        matched = None
        if tourney:
            for cc in tourney["club_campaigns"]:
                if cc["key_str"] == club_key_str:
                    matched = cc
                    break
        if matched:
            out[(scode, skey)] = {
                "series_key": skey,
                "series_title": stitle or first_comp.name,
                "competition_id": first_comp.id,
                "pool_id": items[-1][2].id,
                "team_season_id": matched["team_season_id"],
                **matched,
            }
    return out


def build_multi_tour_pool_breakdown(
    pool: PoolModel,
    matches: list[MatchModel],
) -> dict[str, Any] | None:
    """Split a single CDF Jeunes pool with reused pool code across tours into isolated tour tables/rounds."""
    if not matches:
        return None
    journees = sorted({int(m.journee or 0) for m in matches if m.journee is not None})
    name_up = (pool.name or "").upper()
    code_up = (pool.code or "").upper()
    is_direct_ko = (
        "PHASE FINALE" in name_up
        or "PHASES FINALES" in name_up
        or (len(code_up) >= 3 and code_up[2] in {"F", "P", "O", "C", "D"} and code_up[:2] in {"BF", "BM", "CF", "CM", "MF", "MM", "JF", "JM", "PF", "PM", "RF", "RM", "VF", "VM", "YF", "YM"})
    )
    if len(journees) <= 1 and not is_direct_ko:
        return None

    name_to_club_id: dict[str, int] = {}
    for m in matches:
        for ts in (m.home_team, m.away_team):
            if ts is not None and ts.club_id is not None:
                name_to_club_id.setdefault(ts.normalized_name, int(ts.club_id))

    if is_direct_ko and (99 in journees or len(journees) >= 2):
        ko_matches = [m for m in matches if m.journee == 99] if 99 in journees else matches
        rounds_out, sections_out, _ = build_structured_bracket(ko_matches, name_to_club_id=name_to_club_id)
        prelim_tours: list[dict[str, Any]] = []
        if 99 in journees:
            by_j: dict[int, list[MatchModel]] = defaultdict(list)
            for m in matches:
                if (m.journee or 0) != 99:
                    by_j[int(m.journee or 1)].append(m)
            for j_num in sorted(by_j):
                ms = by_j[j_num]
                st = compute_mini_pool_standings(ms, name_to_club_id=name_to_club_id)
                prelim_tours.append(
                    {
                        "journee": j_num,
                        "label": f"Tour {j_num} — {_mini_pool_label(pool.code, pool.name)}",
                        "date": min((m.scheduled_date.isoformat() for m in ms if m.scheduled_date), default=None),
                        "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                        "matches": [_serialize_match_compact(m, name_to_club_id) for m in ms],
                    }
                )
        return {
            "is_multi_tour_pool": True,
            "is_knockout_pool": True,
            "tours": prelim_tours,
            "knockout_rounds": rounds_out,
            "knockout_sections": sections_out,
        }

    by_j_all: dict[int, list[MatchModel]] = defaultdict(list)
    for m in matches:
        by_j_all[int(m.journee or 1)].append(m)
    tours_out: list[dict[str, Any]] = []
    for j_num in sorted(by_j_all):
        ms = by_j_all[j_num]
        st = compute_mini_pool_standings(ms, name_to_club_id=name_to_club_id)
        lbl = f"Phase Finale — {_mini_pool_label(pool.code, pool.name)}" if j_num == 99 else f"Tour {j_num} — {_mini_pool_label(pool.code, pool.name)}"
        tours_out.append(
            {
                "journee": j_num,
                "label": lbl,
                "date": min((m.scheduled_date.isoformat() for m in ms if m.scheduled_date), default=None),
                "standings": [{k: v for k, v in sr.items() if k != "key"} for sr in st],
                "matches": [_serialize_match_compact(m, name_to_club_id) for m in ms],
            }
        )
    return {
        "is_multi_tour_pool": True,
        "is_knockout_pool": False,
        "tours": tours_out,
        "knockout_rounds": [],
        "knockout_sections": [],
    }


def resolve_team_cdf_campaign(
    session: Session,
    ts: TeamSeasonModel,
) -> dict[str, Any] | None:
    """Resolve the full multi-tour CDF Jeunes campaign for a single ``TeamSeasonModel``."""
    org_code = ts.pool.organizer.code_ffvb if ts.pool and ts.pool.organizer else ""
    skey, stitle = extract_competition_series(
        ts.competition.name if ts.competition else ts.pool.name,
        org_code,
        ts.season.code,
        divisions=[ts.pool.division.value],
        pool_codes=[ts.pool.code],
    )
    if not skey or not stitle:
        return None
    tourney = build_cdf_tournament_view(
        session,
        season_id=ts.season_id,
        season_code=ts.season.code,
        organizer_id=ts.pool.organizer_id,
        organizer_code=org_code,
        series_title=stitle,
    )
    if not tourney:
        return None

    target_key = (
        f"club:{ts.club_id}"
        if (ts.club_id is not None and (ts.club is None or _is_usable_club(ts.club)))
        else f"name:{ts.normalized_name}"
    )
    matched = None
    for cc in tourney["club_campaigns"]:
        if cc["key_str"] == target_key or cc["team_season_id"] == ts.id:
            matched = cc
            break
    if not matched:
        return None

    # Collect all matches involving this club/team across all tours of the tournament
    all_pools, all_matches = load_series_pools_and_matches(
        session,
        season_id=ts.season_id,
        organizer_id=ts.pool.organizer_id,
        organizer_code=org_code,
        series_title=stitle,
    )
    pool_map = {p.id: p for p in all_pools}
    name_to_club_id: dict[str, int] = {}
    for m in all_matches:
        for t_row in (m.home_team, m.away_team):
            if t_row is not None and t_row.club_id is not None and _is_usable_club(t_row.club):
                name_to_club_id.setdefault(t_row.normalized_name, int(t_row.club_id))

    campaign_ts_ids: set[int] = set()
    campaign_matches: list[dict[str, Any]] = []
    for m in all_matches:
        hk = _team_canonical_key(m.home_team, name_to_club_id)
        ak = _team_canonical_key(m.away_team, name_to_club_id)
        hk_str = f"{hk[0]}:{hk[1]}" if hk else None
        ak_str = f"{ak[0]}:{ak[1]}" if ak else None
        if hk_str != matched["key_str"] and ak_str != matched["key_str"]:
            continue
        is_home = hk_str == matched["key_str"]
        my_ts_id = m.home_team_id if is_home else m.away_team_id
        if my_ts_id is not None:
            campaign_ts_ids.add(my_ts_id)
        opp_team = m.away_team if is_home else m.home_team
        opp_club = opp_team.club if opp_team else None
        won = (m.winner_team_id == my_ts_id) if (m.winner_team_id is not None and my_ts_id is not None) else None
        p_obj = pool_map.get(m.pool_id)
        campaign_matches.append(
            {
                "id": m.id,
                "code": m.code,
                "journee": m.journee,
                "tour_label": "Phase Finale" if m.journee == 99 else (f"Tour {m.journee}" if m.journee else "Phase"),
                "pool_id": m.pool_id,
                "pool_code": p_obj.code if p_obj else "",
                "date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                "status": m.status.value,
                "is_home": is_home,
                "opponent_id": opp_team.id if opp_team else None,
                "opponent_name": opp_team.name if opp_team else "Adversaire",
                "opponent_club_id": opp_club.id if opp_club else None,
                "opponent_logo_url": club_public_logo_url(opp_club) if opp_club else None,
                "opponent_colors": parse_club_colors(opp_club.colors) if opp_club else [],
                "home_sets": m.home_sets,
                "away_sets": m.away_sets,
                "won": won,
                "set_scores": [f"{s.home_score}-{s.away_score}" for s in sorted(m.sets, key=lambda s: s.number)],
                "has_fdme": m.has_fdme,
                "duration_minutes": m.duration_minutes,
            }
        )

    # Enrich each preliminary tour_result with the mini-pool standings & matches
    tour_pool_index: dict[tuple[int, int], dict[str, Any]] = {}
    for t_obj in tourney.get("preliminary_tours", []):
        t_n = int(t_obj["tour"])
        for tp in t_obj.get("pools", []):
            tour_pool_index[(t_n, int(tp["pool_id"]))] = tp

    team_key_str = matched["key_str"]
    enriched_tour_results: list[dict[str, Any]] = []
    for tr in matched.get("tour_results", []):
        tp = tour_pool_index.get((int(tr["tour"]), int(tr["pool_id"])))
        tr_copy = dict(tr)
        if tp:
            tr_copy["date"] = tp.get("date") or tr_copy.get("date")
            tr_copy["standings"] = [
                {**sr, "is_highlighted": sr.get("key_str") == team_key_str}
                for sr in tp.get("standings", [])
            ]
            tr_copy["matches"] = [
                {
                    **pm,
                    "involves_team": pm.get("home_key") == team_key_str or pm.get("away_key") == team_key_str,
                }
                for pm in tp.get("matches", [])
            ]
        else:
            tr_copy["standings"] = []
            tr_copy["matches"] = []
        enriched_tour_results.append(tr_copy)

    # Extract Phase Finale journey (brassage mini-pool, intermediate/placement pool, and KO rounds)
    phase_finale_journey: dict[str, Any] | None = None
    pf = tourney.get("phase_finale")
    if pf and matched.get("reached_phase_finale"):
        def _find_team_mini_pool(pool_list: list[dict[str, Any]]) -> dict[str, Any] | None:
            for mp in pool_list:
                if any(sr.get("key_str") == team_key_str for sr in mp.get("standings", [])):
                    return {
                        "pool_id": mp.get("pool_id"),
                        "pool_code": mp.get("pool_code"),
                        "label": mp.get("label"),
                        "standings": [
                            {**sr, "is_highlighted": sr.get("key_str") == team_key_str}
                            for sr in mp.get("standings", [])
                        ],
                        "matches": [
                            {
                                **pm,
                                "involves_team": (
                                    pm.get("home_key") == team_key_str or pm.get("away_key") == team_key_str
                                ),
                            }
                            for pm in mp.get("matches", [])
                        ],
                    }
            return None

        ko_team_matches: list[dict[str, Any]] = []
        for rd in pf.get("bracket_rounds", []):
            for km in rd.get("matches", []):
                if km.get("home_key") == team_key_str or km.get("away_key") == team_key_str:
                    is_home = km.get("home_key") == team_key_str
                    won_k = (
                        km.get("winner_key") == team_key_str
                        if km.get("winner_key") is not None
                        else None
                    )
                    ko_team_matches.append(
                        {
                            **km,
                            "round_label": rd.get("label"),
                            "tier": rd.get("tier"),
                            "is_home": is_home,
                            "won": won_k,
                        }
                    )

        phase_finale_journey = {
            "date_start": pf.get("date_start"),
            "date_end": pf.get("date_end"),
            "final_rank": matched.get("final_rank"),
            "result_label": matched.get("result_label"),
            "brassage_pool": _find_team_mini_pool(pf.get("brassage_pools", [])),
            "intermediate_pool": _find_team_mini_pool(pf.get("intermediate_pools", [])),
            "placement_pool": _find_team_mini_pool(pf.get("placement_pools", [])),
            "knockout_matches": ko_team_matches,
        }

    return {
        "series_title": stitle,
        "series_key": skey,
        "campaign_ts_ids": sorted(campaign_ts_ids),
        **matched,
        "tour_results": enriched_tour_results,
        "phase_finale_journey": phase_finale_journey,
        "matches": campaign_matches,
    }
