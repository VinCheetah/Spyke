"""LNV DataProject client, HTML/DataVolley parsers, matching, and FdmeRecord enrichment."""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import logging
import re
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date as dt_date
from datetime import datetime
from typing import Any

import httpx
import pymupdf
from bs4 import BeautifulSoup

from spyke.domain.entities.organisation import Season
from spyke.domain.enums import RolePlayer, RoleReferee, Side
from spyke.infrastructure.ffvb.dto import (
    CoachRecord,
    FdmeRecord,
    PlayerRecord,
    RefereeRecord,
    SetRecord,
    TeamDataRecord,
    TeamSetDataRecord,
)

logger = logging.getLogger(__name__)

DATAPROJECT_BASE = "https://lnv-web.dataproject.com"

# Seed competition IDs whose History.aspx pages enumerate the three official LNV competition families:
# Women (LAF/SPS/D1F/SCF), Men D1 (LAM/MSL/D1M/SCM), and Men D2 (LBM/D2M).
LNV_HISTORY_SEEDS: dict[str, int] = {
    "F": 113,
    "M1": 115,
    "M2": 116,
}

_TEAM_ALIASES: dict[str, str] = {
    "PARIS ST CLOUD": "LEVALLOIS PARIS",
    "ST CLOUD PARIS": "LEVALLOIS PARIS",
    "LEVALLOIS PARIS SC": "LEVALLOIS PARIS",
    "LEVALLOIS PARIS": "LEVALLOIS PARIS",
    "TERVILLE FLORANGE OLYMPIQUE": "TERVILLE FLORANGE",
    "TERVILLE FLORANGE": "TERVILLE FLORANGE",
    "TFOC": "TERVILLE FLORANGE",
    "FRANCE AVENIR 2024": "FRANCE AVENIR",
    "FRANCE AVENIR": "FRANCE AVENIR",
    "IFVB": "FRANCE AVENIR",
    "CNVB": "FRANCE AVENIR",
    "VOLERO LE CANNET": "LE CANNET",
    "VIRTUS LE CANNET": "LE CANNET",
    "LE CANNET": "LE CANNET",
    "ASPTT MULHOUSE": "MULHOUSE",
    "VOLLEY MULHOUSE ALSACE": "MULHOUSE",
    "MULHOUSE": "MULHOUSE",
    "PAYS D AIX VENELLES": "VENELLES",
    "VENELLES VB": "VENELLES",
    "VENELLES": "VENELLES",
    "SAINT RAPHAEL": "ST RAPHAEL",
    "ST RAPHAEL": "ST RAPHAEL",
    "SAINT DIE DES VOSGES": "ST DIE",
    "SAINT DIE": "ST DIE",
    "ST DIE": "ST DIE",
    "SAINT JEAN D ILLAC": "ILLAC",
    "AS ILLACAISE": "ILLAC",
    "ILLACAISE": "ILLAC",
    "ILLAC": "ILLAC",
    "SAINT NAZAIRE": "ST NAZAIRE",
    "ST NAZAIRE": "ST NAZAIRE",
    "SAINT QUENTIN": "ST QUENTIN",
    "ST QUENTIN": "ST QUENTIN",
    "LE PLESSIS ROBINSON": "PLESSIS ROBINSON",
    "PLESSIS ROBINSON": "PLESSIS ROBINSON",
    "MARCQ EN BAROEUL": "MARCQ EN BAROEUL",
    "GFC AJACCIO": "AJACCIO",
    "GFCA": "AJACCIO",
    "AJACCIO": "AJACCIO",
    "ARAGO DE SETE": "SETE",
    "SETE": "SETE",
    "SPACER S TOULOUSE": "TOULOUSE",
    "SPACERS TOULOUSE": "TOULOUSE",
    "TOULOUSE": "TOULOUSE",
    "TOURS VB": "TOURS",
    "TOURS": "TOURS",
    "CHAUMONT VB 52": "CHAUMONT",
    "CHAUMONT": "CHAUMONT",
    "MONTPELLIER HERAULT": "MONTPELLIER",
    "MONTPELLIER HSC": "MONTPELLIER",
    "MONTPELLIER": "MONTPELLIER",
    "NEPTUNES DE NANTES": "NANTES",
    "NANTES": "NANTES",
    "RACING CLUB DE CANNES": "CANNES",
    "RC CANNES": "CANNES",
    "CANNES RC": "CANNES",
    "AS CANNES": "CANNES",
    "BORDEAUX MERIGNAC": "BORDEAUX MERIGNAC",
    "BURDIGALA": "BORDEAUX MERIGNAC",
    "ALTERNA STADE POITEVIN": "POITIERS",
    "STADE POITEVIN": "POITIERS",
    "POITIERS": "POITIERS",
    "RENNES ETUDIANTS": "RENNES",
    "RENNES VOLLEY": "RENNES",
    "RENNES EC": "RENNES",
    "REC VOLLEY": "RENNES",
    "VBC CHALON": "CHALON",
    "CHALON SUR SAONE": "CHALON",
    "GRAND NANCY": "NANCY",
    "VANDOEUVRE NANCY": "VANDOEUVRE NANCY",
    "VANDOEUVRE": "VANDOEUVRE NANCY",
    "QUIMPER": "QUIMPER",
    "BEZIERS": "BEZIERS",
    "CHAMALIERES": "CHAMALIERES",
    "EVREUX": "EVREUX",
    "CAMBRAI": "CAMBRAI",
    "FREJUS": "FREJUS",
    "HARNES": "HARNES",
    "MARTIGUES": "MARTIGUES",
    "REIMS": "REIMS",
    "ROYAN": "ROYAN",
    "NARBONNE": "NARBONNE",
    "NICE": "NICE",
    "TOURCOING": "TOURCOING",
    "PARIS VOLLEY": "PARIS",
    "PARIS": "PARIS",
}

_STOPWORDS_TEAM = re.compile(
    r"\b(VOLLEY|BALL|VB|VC|VBC|VBCC|SC|CLUB|PRO|FEMININ|MASCULIN|OLYMPIQUE|RACING|METROPOLE|"
    r"ALSACE|HSC|STADE|POITEVIN|ALLIANCE|ASSOCIATION|ATHLETIC|ENTENTE|UNION|SPORTIVE|VOLLEYEURS|"
    r"LOIRE|ATLANTIQUE|ETUDIANTS|VAR|HAUTE|MARNE|HERAULT|DE|DU|DES|LA|LE|L|EN|LES|ST|STE)\b"
)

_RE_NON_ALNUM = re.compile(r"[^A-Z0-9]+")
_RE_WS = re.compile(r"\s+")

_POSITION_ROLE_MAP: dict[str, RolePlayer] = {
    "PASSEUR": RolePlayer.PASSEUR,
    "PASSEUSE": RolePlayer.PASSEUR,
    "SETTER": RolePlayer.PASSEUR,
    "CENTRAL": RolePlayer.CENTRAL,
    "CENTRALE": RolePlayer.CENTRAL,
    "MIDDLE": RolePlayer.CENTRAL,
    "MIDDLE BLOCKER": RolePlayer.CENTRAL,
    "RECEPT ATTAQ": RolePlayer.RECEPTIONNEUR_ATTAQUANT,
    "RECEPTIONNEUR ATTAQUANT": RolePlayer.RECEPTIONNEUR_ATTAQUANT,
    "RECEPTIONNEUSE ATTAQUANTE": RolePlayer.RECEPTIONNEUR_ATTAQUANT,
    "OUTSIDE HITTER": RolePlayer.RECEPTIONNEUR_ATTAQUANT,
    "WING SPIKER": RolePlayer.RECEPTIONNEUR_ATTAQUANT,
    "POINTU": RolePlayer.POINTU,
    "POINTUE": RolePlayer.POINTU,
    "OPPOSITE": RolePlayer.POINTU,
    "LIBERO": RolePlayer.LIBERO,
}


def normalize_ascii(text: str | None) -> str:
    """Normalize text to ASCII uppercase single-spaced string."""
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").upper()
    s = _RE_NON_ALNUM.sub(" ", s)
    return _RE_WS.sub(" ", s).strip()


