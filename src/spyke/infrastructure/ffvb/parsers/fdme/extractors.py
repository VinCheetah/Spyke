"""High-speed deterministic FPDF stream extractors for FFVB FDME match sheets."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date as dt_date
from typing import Final, cast

import pymupdf

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RoleReferee, Side, TypeSanction
from spyke.infrastructure.ffvb.dto import (
    CoachRecord,
    PlayerRecord,
    RefereeRecord,
    ReplacementRecord,
    SanctionRecord,
    SetRecord,
    TeamDataRecord,
    TeamSetDataRecord,
    TimeoutRecord,
)
from spyke.infrastructure.ffvb.parsers.fdme.layout import (
    IMAGE_HASH_ROLES,
    POSITION_COL_WIDTH,
    ROSTER_LEFT_CAPTAIN_X,
    ROSTER_LEFT_JERSEY_MAX_X,
    ROSTER_LEFT_NAME_MAX_X,
    ROSTER_RIGHT_CAPTAIN_X,
    ROSTER_RIGHT_JERSEY_MAX_X,
    ROSTER_RIGHT_NAME_MAX_X,
    ROSTER_X_SPLIT,
    SET_PANELS,
    STATIC_DECORATIVE_BYTES,
    STATIC_LADDER_BOXES,
    SetPanelGeometry,
)

# Text item: (x, y_fpdf, decoded_text)
TextToken = tuple[float, float, str]
# Image item: (x, y_fpdf, role_str) where role_str in {"LOGO", "ICON_A", "ICON_B", "CIRCLE"}
ImageToken = tuple[float, float, str]

_MONTHS_FR: Final[dict[str, int]] = {
    "janvier": 1,
    "fevrier": 2,
    "février": 2,
    "mars": 3,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "aout": 8,
    "août": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "decembre": 12,
    "décembre": 12,
}

_RE_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"\s+")
_RE_MATCH_JOUR: Final[re.Pattern[str]] = re.compile(r"Match:\s*(\S+)\s*-\s*Jour:\s*(\S+)", re.IGNORECASE)
_RE_DATE_FR: Final[re.Pattern[str]] = re.compile(r"(\d{1,2})\s+([A-Za-zÀ-ÿ]+)\s+(\d{4})")
_RE_DATE_NUM: Final[re.Pattern[str]] = re.compile(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})")
_RE_TIME_HEADER: Final[re.Pattern[str]] = re.compile(r"(\d{1,2})[h:](\d{2})", re.IGNORECASE)
_RE_SET_HEADER_TIME: Final[re.Pattern[str]] = re.compile(r"(?:Début|Fin):\s*(\d{1,2}:\d{2})")
_RE_SET_HEADER_SR: Final[re.Pattern[str]] = re.compile(r"\b([SR])\s*$")
_RE_PTS_SWITCH: Final[re.Pattern[str]] = re.compile(r"Pts\s+(\d{1,2}):(\d{1,2})")
_RE_SCORE_PAIR: Final[re.Pattern[str]] = re.compile(r"^(\d{1,2}):(\d{1,2})$")
_RE_OCTAL_ESCAPE: Final[re.Pattern[bytes]] = re.compile(rb"\\([0-7]{1,3})")


@dataclass(slots=True)
class StreamTokens:
    """All dynamic text and image tokens extracted from one FPDF content stream."""

    texts: list[TextToken]
    images: list[ImageToken]


@dataclass(slots=True)
class HeaderData:
    """Extracted match header metadata and team orientation."""

    code: str | None = None
    journee: str | None = None
    competition_name: str | None = None
    competition_entity: str | None = None
    raw_date: str | None = None
    date: str | None = None
    time: str | None = None
    city: str | None = None
    venue: str | None = None
    category: str | None = None
    gender: str | None = None
    season: Season | None = None
    left_team_name: str | None = None
    right_team_name: str | None = None
    left_is_team_a: bool = True


@dataclass(slots=True)
class SetSummaryData:
    """Per-set summary row from the RESULTATS table."""

    number: int
    timeouts_a: int | None = None
    replacements_a: int | None = None
    won_a: int | None = None
    points_a: int | None = None
    duration_minutes: int | None = None
    points_b: int | None = None
    won_b: int | None = None
    replacements_b: int | None = None
    timeouts_b: int | None = None


@dataclass(slots=True)
class ResultsData:
    """Aggregate match results, remarks, and sanctions."""

    sets_summary: dict[int, SetSummaryData] = field(default_factory=dict[int, SetSummaryData])
    total_timeouts_a: int | None = None
    total_replacements_a: int | None = None
    sets_a: int | None = None
    total_points_a: int | None = None
    total_duration_minutes: int | None = None
    total_points_b: int | None = None
    sets_b: int | None = None
    total_replacements_b: int | None = None
    total_timeouts_b: int | None = None
    start_time: str | None = None
    end_time: str | None = None
    duration: str | None = None
    winner: str | None = None
    winner_score_str: str | None = None
    remarks: str | None = None
    sanctions: list[SanctionRecord] = field(default_factory=list[SanctionRecord])


def _is_static_ladder_digit(x: float, y: float, tb: bytes) -> bool:
    """Return True if byte token is a pure digit inside a static score-ladder box."""
    if not tb.isdigit():
        return False
    return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, x1, y0, y1 in STATIC_LADDER_BOXES)


def _unescape_pdf_bytes(raw_bytes: bytes) -> str:
    """Unescape PDF literal string escapes and decode cp1252 (WinAnsiEncoding)."""
    if b"\\" in raw_bytes:
        raw_bytes = (
            raw_bytes.replace(rb"\(", b"(")
            .replace(rb"\)", b")")
            .replace(rb"\n", b"\n")
            .replace(rb"\r", b"\r")
            .replace(rb"\t", b"\t")
        )
        if b"\\" in raw_bytes:
            raw_bytes = _RE_OCTAL_ESCAPE.sub(lambda m: bytes([int(m.group(1), 8)]), raw_bytes)
            raw_bytes = raw_bytes.replace(rb"\\", b"\\")
    text = raw_bytes.decode("cp1252", errors="replace")
    return _RE_WHITESPACE.sub(" ", text).strip()


def _resolve_image_roles(doc: pymupdf.Document, page: pymupdf.Page) -> dict[str, str]:
    """Map PDF XObject resource names (e.g. 'I2') to semantic roles via raw stream MD5."""
    roles: dict[str, str] = {}
    images_meta = cast(list[tuple[object, ...]], page.get_images(full=False))  # pyright: ignore[reportUnknownMemberType]
    for img in images_meta:
        xref = int(cast(int, img[0]))
        name = str(img[7])
        stream_raw = cast(bytes | None, doc.xref_stream_raw(xref))  # pyright: ignore[reportUnknownMemberType]
        if stream_raw is None:
            continue
        digest = hashlib.md5(stream_raw).hexdigest()
        role = IMAGE_HASH_ROLES.get(digest)
        if role is not None:
            roles[name] = role
    return roles


def extract_stream_tokens(doc: pymupdf.Document, page: pymupdf.Page) -> StreamTokens:
    """Extract dynamic text and image tokens directly from the FPDF content stream."""
    image_roles = _resolve_image_roles(doc, page)
    raw = cast(bytes, page.read_contents())  # pyright: ignore[reportUnknownMemberType]

    texts: list[TextToken] = []
    parts = raw.split(b" Td (")
    for idx in range(1, len(parts)):
        tail = parts[idx - 1][-32:].rsplit(None, 2)
        if len(tail) < 2:
            continue
        try:
            x = float(tail[-2])
            y = float(tail[-1])
        except ValueError:
            continue

        chunk = parts[idx]
        end = chunk.find(b") Tj")
        while end > 0 and chunk[end - 1] == 92:
            bs = 0
            k = end - 1
            while k >= 0 and chunk[k] == 92:
                bs += 1
                k -= 1
            if bs % 2 == 0:
                break
            end = chunk.find(b") Tj", end + 1)
        if end <= 0:
            continue

        tb = chunk[:end]
        if tb in STATIC_DECORATIVE_BYTES:
            continue
        if _is_static_ladder_digit(x, y, tb):
            continue

        decoded = _unescape_pdf_bytes(tb)
        if decoded:
            texts.append((x, y, decoded))

    images: list[ImageToken] = []
    iparts = raw.split(b" Do Q")
    for idx in range(len(iparts) - 1):
        seg = iparts[idx][-64:].rsplit(None, 4)
        if len(seg) < 4 or seg[-2] != b"cm" or not seg[-1].startswith(b"/"):
            continue
        try:
            ix = float(seg[-4])
            iy = float(seg[-3])
        except ValueError:
            continue
        iname = seg[-1][1:].decode("ascii", errors="ignore")
        role = image_roles.get(iname)
        if role is not None and role != "LOGO":
            images.append((ix, iy, role))

    return StreamTokens(texts=texts, images=images)


def _clean_team_name(raw_name: str | None) -> str | None:
    if not raw_name:
        return None
    cleaned = _RE_WHITESPACE.sub(" ", raw_name).strip()
    return cleaned or None


def _parse_header_date_time(raw_date: str) -> tuple[str | None, str | None, Season | None]:
    """Parse French header date/time string into (ISO date, HH:MM time, Season)."""
    iso_date: str | None = None
    season: Season | None = None
    time_str: str | None = None

    if tm := _RE_TIME_HEADER.search(raw_date):
        hour, minute = int(tm.group(1)), int(tm.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            time_str = f"{hour:02d}:{minute:02d}"

    parsed_dt: dt_date | None = None
    if dm := _RE_DATE_FR.search(raw_date):
        month = _MONTHS_FR.get(dm.group(2).lower())
        if month:
            try:
                parsed_dt = dt_date(int(dm.group(3)), month, int(dm.group(1)))
            except ValueError:
                parsed_dt = None
    elif dm_num := _RE_DATE_NUM.search(raw_date):
        year = int(dm_num.group(3))
        if year < 100:
            year += 2000
        try:
            parsed_dt = dt_date(year, int(dm_num.group(2)), int(dm_num.group(1)))
        except ValueError:
            parsed_dt = None

    if parsed_dt is not None:
        iso_date = parsed_dt.isoformat()
        start_year = parsed_dt.year if parsed_dt.month >= 8 else parsed_dt.year - 1
        season = Season(start_year=start_year)

    return iso_date, time_str, season


def extract_header(tokens: StreamTokens) -> HeaderData:
    """Extract match metadata and home/away A/B orientation from header tokens."""
    hdr = HeaderData()

    for x, y, txt in tokens.texts:
        if y < 520.0:
            continue
        if x < 115.0 and 520.0 <= y <= 545.0:
            hdr.competition_entity = txt
        elif 114.0 <= x <= 600.0 and 555.0 <= y <= 565.0:
            hdr.competition_name = txt
        elif x >= 680.0 and 555.0 <= y <= 565.0:
            if m := _RE_MATCH_JOUR.search(txt):
                hdr.code = m.group(1)
                hdr.journee = m.group(2)
        elif x >= 650.0 and 544.0 <= y <= 554.0:
            hdr.raw_date = txt
            hdr.date, hdr.time, hdr.season = _parse_header_date_time(txt)
        elif 114.0 <= x <= 400.0 and 548.0 <= y <= 554.0:
            val = txt[6:].strip() if txt.startswith("Ville:") else txt
            hdr.city = val or None
        elif 114.0 <= x <= 390.0 and 539.0 <= y <= 546.0:
            val = txt[6:].strip() if txt.startswith("Salle:") else txt
            hdr.venue = val or None
        elif 390.0 <= x <= 600.0 and 539.0 <= y <= 546.0:
            if "|" in txt:
                cat_part, gen_part = (part.strip() for part in txt.split("|", 1))
                hdr.category = cat_part or None
                hdr.gender = gen_part or None
            else:
                hdr.category = txt
        elif 522.0 <= y <= 533.0:
            if 115.0 <= x <= 430.0:
                hdr.left_team_name = _clean_team_name(txt)
            elif 440.0 <= x <= 750.0:
                hdr.right_team_name = _clean_team_name(txt)

    # Determine A/B assignment deterministically from the header A/B icon positions.
    for ix, iy, role in tokens.images:
        if 520.0 <= iy <= 535.0 and role in ("ICON_A", "ICON_B"):
            if 395.0 <= ix <= 425.0:
                hdr.left_is_team_a = role == "ICON_A"
                break
            if 425.0 < ix <= 455.0:
                hdr.left_is_team_a = role == "ICON_B"
                break

    return hdr


def _clean_licence(val: str | None) -> str | None:
    if not val:
        return None
    cleaned = val.strip()
    if not cleaned or cleaned == "0":
        return None
    return cleaned


def _cluster_rows_by_y(
    items: Sequence[tuple[float, float, str]],
    *,
    tolerance: float = 1.8,
) -> list[tuple[float, list[tuple[float, str]]]]:
    """Group ``(x, y, txt)`` tokens into visual rows top-to-bottom without bucket-boundary splits."""
    if not items:
        return []
    ordered = sorted(items, key=lambda item: (-item[1], item[0]))
    rows: list[tuple[float, list[tuple[float, str]]]] = []
    anchor_y = ordered[0][1]
    current: list[tuple[float, str]] = [(ordered[0][0], ordered[0][2])]
    for x, y, txt in ordered[1:]:
        if abs(anchor_y - y) <= tolerance:
            current.append((x, txt))
        else:
            current.sort(key=lambda cell: cell[0])
            rows.append((anchor_y, current))
            anchor_y = y
            current = [(x, txt)]
    current.sort(key=lambda cell: cell[0])
    rows.append((anchor_y, current))
    return rows


def _parse_roster_rows(
    row_tokens: list[TextToken],
    *,
    is_left: bool,
    captain_ys: Sequence[float],
) -> tuple[list[PlayerRecord], str | None]:
    """Group player or libero tokens by Y row and match captain circle icons."""
    jersey_max_x = ROSTER_LEFT_JERSEY_MAX_X if is_left else ROSTER_RIGHT_JERSEY_MAX_X
    name_max_x = ROSTER_LEFT_NAME_MAX_X if is_left else ROSTER_RIGHT_NAME_MAX_X

    clustered = _cluster_rows_by_y(row_tokens, tolerance=1.8)
    players: list[PlayerRecord] = []
    seen: set[tuple[str | None, str, str | None]] = set()
    captain_jersey: str | None = None

    for y_key, cells in clustered:
        row: dict[str, str] = {}
        for x, txt in cells:
            if x <= jersey_max_x:
                row["jersey"] = txt
            elif x <= name_max_x:
                row["name"] = txt
            else:
                row["licence"] = txt
        name = row.get("name")
        if not name or name in ("Nom Prénom", "NOM Prénom"):
            continue
        jersey = row.get("jersey")
        licence = _clean_licence(row.get("licence"))
        key = (jersey, name, licence)
        if key in seen:
            continue
        seen.add(key)

        is_captain = any(abs(y_key - cy - 2.75) <= 2.5 or abs(y_key - cy) <= 4.0 for cy in captain_ys)
        if is_captain and jersey and captain_jersey is None:
            captain_jersey = jersey

        players.append(
            PlayerRecord(
                jersey=jersey,
                name=name,
                licence=licence,
                is_captain=is_captain,
            )
        )

    return players, captain_jersey


def _parse_official_rows(row_tokens: list[TextToken], *, is_left: bool) -> list[CoachRecord]:
    """Group team official tokens (role, name, licence) by Y row and deduplicate."""
    role_max_x = ROSTER_LEFT_JERSEY_MAX_X if is_left else ROSTER_RIGHT_JERSEY_MAX_X
    name_max_x = ROSTER_LEFT_NAME_MAX_X if is_left else ROSTER_RIGHT_NAME_MAX_X

    coaches: list[CoachRecord] = []
    seen: set[tuple[str, str, str | None]] = set()
    for _y_key, cells in _cluster_rows_by_y(row_tokens, tolerance=1.8):
        row: dict[str, str] = {}
        for x, txt in cells:
            if x <= role_max_x:
                row["role"] = txt.upper().rstrip(".")
            elif x <= name_max_x:
                row["name"] = txt
            else:
                row["licence"] = txt
        name = row.get("name")
        role = row.get("role")
        if not name or not role:
            continue
        licence = _clean_licence(row.get("licence"))
        key = (role, name, licence)
        if key in seen:
            continue
        seen.add(key)
        coaches.append(CoachRecord(role=role, name=name, licence=licence))
    return coaches


def extract_rosters(
    tokens: StreamTokens,
    hdr: HeaderData,
) -> tuple[TeamDataRecord, TeamDataRecord]:
    """Extract players, liberos, captains, and coaches using sequential section markers.

    Relying on FPDF's sequential section anchors (``N°`` -> ``LIBEROS`` ->
    ``OFFICIELS`` -> ``SIGNATURES``) prevents overflowing or duplicated player
    lists from spilling into liberos or officials.
    """
    section = "WAIT"
    players_l: list[TextToken] = []
    players_r: list[TextToken] = []
    liberos_l: list[TextToken] = []
    liberos_r: list[TextToken] = []
    officials_l: list[TextToken] = []
    officials_r: list[TextToken] = []

    for x, y, txt in tokens.texts:
        if x < 570.0:
            continue
        if section == "WAIT":
            if txt == "N°" and y >= 310.0:
                section = "PLAYERS"
            continue
        if txt in ("N°", "Nom Prénom", "Licence") and y >= 310.0:
            continue
        if txt == "LIBEROS":
            section = "LIBEROS"
            continue
        if txt == "OFFICIELS":
            section = "OFFICIELS"
            continue
        if txt == "SIGNATURES":
            break

        if section == "PLAYERS":
            # Skip the duplicated team-name header line at y ~ 325.61 if encountered.
            if y >= 318.0:
                continue
            if x < ROSTER_X_SPLIT:
                players_l.append((x, y, txt))
            else:
                players_r.append((x, y, txt))
        elif section == "LIBEROS":
            if x < ROSTER_X_SPLIT:
                liberos_l.append((x, y, txt))
            else:
                liberos_r.append((x, y, txt))
        elif section == "OFFICIELS":
            if x < ROSTER_X_SPLIT:
                officials_l.append((x, y, txt))
            else:
                officials_r.append((x, y, txt))

    cap_ys_l: list[float] = []
    cap_ys_r: list[float] = []
    for ix, iy, role in tokens.images:
        if role != "CIRCLE":
            continue
        if abs(ix - ROSTER_LEFT_CAPTAIN_X) <= 3.0 and iy <= 315.0:
            cap_ys_l.append(iy)
        elif abs(ix - ROSTER_RIGHT_CAPTAIN_X) <= 3.0 and iy <= 315.0:
            cap_ys_r.append(iy)

    p_left, cap_left = _parse_roster_rows(players_l, is_left=True, captain_ys=cap_ys_l)
    p_right, cap_right = _parse_roster_rows(players_r, is_left=False, captain_ys=cap_ys_r)

    lib_left, _ = _parse_roster_rows(liberos_l, is_left=True, captain_ys=())
    lib_right, _ = _parse_roster_rows(liberos_r, is_left=False, captain_ys=())
    for lib in lib_left:
        lib.is_libero = True
    for lib in lib_right:
        lib.is_libero = True

    _mark_liberos_on_roster(p_left, lib_left)
    _mark_liberos_on_roster(p_right, lib_right)

    coaches_left = _parse_official_rows(officials_l, is_left=True)
    coaches_right = _parse_official_rows(officials_r, is_left=False)

    team_left = TeamDataRecord(
        is_A_team=hdr.left_is_team_a,
        is_Left_team=True,
        team_name=hdr.left_team_name,
        captain_jersey=cap_left,
        players=p_left,
        liberos=lib_left,
        coaches=coaches_left,
    )
    team_right = TeamDataRecord(
        is_A_team=not hdr.left_is_team_a,
        is_Left_team=False,
        team_name=hdr.right_team_name,
        captain_jersey=cap_right,
        players=p_right,
        liberos=lib_right,
        coaches=coaches_right,
    )
    return team_left, team_right


def _mark_liberos_on_roster(players: list[PlayerRecord], liberos: list[PlayerRecord]) -> None:
    """Propagate libero flag from LIBEROS table to matching players in main roster."""
    if not liberos or not players:
        return
    lib_licences = {lib.licence for lib in liberos if lib.licence}
    lib_names = {lib.name for lib in liberos}
    for player in players:
        if (player.licence and player.licence in lib_licences) or player.name in lib_names:
            player.is_libero = True


def extract_referees(tokens: StreamTokens) -> list[RefereeRecord]:
    """Extract all match officials from the APPROBATION / Arbitres section."""
    ref_tokens: list[TextToken] = [
        (x, y, txt)
        for x, y, txt in tokens.texts
        if 125.0 <= x <= 420.0
        and 55.0 <= y <= 152.0
        and txt not in ("APPROBATION", "Arbitres", "Juges", "Lignes")
    ]

    referees: list[RefereeRecord] = []
    for y_key, cells in _cluster_rows_by_y(ref_tokens, tolerance=1.8):
        role: RoleReferee | None = None
        name: str | None = None
        entity: str | None = None
        licence: str | None = None

        for x, txt in cells:
            if x < 155.0:
                role = _map_referee_role(txt)
            elif x < 255.0:
                name = txt
            elif x < 282.0:
                entity = _clean_licence(txt)
            else:
                licence = _clean_licence(txt)

        if not name:
            continue
        if role is None:
            # Rows below R.Salle (y < 93) belong to Juges de Lignes.
            if y_key < 93.0:
                role = RoleReferee.JUGE_LIGNE
            else:
                continue

        referees.append(
            RefereeRecord(
                licence=licence,
                name=name,
                entity=entity,
                role=role,
            )
        )
    return referees


def _map_referee_role(label: str) -> RoleReferee | None:
    up = label.upper().strip()
    if up.startswith("1"):
        return RoleReferee.PREMIER
    if up.startswith("2"):
        return RoleReferee.SECOND
    if up.startswith("MARQ") and "ASS" in up:
        return RoleReferee.MARQUEUR_ASSISTANT
    if up.startswith("MARQ"):
        return RoleReferee.MARQUEUR
    if "SALLE" in up:
        return RoleReferee.RESPONSABLE_SALLE
    if "JUGE" in up or "LIGNE" in up:
        return RoleReferee.JUGE_LIGNE
    return None


def _parse_duration_minutes(val: str | None) -> int | None:
    if not val:
        return None
    cleaned = val.strip().rstrip("'").lower()
    if cleaned.endswith("min"):
        cleaned = cleaned[:-3].strip()
    return int(cleaned) if cleaned.isdigit() else None


def _parse_int(val: str | None) -> int | None:
    if val is None:
        return None
    s = val.strip()
    return int(s) if s.isdigit() else None


def extract_results(tokens: StreamTokens) -> ResultsData:
    """Extract RESULTATS summary table, REMARQUES, and SANCTIONS."""
    res = ResultsData()
    res_tokens: list[TextToken] = []
    rem_tokens: list[TextToken] = []
    sanc_tokens: list[TextToken] = []

    for x, y, txt in tokens.texts:
        if 422.0 <= x <= 568.0 and 55.0 <= y <= 165.0:
            if txt in ("RESULTATS", "G"):
                continue
            res_tokens.append((x, y, txt))
        elif 130.0 <= x <= 568.0 and 170.0 <= y <= 235.0:
            if txt != "REMARQUES":
                rem_tokens.append((x, y, txt))
        elif 14.0 <= x <= 128.0 and 70.0 <= y <= 210.0:
            if txt != "SANCTIONS":
                sanc_tokens.append((x, y, txt))

    if rem_tokens:
        rem_tokens.sort(key=lambda t: (-round(t[1], 1), t[0]))
        res.remarks = " ".join(t[2] for t in rem_tokens).strip() or None

    if sanc_tokens:
        res.sanctions = _parse_sanctions(sanc_tokens)

    # Parse RESULTATS top-to-bottom (descending FPDF Y).
    in_time_row = False
    for _y_key, cells in _cluster_rows_by_y(res_tokens, tolerance=1.8):
        joined = " ".join(c[1] for c in cells)

        if "Début" in joined and "Fin" in joined:
            in_time_row = True
            continue
        if in_time_row:
            in_time_row = False
            for cx, ctxt in cells:
                if cx < 475.0:
                    res.start_time = ctxt
                elif cx < 520.0:
                    res.end_time = ctxt
                else:
                    res.duration = ctxt
            continue

        if any(c[1].startswith("Vainqueur") for c in cells):
            winner_parts: list[str] = []
            for cx, ctxt in cells:
                if ctxt.startswith("Vainqueur"):
                    rest = ctxt[len("Vainqueur:") :].strip()
                    if rest:
                        winner_parts.append(rest)
                elif cx >= 540.0 and "/" in ctxt:
                    res.winner_score_str = ctxt
                else:
                    winner_parts.append(ctxt)
            winner_str = " ".join(winner_parts).strip()
            if winner_str and winner_str.lower() != "xxxxx":
                res.winner = winner_str
            continue

        # Classify numeric columns by exact FPDF X intervals.
        a_t = a_r = a_g = a_p = set_num = dur_set = dur_tot = b_p = b_g = b_r = b_t = None
        for cx, ctxt in cells:
            if 425.0 <= cx <= 435.0:
                a_t = _parse_int(ctxt)
            elif 436.0 <= cx <= 447.0:
                a_r = _parse_int(ctxt)
            elif 448.0 <= cx <= 457.0:
                a_g = _parse_int(ctxt)
            elif 458.0 <= cx <= 474.0:
                a_p = _parse_int(ctxt)
            elif 477.0 <= cx <= 485.0:
                set_num = _parse_int(ctxt)
            elif 486.0 <= cx < 496.0:
                dur_tot = _parse_duration_minutes(ctxt)
            elif 496.0 <= cx <= 513.0:
                dur_set = _parse_duration_minutes(ctxt)
            elif 514.0 <= cx <= 526.0:
                b_p = _parse_int(ctxt)
            elif 527.0 <= cx <= 537.0:
                b_g = _parse_int(ctxt)
            elif 538.0 <= cx <= 549.0:
                b_r = _parse_int(ctxt)
            elif 550.0 <= cx <= 565.0:
                b_t = _parse_int(ctxt)

        if set_num is not None and 1 <= set_num <= 5:
            res.sets_summary[set_num] = SetSummaryData(
                number=set_num,
                timeouts_a=a_t,
                replacements_a=a_r,
                won_a=a_g,
                points_a=a_p,
                duration_minutes=dur_set,
                points_b=b_p,
                won_b=b_g,
                replacements_b=b_r,
                timeouts_b=b_t,
            )
        elif dur_tot is not None or (a_g is not None and b_g is not None and set_num is None and dur_set is None):
            # Totals row (set_num is absent, total duration sits in [486, 496)).
            res.total_timeouts_a = a_t
            res.total_replacements_a = a_r
            res.sets_a = a_g
            res.total_points_a = a_p
            res.total_duration_minutes = dur_tot if dur_tot is not None else dur_set
            res.total_points_b = b_p
            res.sets_b = b_g
            res.total_replacements_b = b_r
            res.total_timeouts_b = b_t

    return res


def _parse_sanctions(sanc_tokens: list[TextToken]) -> list[SanctionRecord]:
    """Parse any rows present in the SANCTIONS table."""
    sanctions: list[SanctionRecord] = []
    for _y_key, cells in _cluster_rows_by_y(sanc_tokens, tolerance=1.8):
        sanction_type: TypeSanction | None = None
        player_jersey: str | None = None
        team: str | None = None
        set_number: int | None = None
        score: tuple[int, int] | None = None

        for cx, ctxt in cells:
            if cx < 30.0:
                sanction_type = TypeSanction.AVERTISSEMENT
                player_jersey = ctxt
            elif cx < 44.0:
                sanction_type = TypeSanction.PENALITE
                player_jersey = ctxt
            elif cx < 58.0:
                sanction_type = TypeSanction.EXPULSION
                player_jersey = ctxt
            elif cx < 70.0:
                sanction_type = TypeSanction.DISQUALIFICATION
                player_jersey = ctxt
            elif cx < 85.0 and ctxt.upper() in ("A", "B"):
                team = ctxt.upper()
            elif cx < 100.0 and ctxt.isdigit():
                set_number = int(ctxt)
            elif m := _RE_SCORE_PAIR.match(ctxt):
                score = (int(m.group(1)), int(m.group(2)))

        if sanction_type and team and set_number is not None:
            sanctions.append(
                SanctionRecord(
                    sanction_type=sanction_type,
                    team=team,
                    set_number=set_number,
                    score=score,
                    player_jersey=player_jersey,
                )
            )
    return sanctions


def _parse_score_pair(txt: str) -> tuple[int, int] | None:
    if m := _RE_SCORE_PAIR.match(txt.strip()):
        return int(m.group(1)), int(m.group(2))
    return None


@dataclass(slots=True)
class _ParsedPanel:
    """Internal raw extraction of one geometric set panel before A/B or Home/Away mapping."""

    team_label: str | None = None  # "A" or "B" from ICON_A / ICON_B
    begin_time: str | None = None
    end_time: str | None = None
    first_server: bool | None = None  # True = S, False = R
    court_switch_score: tuple[int, int] | None = None
    team_data: TeamSetDataRecord = field(default_factory=TeamSetDataRecord)


def _extract_panel(tokens: StreamTokens, panel: SetPanelGeometry) -> _ParsedPanel:
    """Extract all data from a single set panel using exact FPDF grid coordinates."""
    parsed = _ParsedPanel()
    data = parsed.team_data

    # 1. Identify Team A / B from icon at (panel.icon_x, panel.icon_y).
    for ix, iy, role in tokens.images:
        if role in ("ICON_A", "ICON_B") and abs(ix - panel.icon_x) <= 4.0 and abs(iy - panel.icon_y) <= 4.0:
            parsed.team_label = "A" if role == "ICON_A" else "B"
            data.is_A_team = parsed.team_label == "A"
            break

    # Collect CIRCLE positions inside this panel (closed subs & final service point).
    sub_circle_cols: set[int] = set()
    srv_circles: list[tuple[int, float]] = []  # (col_idx, y)
    for ix, iy, role in tokens.images:
        if role != "CIRCLE":
            continue
        if panel.grid_x0 <= ix <= panel.grid_x1:
            col_idx = max(1, min(6, int((ix - panel.grid_x0) / POSITION_COL_WIDTH) + 1))
            if abs(iy - panel.sub_circle_y) <= 3.0:
                sub_circle_cols.add(col_idx)
            elif panel.srv_rows_y[3] - 4.0 <= iy <= panel.srv_rows_y[0] + 2.0:
                srv_circles.append((col_idx, iy))

    sub_players: dict[int, str] = {}
    sub_score1: dict[int, tuple[int, int]] = {}
    sub_score2: dict[int, tuple[int, int]] = {}
    srv_rows: dict[tuple[int, int], int] = {}
    timeout_rows: dict[int, TimeoutRecord] = {}

    y_min = panel.timeout_rows_y[1] - 3.5
    y_max = panel.header_y + 3.5

    for x, y, txt in tokens.texts:
        if y < y_min or y > y_max:
            continue

        # Panel header row (time, S/R, Pts X:Y).
        if abs(y - panel.header_y) <= 3.0 and panel.header_x0 <= x <= panel.header_x1:
            if txt.startswith("Début:") or txt.startswith("Fin:"):
                if tm := _RE_SET_HEADER_TIME.search(txt):
                    if txt.startswith("Début:"):
                        parsed.begin_time = tm.group(1)
                    else:
                        parsed.end_time = tm.group(1)
                if srm := _RE_SET_HEADER_SR.search(txt):
                    parsed.first_server = srm.group(1) == "S"
            elif m_pts := _RE_PTS_SWITCH.search(txt):
                parsed.court_switch_score = (int(m_pts.group(1)), int(m_pts.group(2)))
            continue

        # Timeouts column.
        if panel.timeout_x0 <= x <= panel.timeout_x1:
            for row_idx, ty in enumerate(panel.timeout_rows_y):
                if abs(y - ty) <= 2.5:
                    if pair := _parse_score_pair(txt):
                        timeout_rows[row_idx] = TimeoutRecord(team_score=pair[0], opponent_score=pair[1])
                    break
            continue

        # Main 6-column position grid.
        if panel.grid_x0 <= x <= panel.grid_x1:
            col_idx = max(1, min(6, int((x - panel.grid_x0) / POSITION_COL_WIDTH) + 1))

            if abs(y - panel.formation_y) <= 2.5:
                if txt != "-1" and txt.isdigit():
                    data.formation[col_idx] = txt
            elif abs(y - panel.sub_player_y) <= 2.5:
                if txt != "-1" and txt.isdigit():
                    sub_players[col_idx] = txt
            elif abs(y - panel.sub_score1_y) <= 2.5:
                if pair := _parse_score_pair(txt):
                    sub_score1[col_idx] = pair
            elif abs(y - panel.sub_score2_y) <= 2.5:
                if pair := _parse_score_pair(txt):
                    sub_score2[col_idx] = pair
            else:
                for row_idx, sy in enumerate(panel.srv_rows_y):
                    if abs(y - sy) <= 2.5:
                        up = txt.upper()
                        if up == "X" and col_idx == 1 and row_idx == 0:
                            data.had_initial_x = True
                        elif txt.isdigit():
                            srv_rows[(row_idx, col_idx)] = int(txt)
                        break

    data.first_server = parsed.first_server

    # Assemble timeouts ordered by row (0, 1).
    for row_idx in sorted(timeout_rows.keys()):
        data.timeouts.append(timeout_rows[row_idx])

    # Assemble substitutions in position order (I..VI), ensuring chronological score order.
    for col_idx in sorted(sub_players.keys()):
        sub_jersey = sub_players[col_idx]
        starter_jersey = data.formation.get(col_idx)
        sc1 = sub_score1.get(col_idx)
        sc2 = sub_score2.get(col_idx)
        if sc1 is not None and sc2 is not None and (sc1[0] + sc1[1]) > (sc2[0] + sc2[1]):
            sc1, sc2 = sc2, sc1
        is_closed = col_idx in sub_circle_cols or sc2 is not None

        data.replacements.append(
            ReplacementRecord(
                player_in=sub_jersey,
                player_out=starter_jersey,
                position=col_idx,
                team_score=sc1[0] if sc1 else None,
                opponent_score=sc1[1] if sc1 else None,
                is_closed=is_closed,
            )
        )
        if sc2 is not None:
            data.replacements.append(
                ReplacementRecord(
                    player_in=starter_jersey,
                    player_out=sub_jersey,
                    position=col_idx,
                    team_score=sc2[0],
                    opponent_score=sc2[1],
                    is_closed=True,
                )
            )

    # Assemble service turns per position (1..6) in chronological row order (0..3).
    services: dict[int, list[int]] = {}
    for row_idx in range(len(panel.srv_rows_y)):
        for col_idx in range(1, 7):
            val = srv_rows.get((row_idx, col_idx))
            if val is not None:
                services.setdefault(col_idx, []).append(val)
    data.services = services

    # Identify final service position from CIRCLE icon inside service rows.
    if srv_circles:
        # Take the bottom-most circled service position (lowest FPDF Y).
        srv_circles.sort(key=lambda item: item[1])
        data.final_service_position = srv_circles[0][0]

    return parsed


def _merge_set5_panels(p1: _ParsedPanel, p3: _ParsedPanel) -> _ParsedPanel:
    """Merge Set 5 Panel 1 (pre-switch) and Panel 3 (post-switch) for the same team.

    Panel 1 carries ``begin_time``, ``first_server`` (S/R), pre-switch timeouts,
    and sometimes the ``CIRCLE`` for ``final_service_position``.
    Panel 3 carries the complete post-switch formations, substitutions, service
    turns, ``court_switch_score``, and post-switch timeouts.
    """
    merged_data = p3.team_data if (p3.team_data.formation or p3.team_data.services) else p1.team_data
    merged_data.first_server = p1.first_server
    merged_data.had_initial_x = p3.team_data.had_initial_x or p1.team_data.had_initial_x
    if merged_data.final_service_position is None:
        merged_data.final_service_position = p1.team_data.final_service_position
    if not merged_data.replacements and p1.team_data.replacements:
        merged_data.replacements = list(p1.team_data.replacements)
    combined_timeouts = list(p1.team_data.timeouts) + list(p3.team_data.timeouts)
    merged_data.timeouts = combined_timeouts
    return _ParsedPanel(
        team_label=p1.team_label or p3.team_label,
        begin_time=p1.begin_time,
        end_time=p1.end_time,
        first_server=p1.first_server,
        court_switch_score=p3.court_switch_score,
        team_data=merged_data,
    )


def extract_sets(
    tokens: StreamTokens,
    hdr: HeaderData,
    res: ResultsData,
) -> list[SetRecord]:
    """Extract all played sets (1..5), mapping Team A/B cleanly to Home (Left) and Away (Right)."""
    # Extract raw panels for all 5 visual set boxes first so a best-of-3 tie-break
    # printed in the 3-panel box 5 (with box 3 empty) can be mapped cleanly to Set 3.
    raw_boxes: dict[int, list[_ParsedPanel]] = {
        box_num: [_extract_panel(tokens, geom) for geom in SET_PANELS[box_num]]
        for box_num in range(1, 6)
    }

    box3_has_panels = any(p.team_label is not None for p in raw_boxes[3])
    box5_has_panels = any(p.team_label is not None for p in raw_boxes[5])
    tiebreak_in_box5 = (
        not box3_has_panels
        and box5_has_panels
        and 3 in res.sets_summary
        and 5 not in res.sets_summary
    )

    sets_list: list[SetRecord] = []
    for box_num in range(1, 6):
        extracted = raw_boxes[box_num]
        if box_num == 3 and tiebreak_in_box5:
            continue
        s_num = 3 if (box_num == 5 and tiebreak_in_box5) else box_num
        summary = res.sets_summary.get(s_num)

        court_switch_score: tuple[int, int] | None = None
        if box_num == 5 and len(extracted) == 3:
            merged_p1 = _merge_set5_panels(extracted[0], extracted[2])
            if merged_p1.court_switch_score is not None:
                # Panel 3 header prints ``Pts <Panel3_team>:<Panel2_team>``; orient to (Home, Away).
                p3_is_home = (
                    (merged_p1.team_label == "A" and hdr.left_is_team_a)
                    or (merged_p1.team_label == "B" and not hdr.left_is_team_a)
                )
                sw_p3, sw_p2 = merged_p1.court_switch_score
                court_switch_score = (sw_p3, sw_p2) if p3_is_home else (sw_p2, sw_p3)
            extracted = [merged_p1, extracted[1]]

        panel_a: _ParsedPanel | None = None
        panel_b: _ParsedPanel | None = None
        for p in extracted:
            if p.team_label == "A" and panel_a is None:
                panel_a = p
            elif p.team_label == "B" and panel_b is None:
                panel_b = p

        has_summary_data = summary is not None and (
            summary.points_a is not None
            or summary.points_b is not None
            or summary.won_a is not None
            or summary.won_b is not None
        )
        if panel_a is None and panel_b is None and not has_summary_data:
            continue

        data_a = panel_a.team_data if panel_a is not None else TeamSetDataRecord(is_A_team=True)
        data_b = panel_b.team_data if panel_b is not None else TeamSetDataRecord(is_A_team=False)

        begin_time = next((p.begin_time for p in extracted if p.begin_time), None)
        end_time = next((p.end_time for p in extracted if p.end_time), None)

        if summary is not None:
            data_a.points = summary.points_a
            data_b.points = summary.points_b
            data_a.won = bool(summary.won_a) if summary.won_a is not None else None
            data_b.won = bool(summary.won_b) if summary.won_b is not None else None
            data_a.timeouts_count = summary.timeouts_a
            data_b.timeouts_count = summary.timeouts_b
            data_a.replacements_count = summary.replacements_a
            data_b.replacements_count = summary.replacements_b

        # Map Team A / B to Match Left (Home) and Match Right (Away).
        if hdr.left_is_team_a:
            left_data, right_data = data_a, data_b
        else:
            left_data, right_data = data_b, data_a

        first_serving_side: Side | None = None
        if left_data.first_server is True or right_data.first_server is False:
            first_serving_side = Side.HOME
        elif right_data.first_server is True or left_data.first_server is False:
            first_serving_side = Side.AWAY

        score_pair: tuple[int, int] | None = None
        if left_data.points is not None and right_data.points is not None:
            score_pair = (left_data.points, right_data.points)

        sets_list.append(
            SetRecord(
                number=s_num,
                score=score_pair,
                score_a=data_a.points,
                score_b=data_b.points,
                left_team_data=left_data,
                right_team_data=right_data,
                first_serving_side=first_serving_side,
                begin_time=begin_time,
                end_time=end_time,
                duration_minutes=summary.duration_minutes if summary else None,
                court_switch_score=court_switch_score,
            )
        )

    return sets_list
