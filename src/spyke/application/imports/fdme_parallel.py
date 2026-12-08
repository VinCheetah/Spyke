"""High-speed multi-process parallel FDME PDF parser."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from spyke.domain.entities.organisation import Season
from spyke.infrastructure.ffvb.dto import FdmeRecord
from spyke.infrastructure.ffvb.parsers.fdme.base import FdmeParser

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FdmeSourceItem:
    """Locator for one archived FDME PDF on disk."""

    season_code: str
    entity_code: str
    match_code: str
    file_path: Path


@dataclass(frozen=True, slots=True)
class FdmeParseOutcome:
    """Result of parsing one batch of FDME PDFs."""

    records: dict[tuple[str, str, str], FdmeRecord]
    errors: list[tuple[str, str]]


def _parse_chunk(
    chunk: list[tuple[str, str, str, str]],
) -> tuple[list[tuple[tuple[str, str, str], FdmeRecord]], list[tuple[str, str]]]:
    """Worker entrypoint parsing a chunk of FDME PDFs using a single parser instance."""
    parser = FdmeParser()
    parsed: list[tuple[tuple[str, str, str], FdmeRecord]] = []
    errors: list[tuple[str, str]] = []
    for season_code, entity_code, match_code, path_str in chunk:
        try:
            season_obj = Season.from_code(season_code)
            rec = parser.parse_file(path_str, entity=entity_code, season=season_obj)
            if (
                entity_code.strip().upper() == "AALNV"
                and not rec.played
                and not rec.sets
                and not any(td.players for td in rec.team_data)
            ):
                continue
            key = (season_code, entity_code, rec.code or match_code)
            parsed.append((key, rec))
        except Exception as exc:
            errors.append((path_str, str(exc)))
    return parsed, errors


def parse_fdme_files_parallel(
    items: Sequence[FdmeSourceItem],
    *,
    workers: int | None = None,
    chunk_size: int = 80,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> FdmeParseOutcome:
    """Parse archived FDME PDF files concurrently across CPU cores."""
    total = len(items)
    if total == 0:
        return FdmeParseOutcome(records={}, errors=[])

    cpu_count = os.cpu_count() or 1
    effective_workers = workers if workers is not None else min(cpu_count, 8)

    serialized_items = [(item.season_code, item.entity_code, item.match_code, str(item.file_path)) for item in items]

    records: dict[tuple[str, str, str], FdmeRecord] = {}
    errors: list[tuple[str, str]] = []

    if effective_workers <= 1 or total < 40:
        parsed_list, err_list = _parse_chunk(serialized_items)
        for key, rec in parsed_list:
            records[key] = rec
        errors.extend(err_list)
        if on_chunk_done is not None:
            on_chunk_done(total, total)
        return FdmeParseOutcome(records=records, errors=errors)

    effective_chunk = max(16, min(chunk_size, (total + effective_workers - 1) // effective_workers))
    chunks = [serialized_items[i : i + effective_chunk] for i in range(0, total, effective_chunk)]

    completed = 0
    with ProcessPoolExecutor(max_workers=effective_workers) as executor:
        futures = {executor.submit(_parse_chunk, chunk): len(chunk) for chunk in chunks}
        for future in as_completed(futures):
            chunk_len = futures[future]
            parsed_list, err_list = future.result()
            for key, rec in parsed_list:
                records[key] = rec
            errors.extend(err_list)
            completed += chunk_len
            if on_chunk_done is not None:
                on_chunk_done(min(completed, total), total)

    return FdmeParseOutcome(records=records, errors=errors)
