"""High-performance, idempotent bulk ingestion pipeline into Spyke's main database."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from datetime import time as dt_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from spyke.application.cleaning import (
    ParsedAddress,
    choose_canonical_person_name,
    clean_club_code,
    clean_colors,
    clean_email,
    clean_licence,
    clean_person_name,
    clean_phones,
    clean_text,
    clean_website,
    is_placeholder_team_name,
    is_placeholder_venue_name,
    normalize_city_key,
    normalize_key,
    normalize_venue_key,
    parse_french_address,
)
from spyke.application.imports.address_store import address_payload, create_address_model
from spyke.application.resolution.venues import VenueCatalog, VenueResolver
from spyke.application.statistics.engine import StatisticsEngine
from spyke.config import settings
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, MatchStatus, RoleCoach, RoleReferee, Side
from spyke.domain.rules.categorisation import get_echelon_from_code_ffvb
from spyke.domain.rules.competition_info import (
    determine_category,
    determine_competition_info,
    infer_pool_match_format,
)
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    CompetitionModel,
    DataAnomalyModel,
    EntityModel,
    ImportRunModel,
    ImportStepModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchProDataModel,
    MatchRefereeModel,
    MatchSanctionModel,
    MatchSetModel,
    MatchSetSubstitutionModel,
    MatchSetTeamModel,
    MatchSetTimeoutModel,
    MatchStatisticsModel,
    PersonModel,
    PoolModel,
    SeasonModel,
    TeamModel,
    TeamSeasonModel,
    VenueModel,
)
from spyke.infrastructure.ffvb.dto import (
    ClubRecord,
    CompetitionRecord,
    EntityRecord,
    FdmeRecord,
    MatchRecord,
    PoolHeaderRecord,
    TeamRecord,
)
from spyke.infrastructure.logos.image_utils import club_logos_dir
from spyke.infrastructure.storage.reference_cache import (
    ClubCacheEntry,
    ReferenceCacheStore,
    address_cache_key,
    address_raw_cache_key,
    venue_cache_key,
)

logger = logging.getLogger(__name__)

_PARIS_TZ = ZoneInfo("Europe/Paris")
_CHUNK_SIZE = 500
_MAX_BIND_PARAMS = 28000


def _chunks[T](items: Sequence[T], size: int = _CHUNK_SIZE) -> Iterable[Sequence[T]]:
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


def _safe_chunk_size(rows: Sequence[dict[str, Any]], *, max_rows: int = 1000) -> int:
    """Compute a safe bulk-insert batch size staying well under SQLite/PostgreSQL bind-parameter caps."""
    if not rows:
        return max_rows
    num_cols = max(1, len(rows[0]))
    return max(100, min(max_rows, _MAX_BIND_PARAMS // num_cols))


def _bulk_insert(session: Session, model: type[Any], rows: Sequence[dict[str, Any]], *, max_rows: int = 1000) -> None:
    if not rows:
        return
    csize = _safe_chunk_size(rows, max_rows=max_rows)
    stmt = insert(model)
    for chunk in _chunks(rows, csize):
        session.execute(stmt, list(chunk))


def _bulk_update(session: Session, model: type[Any], rows: Sequence[dict[str, Any]], *, max_rows: int = 500) -> None:
    if not rows:
        return
    csize = _safe_chunk_size(rows, max_rows=max_rows)
    stmt = update(model)
    for chunk in _chunks(rows, csize):
        session.execute(stmt, list(chunk))


def _parse_time_hhmm(value: str | None, *, treat_midnight_as_none: bool = False) -> dt_time | None:
    if not value:
        return None
    cleaned = value.strip()
    if ":" not in cleaned:
        return None
    parts = cleaned.split(":", 1)
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    if treat_midnight_as_none and hour == 0 and minute == 0:
        return None
    return dt_time(hour, minute)


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_jersey_int(value: str | None) -> int | None:
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned.isdigit():
        return None
    num = int(cleaned)
    return num if 0 <= num <= 99 else None


def _combine_scheduled_at(d: date | None, t: dt_time | None) -> datetime | None:
    if d is None:
        return None
    effective_t = t or dt_time(0, 0)
    return datetime.combine(d, effective_t, tzinfo=_PARIS_TZ).astimezone(UTC)


@dataclass(slots=True)
class IngestionDataset:
    """In-memory bundle of parsed FFVB records ready for cleaning and persistence."""

    entities: list[EntityRecord] = field(default_factory=lambda: list[EntityRecord]())
    clubs: list[ClubRecord] = field(default_factory=lambda: list[ClubRecord]())
    competitions: list[CompetitionRecord] = field(default_factory=lambda: list[CompetitionRecord]())
    teams: list[TeamRecord] = field(default_factory=lambda: list[TeamRecord]())
    matches: list[MatchRecord] = field(default_factory=lambda: list[MatchRecord]())
    fdmes: dict[tuple[str, str, str], FdmeRecord] = field(
        default_factory=lambda: dict[tuple[str, str, str], FdmeRecord]()
    )
    pool_headers: dict[tuple[str, str, str], PoolHeaderRecord] = field(
        default_factory=lambda: dict[tuple[str, str, str], PoolHeaderRecord]()
    )
    lnv_reports: dict[tuple[str, str], dict[str, Any]] = field(
        default_factory=lambda: dict[tuple[str, str], dict[str, Any]]()
    )


@dataclass(slots=True)
class StageTiming:
    """Timing and volume telemetry for one ingestion stage."""

    name: str
    duration_s: float
    count: int


@dataclass(slots=True)
class IngestionReport:
    """Summary of a completed bulk ingestion run."""

    import_run_id: int
    total_duration_s: float
    stages: list[StageTiming] = field(default_factory=lambda: list[StageTiming]())
    counts: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    changed_match_ids: list[int] = field(default_factory=lambda: list[int]())


class SpykeIngestionService:
    """Cleans and bulk-persists FFVB referentials, calendars, FDMEs, and statistics."""

    def __init__(
        self,
        session: Session,
        *,
        source_system: str = "ffvb",
        cache_store: ReferenceCacheStore | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self.session = session
        self.source_system = source_system
        self.data_dir = data_dir or settings.data_dir
        self.cache_store = ReferenceCacheStore.for_session(session, cache_store=cache_store, data_dir=data_dir)

    def ingest(
        self,
        dataset: IngestionDataset,
        *,
        import_type: str = "full",
        skip_statistics: bool = False,
        force_update: bool = False,
        on_stage: Callable[[str, int, float], None] | None = None,
        on_stage_start: Callable[[str], None] | None = None,
        on_stats_progress: Callable[[str, int, int, str], None] | None = None,
    ) -> IngestionReport:
        """Execute the full 10-stage cleaning and bulk persistence pipeline."""
        total_start = time.perf_counter()
        started_at = datetime.now(UTC)

        run = ImportRunModel(
            source_system=self.source_system,
            import_type=import_type,
            status="RUNNING",
            started_at=started_at,
        )
        self.session.add(run)
        self.session.flush()
        self._active_import_run_id: int | None = run.id
        self._force_update = force_update

        stages: list[StageTiming] = []
        counts: dict[str, int] = {}

        def run_stage(name: str, fn: Callable[[], int]) -> int:
            if on_stage_start is not None:
                on_stage_start(name)
            t0 = time.perf_counter()
            step_start = datetime.now(UTC)
            n = fn()
            dur = time.perf_counter() - t0
            stages.append(StageTiming(name=name, duration_s=dur, count=n))
            counts[name] = n
            self.session.add(
                ImportStepModel(
                    import_run_id=run.id,
                    name=name,
                    status="DONE",
                    started_at=step_start,
                    finished_at=datetime.now(UTC),
                    processed_count=n,
                )
            )
            if on_stage is not None:
                on_stage(name, n, dur)
            return n

        season_by_year: dict[int, int] = {}
        season_by_code: dict[str, int] = {}
        entity_by_code: dict[str, int] = {}
        entity_by_num: dict[str, int] = {}
        entity_echelon_by_code: dict[str, Echelon] = {}
        club_by_code: dict[str, int] = {}
        pool_by_key: dict[tuple[int, int, str], tuple[int, int]] = {}
        team_season_by_key: dict[tuple[int, str], int] = {}
        team_club_by_id: dict[int, int | None] = {}
        person_by_licence: dict[str, int] = {}
        person_by_unlicensed: dict[str, int] = {}
        match_by_key: dict[tuple[int, int, str], int] = {}
        venue_resolver: VenueResolver | None = None

        run_stage("seasons", lambda: self._ingest_seasons(dataset, season_by_year, season_by_code))
        run_stage(
            "entities",
            lambda: self._ingest_entities(dataset, entity_by_code, entity_by_num, entity_echelon_by_code),
        )
        run_stage("clubs", lambda: self._ingest_clubs(dataset, entity_by_num, club_by_code))
        run_stage(
            "competitions_pools",
            lambda: self._ingest_competitions_and_pools(
                dataset,
                season_by_year,
                season_by_code,
                entity_by_code,
                entity_echelon_by_code,
                pool_by_key,
            ),
        )

        def run_venues() -> int:
            nonlocal venue_resolver
            count, venue_resolver = self._ingest_venues(dataset)
            return count

        run_stage("venues", run_venues)
        assert venue_resolver is not None
        active_venue_resolver = venue_resolver
        run_stage(
            "teams",
            lambda: self._ingest_teams(
                dataset,
                season_by_code,
                entity_by_code,
                club_by_code,
                pool_by_key,
                active_venue_resolver,
                team_season_by_key,
                team_club_by_id,
            ),
        )
        run_stage(
            "persons",
            lambda: self._ingest_persons(dataset, person_by_licence, person_by_unlicensed),
        )
        ingested_match_ids: list[int] = []
        newly_inserted_match_ids: set[int] = set()
        run_stage(
            "matches",
            lambda: self._ingest_matches(
                dataset,
                season_by_code,
                entity_by_code,
                pool_by_key,
                active_venue_resolver,
                team_season_by_key,
                team_club_by_id,
                match_by_key,
                ingested_match_ids,
                newly_inserted_match_ids,
            ),
        )

        def _run_match_details_and_formats() -> int:
            cnt = self._ingest_match_details(
                dataset,
                season_by_code,
                entity_by_code,
                team_season_by_key,
                pool_by_key,
                person_by_licence,
                person_by_unlicensed,
                match_by_key,
                ingested_match_ids,
                newly_inserted_match_ids=newly_inserted_match_ids,
            )
            self._refine_pool_match_formats(ingested_match_ids)
            if dataset.lnv_reports:
                pro_changed_ids = self._ingest_pro_data(
                    dataset,
                    season_by_code,
                    entity_by_code,
                    match_by_key,
                )
                counts["pro_data"] = len(pro_changed_ids)
                if pro_changed_ids:
                    existing_ing = set(ingested_match_ids)
                    for mid in pro_changed_ids:
                        if mid not in existing_ing:
                            ingested_match_ids.append(mid)
                            existing_ing.add(mid)
            return cnt

        run_stage("match_details", _run_match_details_and_formats)
        changed_match_ids = list(dict.fromkeys(ingested_match_ids))
        counts["matches_changed"] = len(changed_match_ids)
        if not skip_statistics:
            run_stage(
                "statistics",
                lambda: self._compute_statistics(changed_match_ids, on_progress=on_stats_progress),
            )

        finished_at = datetime.now(UTC)
        run.status = "DONE"
        run.finished_at = finished_at
        run.seen_count = len(dataset.matches) + len(dataset.fdmes)
        run.success_count = len(changed_match_ids)
        total_dur = time.perf_counter() - total_start
        self._update_ingestion_layer_state(
            finished_at,
            total_dur,
            run.id,
            counts,
            data_mutated=bool(changed_match_ids) or force_update,
        )
        self.session.commit()

        return IngestionReport(
            import_run_id=run.id,
            total_duration_s=total_dur,
            stages=stages,
            counts=counts,
            changed_match_ids=changed_match_ids,
        )

    def _update_ingestion_layer_state(
        self,
        finished_at: datetime,
        duration_s: float,
        run_id: int,
        counts: dict[str, int],
        *,
        data_mutated: bool = True,
    ) -> None:
        from spyke.application.database.layers import upsert_layer_state
        from spyke.infrastructure.database.models.models import DatabaseLayerStateModel

        existing = self.session.scalar(
            select(DatabaseLayerStateModel).where(DatabaseLayerStateModel.layer == "ingestion")
        )
        if existing is not None and not data_mutated:
            return

        total_m = int(self.session.scalar(select(func.count(MatchModel.id))) or 0)
        fdme_m = int(self.session.scalar(select(func.count(MatchModel.id)).where(MatchModel.has_fdme.is_(True))) or 0)
        cov = round(fdme_m / total_m * 100.0, 2) if total_m > 0 else None
        upsert_layer_state(
            self.session,
            layer="ingestion",
            status="READY",
            last_run_at=finished_at,
            duration_s=duration_s,
            items_total=total_m,
            items_covered=fdme_m,
            coverage_pct=cov,
            version="2026.2",
            details={"last_run_id": run_id, "stage_counts": dict(counts)},
        )

    # ── Stage 1: Seasons ─────────────────────────────────────────────────────
    def _ingest_seasons(
        self,
        dataset: IngestionDataset,
        season_by_year: dict[int, int],
        season_by_code: dict[str, int],
    ) -> int:
        seasons_needed: dict[int, Season] = {}
        for comp in dataset.competitions:
            seasons_needed[comp.season_start] = Season(comp.season_start)
        for m in dataset.matches:
            seasons_needed[m.season.start_year] = m.season
        for s_code, _ent, _mc in dataset.fdmes:
            s_obj = Season.from_code(s_code)
            seasons_needed[s_obj.start_year] = s_obj

        existing = self.session.scalars(select(SeasonModel)).all()
        for row in existing:
            season_by_year[row.start_year] = row.id
            season_by_code[row.code] = row.id

        to_insert: list[dict[str, Any]] = []
        for year, s_obj in sorted(seasons_needed.items()):
            if year not in season_by_year:
                to_insert.append(
                    {
                        "start_year": year,
                        "code": s_obj.code,
                        "start_date": s_obj.start_date,
                        "end_date": s_obj.end_date,
                    }
                )
        if to_insert:
            self.session.execute(insert(SeasonModel), to_insert)
            self.session.flush()
            for row in self.session.scalars(select(SeasonModel)).all():
                season_by_year[row.start_year] = row.id
                season_by_code[row.code] = row.id

        return len(seasons_needed)

    def _resolve_address_batch[K](self, parsed_by_key: dict[K, ParsedAddress]) -> dict[K, int]:
        """Deduplicate and persist a batch of ``ParsedAddress`` records, returning ``key -> address_id``."""
        if not parsed_by_key:
            return {}
        nkeys = sorted({p.normalized_key for p in parsed_by_key.values() if p.normalized_key})
        existing_by_norm: dict[str, int] = {}
        if len(nkeys) <= 2000:
            for chunk in _chunks(nkeys, 450):
                for row in self.session.execute(
                    select(AddressModel.id, AddressModel.normalized_key).where(AddressModel.normalized_key.in_(chunk))
                ):
                    if row.normalized_key:
                        existing_by_norm[row.normalized_key] = row.id
        else:
            for row in self.session.execute(
                select(AddressModel.id, AddressModel.normalized_key).where(AddressModel.normalized_key.is_not(None))
            ):
                if row.normalized_key:
                    existing_by_norm[row.normalized_key] = row.id

        resolved: dict[K, int] = {}
        keyed_payloads: dict[str, dict[str, Any]] = {}
        unkeyed_created: list[tuple[K, AddressModel]] = []

        for key, parsed in parsed_by_key.items():
            nkey = parsed.normalized_key
            if nkey and nkey in existing_by_norm:
                resolved[key] = existing_by_norm[nkey]
            elif nkey and nkey in keyed_payloads:
                continue
            elif nkey:
                keyed_payloads[nkey] = address_payload(parsed)
            else:
                model = create_address_model(parsed)
                self.session.add(model)
                unkeyed_created.append((key, model))

        if keyed_payloads:
            if self.cache_store.enabled:
                lookup_keys: list[str] = []
                for nkey, payload in keyed_payloads.items():
                    if ck := address_cache_key(nkey):
                        lookup_keys.append(ck)
                    if rk := address_raw_cache_key(
                        street=payload.get("street"),
                        postal_code=payload.get("postal_code"),
                        city=payload.get("city"),
                        department=payload.get("department"),
                    ):
                        lookup_keys.append(rk)
                geo_cached = self.cache_store.get_geocodes(lookup_keys)
                now_utc = datetime.now(UTC)
                for nkey, payload in keyed_payloads.items():
                    hit = None
                    for ck in (
                        address_cache_key(nkey),
                        address_raw_cache_key(
                            street=payload.get("street"),
                            postal_code=payload.get("postal_code"),
                            city=payload.get("city"),
                            department=payload.get("department"),
                        ),
                    ):
                        if (
                            ck
                            and (cand := geo_cached.get(ck)) is not None
                            and cand.status == "OK"
                            and cand.latitude is not None
                        ):
                            hit = cand
                            break
                    payload["latitude"] = hit.latitude if hit else None
                    payload["longitude"] = hit.longitude if hit else None
                    payload["geocoded_label"] = hit.label if hit else None
                    payload["geocoder"] = (hit.geocoder or "cache") if hit else None
                    payload["geocoder_score"] = hit.score if hit else None
                    payload["geocoder_precision"] = hit.precision if hit else None
                    payload["geocoded_at"] = now_utc if hit else None
                    if hit and hit.insee_code:
                        payload["insee_code"] = hit.insee_code
                    else:
                        payload.setdefault("insee_code", None)
                    if hit and not payload.get("postal_code") and hit.postal_code:
                        payload["postal_code"] = hit.postal_code

            payload_list = list(keyed_payloads.values())
            csize = _safe_chunk_size(payload_list, max_rows=800)
            ins_stmt = insert(AddressModel).returning(AddressModel.id, AddressModel.normalized_key)
            for chunk in _chunks(payload_list, csize):
                for row in self.session.execute(ins_stmt, list(chunk)):
                    if row.normalized_key:
                        existing_by_norm[row.normalized_key] = row.id
        if unkeyed_created:
            self.session.flush()
            for key, model in unkeyed_created:
                resolved[key] = model.id

        for key, parsed in parsed_by_key.items():
            nkey = parsed.normalized_key
            if nkey and nkey in existing_by_norm:
                resolved[key] = existing_by_norm[nkey]

        return resolved

    # ── Stage 2: Entities ────────────────────────────────────────────────────
    def _ingest_entities(
        self,
        dataset: IngestionDataset,
        entity_by_code: dict[str, int],
        entity_by_num: dict[str, int],
        entity_echelon_by_code: dict[str, Echelon],
    ) -> int:
        by_code: dict[str, EntityRecord] = {}
        for ent in dataset.entities:
            code = ent.code_ffvb.strip().upper()
            by_code[code] = ent

        # Ensure any organizer code referenced in competitions/matches/fdmes exists
        referenced_codes: set[str] = set()
        for comp in dataset.competitions:
            referenced_codes.add(comp.entity_code.strip().upper())
        for m in dataset.matches:
            referenced_codes.add(m.entity.strip().upper())
        for _s, ent_code, _mc in dataset.fdmes:
            referenced_codes.add(ent_code.strip().upper())

        for code in referenced_codes:
            if code and code not in by_code:
                try:
                    echelon = get_echelon_from_code_ffvb(code)
                except ValueError:
                    echelon = Echelon.NATIONAL
                by_code[code] = EntityRecord(code_ffvb=code, name=code, entity_type=echelon)

        existing = {row.code_ffvb: row for row in self.session.scalars(select(EntityModel)).all()}
        pending_addresses: dict[str, ParsedAddress] = {}
        to_insert: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []

        for code, rec in sorted(by_code.items()):
            cleaned_name = clean_text(rec.name) or code
            cleaned_phones = clean_phones(rec.phone_numbers)
            cleaned_email = clean_email(rec.email)
            cleaned_web = clean_website(rec.website)
            cleaned_pres = clean_person_name(rec.president)
            parsed_addr = parse_french_address(rec.headquarters_address)

            existing_row = existing.get(code)
            if existing_row is not None:
                if existing_row.address_id is None and parsed_addr is not None:
                    pending_addresses[code] = parsed_addr
                to_update.append(
                    {
                        "id": existing_row.id,
                        "num_ffvb": rec.num_ffvb or existing_row.num_ffvb,
                        "name": cleaned_name if cleaned_name != code else existing_row.name,
                        "echelon": rec.entity_type,
                        "email": cleaned_email or existing_row.email,
                        "website": cleaned_web or existing_row.website,
                        "phone": (cleaned_phones[0] if cleaned_phones else None) or existing_row.phone,
                        "phones": cleaned_phones or existing_row.phones,
                        "president": cleaned_pres or existing_row.president,
                        "_addr_code": code if (existing_row.address_id is None and parsed_addr is not None) else None,
                    }
                )
            else:
                if parsed_addr is not None:
                    pending_addresses[code] = parsed_addr
                to_insert.append(
                    {
                        "code_ffvb": code,
                        "num_ffvb": rec.num_ffvb,
                        "name": cleaned_name,
                        "echelon": rec.entity_type,
                        "address_id": None,
                        "email": cleaned_email,
                        "website": cleaned_web,
                        "phone": cleaned_phones[0] if cleaned_phones else None,
                        "phones": cleaned_phones,
                        "president": cleaned_pres,
                    }
                )

        addr_id_by_code = self._resolve_address_batch(pending_addresses)
        for row in to_insert:
            row["address_id"] = addr_id_by_code.get(row["code_ffvb"])
        for row in to_update:
            ac = row.pop("_addr_code", None)
            if ac and ac in addr_id_by_code:
                row["address_id"] = addr_id_by_code[ac]

        if to_insert:
            for chunk in _chunks(to_insert):
                self.session.execute(insert(EntityModel), list(chunk))
        if to_update:
            for chunk in _chunks(to_update):
                self.session.execute(update(EntityModel), list(chunk))
        self.session.flush()

        all_entities = self.session.scalars(select(EntityModel)).all()
        for row in all_entities:
            entity_by_code[row.code_ffvb] = row.id
            entity_echelon_by_code[row.code_ffvb] = row.echelon
            if row.num_ffvb:
                entity_by_num[row.num_ffvb] = row.id

        # Second pass: resolve parent_id via parents_code (on departmental) & children_codes (on regional)
        parent_updates: dict[int, int] = {}
        for code, rec in by_code.items():
            eid = entity_by_code[code]
            if rec.parents_code:
                for p_num in rec.parents_code:
                    pid = entity_by_num.get(p_num)
                    if pid and pid != eid:
                        parent_updates[eid] = pid
                        break
            if rec.children_codes:
                for c_num in rec.children_codes:
                    cid = entity_by_num.get(c_num)
                    if cid and cid != eid:
                        parent_updates[cid] = eid

        if parent_updates:
            upd_rows = [{"id": cid, "parent_id": pid} for cid, pid in parent_updates.items()]
            for chunk in _chunks(upd_rows):
                self.session.execute(update(EntityModel), list(chunk))
            self.session.flush()

        return len(by_code)

    # ── Stage 3: Clubs ───────────────────────────────────────────────────────
    def _ingest_clubs(
        self,
        dataset: IngestionDataset,
        entity_by_num: dict[str, int],
        club_by_code: dict[str, int],
    ) -> int:
        # Collect optional president & colors enrichment from Adressier
        adr_president_by_club: dict[str, str] = {}
        adr_colors_by_club: dict[str, list[str]] = {}
        adr_name_by_club: dict[str, str] = {}
        for tr in dataset.teams:
            cc = clean_club_code(tr.club_code)
            if not cc:
                continue
            if tr.president and cc not in adr_president_by_club and (pres := clean_person_name(tr.president)):
                adr_president_by_club[cc] = pres
            if tr.colors and cc not in adr_colors_by_club and (cols := clean_colors(tr.colors)):
                adr_colors_by_club[cc] = cols
            if tr.name and cc not in adr_name_by_club and (nm := clean_text(tr.name)):
                adr_name_by_club[cc] = nm

        clubs_map: dict[str, ClubRecord] = {}
        for club in dataset.clubs:
            cc = clean_club_code(club.code_ffvb)
            if cc:
                clubs_map[cc] = club

        # Ensure any club_code appearing in Calendar or Adressier exists even if not in archive/clubs
        for tr in dataset.teams:
            cc = clean_club_code(tr.club_code)
            if cc and cc not in clubs_map:
                clubs_map[cc] = ClubRecord(code_ffvb=cc, name=adr_name_by_club.get(cc, f"CLUB {cc}"))
        for m in dataset.matches:
            for raw_cc, raw_name in ((m.a_club_code, m.a_team), (m.b_club_code, m.b_team)):
                cc = clean_club_code(raw_cc)
                if cc and cc not in clubs_map and not is_placeholder_team_name(raw_name):
                    clubs_map[cc] = ClubRecord(code_ffvb=cc, name=clean_text(raw_name) or f"CLUB {cc}")

        existing = {
            row.code_ffvb: row
            for row in self.session.execute(
                select(
                    ClubModel.id,
                    ClubModel.code_ffvb,
                    ClubModel.name,
                    ClubModel.league_id,
                    ClubModel.committee_id,
                    ClubModel.address_id,
                    ClubModel.city,
                    ClubModel.department,
                    ClubModel.email,
                    ClubModel.website,
                    ClubModel.phone,
                    ClubModel.phones,
                    ClubModel.correspondent,
                    ClubModel.president,
                    ClubModel.colors,
                    ClubModel.logo_status,
                )
            )
        }
        cached_clubs = (
            self.cache_store.get_clubs(list(clubs_map.keys())) if self.cache_store.enabled and clubs_map else {}
        )
        pending_addresses: dict[str, ParsedAddress] = {}
        to_insert: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        cache_club_entries: list[ClubCacheEntry] = []

        for cc, rec in sorted(clubs_map.items()):
            cached_c = cached_clubs.get(cc)
            cleaned_name = clean_text(rec.name) or (cached_c.name if cached_c else None) or f"CLUB {cc}"
            cleaned_phones = clean_phones(rec.phone_numbers) or (cached_c.phones if cached_c else [])
            cleaned_email = clean_email(rec.email) or (cached_c.email if cached_c else None)
            cleaned_web = clean_website(rec.website) or (cached_c.website if cached_c else None)
            cleaned_corr = clean_person_name(rec.correspondant) or (cached_c.correspondent if cached_c else None)
            cleaned_pres = adr_president_by_club.get(cc) or (cached_c.president if cached_c else None)
            cleaned_colors = (
                clean_colors(rec.colors) or adr_colors_by_club.get(cc, []) or (cached_c.colors if cached_c else [])
            )
            dept_hint = cc[1:3] if cc.startswith("0") else cc[:2]
            parsed_addr = parse_french_address(rec.headquarters_address, department_hint=dept_hint)

            league_id = entity_by_num.get(rec.league_code) if rec.league_code else None
            committee_id = entity_by_num.get(rec.committee_code) if rec.committee_code else None
            city = (parsed_addr.city if parsed_addr else None) or (cached_c.city if cached_c else None)
            department = (
                (parsed_addr.department if parsed_addr else None)
                or (cached_c.department if cached_c else None)
                or dept_hint
            )

            cache_club_entries.append(
                ClubCacheEntry(
                    code_ffvb=cc,
                    name=cleaned_name,
                    city=city,
                    department=department,
                    email=cleaned_email,
                    website=cleaned_web,
                    phone=cleaned_phones[0] if cleaned_phones else (cached_c.phone if cached_c else None),
                    phones=cleaned_phones,
                    correspondent=cleaned_corr,
                    president=cleaned_pres,
                    colors=cleaned_colors,
                )
            )

            existing_row = existing.get(cc)
            if existing_row is not None:
                club_by_code[cc] = existing_row.id
                need_addr = existing_row.address_id is None and parsed_addr is not None
                if need_addr and parsed_addr is not None:
                    pending_addresses[cc] = parsed_addr
                upd_payload = {
                    "id": existing_row.id,
                    "name": cleaned_name,
                    "league_id": league_id or existing_row.league_id,
                    "committee_id": committee_id or existing_row.committee_id,
                    "city": city or existing_row.city,
                    "department": department or existing_row.department,
                    "email": cleaned_email or existing_row.email,
                    "website": cleaned_web or existing_row.website,
                    "phone": (cleaned_phones[0] if cleaned_phones else None) or existing_row.phone,
                    "phones": cleaned_phones or existing_row.phones,
                    "correspondent": cleaned_corr or existing_row.correspondent,
                    "president": cleaned_pres or existing_row.president,
                    "colors": cleaned_colors or existing_row.colors,
                    "_addr_cc": cc if need_addr else None,
                }
                if (
                    self._force_update
                    or need_addr
                    or existing_row.name != upd_payload["name"]
                    or existing_row.league_id != upd_payload["league_id"]
                    or existing_row.committee_id != upd_payload["committee_id"]
                    or existing_row.city != upd_payload["city"]
                    or existing_row.department != upd_payload["department"]
                    or existing_row.email != upd_payload["email"]
                    or existing_row.website != upd_payload["website"]
                    or existing_row.phone != upd_payload["phone"]
                    or existing_row.phones != upd_payload["phones"]
                    or existing_row.correspondent != upd_payload["correspondent"]
                    or existing_row.president != upd_payload["president"]
                    or existing_row.colors != upd_payload["colors"]
                ):
                    to_update.append(upd_payload)
            else:
                if parsed_addr is not None:
                    pending_addresses[cc] = parsed_addr
                to_insert.append(
                    {
                        "code_ffvb": cc,
                        "name": cleaned_name,
                        "league_id": league_id,
                        "committee_id": committee_id,
                        "address_id": None,
                        "city": city,
                        "department": department,
                        "email": cleaned_email,
                        "website": cleaned_web,
                        "phone": cleaned_phones[0] if cleaned_phones else None,
                        "phones": cleaned_phones,
                        "correspondent": cleaned_corr,
                        "president": cleaned_pres,
                        "colors": cleaned_colors,
                    }
                )

        addr_by_cc = self._resolve_address_batch(pending_addresses)
        for row in to_insert:
            row["address_id"] = addr_by_cc.get(row["code_ffvb"])
        for row in to_update:
            ac = row.pop("_addr_cc", None)
            if ac and ac in addr_by_cc:
                row["address_id"] = addr_by_cc[ac]

        if to_insert:
            csize = _safe_chunk_size(to_insert, max_rows=1000)
            ins_club = insert(ClubModel).returning(ClubModel.id, ClubModel.code_ffvb)
            for chunk in _chunks(to_insert, csize):
                for row in self.session.execute(ins_club, list(chunk)):
                    club_by_code[row.code_ffvb] = row.id
        if to_update:
            _bulk_update(self.session, ClubModel, to_update)
        self.session.flush()

        if len(club_by_code) < len(existing):
            for cc, row in existing.items():
                club_by_code.setdefault(cc, row.id)

        if self.cache_store.enabled:
            if cached_clubs:
                logos_dir = club_logos_dir(self.data_dir)
                logo_restores: list[dict[str, Any]] = []
                for cc, cid in club_by_code.items():
                    ex_row = existing.get(cc)
                    if ex_row is not None and ex_row.logo_status is not None:
                        continue
                    cached_c = cached_clubs.get(cc)
                    if cached_c is None or cached_c.logo_status is None:
                        continue
                    has_file = bool(cached_c.logo_path and (logos_dir / cached_c.logo_path).is_file())
                    if cached_c.logo_status in ("VERIFIED", "IMPROVABLE", "AUTO", "REVIEW") and not has_file:
                        continue
                    logo_dt: datetime | None = None
                    if cached_c.logo_updated_at:
                        try:
                            logo_dt = datetime.fromisoformat(cached_c.logo_updated_at)
                        except ValueError:
                            logo_dt = datetime.now(UTC)
                    logo_restores.append(
                        {
                            "id": cid,
                            "logo_path": cached_c.logo_path if has_file else None,
                            "logo_url": cached_c.logo_url,
                            "logo_source": cached_c.logo_source,
                            "logo_status": cached_c.logo_status,
                            "logo_confidence": cached_c.logo_confidence,
                            "logo_match_reason": cached_c.logo_match_reason,
                            "logo_external_id": cached_c.logo_external_id,
                            "logo_external_name": cached_c.logo_external_name,
                            "logo_width": cached_c.logo_width,
                            "logo_height": cached_c.logo_height,
                            "logo_mime": cached_c.logo_mime,
                            "logo_candidates": list(cached_c.logo_candidates or []),
                            "logo_updated_at": logo_dt,
                        }
                    )
                if logo_restores:
                    _bulk_update(self.session, ClubModel, logo_restores)
                    self.session.flush()
            if cache_club_entries:
                self.cache_store.upsert_clubs(cache_club_entries, preserve_logo_state=True)

        return len(clubs_map)

    # ── Stage 4: Competitions & Pools ────────────────────────────────────────
    def _ingest_competitions_and_pools(
        self,
        dataset: IngestionDataset,
        season_by_year: dict[int, int],
        season_by_code: dict[str, int],
        entity_by_code: dict[str, int],
        entity_echelon_by_code: dict[str, Echelon],
        pool_by_key: dict[tuple[int, int, str], tuple[int, int]],
    ) -> int:
        # Index 3-char blank FDME pool headers & match FDME headers by (season_id, organizer_id, pool_code)
        pool_header_by_key: dict[tuple[int, int, str], PoolHeaderRecord] = {}
        for (s_code, ent_code, p_code), phr in dataset.pool_headers.items():
            sid = season_by_code.get(s_code)
            oid = entity_by_code.get(ent_code.strip().upper())
            if sid and oid and p_code:
                pool_header_by_key[(sid, oid, p_code.strip())] = phr

        fdme_comp_hint: dict[tuple[int, int, str], FdmeRecord] = {}
        for (s_code, ent_code, match_code), frec in dataset.fdmes.items():
            sid = season_by_code.get(s_code)
            oid = entity_by_code.get(ent_code.upper())
            if sid and oid and len(match_code) >= 3:
                fdme_comp_hint.setdefault((sid, oid, match_code[:3]), frec)

        comp_defs: dict[tuple[int, int, str], dict[str, Any]] = {}
        pool_defs: dict[tuple[int, int, str], dict[str, Any]] = {}

        for comp in dataset.competitions:
            sid = season_by_year[comp.season_start]
            ent_code = comp.entity_code.strip().upper()
            oid = entity_by_code[ent_code]
            echelon = entity_echelon_by_code[ent_code]
            comp_name = clean_text(comp.name) or "Unknown"
            comp_norm = normalize_key(comp_name)
            comp_key = (sid, oid, comp_norm)
            comp_defs.setdefault(
                comp_key,
                {
                    "season_id": sid,
                    "organizer_id": oid,
                    "name": comp_name,
                    "normalized_name": comp_norm,
                    "echelon": echelon,
                },
            )

            for pool in comp.pools:
                if not pool.code:
                    continue
                p_code = pool.code.strip()
                pkey = (sid, oid, p_code)
                phr = pool_header_by_key.get(pkey)
                hint = fdme_comp_hint.get(pkey)
                raw_cat = phr.category if phr and phr.category else (hint.category if hint else None)
                raw_gen = phr.gender if phr and phr.gender else (hint.gender if hint else None)
                p_name = clean_text(pool.name) or p_code
                effective_p_name = (
                    clean_text(phr.competition_name)
                    if phr and phr.competition_name and p_name.lower().startswith("tour ")
                    else p_name
                ) or p_name
                cat = determine_category(
                    comp_name, effective_p_name, p_code, raw_category=raw_cat, entity_code=ent_code
                )
                info = determine_competition_info(
                    echelon,
                    cat,
                    effective_p_name,
                    comp_name,
                    p_code,
                    raw_gender=raw_gen,
                    entity_code=ent_code,
                )
                pool_defs[pkey] = {
                    "season_id": sid,
                    "organizer_id": oid,
                    "comp_key": comp_key,
                    "code": p_code,
                    "name": p_name,
                    "division_code": pool.division,
                    "tour": pool.tour,
                    "gender": info.gender,
                    "category": info.category,
                    "echelon": echelon,
                    "division": info.division,
                    "play_format": info.format,
                    "play_variant": info.variant,
                    "sets_to_win": info.sets_to_win,
                    "points_per_set": info.points_per_set,
                    "tiebreak_points": info.tiebreak_points,
                }

        # Fallback pools for match prefixes absent from vbspo_home.php (e.g. MMB in LIRA 2025/2026)
        for m in dataset.matches:
            sid = season_by_code[m.season.code]
            ent_code = m.entity.strip().upper()
            oid = entity_by_code[ent_code]
            p_code = m.code[:3]
            pkey = (sid, oid, p_code)
            if pkey not in pool_defs:
                echelon = entity_echelon_by_code[ent_code]
                phr = pool_header_by_key.get(pkey)
                hint = fdme_comp_hint.get(pkey)
                p_name = (
                    clean_text(phr.competition_name)
                    if phr and phr.competition_name
                    else (clean_text(hint.competition_name) if hint and hint.competition_name else None)
                ) or p_code
                comp_name = p_name
                comp_norm = normalize_key(comp_name)
                comp_key = (sid, oid, comp_norm)
                comp_defs.setdefault(
                    comp_key,
                    {
                        "season_id": sid,
                        "organizer_id": oid,
                        "name": comp_name,
                        "normalized_name": comp_norm,
                        "echelon": echelon,
                    },
                )
                raw_cat = phr.category if phr and phr.category else (hint.category if hint else None)
                raw_gen = phr.gender if phr and phr.gender else (hint.gender if hint else None)
                cat = determine_category(comp_name, p_name, p_code, raw_category=raw_cat, entity_code=ent_code)
                info = determine_competition_info(
                    echelon,
                    cat,
                    p_name,
                    comp_name,
                    p_code,
                    raw_gender=raw_gen,
                    entity_code=ent_code,
                )
                pool_defs[pkey] = {
                    "season_id": sid,
                    "organizer_id": oid,
                    "comp_key": comp_key,
                    "code": p_code,
                    "name": p_name,
                    "division_code": None,
                    "tour": None,
                    "gender": info.gender,
                    "category": info.category,
                    "echelon": echelon,
                    "division": info.division,
                    "play_format": info.format,
                    "play_variant": info.variant,
                    "sets_to_win": info.sets_to_win,
                    "points_per_set": info.points_per_set,
                    "tiebreak_points": info.tiebreak_points,
                }

        # Upsert competitions
        existing_comps = {
            (row.season_id, row.organizer_id, row.normalized_name): row.id
            for row in self.session.scalars(select(CompetitionModel)).all()
        }
        new_comps = [vals for k, vals in comp_defs.items() if k not in existing_comps]
        if new_comps:
            for chunk in _chunks(new_comps):
                self.session.execute(insert(CompetitionModel), list(chunk))
            self.session.flush()
            existing_comps = {
                (row.season_id, row.organizer_id, row.normalized_name): row.id
                for row in self.session.scalars(select(CompetitionModel)).all()
            }

        # Upsert pools
        existing_pools = {
            (row.season_id, row.organizer_id, row.code): row for row in self.session.scalars(select(PoolModel)).all()
        }
        new_pools: list[dict[str, Any]] = []
        upd_pools: list[dict[str, Any]] = []
        for pkey, vals in pool_defs.items():
            comp_id = existing_comps[vals["comp_key"]]
            ex_pool = existing_pools.get(pkey)
            payload = {
                "competition_id": comp_id,
                "season_id": vals["season_id"],
                "organizer_id": vals["organizer_id"],
                "code": vals["code"],
                "name": vals["name"],
                "division_code": vals["division_code"],
                "tour": vals["tour"],
                "gender": vals["gender"],
                "category": vals["category"],
                "echelon": vals["echelon"],
                "division": vals["division"],
                "play_format": vals["play_format"],
                "play_variant": vals["play_variant"],
                "sets_to_win": vals["sets_to_win"],
                "points_per_set": vals["points_per_set"],
                "tiebreak_points": vals["tiebreak_points"],
            }
            if ex_pool is None:
                new_pools.append(payload)
            else:
                upd_pools.append({"id": ex_pool.id, **payload})

        if new_pools:
            for chunk in _chunks(new_pools):
                self.session.execute(insert(PoolModel), list(chunk))
        if upd_pools:
            for chunk in _chunks(upd_pools):
                self.session.execute(update(PoolModel), list(chunk))
        self.session.flush()

        for row in self.session.execute(
            select(PoolModel.id, PoolModel.competition_id, PoolModel.season_id, PoolModel.organizer_id, PoolModel.code)
        ):
            pool_by_key[(row.season_id, row.organizer_id, row.code)] = (row.id, row.competition_id)

        return len(pool_defs)

    # ── Stage 5: Venues ──────────────────────────────────────────────────────
    def _ingest_venues(self, dataset: IngestionDataset) -> tuple[int, VenueResolver]:
        catalog = VenueCatalog()

        # 1. Rich city-qualified venues from Adressier
        for tr in dataset.teams:
            cc = clean_club_code(tr.club_code)
            dept_hint = (cc[1:3] if cc.startswith("0") else cc[:2]) if cc else None
            for v in tr.venues or ():
                catalog.add_observation(
                    v.name,
                    raw_lines=v.address,
                    raw_city=v.city,
                    department_hint=dept_hint,
                    raw_phone=v.phone_number,
                    raw_surface=v.surface,
                    capacity=v.capacity,
                    raw_transport=v.transport,
                    require_city=True,
                )

        # 2. City-qualified venues from FDME (city-less FDME/Calendar venues are resolved contextually in Stage 8)
        for frec in dataset.fdmes.values():
            if frec.venue and frec.city:
                catalog.add_observation(frec.venue, raw_city=frec.city, require_city=True)

        existing = {
            (row.normalized_name, row.normalized_city): row for row in self.session.scalars(select(VenueModel)).all()
        }
        existing_canonical: dict[tuple[str, str], VenueModel] = {}
        for row in existing.values():
            ck = (normalize_venue_key(row.name), normalize_city_key(row.city))
            if ck[0] and ck[1]:
                existing_canonical.setdefault(ck, row)

        pending_addresses: dict[tuple[str, str], ParsedAddress] = {}
        to_insert: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []

        for key, draft in catalog.drafts.items():
            ex = existing.get(key) or existing_canonical.get(key)
            if ex is not None:
                need_addr = ex.address_id is None and draft.parsed_address is not None
                if need_addr and draft.parsed_address is not None:
                    pending_addresses[key] = draft.parsed_address
                # Avoid violating UniqueConstraint if another row already holds `key`
                can_rekey = key not in existing or existing[key].id == ex.id
                to_update.append(
                    {
                        "id": ex.id,
                        "name": draft.name if len(draft.name) > len(ex.name) else ex.name,
                        "normalized_name": draft.norm_name if can_rekey else ex.normalized_name,
                        "city": draft.city or ex.city,
                        "normalized_city": draft.norm_city if can_rekey else ex.normalized_city,
                        "postal_code": draft.postal_code or ex.postal_code,
                        "phone": draft.phone or ex.phone,
                        "surface": draft.surface or ex.surface,
                        "capacity": draft.capacity if draft.capacity is not None else ex.capacity,
                        "transport": draft.transport or ex.transport,
                        "_addr_key": key if need_addr else None,
                    }
                )
            else:
                if draft.parsed_address is not None:
                    pending_addresses[key] = draft.parsed_address
                to_insert.append(
                    {
                        "name": draft.name,
                        "normalized_name": draft.norm_name,
                        "address_id": None,
                        "city": draft.city,
                        "normalized_city": draft.norm_city,
                        "postal_code": draft.postal_code,
                        "phone": draft.phone,
                        "surface": draft.surface,
                        "capacity": draft.capacity,
                        "transport": draft.transport,
                    }
                )

        addr_by_key = self._resolve_address_batch(pending_addresses)
        for row in to_insert:
            row["address_id"] = addr_by_key.get((row["normalized_name"], row["normalized_city"]))
        for row in to_update:
            ak = row.pop("_addr_key", None)
            if ak and ak in addr_by_key:
                row["address_id"] = addr_by_key[ak]

        if to_insert and self.cache_store.enabled:
            vkeys = [
                vk
                for row in to_insert
                if (vk := venue_cache_key(row["normalized_name"], row["normalized_city"])) is not None
            ]
            geo_v = self.cache_store.get_geocodes(vkeys)
            for row in to_insert:
                vk = venue_cache_key(row["normalized_name"], row["normalized_city"])
                hit = geo_v.get(vk) if vk else None
                if hit is not None and hit.status == "OK" and hit.latitude is not None:
                    row["latitude"] = hit.latitude
                    row["longitude"] = hit.longitude
                    row["geocoder_precision"] = hit.precision
                    if not row.get("postal_code") and hit.postal_code:
                        row["postal_code"] = hit.postal_code
                else:
                    row["latitude"] = None
                    row["longitude"] = None
                    row["geocoder_precision"] = None

        if to_insert:
            for chunk in _chunks(to_insert):
                self.session.execute(insert(VenueModel), list(chunk))
        if to_update:
            for chunk in _chunks(to_update):
                self.session.execute(update(VenueModel), list(chunk))
        self.session.flush()

        persisted_rows = self.session.execute(select(VenueModel.id, VenueModel.name, VenueModel.city)).all()
        resolver = VenueResolver(
            ((row.id, row.name, row.city) for row in persisted_rows),
            aliases=catalog.aliases,
        )
        return len(catalog.drafts), resolver

    # ── Stage 6: Teams & TeamSeasons ─────────────────────────────────────────
    def _ingest_teams(
        self,
        dataset: IngestionDataset,
        season_by_code: dict[str, int],
        entity_by_code: dict[str, int],
        club_by_code: dict[str, int],
        pool_by_key: dict[tuple[int, int, str], tuple[int, int]],
        venue_resolver: VenueResolver,
        team_season_by_key: dict[tuple[int, str], int],
        team_club_by_id: dict[int, int | None],
    ) -> int:
        # Group Adressier entries by (entity_code, poule_code, club_code)
        adr_by_epc: dict[tuple[str, str, str], list[TeamRecord]] = defaultdict(list)
        for tr in dataset.teams:
            cc = clean_club_code(tr.club_code)
            if cc:
                club_id = club_by_code.get(cc)
                if club_id is not None and tr.venues:
                    for v in tr.venues:
                        vid = venue_resolver.resolve_with_city(v.name, v.city)
                        venue_resolver.register_team_venue(venue_id=vid, club_id=club_id)
                if tr.entity_code and tr.poule_code:
                    adr_by_epc[(tr.entity_code.strip().upper(), tr.poule_code.strip(), cc)].append(tr)

        team_season_defs: dict[tuple[int, str], dict[str, Any]] = {}

        def register_team(
            sid: int,
            oid: int,
            ent_code: str,
            pool_code: str,
            raw_name: str | None,
            raw_club_code: str | None,
        ) -> None:
            if is_placeholder_team_name(raw_name):
                return
            name = clean_text(raw_name)
            if not name:
                return
            norm_name = normalize_key(name)
            pool_info = pool_by_key.get((sid, oid, pool_code))
            if pool_info is None:
                return
            pool_id, comp_id = pool_info
            cc = clean_club_code(raw_club_code)
            club_id = club_by_code.get(cc) if cc else None
            key = (pool_id, norm_name)
            if key in team_season_defs:
                if team_season_defs[key]["club_id"] is None and club_id is not None:
                    team_season_defs[key]["club_id"] = club_id
                    team_season_defs[key]["club_code"] = cc
                return

            coach_name: str | None = None
            assistant_coach_name: str | None = None
            corr_name: str | None = None
            corr_email: str | None = None
            corr_phone: str | None = None
            home_venue_id: int | None = None
            sec_venue_id: int | None = None

            if cc:
                adr_list = adr_by_epc.get((ent_code, pool_code, cc), [])
                if len(adr_list) == 1:
                    adr = adr_list[0]
                    coach_name = clean_person_name(adr.coach)
                    assistant_coach_name = clean_person_name(adr.assistant_coach)
                if adr_list:
                    first = adr_list[0]
                    corr_name = clean_person_name(first.correspondant)
                    corr_email = clean_email(first.correspondant_email)
                    phones = clean_phones([p for p in (first.correspondant_portable, first.correspondant_phone) if p])
                    corr_phone = phones[0] if phones else None
                    if first.venues:
                        home_venue_id = venue_resolver.resolve_with_city(first.venues[0].name, first.venues[0].city)
                        if len(first.venues) > 1:
                            sec_venue_id = venue_resolver.resolve_with_city(first.venues[1].name, first.venues[1].city)

            team_season_defs[key] = {
                "season_id": sid,
                "competition_id": comp_id,
                "pool_id": pool_id,
                "club_id": club_id,
                "club_code": cc,
                "name": name,
                "normalized_name": norm_name,
                "coach_name": coach_name,
                "assistant_coach_name": assistant_coach_name,
                "correspondent_name": corr_name,
                "correspondent_email": corr_email,
                "correspondent_phone": corr_phone,
                "home_venue_id": home_venue_id,
                "secondary_venue_id": sec_venue_id,
            }

        for m in dataset.matches:
            sid = season_by_code[m.season.code]
            ent_code = m.entity.strip().upper()
            oid = entity_by_code[ent_code]
            p_code = m.code[:3]
            register_team(sid, oid, ent_code, p_code, m.a_team, m.a_club_code)
            register_team(sid, oid, ent_code, p_code, m.b_team, m.b_club_code)

        for (s_code, ent_code, match_code), frec in dataset.fdmes.items():
            sid = season_by_code[s_code]
            ent_up = ent_code.strip().upper()
            oid = entity_by_code[ent_up]
            p_code = match_code[:3]
            for td in frec.team_data:
                register_team(sid, oid, ent_up, p_code, td.team_name, None)

        # Upsert canonical TeamModel for entries with a club_id
        team_keys: dict[tuple[int, str], str] = {}
        for vals in team_season_defs.values():
            cid = vals["club_id"]
            if cid is not None:
                team_keys.setdefault((cid, vals["normalized_name"]), vals["name"])

        existing_teams: dict[tuple[int, str], int] = {}
        club_ids_in_scope = sorted({cid for cid, _ in team_keys})
        if len(club_ids_in_scope) <= 2000:
            for ch in _chunks(club_ids_in_scope, 450):
                for row in self.session.execute(
                    select(TeamModel.id, TeamModel.club_id, TeamModel.normalized_name).where(TeamModel.club_id.in_(ch))
                ):
                    if row.club_id is not None:
                        existing_teams[(row.club_id, row.normalized_name)] = row.id
        else:
            for row in self.session.execute(
                select(TeamModel.id, TeamModel.club_id, TeamModel.normalized_name).where(TeamModel.club_id.is_not(None))
            ).yield_per(10000):
                if row.club_id is not None:
                    existing_teams[(row.club_id, row.normalized_name)] = row.id

        new_teams = [
            {"club_id": cid, "name": name, "normalized_name": norm}
            for (cid, norm), name in team_keys.items()
            if (cid, norm) not in existing_teams
        ]
        if new_teams:
            csize = _safe_chunk_size(new_teams, max_rows=1000)
            ins_team = insert(TeamModel).returning(TeamModel.id, TeamModel.club_id, TeamModel.normalized_name)
            for chunk in _chunks(new_teams, csize):
                for row in self.session.execute(ins_team, list(chunk)):
                    if row.club_id is not None:
                        existing_teams[(row.club_id, row.normalized_name)] = row.id

        # Upsert TeamSeasonModel (scoped & change-detected)
        pool_ids_in_scope = sorted({pid for pid, _ in team_season_defs})
        existing_ts: dict[tuple[int, str], tuple[Any, ...]] = {}
        ts_cols = (
            TeamSeasonModel.id,
            TeamSeasonModel.pool_id,
            TeamSeasonModel.normalized_name,
            TeamSeasonModel.competition_id,
            TeamSeasonModel.club_id,
            TeamSeasonModel.team_id,
            TeamSeasonModel.name,
            TeamSeasonModel.coach_name,
            TeamSeasonModel.assistant_coach_name,
            TeamSeasonModel.correspondent_name,
            TeamSeasonModel.correspondent_email,
            TeamSeasonModel.correspondent_phone,
            TeamSeasonModel.home_venue_id,
            TeamSeasonModel.secondary_venue_id,
        )
        if len(pool_ids_in_scope) <= 2000:
            for ch in _chunks(pool_ids_in_scope, 450):
                for row in self.session.execute(select(*ts_cols).where(TeamSeasonModel.pool_id.in_(ch))):
                    existing_ts[(row.pool_id, row.normalized_name)] = row
        else:
            for row in self.session.execute(select(*ts_cols)).yield_per(10000):
                existing_ts[(row.pool_id, row.normalized_name)] = row

        new_ts: list[dict[str, Any]] = []
        upd_ts: list[dict[str, Any]] = []

        for key, vals in team_season_defs.items():
            cid = vals["club_id"]
            team_id = existing_teams.get((cid, vals["normalized_name"])) if cid is not None else None
            payload = {
                "season_id": vals["season_id"],
                "competition_id": vals["competition_id"],
                "pool_id": vals["pool_id"],
                "club_id": cid,
                "team_id": team_id,
                "name": vals["name"],
                "normalized_name": vals["normalized_name"],
                "coach_name": vals["coach_name"],
                "assistant_coach_name": vals["assistant_coach_name"],
                "correspondent_name": vals["correspondent_name"],
                "correspondent_email": vals["correspondent_email"],
                "correspondent_phone": vals["correspondent_phone"],
                "home_venue_id": vals["home_venue_id"],
                "secondary_venue_id": vals["secondary_venue_id"],
            }
            ex = existing_ts.get(key)
            if ex is None:
                new_ts.append(payload)
            elif self._force_update or (
                ex.competition_id != payload["competition_id"]
                or ex.club_id != payload["club_id"]
                or ex.team_id != payload["team_id"]
                or ex.name != payload["name"]
                or ex.coach_name != payload["coach_name"]
                or ex.assistant_coach_name != payload["assistant_coach_name"]
                or ex.correspondent_name != payload["correspondent_name"]
                or ex.correspondent_email != payload["correspondent_email"]
                or ex.correspondent_phone != payload["correspondent_phone"]
                or ex.home_venue_id != payload["home_venue_id"]
                or ex.secondary_venue_id != payload["secondary_venue_id"]
            ):
                upd_ts.append({"id": ex.id, **payload})

        if new_ts:
            _bulk_insert(self.session, TeamSeasonModel, new_ts, max_rows=1000)
        if upd_ts:
            _bulk_update(self.session, TeamSeasonModel, upd_ts, max_rows=500)
        self.session.flush()

        ts_read_stmt = select(
            TeamSeasonModel.id,
            TeamSeasonModel.pool_id,
            TeamSeasonModel.club_id,
            TeamSeasonModel.normalized_name,
            TeamSeasonModel.home_venue_id,
            TeamSeasonModel.secondary_venue_id,
        )
        if len(pool_ids_in_scope) <= 2000:
            for ch in _chunks(pool_ids_in_scope, 450):
                for row in self.session.execute(ts_read_stmt.where(TeamSeasonModel.pool_id.in_(ch))):
                    team_season_by_key[(row.pool_id, row.normalized_name)] = row.id
                    team_club_by_id[row.id] = row.club_id
                    venue_resolver.register_team_venue(
                        venue_id=row.home_venue_id,
                        team_season_id=row.id,
                        club_id=row.club_id,
                        pool_id=row.pool_id,
                    )
                    venue_resolver.register_team_venue(
                        venue_id=row.secondary_venue_id,
                        team_season_id=row.id,
                        club_id=row.club_id,
                        pool_id=row.pool_id,
                    )
                    venue_resolver.register_pool_club(pool_id=row.pool_id, club_id=row.club_id)
        else:
            for row in self.session.execute(ts_read_stmt).yield_per(10000):
                team_season_by_key[(row.pool_id, row.normalized_name)] = row.id
                team_club_by_id[row.id] = row.club_id
                venue_resolver.register_team_venue(
                    venue_id=row.home_venue_id,
                    team_season_id=row.id,
                    club_id=row.club_id,
                    pool_id=row.pool_id,
                )
                venue_resolver.register_team_venue(
                    venue_id=row.secondary_venue_id,
                    team_season_id=row.id,
                    club_id=row.club_id,
                    pool_id=row.pool_id,
                )
                venue_resolver.register_pool_club(pool_id=row.pool_id, club_id=row.club_id)

        return len(team_season_defs)

    # ── Stage 7: Persons ─────────────────────────────────────────────────────
    def _ingest_persons(
        self,
        dataset: IngestionDataset,
        person_by_licence: dict[str, int],
        person_by_unlicensed: dict[str, int],
    ) -> int:
        names_by_licence: dict[str, list[str]] = defaultdict(list)
        league_by_licence: dict[str, str] = {}
        unlicensed_names: dict[str, str] = {}

        def observe(raw_lic: str | None, raw_name: str | None, league_code: str | None = None) -> None:
            name = clean_person_name(raw_name)
            if not name:
                return
            lic = clean_licence(raw_lic)
            if lic:
                names_by_licence[lic].append(name)
                if league_code and lic not in league_by_licence and (cleaned_lg := clean_text(league_code)):
                    league_by_licence[lic] = cleaned_lg
            else:
                norm = normalize_key(name)
                if norm:
                    unlicensed_names.setdefault(norm, name)

        for m in dataset.matches:
            for ref in (m.referees or []) + (m.marqueurs or []) + (m.line_judges or []):
                observe(ref.licence, ref.name, ref.entity)

        for frec in dataset.fdmes.values():
            for td in frec.team_data:
                for pl in td.players:
                    observe(pl.licence, pl.name)
                for lib in td.liberos:
                    observe(lib.licence, lib.name)
                for ch in td.coaches:
                    observe(ch.licence, ch.name)
            for ref in frec.referees:
                observe(ref.licence, ref.name, ref.entity)

        existing_lic: dict[str, tuple[int, str, str | None]] = {}
        existing_unlic: dict[str, int] = {}

        if len(names_by_licence) <= 3000:
            for chunk in _chunks(list(names_by_licence.keys()), 450):
                for row in self.session.execute(
                    select(
                        PersonModel.id, PersonModel.licence, PersonModel.full_name, PersonModel.default_league_code
                    ).where(PersonModel.licence.in_(chunk))
                ):
                    if row.licence:
                        existing_lic[row.licence] = (row.id, row.full_name, row.default_league_code)
                        person_by_licence[row.licence] = row.id
        else:
            for row in self.session.execute(
                select(
                    PersonModel.id, PersonModel.licence, PersonModel.full_name, PersonModel.default_league_code
                ).where(PersonModel.licence.is_not(None))
            ).yield_per(10000):
                if row.licence:
                    existing_lic[row.licence] = (row.id, row.full_name, row.default_league_code)
                    person_by_licence[row.licence] = row.id

        if len(unlicensed_names) <= 3000:
            for chunk in _chunks(list(unlicensed_names.keys()), 450):
                for row in self.session.execute(
                    select(PersonModel.id, PersonModel.normalized_name).where(
                        PersonModel.licence.is_(None),
                        PersonModel.normalized_name.in_(chunk),
                    )
                ):
                    existing_unlic[row.normalized_name] = row.id
                    person_by_unlicensed[row.normalized_name] = row.id
        else:
            for row in self.session.execute(
                select(PersonModel.id, PersonModel.normalized_name).where(PersonModel.licence.is_(None))
            ).yield_per(10000):
                existing_unlic[row.normalized_name] = row.id
                person_by_unlicensed[row.normalized_name] = row.id

        to_insert: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []

        for lic, candidates in names_by_licence.items():
            canonical = choose_canonical_person_name(candidates)
            if not canonical:
                continue
            norm = normalize_key(canonical)
            lg = league_by_licence.get(lic)
            ex = existing_lic.get(lic)
            if ex is None:
                to_insert.append(
                    {
                        "licence": lic,
                        "full_name": canonical,
                        "normalized_name": norm,
                        "default_league_code": lg,
                    }
                )
            else:
                ex_id, ex_name, ex_lg = ex
                best = choose_canonical_person_name([ex_name, canonical])
                if best != ex_name or (lg and not ex_lg):
                    to_update.append(
                        {
                            "id": ex_id,
                            "full_name": best,
                            "normalized_name": normalize_key(best),
                            "default_league_code": ex_lg or lg,
                        }
                    )

        # Identify unique licensed matches for unlicensed names (e.g. pro AALNV players) BEFORE inserting duplicates.
        # Only match when strictly one licensed FFVB person shares that normalized full name.
        batch_lic_by_norm: dict[str, list[str]] = defaultdict(list)
        for lic, candidates in names_by_licence.items():
            canonical = choose_canonical_person_name(candidates)
            if canonical:
                batch_lic_by_norm[normalize_key(canonical)].append(lic)

        need_lic_lookup = [n for n in unlicensed_names if n not in existing_unlic]
        db_lic_by_norm: dict[str, list[int]] = defaultdict(list)
        if need_lic_lookup:
            for chunk in _chunks(need_lic_lookup, 450):
                for row in self.session.execute(
                    select(PersonModel.id, PersonModel.normalized_name).where(
                        PersonModel.licence.is_not(None),
                        PersonModel.normalized_name.in_(chunk),
                    )
                ):
                    db_lic_by_norm[row.normalized_name].append(row.id)

        deferred_lic_links: dict[str, str] = {}
        for norm, full_name in unlicensed_names.items():
            if norm in existing_unlic:
                continue
            db_ids = db_lic_by_norm.get(norm, [])
            batch_lics = batch_lic_by_norm.get(norm, [])
            if len(db_ids) == 1 and len(batch_lics) <= 1:
                person_by_unlicensed[norm] = db_ids[0]
                continue
            if not db_ids and len(batch_lics) == 1:
                deferred_lic_links[norm] = batch_lics[0]
                continue
            to_insert.append(
                {
                    "licence": None,
                    "full_name": full_name,
                    "normalized_name": norm,
                    "default_league_code": None,
                }
            )

        if to_insert:
            csize = _safe_chunk_size(to_insert, max_rows=1000)
            ins_stmt = insert(PersonModel).returning(PersonModel.id, PersonModel.licence, PersonModel.normalized_name)
            for chunk in _chunks(to_insert, csize):
                for row in self.session.execute(ins_stmt, list(chunk)):
                    if row.licence:
                        person_by_licence[row.licence] = row.id
                    else:
                        person_by_unlicensed[row.normalized_name] = row.id
        for norm, lic in deferred_lic_links.items():
            if lic in person_by_licence:
                person_by_unlicensed[norm] = person_by_licence[lic]
        if to_update:
            _bulk_update(self.session, PersonModel, to_update)
        self.session.flush()

        return len(names_by_licence) + len(unlicensed_names)

    # ── Stage 8: Matches ─────────────────────────────────────────────────────
    def _ingest_matches(
        self,
        dataset: IngestionDataset,
        season_by_code: dict[str, int],
        entity_by_code: dict[str, int],
        pool_by_key: dict[tuple[int, int, str], tuple[int, int]],
        venue_resolver: VenueResolver,
        team_season_by_key: dict[tuple[int, str], int],
        team_club_by_id: dict[int, int | None],
        match_by_key: dict[tuple[int, int, str], int],
        ingested_match_ids: list[int],
        newly_inserted_match_ids: set[int] | None = None,
    ) -> int:
        cal_by_key: dict[tuple[int, int, str], MatchRecord] = {}
        for m in dataset.matches:
            sid = season_by_code[m.season.code]
            oid = entity_by_code[m.entity.strip().upper()]
            cal_by_key[(sid, oid, m.code.strip())] = m

        fdme_by_key: dict[tuple[int, int, str], FdmeRecord] = {}
        for (s_code, ent_code, m_code), frec in dataset.fdmes.items():
            sid = season_by_code[s_code]
            oid = entity_by_code[ent_code.strip().upper()]
            fdme_by_key[(sid, oid, m_code.strip())] = frec

        all_keys = sorted(set(cal_by_key.keys()) | set(fdme_by_key.keys()))
        if not all_keys:
            return 0

        touched_sids = sorted({k[0] for k in all_keys})
        match_fp_cols = (
            MatchModel.id,
            MatchModel.season_id,
            MatchModel.organizer_id,
            MatchModel.code,
            MatchModel.has_fdme,
            MatchModel.status,
            MatchModel.home_sets,
            MatchModel.away_sets,
            MatchModel.home_total_points,
            MatchModel.away_total_points,
            MatchModel.scheduled_date,
            MatchModel.scheduled_time,
            MatchModel.venue_id,
            MatchModel.home_team_id,
            MatchModel.away_team_id,
            MatchModel.winner_team_id,
            MatchModel.competition_id,
            MatchModel.pool_id,
            MatchModel.journee,
            MatchModel.calendar_result,
            MatchModel.duration_minutes,
        )
        existing_matches: dict[tuple[int, int, str], Any] = {}
        if len(all_keys) <= 2000:
            codes_in_scope = sorted({k[2] for k in all_keys})
            for ch in _chunks(codes_in_scope, 450):
                for row in self.session.execute(
                    select(*match_fp_cols).where(
                        MatchModel.season_id.in_(touched_sids),
                        MatchModel.code.in_(ch),
                    )
                ):
                    existing_matches[(row.season_id, row.organizer_id, row.code)] = row
        else:
            for row in self.session.execute(
                select(*match_fp_cols).where(MatchModel.season_id.in_(touched_sids))
            ).yield_per(10000):
                existing_matches[(row.season_id, row.organizer_id, row.code)] = row

        season_bounds = {
            row.id: (row.code, row.start_date, row.end_date)
            for row in self.session.execute(
                select(SeasonModel.id, SeasonModel.code, SeasonModel.start_date, SeasonModel.end_date)
            )
        }
        entity_codes_by_id = {
            row.id: row.code_ffvb for row in self.session.execute(select(EntityModel.id, EntityModel.code_ffvb))
        }

        to_insert: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        to_update_cal_only: list[dict[str, Any]] = []
        pending_fallback_venues: dict[str, dict[str, Any]] = {}
        deferred_fallback_venue_links: list[tuple[dict[str, Any], str]] = []
        preserved_fdme_keys: set[tuple[int, int, str]] = set()
        updated_match_ids: list[int] = []
        ingestion_anomalies: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
        now_utc = datetime.now(UTC)

        for key in all_keys:
            sid, oid, match_code = key
            cal = cal_by_key.get(key)
            frec = fdme_by_key.get(key)
            p_code = match_code[:3]
            pool_info = pool_by_key.get((sid, oid, p_code))
            if pool_info is None:
                continue
            pool_id, comp_id = pool_info

            # Resolve teams
            a_name_raw = (
                cal.a_team if cal else (frec.team_data[0].team_name if frec and len(frec.team_data) == 2 else None)
            )
            b_name_raw = (
                cal.b_team if cal else (frec.team_data[1].team_name if frec and len(frec.team_data) == 2 else None)
            )
            is_exempt = is_placeholder_team_name(a_name_raw) or is_placeholder_team_name(b_name_raw)

            home_team_id = (
                None
                if is_placeholder_team_name(a_name_raw)
                else team_season_by_key.get((pool_id, normalize_key(clean_text(a_name_raw))))
            )
            away_team_id = (
                None
                if is_placeholder_team_name(b_name_raw)
                else team_season_by_key.get((pool_id, normalize_key(clean_text(b_name_raw))))
            )

            # Resolve venue (FDME city+venue -> home/away/pool/unique -> lazy fallback city-less venue)
            raw_venue = (frec.venue if frec and frec.venue else None) or (cal.venue if cal else None)
            raw_city = frec.city if frec and frec.city else None
            venue_id = venue_resolver.resolve_for_match(
                raw_venue,
                raw_city,
                home_team_id=home_team_id,
                away_team_id=away_team_id,
                home_club_id=team_club_by_id.get(home_team_id) if home_team_id is not None else None,
                away_club_id=team_club_by_id.get(away_team_id) if away_team_id is not None else None,
                pool_id=pool_id,
            )
            pending_fallback_key: str | None = None
            if venue_id is None and raw_venue and not is_placeholder_venue_name(raw_venue):
                cleaned_v = clean_text(raw_venue)
                if cleaned_v:
                    nv = normalize_venue_key(cleaned_v)
                    if nv:
                        pending_fallback_venues.setdefault(
                            nv,
                            {
                                "name": cleaned_v,
                                "normalized_name": nv,
                                "city": None,
                                "normalized_city": "",
                            },
                        )
                        pending_fallback_key = nv

            # Schedule (with automatic placeholder/out-of-season date correction & mismatch logging)
            cal_date = _parse_iso_date(cal.date if cal and cal.date else None)
            fdme_date = _parse_iso_date(frec.date if frec and frec.date else None)
            s_info = season_bounds.get(sid)
            s_code = s_info[0] if s_info else None
            o_code = entity_codes_by_id.get(oid)

            def _date_in_season(
                d: date | None,
                bounds: tuple[str, date, date] | None = s_info,
            ) -> bool:
                if d is None or bounds is None:
                    return d is not None
                return bounds[1] <= d <= bounds[2]

            sched_date = cal_date or fdme_date
            if cal_date is not None and fdme_date is not None and cal_date != fdme_date:
                if not _date_in_season(cal_date) and _date_in_season(fdme_date):
                    sched_date = fdme_date
                    ingestion_anomalies.append(
                        (
                            key,
                            {
                                "import_run_id": getattr(self, "_active_import_run_id", None),
                                "entity_type": "MATCH",
                                "match_code": match_code,
                                "season_code": s_code,
                                "organizer_code": o_code,
                                "category": "DATE_OUTSIDE_SEASON",
                                "severity": "FIXED",
                                "status": "CORRECTED",
                                "field_name": "scheduled_date",
                                "original_value": cal_date.isoformat(),
                                "corrected_value": fdme_date.isoformat(),
                                "description": (
                                    f"Date calendrier aberrante ({cal_date.isoformat()}) remplacée par la date FDME "
                                    f"({fdme_date.isoformat()})."
                                ),
                                "source": "ingestion",
                                "detected_at": now_utc,
                            },
                        )
                    )
                elif abs((cal_date - fdme_date).days) > 0:
                    if frec and frec.played and _date_in_season(fdme_date) and cal_date.year < 2005:
                        sched_date = fdme_date
                    ingestion_anomalies.append(
                        (
                            key,
                            {
                                "import_run_id": getattr(self, "_active_import_run_id", None),
                                "entity_type": "MATCH",
                                "match_code": match_code,
                                "season_code": s_code,
                                "organizer_code": o_code,
                                "category": "DATE_FDME_CALENDAR_MISMATCH",
                                "severity": "INFO",
                                "status": "CORRECTED" if sched_date == fdme_date else "DETECTED",
                                "field_name": "scheduled_date",
                                "original_value": f"cal={cal_date.isoformat()}, fdme={fdme_date.isoformat()}",
                                "corrected_value": sched_date.isoformat() if sched_date else None,
                                "description": (
                                    f"Écart de date entre calendrier ({cal_date.isoformat()}) et FDME "
                                    f"({fdme_date.isoformat()})."
                                ),
                                "source": "ingestion",
                                "detected_at": now_utc,
                            },
                        )
                    )

            if sched_date is not None and sched_date.year < 2005 and s_info and s_info[1].year >= 2010:
                orig_iso = sched_date.isoformat()
                sched_date = None
                ingestion_anomalies.append(
                    (
                        key,
                        {
                            "import_run_id": getattr(self, "_active_import_run_id", None),
                            "entity_type": "MATCH",
                            "match_code": match_code,
                            "season_code": s_code,
                            "organizer_code": o_code,
                            "category": "DATE_OUTSIDE_SEASON",
                            "severity": "FIXED",
                            "status": "CORRECTED",
                            "field_name": "scheduled_date",
                            "original_value": orig_iso,
                            "corrected_value": "NULL",
                            "description": (f"Date factice FFVB ({orig_iso}) supprimée pour la saison {s_code}."),
                            "source": "ingestion",
                            "detected_at": now_utc,
                        },
                    )
                )

            sched_time = _parse_time_hhmm(
                cal.time if cal and cal.time else (frec.time if frec else None),
                treat_midnight_as_none=True,
            )
            sched_at = _combine_scheduled_at(sched_date, sched_time)
            journee_raw = cal.journee if cal and cal.journee else (frec.journee if frec else None)
            journee = int(journee_raw) if journee_raw and journee_raw.isdigit() else None

            # Result & status
            cal_res_str: str | None = f"{cal.score[0]}/{cal.score[1]}" if cal and cal.score else None
            cal_has_f = bool(cal and cal.score and ("F" in cal.score))
            cal_has_p = bool(cal and cal.score and ("P" in cal.score))
            is_forfeit = cal_has_f or bool(frec and frec.forfeit)
            is_penalty = cal_has_p

            home_sets: int | None = None
            away_sets: int | None = None
            home_pts: int | None = None
            away_pts: int | None = None
            winner_team_id: int | None = None
            status = MatchStatus.SCHEDULED

            if is_exempt:
                status = MatchStatus.EXEMPT
            elif cal_has_f and cal and cal.score == ("F", "F"):
                status = MatchStatus.DOUBLE_FORFEIT
                home_sets, away_sets = 0, 0
            elif is_forfeit:
                status = MatchStatus.FORFEIT
                if cal and cal.score:
                    home_sets = int(cal.score[0]) if cal.score[0].isdigit() else 0
                    away_sets = int(cal.score[1]) if cal.score[1].isdigit() else 0
                elif frec:
                    home_sets = frec.home_sets
                    away_sets = frec.away_sets
            elif is_penalty:
                status = MatchStatus.PENALTY
                if cal and cal.score:
                    home_sets = int(cal.score[0]) if cal.score[0].isdigit() else 0
                    away_sets = int(cal.score[1]) if cal.score[1].isdigit() else 0
            elif frec and frec.played:
                status = MatchStatus.PLAYED
                home_sets = frec.home_sets
                away_sets = frec.away_sets
                if cal and cal.score and cal.score[0].isdigit() and cal.score[1].isdigit():
                    c_hs, c_as = int(cal.score[0]), int(cal.score[1])
                    if (c_hs, c_as) != (0, 0) and (home_sets, away_sets) != (c_hs, c_as):
                        ingestion_anomalies.append(
                            (
                                key,
                                {
                                    "import_run_id": getattr(self, "_active_import_run_id", None),
                                    "entity_type": "MATCH",
                                    "match_code": match_code,
                                    "season_code": s_code,
                                    "organizer_code": o_code,
                                    "category": "CALENDAR_FDME_SCORE_MISMATCH",
                                    "severity": "WARNING",
                                    "status": "CORRECTED",
                                    "field_name": "home_sets/away_sets",
                                    "original_value": f"cal={c_hs}-{c_as}",
                                    "corrected_value": f"fdme={home_sets}-{away_sets}",
                                    "description": (
                                        f"Score sets calendrier ({c_hs}-{c_as}) différent de la FDME "
                                        f"({home_sets}-{away_sets}); valeur FDME retenue."
                                    ),
                                    "source": "ingestion",
                                    "detected_at": now_utc,
                                },
                            )
                        )
            elif cal and cal.score and cal.score[0].isdigit() and cal.score[1].isdigit():
                c_hs, c_as = int(cal.score[0]), int(cal.score[1])
                if (c_hs, c_as) == (0, 0):
                    ingestion_anomalies.append(
                        (
                            key,
                            {
                                "import_run_id": getattr(self, "_active_import_run_id", None),
                                "entity_type": "MATCH",
                                "match_code": match_code,
                                "season_code": s_code,
                                "organizer_code": o_code,
                                "category": "ZERO_SCORE_MARKED_PLAYED",
                                "severity": "FIXED",
                                "status": "CORRECTED",
                                "field_name": "status",
                                "original_value": "0/0 (PLAYED)",
                                "corrected_value": "SCHEDULED",
                                "description": "Match au score 0/0 conservé au statut SCHEDULED.",
                                "source": "ingestion",
                                "detected_at": now_utc,
                            },
                        )
                    )
                else:
                    status = MatchStatus.PLAYED
                    home_sets = c_hs
                    away_sets = c_as

            if home_sets is not None and away_sets is not None and status != MatchStatus.DOUBLE_FORFEIT:
                if home_sets > away_sets:
                    winner_team_id = home_team_id
                elif away_sets > home_sets:
                    winner_team_id = away_team_id

            # Total points: prefer actual played sets from FDME, fallback to calendar total_points / sets
            if frec and frec.sets:
                pts_h = sum(s.score[0] for s in frec.sets if s.score is not None)
                pts_a = sum(s.score[1] for s in frec.sets if s.score is not None)
                if pts_h or pts_a:
                    home_pts, away_pts = pts_h, pts_a
            elif cal and cal.total_points:
                home_pts, away_pts = cal.total_points
            elif cal and cal.sets:
                home_pts = sum(s[0] for s in cal.sets)
                away_pts = sum(s[1] for s in cal.sets)

            home_is_a = frec.team_data[0].is_A_team if frec and len(frec.team_data) == 2 else None
            home_to = frec.team_data[0].total_timeouts if frec and len(frec.team_data) == 2 else None
            away_to = frec.team_data[1].total_timeouts if frec and len(frec.team_data) == 2 else None
            home_sub = frec.team_data[0].total_replacements if frec and len(frec.team_data) == 2 else None
            away_sub = frec.team_data[1].total_replacements if frec and len(frec.team_data) == 2 else None

            payload: dict[str, Any] = {
                "code": match_code,
                "season_id": sid,
                "organizer_id": oid,
                "competition_id": comp_id,
                "pool_id": pool_id,
                "venue_id": venue_id,
                "home_team_id": home_team_id,
                "away_team_id": away_team_id,
                "home_team_is_a": home_is_a,
                "winner_team_id": winner_team_id,
                "journee": journee,
                "scheduled_date": sched_date,
                "scheduled_time": sched_time,
                "scheduled_at": sched_at,
                "status": status,
                "calendar_result": cal_res_str,
                "home_sets": home_sets,
                "away_sets": away_sets,
                "home_total_points": home_pts,
                "away_total_points": away_pts,
                "is_forfeit": is_forfeit,
                "is_penalty": is_penalty,
                "is_exempt": is_exempt,
                "has_fdme": frec is not None,
                "started_at": _parse_time_hhmm(frec.start_time) if frec else None,
                "ended_at": _parse_time_hhmm(frec.end_time) if frec else None,
                "duration_minutes": frec.total_duration_minutes if frec else None,
                "home_timeouts": home_to,
                "away_timeouts": away_to,
                "home_substitutions": home_sub,
                "away_substitutions": away_sub,
                "remarks": clean_text(frec.remarks) if frec else None,
                "fdme_parsed_at": now_utc if frec is not None else None,
            }

            ex_info = existing_matches.get(key)
            if ex_info is None:
                to_insert.append(payload)
                if pending_fallback_key is not None:
                    deferred_fallback_venue_links.append((payload, pending_fallback_key))
            else:
                ex_id = ex_info.id
                match_by_key[key] = ex_id
                if ex_info.has_fdme and frec is None:
                    # Preserve previously ingested FDME data when running a calendar-only / --skip-fdme / --limit pass
                    preserved_fdme_keys.add(key)
                    cal_changed = (
                        self._force_update
                        or ex_info.competition_id != comp_id
                        or ex_info.pool_id != pool_id
                        or (venue_id is not None and ex_info.venue_id != venue_id)
                        or ex_info.home_team_id != home_team_id
                        or ex_info.away_team_id != away_team_id
                        or ex_info.journee != journee
                        or ex_info.calendar_result != cal_res_str
                    )
                    if cal_changed:
                        upd_cal: dict[str, Any] = {
                            "id": ex_id,
                            "competition_id": comp_id,
                            "pool_id": pool_id,
                            "venue_id": venue_id if venue_id is not None else ex_info.venue_id,
                            "home_team_id": home_team_id,
                            "away_team_id": away_team_id,
                            "journee": journee,
                            "calendar_result": cal_res_str,
                        }
                        to_update_cal_only.append(upd_cal)
                        if pending_fallback_key is not None and venue_id is None:
                            deferred_fallback_venue_links.append((upd_cal, pending_fallback_key))
                else:
                    match_changed = (
                        self._force_update
                        or ex_info.has_fdme != payload["has_fdme"]
                        or ex_info.status != payload["status"]
                        or ex_info.home_sets != payload["home_sets"]
                        or ex_info.away_sets != payload["away_sets"]
                        or ex_info.home_total_points != payload["home_total_points"]
                        or ex_info.away_total_points != payload["away_total_points"]
                        or ex_info.scheduled_date != payload["scheduled_date"]
                        or ex_info.scheduled_time != payload["scheduled_time"]
                        or ex_info.venue_id != payload["venue_id"]
                        or ex_info.home_team_id != payload["home_team_id"]
                        or ex_info.away_team_id != payload["away_team_id"]
                        or ex_info.winner_team_id != payload["winner_team_id"]
                        or ex_info.competition_id != payload["competition_id"]
                        or ex_info.pool_id != payload["pool_id"]
                        or ex_info.journee != payload["journee"]
                        or ex_info.calendar_result != payload["calendar_result"]
                        or ex_info.duration_minutes != payload["duration_minutes"]
                    )
                    if match_changed:
                        upd_row = {"id": ex_id, **payload}
                        to_update.append(upd_row)
                        updated_match_ids.append(ex_id)
                        if pending_fallback_key is not None:
                            deferred_fallback_venue_links.append((upd_row, pending_fallback_key))

        # Batch-insert fallback venues once instead of flushing inside the match loop
        if pending_fallback_venues:
            fb_by_norm: dict[str, int] = {}
            fb_keys = list(pending_fallback_venues.keys())
            for ch in _chunks(fb_keys, 450):
                for row in self.session.execute(
                    select(VenueModel.id, VenueModel.normalized_name, VenueModel.name).where(
                        VenueModel.normalized_city == "",
                        VenueModel.normalized_name.in_(ch),
                    )
                ):
                    fb_by_norm[row.normalized_name] = row.id
                    venue_resolver.register_persisted_venue(row.id, row.name, None)

            new_fb = [v for nv, v in pending_fallback_venues.items() if nv not in fb_by_norm]
            if new_fb:
                csize = _safe_chunk_size(new_fb, max_rows=800)
                ins_v = insert(VenueModel).returning(VenueModel.id, VenueModel.normalized_name, VenueModel.name)
                for chunk in _chunks(new_fb, csize):
                    for row in self.session.execute(ins_v, list(chunk)):
                        fb_by_norm[row.normalized_name] = row.id
                        venue_resolver.register_persisted_venue(row.id, row.name, None)

            for target_row, nv in deferred_fallback_venue_links:
                if target_row.get("venue_id") is None:
                    target_row["venue_id"] = fb_by_norm.get(nv)

        if to_insert:
            csize = _safe_chunk_size(to_insert, max_rows=800)
            ins_match = insert(MatchModel).returning(
                MatchModel.id, MatchModel.season_id, MatchModel.organizer_id, MatchModel.code
            )
            for chunk in _chunks(to_insert, csize):
                for row in self.session.execute(ins_match, list(chunk)):
                    m_key = (row.season_id, row.organizer_id, row.code)
                    match_by_key[m_key] = row.id
                    ingested_match_ids.append(row.id)
                    if newly_inserted_match_ids is not None:
                        newly_inserted_match_ids.add(row.id)
        if to_update:
            _bulk_update(self.session, MatchModel, to_update, max_rows=500)
            ingested_match_ids.extend(updated_match_ids)
        if to_update_cal_only:
            _bulk_update(self.session, MatchModel, to_update_cal_only, max_rows=500)
        self.session.flush()

        if ingested_match_ids:
            for chunk in _chunks(ingested_match_ids):
                self.session.execute(
                    delete(DataAnomalyModel).where(
                        DataAnomalyModel.source == "ingestion",
                        DataAnomalyModel.entity_type == "MATCH",
                        DataAnomalyModel.entity_id.in_(chunk),
                    )
                )
        if ingestion_anomalies and ingested_match_ids:
            ingested_id_set = set(ingested_match_ids)
            anom_rows = [
                {"entity_id": mid, **payload}
                for m_key, payload in ingestion_anomalies
                if m_key not in preserved_fdme_keys
                and (mid := match_by_key.get(m_key)) is not None
                and mid in ingested_id_set
            ]
            if anom_rows:
                _bulk_insert(self.session, DataAnomalyModel, anom_rows, max_rows=1000)

        return len(all_keys)

    # ── Stage 9: Match Details (Sets, Lineups, Tactical, Officials, Sanctions) ─
    def _ingest_match_details(
        self,
        dataset: IngestionDataset,
        season_by_code: dict[str, int],
        entity_by_code: dict[str, int],
        team_season_by_key: dict[tuple[int, str], int],
        pool_by_key: dict[tuple[int, int, str], tuple[int, int]],
        person_by_licence: dict[str, int],
        person_by_unlicensed: dict[str, int],
        match_by_key: dict[tuple[int, int, str], int],
        ingested_match_ids: list[int],
        *,
        newly_inserted_match_ids: set[int] | None = None,
    ) -> int:
        if not ingested_match_ids:
            return 0

        def resolve_person(raw_lic: str | None, raw_name: str | None) -> int | None:
            lic = clean_licence(raw_lic)
            if lic and (pid := person_by_licence.get(lic)) is not None:
                return pid
            name = clean_person_name(raw_name)
            if name:
                return person_by_unlicensed.get(normalize_key(name))
            return None

        ingested_set = set(ingested_match_ids)

        cal_by_key: dict[tuple[int, int, str], MatchRecord] = {}
        for m in dataset.matches:
            sid = season_by_code[m.season.code]
            oid = entity_by_code[m.entity.strip().upper()]
            cal_by_key[(sid, oid, m.code.strip())] = m

        fdme_by_key: dict[tuple[int, int, str], FdmeRecord] = {}
        for (s_code, ent_code, m_code), frec in dataset.fdmes.items():
            sid = season_by_code[s_code]
            oid = entity_by_code[ent_code.strip().upper()]
            fdme_by_key[(sid, oid, m_code.strip())] = frec

        # Fetch team_season_id mappings for all ingested matches
        match_teams: dict[int, tuple[int | None, int | None]] = {}
        for chunk in _chunks(ingested_match_ids):
            for row in self.session.execute(
                select(MatchModel.id, MatchModel.home_team_id, MatchModel.away_team_id).where(MatchModel.id.in_(chunk))
            ):
                match_teams[row.id] = (row.home_team_id, row.away_team_id)

        detail_keys = [
            k for k in sorted(set(cal_by_key.keys()) | set(fdme_by_key.keys())) if match_by_key.get(k) in ingested_set
        ]

        total_written = 0
        new_id_set = newly_inserted_match_ids or set()
        for batch_keys in _chunks(detail_keys, 2500):
            batch_match_ids = [match_by_key[k] for k in batch_keys]
            existing_detail_ids = [mid for mid in batch_match_ids if mid not in new_id_set]

            # Delete existing child records only for previously existing matches (skip brand-new inserts!)
            if existing_detail_ids:
                for chunk in _chunks(existing_detail_ids):
                    existing_set_ids = list(
                        self.session.scalars(select(MatchSetModel.id).where(MatchSetModel.match_id.in_(chunk))).all()
                    )
                    if existing_set_ids:
                        for schunk in _chunks(existing_set_ids):
                            self.session.execute(
                                delete(MatchSetTimeoutModel).where(MatchSetTimeoutModel.match_set_id.in_(schunk))
                            )
                            self.session.execute(
                                delete(MatchSetSubstitutionModel).where(
                                    MatchSetSubstitutionModel.match_set_id.in_(schunk)
                                )
                            )
                            self.session.execute(
                                delete(MatchSetTeamModel).where(MatchSetTeamModel.match_set_id.in_(schunk))
                            )
                    self.session.execute(delete(MatchSanctionModel).where(MatchSanctionModel.match_id.in_(chunk)))
                    self.session.execute(delete(MatchRefereeModel).where(MatchRefereeModel.match_id.in_(chunk)))
                    self.session.execute(delete(MatchCoachModel).where(MatchCoachModel.match_id.in_(chunk)))
                    self.session.execute(delete(MatchPlayerModel).where(MatchPlayerModel.match_id.in_(chunk)))
                    self.session.execute(delete(MatchSetModel).where(MatchSetModel.match_id.in_(chunk)))
                self.session.flush()

            set_rows: list[dict[str, Any]] = []
            player_rows: list[dict[str, Any]] = []
            coach_rows: list[dict[str, Any]] = []
            referee_rows: list[dict[str, Any]] = []
            sanction_rows: list[dict[str, Any]] = []

            # Map (match_id, side, jersey_int) -> person_id for resolving formations & substitutions
            jersey_map: dict[tuple[int, Side, int], int] = {}
            # Deferred per-set structures keyed by (match_id, set_number)
            deferred_set_teams: list[tuple[int, int, dict[str, Any]]] = []
            deferred_subs: list[tuple[int, int, dict[str, Any]]] = []
            deferred_timeouts: list[tuple[int, int, dict[str, Any]]] = []

            for m_key in batch_keys:
                match_id = match_by_key[m_key]
                home_ts_id, away_ts_id = match_teams.get(match_id, (None, None))
                cal = cal_by_key.get(m_key)
                frec = fdme_by_key.get(m_key)

                # 1. Players & Coaches from FDME
                if frec is not None and len(frec.team_data) == 2:
                    for td, side, ts_id in (
                        (frec.team_data[0], Side.HOME, home_ts_id),
                        (frec.team_data[1], Side.AWAY, away_ts_id),
                    ):
                        if ts_id is None:
                            continue
                        seen_players: set[int] = set()
                        for pl in td.players:
                            pid = resolve_person(pl.licence, pl.name)
                            if pid is None or pid in seen_players:
                                continue
                            seen_players.add(pid)
                            j_int = _parse_jersey_int(pl.jersey)
                            if j_int is not None:
                                jersey_map[(match_id, side, j_int)] = pid
                            player_rows.append(
                                {
                                    "match_id": match_id,
                                    "team_season_id": ts_id,
                                    "person_id": pid,
                                    "side": side,
                                    "jersey": j_int,
                                    "is_captain": pl.is_captain,
                                    "is_libero": pl.is_libero,
                                }
                            )
                        seen_coaches: set[tuple[int, RoleCoach]] = set()
                        for ch in td.coaches:
                            pid = resolve_person(ch.licence, ch.name)
                            if pid is None:
                                continue
                            role_enum = RoleCoach.from_raw(ch.role)
                            if (pid, role_enum) in seen_coaches:
                                continue
                            seen_coaches.add((pid, role_enum))
                            coach_rows.append(
                                {
                                    "match_id": match_id,
                                    "team_season_id": ts_id,
                                    "person_id": pid,
                                    "side": side,
                                    "role": role_enum,
                                }
                            )

                # 2. Referees (merge FDME + Calendar cleanly, preferring FDME metadata + Calendar department)
                cal_refs: dict[tuple[int, RoleReferee], dict[str, Any]] = {}
                if cal is not None:
                    for ref in (cal.referees or []) + (cal.marqueurs or []) + (cal.line_judges or []):
                        pid = resolve_person(ref.licence, ref.name)
                        if pid is None or ref.role is None:
                            continue
                        cal_refs[(pid, ref.role)] = {
                            "match_id": match_id,
                            "person_id": pid,
                            "role": ref.role,
                            "league_code": clean_text(ref.entity),
                            "department": clean_text(ref.department),
                            "source": "calendar",
                        }

                merged_refs = dict(cal_refs)
                if frec is not None:
                    for ref in frec.referees:
                        pid = resolve_person(ref.licence, ref.name)
                        if pid is None or ref.role is None:
                            continue
                        rkey = (pid, ref.role)
                        prev = merged_refs.get(rkey)
                        merged_refs[rkey] = {
                            "match_id": match_id,
                            "person_id": pid,
                            "role": ref.role,
                            "league_code": clean_text(ref.entity) or (prev["league_code"] if prev else None),
                            "department": prev["department"] if prev else None,
                            "source": "fdme",
                        }
                referee_rows.extend(merged_refs.values())

                # 3. Sets & Tactical details
                if frec is not None and frec.sets:
                    for s in frec.sets:
                        if s.score is not None:
                            h_score, a_score = s.score
                        elif (
                            s.left_team_data
                            and s.right_team_data
                            and s.left_team_data.points is not None
                            and s.right_team_data.points is not None
                        ):
                            h_score, a_score = s.left_team_data.points, s.right_team_data.points
                        else:
                            continue
                        w_side = Side.HOME if h_score > a_score else (Side.AWAY if a_score > h_score else None)
                        set_rows.append(
                            {
                                "match_id": match_id,
                                "number": s.number,
                                "home_score": h_score,
                                "away_score": a_score,
                                "winner_side": w_side,
                                "first_serving_side": s.first_serving_side,
                                "started_at": _parse_time_hhmm(s.begin_time),
                                "ended_at": _parse_time_hhmm(s.end_time),
                                "duration_minutes": s.duration_minutes,
                                "court_switch_home_score": s.court_switch_score[0] if s.court_switch_score else None,
                                "court_switch_away_score": s.court_switch_score[1] if s.court_switch_score else None,
                            }
                        )

                        for tsd, side, ts_id in (
                            (s.left_team_data, Side.HOME, home_ts_id),
                            (s.right_team_data, Side.AWAY, away_ts_id),
                        ):
                            if tsd is None:
                                continue
                            pos_players: dict[int, int | None] = {}
                            form_json: dict[str, str] = {}
                            for pos in range(1, 7):
                                j_str = tsd.formation.get(pos)
                                if j_str:
                                    form_json[str(pos)] = j_str
                                    j_int = _parse_jersey_int(j_str)
                                    pos_players[pos] = (
                                        jersey_map.get((match_id, side, j_int)) if j_int is not None else None
                                    )
                                else:
                                    pos_players[pos] = None

                            srv_json = {str(k): v for k, v in tsd.services.items()}
                            deferred_set_teams.append(
                                (
                                    match_id,
                                    s.number,
                                    {
                                        "team_season_id": ts_id,
                                        "side": side,
                                        "is_team_a": tsd.is_A_team,
                                        "points": tsd.points,
                                        "won": tsd.won,
                                        "first_server": tsd.first_server,
                                        "had_initial_x": tsd.had_initial_x,
                                        "final_service_position": tsd.final_service_position,
                                        "timeouts_count": tsd.timeouts_count
                                        if tsd.timeouts_count is not None
                                        else len(tsd.timeouts),
                                        "substitutions_count": tsd.replacements_count
                                        if tsd.replacements_count is not None
                                        else len(tsd.replacements),
                                        "pos_1_player_id": pos_players[1],
                                        "pos_2_player_id": pos_players[2],
                                        "pos_3_player_id": pos_players[3],
                                        "pos_4_player_id": pos_players[4],
                                        "pos_5_player_id": pos_players[5],
                                        "pos_6_player_id": pos_players[6],
                                        "formation": form_json,
                                        "services": srv_json,
                                    },
                                )
                            )
                            for idx, sub in enumerate(tsd.replacements):
                                in_j = _parse_jersey_int(sub.player_in)
                                out_j = _parse_jersey_int(sub.player_out)
                                deferred_subs.append(
                                    (
                                        match_id,
                                        s.number,
                                        {
                                            "team_season_id": ts_id,
                                            "side": side,
                                            "position": sub.position,
                                            "player_in_id": jersey_map.get((match_id, side, in_j))
                                            if in_j is not None
                                            else None,
                                            "player_out_id": jersey_map.get((match_id, side, out_j))
                                            if out_j is not None
                                            else None,
                                            "player_in_jersey": in_j,
                                            "player_out_jersey": out_j,
                                            "team_score": sub.team_score,
                                            "opponent_score": sub.opponent_score,
                                            "is_closed": sub.is_closed,
                                            "order_index": idx,
                                        },
                                    )
                                )
                            for idx, to in enumerate(tsd.timeouts):
                                deferred_timeouts.append(
                                    (
                                        match_id,
                                        s.number,
                                        {
                                            "team_season_id": ts_id,
                                            "side": side,
                                            "team_score": to.team_score,
                                            "opponent_score": to.opponent_score,
                                            "order_index": idx,
                                        },
                                    )
                                )
                elif cal is not None and cal.sets:
                    for idx, (h_score, a_score) in enumerate(cal.sets, start=1):
                        w_side = Side.HOME if h_score > a_score else (Side.AWAY if a_score > h_score else None)
                        set_rows.append(
                            {
                                "match_id": match_id,
                                "number": idx,
                                "home_score": h_score,
                                "away_score": a_score,
                                "winner_side": w_side,
                                "first_serving_side": None,
                                "started_at": None,
                                "ended_at": None,
                                "duration_minutes": None,
                                "court_switch_home_score": None,
                                "court_switch_away_score": None,
                            }
                        )

                # 4. Sanctions
                if frec is not None and frec.sanctions:
                    left_is_a = frec.team_data[0].is_A_team if len(frec.team_data) == 2 else True
                    for sanc in frec.sanctions:
                        is_team_a = sanc.team.upper() == "A"
                        side = Side.HOME if (is_team_a == left_is_a) else Side.AWAY
                        ts_id = home_ts_id if side == Side.HOME else away_ts_id
                        j_int = _parse_jersey_int(sanc.player_jersey)
                        pid = jersey_map.get((match_id, side, j_int)) if j_int is not None else None
                        sanction_rows.append(
                            {
                                "match_id": match_id,
                                "team_season_id": ts_id,
                                "side": side,
                                "set_number": sanc.set_number,
                                "sanction_type": sanc.sanction_type,
                                "player_jersey": sanc.player_jersey,
                                "person_id": pid,
                                "team_score": sanc.score[0] if sanc.score else None,
                                "opponent_score": sanc.score[1] if sanc.score else None,
                            }
                        )

            # Bulk insert MatchSet with RETURNING so we skip an extra SELECT round-trip
            if set_rows:
                set_id_map: dict[tuple[int, int], int] = {}
                csize = _safe_chunk_size(set_rows, max_rows=1000)
                ins_set = insert(MatchSetModel).returning(
                    MatchSetModel.id, MatchSetModel.match_id, MatchSetModel.number
                )
                for chunk in _chunks(set_rows, csize):
                    for row in self.session.execute(ins_set, list(chunk)):
                        set_id_map[(row.match_id, row.number)] = row.id

                if deferred_set_teams:
                    mst_rows = [
                        {"match_set_id": set_id_map[(mid, snum)], **payload}
                        for mid, snum, payload in deferred_set_teams
                        if (mid, snum) in set_id_map
                    ]
                    _bulk_insert(self.session, MatchSetTeamModel, mst_rows, max_rows=1000)

                if deferred_subs:
                    sub_rows = [
                        {"match_set_id": set_id_map[(mid, snum)], **payload}
                        for mid, snum, payload in deferred_subs
                        if (mid, snum) in set_id_map
                    ]
                    _bulk_insert(self.session, MatchSetSubstitutionModel, sub_rows, max_rows=1000)

                if deferred_timeouts:
                    to_rows = [
                        {"match_set_id": set_id_map[(mid, snum)], **payload}
                        for mid, snum, payload in deferred_timeouts
                        if (mid, snum) in set_id_map
                    ]
                    _bulk_insert(self.session, MatchSetTimeoutModel, to_rows, max_rows=1000)

            for model, rows in (
                (MatchPlayerModel, player_rows),
                (MatchCoachModel, coach_rows),
                (MatchRefereeModel, referee_rows),
                (MatchSanctionModel, sanction_rows),
            ):
                if rows:
                    _bulk_insert(self.session, model, rows, max_rows=1000)

            self.session.flush()
            total_written += len(set_rows) + len(player_rows) + len(coach_rows) + len(referee_rows) + len(sanction_rows)

        return total_written

    def _refine_pool_match_formats(self, ingested_match_ids: Sequence[int]) -> int:
        """Infer pool play_format, sets_to_win, points_per_set, tiebreak_points from observed matches."""
        if not ingested_match_ids:
            return 0
        pool_ids: set[int] = set()
        for ch in _chunks(list(set(ingested_match_ids)), 450):
            for pid in self.session.scalars(select(MatchModel.pool_id).where(MatchModel.id.in_(ch)).distinct()):
                pool_ids.add(pid)
        if not pool_ids:
            return 0

        pools = {
            p.id: p
            for ch in _chunks(sorted(pool_ids), 450)
            for p in self.session.scalars(select(PoolModel).where(PoolModel.id.in_(ch))).all()
        }
        comp_names = {
            c.id: c.name
            for ch in _chunks(sorted({p.competition_id for p in pools.values()}), 450)
            for c in self.session.scalars(select(CompetitionModel).where(CompetitionModel.id.in_(ch))).all()
        }

        # Batch-load all played matches, sets, and max starters across all affected pools (eliminates N+1 queries)
        matches_by_pool: dict[int, list[tuple[int, int | None, int | None]]] = defaultdict(list)
        all_match_ids: list[int] = []
        match_to_pool: dict[int, int] = {}
        for ch in _chunks(sorted(pool_ids), 450):
            for r in self.session.execute(
                select(MatchModel.id, MatchModel.pool_id, MatchModel.home_sets, MatchModel.away_sets).where(
                    MatchModel.pool_id.in_(ch),
                    MatchModel.status == MatchStatus.PLAYED,
                )
            ).all():
                matches_by_pool[r.pool_id].append((r.id, r.home_sets, r.away_sets))
                all_match_ids.append(r.id)
                match_to_pool[r.id] = r.pool_id

        sets_by_match: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
        max_starters_by_pool: dict[int, int] = defaultdict(int)
        for ch in _chunks(all_match_ids, 450):
            for ms_mid, ms_num, ms_hs, ms_as in self.session.execute(
                select(
                    MatchSetModel.match_id, MatchSetModel.number, MatchSetModel.home_score, MatchSetModel.away_score
                ).where(MatchSetModel.match_id.in_(ch))
            ).all():
                sets_by_match[ms_mid].append((ms_num, ms_hs, ms_as))
            for mst_row in self.session.execute(
                select(
                    MatchSetModel.match_id,
                    MatchSetTeamModel.pos_1_player_id,
                    MatchSetTeamModel.pos_2_player_id,
                    MatchSetTeamModel.pos_3_player_id,
                    MatchSetTeamModel.pos_4_player_id,
                    MatchSetTeamModel.pos_5_player_id,
                    MatchSetTeamModel.pos_6_player_id,
                )
                .join(MatchSetModel, MatchSetTeamModel.match_set_id == MatchSetModel.id)
                .where(MatchSetModel.match_id.in_(ch))
            ).all():
                pid_for_match = match_to_pool.get(mst_row[0])
                if pid_for_match is not None:
                    cnt = sum(1 for val in mst_row[1:] if val is not None)
                    if cnt > max_starters_by_pool[pid_for_match]:
                        max_starters_by_pool[pid_for_match] = cnt

        upd_rows: list[dict[str, Any]] = []
        for pid, pool in pools.items():
            pool_matches = matches_by_pool.get(pid)
            if not pool_matches:
                continue
            max_starters = max_starters_by_pool.get(pid, 0)
            match_scores = [(hs, as_, sets_by_match.get(mid, [])) for mid, hs, as_ in pool_matches]
            txt = f"{comp_names.get(pool.competition_id, '')} {pool.name}".upper()
            has_explicit_fmt = any(
                tok in txt
                for tok in ("2X2", "3X3", "4X4", "6X6", "2/2", "3/3", "4/4", "6/6", "2*2", "3*3", "4*4", "6*6")
            )
            new_fmt, new_stw, new_pps, new_tb = infer_pool_match_format(
                base_format=pool.play_format,
                base_sets_to_win=pool.sets_to_win,
                base_points_per_set=pool.points_per_set,
                base_tiebreak_points=pool.tiebreak_points,
                match_scores=match_scores,
                max_fdme_starters=max_starters if max_starters > 0 else None,
                has_explicit_play_format=has_explicit_fmt,
            )
            if (
                new_fmt != pool.play_format
                or new_stw != pool.sets_to_win
                or new_pps != pool.points_per_set
                or new_tb != pool.tiebreak_points
            ):
                upd_rows.append(
                    {
                        "id": pid,
                        "play_format": new_fmt,
                        "sets_to_win": new_stw,
                        "points_per_set": new_pps,
                        "tiebreak_points": new_tb,
                    }
                )
        if upd_rows:
            _bulk_update(self.session, PoolModel, upd_rows, max_rows=500)
            self.session.flush()
        return len(upd_rows)

    def _ingest_pro_data(
        self,
        dataset: IngestionDataset,
        season_by_code: dict[str, int],
        entity_by_code: dict[str, int],
        match_by_key: dict[tuple[int, int, str], int],
    ) -> list[int]:
        """Persist LNV DataProject box scores, rallies, MVP, and spectators onto ``match_pro_data``."""
        if not dataset.lnv_reports:
            return []
        org_id = entity_by_code.get("AALNV")
        if org_id is None:
            org_id = self.session.scalar(select(EntityModel.id).where(EntityModel.code_ffvb == "AALNV"))
        if org_id is None:
            return []

        resolved_pairs: list[tuple[int, dict[str, Any]]] = []
        missing_keys: list[tuple[int, str]] = []
        raw_by_sm: dict[tuple[int, str], dict[str, Any]] = {}
        for (season_code, match_code), report_dict in dataset.lnv_reports.items():
            sid = season_by_code.get(season_code)
            if sid is None:
                continue
            mid = match_by_key.get((sid, org_id, match_code))
            if mid is not None:
                resolved_pairs.append((mid, report_dict))
            else:
                missing_keys.append((sid, match_code))
                raw_by_sm[(sid, match_code)] = report_dict

        if missing_keys:
            by_season: dict[int, list[str]] = defaultdict(list)
            for sid, mcode in missing_keys:
                by_season[sid].append(mcode)
            for sid, mcodes in by_season.items():
                for chunk in _chunks(mcodes, 450):
                    for row in self.session.execute(
                        select(MatchModel.id, MatchModel.code).where(
                            MatchModel.season_id == sid,
                            MatchModel.organizer_id == org_id,
                            MatchModel.code.in_(chunk),
                        )
                    ):
                        resolved_pairs.append((row.id, raw_by_sm[(sid, row.code)]))

        if not resolved_pairs:
            return []

        match_ids = [mid for mid, _rep in resolved_pairs]
        # Preload match participants for MVP resolution ("Tess BAKANA" <-> "BAKANA Tess")
        players_by_match: dict[int, list[tuple[int, str]]] = defaultdict(list)
        for chunk in _chunks(match_ids, 450):
            for row in self.session.execute(
                select(MatchPlayerModel.match_id, PersonModel.id, PersonModel.normalized_name)
                .join(PersonModel, MatchPlayerModel.person_id == PersonModel.id)
                .where(MatchPlayerModel.match_id.in_(chunk))
            ):
                players_by_match[row.match_id].append((row.id, row.normalized_name))

        existing_pro = {
            row.match_id: row
            for chunk in _chunks(match_ids, 450)
            for row in self.session.scalars(
                select(MatchProDataModel).where(MatchProDataModel.match_id.in_(chunk))
            ).all()
        }

        now_utc = datetime.now(UTC)
        changed_ids: list[int] = []
        for mid, raw_rep in resolved_pairs:
            rep = raw_rep.to_dict() if hasattr(raw_rep, "to_dict") else raw_rep
            mvp_name = rep.get("mvp_name")
            mvp_pid: int | None = None
            if mvp_name:
                m_norm = normalize_key(mvp_name)
                m_toks = set(m_norm.split())
                for pid, p_norm in players_by_match.get(mid, []):
                    if p_norm == m_norm or (m_toks and m_toks == set(p_norm.split())):
                        mvp_pid = pid
                        break

            new_fields: dict[str, Any] = {
                "dataproject_match_id": rep.get("match_id"),
                "comp_id": rep.get("comp_id"),
                "cid": rep.get("cid"),
                "pid": rep.get("pid"),
                "dataproject_url": rep.get("url"),
                "scoresheet_pdf_url": rep.get("scoresheet_pdf_url"),
                "datavolley_pdf_url": rep.get("datavolley_pdf_url"),
                "spectators": rep.get("spectators"),
                "mvp_name": mvp_name,
                "mvp_person_id": mvp_pid,
                "home_coach_name": rep.get("home_coach"),
                "away_coach_name": rep.get("away_coach"),
                "partial_scores": dict(rep.get("partial_scores") or {}),
                "set_durations": dict(rep.get("set_durations") or {}),
                "home_players_stats": list(rep.get("home_players") or []),
                "away_players_stats": list(rep.get("away_players") or []),
                "rallies_by_set": dict(rep.get("rallies_by_set") or {}),
            }

            pro_row = existing_pro.get(mid)
            is_new = pro_row is None
            if pro_row is None:
                pro_row = MatchProDataModel(match_id=mid)
                self.session.add(pro_row)

            if is_new or self._force_update or any(getattr(pro_row, k) != v for k, v in new_fields.items()):
                for k, v in new_fields.items():
                    setattr(pro_row, k, v)
                pro_row.updated_at = now_utc
                changed_ids.append(mid)

        if changed_ids:
            self.session.flush()
        return changed_ids

    # ── Stage 10: Derived Statistics ─────────────────────────────────────────
    def _compute_statistics(
        self,
        ingested_match_ids: Sequence[int],
        *,
        on_progress: Callable[[str, int, int, str], None] | None = None,
    ) -> int:
        """Compute derived statistics incrementally when possible, or rebuild all on fresh/full runs."""
        has_existing_stats = self.session.scalar(select(MatchStatisticsModel.id).limit(1)) is not None
        if not has_existing_stats:
            report = StatisticsEngine(self.session).recompute_all(on_progress=on_progress)
            return report.total_rows_written
        if not ingested_match_ids:
            return 0
        total_matches = self.session.scalar(select(func.count(MatchModel.id))) or 0
        if len(set(ingested_match_ids)) >= total_matches:
            report = StatisticsEngine(self.session).recompute_all(on_progress=on_progress)
        else:
            report = StatisticsEngine(self.session).recompute_incremental(ingested_match_ids, on_progress=on_progress)
        return report.total_rows_written
