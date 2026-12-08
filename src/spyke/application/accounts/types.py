"""Followable entity types, display labels, and SPA route mappings."""

from __future__ import annotations

FOLLOWABLE_ENTITY_TYPES: tuple[str, ...] = (
    "player",
    "club",
    "team",
    "coach",
    "referee",
    "pool",
    "competition",
    "venue",
    "entity",
)

ENTITY_TYPE_LABELS: dict[str, str] = {
    "player": "Joueur",
    "club": "Club",
    "team": "Équipe",
    "coach": "Coach",
    "referee": "Arbitre",
    "pool": "Poule",
    "competition": "Compétition",
    "venue": "Salle",
    "entity": "Ligue / Comité",
}

ENTITY_TYPE_ROUTES: dict[str, str] = {
    "player": "/players",
    "club": "/clubs",
    "team": "/teams",
    "coach": "/coaches",
    "referee": "/referees",
    "pool": "/pools",
    "competition": "/competitions",
    "venue": "/venues",
    "entity": "/entities",
}


def validate_entity_type(raw_type: str) -> str:
    """Normalize and validate a followable entity type string."""
    key = raw_type.strip().lower()
    if key not in FOLLOWABLE_ENTITY_TYPES:
        raise ValueError(f"Type d'entité non supporté : {raw_type}")
    return key
