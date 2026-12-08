"""
Résolution des classifications sportives et hiérarchie exhaustive des niveaux de volley-ball FFVB.

Couvre :
- Format de jeu (6x6, 4x4, 3x3, 2x2)
- Variante de jeu (Standard, Sourd, Assis, Beach)
- Genre (Masculin, Féminin, Mixte)
- Catégorie d'âge (Senior, M21, M18, M15, M13, M11, Jeunes, Vétéran)
- Division sportive (Pro A/B, Elite, N1..N3, Coupe de France, Prénat, R1..R4, Préreg, D1..D4, Loisir...)
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from spyke.domain.entities.organisation import Entity
from spyke.domain.enums import Category, Division, Echelon, Gender, PlayFormat, PlayVariant
from spyke.domain.rules.categorisation import is_youth_category, normalize_text_upper

_RE_LOISIR = re.compile(
    r"\b(?:LOISIRS?|COMPET\s*['’]?\s*(?:LIB(?:RE)?|FUN|MOUV)['’]?|DETENTE|CORPO)\b"
)
_RE_EXPLICIT_FORMAT = re.compile(r"(?:^|[^0-9])([2346])\s*(?:[xX*/vV]|CONTRE)\s*\1\b")


@dataclass(frozen=True)
class CompetitionInfo:
    """Structure descriptive et sportive complète du niveau d'une compétition/poule/équipe."""

    division: Division
    format: PlayFormat = PlayFormat.SIX_VS_SIX
    variant: PlayVariant = PlayVariant.STANDARD
    gender: Gender = Gender.MIXTE
    category: Category = Category.SENIOR
    sets_to_win: int | None = None
    points_per_set: int | None = None
    tiebreak_points: int | None = None


def determine_gender(
    competition_name: str,
    pool_name: str,
    pool_code: str,
    raw_gender: str | None = None,
) -> Gender:
    """Détermine le genre d'une compétition ou poule à partir de son libellé, code et métadonnée FDME."""
    text = normalize_text_upper(f"{competition_name} {pool_name}")
    code = pool_code.strip().upper()

    has_fem = bool(re.search(r"\b(?:FEMININ(?:E|ES|S)?|FEM|FILLES?|M(?:11|13|15|17|18|20|21)F|M[12]F)\b", text))
    has_masc = bool(re.search(r"\b(?:MASCULIN(?:E|ES|S)?|MASC|GARCONS?|M(?:11|13|15|17|18|20|21)M|M[12]M)\b", text))

    if raw_gender:
        up = normalize_text_upper(raw_gender)
        if "FEM" in up or up == "F":
            return Gender.FEMININ
        if "MASC" in up or up == "M":
            return Gender.MASCULIN
        if "MIX" in up or up == "X":
            # Certains exports FDME mettent MIXTE par défaut alors que le libellé est explicitement F ou M
            if has_fem and not has_masc:
                return Gender.FEMININ
            if has_masc and not has_fem:
                return Gender.MASCULIN
            return Gender.MIXTE

    if _RE_LOISIR.search(text) or re.search(r"\bMIXTES?\b", text):
        # Exception: explicit feminine/masculine pool inside loisir/competfun (e.g. LFA COMPETFUN 4X4 FEMININ)
        if has_fem and not has_masc:
            return Gender.FEMININ
        if has_masc and not has_fem:
            return Gender.MASCULIN
        return Gender.MIXTE

    if has_fem and has_masc:
        return Gender.MIXTE
    if has_fem:
        return Gender.FEMININ
    if has_masc:
        return Gender.MASCULIN

    if code in {"SCF", "D1F", "D2F", "LAF", "LBF", "FAZ", "FBZ", "SPS"}:
        return Gender.FEMININ
    if code in {"SCM", "D1M", "D2M", "LAM", "LBM", "PAZ", "PBZ", "MSL"}:
        return Gender.MASCULIN

    # Fallback par convention de code FFVB (sans confondre la lettre de poule 'F' en 3ème position)
    if len(code) >= 2:
        if code.startswith(("BM", "M3")):
            return Gender.MIXTE
        if code.startswith(("BF", "MF", "CF", "JF", "PF", "RF", "SF", "NF", "EF", "LF", "8F", "VF", "YF")):
            return Gender.FEMININ
        if code.startswith(("CM", "MM", "JM", "PM", "RM", "SM", "NM", "EM", "LM", "8M", "VM", "YM")):
            return Gender.MASCULIN
        is_senior_3 = (
            len(code) >= 3 and code[0] in {"P", "R", "D", "N", "E"} and code[1] in {"1", "2", "3", "4", "N", "R"}
        )
        if re.fullmatch(r"\d+[A-Z]*F", code) or (is_senior_3 and code[2] == "F"):
            return Gender.FEMININ
        if re.fullmatch(r"\d+[A-Z]*M", code) or (is_senior_3 and code[2] == "M"):
            return Gender.MASCULIN
        if code[1] == "F":
            return Gender.FEMININ
        if code[1] == "M":
            return Gender.MASCULIN
    return Gender.MIXTE


