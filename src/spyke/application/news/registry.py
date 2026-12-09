"""Declarative registry of criteria used to detect remarkable recent volleyball facts (Actualités)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class NewsCriterion:
    """Definition and tunable thresholds for one remarkable-fact criterion."""

    code: str
    title: str
    category: str  # "match" | "set" | "upset" | "streak" | "club" | "player"
    entity_scope: str  # "match" | "team" | "club" | "player"
    description: str
    thresholds: dict[str, Any] = field(default_factory=dict[str, Any])
    base_priority: float = 1.0
    max_per_digest: int = 3
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "title": self.title,
            "category": self.category,
            "entity_scope": self.entity_scope,
            "description": self.description,
            "thresholds": dict(self.thresholds),
            "base_priority": self.base_priority,
            "max_per_digest": self.max_per_digest,
            "enabled": self.enabled,
        }


NEWS_CRITERIA_REGISTRY: tuple[NewsCriterion, ...] = (
    NewsCriterion(
        code="UPSET_STANDINGS",
        title="Exploit face au haut de tableau",
        category="upset",
        entity_scope="team",
        description=(
            "Équipe classée nettement plus bas dans sa poule qui bat un leader ou un membre du podium "
            "(écart de rang significatif avec au moins 4 matchs joués dans la poule)."
        ),
        thresholds={"min_pool_matches": 4, "max_winner_opp_rank": 3, "min_rank_gap": 4},
        base_priority=1.35,
        max_per_digest=3,
    ),
    NewsCriterion(
        code="MATCH_COMEBACK_0_2",
        title="Remontada 0–2 → 3–2",
        category="match",
        entity_scope="team",
        description="Équipe menée 2 sets à 0 qui renverse totalement la rencontre pour s'imposer au tie-break.",
        thresholds={"min_deficit_sets": 2},
        base_priority=1.30,
        max_per_digest=3,
    ),
    NewsCriterion(
        code="SET_MARATHON_OVERTIME",
        title="Set marathon aux prolongations",
        category="set",
        entity_scope="match",
        description="Set extrêmement disputé dépassant largement les 25 points (ou 15 points au 5e set).",
        thresholds={"min_regular_set_max": 29, "min_tiebreak_max": 18},
        base_priority=1.22,
        max_per_digest=3,
    ),
    NewsCriterion(
        code="CLUB_PERFECT_WEEKEND",
        title="Carton plein du club",
        category="club",
        entity_scope="club",
        description="Club remportant 100 % de ses rencontres sur la fenêtre récente (au moins 4 matchs joués).",
        thresholds={"min_matches": 4, "min_win_pct": 100.0},
        base_priority=1.25,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="TEAM_WIN_STREAK",
        title="Série de victoires d'équipe",
        category="streak",
        entity_scope="team",
        description="Équipe en pleine dynamique avec une longue série de victoires consécutives en cours.",
        thresholds={"min_streak": 5},
        base_priority=1.18,
        max_per_digest=3,
    ),
    NewsCriterion(
        code="PLAYER_SERVICE_RUN",
        title="Série canon au service",
        category="player",
        entity_scope="player",
        description="Joueur réalisant une très longue série consécutive au service lors d'un match récent.",
        thresholds={"min_service_run": 8},
        base_priority=1.20,
        max_per_digest=3,
    ),
    NewsCriterion(
        code="MATCH_MARATHON",
        title="Match marathon",
        category="match",
        entity_scope="match",
        description="Rencontre particulièrement longue en durée officielle ou en nombre total d'échanges.",
        thresholds={"min_duration_minutes": 120, "max_valid_duration_minutes": 260, "min_total_rallies": 215},
        base_priority=1.12,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="MATCH_ULTRA_TIGHT",
        title="Duel au couteau (5 sets ultra-serrés)",
        category="match",
        entity_scope="match",
        description="Match en 5 sets avec un écart total de points infime malgré un très fort volume d'échanges.",
        thresholds={"max_total_point_diff": 3, "min_total_rallies": 190},
        base_priority=1.16,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="PLAYER_CLUTCH_MP",
        title="Sang-froid sous balles de match",
        category="player",
        entity_scope="player",
        description="Joueur ayant sauvé plusieurs balles de match au service dans une rencontre victorieuse.",
        thresholds={"min_mp_saved": 2},
        base_priority=1.24,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="TEAM_CLUTCH_COMEBACK_SET",
        title="Remontée spectaculaire dans un set",
        category="set",
        entity_scope="team",
        description="Équipe remportant un set après avoir accusé un lourd retard d'au moins 6 points.",
        thresholds={"min_deficit_overcome": 6},
        base_priority=1.15,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="CLUB_WINNING_WAVE",
        title="Dynamique collective du club",
        category="club",
        entity_scope="club",
        description="Club très actif affichant un haut volume de victoires sur la période récente.",
        thresholds={"min_wins": 6, "min_win_pct": 80.0},
        base_priority=1.10,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="PLAYER_BREAK_POINTS_HAUL",
        title="Festival de break points",
        category="player",
        entity_scope="player",
        description="Joueur cumulant un volume et un pourcentage élevés de points gagnés sur son service.",
        thresholds={"min_break_points": 12, "min_bp_pct": 45.0},
        base_priority=1.12,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="MATCH_ROLLERCOASTER",
        title="Match à rebondissements",
        category="match",
        entity_scope="match",
        description="Rencontre indécise marquée par de très nombreux changements de leader.",
        thresholds={"min_lead_changes": 22, "min_ties": 15},
        base_priority=1.08,
        max_per_digest=2,
    ),
    NewsCriterion(
        code="PLAYER_WIN_STREAK",
        title="Joueur invaincu sur la série",
        category="streak",
        entity_scope="player",
        description="Joueur enchaînant les victoires consécutives sur la saison avec un match joué récemment.",
        thresholds={"min_streak": 6},
        base_priority=1.10,
        max_per_digest=2,
    ),
)

_CRITERIA_BY_CODE: dict[str, NewsCriterion] = {c.code: c for c in NEWS_CRITERIA_REGISTRY}


def get_criterion(code: str) -> NewsCriterion | None:
    """Return the registered ``NewsCriterion`` for ``code``, if any."""
    return _CRITERIA_BY_CODE.get(code)


def get_criteria_registry_summary() -> list[dict[str, Any]]:
    """Serialize the complete criteria registry for CLI and API inspection."""
    return [c.to_dict() for c in NEWS_CRITERIA_REGISTRY]