def clean_lnv_team_name(name: str | None) -> str:
    """Normalize FFVB / DataProject pro team name into a canonical city/club token."""
    raw = normalize_ascii(name)
    if not raw:
        return ""
    for pattern, canonical in _TEAM_ALIASES.items():
        if pattern in raw:
            return canonical
    stripped = _STOPWORDS_TEAM.sub(" ", raw)
    return _RE_WS.sub(" ", stripped).strip()


def comp_group_from_code(match_code: str | None) -> str | None:
    """Return LNV competition family (``F``, ``M1``, ``M2``) for an FFVB match code."""
    if not match_code or len(match_code) < 3:
        return None
    prefix = match_code[:3].upper()
    if prefix in ("LAF", "SPS", "D1F", "FAZ", "SCF", "DAF"):
        return "F"
    if prefix in ("MSL", "LAM", "D1M", "PAZ", "SCM", "DAM"):
        return "M1"
    if prefix in ("LBM", "D2M", "PBZ", "DAZ", "PBA", "PBB", "DBM"):
        return "M2"
    return None


def map_lnv_position_to_role(raw_pos: str | None) -> RolePlayer | None:
    """Map an LNV DataProject player position string onto :class:`RolePlayer`."""
    norm = normalize_ascii(raw_pos)
    if not norm:
        return None
    for key, role in _POSITION_ROLE_MAP.items():
        if key in norm:
            return role
    if any(tok in norm for tok in ("RECEPT", "R4", "OUTSIDE", "WING", "SPIKER", "RECEIVER")):
        return RolePlayer.RECEPTIONNEUR_ATTAQUANT
    if "CENTR" in norm or "MIDDLE" in norm:
        return RolePlayer.CENTRAL
    if "PASS" in norm or "SETTER" in norm:
        return RolePlayer.PASSEUR
    if "POINT" in norm or "OPPOSITE" in norm:
        return RolePlayer.POINTU
    if "LIB" in norm:
        return RolePlayer.LIBERO
    return None


@dataclass(slots=True)
class LnvCompetitionRef:
    """Discovered LNV DataProject competition metadata."""

    comp_id: int
    group: str  # "F", "M1", "M2"
    title: str
    pids: list[int] = field(default_factory=list)
    team_ids: dict[str, int] = field(default_factory=dict)  # normalized team name -> TeamID


@dataclass(slots=True)
class LnvMatchRef:
    """Lightweight index entry for one match listed on DataProject."""

    comp_id: int
    cid: int | None
    pid: int
    match_id: int
    url: str
    match_date: str | None  # YYYY-MM-DD
    match_time: str | None  # HH:MM
    home_team: str
    away_team: str
    home_sets: int | None = None
    away_sets: int | None = None
    venue: str | None = None
    referees: list[str] = field(default_factory=list)


@dataclass(slots=True)
class LnvPlayerBoxScore:
    """Structured DataVolley match box-score stats for one player."""

    jersey: str | None
    name: str
    is_libero: bool = False
    official_position: str | None = None
    official_role: str | None = None
    starter_sets: dict[int, str] = field(default_factory=dict)  # set_num -> '1'..'6' or '*'
    points_total: int = 0
    break_points: int = 0
    gain_loss: int | None = None
    serve_total: int = 0
    serve_errors: int = 0
    serve_aces: int = 0
    rec_total: int = 0
    rec_errors: int = 0
    rec_pos_pct: float | None = None
    rec_exc_pct: float | None = None
    att_total: int = 0
    att_errors: int = 0
    att_blocked: int = 0
    att_points: int = 0
    att_pct: float | None = None
    block_points: int = 0
    birth_year: int | None = None
    height_cm: int | None = None
    per_set: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(slots=True)
class LnvRallyAction:
    """One rally / event item from DataProject Points-par-points tab."""

    set_number: int
    rally_id: int | None
    home_score: int
    away_score: int
    winner_side: str | None  # "HOME" | "AWAY"
    team_flag: str | None  # "*" home | "a" away
    player_jersey: str | None
    player_name: str | None
    skill: str | None
    skill_type: str | None
    action_text: str | None
    is_timeout: bool = False
    is_substitution: bool = False