def _category_from_text(text: str) -> Category | None:
    if re.search(r"\b(?:M11[MFX]?|POUSSIN(?:S|ES)?)\b", text):
        return Category.M11
    if re.search(r"\b(?:M12[MFX]?|M13[MFX]?|BENJAMIN(?:S|ES)?)\b", text):
        return Category.M13
    if re.search(r"\b(?:M15[MFX]?|MINIME(?:S)?)\b", text):
        return Category.M15
    if re.search(r"\b(?:M17[MFX]?|M18[MFX]?|CADET(?:S|TES)?)\b", text) and not re.search(r"\bM2[01][MFX]?\b", text):
        return Category.M18
    if re.search(r"\b(?:M20[MFX]?|M21[MFX]?|JUNIOR(?:S)?|ESPOIR(?:S)?)\b", text):
        return Category.M21
    if re.search(r"\b(?:VETERAN(?:S|ES)?|MASTERS?)\b", text):
        return Category.VETERAN
    if re.search(r"\bJEUNES?\b", text):
        return Category.JEUNES
    if re.search(r"\bSENIOR(?:S|ES)?\b", text):
        return Category.SENIOR
    return None


def _parse_raw_category(raw_category: str) -> Category | None:
    up = normalize_text_upper(raw_category)
    for cat in Category:
        if cat.value == up:
            return cat
    # Compound FFVB header values like 'M15+M13' -> pick the oldest youth category listed
    parts = [p.strip() for p in re.split(r"[+/,&]", up) if p.strip()]
    for part in parts:
        if (parsed := _category_from_text(part)) is not None:
            return parsed
    return _category_from_text(up)


def determine_category(
    competition_name: str,
    pool_name: str,
    pool_code: str,
    raw_category: str | None = None,
    *,
    entity_code: str | None = None,
) -> Category:
    """Détermine la catégorie d'âge FFVB d'une compétition ou poule."""
    text = normalize_text_upper(f"{competition_name} {pool_name}")
    text_cat = _category_from_text(text)
    code = pool_code.strip().upper()
    ent_up = (entity_code or "").strip().upper()

    if ent_up == "ACJEUNES":
        if code.startswith(("PF", "PM")):
            return Category.M11
        if code.startswith(("BF", "BG", "BH", "BM", "BX", "BY", "VF", "VM")):
            return Category.M13
        if code.startswith(("MF", "MG", "MH", "MM", "MX", "NF", "NM", "YF", "YM")):
            return Category.M15
        if code.startswith(("CF", "CG", "CH", "CI", "CM", "CX", "CY", "RF", "RG", "RM", "RX")):
            return Category.M18
        if code.startswith(("JF", "JG", "JM", "JX")):
            return Category.M21

    is_loisir_ctx = ent_up == "ACOMPETL" or bool(_RE_LOISIR.search(text))

    if raw_category:
        parsed_raw = _parse_raw_category(raw_category)
        if parsed_raw is not None:
            # Certains tournois jeunes (ex: TID M12) ont 'SENIOR' par défaut sur la FDME FFVB :
            # si le libellé mentionne explicitement une catégorie jeune/vétéran, on la conserve.
            if (
                parsed_raw == Category.SENIOR
                and text_cat is not None
                and text_cat not in {Category.SENIOR, Category.JEUNES}
            ):
                return text_cat
            # En Compet'Lib / Loisir ou coupes explicitement "SENIORS", la FDME indique parfois M21 par défaut.
            if parsed_raw == Category.M21 and (
                text_cat == Category.SENIOR or (is_loisir_ctx and text_cat is None)
            ):
                return Category.SENIOR
            return parsed_raw

    if text_cat is not None:
        return text_cat

    # Code FFVB heuristics (3 chars)
    if code.startswith(("PM", "PF", "RM", "RF", "SM", "SF", "NM", "NF", "EM", "EF", "CL", "LC", "LM", "LF")):
        return Category.SENIOR
    if code.startswith(("BM", "BF", "M3")):
        return Category.M13
    if code.startswith(("MM", "MF")):
        return Category.M15
    if code.startswith(("CM", "CF", "8M", "8F")):
        return Category.M18
    if code.startswith(("JM", "JF")):
        return Category.M21
    return Category.SENIOR


