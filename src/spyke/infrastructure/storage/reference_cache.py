"""Persistent auxiliary SQLite cache for geocoding results, club metadata, and logo decisions.

Stored separately from ``spyke.db`` (default: ``data/cache/reference_cache.db``) so that
full database resets and re-ingestions preserve expensive external lookups (BAN/Nominatim
geocoding, website probing) and human-verified club logo decisions.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from spyke.application.cleaning.normalizers import normalize_key
from spyke.config import settings


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _chunks[T](items: Sequence[T], size: int = 400) -> list[Sequence[T]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


@dataclass(frozen=True, slots=True)
class GeocodeCacheEntry:
    """Cached geocoding outcome for an address, venue, or normalized query."""

    cache_key: str
    entity_kind: str  # "address" | "venue" | "query"
    status: str  # "OK" | "NOT_FOUND"
    latitude: float | None = None
    longitude: float | None = None
    label: str | None = None
    geocoder: str | None = None
    score: float | None = None
    precision: str | None = None
    postal_code: str | None = None
    city: str | None = None
    insee_code: str | None = None
    department: str | None = None
    tried_nominatim: bool = False
    updated_at: str = field(default_factory=_now_iso)


@dataclass(frozen=True, slots=True)
class ClubCacheEntry:
    """Cached club profile and logo enrichment / verification state keyed by ``code_ffvb``."""

    code_ffvb: str
    name: str | None = None
    city: str | None = None
    department: str | None = None
    email: str | None = None
    website: str | None = None
    phone: str | None = None
    phones: list[str] = field(default_factory=lambda: list[str]())
    correspondent: str | None = None
    president: str | None = None
    colors: list[str] = field(default_factory=lambda: list[str]())
    logo_path: str | None = None
    logo_url: str | None = None
    logo_source: str | None = None
    logo_status: str | None = None
    logo_confidence: float | None = None
    logo_match_reason: str | None = None
    logo_external_id: str | None = None
    logo_external_name: str | None = None
    logo_width: int | None = None
    logo_height: int | None = None
    logo_mime: str | None = None
    logo_candidates: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    logo_updated_at: str | None = None
    updated_at: str = field(default_factory=_now_iso)


@dataclass(frozen=True, slots=True)
class WebsiteProbeCacheEntry:
    """Cached result of probing a club's official website for logo candidates."""

    website_url: str
    resolved_page_url: str | None = None
    status: str = "OK"  # "OK" | "EMPTY" | "ERROR"
    candidates: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    updated_at: str = field(default_factory=_now_iso)


def address_cache_key(normalized_key: str | None) -> str | None:
    """Return canonical cache key for an address with ``normalized_key``."""
    if not normalized_key or not normalized_key.strip():
        return None
    return f"addr_nk:{normalized_key.strip()}"


def address_raw_cache_key(
    *,
    street: str | None,
    postal_code: str | None,
    city: str | None,
    department: str | None,
) -> str | None:
    """Return fallback canonical cache key from address components."""
    parts = [
        normalize_key(street or ""),
        (postal_code or "").strip(),
        normalize_key(city or ""),
        (department or "").strip().upper(),
    ]
    if not any(parts):
        return None
    return "addr_raw:" + "|".join(parts)


def venue_cache_key(normalized_name: str | None, normalized_city: str | None) -> str | None:
    """Return canonical cache key for a venue."""
    nn = (normalized_name or "").strip()
    nc = (normalized_city or "").strip()
    if not nn or not nc:
        return None
    return f"venue:{nn}|{nc}"


def query_cache_key(
    *,
    kind: str,
    query: str,
    postcode: str | None = None,
    expected_department: str | None = None,
    result_type: str | None = None,
) -> str:
    """Return canonical cache key for a BAN/Nominatim query."""
    return (
        f"q:{kind}|{normalize_key(query)}|{(postcode or '').strip()}|"
        f"{(expected_department or '').strip().upper()}|{(result_type or '').strip().lower()}"
    )


