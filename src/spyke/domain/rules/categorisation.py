import re
import unicodedata
from datetime import date

from spyke.domain.enums import Category, Division, Echelon

_RE_SPACES = re.compile(r"\s+")

HIGH_LEVEL_DIVISIONS: tuple[Division, ...] = (
    Division.PRO_A,
    Division.PRO_B,
    Division.ELITE,
    Division.ELITE_AVENIR,
    Division.NATIONALE_1,
    Division.NATIONALE_2,
    Division.NATIONALE_3,
    Division.NATIONALE,
)

_RE_NON_YOUTH_EXCLUSION = re.compile(
    r"\b(?:SENIOR(?:S|ES)?|VETERAN(?:S|ES)?|MASTERS?|COMPET\s*'?\s*LIB|COMPETFUN|LOISIR|DETENTE)\b"
)

_YOUTH_TEXT_AGE_PATTERNS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\bM9\b"), 9),
    (re.compile(r"\bM10\b"), 10),
    (re.compile(r"\b(?:M11|POUSSIN(?:S|ES)?|MOINS DE 11)\b"), 11),
    (re.compile(r"\bM12\b"), 12),
    (re.compile(r"\b(?:M13|BENJAMIN(?:S|ES)?|MOINS DE 13)\b"), 13),
    (re.compile(r"\bM14\b"), 14),
    (re.compile(r"\b(?:M15|MINIME(?:S)?|MOINS DE 15)\b"), 15),
    (re.compile(r"\bM17\b"), 17),
    (re.compile(r"\b(?:M18|CADET(?:S|TES)?|MOINS DE 18)\b"), 18),
    (re.compile(r"\bM20\b"), 20),
    (re.compile(r"\b(?:M21|JUNIOR(?:S)?|ESPOIR(?:S)?|MOINS DE 21)\b"), 21),
)

_CATEGORY_AGE_CUTOFFS: dict[Category, int] = {
    Category.M11: 11,
    Category.M13: 13,
    Category.M15: 15,
    Category.M18: 18,
    Category.M21: 21,
}


def infer_youth_max_age_cutoff(
    category: Category | str,
    pool_code: str,
    pool_name: str,
    competition_name: str,
    division: Division | str | None = None,
) -> int | None:
    """Infer strict FFVB youth age cutoff (e.g. 11..21) from pool/competition metadata.

    Returns ``None`` if the competition admits seniors/adults (e.g. ``SENIOR/M21``,
    ``COMPET'LIB``, ``LOISIR``) or if an exact youth age limit cannot be proven.
    When multiple youth ages are combined (e.g. ``M18/M21``), returns the largest
    eligible age limit so the bound remains conservative and exact.
    """
    cat_enum = category if isinstance(category, Category) else Category(str(category))
    if cat_enum not in _CATEGORY_AGE_CUTOFFS and cat_enum != Category.JEUNES:
        return None

    div_val = division.value if isinstance(division, Division) else str(division or "")
    text = normalize_text_upper(f"{competition_name} {pool_name}")
    if _RE_NON_YOUTH_EXCLUSION.search(text):
        return None

    explicit_ages = [age for pat, age in _YOUTH_TEXT_AGE_PATTERNS if pat.search(text)]
    if explicit_ages:
        return max(explicit_ages)

    code_up = (pool_code or "").strip().upper()
    if code_up.startswith(("JM", "JF")):
        return 21
    if code_up.startswith(("CM", "CF", "8M", "8F")):
        return 18
    if code_up.startswith(("MM", "MF")):
        return 15
    if code_up.startswith(("BM", "BF", "M3")):
        return 13

    if cat_enum in (Category.M11, Category.M13, Category.M15, Category.M18) and div_val != Division.LOISIR.value:
        return _CATEGORY_AGE_CUTOFFS[cat_enum]
    if cat_enum == Category.M21 and div_val in (
        Division.COUPE_DE_FRANCE_JEUNES.value,
        Division.JEUNES_ELITE.value,
    ):
        return 21
    return None


def compute_estimated_max_age(min_birth_year: int, *, reference_year: int | None = None) -> int:
    """Compute upper-bound player age in ``reference_year`` from a lower-bound birth year."""
    ref_year = reference_year if reference_year is not None else date.today().year
    return max(0, ref_year - int(min_birth_year))


def is_youth_category(category: Category) -> bool:
    """_summary_

    Args:
        category (Category): _description_

    Returns:
        bool: _description_
    """
    return category in {
        Category.M11,
        Category.M13,
        Category.M15,
        Category.M18,
        Category.M21,
        Category.JEUNES,
    }


def normalize_text_upper(value: str) -> str:
    """Supprime les accents, normalise les espaces et met en majuscules."""
    if not value:
        return ""
    norm = unicodedata.normalize("NFD", value)
    without_accents = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")
    return _RE_SPACES.sub(" ", without_accents).strip().upper()


def get_echelon_from_code_ffvb(code_ffvb: str) -> Echelon:
    """Extract the echelon from the FFVB code.

    Args:
        code_ffvb (str): The FFVB code.

    Returns:
        Echelon: The corresponding Echelon enum value.
    """
    if code_ffvb.startswith("A"):
        return Echelon.NATIONAL
    elif code_ffvb.startswith("LI"):
        return Echelon.REGIONAL
    elif code_ffvb.startswith("PT"):
        return Echelon.DEPARTEMENTAL
    else:
        raise ValueError(f"Code d'entité FFVB inconnu: {code_ffvb}")