def default_match_format(
    *,
    division: Division,
    category: Category,
    play_variant: PlayVariant,
    echelon: Echelon,
    clean_text: str = "",
) -> tuple[int | None, int | None, int | None]:
    """Return default ``(sets_to_win, points_per_set, tiebreak_points)`` from FFVB rules & text hints."""
    explicit_sets: int | None = None
    if m_sets := re.search(r"\b([123])\s*SETS?\s*GAGNANTS?\b", clean_text):
        explicit_sets = int(m_sets.group(1))
    elif re.search(r"\b2\s*/\s*3\s*SETS?\b", clean_text):
        explicit_sets = 2
    elif re.search(r"\b3\s*/\s*5\s*SETS?\b", clean_text):
        explicit_sets = 3

    explicit_pts: int | None = None
    if m_pts := re.search(r"\b(?:EN|SETS?\s*(?:DE|EN)?)\s*(15|18|20|21|25)\s*(?:PTS?|POINTS?)\b", clean_text):
        explicit_pts = int(m_pts.group(1))

    if play_variant == PlayVariant.BEACH:
        return explicit_sets or 2, explicit_pts or 21, 15

    if division == Division.COUPE_DE_FRANCE_JEUNES:
        if category == Category.M11:
            return explicit_sets or 2, explicit_pts or 21, 12
        return explicit_sets or 2, explicit_pts or 25, 15

    if category == Category.VETERAN and division == Division.COUPE_DE_FRANCE:
        return explicit_sets or 2, explicit_pts or 25, 15

    if division == Division.LOISIR and echelon == Echelon.NATIONAL:
        return explicit_sets or 2, explicit_pts or 25, 15

    if division in {
        Division.PRO_A,
        Division.PRO_B,
        Division.SUPERCOUPE,
        Division.ELITE,
        Division.ELITE_AVENIR,
        Division.NATIONALE_1,
        Division.NATIONALE_2,
        Division.NATIONALE_3,
        Division.NATIONALE,
        Division.COUPE_DE_FRANCE,
        Division.PRE_NATIONALE,
        Division.REGIONALE_1,
        Division.REGIONALE_2,
        Division.REGIONALE_3,
        Division.REGIONALE_4,
        Division.REGIONALE,
        Division.PRE_REGIONALE,
        Division.DEPARTEMENTALE_1,
        Division.DEPARTEMENTALE_2,
        Division.DEPARTEMENTALE_3,
        Division.DEPARTEMENTALE_4,
        Division.DEPARTEMENTALE,
    } or category == Category.SENIOR:
        return explicit_sets or 3, explicit_pts or 25, 15

    if category == Category.M11:
        return explicit_sets or 2, explicit_pts or 21, 12 if (explicit_sets or 2) > 1 else None
    if category in (Category.M13, Category.M15):
        return explicit_sets or 2, explicit_pts or 25, 15
    if category in (Category.M18, Category.M21):
        # Jeunes M18/M21 peuvent se jouer en 2 ou 3 sets gagnants selon la ligue/comité
        return explicit_sets or (3 if division == Division.JEUNES_ELITE else None), explicit_pts or 25, 15
    return explicit_sets, explicit_pts, None


