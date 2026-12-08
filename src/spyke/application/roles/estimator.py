"""Iterative factor-graph / belief-propagation player role estimator."""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from spyke.application.cleaning.normalizers import normalize_key
from spyke.application.roles.signals import ROLE_SIGNAL_REGISTRY, get_signal_spec
from spyke.domain.enums import MatchStatus, PlayFormat, RolePlayer, Side
from spyke.domain.rules.service_timeline import SetTeamInput, reconstruct_set_timeline
from spyke.infrastructure.database.models.models import (
    DatabaseFacetStateModel,
    MatchModel,
    MatchPlayerModel,
    MatchProDataModel,
    MatchSetModel,
    MatchSetSubstitutionModel,
    MatchSetTeamModel,
    PersonModel,
    PlayerMatchRoleModel,
    PlayerRoleEstimateModel,
    PoolModel,
)
from spyke.infrastructure.database.session import chunked

ROLE_ESTIMATION_VERSION = "2026.2"
ProgressCallback = Callable[[str, int, int, str], None]

# Core 4 non-libero tactical roles ordered 0..3
CORE_ROLES: tuple[RolePlayer, ...] = (
    RolePlayer.PASSEUR,
    RolePlayer.POINTU,
    RolePlayer.RECEPTIONNEUR_ATTAQUANT,
    RolePlayer.CENTRAL,
)
ROLE_TO_IDX: dict[RolePlayer, int] = {role: idx for idx, role in enumerate(CORE_ROLES)}

# Base stationary distribution over a 6-player 5-1 lineup: 1 S, 1 OPP, 2 OH, 2 MB
PI_0 = np.array([1.0 / 6.0, 1.0 / 6.0, 1.0 / 3.0, 1.0 / 3.0], dtype=np.float64)
LOG_PI_0 = np.log(PI_0)

# 12 cyclic 6-position lineup templates:
#   0..5 : S -> OH -> MB -> OPP -> OH -> MB  (canonical order, prior 0.65)
#   6..11: S -> MB -> OH -> OPP -> MB -> OH  (alt order, prior 0.35)
_BASE_ORDER_A = [0, 2, 3, 1, 2, 3]
_BASE_ORDER_B = [0, 3, 2, 1, 3, 2]
TEMPLATES = np.array(
    [[base[(pos - shift) % 6] for pos in range(6)] for base in (_BASE_ORDER_A, _BASE_ORDER_B) for shift in range(6)],
    dtype=np.int64,
)  # shape (12, 6)

# Asymmetric log-ratio between Order A (0.65) and Order B (0.35)
_ORDER_LOG_BIAS = float(np.log(0.65 / 0.35))

# For each (pos 0..5, role 0..3), precompute which template indices 0..11 match
_TEMPLATE_MASK: list[list[NDArray[np.int64]]] = [
    [np.where(TEMPLATES[:, pos] == role)[0] for role in range(4)] for pos in range(6)
]


def _build_detailed_balance_kernel(off_diag_joints: dict[tuple[int, int], float]) -> NDArray[np.float64]:
    """Build a 4x4 likelihood kernel K[a, b] = J[a, b] / (pi0[a] * pi0[b]) preserving pi0."""
    joint = np.zeros((4, 4), dtype=np.float64)
    for (a, b), val in off_diag_joints.items():
        joint[a, b] = val
        joint[b, a] = val
    for a in range(4):
        diag_val = float(PI_0[a] - joint[a].sum())
        if diag_val <= 0.0:
            raise ValueError(f"Invalid detailed-balance joint matrix row {a}")
        joint[a, a] = diag_val
    return joint / np.outer(PI_0, PI_0)


# Cross-team career transition kernel: S & MB stay highly stable; OH <-> OPP fluid (~10-18%)
CAREER_KERNEL = _build_detailed_balance_kernel(
    {
        (0, 1): 0.004,  # S <-> OPP
        (0, 2): 0.004,  # S <-> OH
        (0, 3): 0.002,  # S <-> MB
        (1, 2): 0.025,  # OPP <-> OH (primary cross-role transition across teams)
        (1, 3): 0.006,  # OPP <-> MB
        (2, 3): 0.015,  # OH <-> MB
    }
)

# Within-team season stability kernel: role switches within the SAME team are genuinely rare
TEAM_SEASON_KERNEL = _build_detailed_balance_kernel(
    {
        (0, 1): 0.0012,
        (0, 2): 0.0012,
        (0, 3): 0.0005,
        (1, 2): 0.0055,
        (1, 3): 0.0012,
        (2, 3): 0.0030,
    }
)

# Single-substitution role-transfer kernel (same role most common, then OH <-> OPP)
SINGLE_SUB_KERNEL = _build_detailed_balance_kernel(
    {
        (0, 1): 0.012,
        (0, 2): 0.012,
        (0, 3): 0.006,
        (1, 2): 0.048,
        (1, 3): 0.014,
        (2, 3): 0.030,
    }
)

# Soft log-likelihood cues relative to PI_0 for double-substitution roles
_LOG_CUE_DOUBLE_SUB_S_CONF = np.log(np.array([0.90, 0.06, 0.03, 0.01], dtype=np.float64)) - LOG_PI_0
_LOG_CUE_DOUBLE_SUB_OPP_CONF = np.log(np.array([0.06, 0.90, 0.03, 0.01], dtype=np.float64)) - LOG_PI_0
_LOG_CUE_DOUBLE_SUB_SYMMETRIC = np.log(np.array([0.46, 0.46, 0.05, 0.03], dtype=np.float64)) - LOG_PI_0

# Serve-first / Receive-first +1 rotation shift cues (P1_srv -> P2_rcv = Setter, P4_srv -> P5_rcv = Opposite)
_LOG_CUE_SHIFT_S = np.log(np.array([0.54, 0.16, 0.15, 0.15], dtype=np.float64)) - LOG_PI_0
_LOG_CUE_SHIFT_OPP = np.log(np.array([0.16, 0.50, 0.17, 0.17], dtype=np.float64)) - LOG_PI_0

# Team-bounded soft prior on first_server starting position (stays below INDETERMINE alone on <3 matches)
_LOG_CUE_FS_SRV_P1_S = np.log(np.array([0.24, 0.14, 0.31, 0.31], dtype=np.float64)) - LOG_PI_0
_LOG_CUE_FS_SRV_P4_OPP = np.log(np.array([0.14, 0.24, 0.31, 0.31], dtype=np.float64)) - LOG_PI_0
_LOG_CUE_FS_RCV_P2_S = np.log(np.array([0.23, 0.15, 0.31, 0.31], dtype=np.float64)) - LOG_PI_0
_LOG_CUE_FS_RCV_P5_OPP = np.log(np.array([0.15, 0.23, 0.31, 0.31], dtype=np.float64)) - LOG_PI_0


def _signal_enabled(code: str) -> bool:
    spec = get_signal_spec(code)
    return bool(spec and spec.enabled)


def _signal_label(code: str) -> str:
    spec = get_signal_spec(code)
    return spec.label if spec else code


def _signal_weight(code: str, multiplier: float = 1.0) -> float:
    spec = get_signal_spec(code)
    base = spec.base_weight if spec else 1.0
    return round(base * multiplier, 3)


@dataclass(slots=True)
class RoleEstimationReport:
    """Summary returned by ``PlayerRoleEstimator`` estimation runs."""

    mode: str
    matches_processed: int
    match_roles_written: int
    players_estimated: int
    double_subs_detected: int
    single_sub_links: int
    iterations: int
    max_delta: float
    duration_s: float
    role_distribution: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    serve_receive_shifts_detected: int = 0
    stage_timings: dict[str, float] = field(default_factory=lambda: dict[str, float]())


@dataclass(slots=True)
class _RawSetTeam:
    team_season_id: int
    lineup: tuple[int | None, ...]
    formation: dict[str, Any] | None
    services: dict[str, Any] | None
    first_server: bool | None
    had_initial_x: bool
    final_service_position: int | None


@dataclass(slots=True)
class _RawSubRow:
    set_id: int
    team_season_id: int
    side: Side
    position: int | None
    player_in_id: int | None
    player_out_id: int | None
    team_score: int | None
    opponent_score: int | None
    is_closed: bool
    order_index: int


def _safe_logsumexp(arr: NDArray[np.float64], axis: int = -1) -> NDArray[np.float64]:
    max_v = np.max(arr, axis=axis, keepdims=True)
    res = max_v + np.log(np.sum(np.exp(arr - max_v), axis=axis, keepdims=True))
    return np.squeeze(res, axis=axis)


def _center_log_odds(arr: NDArray[np.float64]) -> NDArray[np.float64]:
    """Shift rows along last axis so ``log(PI_0 @ exp(row)) == 0`` (centered zero-mean log-likelihood ratio)."""
    norm = _safe_logsumexp(arr + LOG_PI_0, axis=-1)[..., None]
    out = arr - norm
    return np.clip(out, -12.0, 12.0)


def _apply_kernel_log(log_llr: NDArray[np.float64], kernel: NDArray[np.float64]) -> NDArray[np.float64]:
    """Push log-likelihood ratio(s) through detailed-balance kernel ``kernel`` (shape (..., 4))."""
    shifted = log_llr - np.max(log_llr, axis=-1, keepdims=True)
    weights = np.exp(shifted) * PI_0  # unnormalized posterior
    probs = weights / np.sum(weights, axis=-1, keepdims=True)
    out = np.log(np.maximum(probs @ kernel, 1e-12))
    return _center_log_odds(out)


def _llr_to_probs(log_llr: NDArray[np.float64]) -> NDArray[np.float64]:
    """Convert log-likelihood ratios relative to ``PI_0`` into normalized probabilities."""
    log_p = log_llr + LOG_PI_0
    log_p -= np.max(log_p, axis=-1, keepdims=True)
    exp_p = np.exp(log_p)
    return exp_p / np.sum(exp_p, axis=-1, keepdims=True)


def _court_zone(start_pos: int, server_rot: int) -> int:
    """Return court zone 1..6 occupied by starting position ``start_pos`` when ``server_rot`` serves."""
    return ((start_pos - server_rot) % 6) + 1


def _is_front_zone(zone: int) -> bool:
    return zone in (2, 3, 4)


