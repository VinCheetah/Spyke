"""French Base Adresse Nationale (BAN) and Nominatim geocoding adapters."""

from __future__ import annotations

import csv
import io
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, cast

import httpx

from spyke.application.cleaning.locations import department_from_postal_code, normalize_city_key
from spyke.domain.enums import GeocodingPrecision

logger = logging.getLogger(__name__)

_BAN_BASE_URL = "https://api-adresse.data.gouv.fr"
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

_BAN_TYPE_TO_PRECISION: dict[str, GeocodingPrecision] = {
    "housenumber": GeocodingPrecision.HOUSENUMBER,
    "street": GeocodingPrecision.STREET,
    "locality": GeocodingPrecision.LOCALITY,
    "municipality": GeocodingPrecision.MUNICIPALITY,
}


@dataclass(frozen=True, slots=True)
class GeocodingQuery:
    """Single geocoding request item with optional postal/department context for validation."""

    key: str
    query: str
    postcode: str | None = None
    expected_department: str | None = None
    expected_city: str | None = None
    result_type: str | None = None  # Optional BAN type filter ('housenumber', 'street', 'locality', 'municipality')


@dataclass(frozen=True, slots=True)
class GeocodingMatch:
    """Validated geocoding candidate returned by an external provider."""

    latitude: float
    longitude: float
    label: str
    score: float
    precision: GeocodingPrecision
    postal_code: str | None
    city: str | None
    insee_code: str | None
    department: str | None
    geocoder: str


def _is_context_compatible(
    *,
    expected_department: str | None,
    expected_city: str | None,
    returned_postcode: str | None,
    returned_city: str | None,
    score: float,
) -> bool:
    """Reject blatant cross-department mismatches while tolerating CEDEX/commune variations."""
    if expected_department and returned_postcode:
        ret_dept = department_from_postal_code(returned_postcode)
        if ret_dept and ret_dept != expected_department:
            # Allow only if city names clearly match (e.g., border commune or club dept typo) and high score
            if expected_city and returned_city and score >= 0.7:
                return normalize_city_key(expected_city) == normalize_city_key(returned_city)
            return False
    return True


class BanGeocoder:
    """Client for the official French government Base Adresse Nationale API (api-adresse.data.gouv.fr)."""

    def __init__(
        self,
        *,
        base_url: str = _BAN_BASE_URL,
        timeout: float = 15.0,
        min_score: float = 0.42,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.min_score = min_score
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)

    def __enter__(self) -> BanGeocoder:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def search_one(self, item: GeocodingQuery) -> GeocodingMatch | None:
        """Geocode a single query via ``GET /search/``."""
        if not item.query.strip():
            return None
        params: dict[str, str] = {"q": item.query, "limit": "1"}
        if item.postcode:
            params["postcode"] = item.postcode
        if item.result_type:
            params["type"] = item.result_type

        try:
            resp = self._client.get("/search/", params=params, timeout=self.timeout)
            resp.raise_for_status()
            payload = cast(dict[str, Any], resp.json())
        except Exception as exc:
            logger.warning("BAN search failed for %r: %s", item.query, exc)
            return None

        features = cast(list[dict[str, Any]], payload.get("features") or [])
        if not features:
            return None

        feat = features[0]
        props = cast(dict[str, Any], feat.get("properties") or {})
        geometry = cast(dict[str, Any], feat.get("geometry") or {})
        coords = cast(list[Any], geometry.get("coordinates") or [])
        if len(coords) < 2:
            return None

        score = float(props.get("score") or 0.0)
        if score < self.min_score:
            return None

        raw_pc = props.get("postcode")
        raw_city = props.get("city")
        ret_pc = str(raw_pc) if raw_pc else None
        ret_city = str(raw_city) if raw_city else None
        if not _is_context_compatible(
            expected_department=item.expected_department,
            expected_city=item.expected_city,
            returned_postcode=ret_pc,
            returned_city=ret_city,
            score=score,
        ):
            return None

        lon, lat = float(coords[0]), float(coords[1])
        precision = _BAN_TYPE_TO_PRECISION.get(str(props.get("type") or ""), GeocodingPrecision.MUNICIPALITY)
        raw_citycode = props.get("citycode")
        return GeocodingMatch(
            latitude=lat,
            longitude=lon,
            label=str(props.get("label") or ""),
            score=round(score, 4),
            precision=precision,
            postal_code=ret_pc,
            city=ret_city,
            insee_code=str(raw_citycode) if raw_citycode else None,
            department=department_from_postal_code(ret_pc) if ret_pc else None,
            geocoder="ban",
        )

    def search_batch(
        self,
        items: Sequence[GeocodingQuery],
        *,
        chunk_size: int = 150,
        on_batch_progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, GeocodingMatch]:
        """Bulk-geocode queries via ``POST /search/csv/`` (batches of up to 150 rows)."""
        results: dict[str, GeocodingMatch] = {}
        valid_items = [it for it in items if it.query.strip()]
        if not valid_items:
            return results

        total_items = len(valid_items)
        processed_items = 0
        for start in range(0, total_items, chunk_size):
            batch = valid_items[start : start + chunk_size]
            by_id = {it.key: it for it in batch}

            buf = io.StringIO()
            writer = csv.writer(buf)
            use_postcode = any(it.postcode for it in batch)
            header = ["id", "q", "postcode"] if use_postcode else ["id", "q"]
            writer.writerow(header)
            for it in batch:
                if use_postcode:
                    writer.writerow([it.key, it.query, it.postcode or ""])
                else:
                    writer.writerow([it.key, it.query])

            data_form: dict[str, Any] = {"columns": ["q"]}
            if use_postcode:
                data_form["postcode"] = "postcode"

            try:
                resp = self._client.post(
                    "/search/csv/",
                    files={"data": ("addresses.csv", buf.getvalue().encode("utf-8"), "text/csv")},
                    data=data_form,
                    timeout=max(self.timeout, 30.0),
                )
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(1.5)
                    resp = self._client.post(
                        "/search/csv/",
                        files={"data": ("addresses.csv", buf.getvalue().encode("utf-8"), "text/csv")},
                        data=data_form,
                        timeout=max(self.timeout, 30.0),
                    )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status in (429, 500, 502, 503, 504):
                    logger.warning(
                        "BAN batch CSV rate-limited/unavailable (HTTP %d, %d items); skipping fallback",
                        status,
                        len(batch),
                    )
                else:
                    logger.warning(
                        "BAN batch CSV failed (%d items): %s; falling back to single search", len(batch), exc
                    )
                    for it in batch:
                        if match := self.search_one(it):
                            results[it.key] = match
                processed_items += len(batch)
                if on_batch_progress is not None:
                    on_batch_progress(processed_items, total_items)
                continue
            except Exception as exc:
                logger.warning("BAN batch CSV failed (%d items): %s; skipping batch", len(batch), exc)
                processed_items += len(batch)
                if on_batch_progress is not None:
                    on_batch_progress(processed_items, total_items)
                continue

            reader = csv.DictReader(io.StringIO(resp.text))
            for row in reader:
                row_id = row.get("id")
                if not row_id or row_id not in by_id:
                    continue
                if row.get("result_status") != "ok":
                    continue
                try:
                    lat = float(row["latitude"])
                    lon = float(row["longitude"])
                    score = float(row.get("result_score") or 0.0)
                except (KeyError, TypeError, ValueError):
                    continue
                if score < self.min_score:
                    continue

                orig = by_id[row_id]
                ret_pc = row.get("result_postcode") or None
                ret_city = row.get("result_city") or None
                if not _is_context_compatible(
                    expected_department=orig.expected_department,
                    expected_city=orig.expected_city,
                    returned_postcode=ret_pc,
                    returned_city=ret_city,
                    score=score,
                ):
                    continue

                precision = _BAN_TYPE_TO_PRECISION.get(
                    (row.get("result_type") or "").strip(),
                    GeocodingPrecision.MUNICIPALITY,
                )
                results[row_id] = GeocodingMatch(
                    latitude=lat,
                    longitude=lon,
                    label=(row.get("result_label") or "").strip(),
                    score=round(score, 4),
                    precision=precision,
                    postal_code=ret_pc,
                    city=ret_city,
                    insee_code=row.get("result_citycode") or None,
                    department=department_from_postal_code(ret_pc) if ret_pc else None,
                    geocoder="ban",
                )

            processed_items += len(batch)
            if on_batch_progress is not None:
                on_batch_progress(processed_items, total_items)

        return results