def infer_pool_match_format(
    *,
    base_format: PlayFormat,
    base_sets_to_win: int | None,
    base_points_per_set: int | None,
    base_tiebreak_points: int | None,
    match_scores: Sequence[tuple[int | None, int | None, Sequence[tuple[int, int, int]]]],
    max_fdme_starters: int | None = None,
    has_explicit_play_format: bool = False,
) -> tuple[PlayFormat, int | None, int | None, int | None]:
    """Refine ``(play_format, sets_to_win, points_per_set, tiebreak_points)`` from observed matches."""
    play_format = base_format
    if not has_explicit_play_format and max_fdme_starters in (2, 3, 4):
        starter_map = {
            2: PlayFormat.TWO_VS_TWO,
            3: PlayFormat.THREE_VS_THREE,
            4: PlayFormat.FOUR_VS_FOUR,
        }
        play_format = starter_map[max_fdme_starters]

    win_set_counts: Counter[int] = Counter()
    for hs, as_, sets_list in match_scores:
        if not sets_list:
            continue
        if hs is not None and as_ is not None and max(hs, as_) in (1, 2, 3):
            win_set_counts[max(hs, as_)] += 1

    sets_to_win = base_sets_to_win
    if win_set_counts:
        # Dominant number of winning sets among played matches with set scores
        sets_to_win = win_set_counts.most_common(1)[0][0]

    standard_reg_targets = {15, 18, 20, 21, 25}
    standard_tb_targets = {10, 12, 15}
    reg_non_deuce: Counter[int] = Counter()
    reg_all: Counter[int] = Counter()
    tb_non_deuce: Counter[int] = Counter()
    tb_all: Counter[int] = Counter()

    eff_stw = sets_to_win or 3
    deciding_num = 2 * eff_stw - 1 if eff_stw > 1 else None

    for _hs, _as, sets_list in match_scores:
        for num, sh, sa in sets_list:
            w = max(sh, sa)
            loser_pts = min(sh, sa)
            if w <= 0:
                continue
            is_deciding = deciding_num is not None and num == deciding_num
            if is_deciding:
                tb_all[w] += 1
                if w - loser_pts > 2 or (w - loser_pts >= 2 and w in standard_tb_targets):
                    tb_non_deuce[w] += 1
            elif deciding_num is None or num < deciding_num:
                reg_all[w] += 1
                if w - loser_pts > 2 or (w - loser_pts >= 2 and w in standard_reg_targets):
                    reg_non_deuce[w] += 1

    points_per_set = base_points_per_set
    if reg_non_deuce:
        points_per_set = reg_non_deuce.most_common(1)[0][0]
    elif base_points_per_set is None and reg_all:
        points_per_set = reg_all.most_common(1)[0][0]

    tiebreak_points: int | None = None
    if sets_to_win == 1:
        tiebreak_points = None
    elif tb_non_deuce:
        tiebreak_points = tb_non_deuce.most_common(1)[0][0]
    elif base_tiebreak_points is not None:
        tiebreak_points = base_tiebreak_points
    elif tb_all:
        cand_tb = tb_all.most_common(1)[0][0]
        tiebreak_points = cand_tb if cand_tb in standard_tb_targets else 15
    else:
        if points_per_set is not None and sets_to_win in (2, 3):
            tiebreak_points = 12 if points_per_set == 21 else 15

    return play_format, sets_to_win, points_per_set, tiebreak_points


def format_match_format_label(
    play_format: PlayFormat | str | None,
    sets_to_win: int | None,
    points_per_set: int | None,
    tiebreak_points: int | None,
) -> str:
    """Format a concise match format string, omitting standard 6×6 / 3-set / 25-pt (TB 15) defaults."""
    parts: list[str] = []
    pf_val = play_format.value if isinstance(play_format, PlayFormat) else str(play_format or "")
    pf_clean = pf_val.strip().lower().replace("×", "x")
    if pf_val and pf_clean != "6x6":
        parts.append(pf_val.replace("x", "×"))
    if sets_to_win == 1:
        parts.append("1 set")
    elif sets_to_win is not None and sets_to_win != 3:
        parts.append(f"{sets_to_win} sets gagnants")
    if points_per_set is not None:
        is_std_tb = tiebreak_points is None or tiebreak_points == 15
        if points_per_set != 25:
            if sets_to_win and sets_to_win > 1 and tiebreak_points is not None:
                parts.append(f"{points_per_set} pts (TB {tiebreak_points})")
            else:
                parts.append(f"{points_per_set} pts")
        elif sets_to_win and sets_to_win > 1 and not is_std_tb:
            parts.append(f"TB {tiebreak_points} pts")
    return " · ".join(parts)