def _favored_role_from_llr(vec: NDArray[np.float64]) -> tuple[str, float]:
    """Return ``(role_value, strength)`` for a 4-element LLR vector."""
    centered = vec - float(np.mean(vec))
    strength = float(np.linalg.norm(centered))
    if strength < 1e-4:
        return RolePlayer.INDETERMINE.value, 0.0
    probs = _llr_to_probs(vec)
    best_idx = int(np.argmax(probs))
    return CORE_ROLES[best_idx].value, strength


class PlayerRoleEstimator:
    """Estimates per-match and career volleyball tactical roles via factor-graph belief propagation."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def estimate_all(
        self,
        *,
        max_iterations: int = 10,
        damping: float = 0.72,
        on_progress: ProgressCallback | None = None,
    ) -> RoleEstimationReport:
        """Run a full global factor-graph pass over all played 6v6 matches in the database."""
        return self._run_estimation(
            target_match_ids=None,
            max_iterations=max_iterations,
            damping=damping,
            on_progress=on_progress,
        )

    def estimate_incremental(
        self,
        match_ids: Sequence[int],
        *,
        max_subgraph_matches: int = 12_000,
        max_iterations: int = 8,
        damping: float = 0.72,
        on_progress: ProgressCallback | None = None,
    ) -> RoleEstimationReport:
        """Integrate newly imported matches incrementally using a 1–2 hop bipartite neighborhood.

        Falls back automatically to a global estimation pass when the affected subgraph is large or
        existing role estimates are absent.
        """
        clean_ids = sorted({int(mid) for mid in match_ids})
        if not clean_ids:
            return RoleEstimationReport(
                mode="incremental_noop",
                matches_processed=0,
                match_roles_written=0,
                players_estimated=0,
                double_subs_detected=0,
                single_sub_links=0,
                iterations=0,
                max_delta=0.0,
                duration_s=0.0,
            )

        existing_estimates = self.session.scalar(select(func.count()).select_from(PlayerRoleEstimateModel)) or 0
        total_played = (
            self.session.scalar(
                select(func.count()).select_from(MatchModel).where(MatchModel.status == MatchStatus.PLAYED)
            )
            or 0
        )
        if (
            existing_estimates == 0
            or len(clean_ids) > max_subgraph_matches
            or (total_played > 0 and len(clean_ids) > total_played * 0.25)
        ):
            return self.estimate_all(max_iterations=max_iterations, damping=damping, on_progress=on_progress)

        seed_person_ids = set(
            self.session.scalars(
                select(MatchPlayerModel.person_id).where(MatchPlayerModel.match_id.in_(clean_ids)).distinct()
            ).all()
        )
        if not seed_person_ids:
            return self._run_estimation(
                target_match_ids=clean_ids,
                max_iterations=max_iterations,
                damping=damping,
                mode="incremental",
                on_progress=on_progress,
            )

        hop1_matches: set[int] = set(clean_ids)
        for batch in chunked(sorted(seed_person_ids), 800):
            hop1_matches.update(
                self.session.scalars(
                    select(MatchPlayerModel.match_id).where(MatchPlayerModel.person_id.in_(batch)).distinct()
                ).all()
            )
        if len(hop1_matches) > max_subgraph_matches:
            return self.estimate_all(max_iterations=max_iterations, damping=damping, on_progress=on_progress)

        subgraph_matches = sorted(hop1_matches)
        return self._run_estimation(
            target_match_ids=subgraph_matches,
            seed_match_ids=set(clean_ids),
            max_iterations=max_iterations,
            damping=damping,
            mode="incremental",
            on_progress=on_progress,
        )

    def _run_estimation(
        self,
        *,
        target_match_ids: Sequence[int] | None,
        seed_match_ids: set[int] | None = None,
        max_iterations: int = 10,
        damping: float = 0.72,
        mode: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RoleEstimationReport:
        t0 = time.perf_counter()
        stage_timings: dict[str, float] = {}
        run_mode = mode or ("global" if target_match_ids is None else "incremental")

        def _emit(phase: str, done: int, total: int, detail: str = "") -> None:
            if on_progress is not None:
                on_progress(phase, done, total, detail)

        # 1. Load eligible played matches (6v6 or unspecified senior/junior format)
        t_load = time.perf_counter()
        _emit("load_data", 0, 4, "matchs éligibles")
        match_query = (
            select(MatchModel.id, MatchModel.has_fdme)
            .outerjoin(PoolModel, PoolModel.id == MatchModel.pool_id)
            .where(
                MatchModel.status == MatchStatus.PLAYED,
                MatchModel.is_forfeit.is_(False),
                MatchModel.is_exempt.is_(False),
                (PoolModel.play_format.is_(None)) | (PoolModel.play_format == PlayFormat.SIX_VS_SIX),
            )
        )
        eligible_match_ids: list[int] = []
        if target_match_ids is None:
            eligible_match_ids = [int(mid) for mid, _ in self.session.execute(match_query).all()]
        else:
            for batch in chunked(list(target_match_ids), 800):
                eligible_match_ids.extend(
                    int(mid) for mid, _ in self.session.execute(match_query.where(MatchModel.id.in_(batch))).all()
                )

        if not eligible_match_ids:
            duration_s = round(time.perf_counter() - t0, 3)
            if run_mode == "global":
                self._update_roles_facet(duration_s=duration_s, items_total=0, items_covered=0, details={})
            return RoleEstimationReport(
                mode=run_mode,
                matches_processed=0,
                match_roles_written=0,
                players_estimated=0,
                double_subs_detected=0,
                single_sub_links=0,
                iterations=0,
                max_delta=0.0,
                duration_s=duration_s,
            )

        # 2. Load MatchPlayers for eligible matches
        _emit("load_data", 1, 4, f"{len(eligible_match_ids):,} matchs · joueurs")
        mp_rows: list[tuple[int, int, int, bool]] = []
        for batch in chunked(eligible_match_ids, 800):
            rows = self.session.execute(
                select(
                    MatchPlayerModel.match_id,
                    MatchPlayerModel.team_season_id,
                    MatchPlayerModel.person_id,
                    MatchPlayerModel.is_libero,
                ).where(MatchPlayerModel.match_id.in_(batch))
            ).all()
            for r in rows:
                mp_rows.append((int(r[0]), int(r[1]), int(r[2]), bool(r[3])))

        if not mp_rows:
            duration_s = round(time.perf_counter() - t0, 3)
            return RoleEstimationReport(
                mode=run_mode,
                matches_processed=len(eligible_match_ids),
                match_roles_written=0,
                players_estimated=0,
                double_subs_detected=0,
                single_sub_links=0,
                iterations=0,
                max_delta=0.0,
                duration_s=duration_s,
            )

        mp_key_to_idx: dict[tuple[int, int, int], int] = {}
        mp_match: list[int] = []
        mp_team: list[int] = []
        mp_person: list[int] = []
        mp_is_libero: list[bool] = []
        for mid, ts_id, pid, is_lib in mp_rows:
            key = (mid, ts_id, pid)
            if key not in mp_key_to_idx:
                mp_key_to_idx[key] = len(mp_match)
                mp_match.append(mid)
                mp_team.append(ts_id)
                mp_person.append(pid)
                mp_is_libero.append(is_lib)
            elif is_lib:
                mp_is_libero[mp_key_to_idx[key]] = True

        # 3. Load sets & starting lineups for eligible matches
        _emit("load_data", 2, 4, f"{len(mp_match):,} feuilles joueurs · sets")
        set_info: dict[int, tuple[int, int, int, int, Side | None, int | None, int | None, int | None]] = {}
        for batch in chunked(eligible_match_ids, 800):
            srows = self.session.execute(
                select(
                    MatchSetModel.id,
                    MatchSetModel.match_id,
                    MatchSetModel.number,
                    MatchSetModel.home_score,
                    MatchSetModel.away_score,
                    MatchSetModel.first_serving_side,
                    MatchSetModel.court_switch_home_score,
                    MatchSetModel.court_switch_away_score,
                    MatchSetModel.duration_minutes,
                ).where(MatchSetModel.match_id.in_(batch))
            ).all()
            for r in srows:
                set_info[int(r[0])] = (int(r[1]), int(r[2]), int(r[3]), int(r[4]), r[5], r[6], r[7], r[8])

        set_ids = list(set_info.keys())
        set_teams_raw: dict[int, dict[Side, _RawSetTeam]] = defaultdict(dict)
        for batch in chunked(set_ids, 800):
            trows = cast(
                list[Any],
                self.session.execute(
                    select(
                        MatchSetTeamModel.match_set_id,
                        MatchSetTeamModel.side,
                        MatchSetTeamModel.team_season_id,
                        MatchSetTeamModel.pos_1_player_id,
                        MatchSetTeamModel.pos_2_player_id,
                        MatchSetTeamModel.pos_3_player_id,
                        MatchSetTeamModel.pos_4_player_id,
                        MatchSetTeamModel.pos_5_player_id,
                        MatchSetTeamModel.pos_6_player_id,
                        MatchSetTeamModel.formation,
                        MatchSetTeamModel.services,
                        MatchSetTeamModel.first_server,
                        MatchSetTeamModel.had_initial_x,
                        MatchSetTeamModel.final_service_position,
                    ).where(MatchSetTeamModel.match_set_id.in_(batch))
                ).all(),
            )
            for r in trows:
                st_id = int(r[0])
                side: Side = r[1]
                lineup = (r[3], r[4], r[5], r[6], r[7], r[8])
                set_teams_raw[st_id][side] = _RawSetTeam(
                    team_season_id=int(r[2]),
                    lineup=lineup,
                    formation=r[9],
                    services=r[10],
                    first_server=bool(r[11]) if r[11] is not None else None,
                    had_initial_x=bool(r[12]) if r[12] is not None else False,
                    final_service_position=int(r[13]) if r[13] is not None else None,
                )

        # Load substitutions for sets
        _emit("load_data", 3, 4, f"{len(set_ids):,} sets · remplacements")
        subs_by_set_side: dict[tuple[int, Side], list[_RawSubRow]] = defaultdict(list)
        for batch in chunked(set_ids, 800):
            sub_rows = cast(
                list[Any],
                self.session.execute(
                    select(
                        MatchSetSubstitutionModel.match_set_id,
                        MatchSetSubstitutionModel.team_season_id,
                        MatchSetSubstitutionModel.side,
                        MatchSetSubstitutionModel.position,
                        MatchSetSubstitutionModel.player_in_id,
                        MatchSetSubstitutionModel.player_out_id,
                        MatchSetSubstitutionModel.team_score,
                        MatchSetSubstitutionModel.opponent_score,
                        MatchSetSubstitutionModel.is_closed,
                        MatchSetSubstitutionModel.order_index,
                    ).where(MatchSetSubstitutionModel.match_set_id.in_(batch))
                ).all(),
            )
            for r in sub_rows:
                sub = _RawSubRow(
                    set_id=int(r[0]),
                    team_season_id=int(r[1]),
                    side=cast(Side, r[2]),
                    position=int(r[3]) if r[3] is not None else None,
                    player_in_id=int(r[4]) if r[4] is not None else None,
                    player_out_id=int(r[5]) if r[5] is not None else None,
                    team_score=int(r[6]) if r[6] is not None else None,
                    opponent_score=int(r[7]) if r[7] is not None else None,
                    is_closed=bool(r[8]),
                    order_index=int(r[9]),
                )
                subs_by_set_side[(sub.set_id, sub.side)].append(sub)

        _emit("load_data", 4, 4, "données chargées")
        stage_timings["load_data"] = round(time.perf_counter() - t_load, 3)

        # 4. Build valid 6-position lineup factors & track starting / serve-first observations
        t_sig = time.perf_counter()
        factor_mp_indices: list[list[int]] = []
        factor_team_ids: list[int] = []
        factor_match_ids: list[int] = []
        mp_started_in_sets: Counter[int] = Counter()
        mp_subbed_in: set[int] = set()
        team_matches_seen: dict[int, set[int]] = defaultdict(set)

        # Group valid starting lineups by (match_id, team_season_id) for serve/receive shift analysis
        mt_fs_lineups: dict[tuple[int, int], dict[str, list[tuple[int, tuple[int, ...]]]]] = defaultdict(
            lambda: {"srv": [], "rcv": []}
        )
        team_fs_set_counts: Counter[int] = Counter()

        for st_id, sides_dict in set_teams_raw.items():
            mid, set_num, *_rest = set_info[st_id]
            for _side, team_raw in sides_dict.items():
                lineup = team_raw.lineup
                ts_id = team_raw.team_season_id
                if any(p is None for p in lineup):
                    continue
                pids = [int(p) for p in lineup if p is not None]
                if len(set(pids)) != 6:
                    continue
                mp_idxs: list[int] = []
                valid = True
                for pid in pids:
                    idx = mp_key_to_idx.get((mid, ts_id, pid))
                    if idx is None:
                        valid = False
                        break
                    mp_idxs.append(idx)
                if not valid:
                    continue
                factor_mp_indices.append(mp_idxs)
                factor_team_ids.append(ts_id)
                factor_match_ids.append(mid)
                team_matches_seen[ts_id].add(mid)
                for idx in mp_idxs:
                    mp_started_in_sets[idx] += 1

                if team_raw.first_server is True:
                    mt_fs_lineups[(mid, ts_id)]["srv"].append((set_num, tuple(mp_idxs)))
                    team_fs_set_counts[ts_id] += 1
                elif team_raw.first_server is False:
                    mt_fs_lineups[(mid, ts_id)]["rcv"].append((set_num, tuple(mp_idxs)))
                    team_fs_set_counts[ts_id] += 1

        n_mp = len(mp_match)
        unary_llr = np.zeros((n_mp, 4), dtype=np.float64)
        mp_signals: list[list[dict[str, Any]]] = [[] for _ in range(n_mp)]
        double_sub_mp: set[int] = set()
        serve_shift_mp: set[int] = set()
        single_sub_raw_pairs: list[tuple[int, int]] = []
        double_subs_detected = 0
        serve_shifts_detected = 0

        # 5a. Analyze substitutions (reconstruct timeline only for sets with >= 2 subs on any side)
        total_sets_to_scan = len(set_teams_raw)
        _emit("signals", 0, max(1, total_sets_to_scan), "analyse remplacements & timelines")
        for s_idx, (st_id, sides_dict) in enumerate(set_teams_raw.items(), start=1):
            mid, set_num, *_ = set_info[st_id]
            home_subs = subs_by_set_side.get((st_id, Side.HOME), [])
            away_subs = subs_by_set_side.get((st_id, Side.AWAY), [])
            need_timeline = len(home_subs) >= 2 or len(away_subs) >= 2

            tl = None
            if need_timeline and Side.HOME in sides_dict and Side.AWAY in sides_dict:
                tl = self._safe_timeline(set_info[st_id], sides_dict[Side.HOME], sides_dict[Side.AWAY])

            for side, team_raw in sides_dict.items():
                subs = subs_by_set_side.get((st_id, side), [])
                if not subs:
                    continue
                lineup = team_raw.lineup
                ts_id = team_raw.team_season_id
                if any(p is None for p in lineup):
                    continue
                starters = {pos + 1: int(p) for pos, p in enumerate(lineup) if p is not None}
                if len(set(starters.values())) != 6:
                    continue

                dsub_count, s_links = self._extract_set_substitution_signals(
                    match_id=mid,
                    set_number=set_num,
                    team_season_id=ts_id,
                    side=side,
                    starters=starters,
                    subs=subs,
                    timeline=tl,
                    mp_key_to_idx=mp_key_to_idx,
                    unary_llr=unary_llr,
                    mp_signals=mp_signals,
                    double_sub_mp=double_sub_mp,
                    mp_subbed_in=mp_subbed_in,
                )
                double_subs_detected += dsub_count
                single_sub_raw_pairs.extend(s_links)

            if s_idx % 2000 == 0 or s_idx == total_sets_to_scan:
                _emit("signals", s_idx, max(1, total_sets_to_scan), f"{double_subs_detected:,} double-chgts")

        # Deduplicate single-sub pairs within the same match, capping repeated-set multiplicity
        single_sub_counts: Counter[tuple[int, int]] = Counter(single_sub_raw_pairs)
        single_sub_pairs: list[tuple[int, int]] = list(single_sub_counts.keys())
        single_sub_weights: list[float] = [
            min(1.45, 1.0 + 0.22 * (cnt - 1)) for cnt in single_sub_counts.values()
        ]

        # 5b. Serve/receive +1 rotation shift & team-bounded first_server starting position prior
        use_shift = _signal_enabled("serve_receive_shift")
        use_fs_prior = _signal_enabled("first_server_position_prior")
        if use_shift or use_fs_prior:
            for (_mid, ts_id), buckets in mt_fs_lineups.items():
                srv_list = buckets["srv"]
                rcv_list = buckets["rcv"]
                if use_shift and srv_list and rcv_list:
                    detected_shift: tuple[int, int, tuple[int, ...]] | None = None
                    for s_num_srv, l_srv in srv_list:
                        set_srv = set(l_srv)
                        for s_num_rcv, l_rcv in rcv_list:
                            if set_srv == set(l_rcv) and all(l_rcv[(i + 1) % 6] == l_srv[i] for i in range(6)):
                                detected_shift = (s_num_srv, s_num_rcv, l_srv)
                                break
                        if detected_shift is not None:
                            break
                    if detected_shift is not None:
                        s_num_srv, s_num_rcv, l_srv = detected_shift
                        idx_p1 = l_srv[0]
                        idx_p4 = l_srv[3]
                        unary_llr[idx_p1] += _LOG_CUE_SHIFT_S
                        unary_llr[idx_p4] += _LOG_CUE_SHIFT_OPP
                        serve_shift_mp.add(idx_p1)
                        serve_shift_mp.add(idx_p4)
                        serve_shifts_detected += 1
                        mp_signals[idx_p1].append(
                            {
                                "code": "serve_receive_shift",
                                "label": _signal_label("serve_receive_shift"),
                                "weight": _signal_weight("serve_receive_shift"),
                                "role": RolePlayer.PASSEUR.value,
                                "detail": f"Set {s_num_srv} (1er srv P1) → Set {s_num_rcv} (réc. P2) : glissement +1",
                            }
                        )
                        mp_signals[idx_p4].append(
                            {
                                "code": "serve_receive_shift",
                                "label": _signal_label("serve_receive_shift"),
                                "weight": _signal_weight("serve_receive_shift"),
                                "role": RolePlayer.POINTU.value,
                                "detail": (
                                    f"Set {s_num_srv} (1er srv P4) → Set {s_num_rcv} (réc. P5) : opposé glissement +1"
                                ),
                            }
                        )

                if use_fs_prior:
                    n_fs = max(1, team_fs_set_counts[ts_id])
                    team_scale = min(1.0, len(team_matches_seen[ts_id]) / 3.0)
                    w_fs = team_scale / float(n_fs)
                    # Aggregate gently per match-player across sets in this match
                    srv_p1_cnt: Counter[int] = Counter()
                    srv_p4_cnt: Counter[int] = Counter()
                    rcv_p2_cnt: Counter[int] = Counter()
                    rcv_p5_cnt: Counter[int] = Counter()
                    for _sn, l_srv in srv_list:
                        srv_p1_cnt[l_srv[0]] += 1
                        srv_p4_cnt[l_srv[3]] += 1
                    for _sn, l_rcv in rcv_list:
                        rcv_p2_cnt[l_rcv[1]] += 1
                        rcv_p5_cnt[l_rcv[4]] += 1
                    for idx, cnt in srv_p1_cnt.items():
                        unary_llr[idx] += (cnt * w_fs) * _LOG_CUE_FS_SRV_P1_S
                        mp_signals[idx].append(
                            {
                                "code": "first_server_position_prior",
                                "label": _signal_label("first_server_position_prior"),
                                "weight": _signal_weight("first_server_position_prior", cnt * w_fs),
                                "role": RolePlayer.PASSEUR.value,
                                "detail": f"Titulaire P1 au 1er service ({cnt} set(s))",
                            }
                        )
                    for idx, cnt in srv_p4_cnt.items():
                        unary_llr[idx] += (cnt * w_fs) * _LOG_CUE_FS_SRV_P4_OPP
                        mp_signals[idx].append(
                            {
                                "code": "first_server_position_prior",
                                "label": _signal_label("first_server_position_prior"),
                                "weight": _signal_weight("first_server_position_prior", cnt * w_fs),
                                "role": RolePlayer.POINTU.value,
                                "detail": f"Titulaire P4 opposé au 1er service ({cnt} set(s))",
                            }
                        )
                    for idx, cnt in rcv_p2_cnt.items():
                        unary_llr[idx] += (cnt * w_fs) * _LOG_CUE_FS_RCV_P2_S
                        mp_signals[idx].append(
                            {
                                "code": "first_server_position_prior",
                                "label": _signal_label("first_server_position_prior"),
                                "weight": _signal_weight("first_server_position_prior", cnt * w_fs),
                                "role": RolePlayer.PASSEUR.value,
                                "detail": f"Titulaire P2 en réception initiale ({cnt} set(s))",
                            }
                        )
                    for idx, cnt in rcv_p5_cnt.items():
                        unary_llr[idx] += (cnt * w_fs) * _LOG_CUE_FS_RCV_P5_OPP
                        mp_signals[idx].append(
                            {
                                "code": "first_server_position_prior",
                                "label": _signal_label("first_server_position_prior"),
                                "weight": _signal_weight("first_server_position_prior", cnt * w_fs),
                                "role": RolePlayer.POINTU.value,
                                "detail": f"Titulaire P5 opposé en réception initiale ({cnt} set(s))",
                            }
                        )

        # Also pull LNV DataProject official positions and scouting profiles when available
        self._apply_lnv_pro_priors(
            eligible_match_ids=eligible_match_ids,
            mp_key_to_idx=mp_key_to_idx,
            mp_is_libero=mp_is_libero,
            unary_llr=unary_llr,
            mp_signals=mp_signals,
        )

        # Also pull external boundary priors for incremental mode on boundary players
        if target_match_ids is not None:
            self._apply_incremental_boundary_priors(
                mp_person=mp_person,
                mp_match=mp_match,
                seed_match_ids=seed_match_ids or set(target_match_ids),
                unary_llr=unary_llr,
                mp_signals=mp_signals,
            )

        stage_timings["signals"] = round(time.perf_counter() - t_sig, 3)

        # 6. Build graph index structures and run vectorized belief propagation
        t_bp = time.perf_counter()
        n_sets = len(factor_mp_indices)
        iterations_run = 0
        max_delta = 0.0
        mp_llr = unary_llr.copy()
        mp_from_sets = np.zeros((n_mp, 4), dtype=np.float64)
        mp_from_subs = np.zeros((n_mp, 4), dtype=np.float64)
        team_only_llr = np.zeros((n_mp, 4), dtype=np.float64)
        career_only_llr = np.zeros((n_mp, 4), dtype=np.float64)
        evidence_tags: list[str] = [""] * n_mp

        if n_sets > 0:
            (
                mp_llr,
                mp_from_sets,
                mp_from_subs,
                team_only_llr,
                career_only_llr,
                iterations_run,
                max_delta,
            ) = self._run_belief_propagation(
                n_mp=n_mp,
                mp_team=mp_team,
                mp_person=mp_person,
                mp_is_libero=mp_is_libero,
                mp_started_in_sets=mp_started_in_sets,
                mp_subbed_in=mp_subbed_in,
                factor_mp_indices=factor_mp_indices,
                factor_team_ids=factor_team_ids,
                unary_llr=unary_llr,
                single_sub_pairs=single_sub_pairs,
                single_sub_weights=single_sub_weights,
                max_iterations=max_iterations,
                damping=damping,
                on_progress=on_progress,
            )
        stage_timings["belief_propagation"] = round(time.perf_counter() - t_bp, 3)

        # 7. Label evidence sources
        for i in range(n_mp):
            if mp_is_libero[i] and mp_started_in_sets[i] == 0 and i not in mp_subbed_in:
                evidence_tags[i] = "sheet_libero"
            elif i in double_sub_mp:
                evidence_tags[i] = "double_sub_inversion"
            elif i in serve_shift_mp:
                evidence_tags[i] = "serve_receive_shift"
            elif i in mp_subbed_in and mp_started_in_sets[i] == 0:
                evidence_tags[i] = "substitution_transfer"
            elif mp_started_in_sets[i] > 0:
                evidence_tags[i] = "lineup_propagation"
            else:
                evidence_tags[i] = "bench_unused"

        # 8. Persist PlayerMatchRoleModel and aggregate PlayerRoleEstimateModel
        t_persist = time.perf_counter()
        write_match_filter = seed_match_ids if (run_mode == "incremental" and seed_match_ids) else None
        match_roles_written = self._persist_match_roles(
            mp_match=mp_match,
            mp_team=mp_team,
            mp_person=mp_person,
            mp_llr=mp_llr,
            unary_llr=unary_llr,
            mp_from_sets=mp_from_sets,
            mp_from_subs=mp_from_subs,
            team_only_llr=team_only_llr,
            career_only_llr=career_only_llr,
            mp_signals=mp_signals,
            evidence_tags=evidence_tags,
            target_match_filter=write_match_filter,
            on_progress=on_progress,
        )
        stage_timings["persist_match_roles"] = round(time.perf_counter() - t_persist, 3)

        t_agg = time.perf_counter()
        affected_person_ids: list[int] | None = None
        if write_match_filter is not None:
            affected_person_ids = sorted(
                {mp_person[i] for i in range(n_mp) if mp_match[i] in write_match_filter}
            )
        players_estimated, role_dist = self._aggregate_and_persist_career_estimates(
            target_person_ids=affected_person_ids,
            clear_all=(run_mode == "global"),
            on_progress=on_progress,
        )
        stage_timings["aggregate_career"] = round(time.perf_counter() - t_agg, 3)

        duration_s = round(time.perf_counter() - t0, 3)
        if run_mode == "global" or write_match_filter is not None:
            total_played_all = (
                self.session.scalar(
                    select(func.count(func.distinct(MatchPlayerModel.person_id))).select_from(MatchPlayerModel)
                )
                or 0
            )
            covered_all = (
                self.session.scalar(
                    select(func.count())
                    .select_from(PlayerRoleEstimateModel)
                    .where(PlayerRoleEstimateModel.primary_role != RolePlayer.INDETERMINE)
                )
                or 0
            )
            self._update_roles_facet(
                duration_s=duration_s,
                items_total=int(total_played_all),
                items_covered=int(covered_all),
                details={
                    "mode": run_mode,
                    "matches_processed": len(eligible_match_ids),
                    "double_subs_detected": double_subs_detected,
                    "serve_receive_shifts_detected": serve_shifts_detected,
                    "single_sub_links": len(single_sub_pairs),
                    "iterations": iterations_run,
                    "max_delta": round(max_delta, 5),
                    "role_distribution": role_dist,
                    "stage_timings": stage_timings,
                },
            )

        return RoleEstimationReport(
            mode=run_mode,
            matches_processed=len(eligible_match_ids),
            match_roles_written=match_roles_written,
            players_estimated=players_estimated,
            double_subs_detected=double_subs_detected,
            single_sub_links=len(single_sub_pairs),
            iterations=iterations_run,
            max_delta=round(max_delta, 5),
            duration_s=duration_s,
            role_distribution=role_dist,
            serve_receive_shifts_detected=serve_shifts_detected,
            stage_timings=stage_timings,
        )

    def _safe_timeline(
        self,
        set_row: tuple[int, int, int, int, Side | None, int | None, int | None, int | None],
        home_raw: _RawSetTeam,
        away_raw: _RawSetTeam,
    ) -> Any:
        def _mk(side: Side, raw: _RawSetTeam) -> SetTeamInput:
            return SetTeamInput(
                side=side,
                formation={int(k): v for k, v in (raw.formation or {}).items()},
                player_ids={pos: raw.lineup[pos - 1] for pos in range(1, 7)},
                services={int(k): v for k, v in (raw.services or {}).items()},
                first_server=raw.first_server,
                had_initial_x=raw.had_initial_x,
                final_service_position=raw.final_service_position,
                substitutions=[],
                timeouts=[],
            )

        try:
            _, _, h_score, a_score, first_srv, sw_h, sw_a, dur = set_row
            return reconstruct_set_timeline(
                _mk(Side.HOME, home_raw),
                _mk(Side.AWAY, away_raw),
                home_score=h_score,
                away_score=a_score,
                first_serving_side=first_srv,
                court_switch_home_score=sw_h,
                court_switch_away_score=sw_a,
                duration_minutes=dur,
            )
        except Exception:
            return None

    def _extract_set_substitution_signals(
        self,
        *,
        match_id: int,
        set_number: int,
        team_season_id: int,
        side: Side,
        starters: dict[int, int],
        subs: list[_RawSubRow],
        timeline: Any,
        mp_key_to_idx: dict[tuple[int, int, int], int],
        unary_llr: NDArray[np.float64],
        mp_signals: list[list[dict[str, Any]]],
        double_sub_mp: set[int],
        mp_subbed_in: set[int],
    ) -> tuple[int, list[tuple[int, int]]]:
        """Classify opening/closing substitutions to detect opposite double-subs and single-sub transfers."""
        ordered = sorted(
            subs,
            key=lambda s: (
                (s.team_score or 0) + (s.opponent_score or 0),
                s.order_index,
            ),
        )
        open_sub_pair: dict[int, tuple[int, int]] = {}  # pos -> (starter_out_id, sub_in_id)
        opening_events: list[tuple[int, _RawSubRow]] = []
        single_links: list[tuple[int, int]] = []

        for s in ordered:
            if s.position is None or s.position not in starters or s.player_in_id is None or s.player_out_id is None:
                continue
            pos = s.position
            active_open = open_sub_pair.get(pos)
            if active_open is not None and s.player_in_id == active_open[0] and s.player_out_id == active_open[1]:
                open_sub_pair.pop(pos, None)
                continue

            open_sub_pair[pos] = (s.player_out_id, s.player_in_id)
            opening_events.append((pos, s))

            idx_in = mp_key_to_idx.get((match_id, team_season_id, s.player_in_id))
            idx_out = mp_key_to_idx.get((match_id, team_season_id, s.player_out_id))
            if idx_in is not None:
                mp_subbed_in.add(idx_in)
            if idx_in is not None and idx_out is not None and idx_in != idx_out:
                single_links.append((idx_out, idx_in))

        used_indices: set[int] = set()
        double_subs_found = 0
        for i in range(len(opening_events)):
            if i in used_indices:
                continue
            pos_a, sub_a = opening_events[i]
            if sub_a.team_score is None or sub_a.opponent_score is None:
                continue
            for j in range(i + 1, len(opening_events)):
                if j in used_indices:
                    continue
                pos_b, sub_b = opening_events[j]
                if (pos_a - pos_b) % 6 != 3:
                    continue
                if sub_b.team_score is None or sub_b.opponent_score is None:
                    continue
                if abs(sub_a.team_score - sub_b.team_score) + abs(sub_a.opponent_score - sub_b.opponent_score) > 1:
                    continue

                used_indices.add(i)
                used_indices.add(j)
                double_subs_found += 1

                idx_a_in = mp_key_to_idx.get((match_id, team_season_id, sub_a.player_in_id or -1))
                idx_a_out = mp_key_to_idx.get((match_id, team_season_id, sub_a.player_out_id or -1))
                idx_b_in = mp_key_to_idx.get((match_id, team_season_id, sub_b.player_in_id or -1))
                idx_b_out = mp_key_to_idx.get((match_id, team_season_id, sub_b.player_out_id or -1))
                pair_set = {
                    (idx_a_out, idx_a_in),
                    (idx_b_out, idx_b_in),
                }
                single_links = [lnk for lnk in single_links if lnk not in pair_set]

                score_sum = sub_a.team_score + sub_a.opponent_score
                rot_pos = self._resolve_rotation_at_score(timeline=timeline, side=side, score_sum=score_sum)
                both_closed = sub_a.is_closed and sub_b.is_closed
                boost = 1.15 if both_closed else 1.0
                closed_tag = "fermé" if both_closed else "ouvert"
                score_tag = f"{sub_a.team_score}-{sub_a.opponent_score}"

                if rot_pos is not None and timeline is not None and getattr(timeline, "timeline_valid", False):
                    zone_a = _court_zone(pos_a, rot_pos)
                    zone_b = _court_zone(pos_b, rot_pos)
                    a_is_front = _is_front_zone(zone_a)
                    front_out, front_in = (idx_a_out, idx_a_in) if a_is_front else (idx_b_out, idx_b_in)
                    back_out, back_in = (idx_b_out, idx_b_in) if a_is_front else (idx_a_out, idx_a_in)
                    f_pos, b_pos = (pos_a, pos_b) if a_is_front else (pos_b, pos_a)
                    f_zone, b_zone = (zone_a, zone_b) if a_is_front else (zone_b, zone_a)

                    if front_out is not None:
                        unary_llr[front_out] += boost * _LOG_CUE_DOUBLE_SUB_S_CONF
                        double_sub_mp.add(front_out)
                        mp_signals[front_out].append(
                            {
                                "code": "double_sub_inversion",
                                "label": _signal_label("double_sub_inversion"),
                                "weight": _signal_weight("double_sub_inversion", boost),
                                "role": RolePlayer.PASSEUR.value,
                                "detail": (
                                    f"Set {set_number} ({score_tag}) : sorti avant P{f_pos} (zone {f_zone}) "
                                    f"opposé à P{b_pos} ({closed_tag})"
                                ),
                            }
                        )
                    if front_in is not None:
                        unary_llr[front_in] += boost * _LOG_CUE_DOUBLE_SUB_OPP_CONF
                        double_sub_mp.add(front_in)
                        mp_signals[front_in].append(
                            {
                                "code": "double_sub_inversion",
                                "label": _signal_label("double_sub_inversion"),
                                "weight": _signal_weight("double_sub_inversion", boost),
                                "role": RolePlayer.POINTU.value,
                                "detail": (
                                    f"Set {set_number} ({score_tag}) : entré avant P{f_pos} (zone {f_zone}) "
                                    f"pour le passeur ({closed_tag})"
                                ),
                            }
                        )
                    if back_out is not None:
                        unary_llr[back_out] += boost * _LOG_CUE_DOUBLE_SUB_OPP_CONF
                        double_sub_mp.add(back_out)
                        mp_signals[back_out].append(
                            {
                                "code": "double_sub_inversion",
                                "label": _signal_label("double_sub_inversion"),
                                "weight": _signal_weight("double_sub_inversion", boost),
                                "role": RolePlayer.POINTU.value,
                                "detail": (
                                    f"Set {set_number} ({score_tag}) : sorti arrière P{b_pos} (zone {b_zone}) "
                                    f"opposé à P{f_pos} ({closed_tag})"
                                ),
                            }
                        )
                    if back_in is not None:
                        unary_llr[back_in] += boost * _LOG_CUE_DOUBLE_SUB_S_CONF
                        double_sub_mp.add(back_in)
                        mp_signals[back_in].append(
                            {
                                "code": "double_sub_inversion",
                                "label": _signal_label("double_sub_inversion"),
                                "weight": _signal_weight("double_sub_inversion", boost),
                                "role": RolePlayer.PASSEUR.value,
                                "detail": (
                                    f"Set {set_number} ({score_tag}) : entré arrière P{b_pos} (zone {b_zone}) "
                                    f"en relais passeur ({closed_tag})"
                                ),
                            }
                        )
                else:
                    for idx in (idx_a_out, idx_a_in, idx_b_out, idx_b_in):
                        if idx is not None:
                            unary_llr[idx] += 0.9 * _LOG_CUE_DOUBLE_SUB_SYMMETRIC
                            double_sub_mp.add(idx)
                            mp_signals[idx].append(
                                {
                                    "code": "double_sub_symmetric",
                                    "label": _signal_label("double_sub_symmetric"),
                                    "weight": _signal_weight("double_sub_symmetric", 0.9),
                                    "role": "PASSEUR / POINTU",
                                    "detail": (
                                        f"Set {set_number} ({score_tag}) : double changement P{pos_a}/P{pos_b} "
                                        "(sans timeline valide)"
                                    ),
                                }
                            )
                break

        # Record single-sub links as informative cues on the players
        for idx_out, idx_in in single_links:
            mp_signals[idx_in].append(
                {
                    "code": "single_sub_transfer",
                    "label": _signal_label("single_sub_transfer"),
                    "weight": _signal_weight("single_sub_transfer"),
                    "role": "TRANSFER",
                    "detail": f"Set {set_number} : remplacement simple (hérite du profil du sortant)",
                }
            )
            mp_signals[idx_out].append(
                {
                    "code": "single_sub_transfer",
                    "label": _signal_label("single_sub_transfer"),
                    "weight": _signal_weight("single_sub_transfer"),
                    "role": "TRANSFER",
                    "detail": f"Set {set_number} : remplacé (lien avec entrant)",
                }
            )

        return double_subs_found, single_links

    @staticmethod
    def _resolve_rotation_at_score(*, timeline: Any, side: Side, score_sum: int) -> int | None:
        if timeline is None or not timeline.turns:
            return None
        rot = 1
        for turn in timeline.turns:
            turn_sum = int(turn.start_score_home) + int(turn.start_score_away)
            if turn_sum > score_sum:
                break
            if turn.side == side:
                rot = int(turn.rotation_pos)
        return rot

    def _apply_lnv_pro_priors(
        self,
        *,
        eligible_match_ids: Sequence[int],
        mp_key_to_idx: dict[tuple[int, int, int], int],
        mp_is_libero: list[bool],
        unary_llr: NDArray[np.float64],
        mp_signals: list[list[dict[str, Any]]],
    ) -> None:
        """Apply official LNV DataProject positions and DataVolley scouting priors to match players."""
        if not eligible_match_ids:
            return
        pro_rows: list[MatchProDataModel] = []
        for batch in chunked(sorted(set(eligible_match_ids)), 450):
            pro_rows.extend(
                self.session.scalars(
                    select(MatchProDataModel).where(MatchProDataModel.match_id.in_(batch))
                ).all()
            )
        if not pro_rows:
            return

        pro_mids = sorted({r.match_id for r in pro_rows})
        participants_by_match_side: dict[tuple[int, Side], list[tuple[int, int, str | None, str]]] = defaultdict(list)
        for batch in chunked(pro_mids, 450):
            for mp_id, ts_id, pid, side, jersey, p_norm in self.session.execute(
                select(
                    MatchPlayerModel.match_id,
                    MatchPlayerModel.team_season_id,
                    MatchPlayerModel.person_id,
                    MatchPlayerModel.side,
                    MatchPlayerModel.jersey,
                    PersonModel.normalized_name,
                )
                .join(PersonModel, MatchPlayerModel.person_id == PersonModel.id)
                .where(MatchPlayerModel.match_id.in_(batch))
            ):
                participants_by_match_side[(int(mp_id), side)].append(
                    (int(ts_id), int(pid), str(jersey) if jersey is not None else None, str(p_norm or ""))
                )

        w_pos = _signal_weight("lnv_official_position", 1.0)
        w_scout = _signal_weight("lnv_scouting_profile", 1.0)
        pos_enabled = _signal_enabled("lnv_official_position")
        scout_enabled = _signal_enabled("lnv_scouting_profile")

        for pro in pro_rows:
            for side, stats_list in ((Side.HOME, pro.home_players_stats), (Side.AWAY, pro.away_players_stats)):
                cands = participants_by_match_side.get((pro.match_id, side), [])
                if not cands or not stats_list:
                    continue
                by_jersey = {j: (ts_id, pid) for ts_id, pid, j, _nm in cands if j}
                by_name = {nm: (ts_id, pid) for ts_id, pid, _j, nm in cands if nm}

                for box in stats_list:
                    if not isinstance(box, dict):
                        continue
                    j_raw = str(box.get("jersey") or "").strip() or None
                    n_norm = normalize_key(str(box.get("name") or ""))
                    target = by_jersey.get(j_raw) if j_raw else None
                    if target is None and n_norm:
                        target = by_name.get(n_norm)
                        if target is None:
                            for cand_norm, pair in by_name.items():
                                if n_norm in cand_norm or cand_norm in n_norm:
                                    target = pair
                                    break
                    if target is None:
                        continue
                    idx = mp_key_to_idx.get((pro.match_id, target[0], target[1]))
                    if idx is None:
                        continue

                    off_role_val = box.get("official_role")
                    if off_role_val == RolePlayer.LIBERO.value or box.get("is_libero"):
                        mp_is_libero[idx] = True
                        if pos_enabled and off_role_val == RolePlayer.LIBERO.value:
                            mp_signals[idx].append(
                                {
                                    "code": "lnv_official_position",
                                    "label": _signal_label("lnv_official_position"),
                                    "weight": w_pos,
                                    "role": RolePlayer.LIBERO.value,
                                    "detail": f"Poste LNV : {box.get('official_position') or 'Libéro'}",
                                }
                            )
                        continue

                    if pos_enabled and off_role_val:
                        try:
                            role_enum = RolePlayer(str(off_role_val))
                        except ValueError:
                            role_enum = None
                        if role_enum in ROLE_TO_IDX:
                            probs = np.full(4, 0.015, dtype=np.float64)
                            probs[ROLE_TO_IDX[role_enum]] = 0.955
                            unary_llr[idx] += np.log(probs) - LOG_PI_0
                            mp_signals[idx].append(
                                {
                                    "code": "lnv_official_position",
                                    "label": _signal_label("lnv_official_position"),
                                    "weight": w_pos,
                                    "role": role_enum.value,
                                    "detail": f"Poste officiel LNV : {box.get('official_position') or role_enum.value}",
                                }
                            )
                            continue

                    if scout_enabled:
                        att = int(box.get("att_total") or 0)
                        rec = int(box.get("rec_total") or 0)
                        blk = int(box.get("block_points") or 0)
                        # Soft statistical signature when official roster page position wasn't scraped
                        if rec >= 6 and att >= 6:
                            cue = np.log(np.array([0.02, 0.10, 0.85, 0.03], dtype=np.float64)) - LOG_PI_0
                            unary_llr[idx] += w_scout * 0.7 * cue
                            mp_signals[idx].append(
                                {
                                    "code": "lnv_scouting_profile",
                                    "label": _signal_label("lnv_scouting_profile"),
                                    "weight": round(w_scout * 0.7, 2),
                                    "role": RolePlayer.RECEPTIONNEUR_ATTAQUANT.value,
                                    "detail": f"{rec} réc. · {att} att. DataVolley",
                                }
                            )
                        elif rec <= 1 and blk >= 2 and att >= 5:
                            cue = np.log(np.array([0.04, 0.30, 0.08, 0.58], dtype=np.float64)) - LOG_PI_0
                            unary_llr[idx] += w_scout * 0.45 * cue
                            mp_signals[idx].append(
                                {
                                    "code": "lnv_scouting_profile",
                                    "label": _signal_label("lnv_scouting_profile"),
                                    "weight": round(w_scout * 0.45, 2),
                                    "role": RolePlayer.CENTRAL.value,
                                    "detail": f"{blk} contres · {att} att. · {rec} réc.",
                                }
                            )

    def _apply_incremental_boundary_priors(
        self,
        *,
        mp_person: list[int],
        mp_match: list[int],
        seed_match_ids: set[int],
        unary_llr: NDArray[np.float64],
        mp_signals: list[list[dict[str, Any]]],
    ) -> None:
        """Seed external historical role priors for players with matches outside the dirty subgraph."""
        person_ids = sorted(set(mp_person))
        if not person_ids:
            return

        total_matches_by_person: Counter[int] = Counter()
        estimates_by_person: dict[int, PlayerRoleEstimateModel] = {}
        for batch in chunked(person_ids, 800):
            counts = self.session.execute(
                select(MatchPlayerModel.person_id, func.count(func.distinct(MatchPlayerModel.match_id)))
                .where(MatchPlayerModel.person_id.in_(batch))
                .group_by(MatchPlayerModel.person_id)
            ).all()
            for pid, cnt in counts:
                total_matches_by_person[int(pid)] = int(cnt)
            for est in self.session.scalars(
                select(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id.in_(batch))
            ).all():
                estimates_by_person[est.person_id] = est

        subgraph_matches_by_person: dict[int, set[int]] = defaultdict(set)
        person_to_mps: dict[int, list[int]] = defaultdict(list)
        for i, (pid, mid) in enumerate(zip(mp_person, mp_match, strict=True)):
            subgraph_matches_by_person[pid].add(mid)
            if mid not in seed_match_ids:
                person_to_mps[pid].append(i)

        for pid, est in estimates_by_person.items():
            if pid not in person_to_mps:
                continue
            total_m = total_matches_by_person.get(pid, 0)
            outside_m = max(0, total_m - len(subgraph_matches_by_person[pid]))
            if outside_m == 0:
                continue
            probs = np.array(
                [max(1e-4, float(est.role_scores.get(role.value, 0.0))) for role in CORE_ROLES], dtype=np.float64
            )
            probs /= probs.sum()
            ext_llr = _center_log_odds(np.log(probs) - LOG_PI_0)
            ext_weight = min(1.0, outside_m / 6.0) * 0.65 / max(1, len(person_to_mps[pid]))
            for idx in person_to_mps[pid]:
                unary_llr[idx] += ext_weight * ext_llr
                mp_signals[idx].append(
                    {
                        "code": "incremental_boundary_prior",
                        "label": _signal_label("incremental_boundary_prior"),
                        "weight": _signal_weight("incremental_boundary_prior", ext_weight / 0.65),
                        "role": est.primary_role.value,
                        "detail": f"Historique externe ({outside_m} matchs hors sous-graphe)",
                    }
                )

    def _run_belief_propagation(
        self,
        *,
        n_mp: int,
        mp_team: list[int],
        mp_person: list[int],
        mp_is_libero: list[bool],
        mp_started_in_sets: Counter[int],
        mp_subbed_in: set[int],
        factor_mp_indices: list[list[int]],
        factor_team_ids: list[int],
        unary_llr: NDArray[np.float64],
        single_sub_pairs: list[tuple[int, int]],
        single_sub_weights: list[float],
        max_iterations: int,
        damping: float,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[
        NDArray[np.float64],
        NDArray[np.float64],
        NDArray[np.float64],
        NDArray[np.float64],
        NDArray[np.float64],
        int,
        float,
    ]:
        """Run vectorized cavity-aware loopy belief propagation across sets, teams, and careers."""
        n_sets = len(factor_mp_indices)
        set_mp_arr = np.array(factor_mp_indices, dtype=np.int64)  # shape (n_sets, 6)

        # Build Set -> MatchPlayer weighting (prevents 5-set matches from over-counting order bias)
        set_pos_weight = np.ones((n_sets, 6), dtype=np.float64)
        for s in range(n_sets):
            for pos in range(6):
                idx = int(set_mp_arr[s, pos])
                cnt = mp_started_in_sets[idx]
                if cnt > 1:
                    set_pos_weight[s, pos] = 1.0 / float(cnt)

        # Scale per-set order prior by inverse team sets so cumulative order bias stays <= 0.65/0.35
        sets_per_team = Counter(factor_team_ids)
        set_log_w = np.zeros((n_sets, 12), dtype=np.float64)
        for s, ts_id in enumerate(factor_team_ids):
            n_team_sets = max(1, sets_per_team[ts_id])
            bias = _ORDER_LOG_BIAS / float(n_team_sets)
            p_a = float(np.exp(bias) / (1.0 + np.exp(bias)))
            p_b = 1.0 - p_a
            set_log_w[s, :6] = np.log(p_a / 6.0)
            set_log_w[s, 6:] = np.log(p_b / 6.0)

        # Map (team_season_id, person_id) -> ts_idx and person_id -> p_idx
        ts_key_to_idx: dict[tuple[int, int], int] = {}
        mp_to_ts = np.empty(n_mp, dtype=np.int64)
        ts_person: list[int] = []
        for i in range(n_mp):
            key = (mp_team[i], mp_person[i])
            ts_idx = ts_key_to_idx.get(key)
            if ts_idx is None:
                ts_idx = len(ts_person)
                ts_key_to_idx[key] = ts_idx
                ts_person.append(mp_person[i])
            mp_to_ts[i] = ts_idx

        n_ts = len(ts_person)
        p_id_to_idx: dict[int, int] = {}
        ts_to_p = np.empty(n_ts, dtype=np.int64)
        for k, pid in enumerate(ts_person):
            p_idx = p_id_to_idx.get(pid)
            if p_idx is None:
                p_idx = len(p_id_to_idx)
                p_id_to_idx[pid] = p_idx
            ts_to_p[k] = p_idx
        n_p = len(p_id_to_idx)

        mp_active = np.array(
            [
                not (mp_is_libero[i] and mp_started_in_sets[i] == 0)
                and (mp_started_in_sets[i] > 0 or i in mp_subbed_in or bool(np.any(unary_llr[i] != 0.0)))
                for i in range(n_mp)
            ],
            dtype=bool,
        )

        if single_sub_pairs:
            sub_arr = np.array(single_sub_pairs, dtype=np.int64)
            sub_u = sub_arr[:, 0]
            sub_v = sub_arr[:, 1]
            sub_w = np.array(single_sub_weights, dtype=np.float64)[:, None]
        else:
            sub_u = np.empty(0, dtype=np.int64)
            sub_v = np.empty(0, dtype=np.int64)
            sub_w = np.empty((0, 1), dtype=np.float64)
        n_sub = len(sub_u)

        msg_set_to_mp = np.zeros((n_sets, 6, 4), dtype=np.float64)
        msg_sub_u_to_v = np.zeros((n_sub, 4), dtype=np.float64)
        msg_sub_v_to_u = np.zeros((n_sub, 4), dtype=np.float64)
        msg_ts_to_mp = np.zeros((n_mp, 4), dtype=np.float64)
        msg_p_to_ts = np.zeros((n_ts, 4), dtype=np.float64)

        mp_llr = unary_llr.copy()
        mp_from_sets_new = np.zeros((n_mp, 4), dtype=np.float64)
        mp_from_subs_new = np.zeros((n_mp, 4), dtype=np.float64)
        cav_team_only = np.zeros((n_mp, 4), dtype=np.float64)
        cav_career_only = np.zeros((n_mp, 4), dtype=np.float64)
        max_delta = 0.0
        iters_done = 0

        flat_set_idx = set_mp_arr.ravel()
        if on_progress is not None:
            on_progress("belief_propagation", 0, max_iterations, f"{n_sets:,} sets · {n_mp:,} nœuds")

        for it in range(1, max_iterations + 1):
            prev_mp_llr = mp_llr.copy()

            # A. Aggregate Match-Player beliefs from all attached factors
            mp_from_sets = np.zeros((n_mp, 4), dtype=np.float64)
            weighted_set_msg = msg_set_to_mp * set_pos_weight[:, :, None]
            np.add.at(mp_from_sets, flat_set_idx, weighted_set_msg.reshape(-1, 4))

            mp_from_subs = np.zeros((n_mp, 4), dtype=np.float64)
            if n_sub > 0:
                np.add.at(mp_from_subs, sub_v, msg_sub_u_to_v)
                np.add.at(mp_from_subs, sub_u, msg_sub_v_to_u)

            mp_llr = _center_log_odds(unary_llr + mp_from_sets + mp_from_subs + msg_ts_to_mp)
            mp_llr[~mp_active] = 0.0

            # B. Set-Lineup factor update (vectorized across all n_sets x 12 templates)
            cav_to_set = _center_log_odds(mp_llr[set_mp_arr] - weighted_set_msg)
            scores = set_log_w.copy()
            for pos in range(6):
                scores += cav_to_set[:, pos, TEMPLATES[:, pos]]

            new_set_to_mp = np.zeros((n_sets, 6, 4), dtype=np.float64)
            for pos in range(6):
                for role in range(4):
                    mask = _TEMPLATE_MASK[pos][role]
                    extrinsic = scores[:, mask] - cav_to_set[:, pos, role : role + 1]
                    new_set_to_mp[:, pos, role] = _safe_logsumexp(extrinsic, axis=1)
            new_set_to_mp = _center_log_odds(new_set_to_mp - LOG_PI_0)
            msg_set_to_mp = damping * new_set_to_mp + (1.0 - damping) * msg_set_to_mp

            # C. Single-substitution transfer update
            if n_sub > 0:
                cav_u = _center_log_odds(mp_llr[sub_u] - msg_sub_v_to_u)
                cav_v = _center_log_odds(mp_llr[sub_v] - msg_sub_u_to_v)
                new_u_to_v = 0.45 * sub_w * _apply_kernel_log(cav_u, SINGLE_SUB_KERNEL)
                new_v_to_u = 0.45 * sub_w * _apply_kernel_log(cav_v, SINGLE_SUB_KERNEL)
                msg_sub_u_to_v = damping * new_u_to_v + (1.0 - damping) * msg_sub_u_to_v
                msg_sub_v_to_u = damping * new_v_to_u + (1.0 - damping) * msg_sub_v_to_u

            # D. Team-Season Hub (mp <-> ts) & Career Hub (ts <-> person)
            mp_local = unary_llr + mp_from_sets + mp_from_subs
            mp_local[~mp_active] = 0.0
            ts_from_mps = np.zeros((n_ts, 4), dtype=np.float64)
            np.add.at(ts_from_mps, mp_to_ts, mp_local)

            p_total = np.zeros((n_p, 4), dtype=np.float64)
            ts_local_k = _apply_kernel_log(ts_from_mps, TEAM_SEASON_KERNEL)
            np.add.at(p_total, ts_to_p, ts_local_k)

            cav_p_to_ts = _center_log_odds(p_total[ts_to_p] - ts_local_k)
            new_p_to_ts = _apply_kernel_log(cav_p_to_ts, CAREER_KERNEL)
            msg_p_to_ts = damping * new_p_to_ts + (1.0 - damping) * msg_p_to_ts

            cav_team_raw = _center_log_odds(ts_from_mps[mp_to_ts] - mp_local)
            cav_ts_to_mp = _center_log_odds(cav_team_raw + msg_p_to_ts[mp_to_ts])
            new_ts_to_mp = _apply_kernel_log(cav_ts_to_mp, TEAM_SEASON_KERNEL)
            msg_ts_to_mp = damping * new_ts_to_mp + (1.0 - damping) * msg_ts_to_mp

            cav_team_only = _apply_kernel_log(cav_team_raw, TEAM_SEASON_KERNEL)
            cav_career_only = _apply_kernel_log(msg_p_to_ts[mp_to_ts], TEAM_SEASON_KERNEL)

            # Recompute final belief after iteration
            mp_from_sets_new = np.zeros((n_mp, 4), dtype=np.float64)
            np.add.at(mp_from_sets_new, flat_set_idx, (msg_set_to_mp * set_pos_weight[:, :, None]).reshape(-1, 4))
            mp_from_subs_new = np.zeros((n_mp, 4), dtype=np.float64)
            if n_sub > 0:
                np.add.at(mp_from_subs_new, sub_v, msg_sub_u_to_v)
                np.add.at(mp_from_subs_new, sub_u, msg_sub_v_to_u)
            mp_llr = _center_log_odds(unary_llr + mp_from_sets_new + mp_from_subs_new + msg_ts_to_mp)
            mp_llr[~mp_active] = 0.0

            max_delta = float(np.max(np.abs(_llr_to_probs(mp_llr) - _llr_to_probs(prev_mp_llr))))
            iters_done = it
            if on_progress is not None:
                on_progress("belief_propagation", it, max_iterations, f"it {it}/{max_iterations} · Δ={max_delta:.4f}")
            if max_delta < 1e-4 and it >= 3:
                if on_progress is not None:
                    on_progress(
                        "belief_propagation",
                        max_iterations,
                        max_iterations,
                        f"convergé it {it} (Δ={max_delta:.5f})",
                    )
                break

        return (
            mp_llr,
            mp_from_sets_new,
            mp_from_subs_new,
            cav_team_only,
            cav_career_only,
            iters_done,
            max_delta,
        )

    def _build_evidence_details(
        self,
        *,
        tag: str,
        final_role: RolePlayer,
        raw_signals: list[dict[str, Any]],
        v_direct: NDArray[np.float64],
        v_lineup: NDArray[np.float64],
        v_subs: NDArray[np.float64],
        v_team: NDArray[np.float64],
        v_career: NDArray[np.float64],
    ) -> dict[str, Any]:
        """Build compact, transparent explanation of signals & channel weights for match pages."""
        if tag == "sheet_libero":
            return {
                "signals": [
                    {
                        "code": "sheet_libero",
                        "label": _signal_label("sheet_libero"),
                        "weight": _signal_weight("sheet_libero"),
                        "role": RolePlayer.LIBERO.value,
                        "detail": "Inscrit comme libéro (L) sur la feuille de match sans débuter dans le 6",
                    }
                ],
                "channels": {
                    "direct_cues": {
                        "label": "Feuille de match (L)",
                        "weight_pct": 100.0,
                        "favored_role": RolePlayer.LIBERO.value,
                        "strength": 4.0,
                    }
                },
            }
        if tag == "bench_unused":
            return {
                "signals": [
                    {
                        "code": "bench_unused",
                        "label": "Remplaçant non entré",
                        "weight": 0.0,
                        "role": RolePlayer.INDETERMINE.value,
                        "detail": "Listé sur la feuille mais non titulaire et sans entrée en jeu",
                    }
                ],
                "channels": {},
            }

        channel_specs = (
            ("direct_cues", "Signaux tactiques directs", v_direct),
            ("lineup_5_1", "Grille 5-1 du match", v_lineup),
            ("substitutions", "Remplacements simples", v_subs),
            ("team_season_cohesion", "Cohésion équipe (saison)", v_team),
            ("career_cohesion", "Historique carrière", v_career),
        )
        raw_channels: list[tuple[str, str, str, float]] = []
        total_strength = 0.0
        for key, label, vec in channel_specs:
            fav_role, strength = _favored_role_from_llr(vec)
            if strength >= 0.05:
                raw_channels.append((key, label, fav_role, strength))
                total_strength += strength

        channels_dict: dict[str, dict[str, Any]] = {}
        if total_strength > 0.0:
            for key, label, fav_role, strength in raw_channels:
                w_pct = round(strength / total_strength * 100.0, 1)
                if w_pct < 1.0:
                    continue
                align = (
                    "agrees"
                    if fav_role == final_role.value
                    else ("neutral" if final_role == RolePlayer.INDETERMINE else "conflicts")
                )
                channels_dict[key] = {
                    "label": label,
                    "weight_pct": w_pct,
                    "favored_role": fav_role,
                    "strength": round(strength, 3),
                    "alignment": align,
                }

        # Deduplicate repeated identical signals while preserving order (cap to keep JSON compact)
        seen_sig: set[tuple[str, str]] = set()
        compact_signals: list[dict[str, Any]] = []
        for s in raw_signals:
            sig_key = (str(s.get("code")), str(s.get("detail")))
            if sig_key in seen_sig:
                continue
            seen_sig.add(sig_key)
            compact_signals.append(s)
            if len(compact_signals) >= 8:
                break

        return {
            "signals": compact_signals,
            "channels": channels_dict,
        }

    def _persist_match_roles(
        self,
        *,
        mp_match: list[int],
        mp_team: list[int],
        mp_person: list[int],
        mp_llr: NDArray[np.float64],
        unary_llr: NDArray[np.float64],
        mp_from_sets: NDArray[np.float64],
        mp_from_subs: NDArray[np.float64],
        team_only_llr: NDArray[np.float64],
        career_only_llr: NDArray[np.float64],
        mp_signals: list[list[dict[str, Any]]],
        evidence_tags: list[str],
        target_match_filter: set[int] | None,
        on_progress: ProgressCallback | None = None,
    ) -> int:
        probs_all = _llr_to_probs(mp_llr)
        now = datetime.now(UTC)

        if target_match_filter is None:
            self.session.execute(delete(PlayerMatchRoleModel))
            target_indices = list(range(len(mp_match)))
        else:
            for batch in chunked(sorted(target_match_filter), 800):
                self.session.execute(delete(PlayerMatchRoleModel).where(PlayerMatchRoleModel.match_id.in_(batch)))
            target_indices = [i for i, mid in enumerate(mp_match) if mid in target_match_filter]

        total_rows = len(target_indices)
        if on_progress is not None:
            on_progress("persist_match_roles", 0, max(1, total_rows), f"{total_rows:,} rôles match")

        payload: list[dict[str, Any]] = []
        for i in target_indices:
            tag = evidence_tags[i]
            if tag == "sheet_libero":
                est_role = RolePlayer.LIBERO
                sec_role: RolePlayer | None = None
                conf = 0.98
                scores_dict = {
                    RolePlayer.LIBERO.value: 0.98,
                    RolePlayer.PASSEUR.value: 0.005,
                    RolePlayer.POINTU.value: 0.005,
                    RolePlayer.RECEPTIONNEUR_ATTAQUANT.value: 0.005,
                    RolePlayer.CENTRAL.value: 0.005,
                }
            elif tag == "bench_unused":
                est_role = RolePlayer.INDETERMINE
                sec_role = None
                conf = 0.0
                scores_dict = {r.value: round(float(PI_0[k]), 4) for k, r in enumerate(CORE_ROLES)}
            else:
                p = probs_all[i]
                ranked = sorted(((CORE_ROLES[k], float(p[k])) for k in range(4)), key=lambda x: x[1], reverse=True)
                top_role, top_prob = ranked[0]
                sec_candidate, sec_prob = ranked[1]
                conf = round(top_prob, 4)
                if top_prob < 0.48:
                    est_role = RolePlayer.INDETERMINE
                    sec_role = top_role if top_prob >= 0.36 else None
                else:
                    est_role = top_role
                    sec_role = sec_candidate if sec_prob >= 0.22 else None
                scores_dict = {r.value: round(float(p[k]), 4) for k, r in enumerate(CORE_ROLES)}
                scores_dict[RolePlayer.LIBERO.value] = 0.0

            details = self._build_evidence_details(
                tag=tag,
                final_role=est_role,
                raw_signals=mp_signals[i],
                v_direct=unary_llr[i],
                v_lineup=mp_from_sets[i],
                v_subs=mp_from_subs[i],
                v_team=team_only_llr[i],
                v_career=career_only_llr[i],
            )

            payload.append(
                {
                    "match_id": mp_match[i],
                    "team_season_id": mp_team[i],
                    "person_id": mp_person[i],
                    "estimated_role": est_role,
                    "secondary_role": sec_role,
                    "confidence": conf,
                    "role_scores": scores_dict,
                    "evidence_source": tag,
                    "evidence_details": details,
                    "computed_at": now,
                }
            )

        written = 0
        for batch in chunked(payload, 2000):
            self.session.execute(insert(PlayerMatchRoleModel), batch)
            written += len(batch)
            if on_progress is not None:
                on_progress("persist_match_roles", written, max(1, total_rows), f"{written:,}/{total_rows:,}")

        return len(payload)

    def _aggregate_and_persist_career_estimates(
        self,
        *,
        target_person_ids: Sequence[int] | None,
        clear_all: bool,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[int, dict[str, int]]:
        """Aggregate career & per-team tactical role estimates from ``PlayerMatchRoleModel``."""
        now = datetime.now(UTC)
        all_tactical = (*CORE_ROLES, RolePlayer.LIBERO)

        rows: list[tuple[int, int, RolePlayer, float, dict[str, float], str]] = []
        stmt = select(
            PlayerMatchRoleModel.person_id,
            PlayerMatchRoleModel.team_season_id,
            PlayerMatchRoleModel.estimated_role,
            PlayerMatchRoleModel.confidence,
            PlayerMatchRoleModel.role_scores,
            PlayerMatchRoleModel.evidence_source,
        )
        if target_person_ids is not None:
            for batch in chunked(list(target_person_ids), 800):
                for r in self.session.execute(stmt.where(PlayerMatchRoleModel.person_id.in_(batch))).all():
                    rows.append((int(r[0]), int(r[1]), r[2], float(r[3]), r[4] or {}, str(r[5])))
        else:
            for r in self.session.execute(stmt).yield_per(20000):
                rows.append((int(r[0]), int(r[1]), r[2], float(r[3]), r[4] or {}, str(r[5])))

        by_person: dict[int, list[tuple[int, RolePlayer, float, dict[str, float], str]]] = defaultdict(list)
        for pid, ts_id, role, conf, scores, src in rows:
            by_person[pid].append((ts_id, role, conf, scores, src))

        if clear_all:
            self.session.execute(delete(PlayerRoleEstimateModel))
        elif target_person_ids:
            for batch in chunked(list(target_person_ids), 800):
                self.session.execute(delete(PlayerRoleEstimateModel).where(PlayerRoleEstimateModel.person_id.in_(batch)))

        records: list[dict[str, Any]] = []
        dist_counter: Counter[str] = Counter()
        total_persons = len(by_person)
        if on_progress is not None:
            on_progress("aggregate_career", 0, max(1, total_persons), f"{total_persons:,} joueurs")

        for p_idx, (pid, entries) in enumerate(by_person.items(), start=1):
            active_entries = [e for e in entries if e[4] != "bench_unused"]
            used_entries = active_entries or entries

            role_acc: dict[RolePlayer, float] = {r: 0.0 for r in all_tactical}
            weight_sum = 0.0
            team_acc: dict[int, dict[RolePlayer, float]] = defaultdict(lambda: {r: 0.0 for r in all_tactical})
            team_matches: Counter[int] = Counter()
            ev_counts: Counter[str] = Counter()
            confident_role_matches: Counter[RolePlayer] = Counter()
            confident_role_teams: dict[RolePlayer, set[int]] = defaultdict(set)

            for ts_id, est_role, conf, scores, src in used_entries:
                ev_counts[src] += 1
                team_matches[ts_id] += 1
                if src == "bench_unused":
                    continue
                w = 1.0 if src == "sheet_libero" else max(0.30, conf)
                weight_sum += w
                for r in all_tactical:
                    val = float(scores.get(r.value, 0.0))
                    role_acc[r] += w * val
                    team_acc[ts_id][r] += w * val
                if est_role not in (RolePlayer.INDETERMINE, RolePlayer.POLYVALENT) and conf >= 0.60:
                    confident_role_matches[est_role] += 1
                    confident_role_teams[est_role].add(ts_id)

            if weight_sum <= 0.0:
                norm_scores = {r.value: round(float(PI_0[k]), 4) for k, r in enumerate(CORE_ROLES)}
                norm_scores[RolePlayer.LIBERO.value] = 0.0
                primary = RolePlayer.INDETERMINE
                secondary: RolePlayer | None = None
                confidence = 0.0
                roles_summary: list[dict[str, Any]] = []
            else:
                norm_scores = {r.value: round(role_acc[r] / weight_sum, 4) for r in all_tactical}
                ranked = sorted(
                    ((r, role_acc[r] / weight_sum) for r in all_tactical),
                    key=lambda x: x[1],
                    reverse=True,
                )
                r1, p1 = ranked[0]
                r2, p2 = ranked[1]

                # Require sustained multi-match (or multi-team) evidence before calling a player POLYVALENT
                min_cnt_for_poly = 2 if len(active_entries) >= 4 else 1
                distinct_strong_roles = [
                    r
                    for r, cnt in confident_role_matches.items()
                    if (cnt >= min_cnt_for_poly or len(confident_role_teams[r]) >= 2)
                    and (role_acc[r] / weight_sum) >= 0.23
                ]
                if p1 < 0.44:
                    primary = RolePlayer.INDETERMINE
                    secondary = r1 if p1 >= 0.34 else None
                    confidence = round(p1, 4)
                elif len(distinct_strong_roles) >= 2 and p1 < 0.66 and p2 >= 0.25:
                    primary = RolePlayer.POLYVALENT
                    secondary = r1
                    confidence = round(min(0.95, p1 + p2), 4)
                else:
                    primary = r1
                    secondary = r2 if p2 >= 0.22 else None
                    confidence = round(p1, 4)

                roles_summary = [
                    {"role": r.value, "score": round(score, 4)} for r, score in ranked if score >= 0.15
                ][:3]

            team_roles_dict: dict[str, dict[str, Any]] = {}
            for ts_id, ts_scores in team_acc.items():
                t_tot = sum(ts_scores.values())
                if t_tot <= 0.0:
                    continue
                t_best_r, t_best_v = max(ts_scores.items(), key=lambda x: x[1])
                t_conf = t_best_v / t_tot
                team_roles_dict[str(ts_id)] = {
                    "role": (t_best_r.value if t_conf >= 0.45 else RolePlayer.INDETERMINE.value),
                    "confidence": round(t_conf, 4),
                    "matches": team_matches[ts_id],
                }

            dist_counter[primary.value] += 1
            records.append(
                {
                    "person_id": pid,
                    "primary_role": primary,
                    "secondary_role": secondary,
                    "confidence": confidence,
                    "role_scores": norm_scores,
                    "roles_summary": roles_summary,
                    "team_roles": team_roles_dict,
                    "evidence_summary": dict(ev_counts),
                    "matches_analyzed": len(entries),
                    "estimation_version": ROLE_ESTIMATION_VERSION,
                    "computed_at": now,
                }
            )
            if on_progress is not None and (p_idx % 5000 == 0 or p_idx == total_persons):
                on_progress("aggregate_career", p_idx, max(1, total_persons), f"{p_idx:,}/{total_persons:,}")

        for batch in chunked(records, 2000):
            self.session.execute(insert(PlayerRoleEstimateModel), batch)

        return len(records), dict(dist_counter)

    def _update_roles_facet(
        self,
        *,
        duration_s: float,
        items_total: int,
        items_covered: int,
        details: dict[str, Any],
    ) -> None:
        coverage = round((items_covered / items_total) * 100.0, 2) if items_total > 0 else 0.0
        now = datetime.now(UTC)
        stmt = sqlite_insert(DatabaseFacetStateModel).values(
            facet="player_roles",
            status="READY",
            last_run_at=now,
            duration_s=duration_s,
            items_total=items_total,
            items_covered=items_covered,
            coverage_pct=coverage,
            version=ROLE_ESTIMATION_VERSION,
            details=details,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["facet"],
            set_={
                "status": "READY",
                "last_run_at": now,
                "duration_s": duration_s,
                "items_total": items_total,
                "items_covered": items_covered,
                "coverage_pct": coverage,
                "version": ROLE_ESTIMATION_VERSION,
                "details": details,
            },
        )
        self.session.execute(stmt)
        # Keep registry import explicitly used for tooling
        _ = len(ROLE_SIGNAL_REGISTRY)
