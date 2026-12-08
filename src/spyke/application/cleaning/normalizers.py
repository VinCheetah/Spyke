"""Deterministic, high-speed data cleaners for FFVB referentials and FDME match sheets."""

from __future__ import annotations

import html
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence

from spyke.application.cleaning.locations import (
    ParsedAddress,
    city_core_key,
    department_from_postal_code,
    is_placeholder_venue_name,
    normalize_city_key,
    normalize_city_name,
    normalize_venue_key,
    parse_french_address,
    venue_core_key,
)
from spyke.domain.rules.categorisation import normalize_text_upper

_RE_SPACES = re.compile(r"\s+")
_RE_NON_DIGITS = re.compile(r"\D+")
_RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RE_COLOR_SPLIT = re.compile(r"\s*(?:/|,|;|\bet\b|\bET\b|\+)\s*")
_RE_PLACEHOLDER_TEAM = re.compile(r"^(?:x{3,}|exempt\w*|bye)$", re.IGNORECASE)
_RE_NAME_PUNCT = re.compile(r"[^\w\s'-]+", re.UNICODE)


def clean_text(value: str | None) -> str | None:
    """Normalize whitespace, unescape HTML entities, apply NFC, and return None when empty."""
    if not value:
        return None
    cleaned = _RE_SPACES.sub(" ", html.unescape(unicodedata.normalize("NFC", value))).strip()
    return cleaned or None


def normalize_key(value: str | None) -> str:
    """Normalize a label into a canonical ASCII uppercase lookup key."""
    if not value:
        return ""
    return normalize_text_upper(html.unescape(value))


def clean_club_code(value: str | int | None) -> str | None:
    """Normalize an FFVB club code into a zero-padded 7-digit string, or None when invalid/placeholder."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw or not raw.isdigit():
        return None
    num = int(raw)
    if num <= 0 or num >= 10_000_000:
        return None
    return f"{num:07d}"


def clean_licence(value: str | int | None) -> str | None:
    """Normalize an FFVB licence number, returning None for empty/zero/invalid values."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw or not raw.isdigit():
        return None
    if int(raw) <= 0:
        return None
    return raw


def clean_person_name(value: str | None) -> str | None:
    """Normalize a person's full name (fix mixed-case accents like 'CAMéLIE' -> 'CAMÉLIE')."""
    text = clean_text(value)
    if not text:
        return None
    if text in {"0", "-", "?", "Nom Prénom", "NOM Prénom"}:
        return None
    # Uppercase cleanly using NFC so 'é' becomes 'É' consistently.
    upper = text.upper()
    upper = _RE_SPACES.sub(" ", upper).strip()
    return upper or None


def choose_canonical_person_name(candidates: Sequence[str]) -> str:
    """Pick the cleanest canonical name among variations for the same FFVB licence.

    Prefers:
    1. Non-abbreviation / multi-character full names over initials like 'E H'
    2. Names with real vowels / full words over truncated tokens
    3. Most frequent form, then longest clean string
    """
    cleaned = [c for raw in candidates if (c := clean_person_name(raw)) is not None]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]

    counts = Counter(cleaned)
    return max(
        counts.keys(),
        key=lambda n: (
            1 if any(len(tok) >= 3 for tok in n.split()) else 0,
            len(n),
            counts[n],
            n,
        ),
    )


def clean_phone(value: str | None) -> str | None:
    """Normalize a French/international phone number into clean spaced digits."""
    text = clean_text(value)
    if not text:
        return None
    digits = _RE_NON_DIGITS.sub("", text)
    if digits.startswith("33") and len(digits) == 11:
        digits = "0" + digits[2:]
    elif digits.startswith("0033") and len(digits) == 13:
        digits = "0" + digits[4:]
    if len(digits) < 6 or int(digits) == 0:
        return None
    if len(digits) == 10 and digits.startswith("0"):
        return " ".join(digits[i : i + 2] for i in range(0, 10, 2))
    return digits


def clean_phones(values: Sequence[str] | None) -> list[str]:
    """Deduplicate and normalize a list of phone numbers."""
    if not values:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for v in values:
        cleaned = clean_phone(v)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def clean_email(value: str | None) -> str | None:
    """Normalize and validate an email address."""
    text = clean_text(value)
    if not text:
        return None
    if text.lower().startswith("mailto:"):
        text = text[7:].strip()
    lowered = text.lower()
    if not _RE_EMAIL.match(lowered):
        return None
    return lowered


def clean_website(value: str | None) -> str | None:
    """Normalize a website URL (handles protocol-relative '//...' and whitespace)."""
    text = clean_text(value)
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    elif not text.lower().startswith(("http://", "https://")):
        if "." in text and " " not in text:
            text = "https://" + text
        else:
            return None
    return text.rstrip()


def clean_colors(raw: str | Sequence[str] | None) -> list[str]:
    """Parse FFVB color strings like 'BLEU ET BLANC' or 'MARINE / JAUNE' into normalized color tokens."""
    if raw is None:
        return []
    if isinstance(raw, str):
        items = _RE_COLOR_SPLIT.split(raw)
    else:
        items = [part for item in raw for part in _RE_COLOR_SPLIT.split(str(item))]

    seen: set[str] = set()
    colors: list[str] = []
    for item in items:
        norm = normalize_key(item)
        if not norm or norm in {"-", "AUCUNE", "ND", "N/A"}:
            continue
        if norm not in seen:
            seen.add(norm)
            colors.append(norm)
    return colors


def is_placeholder_team_name(name: str | None) -> bool:
    """Return True if the team name represents an FFVB bye/placeholder ('xxxxx')."""
    if not name:
        return True
    return bool(_RE_PLACEHOLDER_TEAM.match(name.strip()))


__all__ = [
    "ParsedAddress",
    "choose_canonical_person_name",
    "city_core_key",
    "clean_club_code",
    "clean_colors",
    "clean_email",
    "clean_licence",
    "clean_person_name",
    "clean_phone",
    "clean_phones",
    "clean_text",
    "clean_website",
    "department_from_postal_code",
    "is_placeholder_team_name",
    "is_placeholder_venue_name",
    "normalize_city_key",
    "normalize_city_name",
    "normalize_key",
    "normalize_venue_key",
    "parse_french_address",
    "venue_core_key",
]