@dataclass(slots=True)
class LnvMatchReport:
    """Complete archived LNV DataProject payload for one match."""

    match_id: int
    comp_id: int | None = None
    cid: int | None = None
    pid: int | None = None
    url: str | None = None
    match_code: str | None = None
    scoresheet_pdf_url: str | None = None
    datavolley_pdf_url: str | None = None
    spectators: int | None = None
    mvp_name: str | None = None
    home_team_name: str | None = None
    away_team_name: str | None = None
    home_coach: str | None = None
    away_coach: str | None = None
    venue: str | None = None
    referees: list[str] = field(default_factory=list)
    home_sets: int | None = None
    away_sets: int | None = None
    set_scores: dict[str, list[int]] = field(default_factory=dict)  # "1": [25, 18]
    set_durations: dict[str, int] = field(default_factory=dict)  # "1": 22
    partial_scores: dict[str, list[str]] = field(default_factory=dict)  # "1": ["8-7", "16-14", ...]
    total_duration_minutes: int | None = None
    home_players: list[LnvPlayerBoxScore] = field(default_factory=list)
    away_players: list[LnvPlayerBoxScore] = field(default_factory=list)
    rallies_by_set: dict[str, list[LnvRallyAction]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize report into a JSON-compatible dictionary for ArchiveService storage."""
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> LnvMatchReport:
        """Reconstruct :class:`LnvMatchReport` from an archived JSON dictionary."""

        def _box(raw: dict[str, Any]) -> LnvPlayerBoxScore:
            d = dict(raw)
            d["starter_sets"] = {int(k): str(v) for k, v in (d.get("starter_sets") or {}).items() if str(k).isdigit()}
            d["per_set"] = {str(k): v for k, v in (d.get("per_set") or {}).items()}
            return LnvPlayerBoxScore(**d)

        hp = [_box(p) for p in payload.get("home_players") or []]
        ap = [_box(p) for p in payload.get("away_players") or []]
        rallies: dict[str, list[LnvRallyAction]] = {}
        for sk, rows in (payload.get("rallies_by_set") or {}).items():
            rallies[str(sk)] = [LnvRallyAction(**r) for r in rows]
        return cls(
            match_id=int(payload["match_id"]),
            comp_id=payload.get("comp_id"),
            cid=payload.get("cid"),
            pid=payload.get("pid"),
            url=payload.get("url"),
            match_code=payload.get("match_code"),
            scoresheet_pdf_url=payload.get("scoresheet_pdf_url"),
            datavolley_pdf_url=payload.get("datavolley_pdf_url"),
            spectators=payload.get("spectators"),
            mvp_name=payload.get("mvp_name"),
            home_team_name=payload.get("home_team_name"),
            away_team_name=payload.get("away_team_name"),
            home_coach=payload.get("home_coach"),
            away_coach=payload.get("away_coach"),
            venue=payload.get("venue"),
            referees=list(payload.get("referees") or []),
            home_sets=payload.get("home_sets"),
            away_sets=payload.get("away_sets"),
            set_scores={str(k): list(v) for k, v in (payload.get("set_scores") or {}).items()},
            set_durations={str(k): int(v) for k, v in (payload.get("set_durations") or {}).items()},
            partial_scores={str(k): list(v) for k, v in (payload.get("partial_scores") or {}).items()},
            total_duration_minutes=payload.get("total_duration_minutes"),
            home_players=hp,
            away_players=ap,
            rallies_by_set=rallies,
        )


def parse_history_competition_ids(html: str) -> list[int]:
    """Extract all competition IDs listed on ``History.aspx?ID=...`` or ``MainHome.aspx``."""
    return sorted({int(x) for x in re.findall(r"CompetitionHome\.aspx\?ID=(\d+)", html)})


def parse_competition_phases(html: str, comp_id: int) -> tuple[str, list[int]]:
    """Extract competition title and phase IDs (``PID``) from ``CompetitionHome.aspx``."""
    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.find(id=re.compile(r"LBL_CompetitionName|LBL_CompetitionDescription|LBL_Title"))
    title = title_el.get_text(" ", strip=True) if title_el else ""
    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True)
    pids = sorted(
        {
            int(x)
            for x in re.findall(
                rf"CompetitionMatches\.aspx\?ID={comp_id}(?:&amp;|&|\\u0026)PID=(\d+)",
                html,
            )
        }
    )
    return title, pids


def parse_competition_teams(html: str, comp_id: int) -> dict[str, int]:
    """Extract normalized team name -> TeamID mapping from ``CompetitionHome.aspx``."""
    soup = BeautifulSoup(html, "html.parser")
    result: dict[str, int] = {}
    for el in soup.find_all(["a", "div", "span", "p"], onclick=True):
        m = re.search(rf"TeamDetails\.aspx\?TeamID=(\d+)&ID={comp_id}", str(el.get("onclick") or ""))
        if not m:
            continue
        tid = int(m.group(1))
        txt = _RE_WS.sub(" ", el.get_text(" ", strip=True)).strip()
        if txt:
            key = clean_lnv_team_name(txt) or normalize_ascii(txt)
            result.setdefault(key, tid)
    for a in soup.find_all("a", href=True):
        m = re.search(rf"TeamDetails\.aspx\?TeamID=(\d+)&ID={comp_id}", a["href"])
        if not m:
            continue
        tid = int(m.group(1))
        txt = _RE_WS.sub(" ", a.get_text(" ", strip=True)).strip()
        if txt:
            key = clean_lnv_team_name(txt) or normalize_ascii(txt)
            result.setdefault(key, tid)
    return result


def parse_team_roster_positions(html: str) -> dict[str, dict[str, Any]]:
    """Parse ``CompetitionTeamDetails.aspx`` roster rows into per-player official positions."""
    soup = BeautifulSoup(html, "html.parser")
    players_by_key: dict[str, dict[str, Any]] = {}
    seen_cards: set[str] = set()
    for el in soup.find_all(onclick=re.compile(r"PlayerDetails\.aspx")):
        txt = el.get_text(" | ", strip=True)
        if txt.count("|") < 1 and el.parent is not None:
            txt = el.parent.get_text(" | ", strip=True)
        if not txt or txt in seen_cards:
            continue
        seen_cards.add(txt)
        parts = [p.strip() for p in txt.split("|") if p.strip()]
        # Strip leading repeated header tokens if included inside parent container
        _roster_hdrs = (
            "#",
            "Nom",
            "Position",
            "Taille",
            "Année de création",
            "Hauteur d'attaque",
            "Hauteur de contre",
        )
        while parts and parts[0] in _roster_hdrs:
            parts.pop(0)
        jersey: str | None = None
        full_name: str | None = None
        raw_pos: str | None = None
        height_cm: int | None = None
        birth_year: int | None = None

        # Card usually prints jersey once or twice, then player name, then position
        for tok in parts:
            if tok.isdigit() and jersey is None and 0 < int(tok) < 100:
                jersey = tok
            elif full_name is None and not tok.isdigit() and len(tok) > 2:
                full_name = tok
            elif raw_pos is None and map_lnv_position_to_role(tok) is not None:
                raw_pos = tok
            elif tok.isdigit() and 140 <= int(tok) <= 230 and height_cm is None:
                height_cm = int(tok)
            elif tok.isdigit() and 1965 <= int(tok) <= 2016 and birth_year is None:
                birth_year = int(tok)

        if not full_name:
            continue
        role_enum = map_lnv_position_to_role(raw_pos)
        info = {
            "jersey": jersey,
            "full_name": full_name,
            "official_position": raw_pos,
            "official_role": role_enum.value if role_enum else None,
            "height_cm": height_cm,
            "birth_year": birth_year,
        }
        if jersey:
            players_by_key[f"j:{jersey}"] = info
        players_by_key[f"n:{normalize_ascii(full_name)}"] = info
    return players_by_key


def parse_competition_matches(html: str, *, comp_id: int, pid: int) -> list[LnvMatchRef]:
    """Extract all scheduled/played match references from ``CompetitionMatches.aspx``."""
    buckets: dict[str, dict[str, Any]] = defaultdict(dict)
    key_spans: dict[str, int] = {}

    for m in re.finditer(r'<input[^>]*id="([^"]*RADLIST_Matches_ctrl\d+)_HF_MatchDatetime"[^>]*>', html):
        vm = re.search(r'value="([^"]*)"', m.group(0))
        if vm:
            buckets[m.group(1)]["dt"] = vm.group(1)
            key_spans[m.group(1)] = m.start()

    for m in re.finditer(
        r'id="([^"]*RADLIST_Matches_ctrl\d+)_(?:Label2|LBL_HomeTeamName|Label6)"[^>]*>(?:\s*<[^>]+>)*\s*([^<\r\n]+)',
        html,
    ):
        val = m.group(2).strip()
        if val:
            buckets[m.group(1)].setdefault("h", val)

    for m in re.finditer(
        r'id="([^"]*RADLIST_Matches_ctrl\d+)_(?:Label4|LBL_GuestTeamName|Label7)"[^>]*>(?:\s*<[^>]+>)*\s*([^<\r\n]+)',
        html,
    ):
        val = m.group(2).strip()
        if val:
            buckets[m.group(1)].setdefault("a", val)

    for m in re.finditer(r'<input[^>]*id="([^"]*RADLIST_Matches_ctrl\d+)_HF_WonSetHome"[^>]*>', html):
        vm = re.search(r'value="([^"]*)"', m.group(0))
        if vm and vm.group(1).isdigit():
            buckets[m.group(1)]["hs"] = int(vm.group(1))

    for m in re.finditer(r'<input[^>]*id="([^"]*RADLIST_Matches_ctrl\d+)_HF_WonSetGuest"[^>]*>', html):
        vm = re.search(r'value="([^"]*)"', m.group(0))
        if vm and vm.group(1).isdigit():
            buckets[m.group(1)]["as"] = int(vm.group(1))

    results: list[LnvMatchRef] = []
    seen_mids: set[int] = set()
    for key, data in buckets.items():
        if "h" not in data or "a" not in data:
            continue
        pos = key_spans.get(key)
        if pos is None:
            continue
        chunk = html[pos : pos + 7000]
        ms_m = re.search(r"MatchStatistics\.aspx\?([^'\">\s]+)", chunk)
        if not ms_m:
            continue
        qs = html_lib.unescape(ms_m.group(1)).split("'")[0].split('"')[0].rstrip(";")
        mid_m = re.search(r"(?:^|&)mID=(\d+)", qs)
        if not mid_m:
            continue
        mid = int(mid_m.group(1))
        if mid in seen_mids:
            continue
        seen_mids.add(mid)
        cid_m = re.search(r"(?:^|&)CID=(\d+)", qs)
        cid = int(cid_m.group(1)) if cid_m else None

        dt_raw = str(data.get("dt") or "")
        iso_date: str | None = None
        hhmm: str | None = None
        if dt_raw:
            parts = dt_raw.split(" - ")
            try:
                iso_date = datetime.strptime(parts[0].strip(), "%d/%m/%Y").date().isoformat()
            except ValueError:
                iso_date = None
            if len(parts) > 1 and re.match(r"^\d{2}:\d{2}$", parts[1].strip()):
                hhmm = parts[1].strip()

        venue_m = re.search(rf'id="{re.escape(key)}_LB_Palasport"[^>]*>([^<]+)<', chunk)
        ref1_m = re.search(rf'id="{re.escape(key)}_LB_Arbitro1"[^>]*>([^<]+)<', chunk)
        ref2_m = re.search(rf'id="{re.escape(key)}_LB_Arbitro2"[^>]*>([^<]+)<', chunk)
        refs = [r.group(1).strip() for r in (ref1_m, ref2_m) if r and r.group(1).strip()]

        results.append(
            LnvMatchRef(
                comp_id=comp_id,
                cid=cid,
                pid=pid,
                match_id=mid,
                url=f"{DATAPROJECT_BASE}/MatchStatistics.aspx?{qs}",
                match_date=iso_date,
                match_time=hhmm,
                home_team=data["h"],
                away_team=data["a"],
                home_sets=data.get("hs"),
                away_sets=data.get("as"),
                venue=venue_m.group(1).strip() if venue_m else None,
                referees=refs,
            )
        )
    return results


def match_ffvb_to_dataproject(
    matches: list[dict[str, Any]],
    dp_refs_by_group: dict[str, list[LnvMatchRef]],
) -> dict[str, LnvMatchRef]:
    """Deterministically link FFVB AALNV matches to DataProject ``LnvMatchRef`` entries.

    *matches* items should provide ``code``, ``scheduled_date`` (``date`` or ``ISO str`` or ``None``),
    ``home_name``, and ``away_name``. Returns ``{match_code: LnvMatchRef}``.
    """
    matched: dict[str, LnvMatchRef] = {}
    used_dp_ids: set[int] = set()

    for m in matches:
        code = str(m["code"])
        grp = comp_group_from_code(code)
        if grp is None:
            continue
        candidates = dp_refs_by_group.get(grp, [])
        if not candidates:
            continue

        sdate = m.get("scheduled_date")
        if isinstance(sdate, str) and sdate:
            try:
                m_date = dt_date.fromisoformat(sdate[:10])
            except ValueError:
                m_date = None
        elif isinstance(sdate, dt_date):
            m_date = sdate
        else:
            m_date = None

        hc = clean_lnv_team_name(m.get("home_name"))
        ac = clean_lnv_team_name(m.get("away_name"))
        ht_toks = set(hc.split())
        at_toks = set(ac.split())

        best_ref: LnvMatchRef | None = None
        best_score = -1

        for ref in candidates:
            if ref.match_id in used_dp_ids:
                continue
            r_date: dt_date | None = None
            if ref.match_date:
                try:
                    r_date = dt_date.fromisoformat(ref.match_date)
                except ValueError:
                    r_date = None
            if m_date is not None and r_date is not None and abs((m_date - r_date).days) > 45:
                continue

            dhc = clean_lnv_team_name(ref.home_team)
            dac = clean_lnv_team_name(ref.away_team)
            sh = (
                3
                if hc and hc == dhc
                else (2 if hc and dhc and (hc in dhc or dhc in hc) else len(ht_toks & set(dhc.split())))
            )
            sa = (
                3
                if ac and ac == dac
                else (2 if ac and dac and (ac in dac or dac in ac) else len(at_toks & set(dac.split())))
            )
            if sh == 0 or sa == 0:
                continue

            day_bonus = 0
            if m_date is not None and r_date is not None:
                diff = abs((m_date - r_date).days)
                if diff == 0:
                    day_bonus = 3
                elif diff <= 3:
                    day_bonus = 2
                elif diff <= 14:
                    day_bonus = 1

            score = sh + sa + day_bonus
            if score > best_score:
                best_score = score
                best_ref = ref

        if best_ref is not None and best_score >= 4:
            matched[code] = best_ref
            used_dp_ids.add(best_ref.match_id)

    return matched


def extract_tab_pdf_url(html: str, folder_hint: str) -> str | None:
    """Extract Azure Blob PDF URL (``esfiles`` or ``dvfiles``) from postback HTML."""
    matches = re.findall(rf"https://[^'\"<\s]+{re.escape(folder_hint)}[^'\"<\s]+\.pdf", html, re.IGNORECASE)
    return matches[0] if matches else None


def _parse_int_cell(txt: str | None) -> int:
    s = (txt or "").strip()
    if not s or s in ("-", "."):
        return 0
    s = s.replace("+", "")
    try:
        return int(s)
    except ValueError:
        return 0


def _parse_signed_int_cell(txt: str | None) -> int | None:
    s = (txt or "").strip()
    if not s or s in ("-", "."):
        return None
    s = s.replace("+", "")
    try:
        return int(s)
    except ValueError:
        return None


def _parse_pct_cell(txt: str | None) -> float | None:
    s = (txt or "").replace("%", "").strip()
    if not s or s in ("-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_dataproject_stats_table(table: Any) -> list[LnvPlayerBoxScore]:
    """Parse one DataProject RadGrid stats table (``RG_HomeTeam`` or ``RG_GuestTeam``) dynamically."""
    if table is None:
        return []
    trs = table.find_all("tr")
    if len(trs) < 3:
        return []

    # Build clean header map from top-header row (row 0) and sub-header row (row 1).
    # Mobile responsive summary columns carry short codes ("Po", "Rc", "At", "Bl") in row 0.
    top_headers: list[str] = []
    for cell in trs[0].find_all(["th", "td"]):
        colspan = int(cell.get("colspan") or 1)
        label = cell.get_text(" ", strip=True)
        top_headers.extend([label] * colspan)

    sub_headers = [c.get_text(" ", strip=True) for c in trs[1].find_all(["th", "td"])]
    col_keys: list[str | None] = []
    for idx, sub in enumerate(sub_headers):
        top = top_headers[idx] if idx < len(top_headers) else ""
        if top in ("Po", "Rc", "At", "Bl"):
            col_keys.append(None)  # Skip duplicate responsive summary cells
            continue
        t_norm = normalize_ascii(top)
        s_norm = normalize_ascii(sub)
        if idx == 0:
            col_keys.append("jersey")
        elif idx == 1:
            col_keys.append("name")
        elif t_norm == "SETS" and s_norm in ("1", "2", "3", "4", "5"):
            col_keys.append(f"set_{s_norm}")
        elif t_norm == "POINTS":
            if s_norm == "TOT":
                col_keys.append("pts_tot")
            elif s_norm in ("PS", "BP"):
                col_keys.append("pts_bp")
            elif s_norm in ("G P", "W L"):
                col_keys.append("pts_gl")
            else:
                col_keys.append(None)
        elif "SERV" in t_norm:
            if s_norm == "TOT":
                col_keys.append("srv_tot")
            elif s_norm == "ERR":
                col_keys.append("srv_err")
            elif s_norm == "ACE":
                col_keys.append("srv_ace")
            else:
                col_keys.append(None)
        elif "RECEPT" in t_norm:
            if s_norm == "TOT":
                col_keys.append("rec_tot")
            elif s_norm == "ERR":
                col_keys.append("rec_err")
            elif "POS" in s_norm:
                col_keys.append("rec_pos")
            elif "EXC" in s_norm:
                col_keys.append("rec_exc")
            else:
                col_keys.append(None)
        elif "ATTAQ" in t_norm or "SPIKE" in t_norm or "ATTACK" in t_norm:
            if s_norm == "TOT":
                col_keys.append("att_tot")
            elif s_norm == "ERR":
                col_keys.append("att_err")
            elif s_norm == "BLK":
                col_keys.append("att_blk")
            elif "%" in sub or "PCT" in s_norm:
                col_keys.append("att_pct")
            elif "EXC" in s_norm or "PTS" in s_norm or "GAG" in s_norm or "KILL" in s_norm:
                col_keys.append("att_pts")
            else:
                col_keys.append(None)
        elif "BLK" in t_norm or "CONTRE" in t_norm or "BLOCK" in t_norm:
            if "PT" in s_norm:
                col_keys.append("blk_pts")
            else:
                col_keys.append(None)
        else:
            col_keys.append(None)

    players: list[LnvPlayerBoxScore] = []
    for tr in trs[2:]:
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(cells) < 5:
            continue
        raw_map: dict[str, str] = {}
        for idx, val in enumerate(cells):
            if idx < len(col_keys) and col_keys[idx]:
                raw_map[col_keys[idx]] = val  # type: ignore[index]

        name = (raw_map.get("name") or "").strip()
        if not name or name.upper().startswith("TOTAL"):
            continue
        is_libero = False
        if name.endswith("(L)"):
            is_libero = True
            name = name[:-3].strip()
        jersey = (raw_map.get("jersey") or "").strip() or None

        starter_sets: dict[int, str] = {}
        for snum in range(1, 6):
            sv = (raw_map.get(f"set_{snum}") or "").strip()
            if sv:
                starter_sets[snum] = sv

        players.append(
            LnvPlayerBoxScore(
                jersey=jersey,
                name=name,
                is_libero=is_libero,
                starter_sets=starter_sets,
                points_total=_parse_int_cell(raw_map.get("pts_tot")),
                break_points=_parse_int_cell(raw_map.get("pts_bp")),
                gain_loss=_parse_signed_int_cell(raw_map.get("pts_gl")),
                serve_total=_parse_int_cell(raw_map.get("srv_tot")),
                serve_errors=_parse_int_cell(raw_map.get("srv_err")),
                serve_aces=_parse_int_cell(raw_map.get("srv_ace")),
                rec_total=_parse_int_cell(raw_map.get("rec_tot")),
                rec_errors=_parse_int_cell(raw_map.get("rec_err")),
                rec_pos_pct=_parse_pct_cell(raw_map.get("rec_pos")),
                rec_exc_pct=_parse_pct_cell(raw_map.get("rec_exc")),
                att_total=_parse_int_cell(raw_map.get("att_tot")),
                att_errors=_parse_int_cell(raw_map.get("att_err")),
                att_blocked=_parse_int_cell(raw_map.get("att_blk")),
                att_points=_parse_int_cell(raw_map.get("att_pts")),
                att_pct=_parse_pct_cell(raw_map.get("att_pct")),
                block_points=_parse_int_cell(raw_map.get("blk_pts")),
            )
        )
    return players


def parse_match_statistics_html(
    html: str,
    *,
    match_id: int = 0,
    comp_id: int | None = None,
    cid: int | None = None,
    pid: int | None = None,
    url: str = "",
) -> LnvMatchReport:
    """Parse the main ``MatchStatistics.aspx`` page (match & per-set DataVolley tables)."""
    soup = BeautifulSoup(html, "html.parser")

    def _txt(id_pat: str) -> str | None:
        el = soup.find(id=re.compile(id_pat))
        if el is None:
            return None
        t = _RE_WS.sub(" ", el.get_text(" ", strip=True)).strip()
        return t or None

    spectators: int | None = None
    spec_raw = _txt(r"Content_Main_LBL_Spectators$")
    if spec_raw and (m := re.search(r"(\d+)", spec_raw)):
        spectators = int(m.group(1))

    mvp_name = _txt(r"Content_Main_HYL_MostValuePlayer$|Content_Main_LB_MostValuePlayer$")
    home_team = _txt(r"Content_Main_LBL_HomeTeam$")
    away_team = _txt(r"Content_Main_LBL_GuestTeam$")
    venue = _txt(r"Content_Main_LB_Stadium$")
    hs_raw = _txt(r"Content_Main_LBL_WonSetHome$")
    as_raw = _txt(r"Content_Main_LBL_WonSetGuest$")
    refs_raw = _txt(r"Content_Main_LB_Referees$")
    refs = [r.strip() for r in refs_raw.split(" - ") if r.strip()] if refs_raw else []

    home_coach_raw = _txt(r"RP_MatchStats_Coach_Home_0$")
    away_coach_raw = _txt(r"RP_MatchStats_Coach_Guest_0$")

    def _clean_coach(raw: str | None) -> str | None:
        if not raw:
            return None
        cleaned = re.sub(r"^\(?\s*Entra[îi]neur\s*:\s*", "", raw, flags=re.IGNORECASE).rstrip(")").strip()
        return cleaned or None

    home_tables = soup.find_all(id=re.compile(r"(?:^|_)RG_HomeTeam$"))
    away_tables = soup.find_all(id=re.compile(r"(?:^|_)RG_GuestTeam$"))
    # DataProject renders Match Total first (block 0), followed by Set 1..N (blocks 1..N)
    home_players: list[LnvPlayerBoxScore] = []
    away_players: list[LnvPlayerBoxScore] = []
    if home_tables:
        home_players = _parse_dataproject_stats_table(home_tables[0])
    if away_tables:
        away_players = _parse_dataproject_stats_table(away_tables[0])

    # Attach per-set breakdowns (tables index 1..N) keyed by (jersey, name)
    def _attach_per_set(players: list[LnvPlayerBoxScore], tables: list[Any]) -> None:
        by_key = {(p.jersey, normalize_ascii(p.name)): p for p in players}
        for set_idx, tbl in enumerate(tables[1:], start=1):
            set_rows = _parse_dataproject_stats_table(tbl)
            for sp in set_rows:
                target = by_key.get((sp.jersey, normalize_ascii(sp.name)))
                if target is None:
                    continue
                target.per_set[str(set_idx)] = {
                    "points": sp.points_total,
                    "bp": sp.break_points,
                    "gain_loss": sp.gain_loss,
                    "serve_tot": sp.serve_total,
                    "serve_err": sp.serve_errors,
                    "serve_ace": sp.serve_aces,
                    "rec_tot": sp.rec_total,
                    "rec_err": sp.rec_errors,
                    "rec_pos_pct": sp.rec_pos_pct,
                    "rec_exc_pct": sp.rec_exc_pct,
                    "att_tot": sp.att_total,
                    "att_err": sp.att_errors,
                    "att_blk": sp.att_blocked,
                    "att_pts": sp.att_points,
                    "att_pct": sp.att_pct,
                    "block_pts": sp.block_points,
                }

    _attach_per_set(home_players, home_tables)
    _attach_per_set(away_players, away_tables)

    return LnvMatchReport(
        match_id=match_id,
        comp_id=comp_id,
        cid=cid,
        pid=pid,
        url=url or None,
        spectators=spectators,
        mvp_name=mvp_name,
        home_team_name=home_team,
        away_team_name=away_team,
        home_coach=_clean_coach(home_coach_raw),
        away_coach=_clean_coach(away_coach_raw),
        venue=venue,
        referees=refs,
        home_sets=int(hs_raw) if (hs_raw and hs_raw.isdigit()) else None,
        away_sets=int(as_raw) if (as_raw and as_raw.isdigit()) else None,
        home_players=home_players,
        away_players=away_players,
    )


def parse_play_by_play_set_count(html: str) -> int:
    """Return number of SET tabs visible in DataProject ``RTS_PlayByPlay``."""
    soup = BeautifulSoup(html, "html.parser")
    pbp_tabs = soup.find(id=re.compile(r"RTS_PlayByPlay$"))
    if pbp_tabs is None:
        return 0
    return len([li for li in pbp_tabs.find_all("li") if "SET" in li.get_text(" ", strip=True).upper()])


def parse_play_by_play_html(html: str, set_number: int) -> list[LnvRallyAction]:
    """Parse one Set's ``RLV_PlayByPlay`` rows into chronological :class:`LnvRallyAction` list."""
    soup = BeautifulSoup(html, "html.parser")
    rows_out: list[LnvRallyAction] = []
    for row in soup.find_all(id=re.compile(r"RLV_PlayByPlay_ctrl\d+_PlayByPlayRow$")):
        vals: dict[str, str] = {}
        for tag in row.find_all(["input", "span"]):
            tid = tag.get("id") or ""
            short = tid.rsplit("_", 1)[-1]
            v = tag.get("value") if tag.name == "input" else tag.get_text(" ", strip=True)
            if v:
                vals[short] = str(v).strip()

        h_sc = int(vals["LBLPointsHome"]) if vals.get("LBLPointsHome", "").isdigit() else None
        a_sc = int(vals["LBLPointsGuest"]) if vals.get("LBLPointsGuest", "").isdigit() else None
        if h_sc is None or a_sc is None:
            continue

        winner_flag = vals.get("HFWinnerHomeNotGuest")
        winner_num = vals.get("HF_WinnerHomeNotGuest")
        winner_side: str | None = None
        if winner_flag == "True" or winner_num == "1":
            winner_side = "HOME"
        elif winner_flag == "False" or winner_num == "0":
            winner_side = "AWAY"

        team_flag = vals.get("HFTeam")
        player_raw = vals.get("LBLPlayerHome") or vals.get("LBLPlayerGuest") or ""
        skill_text = vals.get("LBLSkillHome") or vals.get("LBLSkillGuest") or ""
        jersey = vals.get("HFPlayerNumber")
        if not jersey and player_raw:
            m_j = re.match(r"^(\d+)\s+(.+)$", player_raw)
            if m_j:
                jersey = m_j.group(1)
                player_raw = m_j.group(2)

        rally_id = int(vals["HFRallyID"]) if vals.get("HFRallyID", "").isdigit() else None
        rtype = vals.get("HFRallyType")
        is_to = "TEMPS MORT" in skill_text.upper() or rtype == "2"
        is_sub = "REMPL" in skill_text.upper() or rtype == "3"

        rows_out.append(
            LnvRallyAction(
                set_number=set_number,
                rally_id=rally_id,
                home_score=h_sc,
                away_score=a_sc,
                winner_side=winner_side,
                team_flag=team_flag,
                player_jersey=jersey,
                player_name=player_raw or None,
                skill=vals.get("HFSkill"),
                skill_type=vals.get("HFSkillType"),
                action_text=skill_text or None,
                is_timeout=is_to,
                is_substitution=is_sub,
            )
        )
    return rows_out


def parse_datavolley_pdf_bytes(data: bytes) -> dict[str, Any]:
    """Extract match code, spectators, set durations, and partial scores from a DataVolley PDF."""
    if not data or not data.startswith(b"%PDF"):
        return {}
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return {}
    try:
        if len(doc) == 0:
            return {}
        text = doc[0].get_text("text") or ""
    finally:
        doc.close()

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    out: dict[str, Any] = {"set_durations": {}, "partial_scores": {}, "set_scores": {}}

    # Locate Match Code (e.g. D1F002) right after "Arbitres" or matching LNV code pattern
    for ln in lines[:40]:
        if re.match(r"^(D1F|D1M|D2M|LAF|LAM|LBM|MSL|SPS|FAZ|PAZ|PBZ|DAZ|PBA|PBB|SCF|SCM|SF|SM)\d{3}$", ln):
            out["match_code"] = ln
            break

    # Extract set rows between "Score" and "1.21" / "52 76"
    # Note lines look like: '1', '0.22', '8- 7', '9- 16', '9- 21', '10-25'
    for idx, ln in enumerate(lines):
        if ln == "Durée" and idx + 3 < len(lines):
            # Collect subsequent lines up to the first team name / "Points"
            cur = idx + 3
            while cur < len(lines) and not lines[cur].startswith("Points"):
                tok = lines[cur]
                if tok in ("1", "2", "3", "4", "5") and cur + 1 < len(lines):
                    snum = int(tok)
                    dm = re.match(r"^(\d+)\.(\d{2})$", lines[cur + 1])
                    if dm:
                        dur_min = int(dm.group(1)) * 60 + int(dm.group(2))
                        out["set_durations"][str(snum)] = dur_min
                        partials: list[str] = []
                        j = cur + 2
                        while j < len(lines) and re.match(r"^\d+\s*-\s*\d+$", lines[j]):
                            partials.append(_RE_WS.sub("", lines[j]))
                            j += 1
                        if partials:
                            # Final score is the last X-Y pair; preceding pairs are checkpoints (8, 16, 21)
                            fin = partials[-1].split("-")
                            out["set_scores"][str(snum)] = [int(fin[0]), int(fin[1])]
                            if len(partials) > 1:
                                out["partial_scores"][str(snum)] = partials[:-1]
                        cur = j
                        continue
                elif dm_tot := re.match(r"^(\d+)\.(\d{2})$", tok):
                    out["total_duration_minutes"] = int(dm_tot.group(1)) * 60 + int(dm_tot.group(2))
                cur += 1
            break
    return out


def merge_fdme_with_lnv_report(fdme: FdmeRecord, report: LnvMatchReport) -> FdmeRecord:
    """Enrich an eScoresheet :class:`FdmeRecord` with full DataProject player names and durations."""
    if not report.home_players and not report.away_players:
        return fdme

    def _enrich_players(players: list[PlayerRecord], box_rows: list[LnvPlayerBoxScore]) -> None:
        by_jersey = {r.jersey: r for r in box_rows if r.jersey}
        for p in players:
            box = by_jersey.get(p.jersey) if p.jersey else None
            if box is None:
                p_norm = normalize_ascii(p.name)
                for r in box_rows:
                    r_norm = normalize_ascii(r.name)
                    if p_norm and r_norm and (p_norm in r_norm or r_norm in p_norm):
                        box = r
                        break
            if box is not None and len(box.name) >= len(p.name):
                p.name = box.name
            if box is not None and box.is_libero:
                p.is_libero = True

    if len(fdme.team_data) >= 2:
        _enrich_players(fdme.team_data[0].players, report.home_players)
        _enrich_players(fdme.team_data[0].liberos, report.home_players)
        if not fdme.team_data[0].coaches and report.home_coach:
            fdme.team_data[0].coaches.append(CoachRecord(role="EA", name=report.home_coach, licence=None))

        _enrich_players(fdme.team_data[1].players, report.away_players)
        _enrich_players(fdme.team_data[1].liberos, report.away_players)
        if not fdme.team_data[1].coaches and report.away_coach:
            fdme.team_data[1].coaches.append(CoachRecord(role="EA", name=report.away_coach, licence=None))

    if report.total_duration_minutes and not fdme.total_duration_minutes:
        fdme.total_duration_minutes = report.total_duration_minutes
    return fdme


def _reconstruct_services_from_rallies(
    rallies: list[LnvRallyAction],
    home_score: int,
    away_score: int,
) -> tuple[dict[int, list[int]], dict[int, list[int]], Side | None, bool, bool, tuple[int, int] | None]:
    """Reconstruct exact FFVB service turn grids from DataProject point-by-point rallies."""
    pts = [r for r in rallies if not r.is_timeout and not r.is_substitution]
    pts.sort(key=lambda r: (r.home_score + r.away_score, r.rally_id or 0))
    if not pts:
        return {}, {}, None, False, False, None

    # Deduplicate same cumulative point
    dedup: list[LnvRallyAction] = []
    seen_tot: set[int] = set()
    for r in pts:
        tot = r.home_score + r.away_score
        if tot > 0 and tot not in seen_tot:
            seen_tot.add(tot)
            dedup.append(r)
    if not dedup:
        return {}, {}, None, False, False, None

    def _infer_point_winner(r: LnvRallyAction, prev_h_sc: int, prev_a_sc: int) -> Side | None:
        dh = r.home_score - prev_h_sc
        da = r.away_score - prev_a_sc
        if dh > 0 and da == 0:
            return Side.HOME
        if da > 0 and dh == 0:
            return Side.AWAY
        if r.winner_side == "HOME":
            return Side.HOME
        if r.winner_side == "AWAY":
            return Side.AWAY
        return None

    first_w = _infer_point_winner(dedup[0], 0, 0)
    if first_w is None:
        return {}, {}, None, False, False, None

    # Infer initial serving side from server action/flag on rally 1 when clear, else first point winner
    first_srv_side: Side
    if dedup[0].team_flag == "*":
        first_srv_side = Side.HOME
    elif dedup[0].team_flag == "a":
        first_srv_side = Side.AWAY
    else:
        first_srv_side = first_w

    home_srv: dict[int, list[int]] = defaultdict(list)
    away_srv: dict[int, list[int]] = defaultdict(list)

    cur_srv = first_srv_side
    rot = {Side.HOME: 1, Side.AWAY: 1}
    prev_h, prev_a = 0, 0
    sw_score: tuple[int, int] | None = None

    for r in dedup:
        w = _infer_point_winner(r, prev_h, prev_a)
        if w is None:
            continue
        if sw_score is None and (r.home_score == 8 or r.away_score == 8) and max(home_score, away_score) <= 20:
            sw_score = (r.home_score, r.away_score)
        if w != cur_srv:
            # Serving side loses serve -> record end score for current server
            if cur_srv == Side.HOME:
                home_srv[rot[Side.HOME]].append(prev_h)
                rot[Side.AWAY] = (rot[Side.AWAY] % 6) + 1
            else:
                away_srv[rot[Side.AWAY]].append(prev_a)
                rot[Side.HOME] = (rot[Side.HOME] % 6) + 1
            cur_srv = w
        prev_h, prev_a = r.home_score, r.away_score

    # Final point closes the active server's final turn
    if cur_srv == Side.HOME:
        home_srv[rot[Side.HOME]].append(prev_h)
    else:
        away_srv[rot[Side.AWAY]].append(prev_a)

    return (
        dict(home_srv),
        dict(away_srv),
        first_srv_side,
        first_srv_side == Side.AWAY,
        first_srv_side == Side.HOME,
        sw_score,
    )


def build_fdme_from_lnv_report(
    report: LnvMatchReport,
    *,
    match_code: str,
    season: Season | None = None,
    match_date: str | None = None,
    match_time: str | None = None,
    competition_name: str | None = None,
) -> FdmeRecord:
    """Build a canonical :class:`FdmeRecord` from DataProject when eScoresheet PDF is missing."""
    home_players = [
        PlayerRecord(name=p.name, jersey=p.jersey, licence=None, is_captain=False, is_libero=p.is_libero)
        for p in report.home_players
    ]
    away_players = [
        PlayerRecord(name=p.name, jersey=p.jersey, licence=None, is_captain=False, is_libero=p.is_libero)
        for p in report.away_players
    ]
    home_coaches = [CoachRecord(role="EA", name=report.home_coach)] if report.home_coach else []
    away_coaches = [CoachRecord(role="EA", name=report.away_coach)] if report.away_coach else []

    set_nums: set[int] = set()
    for sk in report.set_scores:
        if sk.isdigit():
            set_nums.add(int(sk))
    for sk in report.rallies_by_set:
        if sk.isdigit():
            set_nums.add(int(sk))
    for p in [*report.home_players, *report.away_players]:
        for sk in p.starter_sets:
            if str(sk).isdigit():
                set_nums.add(int(sk))

    sets_out: list[SetRecord] = []
    for snum in sorted(set_nums):
        rallies = report.rallies_by_set.get(str(snum), [])
        sc_pair = report.set_scores.get(str(snum))
        if sc_pair and len(sc_pair) == 2:
            hs, as_ = sc_pair[0], sc_pair[1]
        elif rallies:
            hs = max(r.home_score for r in rallies)
            as_ = max(r.away_score for r in rallies)
        else:
            continue

        h_form = {
            int(pos): p.jersey
            for p in report.home_players
            if p.jersey and (pos := p.starter_sets.get(snum)) in ("1", "2", "3", "4", "5", "6")
        }
        a_form = {
            int(pos): p.jersey
            for p in report.away_players
            if p.jersey and (pos := p.starter_sets.get(snum)) in ("1", "2", "3", "4", "5", "6")
        }

        h_srv, a_srv, first_srv, h_init_x, a_init_x, sw_sc = _reconstruct_services_from_rallies(rallies, hs, as_)
        sets_out.append(
            SetRecord(
                number=snum,
                score=(hs, as_),
                score_a=hs,
                score_b=as_,
                first_serving_side=first_srv,
                duration_minutes=report.set_durations.get(str(snum)),
                court_switch_score=sw_sc if snum == 5 else None,
                left_team_data=TeamSetDataRecord(
                    is_A_team=True,
                    formation=h_form,
                    first_server=(first_srv == Side.HOME) if first_srv else None,
                    points=hs,
                    won=hs > as_,
                    services=h_srv,
                    had_initial_x=h_init_x,
                ),
                right_team_data=TeamSetDataRecord(
                    is_A_team=False,
                    formation=a_form,
                    first_server=(first_srv == Side.AWAY) if first_srv else None,
                    points=as_,
                    won=as_ > hs,
                    services=a_srv,
                    had_initial_x=a_init_x,
                ),
            )
        )

    h_sets = (
        report.home_sets
        if report.home_sets is not None
        else sum(1 for s in sets_out if s.score and s.score[0] > s.score[1])
    )
    a_sets = (
        report.away_sets
        if report.away_sets is not None
        else sum(1 for s in sets_out if s.score and s.score[1] > s.score[0])
    )
    refs: list[RefereeRecord] = []
    if len(report.referees) >= 1:
        refs.append(
            RefereeRecord(licence=None, name=report.referees[0], entity=None, department=None, role=RoleReferee.PREMIER)
        )
    if len(report.referees) >= 2:
        refs.append(
            RefereeRecord(licence=None, name=report.referees[1], entity=None, department=None, role=RoleReferee.SECOND)
        )

    gender, category = ("FEMININ", "SENIOR") if comp_group_from_code(match_code) == "F" else ("MASCULIN", "SENIOR")
    return FdmeRecord(
        code=match_code,
        entity="AALNV",
        season=season,
        date=match_date,
        time=match_time,
        venue=report.venue,
        gender=gender,
        category=category,
        competition_name=competition_name,
        competition_entity="AALNV",
        played=bool(sets_out or h_sets or a_sets),
        forfeit=False,
        winner=report.home_team_name if h_sets > a_sets else (report.away_team_name if a_sets > h_sets else None),
        score_final=f"{h_sets}/{a_sets}",
        sets_a=h_sets,
        sets_b=a_sets,
        home_sets=h_sets,
        away_sets=a_sets,
        total_duration_minutes=report.total_duration_minutes,
        team_data=[
            TeamDataRecord(
                is_A_team=True,
                is_Left_team=True,
                team_name=report.home_team_name,
                players=home_players,
                liberos=[p for p in home_players if p.is_libero],
                coaches=home_coaches,
                sets_won=h_sets,
                total_points=sum(s.score[0] for s in sets_out if s.score),
            ),
            TeamDataRecord(
                is_A_team=False,
                is_Left_team=False,
                team_name=report.away_team_name,
                players=away_players,
                liberos=[p for p in away_players if p.is_libero],
                coaches=away_coaches,
                sets_won=a_sets,
                total_points=sum(s.score[1] for s in sets_out if s.score),
            ),
        ],
        sets=sets_out,
        referees=refs,
    )


def _extract_aspnet_form_state(html: str) -> dict[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    data: dict[str, str] = {}
    for inp in soup.find_all("input"):
        nm = inp.get("name")
        if not nm:
            continue
        itype = str(inp.get("type") or "").lower()
        if itype in ("submit", "button", "image"):
            continue
        data[str(nm)] = str(inp.get("value") or "")
    return data


async def _request_with_retry(
    op: Any,
    *,
    retries: int = 3,
) -> httpx.Response:
    """Execute an async httpx request callable with bounded backoff on transient network/5xx errors."""
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = await op()
            if resp.status_code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                await asyncio.sleep(0.5 * (2**attempt))
                continue
            return resp
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_exc = exc
            if attempt + 1 >= retries:
                raise
            await asyncio.sleep(0.5 * (2**attempt))
    assert last_exc is not None
    raise last_exc


async def _post_telerik_tab(
    client: httpx.AsyncClient,
    url: str,
    base_html: str,
    rts_target: str,
    state_field: str,
    index: int,
) -> str:
    data = _extract_aspnet_form_state(base_html)
    data[state_field] = json.dumps({"selectedIndexes": [str(index)], "logEntries": [], "scrollState": {}})
    data["__EVENTTARGET"] = rts_target
    data["__EVENTARGUMENT"] = json.dumps({"type": 0, "index": str(index)})
    resp = await _request_with_retry(lambda: client.post(url, data=data))
    resp.raise_for_status()
    return resp.text


class LnvDataProjectClient:
    """Async client for discovering and fetching LNV pro match reports and eScoresheets."""

    def __init__(self, *, concurrency: int = 4, timeout: float = 25.0) -> None:
        self._concurrency = max(1, concurrency)
        self._sem: asyncio.Semaphore | None = None
        self._sem_loop: asyncio.AbstractEventLoop | None = None
        self._timeout = timeout

    def _get_sem(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem_loop is not loop:
            self._sem = asyncio.Semaphore(self._concurrency)
            self._sem_loop = loop
        return self._sem

    async def _get_text(self, client: httpx.AsyncClient, url: str) -> str:
        async with self._get_sem():
            resp = await _request_with_retry(lambda: client.get(url))
            resp.raise_for_status()
            return resp.text

    async def fetch_bytes(self, client: httpx.AsyncClient, url: str) -> bytes | None:
        async with self._get_sem():
            resp = await _request_with_retry(lambda: client.get(url))
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.content

    async def discover_index(
        self,
        *,
        include_groups: tuple[str, ...] = ("F", "M1", "M2"),
        recent_only: bool = False,
        min_comp_id: int = 110,
    ) -> tuple[dict[str, list[LnvMatchRef]], dict[int, LnvCompetitionRef]]:
        """Discover LNV competitions, phases, teams, and matches from DataProject."""
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as client:
            seed_tasks = {
                g: self._get_text(client, f"{DATAPROJECT_BASE}/History.aspx?ID={LNV_HISTORY_SEEDS[g]}")
                for g in include_groups
            }
            seed_htmls = await asyncio.gather(*seed_tasks.values(), return_exceptions=True)
            comp_group_map: dict[int, str] = {}
            for grp, html in zip(seed_tasks.keys(), seed_htmls, strict=True):
                if isinstance(html, BaseException):
                    continue
                for cid in parse_history_competition_ids(html):
                    if recent_only and cid < min_comp_id:
                        continue
                    comp_group_map[cid] = grp

            # Also check MainHome.aspx for newly created competitions not yet in History
            home_html = await self._get_text(client, f"{DATAPROJECT_BASE}/MainHome.aspx")
            for cid in parse_history_competition_ids(home_html):
                if cid not in comp_group_map and (not recent_only or cid >= min_comp_id):
                    comp_group_map[cid] = "M1"  # title inference corrects group below

            comp_ids = sorted(comp_group_map.keys())
            comp_htmls = await asyncio.gather(
                *[self._get_text(client, f"{DATAPROJECT_BASE}/CompetitionHome.aspx?ID={cid}") for cid in comp_ids],
                return_exceptions=True,
            )

            comps: dict[int, LnvCompetitionRef] = {}
            phase_tasks: list[tuple[int, int]] = []
            for cid, res in zip(comp_ids, comp_htmls, strict=True):
                if isinstance(res, BaseException):
                    continue
                title, pids = parse_competition_phases(res, cid)
                if not pids or "TEST" in title.upper():
                    continue
                grp = comp_group_map[cid]
                tnorm = normalize_ascii(title)
                if "FEMIN" in tnorm or "SAFORELLE" in tnorm or "LAF" in tnorm:
                    grp = "F"
                elif "LIGUE B" in tnorm or "VOLSTAR MASCULINE 2" in tnorm or "D2M" in tnorm:
                    grp = "M2"
                elif "MASCUL" in tnorm or "SPIKE" in tnorm or "ALTERNA" in tnorm:
                    grp = "M1"
                team_ids = parse_competition_teams(res, cid)
                comps[cid] = LnvCompetitionRef(comp_id=cid, group=grp, title=title, pids=pids, team_ids=team_ids)
                for pid in pids:
                    phase_tasks.append((cid, pid))

            phase_htmls = await asyncio.gather(
                *[
                    self._get_text(client, f"{DATAPROJECT_BASE}/CompetitionMatches.aspx?ID={cid}&PID={pid}")
                    for cid, pid in phase_tasks
                ],
                return_exceptions=True,
            )

            refs_by_group: dict[str, list[LnvMatchRef]] = defaultdict(list)
            for (cid, pid), res in zip(phase_tasks, phase_htmls, strict=True):
                if isinstance(res, BaseException):
                    continue
                grp = comps[cid].group
                refs_by_group[grp].extend(parse_competition_matches(res, comp_id=cid, pid=pid))

            return dict(refs_by_group), comps

    async def fetch_team_positions_map(
        self,
        client: httpx.AsyncClient,
        comps: dict[int, LnvCompetitionRef],
    ) -> dict[tuple[int, str], dict[str, dict[str, Any]]]:
        """Fetch official player positions once per ``(comp_id, team_name)``."""
        tasks: list[tuple[int, str, int]] = []
        for comp_id, comp in comps.items():
            for tname, tid in comp.team_ids.items():
                tasks.append((comp_id, tname, tid))

        htmls = await asyncio.gather(
            *[
                self._get_text(client, f"{DATAPROJECT_BASE}/CompetitionTeamDetails.aspx?TeamID={tid}&ID={cid}")
                for cid, _tn, tid in tasks
            ],
            return_exceptions=True,
        )
        out: dict[tuple[int, str], dict[str, dict[str, Any]]] = {}
        for (comp_id, tname, _tid), res in zip(tasks, htmls, strict=True):
            if isinstance(res, str):
                out[(comp_id, tname)] = parse_team_roster_positions(res)
        return out

    async def fetch_full_match_payload(
        self,
        client: httpx.AsyncClient,
        ref: LnvMatchRef,
        *,
        positions_by_team: dict[tuple[int, str], dict[str, dict[str, Any]]] | None = None,
        fetch_play_by_play: bool = True,
        fetch_pdfs: bool = True,
    ) -> tuple[LnvMatchReport, bytes | None]:
        """Fetch ``MatchStatistics.aspx`` box scores, eScoresheet PDF, DataVolley PDF, and PlayByPlay."""
        base_html = await self._get_text(client, ref.url)
        report = parse_match_statistics_html(
            base_html,
            match_id=ref.match_id,
            comp_id=ref.comp_id,
            cid=ref.cid,
            pid=ref.pid,
            url=ref.url,
        )
        if not report.home_team_name:
            report.home_team_name = ref.home_team
        if not report.away_team_name:
            report.away_team_name = ref.away_team

        # Attach official team roster positions when already fetched
        if positions_by_team and report.comp_id:
            for side_players, side_name in (
                (report.home_players, report.home_team_name),
                (report.away_players, report.away_team_name),
            ):
                key_name = clean_lnv_team_name(side_name) or normalize_ascii(side_name)
                pos_map = positions_by_team.get((report.comp_id, key_name))
                if not pos_map:
                    continue
                for pl in side_players:
                    meta = (pos_map.get(f"j:{pl.jersey}") if pl.jersey else None) or pos_map.get(
                        f"n:{normalize_ascii(pl.name)}"
                    )
                    if meta:
                        pl.official_position = meta.get("official_position")
                        pl.official_role = meta.get("official_role")
                        pl.height_cm = meta.get("height_cm")
                        pl.birth_year = meta.get("birth_year")

        # Postback tabs concurrently after initial GET
        async def _fetch_scoresheet() -> tuple[str | None, bytes | None]:
            async with self._get_sem():
                tab_html = await _post_telerik_tab(
                    client,
                    ref.url,
                    base_html,
                    "ctl00$Content_Main$RTS_TheMatch",
                    "ctl00_Content_Main_RTS_TheMatch_ClientState",
                    2,
                )
            pdf_url = extract_tab_pdf_url(tab_html, "esfiles")
            if not pdf_url or not fetch_pdfs:
                return pdf_url, None
            pdf_bytes = await self.fetch_bytes(client, pdf_url)
            return pdf_url, pdf_bytes

        async def _fetch_datavolley_meta() -> dict[str, Any]:
            async with self._get_sem():
                tab_html = await _post_telerik_tab(
                    client,
                    ref.url,
                    base_html,
                    "ctl00$Content_Main$RTS_TheMatch",
                    "ctl00_Content_Main_RTS_TheMatch_ClientState",
                    3,
                )
            dv_url = extract_tab_pdf_url(tab_html, "dvfiles")
            report.datavolley_pdf_url = dv_url
            if not dv_url or not fetch_pdfs:
                return {}
            dv_bytes = await self.fetch_bytes(client, dv_url)
            return parse_datavolley_pdf_bytes(dv_bytes) if dv_bytes else {}

        async def _fetch_pbp() -> dict[str, list[LnvRallyAction]]:
            if not fetch_play_by_play:
                return {}
            async with self._get_sem():
                pbp_html = await _post_telerik_tab(
                    client,
                    ref.url,
                    base_html,
                    "ctl00$Content_Main$RTS_MatchInfo",
                    "RTS_MatchInfo_ClientState",
                    2,
                )
            out_rallies: dict[str, list[LnvRallyAction]] = {}
            set1 = parse_play_by_play_html(pbp_html, 1)
            if set1:
                out_rallies["1"] = set1
            set_cnt = parse_play_by_play_set_count(pbp_html)
            for s_idx in range(1, set_cnt):
                async with self._get_sem():
                    s_html = await _post_telerik_tab(
                        client,
                        ref.url,
                        pbp_html,
                        "ctl00$Content_Main$RTS_PlayByPlay",
                        "ctl00_Content_Main_RTS_PlayByPlay_ClientState",
                        s_idx,
                    )
                rallies_s = parse_play_by_play_html(s_html, s_idx + 1)
                if rallies_s:
                    out_rallies[str(s_idx + 1)] = rallies_s
            return out_rallies

        res_es, dv_meta, pbp_map = await asyncio.gather(
            _fetch_scoresheet(),
            _fetch_datavolley_meta(),
            _fetch_pbp(),
            return_exceptions=True,
        )

        es_pdf_bytes: bytes | None = None
        if isinstance(res_es, tuple) and len(res_es) == 2:
            report.scoresheet_pdf_url, es_pdf_bytes = res_es
        if isinstance(dv_meta, dict) and dv_meta:
            report.match_code = dv_meta.get("match_code") or report.match_code
            report.set_durations.update(dv_meta.get("set_durations") or {})
            report.partial_scores.update(dv_meta.get("partial_scores") or {})
            report.set_scores.update(dv_meta.get("set_scores") or {})
            if dv_meta.get("total_duration_minutes"):
                report.total_duration_minutes = dv_meta["total_duration_minutes"]
        if isinstance(pbp_map, dict):
            report.rallies_by_set = pbp_map

        return report, es_pdf_bytes