def determine_competition_info(
    league: Entity | Echelon,
    categorie: Category,
    competition_name: str,
    competition_group_name: str,
    poule_code: str,
    *,
    raw_gender: str | None = None,
    entity_code: str | None = None,
) -> CompetitionInfo:
    """Détermine la classification complète d'une compétition/poule FFVB."""
    play_format = PlayFormat.SIX_VS_SIX
    play_variant = PlayVariant.STANDARD
    division: Division = Division.UNKNOWN

    if isinstance(league, Echelon):
        entity = (entity_code or "").upper()
        echelon = league
    else:
        entity = league.code.upper()
        echelon = league.echelon

    code_up = poule_code.strip().upper()
    is_youth: bool = is_youth_category(categorie)
    gender = determine_gender(competition_group_name, competition_name, poule_code, raw_gender=raw_gender)

    parts = [competition_name, competition_group_name, poule_code]
    full_text = normalize_text_upper(" ".join(str(p) for p in parts if p))

    has_explicit_format = False
    if m_fmt := _RE_EXPLICIT_FORMAT.search(full_text):
        has_explicit_format = True
        dim = m_fmt.group(1)
        if dim == "4":
            play_format = PlayFormat.FOUR_VS_FOUR
        elif dim == "3":
            play_format = PlayFormat.THREE_VS_THREE
        elif dim == "2":
            play_format = PlayFormat.TWO_VS_TWO

    if entity == "ADPVA" or "ASSIS" in full_text or "VOLLEYASSIS" in full_text:
        play_variant = PlayVariant.ASSIS
    elif entity == "ADPV" or "SOURD" in full_text or "VOLLEYSOURD" in full_text:
        play_variant = PlayVariant.SOURD
    elif entity == "AVBEACH" or "BEACH" in full_text:
        play_variant = PlayVariant.BEACH
        if not has_explicit_format:
            play_format = PlayFormat.TWO_VS_TWO

    # Neutraliser les formats de jeu (4x4, 4/4, 4*4, etc.) pour ne pas fausser la détection
    clean_text = _RE_EXPLICIT_FORMAT.sub(" ", full_text)

    is_loisir = entity == "ACOMPETL" or bool(_RE_LOISIR.search(clean_text))

    is_prereg = bool(
        re.search(r"\b(PRE\s*-?\s*REG(?:IONAL(?:E|AUX|ES?)?)?|PREREG|PRM|PRF)\b", clean_text)
        or re.search(r"\bACCESSION\s+(?:A\s+LA\s+)?REGIONAL(?:E|AUX|ES?)?\b", clean_text)
        or code_up.startswith(("PRM", "PRF", "PR"))
    )

    if is_loisir:
        division = Division.LOISIR
    elif echelon == Echelon.DEPARTEMENTAL:
        if is_youth:
            division = Division.JEUNES_DEPARTEMENTALE
        elif (
            is_prereg
            or re.search(r"\bACCESSION\s+PREREGIONAL(?:E|AUX|ES?)?\b", clean_text)
            or re.search(r"\bMONTEE\s+REGION\b", clean_text)
        ):
            division = Division.PRE_REGIONALE
        elif re.search(r"\b(DEPARTEMENTALE?\s*1|D1|D1[MF]|DIVISION\s*1)\b", clean_text):
            division = Division.DEPARTEMENTALE_1
        elif re.search(r"\b(DEPARTEMENTALE?\s*2|D2|D2[MF]|DIVISION\s*2)\b", clean_text):
            division = Division.DEPARTEMENTALE_2
        elif re.search(r"\b(DEPARTEMENTALE?\s*3|D3|D3[MF]|DIVISION\s*3)\b", clean_text):
            division = Division.DEPARTEMENTALE_3
        elif re.search(r"\b(DEPARTEMENTALE?\s*4|D4|D4[MF]|DIVISION\s*4)\b", clean_text):
            division = Division.DEPARTEMENTALE_4
        else:
            division = Division.DEPARTEMENTALE

    elif echelon == Echelon.REGIONAL:
        if is_youth:
            if re.search(r"\b(ELITE|ÉLITE)\b", clean_text):
                division = Division.JEUNES_ELITE
            else:
                division = Division.JEUNES_REGIONALE
        elif is_prereg:
            division = Division.PRE_REGIONALE
        elif re.search(
            r"\b(PRE\s*-?\s*NAT(?:IONAL(?:E|AUX|ES?)?)?|PRE_?NAT|PRENAT|PNM|PNF|PM[A-Z]|PF[A-Z])\b",
            clean_text,
        ):
            division = Division.PRE_NATIONALE
        elif re.search(r"\b(REGIONALE?\s*1|R1|R1[MF])\b", clean_text):
            division = Division.REGIONALE_1
        elif re.search(r"\b(REGIONALE?\s*2|R2|R2[MF])\b", clean_text):
            division = Division.REGIONALE_2
        elif re.search(r"\b(REGIONALE?\s*3|R3|R3[MF])\b", clean_text):
            division = Division.REGIONALE_3
        elif re.search(r"\b(REGIONALE?\s*4|R4|R4[MF])\b", clean_text):
            division = Division.REGIONALE_4
        else:
            division = Division.REGIONALE

    elif echelon == Echelon.NATIONAL:
        is_test_pool = code_up in {"TSA", "TSB", "TST"} or "TEST POULE" in clean_text
        is_supercoupe = "SUPERCOUPE" in clean_text or code_up in {"SCF", "SCM", "SUP"}
        is_cdf = (
            "COUPE DE FRANCE" in clean_text
            or bool(re.search(r"\bCDF\b", clean_text))
            or entity in ("ACJEUNES", "APVA", "ADPVA")
        )
        if is_test_pool:
            division = Division.UNKNOWN
        elif is_supercoupe:
            division = Division.SUPERCOUPE
        elif is_cdf:
            if play_variant == PlayVariant.ASSIS:
                division = Division.COUPE_DE_FRANCE_ASSIS
            elif play_variant == PlayVariant.SOURD:
                division = Division.COUPE_DE_FRANCE_SOURD
            elif play_variant == PlayVariant.BEACH:
                division = Division.COUPE_DE_FRANCE_BEACH
            elif is_youth:
                division = Division.COUPE_DE_FRANCE_JEUNES
            else:
                division = Division.COUPE_DE_FRANCE
        elif entity == "AALNV" or re.search(
            r"\b(VOLSTAR|SPIKELIGUE|MARMARA|SAFORELLE|POWER\s*6|PRO\s*[AB]|LIGUE\s*[AB])\b",
            clean_text,
        ):
            if (
                re.search(
                    r"\b(PRO\s*B|LIGUE\s*B|LBM|LBF|VOLSTAR\s+(?:MASCULINE|FEMININE)\s+2|D2[MF]?|2EME\s+DIVISION)\b",
                    clean_text,
                )
                or code_up in {"LBM", "LBF", "D2M", "D2F", "PBZ", "FBZ"}
            ):
                division = Division.PRO_B
            elif (
                re.search(
                    r"\b(PRO\s*A|LIGUE\s*A|LAM|LAF|MARMARA|SPIKELIGUE|SAFORELLE|POWER\s*6|ALTERNA|VOLSTAR|D1[MF]?|1ERE\s+DIVISION)\b",
                    clean_text,
                )
                or code_up in {"LAM", "LAF", "MSL", "SPS", "D1M", "D1F", "PAZ", "FAZ"}
            ):
                division = Division.PRO_A
        elif re.search(r"\b(ELITE|ÉLITE)\b", clean_text) or code_up.startswith(("EM", "EF")):
            division = (
                Division.ELITE_AVENIR
                if re.search(r"\b(ELITE|ÉLITE)\s*AVENIR\b", clean_text)
                else Division.ELITE
            )
        elif re.search(r"\b(NATIONALE?\s*1|N1|1\s*[MF]|NM1|NF1)\b", clean_text):
            division = Division.NATIONALE_1
        elif re.search(r"\b(NATIONALE?\s*2|N2|2\s*[MF]|NM2|NF2|2FA|2MA)\b", clean_text):
            division = Division.NATIONALE_2
        elif re.search(r"\b(NATIONALE?\s*3|N3|3\s*[MF]|NM3|NF3|3FA|3MA)\b", clean_text):
            division = Division.NATIONALE_3
        else:
            division = Division.NATIONALE

    # Apply official FFVB youth play_format defaults when not explicitly overridden
    if not has_explicit_format and division == Division.COUPE_DE_FRANCE_JEUNES:
        if categorie == Category.M11:
            play_format = PlayFormat.TWO_VS_TWO
        elif categorie == Category.M13:
            play_format = PlayFormat.FOUR_VS_FOUR

    sets_to_win, points_per_set, tiebreak_points = default_match_format(
        division=division,
        category=categorie,
        play_variant=play_variant,
        echelon=echelon,
        clean_text=clean_text,
    )

    return CompetitionInfo(
        division=division,
        format=play_format,
        variant=play_variant,
        gender=gender,
        category=categorie,
        sets_to_win=sets_to_win,
        points_per_set=points_per_set,
        tiebreak_points=tiebreak_points,
    )
