"""Volleybox scraper and local cache for French volleyball club logos and metadata."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from spyke.infrastructure.logos.image_utils import logos_archive_dir

logger = logging.getLogger(__name__)

DEFAULT_VOLLEYBOX_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
}
_PLACEHOLDER_PREFIX = "default_team_"
_SOCIAL_HOSTS = ("volleybox.net", "facebook.com", "instagram.com", "twitter.com", "x.com", "youtube.com", "tiktok.com")


@dataclass(frozen=True, slots=True)
class VolleyboxClubEntry:
    """Single club/team entry scraped from Volleybox France listings."""

    gender: str
    vb_id: str
    name: str
    city: str
    url: str
    logo_url: str

    @property
    def has_real_logo(self) -> bool:
        return bool(self.logo_url) and _PLACEHOLDER_PREFIX not in self.logo_url

    @property
    def url_slug(self) -> str:
        path = urlparse(self.url).path.strip("/")
        # Strip trailing -t1234 team id
        if "-t" in path:
            return path.rsplit("-t", 1)[0]
        return path


@dataclass(frozen=True, slots=True)
class VolleyboxClubDetail:
    """Additional metadata extracted from an individual Volleybox club page."""

    url: str
    website: str | None
    alternative_names: tuple[str, ...]


def _parse_listing_page(html_text: str, gender: str) -> tuple[list[VolleyboxClubEntry], int]:
    soup = BeautifulSoup(html_text, "lxml")
    pages = [int(a.get_text(strip=True)) for a in soup.select('a[href*="page="]') if a.get_text(strip=True).isdigit()]
    max_page = max(pages) if pages else 1

    items: list[VolleyboxClubEntry] = []
    for box in soup.select(".lct-player-info"):
        link = box.select_one("a.lct-player-name")
        img = box.select_one("img.logo")
        sub = box.select_one(".lct-player-sub span")
        if link is None:
            continue
        href = str(link.get("href") or "")
        vb_id = str(link.get("data-id") or "")
        name = link.get_text(strip=True)
        logo_url = str((img.get("data-src") or img.get("src") or "") if img else "")
        sub_txt = sub.get_text(" ", strip=True) if sub else ""
        city = sub_txt.split("•")[0].strip() if "•" in sub_txt else sub_txt
        if name and href:
            items.append(
                VolleyboxClubEntry(
                    gender=gender,
                    vb_id=vb_id,
                    name=name,
                    city=city,
                    url=href,
                    logo_url=logo_url,
                )
            )
    return items, max_page


def _is_social_host(host: str) -> bool:
    clean = host.lower().split(":")[0].strip(".")
    return any(clean == s or clean.endswith(f".{s}") for s in _SOCIAL_HOSTS)


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _parse_detail_page(html_text: str, url: str) -> VolleyboxClubDetail:
    soup = BeautifulSoup(html_text, "lxml")
    website: str | None = None
    for a in soup.select('a[rel="nofollow"], a[target="_blank"]'):
        href = str(a.get("href") or "").strip()
        if not href.startswith(("http://", "https://")):
            continue
        host = urlparse(href).netloc.lower()
        if host and not _is_social_host(host):
            website = href
            break

    alt_names: list[str] = []
    for row in soup.select("tr"):
        th = row.find("th")
        td = row.find("td")
        if th and td and "alternative" in th.get_text(strip=True).lower():
            raw = td.get_text(" | ", strip=True)
            for part in raw.split("|"):
                cleaned = part.strip()
                if cleaned and cleaned not in alt_names:
                    alt_names.append(cleaned)
    return VolleyboxClubDetail(url=url, website=website, alternative_names=tuple(alt_names))


class VolleyboxClient:
    """Client for fetching and locally caching French Volleybox club directories."""

    def __init__(
        self,
        *,
        archive_dir: Path | None = None,
        request_delay: float = 0.75,
        timeout: float = 20.0,
    ) -> None:
        self.cache_dir = logos_archive_dir(archive_dir)
        self.index_cache_path = self.cache_dir / "volleybox_fr.json"
        self.detail_cache_path = self.cache_dir / "volleybox_details.json"
        self.request_delay = request_delay
        self.timeout = timeout

    def load_french_clubs(
        self,
        *,
        refresh: bool = False,
        max_age_seconds: int = 7 * 86400,
    ) -> list[VolleyboxClubEntry]:
        """Return all French club entries from cache or live Volleybox scraping."""
        if not refresh and self.index_cache_path.exists():
            age = time.time() - self.index_cache_path.stat().st_mtime
            if age <= max_age_seconds:
                return self._read_index_cache()

        entries: list[VolleyboxClubEntry] = []
        bases = (
            ("M", "https://volleybox.net/clubs?country=FR"),
            ("F", "https://women.volleybox.net/clubs?country=FR"),
        )
        with httpx.Client(headers=DEFAULT_VOLLEYBOX_HEADERS, follow_redirects=True, timeout=self.timeout) as client:
            for gender, base_url in bases:
                page = 1
                max_page = 1
                while page <= max_page:
                    page_url = base_url if page == 1 else f"{base_url}&page={page}"
                    try:
                        resp = client.get(page_url)
                        if resp.status_code in (403, 429):
                            time.sleep(3.0)
                            resp = client.get(page_url)
                    except httpx.HTTPError as exc:
                        logger.warning("Volleybox %s page %d network error: %s", gender, page, exc)
                        break
                    if resp.status_code != 200:
                        logger.warning("Volleybox %s page %d returned HTTP %d", gender, page, resp.status_code)
                        break
                    parsed, detected_max = _parse_listing_page(resp.text, gender)
                    if page == 1:
                        max_page = detected_max
                    entries.extend(parsed)
                    page += 1
                    if page <= max_page and self.request_delay > 0:
                        time.sleep(self.request_delay)

        if entries:
            _atomic_write_text(
                self.index_cache_path,
                json.dumps([asdict(e) for e in entries], ensure_ascii=False, indent=2),
            )
            return entries
        if self.index_cache_path.exists():
            return self._read_index_cache()
        return []

    def _read_index_cache(self) -> list[VolleyboxClubEntry]:
        raw: list[dict[str, Any]] = json.loads(self.index_cache_path.read_text(encoding="utf-8"))
        return [
            VolleyboxClubEntry(
                gender=str(r.get("gender", "")),
                vb_id=str(r.get("vb_id", "")),
                name=str(r.get("name", "")),
                city=str(r.get("city", "")),
                url=str(r.get("url", "")),
                logo_url=str(r.get("logo_url", "")),
            )
            for r in raw
        ]

    def load_detail_cache(self) -> dict[str, VolleyboxClubDetail]:
        """Load cached Volleybox club details keyed by URL."""
        if not self.detail_cache_path.exists():
            return {}
        raw: dict[str, dict[str, Any]] = json.loads(self.detail_cache_path.read_text(encoding="utf-8"))
        out: dict[str, VolleyboxClubDetail] = {}
        for u, d in raw.items():
            out[u] = VolleyboxClubDetail(
                url=u,
                website=d.get("website"),
                alternative_names=tuple(d.get("alternative_names") or ()),
            )
        return out

    def fetch_club_details(
        self,
        urls: list[str],
        *,
        refresh: bool = False,
    ) -> dict[str, VolleyboxClubDetail]:
        """Fetch (and cache) detail pages for selected Volleybox club URLs."""
        cache = self.load_detail_cache()
        pending = [u for u in dict.fromkeys(urls) if refresh or u not in cache]
        if not pending:
            return cache

        with httpx.Client(headers=DEFAULT_VOLLEYBOX_HEADERS, follow_redirects=True, timeout=self.timeout) as client:
            for idx, target_url in enumerate(pending):
                try:
                    resp = client.get(target_url)
                    if resp.status_code in (403, 429):
                        time.sleep(3.0)
                        resp = client.get(target_url)
                    if resp.status_code == 200:
                        cache[target_url] = _parse_detail_page(resp.text, target_url)
                except httpx.HTTPError as exc:
                    logger.debug("Volleybox detail error for %s: %s", target_url, exc)
                if idx + 1 < len(pending) and self.request_delay > 0:
                    time.sleep(self.request_delay)

        serializable = {
            u: {"url": d.url, "website": d.website, "alternative_names": list(d.alternative_names)}
            for u, d in cache.items()
        }
        self.detail_cache_path.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")
        return cache
