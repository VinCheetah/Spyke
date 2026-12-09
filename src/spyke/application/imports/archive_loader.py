"""Fast offline dataset loader reading archived FFVB documents into an ``IngestionDataset``."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from spyke.application.imports.fdme import is_played_match
from spyke.application.imports.fdme_parallel import FdmeSourceItem, parse_fdme_files_parallel
from spyke.application.imports.ingestion import IngestionDataset
from spyke.application.imports.lnv import enrich_dataset_with_lnv_reports, load_lnv_reports_from_archive
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import Echelon, RawDataCategory
from spyke.infrastructure.ffvb.dto import ClubRecord, EntityRecord, PoolHeaderRecord
from spyke.infrastructure.ffvb.parsers.adressier import AdressierParser
from spyke.infrastructure.ffvb.parsers.calendar import CalendarParser
from spyke.infrastructure.ffvb.parsers.clubs import ClubParser
from spyke.infrastructure.ffvb.parsers.competitions import CompetitionParser
from spyke.infrastructure.ffvb.parsers.entities import (
    EntityDirectoryCodeParser,
    EntityDirectoryParser,
    EntityParser,
)
from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.keys import normalize_season_code
from spyke.infrastructure.storage.models import ArchiveEntryModel, ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ArchiveLoadStats:
    """Telemetry returned after loading and parsing archived documents."""

    parse_durations: dict[str, float] = field(default_factory=lambda: dict[str, float]())
    fdme_errors: list[tuple[str, str]] = field(default_factory=lambda: list[tuple[str, str]]())


def _doc_from_entry(archive: ArchiveService, entry: ArchiveEntryModel) -> HttpDocument | None:
    if not entry.file_path:
        return None
    path = archive.resolve_path(entry.file_path)
    if not path.exists():
        return None
    return HttpDocument(
        url=entry.url or str(path),
        body=path.read_bytes(),
        status_code=entry.http_status or 200,
        content_type=entry.content_type,
        etag=entry.etag,
        last_modified=entry.last_modified,
    )


def _parse_club_chunk(batch: list[tuple[str, str, str | None]]) -> list[ClubRecord]:
    cp = ClubParser()
    out: list[ClubRecord] = []
    for url, path_str, ctype in batch:
        path = Path(path_str)
        try:
            doc = HttpDocument(url=url, body=path.read_bytes(), status_code=200, content_type=ctype, etag=None)
            out.append(cp.parse_single(doc))
        except Exception as exc:
            logger.warning("Failed to parse club %s: %s", path.name, exc)
    return out


def _parse_pool_fdme_chunk(
    batch: list[tuple[str, str, str, str]],
) -> list[tuple[tuple[str, str, str], PoolHeaderRecord]]:
    parser = FdmeParser()
    out: list[tuple[tuple[str, str, str], PoolHeaderRecord]] = []
    for season_code, entity_code, pool_code, path_str in batch:
        try:
            phr = parser.parse_pool_header_bytes(
                Path(path_str).read_bytes(),
                season_code=season_code,
                entity_code=entity_code,
                pool_code=pool_code,
            )
            if phr is not None:
                out.append(((season_code, entity_code.upper(), pool_code), phr))
        except Exception as exc:
            logger.warning("Failed to parse archived pool FDME %s:%s:%s: %s", season_code, entity_code, pool_code, exc)
    return out


def load_dataset_from_archive(
    archive: ArchiveService,
    *,
    seasons: Sequence[str] | None = None,
    entities: Sequence[str] | None = None,
    include_entities: bool = True,
    include_clubs: bool = True,
    include_fdme: bool = True,
    skip_fdme_keys: set[tuple[str, str, str]] | None = None,
    workers: int | None = None,
    on_phase: Callable[[str, int, float], None] | None = None,
    on_fdme_progress: Callable[[int, int], None] | None = None,
) -> tuple[IngestionDataset, ArchiveLoadStats]:
    """Read and parse archived FFVB documents at maximum speed without network I/O."""
    dataset = IngestionDataset()
    stats = ArchiveLoadStats()

    allowed_seasons = {normalize_season_code(s) for s in seasons} if seasons else None
    allowed_entities = {e.strip().upper() for e in entities} if entities else None
    single_season = next(iter(allowed_seasons)) if allowed_seasons and len(allowed_seasons) == 1 else None
    single_entity = next(iter(allowed_entities)) if allowed_entities and len(allowed_entities) == 1 else None
    n_workers = workers if workers is not None else min(os.cpu_count() or 1, 8)

    # 1. Entities
    t0 = time.perf_counter()
    if include_entities:
        det_entry = archive.get_entry(category=RawDataCategory.ENTITIES, params={})
        if det_entry is not None and (det_doc := _doc_from_entry(archive, det_entry)) is not None:
            parsed_entities: list[EntityRecord] = EntityParser().parse(det_doc)
            code_entry = archive.get_entry(category=RawDataCategory.ENTITIES_CODE, params={})
            if code_entry is not None and (code_doc := _doc_from_entry(archive, code_entry)) is not None:
                EntityDirectoryCodeParser().enrich(parsed_entities, code_doc)

            dir_entries, _ = archive.list_entries(
                category=RawDataCategory.ENTITY, status=ArchiveStatus.ARCHIVED, limit=None
            )
            dir_parser = EntityDirectoryParser()
            by_type_num: dict[tuple[Echelon, str], EntityRecord] = {}
            by_num: dict[str, EntityRecord] = {}
            for ent in parsed_entities:
                if ent.num_ffvb:
                    by_type_num[(ent.entity_type, ent.num_ffvb)] = ent
                    by_num[ent.num_ffvb] = ent

            for entry in dir_entries:
                if not entry.entity_code or not entry.entity_type:
                    continue
                try:
                    etype = Echelon(entry.entity_type)
                except ValueError:
                    continue
                target = by_type_num.get((etype, entry.entity_code)) or by_num.get(entry.entity_code)
                if target is None:
                    continue
                doc = _doc_from_entry(archive, entry)
                if doc is not None:
                    try:
                        dir_parser.enrich_record(target, doc)
                    except Exception as exc:
                        logger.warning("Failed to parse entity directory %s: %s", entry.key, exc)

            dataset.entities = parsed_entities
    dur = time.perf_counter() - t0
    stats.parse_durations["entities"] = dur
    if on_phase:
        on_phase("entities", len(dataset.entities), dur)

    # 2. Clubs (HTML parsing with ProcessPoolExecutor across CPU cores)
    t0 = time.perf_counter()
    if include_clubs:
        club_entries, _ = archive.list_entries(
            category=RawDataCategory.CLUBS, status=ArchiveStatus.ARCHIVED, limit=None
        )
        club_paths: list[tuple[str, str, str | None]] = []
        for entry in club_entries:
            if entry.file_path:
                p = archive.resolve_path(entry.file_path)
                if p.exists():
                    club_paths.append((entry.url or str(p), str(p), entry.content_type))

        if club_paths:
            if n_workers <= 1 or len(club_paths) < 80:
                dataset.clubs = _parse_club_chunk(club_paths)
            else:
                step = max(40, (len(club_paths) + n_workers - 1) // n_workers)
                batches = [club_paths[i : i + step] for i in range(0, len(club_paths), step)]
                with ProcessPoolExecutor(max_workers=n_workers) as pool:
                    for res in pool.map(_parse_club_chunk, batches):
                        dataset.clubs.extend(res)
    dur = time.perf_counter() - t0
    stats.parse_durations["clubs"] = dur
    if on_phase:
        on_phase("clubs", len(dataset.clubs), dur)

    # 3. Competitions
    t0 = time.perf_counter()
    comp_entries, _ = archive.list_entries(
        category=RawDataCategory.COMPETITIONS,
        status=ArchiveStatus.ARCHIVED,
        season=single_season,
        entity_code=single_entity,
        limit=None,
    )
    comp_parser = CompetitionParser()
    for entry in comp_entries:
        if not entry.season or not entry.entity_code:
            continue
        if allowed_seasons and entry.season not in allowed_seasons:
            continue
        if allowed_entities and entry.entity_code.upper() not in allowed_entities:
            continue
        doc = _doc_from_entry(archive, entry)
        if doc is not None:
            dataset.competitions.extend(comp_parser.parse(doc, entry.entity_code, Season.from_code(entry.season)))
    dur = time.perf_counter() - t0
    stats.parse_durations["competitions"] = dur
    if on_phase:
        on_phase("competitions", len(dataset.competitions), dur)

    # 4. Adressiers
    t0 = time.perf_counter()
    adr_entries, _ = archive.list_entries(
        category=RawDataCategory.ADDRESSIER,
        status=ArchiveStatus.ARCHIVED,
        season=single_season,
        entity_code=single_entity,
        limit=None,
    )
    adr_parser = AdressierParser()
    for entry in adr_entries:
        if allowed_seasons and entry.season not in allowed_seasons:
            continue
        if allowed_entities and (entry.entity_code or "").upper() not in allowed_entities:
            continue
        doc = _doc_from_entry(archive, entry)
        if doc is not None:
            dataset.teams.extend(adr_parser.parse(doc))
    dur = time.perf_counter() - t0
    stats.parse_durations["adressier"] = dur
    if on_phase:
        on_phase("adressier", len(dataset.teams), dur)

    # 5. Calendars
    t0 = time.perf_counter()
    cal_entries, _ = archive.list_entries(
        category=RawDataCategory.CALENDAR,
        status=ArchiveStatus.ARCHIVED,
        season=single_season,
        entity_code=single_entity,
        limit=None,
    )
    cal_parser = CalendarParser()
    for entry in cal_entries:
        if not entry.season or not entry.entity_code:
            continue
        if allowed_seasons and entry.season not in allowed_seasons:
            continue
        if allowed_entities and entry.entity_code.upper() not in allowed_entities:
            continue
        doc = _doc_from_entry(archive, entry)
        if doc is not None:
            dataset.matches.extend(cal_parser.parse(doc, entry.entity_code, Season.from_code(entry.season)))
    dur = time.perf_counter() - t0
    stats.parse_durations["calendar"] = dur
    if on_phase:
        on_phase("calendar", len(dataset.matches), dur)

    # 6. Pool FDME 3-char header PDFs (parallelized when large)
    t0 = time.perf_counter()
    pool_fdme_entries, _ = archive.list_entries(
        category=RawDataCategory.POOL_FDME,
        status=ArchiveStatus.ARCHIVED,
        season=single_season,
        entity_code=single_entity,
        limit=None,
    )
    if pool_fdme_entries:
        pool_fdme_items: list[tuple[str, str, str, str]] = []
        for entry in pool_fdme_entries:
            if not entry.season or not entry.entity_code or not entry.competition_code or not entry.file_path:
                continue
            if allowed_seasons and entry.season not in allowed_seasons:
                continue
            if allowed_entities and entry.entity_code.upper() not in allowed_entities:
                continue
            path = archive.resolve_path(entry.file_path)
            if path.exists():
                pool_fdme_items.append((entry.season, entry.entity_code, entry.competition_code, str(path)))

        if pool_fdme_items:
            if n_workers <= 1 or len(pool_fdme_items) < 40:
                for key, phr in _parse_pool_fdme_chunk(pool_fdme_items):
                    dataset.pool_headers[key] = phr
            else:
                step = max(20, (len(pool_fdme_items) + n_workers - 1) // n_workers)
                batches = [pool_fdme_items[i : i + step] for i in range(0, len(pool_fdme_items), step)]
                with ProcessPoolExecutor(max_workers=n_workers) as pool:
                    for res_batch in pool.map(_parse_pool_fdme_chunk, batches):
                        for key, phr in res_batch:
                            dataset.pool_headers[key] = phr
    dur = time.perf_counter() - t0
    stats.parse_durations["pool_fdme"] = dur
    if on_phase:
        on_phase("pool_fdme", len(dataset.pool_headers), dur)

    # 7. FDME PDFs (multi-process parallel parsing)
    if include_fdme:
        t0 = time.perf_counter()
        fdme_entries, _ = archive.list_entries(
            category=RawDataCategory.FDME,
            status=ArchiveStatus.ARCHIVED,
            season=single_season,
            entity_code=single_entity,
            limit=None,
        )
        fdme_items: list[FdmeSourceItem] = []
        for entry in fdme_entries:
            if not entry.season or not entry.entity_code or not entry.match_code or not entry.file_path:
                continue
            if allowed_seasons and entry.season not in allowed_seasons:
                continue
            ent_upper = entry.entity_code.strip().upper()
            if allowed_entities and ent_upper not in allowed_entities:
                continue
            if skip_fdme_keys and (entry.season, ent_upper, entry.match_code.strip()) in skip_fdme_keys:
                continue
            path = archive.resolve_path(entry.file_path)
            if path.exists():
                fdme_items.append(
                    FdmeSourceItem(
                        season_code=entry.season,
                        entity_code=entry.entity_code,
                        match_code=entry.match_code,
                        file_path=path,
                    )
                )
        outcome = parse_fdme_files_parallel(
            fdme_items,
            workers=workers,
            on_chunk_done=on_fdme_progress,
        )
        dataset.fdmes = outcome.records
        stats.fdme_errors = outcome.errors

        # 8. LNV DataProject reports (name/duration enrichment + fallback timeline reconstruction)
        if not allowed_entities or "AALNV" in allowed_entities:
            lnv_reports = load_lnv_reports_from_archive(
                archive,
                seasons=sorted(allowed_seasons) if allowed_seasons else None,
            )
            enrich_dataset_with_lnv_reports(dataset, lnv_reports, is_played_fn=is_played_match)

        dur = time.perf_counter() - t0
        stats.parse_durations["fdme"] = dur
        if on_phase:
            on_phase("fdme", len(dataset.fdmes), dur)

    return dataset, stats
