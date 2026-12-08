"""Application geocoding orchestration service for Spyke addresses and venues."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from spyke.application.cleaning.locations import department_from_postal_code, is_placeholder_venue_name
from spyke.application.cleaning.normalizers import normalize_city_key, normalize_venue_key
from spyke.domain.enums import GeocodingPrecision
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    DatabaseFacetStateModel,
    EntityModel,
    VenueModel,
)
from spyke.infrastructure.geocoding.ban import (
    BanGeocoder,
    GeocodingMatch,
    GeocodingQuery,
    NominatimGeocoder,
)
from spyke.infrastructure.storage.reference_cache import (
    GeocodeCacheEntry,
    ReferenceCacheStore,
    address_cache_key,
    address_raw_cache_key,
    venue_cache_key,
)

GeocodeTarget = Literal["all", "venues", "clubs", "entities"]
ProgressCallback = Callable[[str, int, int, str], None]


@dataclass(slots=True)
class GeocodingReport:
    """Summary of one geocoding pass over addresses and venues."""

    target: GeocodeTarget
    addresses_attempted: int = 0
    addresses_geocoded: int = 0
    addresses_failed: int = 0
    addresses_restored_from_cache: int = 0
    addresses_skipped_cached_fail: int = 0
    venues_synced_from_address: int = 0
    venues_restored_from_cache: int = 0
    venues_geocoded_directly: int = 0
    duration_s: float = 0.0
    by_precision: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    by_geocoder: dict[str, int] = field(default_factory=lambda: dict[str, int]())


def _valid_geo_postcode(addr: AddressModel) -> str | None:
    if not addr.postal_code or len(addr.postal_code) != 5 or not addr.postal_code.isdigit():
        return None
    if addr.cedex:
        return None
    return addr.postal_code


def _address_lookup_keys(addr: AddressModel) -> list[str]:
    keys: list[str] = []
    if nk := address_cache_key(addr.normalized_key):
        keys.append(nk)
    if rk := address_raw_cache_key(
        street=addr.street,
        postal_code=addr.postal_code,
        city=addr.city,
        department=addr.department,
    ):
        keys.append(rk)
    return keys


def _venue_lookup_key(v: VenueModel) -> str | None:
    nn = v.normalized_name or normalize_venue_key(v.name)
    nc = v.normalized_city or normalize_city_key(v.city)
    return venue_cache_key(nn, nc)


def _build_street_query(addr: AddressModel, *, include_postcode: bool = True) -> GeocodingQuery | None:
    if not addr.street:
        return None
    postcode = _valid_geo_postcode(addr) if include_postcode else None
    parts = [addr.street]
    if postcode:
        parts.append(postcode)
    if addr.city:
        parts.append(addr.city)
    if len(parts) == 1:
        return None
    return GeocodingQuery(
        key=str(addr.id),
        query=" ".join(parts),
        postcode=postcode,
        expected_department=addr.department or department_from_postal_code(addr.postal_code),
        expected_city=addr.city,
    )


def _build_city_query(addr: AddressModel, *, include_postcode: bool = True) -> GeocodingQuery | None:
    postcode = _valid_geo_postcode(addr) if include_postcode else None
    parts: list[str] = []
    if postcode:
        parts.append(postcode)
    if addr.city:
        parts.append(addr.city)
    if not parts:
        return None
    return GeocodingQuery(
        key=str(addr.id),
        query=" ".join(parts),
        postcode=postcode,
        expected_department=addr.department or department_from_postal_code(addr.postal_code),
        expected_city=addr.city,
        result_type="municipality",
    )


def _apply_match_to_address(addr: AddressModel, match: GeocodingMatch, now: datetime) -> None:
    addr.latitude = match.latitude
    addr.longitude = match.longitude
    addr.geocoded_label = match.label or addr.geocoded_label
    addr.geocoder = match.geocoder
    addr.geocoder_score = match.score
    addr.geocoder_precision = match.precision.value
    addr.geocoded_at = now
    if match.insee_code:
        addr.insee_code = match.insee_code
    if not addr.postal_code and match.postal_code:
        addr.postal_code = match.postal_code
        if not addr.department:
            addr.department = department_from_postal_code(match.postal_code)


def _apply_cache_to_address(addr: AddressModel, entry: GeocodeCacheEntry, now: datetime) -> None:
    addr.latitude = entry.latitude
    addr.longitude = entry.longitude
    addr.geocoded_label = entry.label or addr.geocoded_label
    addr.geocoder = entry.geocoder or "cache"
    addr.geocoder_score = entry.score
    addr.geocoder_precision = entry.precision
    addr.geocoded_at = now
    if entry.insee_code:
        addr.insee_code = entry.insee_code
    if not addr.postal_code and entry.postal_code:
        addr.postal_code = entry.postal_code
        if not addr.department:
            addr.department = department_from_postal_code(entry.postal_code)


class GeocodingService:
    """Multi-tier geocoder enriching ``AddressModel`` and ``VenueModel`` with GPS coordinates."""

    def __init__(
        self,
        session: Session,
        *,
        ban_geocoder: BanGeocoder | None = None,
        nominatim_geocoder: NominatimGeocoder | None = None,
        cache_store: ReferenceCacheStore | None = None,
    ) -> None:
        self.session = session
        self._external_ban = ban_geocoder
        self._external_nominatim = nominatim_geocoder
        self.cache_store = ReferenceCacheStore.for_session(session, cache_store=cache_store)

    def _target_address_subquery(self, target: GeocodeTarget) -> Select[tuple[int | None]] | Select[int | None] | None:
        if target == "all":
            return None
        if target == "venues":
            return select(VenueModel.address_id).where(VenueModel.address_id.is_not(None))
        if target == "clubs":
            return select(ClubModel.address_id).where(ClubModel.address_id.is_not(None))
        return select(EntityModel.address_id).where(EntityModel.address_id.is_not(None))

    def sync_cache_from_db(self) -> int:
        """Backfill auxiliary cache from already-geocoded rows in the main database."""
        if not self.cache_store.enabled:
            return 0
        entries: list[GeocodeCacheEntry] = []
        for a in self.session.scalars(
            select(AddressModel).where(AddressModel.latitude.is_not(None), AddressModel.longitude.is_not(None))
        ).all():
            for key in _address_lookup_keys(a):
                entries.append(
                    GeocodeCacheEntry(
                        cache_key=key,
                        entity_kind="address",
                        status="OK",
                        latitude=a.latitude,
                        longitude=a.longitude,
                        label=a.geocoded_label,
                        geocoder=a.geocoder,
                        score=a.geocoder_score,
                        precision=a.geocoder_precision,
                        postal_code=a.postal_code,
                        city=a.city,
                        insee_code=a.insee_code,
                        department=a.department,
                        tried_nominatim=(a.geocoder == "nominatim"),
                    )
                )
        for v in self.session.scalars(
            select(VenueModel).where(VenueModel.latitude.is_not(None), VenueModel.longitude.is_not(None))
        ).all():
            vkey = _venue_lookup_key(v)
            if vkey:
                entries.append(
                    GeocodeCacheEntry(
                        cache_key=vkey,
                        entity_kind="venue",
                        status="OK",
                        latitude=v.latitude,
                        longitude=v.longitude,
                        precision=v.geocoder_precision,
                        postal_code=v.postal_code,
                        city=v.city,
                    )
                )
        return self.cache_store.upsert_geocodes(entries)

    def geocode(
        self,
        *,
        target: GeocodeTarget = "all",
        force: bool = False,
        retry_failed: bool = False,
        limit: int | None = None,
        use_nominatim_fallback: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> GeocodingReport:
        """Geocode missing (or all with ``force=True``) addresses and venues."""
        t0 = time.perf_counter()
        report = GeocodingReport(target=target)
        precision_counts: Counter[str] = Counter()
        geocoder_counts: Counter[str] = Counter()
        now = datetime.now(UTC)

        def _emit(phase: str, done: int, total: int, detail: str = "") -> None:
            if on_progress is not None:
                on_progress(phase, done, total, detail)

        # Ensure any pre-existing DB coordinates are persisted to the auxiliary store first
        if self.cache_store.enabled:
            self.sync_cache_from_db()

        target_addr_subq = self._target_address_subquery(target)
        addr_stmt = select(AddressModel)
        if not force:
            addr_stmt = addr_stmt.where(AddressModel.latitude.is_(None) | AddressModel.longitude.is_(None))
        if target_addr_subq is not None:
            addr_stmt = addr_stmt.where(AddressModel.id.in_(target_addr_subq))

        addresses = list(self.session.scalars(addr_stmt.order_by(AddressModel.id)).all())
        if limit is not None and limit > 0:
            addresses = addresses[:limit]

        report.addresses_attempted = len(addresses)

        # 1. Restore from auxiliary geocode_cache before calling external APIs
        pending_addresses: list[AddressModel] = []
        if not force and self.cache_store.enabled and addresses:
            all_keys = [k for a in addresses for k in _address_lookup_keys(a)]
            cached = self.cache_store.get_geocodes(all_keys)
            _emit("cache_restore", 0, len(addresses), "consultation du cache auxiliaire")
            for addr in addresses:
                hit_ok: GeocodeCacheEntry | None = None
                hit_fail: GeocodeCacheEntry | None = None
                for k in _address_lookup_keys(addr):
                    entry = cached.get(k)
                    if entry is None:
                        continue
                    if entry.status == "OK" and entry.latitude is not None and entry.longitude is not None:
                        hit_ok = entry
                        break
                    if entry.status == "NOT_FOUND":
                        hit_fail = entry
                if hit_ok is not None:
                    _apply_cache_to_address(addr, hit_ok, now)
                    report.addresses_restored_from_cache += 1
                    if hit_ok.precision:
                        precision_counts[hit_ok.precision] += 1
                    geocoder_counts[f"{hit_ok.geocoder or 'ban'} (cache)"] += 1
                elif (
                    hit_fail is not None
                    and not retry_failed
                    and (not use_nominatim_fallback or hit_fail.tried_nominatim)
                ):
                    addr.geocoded_at = now
                    report.addresses_skipped_cached_fail += 1
                else:
                    pending_addresses.append(addr)
            _emit(
                "cache_restore",
                len(addresses),
                len(addresses),
                f"{report.addresses_restored_from_cache} restaurée(s) · {len(pending_addresses)} à requêter",
            )
        else:
            pending_addresses = list(addresses)

        addr_by_id = {str(a.id): a for a in pending_addresses}
        cache_updates: list[GeocodeCacheEntry] = []

        ban = self._external_ban or BanGeocoder()
        owns_ban = self._external_ban is None
        nominatim = self._external_nominatim
        owns_nominatim = False
        if use_nominatim_fallback and nominatim is None:
            nominatim = NominatimGeocoder()
            owns_nominatim = True

        def _record_addr_ok(addr: AddressModel, match: GeocodingMatch) -> None:
            _apply_match_to_address(addr, match, now)
            precision_counts[match.precision.value] += 1
            geocoder_counts[match.geocoder] += 1
            for k in _address_lookup_keys(addr):
                cache_updates.append(
                    GeocodeCacheEntry(
                        cache_key=k,
                        entity_kind="address",
                        status="OK",
                        latitude=match.latitude,
                        longitude=match.longitude,
                        label=match.label,
                        geocoder=match.geocoder,
                        score=match.score,
                        precision=match.precision.value,
                        postal_code=match.postal_code,
                        city=match.city,
                        insee_code=match.insee_code,
                        department=match.department,
                        tried_nominatim=(match.geocoder == "nominatim"),
                    )
                )

        try:
            # Tier 1: Street-level bulk BAN CSV (with postcode filter)
            street_queries = [q for a in pending_addresses if (q := _build_street_query(a)) is not None]
            if street_queries:
                _emit("ban_street", 0, len(street_queries), "BAN rues (CP strict)")
                street_hits = ban.search_batch(
                    street_queries,
                    on_batch_progress=lambda done, tot: _emit("ban_street", done, tot, f"{done}/{tot}"),
                )
                for key, match in street_hits.items():
                    _record_addr_ok(addr_by_id[key], match)
            else:
                street_hits = {}

            # Tier 1b: Street + city WITHOUT strict postcode filter (handles CEDEX codes & 1-digit CP typos)
            rem_after_t1 = [a for a in pending_addresses if str(a.id) not in street_hits]
            relaxed_street_queries = [
                q
                for a in rem_after_t1
                if a.city and a.postal_code and (q := _build_street_query(a, include_postcode=False)) is not None
            ]
            if relaxed_street_queries:
                _emit("ban_street_relaxed", 0, len(relaxed_street_queries), "BAN rues (CP souple)")
                relaxed_street_hits = ban.search_batch(
                    relaxed_street_queries,
                    on_batch_progress=lambda done, tot: _emit("ban_street_relaxed", done, tot, f"{done}/{tot}"),
                )
                for key, match in relaxed_street_hits.items():
                    _record_addr_ok(addr_by_id[key], match)
            else:
                relaxed_street_hits = {}

            # Tier 2: Municipality fallback for remaining addresses (with postcode)
            rem_after_t1b = [a for a in rem_after_t1 if str(a.id) not in relaxed_street_hits]
            city_queries = [q for a in rem_after_t1b if (q := _build_city_query(a)) is not None]
            if city_queries:
                _emit("ban_city", 0, len(city_queries), "BAN communes (CP strict)")
                city_hits = ban.search_batch(
                    city_queries,
                    on_batch_progress=lambda done, tot: _emit("ban_city", done, tot, f"{done}/{tot}"),
                )
                for key, match in city_hits.items():
                    _record_addr_ok(addr_by_id[key], match)
            else:
                city_hits = {}

            # Tier 2b: Municipality fallback WITHOUT strict postcode filter (for CEDEX/typo PO boxes)
            rem_after_t2 = [a for a in rem_after_t1b if str(a.id) not in city_hits]
            relaxed_city_queries = [
                q for a in rem_after_t2 if a.city and (q := _build_city_query(a, include_postcode=False)) is not None
            ]
            if relaxed_city_queries:
                _emit("ban_city_relaxed", 0, len(relaxed_city_queries), "BAN communes (CP souple)")
                relaxed_city_hits = ban.search_batch(
                    relaxed_city_queries,
                    on_batch_progress=lambda done, tot: _emit("ban_city_relaxed", done, tot, f"{done}/{tot}"),
                )
                for key, match in relaxed_city_hits.items():
                    _record_addr_ok(addr_by_id[key], match)
            else:
                relaxed_city_hits = {}

            # Tier 3: Optional Nominatim fallback for non-BAN territories
            still_missing = [a for a in rem_after_t2 if str(a.id) not in relaxed_city_hits]
            if nominatim is not None and still_missing:
                _emit("nominatim", 0, len(still_missing), "Fallback Nominatim (~1 req/s)")
                for idx, addr in enumerate(still_missing, start=1):
                    q = _build_street_query(addr) or _build_city_query(addr)
                    if q is not None:
                        match = nominatim.search_one(q)
                        if match is not None:
                            _record_addr_ok(addr, match)
                    _emit("nominatim", idx, len(still_missing), addr.city or "")

            # Record failed addresses in cache & DB timestamp so pending count stays accurate
            for addr in pending_addresses:
                if addr.latitude is None or addr.longitude is None:
                    addr.geocoded_at = now
                    for k in _address_lookup_keys(addr):
                        cache_updates.append(
                            GeocodeCacheEntry(
                                cache_key=k,
                                entity_kind="address",
                                status="NOT_FOUND",
                                postal_code=addr.postal_code,
                                city=addr.city,
                                department=addr.department,
                                tried_nominatim=(nominatim is not None),
                            )
                        )

            report.addresses_geocoded = sum(1 for a in addresses if a.latitude is not None and a.longitude is not None)
            report.addresses_failed = report.addresses_attempted - report.addresses_geocoded

            # Flush newly geocoded AddressModel coordinates before syncing to VenueModel (autoflush=False)
            self.session.flush()

            # Propagate & directly geocode venues when target includes venues
            if target in ("all", "venues"):
                self._sync_and_geocode_venues(
                    ban=ban,
                    nominatim=nominatim,
                    force=force,
                    retry_failed=retry_failed,
                    limit=limit,
                    report=report,
                    precision_counts=precision_counts,
                    geocoder_counts=geocoder_counts,
                    cache_updates=cache_updates,
                    on_progress=on_progress,
                )

            if self.cache_store.enabled and cache_updates:
                self.cache_store.upsert_geocodes(cache_updates)

            report.duration_s = round(time.perf_counter() - t0, 3)
            report.by_precision = dict(precision_counts)
            report.by_geocoder = dict(geocoder_counts)
            self._update_geocoding_facet_state(report)
            self.session.commit()
        finally:
            if owns_ban:
                ban.close()
            if owns_nominatim and nominatim is not None:
                nominatim.close()

        return report

    def _sync_and_geocode_venues(
        self,
        *,
        ban: BanGeocoder,
        nominatim: NominatimGeocoder | None,
        force: bool,
        retry_failed: bool,
        limit: int | None,
        report: GeocodingReport,
        precision_counts: Counter[str],
        geocoder_counts: Counter[str],
        cache_updates: list[GeocodeCacheEntry],
        on_progress: ProgressCallback | None = None,
    ) -> None:
        all_addr_coords: dict[int, AddressModel] = {
            a.id: a
            for a in self.session.scalars(
                select(AddressModel).where(AddressModel.latitude.is_not(None), AddressModel.longitude.is_not(None))
            ).all()
        }

        venues = list(self.session.scalars(select(VenueModel).order_by(VenueModel.id)).all())
        direct_candidates: list[VenueModel] = []

        for v in venues:
            if v.address_id and (addr := all_addr_coords.get(v.address_id)) is not None:
                if force or v.latitude is None or v.longitude is None:
                    v.latitude = addr.latitude
                    v.longitude = addr.longitude
                    v.geocoder_precision = addr.geocoder_precision
                    if not v.postal_code and addr.postal_code:
                        v.postal_code = addr.postal_code
                    report.venues_synced_from_address += 1
                    if vkey := _venue_lookup_key(v):
                        cache_updates.append(
                            GeocodeCacheEntry(
                                cache_key=vkey,
                                entity_kind="venue",
                                status="OK",
                                latitude=v.latitude,
                                longitude=v.longitude,
                                precision=v.geocoder_precision,
                                postal_code=v.postal_code,
                                city=v.city,
                            )
                        )
                continue

            if (
                (force or v.latitude is None or v.longitude is None)
                and v.city
                and not is_placeholder_venue_name(v.name)
            ):
                direct_candidates.append(v)

        if limit is not None and limit > 0:
            direct_candidates = direct_candidates[:limit]

        if not direct_candidates:
            return

        # Restore venues from auxiliary cache before querying BAN
        pending_venues: list[VenueModel] = []
        if not force and self.cache_store.enabled:
            vkeys = [k for v in direct_candidates if (k := _venue_lookup_key(v)) is not None]
            cached_v = self.cache_store.get_geocodes(vkeys)
            for v in direct_candidates:
                vkey = _venue_lookup_key(v)
                entry = cached_v.get(vkey) if vkey else None
                if (
                    entry is not None
                    and entry.status == "OK"
                    and entry.latitude is not None
                    and entry.longitude is not None
                ):
                    v.latitude = entry.latitude
                    v.longitude = entry.longitude
                    v.geocoder_precision = entry.precision
                    if not v.postal_code and entry.postal_code:
                        v.postal_code = entry.postal_code
                    report.venues_restored_from_cache += 1
                    if entry.precision:
                        precision_counts[entry.precision] += 1
                    geocoder_counts[f"{entry.geocoder or 'ban'} (cache)"] += 1
                elif (
                    entry is not None
                    and entry.status == "NOT_FOUND"
                    and not retry_failed
                    and (nominatim is None or entry.tried_nominatim)
                ):
                    continue
                else:
                    pending_venues.append(v)
        else:
            pending_venues = direct_candidates

        if not pending_venues:
            return

        venue_by_id = {f"v:{v.id}": v for v in pending_venues}

        def _record_venue_ok(v: VenueModel, match: GeocodingMatch) -> None:
            v.latitude = match.latitude
            v.longitude = match.longitude
            v.geocoder_precision = match.precision.value
            if not v.postal_code and match.postal_code:
                v.postal_code = match.postal_code
            report.venues_geocoded_directly += 1
            precision_counts[match.precision.value] += 1
            geocoder_counts[match.geocoder] += 1
            if vkey := _venue_lookup_key(v):
                cache_updates.append(
                    GeocodeCacheEntry(
                        cache_key=vkey,
                        entity_kind="venue",
                        status="OK",
                        latitude=match.latitude,
                        longitude=match.longitude,
                        label=match.label,
                        geocoder=match.geocoder,
                        score=match.score,
                        precision=match.precision.value,
                        postal_code=v.postal_code or match.postal_code,
                        city=v.city,
                        insee_code=match.insee_code,
                        department=match.department,
                        tried_nominatim=(match.geocoder == "nominatim"),
                    )
                )

        # First try 'venue.name + city' (BAN often indexes sports complexes/localities)
        name_queries: list[GeocodingQuery] = []
        for v in pending_venues:
            pc = v.postal_code if (v.postal_code and len(v.postal_code) == 5 and v.postal_code.isdigit()) else None
            dept = department_from_postal_code(pc)
            q_parts = [v.name]
            if pc:
                q_parts.append(pc)
            if v.city:
                q_parts.append(v.city)
            name_queries.append(
                GeocodingQuery(
                    key=f"v:{v.id}",
                    query=" ".join(q_parts),
                    postcode=pc,
                    expected_department=dept,
                    expected_city=v.city,
                )
            )

        if on_progress is not None and name_queries:
            on_progress("ban_venues", 0, len(name_queries), "BAN salles")
        name_hits = ban.search_batch(
            name_queries,
            on_batch_progress=(
                (lambda done, tot: on_progress("ban_venues", done, tot, f"{done}/{tot}"))
                if on_progress is not None
                else None
            ),
        )
        for key, match in name_hits.items():
            # Accept venue-name matches only when score is solid (>= 0.55) so we don't pin an unrelated street
            if match.score >= 0.55 or match.precision == GeocodingPrecision.MUNICIPALITY:
                _record_venue_ok(venue_by_id[key], match)

        # Fallback to municipality centroid for remaining direct venues
        rem_venues = [v for v in pending_venues if v.latitude is None or v.longitude is None]
        if rem_venues:
            muni_queries: list[GeocodingQuery] = []
            for v in rem_venues:
                pc = v.postal_code if (v.postal_code and len(v.postal_code) == 5 and v.postal_code.isdigit()) else None
                parts = [p for p in (pc, v.city) if p]
                if parts:
                    muni_queries.append(
                        GeocodingQuery(
                            key=f"v:{v.id}",
                            query=" ".join(parts),
                            postcode=pc,
                            expected_department=department_from_postal_code(pc),
                            expected_city=v.city,
                            result_type="municipality",
                        )
                    )
            if muni_queries:
                if on_progress is not None:
                    on_progress("ban_venues_city", 0, len(muni_queries), "BAN communes salles")
                muni_hits = ban.search_batch(
                    muni_queries,
                    on_batch_progress=(
                        (lambda done, tot: on_progress("ban_venues_city", done, tot, f"{done}/{tot}"))
                        if on_progress is not None
                        else None
                    ),
                )
                for key, match in muni_hits.items():
                    _record_venue_ok(venue_by_id[key], match)

            if nominatim is not None:
                rem_nom = [v for v in rem_venues if v.latitude is None or v.longitude is None]
                for idx, v in enumerate(rem_nom, start=1):
                    q_parts = [p for p in (v.postal_code, v.city) if p]
                    if q_parts:
                        match = nominatim.search_one(
                            GeocodingQuery(key=f"v:{v.id}", query=" ".join(q_parts), expected_city=v.city)
                        )
                        if match is not None:
                            _record_venue_ok(v, match)
                    if on_progress is not None:
                        on_progress("nominatim_venues", idx, len(rem_nom), v.city or "")

        for v in pending_venues:
            if (v.latitude is None or v.longitude is None) and (vkey := _venue_lookup_key(v)):
                cache_updates.append(
                    GeocodeCacheEntry(
                        cache_key=vkey,
                        entity_kind="venue",
                        status="NOT_FOUND",
                        postal_code=v.postal_code,
                        city=v.city,
                        tried_nominatim=(nominatim is not None),
                    )
                )

    def _update_geocoding_facet_state(self, report: GeocodingReport) -> None:
        total_addr = int(self.session.scalar(select(func.count(AddressModel.id))) or 0)
        geo_addr = int(
            self.session.scalar(
                select(func.count(AddressModel.id)).where(
                    AddressModel.latitude.is_not(None), AddressModel.longitude.is_not(None)
                )
            )
            or 0
        )
        cov = round((geo_addr / total_addr) * 100.0, 2) if total_addr > 0 else 0.0
        now = datetime.now(UTC)
        details: dict[str, Any] = {
            "target": report.target,
            "addresses_attempted": report.addresses_attempted,
            "addresses_geocoded": report.addresses_geocoded,
            "addresses_restored_from_cache": report.addresses_restored_from_cache,
            "venues_synced_from_address": report.venues_synced_from_address,
            "venues_restored_from_cache": report.venues_restored_from_cache,
            "venues_geocoded_directly": report.venues_geocoded_directly,
            "by_precision": dict(report.by_precision),
            "by_geocoder": dict(report.by_geocoder),
        }
        stmt = sqlite_insert(DatabaseFacetStateModel).values(
            facet="geocoding",
            status="READY" if geo_addr >= total_addr else "PARTIAL",
            last_run_at=now,
            duration_s=report.duration_s,
            items_total=total_addr,
            items_covered=geo_addr,
            coverage_pct=cov,
            version="2026.2",
            details=details,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["facet"],
            set_={
                "status": "READY" if geo_addr >= total_addr else "PARTIAL",
                "last_run_at": now,
                "duration_s": report.duration_s,
                "items_total": total_addr,
                "items_covered": geo_addr,
                "coverage_pct": cov,
                "version": "2026.2",
                "details": details,
            },
        )
        self.session.execute(stmt)