class NominatimGeocoder:
    """Respectful OpenStreetMap Nominatim fallback for non-BAN territories (COM / abroad)."""

    def __init__(
        self,
        *,
        user_agent: str = "SpykeVolleyball/0.1 (contact: local-cli)",
        timeout: float = 10.0,
        min_interval_s: float = 1.05,
        client: httpx.Client | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self.min_interval_s = min_interval_s
        self._last_request_ts = 0.0
        self._owns_client = client is None
        self._client = client or httpx.Client(
            headers={"User-Agent": self.user_agent},
            timeout=self.timeout,
        )

    def __enter__(self) -> NominatimGeocoder:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def search_one(self, item: GeocodingQuery) -> GeocodingMatch | None:
        if not item.query.strip():
            return None
        elapsed = time.monotonic() - self._last_request_ts
        if self._last_request_ts > 0 and elapsed < self.min_interval_s:
            time.sleep(self.min_interval_s - elapsed)

        try:
            resp = self._client.get(
                _NOMINATIM_URL,
                params={"q": item.query, "format": "jsonv2", "limit": "1", "addressdetails": "1"},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            rows = cast(list[dict[str, Any]], resp.json())
        except Exception as exc:
            logger.warning("Nominatim search failed for %r: %s", item.query, exc)
            return None
        finally:
            self._last_request_ts = time.monotonic()

        if not rows:
            return None
        hit = rows[0]
        try:
            lat = float(hit["lat"])
            lon = float(hit["lon"])
        except (KeyError, TypeError, ValueError):
            return None

        addr = cast(dict[str, Any], hit.get("address") or {})
        raw_pc = addr.get("postcode")
        raw_city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality")
        pc = str(raw_pc) if raw_pc else None
        city = str(raw_city) if raw_city else None
        cls = str(hit.get("category") or hit.get("class") or "")
        if cls in ("building", "place") and addr.get("house_number"):
            prec = GeocodingPrecision.HOUSENUMBER
        elif cls == "highway":
            prec = GeocodingPrecision.STREET
        else:
            prec = GeocodingPrecision.MUNICIPALITY

        return GeocodingMatch(
            latitude=lat,
            longitude=lon,
            label=str(hit.get("display_name") or ""),
            score=round(float(hit.get("importance") or 0.5), 4),
            precision=prec,
            postal_code=pc,
            city=city,
            insee_code=None,
            department=department_from_postal_code(pc) if pc else None,
            geocoder="nominatim",
        )
