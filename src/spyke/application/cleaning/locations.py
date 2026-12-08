"""Normalized French address parsing, categorization, and venue/city key canonicalization."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from spyke.domain.enums import AddressCategory
from spyke.domain.rules.categorisation import normalize_text_upper

_RE_SPACES = re.compile(r"\s+")
_RE_PUNCT_SEP = re.compile(r"[-_/,'.]+")
_RE_CEDEX = re.compile(r"\bCEDEX(?:\s+\d+)?\b", re.IGNORECASE)
_RE_PAREN_NUM = re.compile(r"\(\s*\d{4,5}\s*\)")
_RE_PAREN_NOTE = re.compile(r"\([^)]*\)")
_RE_POSTAL_CITY_PREFIX = re.compile(r"^\s*(?P<cp>\d{5})(?:\s+\d{5})?\s*[-,:/]?\s*(?P<city>.*)$")
_RE_POSTAL_CITY_INLINE = re.compile(r"\b(?P<cp>\d{5})\s*[-,:/]?\s*(?P<city>.+)$")
_RE_CITY_POSTAL_SUFFIX = re.compile(r"^(?P<city>.+?)\s*[-,:/]?\s*(?P<cp>\d{5})\s*$")
_RE_FOUR_DIGIT_PREFIX = re.compile(r"^\s*(?P<cp4>\d{4})\s*[-,:/]?\s*(?P<city>[A-Za-zÀ-ÿ].*)$")
_RE_TWO_DIGIT_DEPT_CITY = re.compile(r"^\s*(?P<dept>\d{2})\s+(?P<city>[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s'-]{2,})$")
_RE_PO_BOX_INLINE = re.compile(
    r"(?:^|\s*[-,·/]\s*|\s+)"
    r"(?P<box>(?:B\.?\s*P\.?|C\.?\s*S\.?|C\.?\s*O\.?|TSA|BO[IÎ]TE\s+POSTALE)\s*[A-Z]?\s*\d+(?:[\s-]\d+)*)\b",
    re.IGNORECASE,
)
_RE_PO_BOX_ONLY = re.compile(
    r"^\s*(?:B\.?\s*P\.?|C\.?\s*S\.?|C\.?\s*O\.?|TSA|BO[IÎ]TE\s+POSTALE)\s*[A-Z]?\s*\d+(?:[\s-]\d+)*\s*$",
    re.IGNORECASE,
)
_RE_STARTS_WITH_NUMBER = re.compile(r"^\d+\s*(?:BIS|TER|QUATER|[A-Z])?\b", re.IGNORECASE)

_RE_PRIMARY_STREET = re.compile(
    r"\b(?:RUE|AVENUE|AV\.?|BOULEVARD|BLD\.?|BD\.?|ALLEE|ALLÉE|IMPASSE|CHEMIN|"
    r"PLACE|PL\.?|ROUTE|RTE\.?|SQUARE|COURS|QUAI|PASSAGE|MONTEE|MONTÉE|"
    r"ESPLANADE|PARVIS|VOIE|SENTIER|TRAVERSE|ROND[\s-]POINT|PROMENADE|"
    r"FAUBOURG|MAIL|CLOS|RUELLE|VENELLE|BOUCLE|CARREFOUR)\b",
    re.IGNORECASE,
)
_RE_LOCALITY = re.compile(
    r"\b(?:ZAC|ZI|ZA|LIEU[\s-]DIT|QUARTIER|LOTISSEMENT|RESIDENCE|RÉSIDENCE|"
    r"DOMAINE|HAMEAU|PARC|CITE|CITÉ|VILLAGE|CAMPUS|PLATEFORME)\b",
    re.IGNORECASE,
)
_RE_RECIPIENT = re.compile(
    r"^(?:CHEZ\b|C\s*/\s*O\b|S\s*/\s*C\b|ATT(?:ENTION)?\b|M\.?\s|MME\b|MR\b|MONSIEUR\b|MADAME\b|"
    r"SECTION\b|COMIT[EÉ]\b|LIGUE\b)",
    re.IGNORECASE,
)
_RE_BUILDING = re.compile(
    r"\b(?:MAIRIE|H[OÔ]TEL\s+DE\s+VILLE|MAISON\s+(?:DES|D[EÉ]PARTEMENTALE)|"
    r"COMPLEXE\s+SPORTIF|GYMNASE|SALLE|HALLE|STADE|BOULODROME|PALAIS\s+DES\s+SPORTS|"
    r"H[OÔ]PITAL|CENTRE\s+(?:SPORTIF|OMNISPORTS|ASSOCIATIF)|CREPS|CDOS|"
    r"B[AÂ]T(?:IMENT)?\b|HALL\s+\d|APPT\b)",
    re.IGNORECASE,
)
_RE_TRANSIT = re.compile(r"^(?:M[EÉ]TRO|TRAM(?:WAY)?|BUS|RER|GARE)\b", re.IGNORECASE)

_RE_PLACEHOLDER_VENUE = re.compile(
    r"^(?:"
    r"x{2,}|"
    r"-+|"
    r"\?+|"
    r"aucun(?:e)?|"
    r"n[eé]ant|"
    r"none|"
    r"n/?a|"
    r"pas\s+de\s+salle.*|"
    r"(?:gymnase|salle)\s+[aà]\s+d[eé](?:terminer|finir)|"
    r"[aà]\s+d[eé](?:terminer|finir)|"
    r"non\s+d[eé]fini[e]?|"
    r"inconnu[e]?|"
    r"voiture"
    r")$",
    re.IGNORECASE,
)

_RE_GENERIC_VENUE_PREFIX = re.compile(
    r"^(?:"
    r"COMPLEXE\s+SPORTIF|C\s+SPORTIF|CENTRE\s+SPORTIF|"
    r"HALLE\s+DES\s+SPORTS|HALLE\s+DE\s+SPORTS|HALLE|"
    r"SALLE\s+OMNISPORTS?|SALLE\s+DES\s+SPORTS|SALLE|"
    r"GYMNASE\s+MUNICIPAL|GYMNASE|"
    r"COSEC|PALAIS\s+DES\s+SPORTS|MAISON\s+DES\s+SPORTS|STADE"
    r")\b\s*",
    re.IGNORECASE,
)
_RE_FRENCH_ARTICLE_PREFIX = re.compile(r"^(?:DE\s+LA|DE\s+L|DU|DES|DE|D|L)\b\s*", re.IGNORECASE)


def _clean_raw_text(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = _RE_SPACES.sub(" ", html.unescape(unicodedata.normalize("NFC", value))).strip()
    return cleaned or None


def department_from_postal_code(postal_code: str | None) -> str | None:
    """Derive French department code (including 2A/2B and DOM 97x/98x) from a 5-digit postal code."""
    if not postal_code or len(postal_code) < 5 or not postal_code[:5].isdigit():
        return None
    if postal_code.startswith(("97", "98")):
        return postal_code[:3]
    if postal_code.startswith("20"):
        num = int(postal_code[:3])
        return "2A" if num < 202 else "2B"
    return postal_code[:2]


def _expand_saint_tokens(tokens: list[str]) -> list[str]:
    out: list[str] = []
    for tok in tokens:
        if tok == "ST":
            out.append("SAINT")
        elif tok == "STE":
            out.append("SAINTE")
        else:
            out.append(tok)
    return out


def normalize_city_name(value: str | None) -> str | None:
    """Return a clean human-readable French city name without CEDEX or trailing postal codes."""
    text = _clean_raw_text(value)
    if not text:
        return None
    text = _RE_PAREN_NUM.sub("", text)
    text = _RE_CEDEX.sub("", text)
    text = re.sub(r"^\d{4,5}\s*[-,:/]?\s*", "", text)
    text = re.sub(r"\s*[-,:/]?\s*\d{4,5}$", "", text)
    text = re.sub(r"\s*,\s*$", "", text)
    text = _RE_SPACES.sub(" ", text).strip(" -/,")
    return text or None


def normalize_city_key(value: str | None) -> str:
    """Normalize a French city label into a canonical ASCII lookup key across FFVB sources."""
    if not value:
        return ""
    text = normalize_city_name(value)
    if not text:
        return ""
    norm = normalize_text_upper(text)
    norm = _RE_PUNCT_SEP.sub(" ", norm)
    tokens = _expand_saint_tokens(_RE_SPACES.sub(" ", norm).strip().split())
    return " ".join(tokens)


_CITY_STOPWORDS = frozenset({"SUR", "SOUS", "EN", "LES", "LE", "LA", "L", "DE", "DU", "DES", "D", "ET"})
_GENERIC_VENUE_SUFFIXES = frozenset({"SPORTS", "SPORT", "MUNICIPAL", "MUNICIPALE", "POLYVALENTE", "OMNISPORTS"})


def city_core_key(value: str | None) -> str:
    """Secondary looser city key stripping parenthetical borough notes and prepositions."""
    if not value:
        return ""
    cleaned = _RE_PAREN_NOTE.sub("", value)
    norm = normalize_city_key(cleaned)
    if not norm:
        return ""
    tokens = [t for t in norm.split() if t not in _CITY_STOPWORDS]
    return " ".join(tokens) or norm


def is_placeholder_venue_name(value: str | None) -> bool:
    """Return True if a venue label is empty or an FFVB non-venue placeholder."""
    text = _clean_raw_text(value)
    if not text:
        return True
    return bool(_RE_PLACEHOLDER_VENUE.match(text))


def normalize_venue_key(value: str | None) -> str:
    """Normalize a gymnasium/venue name into a canonical ASCII lookup key."""
    text = _clean_raw_text(value)
    if not text:
        return ""
    norm = normalize_text_upper(text)
    norm = _RE_PUNCT_SEP.sub(" ", norm)
    tokens = _expand_saint_tokens(_RE_SPACES.sub(" ", norm).strip().split())
    return " ".join(tokens)


def venue_core_key(value: str | None) -> str:
    """Extract the distinctive core name of a venue by stripping generic prefixes and notes.

    Preserves the full normalized key if stripping would leave a generic or empty label.
    """
    full = normalize_venue_key(value)
    if not full:
        return ""
    without_notes = normalize_venue_key(_RE_PAREN_NOTE.sub("", value or ""))
    candidate = without_notes or full
    stripped = _RE_GENERIC_VENUE_PREFIX.sub("", candidate).strip()
    stripped = _RE_FRENCH_ARTICLE_PREFIX.sub("", stripped).strip()
    if len(stripped) >= 3 and stripped not in _GENERIC_VENUE_SUFFIXES:
        return stripped
    return candidate


@dataclass(frozen=True, slots=True)
class ParsedAddress:
    """Normalized and categorized French postal address components."""

    raw_address: str | None
    street: str | None
    complement: str | None
    postal_code: str | None
    city: str | None
    department: str | None
    po_box: str | None = None
    cedex: str | None = None
    is_cedex: bool = False
    category: AddressCategory = AddressCategory.INVALID
    normalized_key: str | None = None
    geocoding_query: str | None = None


def _extract_postal_city_from_line(
    line: str,
    *,
    department_hint: str | None = None,
) -> tuple[str | None, str | None, str | None, str | None, str | None]:
    """Try extracting (postal_code, city, cedex, dept_override, leftover_prefix) from one line."""
    cedex: str | None = None
    working = line
    if cm := _RE_CEDEX.search(working):
        cedex = _RE_SPACES.sub(" ", cm.group(0).upper())
        working = _RE_SPACES.sub(" ", _RE_CEDEX.sub("", working)).strip(" ,-/")

    # Strip duplicated trailing postal/city notes like '(85200)' or '( 49250 )'
    working = _RE_SPACES.sub(" ", _RE_PAREN_NUM.sub("", working)).strip(" ,-/")

    # 1. Exact '<CP> [<CP2>] <CITY>'
    if m := _RE_POSTAL_CITY_PREFIX.match(working):
        cp = m.group("cp")
        rest = m.group("city").strip(" ,-/")
        # Handle '97200, FORT DE FRANCE, MARTINI' or '97460 97490'
        if rest and re.fullmatch(r"\d{5}", rest):
            rest = ""
        return cp, normalize_city_name(rest), cedex, department_from_postal_code(cp), None

    # 2. Inline '... <CP> <CITY>'
    if m := _RE_POSTAL_CITY_INLINE.search(working):
        cp = m.group("cp")
        city_part = normalize_city_name(m.group("city"))
        prefix = _clean_raw_text(working[: m.start()])
        return cp, city_part, cedex, department_from_postal_code(cp), prefix

    # 3. Reversed '<CITY> <CP>' (e.g. 'VIAS 34450', 'COZ J 22530')
    if m := _RE_CITY_POSTAL_SUFFIX.match(working):
        cp = m.group("cp")
        city_part = normalize_city_name(m.group("city"))
        return cp, city_part, cedex, department_from_postal_code(cp), None

    # 4. Broken 4-digit postal code + city (e.g. '1120 MONTLUEL', '4850 SAINT-MARS-DU-DESERT', '0400 CANNES')
    if m := _RE_FOUR_DIGIT_PREFIX.match(working):
        cp4 = m.group("cp4")
        city_part = normalize_city_name(m.group("city"))
        inferred_cp: str | None = None
        dept = department_hint
        if (
            department_hint
            and len(department_hint) == 2
            and department_hint.startswith("0")
            and cp4.startswith(department_hint[1])
        ):
            inferred_cp = f"0{cp4}"
            dept = department_from_postal_code(inferred_cp)
        return inferred_cp, city_part, cedex, dept, None

    # 5. Department prefix + city ('33 BAZAS')
    if m := _RE_TWO_DIGIT_DEPT_CITY.match(working):
        dept = m.group("dept")
        city_part = normalize_city_name(m.group("city"))
        return None, city_part, cedex, dept, None

    return None, None, cedex, None, None


def _classify_body_line(line: str) -> str:
    if _RE_PO_BOX_ONLY.match(line):
        return "PO_BOX"
    if _RE_TRANSIT.match(line):
        return "TRANSIT"
    if _RE_RECIPIENT.match(line):
        return "RECIPIENT"
    if _RE_STARTS_WITH_NUMBER.match(line) or _RE_PRIMARY_STREET.search(line):
        # Guard against 'MAIRIE DE ...' unless it starts with a street number or street keyword
        if _RE_BUILDING.search(line) and not _RE_STARTS_WITH_NUMBER.match(line) and not _RE_PRIMARY_STREET.search(line):
            return "BUILDING"
        return "STREET"
    if _RE_BUILDING.search(line):
        return "BUILDING"
    if _RE_LOCALITY.search(line):
        return "LOCALITY"
    return "OTHER"


def parse_french_address(
    lines: Sequence[str] | None,
    *,
    city_line: str | None = None,
    department_hint: str | None = None,
) -> ParsedAddress | None:
    """Parse FFVB address lines and optional 'CP VILLE' line into normalized, categorized components."""
    raw_cleaned: list[str] = []
    seen_norm_lines: set[str] = set()
    for raw in lines or ():
        if (cleaned := _clean_raw_text(raw)) is not None:
            norm_line = normalize_text_upper(cleaned)
            if norm_line not in seen_norm_lines:
                seen_norm_lines.add(norm_line)
                raw_cleaned.append(cleaned)

    cleaned_city_line = _clean_raw_text(city_line)
    if not raw_cleaned and not cleaned_city_line:
        return None

    postal_code: str | None = None
    city: str | None = None
    cedex: str | None = None
    dept_override: str | None = None
    body_lines = list(raw_cleaned)

    if cleaned_city_line:
        cp, c_name, cdx, d_ov, leftover = _extract_postal_city_from_line(
            cleaned_city_line, department_hint=department_hint
        )
        if cp or c_name or d_ov:
            postal_code = cp
            city = c_name
            cedex = cdx
            dept_override = d_ov
            if leftover:
                body_lines.append(leftover)
        else:
            city = normalize_city_name(cleaned_city_line)
            cedex = cdx
    elif body_lines:
        for idx in range(len(body_lines) - 1, -1, -1):
            cp, c_name, cdx, d_ov, leftover = _extract_postal_city_from_line(
                body_lines[idx], department_hint=department_hint
            )
            if cp or c_name or d_ov:
                postal_code = cp
                city = c_name
                cedex = cdx
                dept_override = d_ov
                if leftover:
                    body_lines[idx] = leftover
                else:
                    body_lines.pop(idx)
                break

    # Extract inline PO boxes (BP/CS/TSA) from body lines
    po_boxes: list[str] = []
    filtered_body: list[str] = []
    for line in body_lines:
        if _RE_PO_BOX_ONLY.match(line):
            po_boxes.append(_RE_SPACES.sub(" ", line.upper()).strip())
            continue
        if bm := _RE_PO_BOX_INLINE.search(line):
            po_boxes.append(_RE_SPACES.sub(" ", bm.group("box").upper()).strip())
            remainder = _clean_raw_text(line[: bm.start()] + " " + line[bm.end() :])
            if remainder:
                filtered_body.append(remainder.strip(" -·,/"))
        else:
            filtered_body.append(line)

    po_box = " · ".join(dict.fromkeys(po_boxes)) if po_boxes else None

    # Categorize remaining body lines
    classified = [(line, _classify_body_line(line)) for line in filtered_body if line]
    street: str | None = None
    complement_parts: list[str] = []

    street_idx = next((i for i, (_l, kind) in enumerate(classified) if kind == "STREET"), None)
    if street_idx is None:
        street_idx = next((i for i, (_l, kind) in enumerate(classified) if kind == "LOCALITY"), None)
    if street_idx is None:
        street_idx = next((i for i, (_l, kind) in enumerate(classified) if kind == "OTHER"), None)

    for i, (line, _kind) in enumerate(classified):
        if i == street_idx:
            street = line
        else:
            complement_parts.append(line)

    if po_box:
        complement_parts.append(po_box)
    complement = " · ".join(complement_parts) if complement_parts else None

    all_parts = list(raw_cleaned)
    if cleaned_city_line and normalize_text_upper(cleaned_city_line) not in seen_norm_lines:
        all_parts.append(cleaned_city_line)
    raw_address = ", ".join(all_parts) if all_parts else None

    department = dept_override or department_from_postal_code(postal_code) or department_hint
    is_cedex = cedex is not None

    has_loc = bool(postal_code or city)
    if street and has_loc:
        category = AddressCategory.COMPLETE
    elif street:
        category = AddressCategory.STREET_ONLY
    elif complement and not po_box and has_loc:
        category = AddressCategory.BUILDING_CITY
    elif po_box and has_loc:
        category = AddressCategory.PO_BOX_CITY
    elif has_loc:
        category = AddressCategory.CITY_ONLY
    else:
        category = AddressCategory.INVALID

    norm_street = normalize_venue_key(street) if street else ""
    norm_city = normalize_city_key(city) if city else ""
    if norm_street or postal_code or norm_city:
        normalized_key: str | None = f"{norm_street}|{postal_code or ''}|{norm_city}"
    else:
        normalized_key = None

    query_parts: list[str] = []
    if street:
        query_parts.append(street)
    if postal_code and not is_cedex:
        query_parts.append(postal_code)
    if city:
        query_parts.append(city)
    geocoding_query = " ".join(query_parts).strip() or None

    return ParsedAddress(
        raw_address=raw_address,
        street=street,
        complement=complement,
        postal_code=postal_code,
        city=city,
        department=department,
        po_box=po_box,
        cedex=cedex,
        is_cedex=is_cedex,
        category=category,
        normalized_key=normalized_key,
        geocoding_query=geocoding_query,
    )
