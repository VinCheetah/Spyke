"""Competition prestige ranking, level metadata, series grouping, and smart level-axis builder."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from spyke.domain.enums import Division, Echelon


@dataclass(frozen=True, slots=True)
class LevelMeta:
    """Visual and hierarchical metadata for a FFVB competition division."""

    division: str
    label: str
    short: str
    tier: str
    rank: int
    prestige: int
    color: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "division": self.division,
            "label": self.label,
            "short": self.short,
            "tier": self.tier,
            "rank": self.rank,
            "prestige": self.prestige,
            "color": self.color,
        }


LEVEL_META_MAP: dict[Division, LevelMeta] = {
    Division.PRO_A: LevelMeta("PRO A", "Pro A", "Pro A", "pro", 65, 10, "#B45309"),
    Division.PRO_B: LevelMeta("PRO B", "Pro B", "Pro B", "pro", 60, 12, "#C98611"),
    Division.SUPERCOUPE: LevelMeta("SUPERCOUPE", "Supercoupe", "Supercoupe", "pro", 64, 13, "#D97706"),
    Division.COUPE_DE_FRANCE: LevelMeta("COUPE DE FRANCE", "Coupe de France", "CDF", "cdf", 46, 18, "#D94E28"),
    Division.ELITE: LevelMeta("ELITE", "Élite", "Élite", "national", 50, 22, "#1E5EB8"),
    Division.ELITE_AVENIR: LevelMeta("ELITE AVENIR", "Élite Avenir", "Élite Av.", "national", 48, 25, "#2563EB"),
    Division.NATIONALE_1: LevelMeta("NATIONALE 1", "Nationale 1", "N1", "national", 44, 30, "#1D4ED8"),
    Division.NATIONALE_2: LevelMeta("NATIONALE 2", "Nationale 2", "N2", "national", 42, 32, "#2563EB"),
    Division.NATIONALE_3: LevelMeta("NATIONALE 3", "Nationale 3", "N3", "national", 40, 34, "#3B82F6"),
    Division.NATIONALE: LevelMeta("NATIONALE", "Nationale", "Nat.", "national", 41, 36, "#2563EB"),
    Division.COUPE_DE_FRANCE_JEUNES: LevelMeta(
        "COUPE DE FRANCE JEUNES", "Coupe de France Jeunes", "CDF J.", "cdf", 34, 38, "#DC4A23"
    ),
    Division.JEUNES_ELITE: LevelMeta("JEUNES ELITE", "Jeunes Élite", "J. Élite", "jeunes", 30, 42, "#6D28D9"),
    Division.PRE_NATIONALE: LevelMeta("PRE NATIONALE", "Prénationale", "PN", "regional", 32, 46, "#0F766E"),
    Division.REGIONALE_1: LevelMeta("REGIONALE 1", "Régionale 1", "R1", "regional", 28, 50, "#0D9488"),
    Division.REGIONALE: LevelMeta("REGIONALE", "Régionale", "Rég.", "regional", 27, 51, "#0D9488"),
    Division.REGIONALE_2: LevelMeta("REGIONALE 2", "Régionale 2", "R2", "regional", 26, 54, "#14B8A6"),
    Division.REGIONALE_3: LevelMeta("REGIONALE 3", "Régionale 3", "R3", "regional", 24, 56, "#2DD4BF"),
    Division.REGIONALE_4: LevelMeta("REGIONALE 4", "Régionale 4", "R4", "regional", 22, 58, "#5EEAD4"),
    Division.JEUNES_REGIONALE: LevelMeta(
        "JEUNES REGIONALE", "Jeunes Régionale", "J. Rég.", "jeunes", 20, 62, "#7C3AED"
    ),
    Division.PRE_REGIONALE: LevelMeta("PRE REGIONALE", "Pré-Régionale", "PR", "departemental", 18, 66, "#475569"),
    Division.DEPARTEMENTALE_1: LevelMeta(
        "DEPARTEMENTALE 1", "Départementale 1", "D1", "departemental", 16, 70, "#64748B"
    ),
    Division.DEPARTEMENTALE: LevelMeta("DEPARTEMENTALE", "Départementale", "Dép.", "departemental", 15, 71, "#64748B"),
    Division.DEPARTEMENTALE_2: LevelMeta(
        "DEPARTEMENTALE 2", "Départementale 2", "D2", "departemental", 14, 74, "#64748B"
    ),
    Division.DEPARTEMENTALE_3: LevelMeta(
        "DEPARTEMENTALE 3", "Départementale 3", "D3", "departemental", 12, 76, "#94A3B8"
    ),
    Division.DEPARTEMENTALE_4: LevelMeta(
        "DEPARTEMENTALE 4", "Départementale 4", "D4", "departemental", 10, 78, "#94A3B8"
    ),
    Division.JEUNES_DEPARTEMENTALE: LevelMeta(
        "JEUNES DEPARTEMENTALE", "Jeunes Départementale", "J. Dép.", "jeunes", 6, 82, "#8B5CF6"
    ),
    Division.COUPE_DE_FRANCE_BEACH: LevelMeta(
        "COUPE DE FRANCE BEACH", "Coupe de France Beach", "CDF Beach", "cdf", 8, 85, "#D98A0F"
    ),
    Division.COUPE_DE_FRANCE_ASSIS: LevelMeta(
        "COUPE DE FRANCE ASSIS", "Coupe de France Assis", "CDF Assis", "cdf", 8, 86, "#D98A0F"
    ),
    Division.COUPE_DE_FRANCE_SOURD: LevelMeta(
        "COUPE DE FRANCE SOURD", "Coupe de France Sourd", "CDF Sourd", "cdf", 8, 87, "#D98A0F"
    ),
    Division.LOISIR: LevelMeta("LOISIR", "Loisir / Compet'Lib", "Loisir", "loisir", 2, 90, "#78716C"),
    Division.UNKNOWN: LevelMeta("UNKNOWN", "Non classé", "—", "other", 0, 99, "#94A3B8"),
}

_NUMBERED_DEPT = (
    Division.DEPARTEMENTALE_4,
    Division.DEPARTEMENTALE_3,
    Division.DEPARTEMENTALE_2,
    Division.DEPARTEMENTALE_1,
)
_NUMBERED_REG = (
    Division.REGIONALE_4,
    Division.REGIONALE_3,
    Division.REGIONALE_2,
    Division.REGIONALE_1,
)
_NATIONAL_SENIOR_BACKBONE = (
    Division.PRE_NATIONALE,
    Division.NATIONALE_3,
    Division.NATIONALE_2,
    Division.NATIONALE_1,
    Division.ELITE,
    Division.PRO_B,
    Division.PRO_A,
)


def get_level_meta(division: Division | str | None) -> LevelMeta:
    """Return LevelMeta for a Division enum or raw division string."""
    if isinstance(division, Division):
        return LEVEL_META_MAP.get(division, LEVEL_META_MAP[Division.UNKNOWN])
    if division:
        div_up = str(division).strip().upper()
        for member in Division:
            if member.value.upper() == div_up or member.name.upper() == div_up:
                return LEVEL_META_MAP.get(member, LEVEL_META_MAP[Division.UNKNOWN])
    return LEVEL_META_MAP[Division.UNKNOWN]


def _parse_division(raw: Division | str | None) -> Division:
    if isinstance(raw, Division):
        return raw
    if raw:
        up = str(raw).strip().upper()
        for member in Division:
            if member.value.upper() == up or member.name.upper() == up:
                return member
    return Division.UNKNOWN


def build_smart_level_ladder(
    played_divisions: Iterable[Division | str],
    *,
    league_divisions: Iterable[Division | str] | None = None,
) -> list[dict[str, Any]]:
    """Build the meaningful Y-axis levels between a person's min and max played divisions.

    Rules:
    - Always includes every level the person actually played in.
    - Never extends outside [min_rank, max_rank].
    - Fills intermediate numbered steps only when relevant (e.g. if played D2 and higher,
      shows D1; if played generic REGIONALE and PRE NATIONALE without R1/R2, does NOT
      invent R1/R2).
    - Youth, cup, and loisir tiers appear only when actually played.
    """
    played: set[Division] = {_parse_division(d) for d in played_divisions}
    played.discard(Division.UNKNOWN)
    if not played:
        return []

    league_divs: set[Division] | None = (
        {_parse_division(d) for d in league_divisions} - {Division.UNKNOWN} if league_divisions is not None else None
    )

    ranks = {d: get_level_meta(d).rank for d in played}
    min_rank = min(ranks.values())
    max_rank = max(ranks.values())

    included: set[Division] = set(played)
    has_numbered_d = any(d in played for d in _NUMBERED_DEPT)
    has_generic_d = Division.DEPARTEMENTALE in played
    has_numbered_r = any(d in played for d in _NUMBERED_REG)
    has_generic_r = Division.REGIONALE in played

    # 1. Departmental intermediate rungs (only if numbered departmental is used)
    if has_numbered_d:
        min_d_rank = min(get_level_meta(d).rank for d in played if d in _NUMBERED_DEPT)
        for d in _NUMBERED_DEPT:
            r = get_level_meta(d).rank
            if min_d_rank < r < max_rank and (
                league_divs is None or d in league_divs or d in (Division.DEPARTEMENTALE_1, Division.DEPARTEMENTALE_2)
            ):
                included.add(d)

    # 2. Pre-Regionale bridge
    pr_rank = get_level_meta(Division.PRE_REGIONALE).rank
    if min_rank < pr_rank < max_rank and (
        league_divs is None or Division.PRE_REGIONALE in league_divs or has_numbered_d
    ):
        included.add(Division.PRE_REGIONALE)

    # 3. Regional intermediate rungs
    if has_generic_r and not has_numbered_r:
        # League uses unnumbered REGIONALE: never inject R1..R4
        pass
    elif has_numbered_r:
        min_r_rank = min(get_level_meta(d).rank for d in played if d in _NUMBERED_REG)
        for d in _NUMBERED_REG:
            r = get_level_meta(d).rank
            if min_r_rank < r < max_rank and (league_divs is None or d in league_divs or d == Division.REGIONALE_1):
                included.add(d)
    else:
        # Player jumped across regional (e.g. D1/PR -> PN) without playing regional
        reg_low, reg_high = 22, 28
        if min_rank < reg_low and max_rank > reg_high:
            if league_divs and any(d in league_divs for d in _NUMBERED_REG) and Division.REGIONALE not in league_divs:
                for d in _NUMBERED_REG:
                    if d in league_divs:
                        included.add(d)
            elif (league_divs and Division.REGIONALE in league_divs) or (not has_generic_d and not has_numbered_d):
                included.add(Division.REGIONALE)

    # 4. Pre-Nationale & National senior backbone
    has_generic_nat = Division.NATIONALE in played and not any(
        d in played for d in (Division.NATIONALE_1, Division.NATIONALE_2, Division.NATIONALE_3)
    )
    for d in _NATIONAL_SENIOR_BACKBONE:
        if has_generic_nat and d in (Division.NATIONALE_1, Division.NATIONALE_2, Division.NATIONALE_3):
            continue
        r = get_level_meta(d).rank
        if min_rank < r < max_rank:
            included.add(d)

    ordered = sorted(included, key=lambda d: (get_level_meta(d).rank, d.value))
    return [get_level_meta(d).to_dict() for d in ordered]


def _youth_age_order(name_upper: str) -> int:
    if "M21" in name_upper or "M20" in name_upper:
        return 1
    if "M18" in name_upper or "M17" in name_upper:
        return 2
    if "M15" in name_upper:
        return 3
    if "M13" in name_upper:
        return 4
    if "M11" in name_upper:
        return 5
    return 6


def _gender_order(name_upper: str) -> int:
    if "FEM" in name_upper or "FILLES" in name_upper or name_upper.endswith("F"):
        return 1
    if "MASC" in name_upper or "GARCON" in name_upper or name_upper.endswith("M"):
        return 0
    return 2


def competition_prestige_key(
    name: str,
    divisions: list[str] | set[str],
    echelon: Echelon | str | None,
    organizer_code: str = "",
) -> tuple[int, int, int, str]:
    """Compute a prestige sort key so top competitions (Pro, CDF, National, CDF Jeunes) come first."""
    up = (name or "").upper()
    if "TEST" in up or up.startswith(("TSA ", "TSB ", "TST ")):
        return (999, 99, 9, up)

    best_div_rank = 99
    for raw_d in divisions:
        meta = get_level_meta(raw_d)
        rank = meta.prestige
        # Distinguish CDF Pro > CDF Fédérale > CDF Masters
        if meta.division == "COUPE DE FRANCE":
            if organizer_code == "ACJEUNES" or any(
                tok in up for tok in ("M21", "M20", "M18", "M17", "M15", "M13", "M11", "JEUNE")
            ):
                rank = 38
            elif "PRO" in up:
                rank = 14
            elif "FEDERALE" in up or "FÉDÉRALE" in up:
                rank = 16
            elif "MASTER" in up or "VETERAN" in up:
                rank = 84
        best_div_rank = min(best_div_rank, rank)

    if best_div_rank == 99:
        ech_str = echelon.value if isinstance(echelon, Echelon) else str(echelon or "")
        if "SUPERCOUPE" in up:
            best_div_rank = 13
        elif organizer_code == "AALNV":
            if (
                up.startswith("D2")
                or "2EME DIVISION" in up
                or "PRO B" in up
                or "VOLSTAR MASCULINE 2" in up
                or "LBM" in up
            ):
                best_div_rank = 12
            elif (
                up.startswith("D1")
                or "1ERE DIVISION" in up
                or "PRO A" in up
                or "LAM" in up
                or "LAF" in up
                or "VOLSTAR" in up
                or "ALTERNA" in up
                or "SAFORELLE" in up
            ):
                best_div_rank = 10
            else:
                best_div_rank = 13
        elif "COUPE DE FRANCE" in up and ("M21" in up or "M18" in up or "M15" in up or "M13" in up or "M11" in up):
            best_div_rank = 38
        elif "VOLLEYADES" in up or "INTERP" in up:
            best_div_rank = 40
        elif ech_str == "NATIONAL":
            best_div_rank = 37
        elif ech_str == "REGIONAL":
            best_div_rank = 55
        elif ech_str == "DEPARTEMENTAL":
            best_div_rank = 75

    sub_rank = 0
    if best_div_rank == 38:
        # Coupes de France Jeunes: Coupe before Challenge, then M21 -> M18 -> M15 -> M13 -> M11
        kind_sub = 0 if "COUPE" in up else (10 if "CHALLENGE" in up else 20)
        sub_rank = kind_sub + _youth_age_order(up)
    elif best_div_rank == 10:
        sub_rank = 0 if ("SPIKELIGUE" in up or "ALTERNA" in up or "D1M" in up or "LAM" in up) else 1
    elif "PLAYOFF" in up:
        sub_rank = 1

    return (best_div_rank, sub_rank, _gender_order(up), up)


_PREFIX_CODE_RE = re.compile(r"^[A-Z0-9]{2,4}\s*-\s*")
_POULE_SUFFIX_RE = re.compile(r"\s*[-–]?\s*\b(?:POULE|PHASE\s+FINALE|PHASES\s+FINALES)\b.*$", re.IGNORECASE)

_ACJEUNES_PREFIX_TITLES: dict[str, str] = {
    "PF": "COUPE DE FRANCE M11 FEMININ",
    "PM": "COUPE DE FRANCE M11 MASCULIN",
    "BF": "COUPE DE FRANCE M13 FEMININ",
    "BG": "COUPE DE FRANCE M13 FEMININ",
    "BH": "COUPE DE FRANCE M13 FEMININ",
    "BM": "COUPE DE FRANCE M13 MASCULIN",
    "BX": "COUPE DE FRANCE M13 MASCULIN",
    "BY": "COUPE DE FRANCE M13 MASCULIN",
    "MF": "COUPE DE FRANCE M15 FEMININ",
    "MG": "COUPE DE FRANCE M15 FEMININ",
    "MH": "COUPE DE FRANCE M15 FEMININ",
    "MM": "COUPE DE FRANCE M15 MASCULIN",
    "MX": "COUPE DE FRANCE M15 MASCULIN",
    "CF": "COUPE DE FRANCE M18 FEMININ",
    "CG": "COUPE DE FRANCE M18 FEMININ",
    "CH": "COUPE DE FRANCE M18 FEMININ",
    "CI": "COUPE DE FRANCE M18 FEMININ",
    "CM": "COUPE DE FRANCE M18 MASCULIN",
    "CX": "COUPE DE FRANCE M18 MASCULIN",
    "CY": "COUPE DE FRANCE M18 MASCULIN",
    "JF": "COUPE DE FRANCE M21 FEMININ",
    "JG": "COUPE DE FRANCE M21 FEMININ",
    "JM": "COUPE DE FRANCE M21 MASCULIN",
    "JX": "COUPE DE FRANCE M21 MASCULIN",
    "RF": "CHALLENGE DE FRANCE M18 FEMININ",
    "RG": "CHALLENGE DE FRANCE M18 FEMININ",
    "RM": "CHALLENGE DE FRANCE M18 MASCULIN",
    "RX": "CHALLENGE DE FRANCE M18 MASCULIN",
    "NF": "CHALLENGE DE FRANCE M15 FEMININ",
    "NM": "CHALLENGE DE FRANCE M15 MASCULIN",
    "VF": "VOLLEYADES M13 FEMININ",
    "MV": "VOLLEYADES M13 FEMININ",
    "VM": "VOLLEYADES M13 MASCULIN",
    "YF": "VOLLEYADES M15 FEMININ",
    "VY": "VOLLEYADES M15 FEMININ",
    "YM": "VOLLEYADES M15 MASCULIN",
}

_SERIES_TITLE_PREFIXES: dict[str, tuple[str, ...]] = {}
for _p2, _t_canon in _ACJEUNES_PREFIX_TITLES.items():
    _SERIES_TITLE_PREFIXES.setdefault(_t_canon, ())
    _SERIES_TITLE_PREFIXES[_t_canon] = (*_SERIES_TITLE_PREFIXES[_t_canon], _p2)


def acjeunes_series_title_for_pool_code(pool_code: str | None) -> str | None:
    """Return the canonical ACJEUNES competition title for a 3-letter pool code (e.g. PFI -> M11 F)."""
    if not pool_code or len(pool_code.strip()) < 2:
        return None
    return _ACJEUNES_PREFIX_TITLES.get(pool_code.strip().upper()[:2])


def acjeunes_prefixes_for_series_title(series_title: str | None) -> tuple[str, ...]:
    """Return all 2-letter ACJEUNES pool prefixes belonging to ``series_title``."""
    if not series_title:
        return ()
    up = " ".join(series_title.upper().split())
    return _SERIES_TITLE_PREFIXES.get(up, ())


def extract_competition_series(
    name: str,
    organizer_code: str,
    season_code: str,
    *,
    divisions: list[str] | set[str] | None = None,
    pool_codes: Iterable[str] | None = None,
) -> tuple[str | None, str | None]:
    """Identify when multiple FFVB competition rows represent pools of one tournament series.

    Particularly useful for Coupes de France Jeunes (ACJEUNES), where FFVB splits
    ``BFA - COUPE DE FRANCE M13 FEMININ POULE A``, ``BFB - ... POULE B``,
    ``PFI - POULE I - Places 1 à 16`` into separate competition rows.
    """
    up = " ".join((name or "").upper().split())
    divs = {str(d).upper() for d in (divisions or [])}
    is_cdf_jeunes = (
        organizer_code == "ACJEUNES"
        or "COUPE DE FRANCE JEUNES" in divs
        or ("COUPE DE FRANCE" in up and any(k in up for k in ("M21", "M18", "M15", "M13", "M11")))
        or ("CHALLENGE DE FRANCE" in up and any(k in up for k in ("M21", "M18", "M15", "M13", "M11")))
        or "VOLLEYADES" in up
    )
    if not is_cdf_jeunes:
        return None, None

    prefix_match = re.match(r"^([A-Z0-9]{2,4})\s*-\s*", up)
    lead_code = prefix_match.group(1) if prefix_match else None

    cleaned = _PREFIX_CODE_RE.sub("", up).strip()
    cleaned = _POULE_SUFFIX_RE.sub("", cleaned).strip(" -–")

    # Normalize Volleyades variants (e.g. "VOLLEYADES FEM. - POULE A", "VOLLEYADES M13 FEM. - 1ER TOUR")
    if "VOLLEYADES" in cleaned:
        cleaned = re.sub(r"\bCREDIT\s+MUTUEL\b", "", cleaned)
        cleaned = re.sub(r"\b(?:1ER|2EME|2E)\s+TOUR\b", "", cleaned)
        cleaned = re.sub(r"\b20\d{2}\b", "", cleaned)
        cleaned = re.sub(r"\bFEM\.?\b", "FEMININ", cleaned)
        cleaned = re.sub(r"\bMASC\.?\b", "MASCULIN", cleaned)
        cleaned = " ".join(cleaned.split()).strip(" -–")

    has_explicit_title = any(k in cleaned for k in ("COUPE DE FRANCE", "CHALLENGE DE FRANCE", "VOLLEYADES"))
    if (
        organizer_code == "ACJEUNES"
        and not has_explicit_title
        or organizer_code == "ACJEUNES"
        and "VOLLEYADES" in cleaned
    ):
        for cand_code in [lead_code, *(list(pool_codes or ()))]:
            if mapped := acjeunes_series_title_for_pool_code(cand_code):
                cleaned = mapped
                break

    if not cleaned:
        cleaned = up
    key = f"{organizer_code}|{season_code}|{cleaned}"
    return key, cleaned