class ReferenceCacheStore:
    """Thread-safe SQLite store persisting geocoding and club/logo state independently of ``spyke.db``."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is None:
            self.db_path: Path | None = None
            self.enabled = False
            return
        resolved = Path(db_path).expanduser().resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = resolved
        self.enabled = True
        self._init_schema()

    @classmethod
    def for_session(
        cls,
        session: Session,
        *,
        cache_store: ReferenceCacheStore | None = None,
        data_dir: Path | None = None,
    ) -> ReferenceCacheStore:
        """Resolve the appropriate auxiliary cache store for ``session``.

        - Uses ``cache_store`` when supplied explicitly.
        - Uses ``data_dir / 'cache' / 'reference_cache.db'`` when ``data_dir`` is supplied.
        - Keeps ``:memory:`` SQLite sessions isolated (disabled) so unit tests stay pure.
        - Keeps temporary file-backed SQLite DBs (e.g. ``tmp_path/test.db``) isolated in a sibling ``cache/`` folder.
        - Uses ``SPYKE_CACHE_DATABASE_URL`` / ``settings.cache_database_url`` for the production DB.
        """
        if cache_store is not None:
            return cache_store
        if data_dir is not None:
            return cls(data_dir / "cache" / "reference_cache.db")

        env_cache_url = os.getenv("SPYKE_CACHE_DATABASE_URL")
        if env_cache_url:
            parsed_env = make_url(env_cache_url)
            if parsed_env.database and parsed_env.database != ":memory:":
                return cls(parsed_env.database)

        try:
            bind = session.get_bind()
        except Exception:
            return cls(None)

        url = getattr(bind, "url", None)
        if url is None:
            return cls(None)

        if url.get_backend_name() == "sqlite":
            db_name = url.database
            if not db_name or db_name == ":memory:":
                return cls(None)
            db_file = Path(db_name).expanduser().resolve()
            main_default = (settings.data_dir / "spyke.db").resolve()
            if db_file != main_default:
                return cls(db_file.parent / "cache" / "reference_cache.db")

        parsed_cfg = make_url(settings.cache_database_url)
        if parsed_cfg.database and parsed_cfg.database != ":memory:":
            return cls(parsed_cfg.database)
        return cls(settings.cache_dir / "reference_cache.db")

    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        return conn

    def _init_schema(self) -> None:
        if not self.enabled:
            return
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS geocode_cache (
                    cache_key TEXT PRIMARY KEY,
                    entity_kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    latitude REAL,
                    longitude REAL,
                    label TEXT,
                    geocoder TEXT,
                    score REAL,
                    precision TEXT,
                    postal_code TEXT,
                    city TEXT,
                    insee_code TEXT,
                    department TEXT,
                    tried_nominatim INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_geocode_cache_status ON geocode_cache(status);
                CREATE INDEX IF NOT EXISTS ix_geocode_cache_kind ON geocode_cache(entity_kind);

                CREATE TABLE IF NOT EXISTS club_cache (
                    code_ffvb TEXT PRIMARY KEY,
                    name TEXT,
                    city TEXT,
                    department TEXT,
                    email TEXT,
                    website TEXT,
                    phone TEXT,
                    phones_json TEXT NOT NULL DEFAULT '[]',
                    correspondent TEXT,
                    president TEXT,
                    colors_json TEXT NOT NULL DEFAULT '[]',
                    logo_path TEXT,
                    logo_url TEXT,
                    logo_source TEXT,
                    logo_status TEXT,
                    logo_confidence REAL,
                    logo_match_reason TEXT,
                    logo_external_id TEXT,
                    logo_external_name TEXT,
                    logo_width INTEGER,
                    logo_height INTEGER,
                    logo_mime TEXT,
                    logo_candidates_json TEXT NOT NULL DEFAULT '[]',
                    logo_updated_at TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_club_cache_logo_status ON club_cache(logo_status);

                CREATE TABLE IF NOT EXISTS website_probe_cache (
                    website_url TEXT PRIMARY KEY,
                    resolved_page_url TEXT,
                    status TEXT NOT NULL,
                    candidates_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                );
                """
            )

    # ── Geocoding cache operations ────────────────────────────────────────────
    def get_geocodes(self, keys: Sequence[str]) -> dict[str, GeocodeCacheEntry]:
        """Fetch cached geocoding entries for ``keys``."""
        if not self.enabled or not keys:
            return {}
        unique_keys = list(dict.fromkeys(k for k in keys if k))
        out: dict[str, GeocodeCacheEntry] = {}
        with self._connect() as conn:
            for ch in _chunks(unique_keys):
                placeholders = ",".join("?" for _ in ch)
                rows = conn.execute(
                    f"SELECT * FROM geocode_cache WHERE cache_key IN ({placeholders})",
                    list(ch),
                ).fetchall()
                for r in rows:
                    out[str(r["cache_key"])] = GeocodeCacheEntry(
                        cache_key=str(r["cache_key"]),
                        entity_kind=str(r["entity_kind"]),
                        status=str(r["status"]),
                        latitude=float(r["latitude"]) if r["latitude"] is not None else None,
                        longitude=float(r["longitude"]) if r["longitude"] is not None else None,
                        label=r["label"],
                        geocoder=r["geocoder"],
                        score=float(r["score"]) if r["score"] is not None else None,
                        precision=r["precision"],
                        postal_code=r["postal_code"],
                        city=r["city"],
                        insee_code=r["insee_code"],
                        department=r["department"],
                        tried_nominatim=bool(r["tried_nominatim"]),
                        updated_at=str(r["updated_at"]),
                    )
        return out

    def upsert_geocodes(self, entries: Sequence[GeocodeCacheEntry]) -> int:
        """Persist or update geocoding cache entries."""
        if not self.enabled or not entries:
            return 0
        rows = [
            (
                e.cache_key,
                e.entity_kind,
                e.status,
                e.latitude,
                e.longitude,
                e.label,
                e.geocoder,
                e.score,
                e.precision,
                e.postal_code,
                e.city,
                e.insee_code,
                e.department,
                1 if e.tried_nominatim else 0,
                e.updated_at or _now_iso(),
            )
            for e in entries
            if e.cache_key
        ]
        if not rows:
            return 0
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO geocode_cache (
                    cache_key, entity_kind, status, latitude, longitude, label, geocoder,
                    score, precision, postal_code, city, insee_code, department, tried_nominatim, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    entity_kind = excluded.entity_kind,
                    status = CASE
                        WHEN excluded.status = 'OK' THEN 'OK'
                        WHEN geocode_cache.status = 'OK' THEN geocode_cache.status
                        ELSE excluded.status
                    END,
                    latitude = COALESCE(excluded.latitude, geocode_cache.latitude),
                    longitude = COALESCE(excluded.longitude, geocode_cache.longitude),
                    label = COALESCE(excluded.label, geocode_cache.label),
                    geocoder = COALESCE(excluded.geocoder, geocode_cache.geocoder),
                    score = COALESCE(excluded.score, geocode_cache.score),
                    precision = COALESCE(excluded.precision, geocode_cache.precision),
                    postal_code = COALESCE(excluded.postal_code, geocode_cache.postal_code),
                    city = COALESCE(excluded.city, geocode_cache.city),
                    insee_code = COALESCE(excluded.insee_code, geocode_cache.insee_code),
                    department = COALESCE(excluded.department, geocode_cache.department),
                    tried_nominatim = MAX(geocode_cache.tried_nominatim, excluded.tried_nominatim),
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    # ── Club & logo cache operations ──────────────────────────────────────────
    def get_clubs(self, codes: Sequence[str] | None = None) -> dict[str, ClubCacheEntry]:
        """Fetch cached club records (all or filtered by ``code_ffvb``)."""
        if not self.enabled:
            return {}
        out: dict[str, ClubCacheEntry] = {}
        with self._connect() as conn:
            if codes is None:
                rows = conn.execute("SELECT * FROM club_cache").fetchall()
                self._hydrate_club_rows(rows, out)
            else:
                clean_codes = list(dict.fromkeys(c for c in codes if c))
                for ch in _chunks(clean_codes):
                    placeholders = ",".join("?" for _ in ch)
                    rows = conn.execute(
                        f"SELECT * FROM club_cache WHERE code_ffvb IN ({placeholders})",
                        list(ch),
                    ).fetchall()
                    self._hydrate_club_rows(rows, out)
        return out

    @staticmethod
    def _hydrate_club_rows(rows: list[sqlite3.Row], out: dict[str, ClubCacheEntry]) -> None:
        for r in rows:
            try:
                phones = list(json.loads(r["phones_json"] or "[]"))
            except Exception:
                phones = []
            try:
                colors = list(json.loads(r["colors_json"] or "[]"))
            except Exception:
                colors = []
            try:
                candidates = list(json.loads(r["logo_candidates_json"] or "[]"))
            except Exception:
                candidates = []
            out[str(r["code_ffvb"])] = ClubCacheEntry(
                code_ffvb=str(r["code_ffvb"]),
                name=r["name"],
                city=r["city"],
                department=r["department"],
                email=r["email"],
                website=r["website"],
                phone=r["phone"],
                phones=phones,
                correspondent=r["correspondent"],
                president=r["president"],
                colors=colors,
                logo_path=r["logo_path"],
                logo_url=r["logo_url"],
                logo_source=r["logo_source"],
                logo_status=r["logo_status"],
                logo_confidence=float(r["logo_confidence"]) if r["logo_confidence"] is not None else None,
                logo_match_reason=r["logo_match_reason"],
                logo_external_id=r["logo_external_id"],
                logo_external_name=r["logo_external_name"],
                logo_width=int(r["logo_width"]) if r["logo_width"] is not None else None,
                logo_height=int(r["logo_height"]) if r["logo_height"] is not None else None,
                logo_mime=r["logo_mime"],
                logo_candidates=candidates,
                logo_updated_at=r["logo_updated_at"],
                updated_at=str(r["updated_at"]),
            )

    def upsert_clubs(self, entries: Sequence[ClubCacheEntry], *, preserve_logo_state: bool = False) -> int:
        """Persist or update club profile & logo states.

        When ``preserve_logo_state=True``, profile fields are updated while existing logo
        status/path/decisions in the auxiliary cache are left untouched.
        """
        if not self.enabled or not entries:
            return 0
        rows = [
            (
                e.code_ffvb,
                e.name,
                e.city,
                e.department,
                e.email,
                e.website,
                e.phone,
                json.dumps(e.phones, ensure_ascii=False),
                e.correspondent,
                e.president,
                json.dumps(e.colors, ensure_ascii=False),
                e.logo_path,
                e.logo_url,
                e.logo_source,
                e.logo_status,
                e.logo_confidence,
                e.logo_match_reason,
                e.logo_external_id,
                e.logo_external_name,
                e.logo_width,
                e.logo_height,
                e.logo_mime,
                json.dumps(e.logo_candidates, ensure_ascii=False),
                e.logo_updated_at,
                e.updated_at or _now_iso(),
            )
            for e in entries
            if e.code_ffvb
        ]
        if not rows:
            return 0

        if preserve_logo_state:
            on_conflict = """
                ON CONFLICT(code_ffvb) DO UPDATE SET
                    name = COALESCE(excluded.name, club_cache.name),
                    city = COALESCE(excluded.city, club_cache.city),
                    department = COALESCE(excluded.department, club_cache.department),
                    email = COALESCE(excluded.email, club_cache.email),
                    website = COALESCE(excluded.website, club_cache.website),
                    phone = COALESCE(excluded.phone, club_cache.phone),
                    phones_json = CASE
                        WHEN excluded.phones_json != '[]' THEN excluded.phones_json ELSE club_cache.phones_json
                    END,
                    correspondent = COALESCE(excluded.correspondent, club_cache.correspondent),
                    president = COALESCE(excluded.president, club_cache.president),
                    colors_json = CASE
                        WHEN excluded.colors_json != '[]' THEN excluded.colors_json ELSE club_cache.colors_json
                    END,
                    updated_at = excluded.updated_at
            """
        else:
            on_conflict = """
                ON CONFLICT(code_ffvb) DO UPDATE SET
                    name = COALESCE(excluded.name, club_cache.name),
                    city = COALESCE(excluded.city, club_cache.city),
                    department = COALESCE(excluded.department, club_cache.department),
                    email = COALESCE(excluded.email, club_cache.email),
                    website = COALESCE(excluded.website, club_cache.website),
                    phone = COALESCE(excluded.phone, club_cache.phone),
                    phones_json = CASE
                        WHEN excluded.phones_json != '[]' THEN excluded.phones_json ELSE club_cache.phones_json
                    END,
                    correspondent = COALESCE(excluded.correspondent, club_cache.correspondent),
                    president = COALESCE(excluded.president, club_cache.president),
                    colors_json = CASE
                        WHEN excluded.colors_json != '[]' THEN excluded.colors_json ELSE club_cache.colors_json
                    END,
                    logo_path = excluded.logo_path,
                    logo_url = excluded.logo_url,
                    logo_source = excluded.logo_source,
                    logo_status = excluded.logo_status,
                    logo_confidence = excluded.logo_confidence,
                    logo_match_reason = excluded.logo_match_reason,
                    logo_external_id = excluded.logo_external_id,
                    logo_external_name = excluded.logo_external_name,
                    logo_width = excluded.logo_width,
                    logo_height = excluded.logo_height,
                    logo_mime = excluded.logo_mime,
                    logo_candidates_json = excluded.logo_candidates_json,
                    logo_updated_at = excluded.logo_updated_at,
                    updated_at = excluded.updated_at
            """

        with self._connect() as conn:
            conn.executemany(
                f"""
                INSERT INTO club_cache (
                    code_ffvb, name, city, department, email, website, phone, phones_json,
                    correspondent, president, colors_json,
                    logo_path, logo_url, logo_source, logo_status, logo_confidence,
                    logo_match_reason, logo_external_id, logo_external_name,
                    logo_width, logo_height, logo_mime, logo_candidates_json, logo_updated_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                {on_conflict}
                """,
                rows,
            )
        return len(rows)

    # ── Website probe cache operations ────────────────────────────────────────
    def get_website_probes(self, urls: Sequence[str]) -> dict[str, WebsiteProbeCacheEntry]:
        """Fetch cached website logo probe results keyed by normalized website URL."""
        if not self.enabled or not urls:
            return {}
        clean = list(dict.fromkeys(u for u in urls if u))
        out: dict[str, WebsiteProbeCacheEntry] = {}
        with self._connect() as conn:
            for ch in _chunks(clean):
                placeholders = ",".join("?" for _ in ch)
                rows = conn.execute(
                    f"SELECT * FROM website_probe_cache WHERE website_url IN ({placeholders})",
                    list(ch),
                ).fetchall()
                for r in rows:
                    try:
                        cands = list(json.loads(r["candidates_json"] or "[]"))
                    except Exception:
                        cands = []
                    out[str(r["website_url"])] = WebsiteProbeCacheEntry(
                        website_url=str(r["website_url"]),
                        resolved_page_url=r["resolved_page_url"],
                        status=str(r["status"]),
                        candidates=cands,
                        updated_at=str(r["updated_at"]),
                    )
        return out

    def upsert_website_probes(self, entries: Sequence[WebsiteProbeCacheEntry]) -> int:
        """Persist or update website logo probe results."""
        if not self.enabled or not entries:
            return 0
        rows = [
            (
                e.website_url,
                e.resolved_page_url,
                e.status,
                json.dumps(e.candidates, ensure_ascii=False),
                e.updated_at or _now_iso(),
            )
            for e in entries
            if e.website_url
        ]
        if not rows:
            return 0
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO website_probe_cache (
                    website_url, resolved_page_url, status, candidates_json, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(website_url) DO UPDATE SET
                    resolved_page_url = excluded.resolved_page_url,
                    status = excluded.status,
                    candidates_json = excluded.candidates_json,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def stats(self) -> dict[str, Any]:
        """Return summary counts for the auxiliary cache store."""
        if not self.enabled or self.db_path is None:
            return {
                "enabled": False,
                "path": None,
                "geocode_ok": 0,
                "geocode_failed": 0,
                "clubs_total": 0,
                "clubs_by_logo_status": {},
                "website_probes": 0,
            }
        with self._connect() as conn:
            geo_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM geocode_cache GROUP BY status"
            ).fetchall()
            geo_by_st = {str(r["status"]): int(r["cnt"]) for r in geo_rows}
            clubs_total = int(conn.execute("SELECT COUNT(*) FROM club_cache").fetchone()[0])
            club_logo_rows = conn.execute(
                "SELECT COALESCE(logo_status, 'NONE') AS st, COUNT(*) AS cnt FROM club_cache GROUP BY logo_status"
            ).fetchall()
            clubs_by_logo = {str(r["st"]): int(r["cnt"]) for r in club_logo_rows}
            probes = int(conn.execute("SELECT COUNT(*) FROM website_probe_cache").fetchone()[0])
        return {
            "enabled": True,
            "path": str(self.db_path),
            "geocode_ok": geo_by_st.get("OK", 0),
            "geocode_failed": geo_by_st.get("NOT_FOUND", 0),
            "clubs_total": clubs_total,
            "clubs_by_logo_status": clubs_by_logo,
            "website_probes": probes,
        }
