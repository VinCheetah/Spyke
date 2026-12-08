"""Canonical FFVB public URL builders for external verification across Spyke pages."""

from __future__ import annotations

import html as html_lib
from typing import Any
from urllib.parse import urlencode

from spyke.config import settings


def _clean_external_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = html_lib.unescape(url).split("'")[0].split('"')[0].strip().rstrip(";")
    return cleaned or None


def _base() -> str:
    return settings.ffvb_base_url.rstrip("/")


def ffvb_fdme_url(season_code: str | None, organizer_code: str | None, match_code: str | None) -> str | None:
    """Build the official FFVB FDME PDF sheet URL for a match."""
    if not season_code or not organizer_code or not match_code:
        return None
    q = urlencode({"saison": season_code, "codent": organizer_code, "codmatch": match_code})
    return f"{_base()}/resu/ffvolley_fdme.php?{q}"


def ffvb_pool_url(
    season_code: str | None,
    organizer_code: str | None,
    pool_code: str | None,
    *,
    division_code: str | None = None,
    tour: str | None = None,
) -> str | None:
    """Build the official FFVB pool calendar & standings page URL."""
    if not season_code or not organizer_code:
        return None
    params: dict[str, str] = {"saison": season_code, "codent": organizer_code}
    if division_code:
        params["division"] = division_code
        if tour:
            params["tour"] = tour
    elif pool_code:
        params["poule"] = pool_code
    else:
        return None
    return f"{_base()}/resu/vbspo_calendrier.php?{urlencode(params)}"


def ffvb_pool_export_url(
    season_code: str | None,
    organizer_code: str | None,
    pool_code: str | None = None,
) -> str | None:
    """Build the official FFVB structured calendar export URL."""
    if not season_code or not organizer_code:
        return None
    params: dict[str, str] = {"saison": season_code, "codent": organizer_code, "calend": "COMPLET"}
    if pool_code:
        params["poule"] = pool_code
    return f"{_base()}/resu/vbspo_calendrier_export.php?{urlencode(params)}"


def ffvb_competition_url(organizer_code: str | None, season_code: str | None = None) -> str | None:
    """Build the official FFVB competition index page for an organizer entity."""
    if not organizer_code:
        return None
    params: dict[str, str] = {"codent": organizer_code}
    if season_code:
        params["saison"] = season_code
    return f"{_base()}/resu/vbspo_home.php?{urlencode(params)}"


def ffvb_club_results_url(club_code: str | None) -> str | None:
    """Build the official FFVB club programme & results page URL."""
    if not club_code:
        return None
    return f"{_base()}/resu/planning_club.php?{urlencode({'cnclub': club_code})}"


def ffvb_club_standings_url(club_code: str | None) -> str | None:
    """Build the official FFVB club teams standings page URL."""
    if not club_code:
        return None
    return f"{_base()}/resu/planning_club_class.php?{urlencode({'cnclub': club_code})}"


def ffvb_portal_url() -> str:
    """Return the main FFVB results portal URL."""
    return f"{_base()}/resu/planning_volley.php"


def ffvb_directory_url() -> str:
    """Return the main FFVB clubs & entities directory URL."""
    return f"{_base()}/adressier/recherche.php"


def build_ffvb_links_list(items: list[tuple[str, str | None, str]]) -> list[dict[str, str]]:
    """Filter non-empty ``(kind, url, label)`` tuples into serializable FFVB link objects."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for kind, url, label in items:
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"kind": kind, "url": url, "label": label})
    return out


def match_ffvb_links(
    *,
    season_code: str | None,
    organizer_code: str | None,
    match_code: str | None,
    has_fdme: bool = True,
    pool_code: str | None = None,
    division_code: str | None = None,
    tour: str | None = None,
    home_club_code: str | None = None,
    home_club_name: str | None = None,
    away_club_code: str | None = None,
    away_club_name: str | None = None,
    dataproject_url: str | None = None,
    scoresheet_pdf_url: str | None = None,
    datavolley_pdf_url: str | None = None,
) -> dict[str, Any]:
    """Return structured FFVB & LNV DataProject verification URLs for a match and its context."""
    dataproject_url = _clean_external_url(dataproject_url)
    scoresheet_pdf_url = _clean_external_url(scoresheet_pdf_url)
    datavolley_pdf_url = _clean_external_url(datavolley_pdf_url)
    is_lnv = (organizer_code or "").strip().upper() == "AALNV"
    fdme_url = scoresheet_pdf_url if (is_lnv and scoresheet_pdf_url) else (
        ffvb_fdme_url(season_code, organizer_code, match_code) if (has_fdme and not is_lnv) else None
    )
    pool_url = ffvb_pool_url(season_code, organizer_code, pool_code, division_code=division_code, tour=tour)
    comp_url = ffvb_competition_url(organizer_code, season_code)
    home_url = ffvb_club_results_url(home_club_code)
    away_url = ffvb_club_results_url(away_club_code)

    primary_items: list[tuple[str, str | None, str]] = []
    if is_lnv and (scoresheet_pdf_url or dataproject_url or datavolley_pdf_url):
        if scoresheet_pdf_url:
            primary_items.append(("fdme", scoresheet_pdf_url, "eScoresheet LNV (PDF)"))
        if dataproject_url:
            primary_items.append(("match", dataproject_url, "LNV DataProject (Match & Stats)"))
        if datavolley_pdf_url:
            primary_items.append(("datavolley", datavolley_pdf_url, "Rapport DataVolley (PDF)"))
    elif fdme_url:
        primary_items.append(("fdme", fdme_url, "Feuille de match FFVB (PDF)"))
    else:
        primary_items.append(("pool", pool_url, f"Poule {pool_code or ''} FFVB".strip()))

    links = build_ffvb_links_list(primary_items)
    return {
        "fdme_url": fdme_url,
        "dataproject_url": dataproject_url,
        "scoresheet_pdf_url": scoresheet_pdf_url,
        "datavolley_pdf_url": datavolley_pdf_url,
        "pool_url": pool_url,
        "competition_url": comp_url,
        "home_club_url": home_url,
        "away_club_url": away_url,
        "items": links,
    }
