"""Declarative registry of tactical and structural signals used for volleyball role estimation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class RoleSignalSpec:
    """Metadata and calibrated weight for one role-inference signal."""

    code: str
    label: str
    category: str  # "direct" | "tactical" | "structural" | "propagation"
    base_weight: float
    description: str
    enabled: bool = True


ROLE_SIGNAL_REGISTRY: tuple[RoleSignalSpec, ...] = (
    RoleSignalSpec(
        code="lnv_official_position",
        label="Poste officiel LNV DataProject",
        category="direct",
        base_weight=3.80,
        description=(
            "Poste officiel déclaré sur le roster pro LNV DataProject "
            "(Passeur, Pointu, Central, Récept.-Attaq., Libéro)."
        ),
    ),
    RoleSignalSpec(
        code="lnv_scouting_profile",
        label="Profil statistique DataVolley",
        category="tactical",
        base_weight=1.80,
        description="Signature statistique DataVolley du match (volume de réceptions, attaques et contres).",
    ),
    RoleSignalSpec(
        code="sheet_libero",
        label="Libéro déclaré sur feuille",
        category="direct",
        base_weight=4.0,
        description="Joueur inscrit comme libéro (L) sur la feuille de match sans figurer dans le 6 de départ.",
    ),
    RoleSignalSpec(
        code="double_sub_inversion",
        label="Double changement passe / pointe",
        category="tactical",
        base_weight=2.70,
        description=(
            "Deux remplacements simultanés en positions opposées (Δpos = 3) à score identique (±1 pt) : "
            "le sortant en ligne avant est identifié Passeur (remplacé par Pointu), le sortant en ligne arrière Pointu."
        ),
    ),
    RoleSignalSpec(
        code="double_sub_symmetric",
        label="Double changement (sans timeline valide)",
        category="tactical",
        base_weight=1.40,
        description=(
            "Double remplacement détecté en positions opposées sans déroulé horodaté valide : "
            "indique symétriquement l'axe {Passeur, Pointu} sans trancher entre les deux."
        ),
    ),
    RoleSignalSpec(
        code="serve_receive_shift",
        label="Glissement rotation service / réception (+1)",
        category="tactical",
        base_weight=1.25,
        description=(
            "Décalage systématique de +1 position entre les sets servis en premier et ceux reçus en premier "
            "(signature tactique 5-1 : le passeur passe de P1 au service à P2 en réception)."
        ),
    ),
    RoleSignalSpec(
        code="first_server_position_prior",
        label="Position préférentielle au 1er service",
        category="tactical",
        base_weight=0.55,
        description=(
            "A priori statistique doux borné au niveau de l'équipe : au premier service, le passeur démarre "
            "majoritairement en P1 (en réception en P2)."
        ),
    ),
    RoleSignalSpec(
        code="lineup_5_1_template",
        label="Structure cyclique 5-1 (6 joueurs)",
        category="structural",
        base_weight=1.00,
        description=(
            "Contrainte combinatoire sur les 6 titulaires d'un set selon les deux ordres de rotation 5-1 "
            "(Passeur → R4 → Central → Pointu → R4 → Central à 65 %, variante M/R4 inversée à 35 %)."
        ),
    ),
    RoleSignalSpec(
        code="single_sub_transfer",
        label="Transfert sur remplacement simple",
        category="tactical",
        base_weight=0.45,
        description=(
            "Un remplacement simple transfère une affinité de rôle entre sortant et entrant "
            "(même poste privilégié, tolérance R4 ↔ Pointu)."
        ),
    ),
    RoleSignalSpec(
        code="team_season_cohesion",
        label="Cohésion d'équipe (même saison)",
        category="propagation",
        base_weight=1.60,
        description=(
            "Un joueur conserve très majoritairement le même rôle au sein d'une même équipe sur une saison ; "
            "un changement de rôle intra-équipe reste exceptionnel sauf signal direct fort."
        ),
    ),
    RoleSignalSpec(
        code="career_cohesion",
        label="Historique carrière (inter-équipes)",
        category="propagation",
        base_weight=1.10,
        description=(
            "Propagation pondérée entre équipes et saisons d'un même joueur (Passeur et Central très stables, "
            "mobilité modérée entre Pointu et Récep-Attaquant)."
        ),
    ),
    RoleSignalSpec(
        code="incremental_boundary_prior",
        label="A priori historique (calcul incrémental)",
        category="propagation",
        base_weight=0.65,
        description="Injection des croyances carrière externes sur la frontière du sous-graphe incrémental.",
    ),
)

_REGISTRY_BY_CODE: dict[str, RoleSignalSpec] = {spec.code: spec for spec in ROLE_SIGNAL_REGISTRY}


def get_signal_spec(code: str) -> RoleSignalSpec | None:
    """Return the signal specification for ``code`` if registered."""
    return _REGISTRY_BY_CODE.get(code)


def get_signal_registry_summary() -> list[dict[str, Any]]:
    """Return serializable registry metadata for Web API and UI explanations."""
    return [asdict(spec) for spec in ROLE_SIGNAL_REGISTRY]
