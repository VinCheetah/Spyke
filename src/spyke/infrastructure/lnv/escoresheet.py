"""Deterministic coordinate-based parser for LNV eScoresheet PDFs (Synactis PDF In-The-Box)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date as dt_date
from pathlib import Path

import pymupdf

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RoleReferee, Side, TypeSanction
from spyke.infrastructure.ffvb.dto import (
    CoachRecord,
    FdmeRecord,
    PlayerRecord,
    RefereeRecord,
    ReplacementRecord,
    SanctionRecord,
    SetRecord,
    TeamDataRecord,
    TeamSetDataRecord,
    TimeoutRecord,
)

_RE_WS = re.compile(r"\s+")
_RE_SCORE_PAIR = re.compile(r"^(\d+)\s*:\s*(\d+)$")
_RE_DUR_MIN = re.compile(r"^'?(\d+)$")
_RE_DOT_TIME = re.compile(r"^(\d{1,2})[.:hH](\d{2})$")
_RE_SWITCH_SCORE = re.compile(r"(\d+)\s*:\s*(\d+)")
_RE_DATE_NUM_EN = re.compile(r"(\d{1,2})\s+([A-Za-zéûÉÛ\.]+)\s+(\d{4})")
_MONTHS_MAP: dict[str, int] = {
    "jan": 1,
    "janv": 1,
    "janvier": 1,
    "january": 1,
    "feb": 2,
    "fev": 2,
    "fév": 2,
    "févr": 2,
    "fevrier": 2,
    "février": 2,
    "february": 2,
    "mar": 3,
    "mars": 3,
    "march": 3,
    "apr": 4,
    "avr": 4,
    "avril": 4,
    "april": 4,
    "mai": 5,
    "may": 5,
    "jun": 6,
    "juin": 6,
    "june": 6,
    "jul": 7,
    "juil": 7,
    "juillet": 7,
    "july": 7,
    "aug": 8,
    "aou": 8,
    "août": 8,
    "aout": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "septembre": 9,
    "september": 9,
    "oct": 10,
    "octobre": 10,
    "october": 10,
    "nov": 11,
    "novembre": 11,
    "november": 11,
    "dec": 12,
    "déc": 12,
    "decembre": 12,
    "décembre": 12,
    "december": 12,
}

_OFFICIAL_ROLE_MAP: dict[str, str] = {
    "C": "EA",
    "COACH": "EA",
    "AC": "EB",
    "ASSISTANT": "EB",
    "T": "SO",
    "M": "ME",
    "P": "SO",
    "D": "ME",
}

_REFEREE_ROLE_MAP: dict[str, RoleReferee] = {
    "1°": RoleReferee.PREMIER,
    "1ER": RoleReferee.PREMIER,
    "1": RoleReferee.PREMIER,
    "2°": RoleReferee.SECOND,
    "2EME": RoleReferee.SECOND,
    "2ÈME": RoleReferee.SECOND,
    "2": RoleReferee.SECOND,
    "SUPERVISEUR": RoleReferee.RESPONSABLE_SALLE,
    "MARQUEUR": RoleReferee.MARQUEUR,
    "ASSISTANT": RoleReferee.MARQUEUR_ASSISTANT,
    "CHALLENGE": RoleReferee.RESPONSABLE_SALLE,
}

_SANCTION_BY_X: list[tuple[float, float, TypeSanction]] = [
    (0.0, 11.5, TypeSanction.AVERTISSEMENT),
    (11.5, 22.5, TypeSanction.PENALITE),
    (22.5, 33.5, TypeSanction.EXPULSION),
    (33.5, 45.0, TypeSanction.DISQUALIFICATION),
]


@dataclass(frozen=True, slots=True)
class _Span:
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    text: str

    @property
    def cx(self) -> float:
        return 0.5 * (self.x0 + self.x1)

    @property
    def cy(self) -> float:
        return 0.5 * (self.y0 + self.y1)


@dataclass(frozen=True, slots=True)
class _PanelAnchor:
    set_number: int
    panel_index: int  # 0=Left, 1=Right, 2=Set5-Panel3
    y_hdr: float
    col_xs: tuple[float, float, float, float, float, float]
    x_min: float
    x_max: float


@dataclass(slots=True)
class _ParsedPanel:
    team_letter: str | None = None
    team_name: str | None = None
    flag_sr: str | None = None
    formation: dict[int, str] = field(default_factory=dict)
    services: dict[int, list[int]] = field(default_factory=dict)
    had_initial_x: bool = False
    final_service_position: int | None = None
    timeouts: list[TimeoutRecord] = field(default_factory=list)
    replacements: list[ReplacementRecord] = field(default_factory=list)


def is_lnv_escoresheet_page(page: pymupdf.Page) -> bool:
    """Return True if a PyMuPDF page is an LNV eScoresheet (Synactis format)."""
    text = page.get_text("text") or ""
    return "Ordre du service" in text and "Rondes de" in text


def is_lnv_escoresheet_bytes(data: bytes) -> bool:
    """Return True if *data* is a valid LNV eScoresheet PDF (Synactis format)."""
    if not data or not data.startswith(b"%PDF"):
        return False
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return False
    try:
        if len(doc) == 0:
            return False
        return is_lnv_escoresheet_page(doc[0])
    finally:
        doc.close()


def _normalize_ascii(text: str) -> str:
    return (
        unicodedata.normalize("NFKD", text or "")
        .encode("ascii", "ignore")
        .decode("ascii")
        .upper()
        .strip()
    )


def _clean_text(text: str) -> str:
    return _RE_WS.sub(" ", text or "").strip()


def _format_hhmm(raw: str | None) -> str | None:
    if not raw:
        return None
    m = _RE_DOT_TIME.search(raw.strip())
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return f"{hh:02d}:{mm:02d}"
    return None


def _parse_hhmm_minutes(raw: str | None) -> int | None:
    if not raw:
        return None
    m = _RE_DOT_TIME.search(raw.strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _extract_spans(page: pymupdf.Page) -> list[_Span]:
    """Extract readable spans (keeping font size to cleanly filter 4pt points ladders)."""
    spans: list[_Span] = []
    text_dict = page.get_text("dict")
    for block in text_dict.get("blocks", []):
        for line in block.get("lines", []):
            for sp in line.get("spans", []):
                txt = _clean_text(str(sp.get("text") or ""))
                if not txt:
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                spans.append(
                    _Span(
                        x0=float(x0),
                        y0=float(y0),
                        x1=float(x1),
                        y1=float(y1),
                        size=float(sp.get("size") or 0.0),
                        text=txt,
                    )
                )
    return spans


def _extract_curve_boxes(page: pymupdf.Page) -> list[tuple[float, float, float, float]]:
    """Extract bounding boxes of small curved drawings (circles & rounded captain boxes)."""
    boxes: list[tuple[float, float, float, float]] = []
    for drawing in page.get_drawings():
        items = drawing.get("items")
        if not items or not any(it[0] == "c" for it in items):
            continue
        rect = drawing["rect"]
        if rect.width < 30.0 and rect.height < 30.0:
            boxes.append((float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)))
    return boxes


def _cluster_by_y(spans: list[_Span], tolerance: float = 2.6) -> list[tuple[float, list[_Span]]]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s.y0, s.x0))
    rows: list[list[_Span]] = [[ordered[0]]]
    for sp in ordered[1:]:
        if abs(sp.y0 - rows[-1][0].y0) <= tolerance:
            rows[-1].append(sp)
        else:
            rows.append([sp])
    result: list[tuple[float, list[_Span]]] = []
    for row in rows:
        row.sort(key=lambda s: s.x0)
        y_avg = sum(s.y0 for s in row) / len(row)
        result.append((y_avg, row))
    return result


def _join_spans_text(spans: list[_Span]) -> str:
    return _clean_text(" ".join(s.text for s in sorted(spans, key=lambda s: s.x0)))


def _infer_gender_category(header_text: str, code: str | None) -> tuple[str | None, str | None]:
    norm = _normalize_ascii(header_text)
    gender: str | None = None
    f_prefixes = ("D1F", "LAF", "SPS", "FAZ", "SCF")
    m_prefixes = ("D1M", "D2M", "MSL", "LAM", "LBM", "PAZ", "PBZ", "SCM", "DAZ", "PBA", "PBB")
    if "FEMME" in norm or "FEMININ" in norm or "FEMALE" in norm or (code and code.startswith(f_prefixes)):
        gender = "FEMININ"
    elif "HOMME" in norm or "MASCULIN" in norm or "MALE" in norm or (code and code.startswith(m_prefixes)):
        gender = "MASCULIN"
    return gender, "SENIOR"


def _find_panel_anchors(spans: list[_Span]) -> list[_PanelAnchor]:
    """Detect all active Set 1..5 panels by their `I..VI` column header rows."""
    romans = {"I": 0, "II": 1, "III": 2, "IV": 3, "V": 4, "VI": 5}
    candidates = [s for s in spans if s.size >= 5.5 and s.text in romans and s.y0 < 320.0]

    anchors: list[_PanelAnchor] = []
    for y_row, row_spans in _cluster_by_y(candidates, tolerance=2.0):
        # Group into horizontal runs belonging to distinct panels (~115pt span each)
        row_spans.sort(key=lambda s: s.x0)
        groups: list[list[_Span]] = []
        for sp in row_spans:
            if not groups or sp.x0 - groups[-1][-1].x0 > 30.0:
                groups.append([sp])
            else:
                groups[-1].append(sp)
        for grp in groups:
            cols: dict[int, float] = {}
            for sp in grp:
                idx = romans.get(sp.text)
                if idx is not None and idx not in cols:
                    cols[idx] = sp.cx
            if len(cols) != 6:
                continue
            col_xs = (cols[0], cols[1], cols[2], cols[3], cols[4], cols[5])
            x_left = col_xs[0]
            # Assign set number and panel index deterministically from (y_row, x_left)
            if y_row < 110.0:
                set_num = 1 if x_left < 400.0 else 2
                panel_idx = 0 if (set_num == 1 and x_left < 200.0) or (set_num == 2 and x_left < 550.0) else 1
            elif y_row < 220.0:
                set_num = 3 if x_left < 400.0 else 4
                panel_idx = 0 if (set_num == 3 and x_left < 200.0) or (set_num == 4 and x_left < 550.0) else 1
            else:
                set_num = 5
                if x_left < 180.0:
                    panel_idx = 0
                elif x_left < 360.0:
                    panel_idx = 1
                else:
                    panel_idx = 2

            x_min = col_xs[0] - 18.0
            x_max = col_xs[5] + 48.0
            anchors.append(
                _PanelAnchor(
                    set_number=set_num,
                    panel_index=panel_idx,
                    y_hdr=y_row,
                    col_xs=col_xs,
                    x_min=x_min,
                    x_max=x_max,
                )
            )
    return sorted(anchors, key=lambda a: (a.set_number, a.panel_index))


def _nearest_col(
    x: float,
    col_xs: tuple[float, float, float, float, float, float],
    max_dist: float = 11.0,
) -> int | None:
    best_idx: int | None = None
    best_dist = max_dist
    for idx, cx in enumerate(col_xs):
        dist = abs(x - cx)
        if dist < best_dist:
            best_dist = dist
            best_idx = idx + 1
    return best_idx


def _circle_matches_point(
    circles: list[tuple[float, float, float, float]],
    x: float,
    y: float,
    *,
    tol: float = 10.0,
) -> bool:
    for x0, y0, x1, y1 in circles:
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        if abs(cx - x) <= tol and abs(cy - y) <= tol:
            return True
    return False


class LnvEscoresheetParser:
    """Parser for LNV eScoresheet PDF files producing canonical :class:`FdmeRecord` objects."""

    def parse_file(
        self,
        path: Path | str,
        *,
        entity: str | None = None,
        season: Season | None = None,
    ) -> FdmeRecord:
        """Parse an eScoresheet PDF file from *path*."""
        return self.parse_bytes(Path(path).read_bytes(), entity=entity, season=season)

    def parse_bytes(
        self,
        data: bytes,
        *,
        entity: str | None = None,
        season: Season | None = None,
    ) -> FdmeRecord:
        """Parse an eScoresheet PDF from raw *data* bytes."""
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            if len(doc) != 1:
                raise ValueError(f"eScoresheet PDF must be a single-page document, got {len(doc)} pages")
            return self.parse_page(doc[0], entity=entity, season=season)
        finally:
            doc.close()

    def parse_page(
        self,
        page: pymupdf.Page,
        *,
        entity: str | None = None,
        season: Season | None = None,
    ) -> FdmeRecord:
        """Parse a single loaded eScoresheet PDF page into :class:`FdmeRecord`."""
        spans = _extract_spans(page)
        curve_boxes = _extract_curve_boxes(page)

        hdr = self._extract_header(spans, season=season)
        res = self._extract_results(spans)
        home_team_rec, away_team_rec = self._extract_rosters_and_officials(
            spans,
            curve_boxes,
            home_name=hdr["home_name"],
            away_name=hdr["away_name"],
            home_is_a=hdr["home_is_a"],
            results=res,
        )
        sets = self._extract_sets(
            spans,
            curve_boxes,
            home_is_a=hdr["home_is_a"],
            home_name=hdr["home_name"],
            away_name=hdr["away_name"],
            results=res,
        )
        referees = self._extract_referees(spans)
        sanctions = self._extract_sanctions(spans)
        remarks = self._extract_remarks(spans)

        sets_a = res["sets_a"]
        sets_b = res["sets_b"]
        home_sets = sets_a if hdr["home_is_a"] else sets_b
        away_sets = sets_b if hdr["home_is_a"] else sets_a

        played = len(sets) > 0 or (sets_a is not None and sets_b is not None and (sets_a > 0 or sets_b > 0))
        winner: str | None = None
        if res.get("winner_text"):
            w_norm = _normalize_ascii(res["winner_text"])
            if hdr["home_name"] and _normalize_ascii(hdr["home_name"]) in w_norm:
                winner = hdr["home_name"]
            elif hdr["away_name"] and _normalize_ascii(hdr["away_name"]) in w_norm:
                winner = hdr["away_name"]
            elif home_sets is not None and away_sets is not None and home_sets != away_sets:
                winner = hdr["home_name"] if home_sets > away_sets else hdr["away_name"]
            else:
                winner = res["winner_text"]
        elif home_sets is not None and away_sets is not None and home_sets != away_sets:
            winner = hdr["home_name"] if home_sets > away_sets else hdr["away_name"]

        score_final = f"{home_sets}/{away_sets}" if (home_sets is not None and away_sets is not None) else None

        # Infer forfeit strictly when a played set is 25-0/0-25 with no durations
        forfeit = bool(
            sets
            and all(s.score in ((25, 0), (0, 25)) for s in sets)
            and all((s.duration_minutes or 0) == 0 for s in sets)
        )

        # Infer match date & season from header date
        parsed_season = season or hdr["season"]

        return FdmeRecord(
            code=hdr["code"],
            entity=entity or "AALNV",
            season=parsed_season,
            date=hdr["date"],
            raw_date=hdr["raw_date"],
            time=hdr["time"],
            venue=hdr["venue"],
            city=hdr["city"],
            journee=hdr["journee"],
            gender=hdr["gender"],
            category=hdr["category"],
            competition_name=hdr["competition_name"],
            competition_entity="AALNV",
            played=played,
            forfeit=forfeit,
            winner=winner,
            score_final=score_final,
            sets_a=sets_a,
            sets_b=sets_b,
            home_sets=home_sets,
            away_sets=away_sets,
            start_time=res["start_time"],
            end_time=res["end_time"],
            duration=res["duration_str"],
            total_duration_minutes=res["total_duration_minutes"],
            team_data=[home_team_rec, away_team_rec],
            sets=sets,
            referees=referees,
            sanctions=sanctions,
            remarks=remarks,
        )

    def _extract_header(self, spans: list[_Span], *, season: Season | None) -> dict:
        comp_spans = [s for s in spans if s.y0 < 24.0 and s.x0 < 270.0]
        comp_name = _join_spans_text([s for s in comp_spans if s.y0 < 12.0]) or _join_spans_text(comp_spans) or None
        sub_comp_text = _join_spans_text([s for s in spans if s.y0 < 24.0 and 160.0 <= s.x0 <= 270.0])

        code_spans = [s for s in spans if s.y0 < 12.0 and 300.0 <= s.x0 <= 365.0]
        code = _join_spans_text(code_spans) or None
        if code and " " in code:
            code = code.split()[0]

        jour_spans = [s for s in spans if s.y0 < 12.0 and 385.0 <= s.x0 <= 425.0]
        journee = _join_spans_text(jour_spans) or None

        raw_date = _join_spans_text([s for s in spans if s.y0 < 12.0 and 425.0 <= s.x0 <= 505.0]) or None
        iso_date: str | None = None
        parsed_season = season
        if raw_date and (m := _RE_DATE_NUM_EN.search(raw_date)):
            day_i = int(m.group(1))
            mon_key = _normalize_ascii(m.group(2)).lower().rstrip(".")
            yr_i = int(m.group(3))
            mon_i = _MONTHS_MAP.get(mon_key)
            if mon_i:
                try:
                    d_obj = dt_date(yr_i, mon_i, day_i)
                    iso_date = d_obj.isoformat()
                    if parsed_season is None:
                        parsed_season = Season(start_year=d_obj.year if d_obj.month >= 8 else d_obj.year - 1)
                except ValueError:
                    pass

        time_raw = _join_spans_text([s for s in spans if 12.0 <= s.y0 < 24.0 and 425.0 <= s.x0 <= 505.0])
        time_str = _format_hhmm(time_raw)

        city = _join_spans_text([s for s in spans if s.y0 < 12.0 and 540.0 <= s.x0 <= 700.0]) or None
        venue = _join_spans_text([s for s in spans if 12.0 <= s.y0 < 24.0 and 540.0 <= s.x0 <= 835.0]) or None

        # Home / Away header row at y in [25, 42]
        left_letter = _join_spans_text([s for s in spans if 25.0 <= s.y0 <= 42.0 and 390.0 <= s.x0 <= 410.0])
        right_letter = _join_spans_text([s for s in spans if 25.0 <= s.y0 <= 42.0 and 428.0 <= s.x0 <= 445.0])
        home_name = _join_spans_text([s for s in spans if 25.0 <= s.y0 <= 42.0 and 275.0 <= s.x0 < 390.0]) or None
        away_name = _join_spans_text([s for s in spans if 25.0 <= s.y0 <= 42.0 and 445.0 <= s.x0 <= 580.0]) or None

        home_is_a = not (left_letter == "B" or right_letter == "A")

        gender, category = _infer_gender_category(f"{comp_name or ''} {sub_comp_text}", code)
        return {
            "competition_name": comp_name,
            "code": code,
            "journee": journee,
            "raw_date": raw_date,
            "date": iso_date,
            "time": time_str,
            "season": parsed_season,
            "city": city,
            "venue": venue,
            "home_name": home_name,
            "away_name": away_name,
            "home_is_a": home_is_a,
            "gender": gender,
            "category": category,
        }

    def _extract_results(self, spans: list[_Span]) -> dict:
        res_spans = [s for s in spans if 414.0 <= s.x0 <= 575.0 and 445.0 <= s.y0 <= 575.0]
        debut_y: float | None = None
        gagnant_y: float | None = None
        header_y: float = 465.0
        for s in res_spans:
            if s.text == "Début":
                debut_y = s.y0
            elif s.text.startswith("GAGNANT"):
                gagnant_y = s.y0
            elif s.text == "Régler":
                header_y = s.y0

        set_rows: dict[int, dict[str, int | None]] = {}
        totals_row: dict[str, int] = {}

        top_limit = header_y + 3.0
        bot_limit = debut_y - 2.0 if debut_y is not None else 525.0
        rows = _cluster_by_y([s for s in res_spans if top_limit <= s.y0 <= bot_limit], tolerance=2.5)

        for _ry, row in rows:
            # Identify set number at x in [468..483] vs Totals row
            set_tok = [s for s in row if 468.0 <= s.x0 <= 483.0 and s.text.isdigit() and 1 <= int(s.text) <= 5]
            vals_a_t = [s for s in row if 414.0 <= s.cx <= 430.0]
            vals_a_s = [s for s in row if 430.0 < s.cx <= 442.0]
            vals_a_w = [s for s in row if 442.0 < s.cx <= 452.5]
            vals_a_p = [s for s in row if 452.5 < s.cx <= 468.0]
            vals_dur = [s for s in row if 483.0 < s.cx <= 506.0]
            vals_b_p = [s for s in row if 506.0 < s.cx <= 523.0]
            vals_b_w = [s for s in row if 523.0 < s.cx <= 533.0]
            vals_b_s = [s for s in row if 533.0 < s.cx <= 546.0]
            vals_b_t = [s for s in row if 546.0 < s.cx <= 566.0]

            def _int_tok(toks: list[_Span]) -> int | None:
                for t in toks:
                    m = _RE_DUR_MIN.match(t.text)
                    if m:
                        return int(m.group(1))
                return None

            if set_tok:
                snum = int(set_tok[0].text)
                set_rows[snum] = {
                    "t_a": _int_tok(vals_a_t),
                    "s_a": _int_tok(vals_a_s),
                    "w_a": _int_tok(vals_a_w),
                    "p_a": _int_tok(vals_a_p),
                    "dur": _int_tok(vals_dur),
                    "p_b": _int_tok(vals_b_p),
                    "w_b": _int_tok(vals_b_w),
                    "s_b": _int_tok(vals_b_s),
                    "t_b": _int_tok(vals_b_t),
                }
            elif vals_a_p and vals_b_p:
                pa, pb = _int_tok(vals_a_p), _int_tok(vals_b_p)
                wa, wb = _int_tok(vals_a_w), _int_tok(vals_b_w)
                sa, sb = _int_tok(vals_a_s), _int_tok(vals_b_s)
                ta, tb = _int_tok(vals_a_t), _int_tok(vals_b_t)
                if pa is not None:
                    totals_row["p_a"] = pa
                if pb is not None:
                    totals_row["p_b"] = pb
                if wa is not None:
                    totals_row["w_a"] = wa
                if wb is not None:
                    totals_row["w_b"] = wb
                if sa is not None:
                    totals_row["s_a"] = sa
                if sb is not None:
                    totals_row["s_b"] = sb
                if ta is not None:
                    totals_row["t_a"] = ta
                if tb is not None:
                    totals_row["t_b"] = tb

        sets_a = totals_row.get("w_a")
        sets_b = totals_row.get("w_b")
        if sets_a is None and set_rows:
            sets_a = sum(1 for r in set_rows.values() if r.get("w_a") == 1)
        if sets_b is None and set_rows:
            sets_b = sum(1 for r in set_rows.values() if r.get("w_b") == 1)

        start_time: str | None = None
        end_time: str | None = None
        duration_str: str | None = None
        total_duration_minutes: int | None = None
        if debut_y is not None:
            time_row_spans = [
                s
                for s in res_spans
                if debut_y + 5.0 <= s.y0 <= (gagnant_y - 3.0 if gagnant_y else debut_y + 18.0)
            ]
            for sp in time_row_spans:
                if sp.cx < 465.0:
                    start_time = _format_hhmm(sp.text) or start_time
                elif sp.cx < 515.0:
                    end_time = _format_hhmm(sp.text) or end_time
                else:
                    dm = _RE_DOT_TIME.match(sp.text)
                    if dm:
                        hh, mm = int(dm.group(1)), int(dm.group(2))
                        total_duration_minutes = hh * 60 + mm
                        duration_str = f"{hh}h{mm:02d}"

        if total_duration_minutes is None:
            m1 = _parse_hhmm_minutes(start_time)
            m2 = _parse_hhmm_minutes(end_time)
            if m1 is not None and m2 is not None and m2 >= m1:
                total_duration_minutes = m2 - m1
                duration_str = f"{total_duration_minutes // 60}h{total_duration_minutes % 60:02d}"

        winner_text: str | None = None
        if gagnant_y is not None:
            w_spans = [
                s
                for s in res_spans
                if abs(s.y0 - gagnant_y) <= 3.0 and 452.0 <= s.x0 <= 532.0 and not s.text.startswith("GAGNANT")
            ]
            winner_text = _join_spans_text(w_spans) or None

        return {
            "set_rows": set_rows,
            "totals": totals_row,
            "sets_a": sets_a,
            "sets_b": sets_b,
            "start_time": start_time,
            "end_time": end_time,
            "duration_str": duration_str,
            "total_duration_minutes": total_duration_minutes,
            "winner_text": winner_text,
        }

    def _extract_rosters_and_officials(
        self,
        spans: list[_Span],
        curve_boxes: list[tuple[float, float, float, float]],
        *,
        home_name: str | None,
        away_name: str | None,
        home_is_a: bool,
        results: dict,
    ) -> tuple[TeamDataRecord, TeamDataRecord]:
        # Right-hand side roster zone: x >= 575, y in [280, 498]
        # Left roster column: x in [575, 709]; Right roster column: x >= 709.
        # Section dividers (y coordinates may drift slightly if more players, so anchor on labels!)
        libero_y = min((s.y0 for s in spans if s.x0 >= 650.0 and "LIB" in s.text.upper()), default=405.4)
        officials_y = min((s.y0 for s in spans if s.x0 >= 650.0 and "OFFIC" in s.text.upper()), default=450.7)
        signatures_y = min((s.y0 for s in spans if s.x0 >= 650.0 and "SIGNAT" in s.text.upper()), default=496.1)
        roster_top_y = min((s.y0 for s in spans if s.x0 >= 580.0 and s.text == "Nom du joueur"), default=280.6)

        # Group tiny rounded-rect corner arcs for captain numbers
        cap_ys_left = self._cluster_captain_ys(
            [b for b in curve_boxes if 575.0 <= b[0] <= 604.0 and roster_top_y <= b[1] <= libero_y]
        )
        cap_ys_right = self._cluster_captain_ys(
            [b for b in curve_boxes if 705.0 <= b[0] <= 732.0 and roster_top_y <= b[1] <= libero_y]
        )

        def _parse_side_roster(
            x_min: float,
            x_max: float,
            cap_ys: list[float],
        ) -> tuple[list[PlayerRecord], str | None, list[PlayerRecord], list[CoachRecord]]:
            side_spans = [s for s in spans if x_min <= s.x0 < x_max]
            # Players table: between roster_top_y+3 and libero_y-2
            p_spans = [
                s
                for s in side_spans
                if roster_top_y + 3.0 <= s.y0 < libero_y - 2.0 and s.text not in ("N", "Nom", "du", "joueur", "GC")
            ]
            players: list[PlayerRecord] = []
            captain_jersey: str | None = None
            gc_cutoff = x_min + 112.0  # GC sits at ~x_min+115..128 (left ~700, right ~827)
            jersey_max = x_min + 15.5
            for y_row, row in _cluster_by_y(p_spans, tolerance=2.2):
                jersey: str | None = None
                name_parts: list[str] = []
                for s in row:
                    if s.x0 < jersey_max and s.text.isdigit():
                        jersey = s.text
                    elif s.x0 >= gc_cutoff:
                        continue
                    elif s.x0 >= jersey_max - 1.0:
                        name_parts.append(s.text)
                name = _clean_text(" ".join(name_parts))
                if not name:
                    continue
                is_cap = any(abs(y_row - cy) <= 5.0 for cy in cap_ys)
                if is_cap and jersey:
                    captain_jersey = jersey
                players.append(PlayerRecord(name=name, jersey=jersey, licence=None, is_captain=is_cap, is_libero=False))

            # Liberos table: between libero_y+3 and officials_y-2
            l_spans = [
                s
                for s in side_spans
                if libero_y + 3.0 <= s.y0 < officials_y - 2.0 and s.text != "LIBéRO" and "LIB" not in s.text.upper()
            ]
            liberos: list[PlayerRecord] = []
            for _y_row, row in _cluster_by_y(l_spans, tolerance=2.2):
                # Row starts with 'L', then jersey, then name, then GC
                jersey = None
                name_parts = []
                for s in row:
                    if s.text == "L" and s.x0 < x_min + 12.0:
                        continue
                    if s.x0 < x_min + 25.0 and s.text.isdigit():
                        jersey = s.text
                    elif s.x0 >= gc_cutoff:
                        continue
                    else:
                        name_parts.append(s.text)
                name = _clean_text(" ".join(name_parts))
                if not name:
                    continue
                liberos.append(PlayerRecord(name=name, jersey=jersey, licence=None, is_captain=False, is_libero=True))

            # Propagate libero flag to main roster (or append if listed only under LIBERO)
            lib_keys = {(lb.jersey, lb.name) for lb in liberos}
            lib_jerseys = {lb.jersey for lb in liberos if lb.jersey}
            for pl in players:
                if (pl.jersey and pl.jersey in lib_jerseys) or (pl.jersey, pl.name) in lib_keys:
                    pl.is_libero = True
            existing = {(pl.jersey, pl.name) for pl in players}
            for lb in liberos:
                if (lb.jersey, lb.name) not in existing and not (
                    lb.jersey and any(p.jersey == lb.jersey for p in players)
                ):
                    players.append(
                        PlayerRecord(name=lb.name, jersey=lb.jersey, licence=None, is_captain=False, is_libero=True)
                    )

            # Officials table: between officials_y+3 and signatures_y-2
            o_spans = [
                s
                for s in side_spans
                if officials_y + 3.0 <= s.y0 < signatures_y - 2.0 and "OFFIC" not in s.text.upper()
            ]
            coaches: list[CoachRecord] = []
            for _y_row, row in _cluster_by_y(o_spans, tolerance=2.2):
                raw_role: str | None = None
                name_parts = []
                for s in row:
                    if raw_role is None and s.x0 < x_min + 15.0:
                        raw_role = s.text.upper().strip()
                    else:
                        name_parts.append(s.text)
                name = _clean_text(" ".join(name_parts))
                if not name:
                    continue
                role_code = _OFFICIAL_ROLE_MAP.get(raw_role or "", "OTHER")
                coaches.append(CoachRecord(role=role_code, name=name, licence=None))

            return players, captain_jersey, liberos, coaches

        p_left, cap_left, lib_left, coach_left = _parse_side_roster(580.0, 708.0, cap_ys_left)
        p_right, cap_right, lib_right, coach_right = _parse_side_roster(708.0, 845.0, cap_ys_right)

        totals = results.get("totals", {})
        if home_is_a:
            to_h, sub_h, pts_h, sets_h = totals.get("t_a"), totals.get("s_a"), totals.get("p_a"), results.get("sets_a")
            to_a, sub_a, pts_a, sets_a = totals.get("t_b"), totals.get("s_b"), totals.get("p_b"), results.get("sets_b")
        else:
            to_h, sub_h, pts_h, sets_h = totals.get("t_b"), totals.get("s_b"), totals.get("p_b"), results.get("sets_b")
            to_a, sub_a, pts_a, sets_a = totals.get("t_a"), totals.get("s_a"), totals.get("p_a"), results.get("sets_a")

        home_rec = TeamDataRecord(
            is_A_team=home_is_a,
            is_Left_team=True,
            team_name=home_name,
            captain_jersey=cap_left,
            players=p_left,
            liberos=lib_left,
            coaches=coach_left,
            total_timeouts=to_h,
            total_replacements=sub_h,
            sets_won=sets_h,
            total_points=pts_h,
        )
        away_rec = TeamDataRecord(
            is_A_team=not home_is_a,
            is_Left_team=False,
            team_name=away_name,
            captain_jersey=cap_right,
            players=p_right,
            liberos=lib_right,
            coaches=coach_right,
            total_timeouts=to_a,
            total_replacements=sub_a,
            sets_won=sets_a,
            total_points=pts_a,
        )
        return home_rec, away_rec

    @staticmethod
    def _cluster_captain_ys(boxes: list[tuple[float, float, float, float]]) -> list[float]:
        if not boxes:
            return []
        ordered = sorted(boxes, key=lambda b: b[1])
        clusters: list[list[float]] = [[ordered[0][1]]]
        for b in ordered[1:]:
            if b[1] - clusters[-1][-1] <= 8.0:
                clusters[-1].append(b[1])
            else:
                clusters.append([b[1]])
        # Captain rounded-rects comprise 4 corner Bezier curves (at top & bottom of the jersey text)
        return [0.5 * (min(ys) + max(ys)) for ys in clusters if len(ys) >= 2]

    def _extract_sets(
        self,
        spans: list[_Span],
        curve_boxes: list[tuple[float, float, float, float]],
        *,
        home_is_a: bool,
        home_name: str | None,
        away_name: str | None,
        results: dict,
    ) -> list[SetRecord]:
        anchors = _find_panel_anchors(spans)
        panels_by_set: dict[int, list[tuple[_PanelAnchor, _ParsedPanel]]] = {}
        for anchor in anchors:
            parsed = self._parse_panel(anchor, spans, curve_boxes)
            # Determine if panel actually holds data (either formation or header team_letter)
            if parsed.formation or parsed.team_letter:
                panels_by_set.setdefault(anchor.set_number, []).append((anchor, parsed))

        set_rows: dict[int, dict[str, int | None]] = results.get("set_rows", {})
        all_set_nums = sorted(set(panels_by_set.keys()) | set(set_rows.keys()))
        sets_out: list[SetRecord] = []

        for snum in all_set_nums:
            res_row = set_rows.get(snum, {})
            pa = res_row.get("p_a")
            pb = res_row.get("p_b")
            home_pts = pa if home_is_a else pb
            away_pts = pb if home_is_a else pa
            dur_min = res_row.get("dur")
            s_panels = panels_by_set.get(snum, [])

            # Extract begin_time / end_time from set panels
            begin_time: str | None = None
            end_time: str | None = None
            if s_panels:
                y_hdr_0 = s_panels[0][0].y_hdr
                time_cands = [
                    s
                    for s in spans
                    if abs(s.y0 - (y_hdr_0 - 11.34)) <= 4.0 and s.x0 < 760.0 and _RE_DOT_TIME.match(s.text)
                ]
                time_cands.sort(key=lambda s: s.x0)
                if len(time_cands) >= 1:
                    begin_time = _format_hhmm(time_cands[0].text)
                if len(time_cands) >= 2:
                    end_time = _format_hhmm(time_cands[-1].text)

            court_switch_score: tuple[int, int] | None = None
            home_ts: TeamSetDataRecord | None = None
            away_ts: TeamSetDataRecord | None = None

            if snum != 5:
                panel_by_letter: dict[str, _ParsedPanel] = {}
                for _anc, p in s_panels:
                    if p.team_letter in ("A", "B"):
                        panel_by_letter[p.team_letter] = p
                if not panel_by_letter and len(s_panels) == 2:
                    # Fallback if circle/letter missing
                    p_a = s_panels[0][1]
                    p_b = s_panels[1][1]
                else:
                    home_letter = "A" if home_is_a else "B"
                    away_letter = "B" if home_is_a else "A"
                    p_home = panel_by_letter.get(home_letter)
                    p_away = panel_by_letter.get(away_letter)
                    p_a, p_b = p_home, p_away

                if len(s_panels) == 2 and (p_a is None or p_b is None):
                    p0, p1 = s_panels[0][1], s_panels[1][1]
                    if p_a is None:
                        p_a = p0 if p1 is p_b else p1
                    if p_b is None:
                        p_b = p1 if p0 is p_a else p0

                if p_a is not None:
                    home_ts = self._to_team_set_dto(
                        p_a,
                        is_a_team=home_is_a,
                        points=home_pts,
                        won=(home_pts > away_pts) if (home_pts is not None and away_pts is not None) else None,
                    )
                if p_b is not None:
                    away_ts = self._to_team_set_dto(
                        p_b,
                        is_a_team=not home_is_a,
                        points=away_pts,
                        won=(away_pts > home_pts) if (home_pts is not None and away_pts is not None) else None,
                    )
            else:
                # Set 5: Panel 0 (team_left pre-switch), Panel 1 (other team full), Panel 2 (team_left post-switch)
                p_by_idx = {anc.panel_index: p for anc, p in s_panels}
                p0 = p_by_idx.get(0)
                p1 = p_by_idx.get(1)
                p2 = p_by_idx.get(2)

                # Extract Points au changement X:Y (x ~ 460..570, y ~ 260..272)
                sw_spans = [
                    s
                    for s in spans
                    if 258.0 <= s.y0 <= 272.0 and 460.0 <= s.x0 <= 575.0 and "changement" in s.text.lower()
                ]
                sw_p3_p2: tuple[int, int] | None = None
                for s in sw_spans:
                    m_sw = _RE_SWITCH_SCORE.search(s.text)
                    if m_sw:
                        sw_p3_p2 = (int(m_sw.group(1)), int(m_sw.group(2)))
                        break
                if sw_p3_p2 is None:
                    # Sometimes score sits as a separate adjacent span right of "changement"
                    sw_adj = _join_spans_text(
                        [s for s in spans if 258.0 <= s.y0 <= 272.0 and 470.0 <= s.x0 <= 575.0]
                    )
                    if m_sw := _RE_SWITCH_SCORE.search(sw_adj):
                        sw_p3_p2 = (int(m_sw.group(1)), int(m_sw.group(2)))

                # Reconcile Panel 0 + Panel 2 into the full team record for Panel 0's side
                merged_02: _ParsedPanel | None = None
                if p0 is not None and p2 is not None:
                    merged_02 = self._merge_set5_panels(p0, p2)
                elif p2 is not None:
                    merged_02 = p2
                elif p0 is not None:
                    merged_02 = p0

                # Determine which letter belongs to merged_02 vs p1
                home_letter = "A" if home_is_a else "B"
                away_letter = "B" if home_is_a else "A"
                l_02 = merged_02.team_letter if merged_02 else None
                l_1 = p1.team_letter if p1 else None
                if l_02 is None and l_1 in ("A", "B"):
                    l_02 = "B" if l_1 == "A" else "A"
                if l_1 is None and l_02 in ("A", "B"):
                    l_1 = "B" if l_02 == "A" else "A"

                p_home: _ParsedPanel | None = None
                p_away: _ParsedPanel | None = None
                p3_is_home = False
                if l_02 == home_letter or l_1 == away_letter:
                    p_home, p_away = merged_02, p1
                    p3_is_home = True
                elif l_02 == away_letter or l_1 == home_letter:
                    p_home, p_away = p1, merged_02
                    p3_is_home = False

                if sw_p3_p2 is not None:
                    sw_p3, sw_p2 = sw_p3_p2
                    court_switch_score = (sw_p3, sw_p2) if p3_is_home else (sw_p2, sw_p3)

                if p_home is not None:
                    home_ts = self._to_team_set_dto(
                        p_home,
                        is_a_team=home_is_a,
                        points=home_pts,
                        won=(home_pts > away_pts) if (home_pts is not None and away_pts is not None) else None,
                    )
                if p_away is not None:
                    away_ts = self._to_team_set_dto(
                        p_away,
                        is_a_team=not home_is_a,
                        points=away_pts,
                        won=(away_pts > home_pts) if (home_pts is not None and away_pts is not None) else None,
                    )

            first_serving_side: Side | None = None
            if home_ts and home_ts.first_server is True:
                first_serving_side = Side.HOME
            elif away_ts and away_ts.first_server is True:
                first_serving_side = Side.AWAY

            if home_pts is None and home_ts is None and away_ts is None:
                continue

            sets_out.append(
                SetRecord(
                    number=snum,
                    score=(home_pts, away_pts) if (home_pts is not None and away_pts is not None) else None,
                    score_a=pa,
                    score_b=pb,
                    left_team_data=home_ts,
                    right_team_data=away_ts,
                    first_serving_side=first_serving_side,
                    begin_time=begin_time,
                    end_time=end_time,
                    duration_minutes=dur_min,
                    court_switch_score=court_switch_score,
                )
            )
        return sets_out

    def _parse_panel(
        self,
        anchor: _PanelAnchor,
        spans: list[_Span],
        curve_boxes: list[tuple[float, float, float, float]],
    ) -> _ParsedPanel:
        panel = _ParsedPanel()
        y0 = anchor.y_hdr
        y_top = y0 - 15.0
        y_bot = y0 + 88.0

        p_spans = [
            s
            for s in spans
            if s.size >= 5.5 and anchor.x_min <= s.x0 <= anchor.x_max + 20.0 and y_top <= s.y0 <= y_bot
        ]
        p_circles = [
            b
            for b in curve_boxes
            if anchor.x_min - 5.0 <= b[0] <= anchor.x_max + 20.0 and y_top <= b[1] <= y_bot
        ]

        # 1) Panel header (y ~ y0 - 11.34): team letter A/B on left edge, S/R flag on right edge
        y_head = y0 - 11.34
        for s in p_spans:
            if abs(s.y0 - y_head) > 4.0:
                continue
            # Exclude vertical "S E T" letter at x ~ 79.4 or 425.2
            if abs(s.x0 - 79.4) <= 2.5 or abs(s.x0 - 425.2) <= 2.5:
                continue
            if abs(s.x0 - (anchor.col_xs[0] - 4.0)) <= 7.0 and s.text in ("A", "B"):
                panel.team_letter = s.text
            elif s.x0 >= anchor.col_xs[5] + 18.0 and s.text in ("S", "R"):
                panel.flag_sr = s.text
            elif anchor.col_xs[0] <= s.x0 <= anchor.col_xs[4] and not _RE_DOT_TIME.match(s.text):
                panel.team_name = f"{panel.team_name} {s.text}".strip() if panel.team_name else s.text

        # 2) Starting formation row (y ~ y0 + 8.50)
        y_form = y0 + 8.50
        for s in p_spans:
            if abs(s.y0 - y_form) <= 2.5 and s.text.isdigit():
                col = _nearest_col(s.cx, anchor.col_xs)
                if col is not None:
                    panel.formation[col] = s.text

        # 3) Substitutes (jersey at y0+22.68, score1 at y0+34.02, score2 at y0+45.36)
        y_sub_j = y0 + 22.68
        y_sub_s1 = y0 + 34.02
        y_sub_s2 = y0 + 45.36
        sub_jerseys: dict[int, tuple[str, float, float]] = {}
        sub_scores1: dict[int, tuple[int, int]] = {}
        sub_scores2: dict[int, tuple[int, int]] = {}

        for s in p_spans:
            col = _nearest_col(s.cx, anchor.col_xs)
            if col is None:
                continue
            if abs(s.y0 - y_sub_j) <= 2.5 and s.text.isdigit():
                sub_jerseys[col] = (s.text, s.cx, s.cy)
            elif abs(s.y0 - y_sub_s1) <= 2.5:
                if m := _RE_SCORE_PAIR.match(s.text):
                    sub_scores1[col] = (int(m.group(1)), int(m.group(2)))
            elif abs(s.y0 - y_sub_s2) <= 2.5 and (m := _RE_SCORE_PAIR.match(s.text)):
                sub_scores2[col] = (int(m.group(1)), int(m.group(2)))

        for col, (sub_j, scx, scy) in sorted(sub_jerseys.items()):
            s1 = sub_scores1.get(col)
            s2 = sub_scores2.get(col)
            is_closed = s2 is not None or _circle_matches_point(p_circles, scx, scy, tol=8.0)
            panel.replacements.append(
                ReplacementRecord(
                    player_in=sub_j,
                    player_out=panel.formation.get(col),
                    position=col,
                    team_score=s1[0] if s1 else None,
                    opponent_score=s1[1] if s1 else None,
                    is_closed=is_closed,
                )
            )

        # 4) Service rounds (4 rows: y0+53.86, +62.36, +70.87, +79.37)
        y_srv_rows = (y0 + 53.86, y0 + 62.36, y0 + 70.87, y0 + 79.37)
        srv_pairs: dict[int, list[tuple[int, int, float, float]]] = {}
        for s in p_spans:
            if s.cx > anchor.col_xs[5] + 12.0:
                continue
            row_idx: int | None = None
            for ri, ry in enumerate(y_srv_rows):
                if abs(s.y0 - ry) <= 2.5:
                    row_idx = ri
                    break
            if row_idx is None:
                continue
            col = _nearest_col(s.cx, anchor.col_xs)
            if col is None:
                continue
            if row_idx == 0 and col == 1 and s.text.upper() == "X":
                panel.had_initial_x = True
                continue
            if s.text.isdigit():
                val = int(s.text)
                srv_pairs.setdefault(col, []).append((row_idx, val, s.cx, s.cy))

        best_final_val = -1
        best_final_row = -1
        best_final_col: int | None = None
        for col, items in sorted(srv_pairs.items()):
            # Rounds 5°-8° reuse rows 0-3 horizontally on the right of the cell, so chronological
            # turn progression across rounds is strictly captured by cumulative score order.
            items.sort(key=lambda t: (t[1], t[0], t[2]))
            panel.services[col] = [t[1] for t in items]
            for ri, val, cx, cy in items:
                if _circle_matches_point(p_circles, cx, cy, tol=8.0):
                    panel.final_service_position = col
                if (ri, val) > (best_final_row, best_final_val):
                    best_final_row = ri
                    best_final_val = val
                    best_final_col = col

        if panel.final_service_position is None and best_final_col is not None:
            panel.final_service_position = best_final_col

        # 5) Timeouts in the ladder right column (x > col_xs[5] + 10, y >= y0 + 62)
        seen_to: set[tuple[int, int]] = set()
        to_spans = [
            s
            for s in p_spans
            if s.x0 >= anchor.col_xs[5] + 10.0 and s.y0 >= y0 + 60.0 and _RE_SCORE_PAIR.match(s.text)
        ]
        to_spans.sort(key=lambda s: (s.y0, s.x0))
        for s in to_spans:
            m = _RE_SCORE_PAIR.match(s.text)
            if m:
                key = (int(m.group(1)), int(m.group(2)))
                if key not in seen_to:
                    seen_to.add(key)
                    panel.timeouts.append(TimeoutRecord(team_score=key[0], opponent_score=key[1]))

        return panel

    @staticmethod
    def _merge_set5_panels(p1: _ParsedPanel, p3: _ParsedPanel) -> _ParsedPanel:
        """Merge pre-switch Set 5 Panel 1 and post-switch Panel 3 into one complete team set."""
        merged = _ParsedPanel(
            team_letter=p3.team_letter or p1.team_letter,
            team_name=p1.team_name or p3.team_name,
            flag_sr=p1.flag_sr or p3.flag_sr,
            formation=p3.formation or p1.formation,
            had_initial_x=p1.had_initial_x or p3.had_initial_x,
            final_service_position=p3.final_service_position or p1.final_service_position,
        )
        # Synactis Set 5 Panel 3 carries the full service progression; fall back to Panel 1 only if needed
        merged_srv: dict[int, list[int]] = {}
        for col in sorted(set(p1.services.keys()) | set(p3.services.keys())):
            vals3 = list(p3.services.get(col, []))
            vals1 = list(p1.services.get(col, []))
            if vals3:
                merged_srv[col] = vals3
            elif vals1:
                merged_srv[col] = vals1
        merged.services = merged_srv

        # Union timeouts preserving order
        seen_to: set[tuple[int, int]] = set()
        for to in [*p1.timeouts, *p3.timeouts]:
            k = (to.team_score, to.opponent_score)
            if k not in seen_to:
                seen_to.add(k)
                merged.timeouts.append(to)

        # Union substitutions by (position, player_in, team_score, opponent_score)
        seen_sub: dict[tuple[int, str | None, int | None, int | None], int] = {}
        for sub in [*p1.replacements, *p3.replacements]:
            sk = (sub.position, sub.player_in, sub.team_score, sub.opponent_score)
            if sk in seen_sub:
                idx = seen_sub[sk]
                if sub.is_closed:
                    merged.replacements[idx].is_closed = True
            else:
                seen_sub[sk] = len(merged.replacements)
                merged.replacements.append(sub)
        return merged

    @staticmethod
    def _to_team_set_dto(
        panel: _ParsedPanel,
        *,
        is_a_team: bool,
        points: int | None,
        won: bool | None,
    ) -> TeamSetDataRecord:
        first_server: bool | None = None
        if panel.flag_sr == "S":
            first_server = True
        elif panel.flag_sr == "R" or panel.had_initial_x:
            first_server = False

        return TeamSetDataRecord(
            is_A_team=is_a_team,
            formation=dict(panel.formation),
            first_server=first_server,
            points=points,
            won=won,
            timeouts=list(panel.timeouts),
            replacements=list(panel.replacements),
            services=dict(panel.services),
            had_initial_x=panel.had_initial_x,
            final_service_position=panel.final_service_position,
            timeouts_count=len(panel.timeouts),
            replacements_count=len(panel.replacements),
        )

    def _extract_referees(self, spans: list[_Span]) -> list[RefereeRecord]:
        """Extract all match officials and line judges from the APPROBATION table."""
        ref_spans = [s for s in spans if 112.0 <= s.x0 <= 325.0 and 460.0 <= s.y0 <= 575.0]
        referees: list[RefereeRecord] = []
        for _y_row, row in _cluster_by_y(ref_spans, tolerance=2.4):
            first = row[0]
            if first.x0 < 145.0:
                norm_role = _normalize_ascii(first.text)
                role = _REFEREE_ROLE_MAP.get(first.text.strip()) or _REFEREE_ROLE_MAP.get(norm_role)
                if role is None:
                    continue
                name_parts = [s.text for s in row[1:] if 145.0 <= s.x0 < 252.0]
                country_parts = [s.text for s in row[1:] if 252.0 <= s.x0 < 290.0]
                name = _clean_text(" ".join(name_parts))
                if not name:
                    continue
                country = _clean_text(" ".join(country_parts)) or None
                referees.append(
                    RefereeRecord(
                        licence=None,
                        name=name,
                        entity=country,
                        department=None,
                        role=role,
                    )
                )
        return referees

    def _extract_sanctions(self, spans: list[_Span]) -> list[SanctionRecord]:
        """Extract match sanctions table (W/P/E/D, Team A/B, Set, Score)."""
        sanc_spans = [s for s in spans if s.x0 < 111.0 and 386.0 <= s.y0 <= 580.0]
        sanctions: list[SanctionRecord] = []
        for _y_row, row in _cluster_by_y(sanc_spans, tolerance=2.4):
            s_type: TypeSanction | None = None
            jersey: str | None = None
            team: str | None = None
            set_num: int | None = None
            score: tuple[int, int] | None = None

            for s in row:
                for x_lo, x_hi, cand_type in _SANCTION_BY_X:
                    if x_lo <= s.cx < x_hi and s.text not in ("W", "P", "E", "D"):
                        s_type = cand_type
                        val = s.text.strip()
                        jersey = val if val else None
                if 45.0 <= s.cx < 60.0 and s.text in ("A", "B"):
                    team = s.text
                elif 60.0 <= s.cx < 75.0 and s.text.isdigit():
                    set_num = int(s.text)
                elif 75.0 <= s.cx <= 111.0 and (m := _RE_SCORE_PAIR.match(s.text)):
                    score = (int(m.group(1)), int(m.group(2)))

            if s_type is not None and team is not None and set_num is not None:
                sanctions.append(
                    SanctionRecord(
                        sanction_type=s_type,
                        team=team,
                        set_number=set_num,
                        score=score,
                        player_jersey=jersey,
                    )
                )
        return sanctions

    def _extract_remarks(self, spans: list[_Span]) -> str | None:
        rem_spans = [s for s in spans if 112.0 <= s.x0 <= 575.0 and 380.0 <= s.y0 <= 446.0]
        lines = [_join_spans_text(row) for _y, row in _cluster_by_y(rem_spans, tolerance=2.6)]
        txt = "\n".join(line for line in lines if line)
        return txt or None
