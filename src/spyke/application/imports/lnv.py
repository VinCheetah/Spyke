"""Application service for acquiring, archiving, and syncing LNV professional match data."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from spyke.domain.enums import MatchStatus, RawDataCategory
from spyke.infrastructure.database.models.match import MatchModel
from spyke.infrastructure.ffvb.dto import MatchRecord
from spyke.infrastructure.lnv.dataproject import (
    LnvDataProjectClient,
    LnvMatchRef,
    LnvMatchReport,
    build_fdme_from_lnv_report,
    comp_group_from_code,
    match_ffvb_to_dataproject,
    merge_fdme_with_lnv_report,
)
from spyke.infrastructure.lnv.escoresheet import is_lnv_escoresheet_bytes
from spyke.infrastructure.sources.http import HttpDocument
from spyke.infrastructure.storage.models import ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LnvBatchSummary:
    """Telemetry returned by an LNV DataProject download/archive batch."""

    total_candidates: int = 0
    matched: int = 0
    already_archived: int = 0
    downloaded_reports: int = 0
    downloaded_escoresheets: int = 0
    missing_escoresheet_pdf: int = 0
    failed: int = 0
    unmatched_codes: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def _archive_params(season_code: str, match_code: str) -> dict[str, str]:
    return {
        "season": season_code,
        "entity_code": "AALNV",
        "competition": match_code[:3],
        "match_code": match_code,
    }


class LnvImportService:
    """Orchestrates DataProject discovery, matching, PDF/JSON download, and archiving."""

    def __init__(
        self,
        *,
        archive: ArchiveService,
        client: LnvDataProjectClient | None = None,
        match_concurrency: int = 6,
    ) -> None:
        self.archive = archive
        self.client = client or LnvDataProjectClient(concurrency=10)
        self._match_sem = asyncio.Semaphore(max(1, match_concurrency))

    def _is_fully_archived(self, season_code: str, match_code: str) -> bool:
        params = _archive_params(season_code, match_code)
        stats_entry = self.archive.get_entry(category=RawDataCategory.LNV_STATS, params=params)
        if stats_entry is None or stats_entry.status != ArchiveStatus.ARCHIVED:
            return False
        doc_stats = self.archive.load(category=RawDataCategory.LNV_STATS, params=params)
        if doc_stats is None:
            return False
        try:
            payload = json.loads(doc_stats.body.decode("utf-8"))
        except Exception:
            return False
        # If scoresheet PDF URL was recorded, require valid eScoresheet in FDME archive as well
        if payload.get("scoresheet_pdf_url"):
            fdme_doc = self.archive.load(category=RawDataCategory.FDME, params=params)
            if fdme_doc is None or not is_lnv_escoresheet_bytes(fdme_doc.body):
                return False
        return True

    async def download_for_match_specs(
        self,
        match_specs: Sequence[dict[str, Any]],
        *,
        force: bool = False,
        recent_only: bool = False,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> LnvBatchSummary:
        """Download and archive DataProject reports & eScoresheets for *match_specs*.

        Each spec dict requires ``code``, ``season``, ``scheduled_date``, ``home_name``, ``away_name``.
        """
        summary = LnvBatchSummary(total_candidates=len(match_specs))
        if not match_specs:
            return summary

        pending: list[dict[str, Any]] = []
        for spec in match_specs:
            if comp_group_from_code(spec["code"]) is None:
                continue
            if not force and self._is_fully_archived(spec["season"], spec["code"]):
                summary.already_archived += 1
                continue
            pending.append(spec)

        if not pending:
            return summary

        groups = tuple(sorted({g for spec in pending if (g := comp_group_from_code(spec["code"])) is not None}))
        refs_by_group, comps = await self.client.discover_index(
            include_groups=groups or ("F", "M1", "M2"),
            recent_only=recent_only,
        )
        pending_by_season: dict[str, list[dict[str, Any]]] = {}
        for spec in pending:
            pending_by_season.setdefault(spec["season"], []).append(spec)

        matched_by_sc: dict[tuple[str, str], LnvMatchRef] = {}
        for season_code, season_specs in pending_by_season.items():
            season_matched = match_ffvb_to_dataproject(season_specs, refs_by_group)
            for code, ref in season_matched.items():
                matched_by_sc[(season_code, code)] = ref
        summary.matched = len(matched_by_sc)

        needed_comps: dict[int, Any] = {}
        for ref in matched_by_sc.values():
            if ref.comp_id in comps:
                needed_comps[ref.comp_id] = comps[ref.comp_id]

        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as http_client:
            positions_by_team = await self.client.fetch_team_positions_map(http_client, needed_comps)

            work_items: list[tuple[dict[str, Any], LnvMatchRef]] = []
            for spec in pending:
                ref = matched_by_sc.get((spec["season"], spec["code"]))
                if ref is None:
                    summary.unmatched_codes.append(f"{spec['season']}/{spec['code']}")
                else:
                    work_items.append((spec, ref))

            total_work = len(work_items)
            done_work = 0

            async def _process_one(spec: dict[str, Any], ref: LnvMatchRef) -> None:
                nonlocal done_work
                code = spec["code"]
                season_code = spec["season"]
                params = _archive_params(season_code, code)
                try:
                    async with self._match_sem:
                        report, es_bytes = await self.client.fetch_full_match_payload(
                            http_client,
                            ref,
                            positions_by_team=positions_by_team,
                            fetch_play_by_play=True,
                            fetch_pdfs=True,
                        )
                        if not report.match_code:
                            report.match_code = code

                        json_bytes = json.dumps(report.to_dict(), ensure_ascii=False).encode("utf-8")
                        self.archive.save(
                            document=HttpDocument(
                                url=ref.url,
                                status_code=200,
                                content_type="application/json; charset=utf-8",
                                etag=None,
                                body=json_bytes,
                                params=params,
                            ),
                            category=RawDataCategory.LNV_STATS,
                            params=params,
                        )
                        summary.downloaded_reports += 1

                        if es_bytes and is_lnv_escoresheet_bytes(es_bytes):
                            self.archive.save(
                                document=HttpDocument(
                                    url=report.scoresheet_pdf_url or ref.url,
                                    status_code=200,
                                    content_type="application/pdf",
                                    etag=None,
                                    body=es_bytes,
                                    params=params,
                                ),
                                category=RawDataCategory.FDME,
                                params=params,
                            )
                            summary.downloaded_escoresheets += 1
                        else:
                            summary.missing_escoresheet_pdf += 1
                except Exception as exc:
                    summary.failed += 1
                    summary.errors.append((f"{season_code}/{code}", str(exc)))
                    logger.warning("LNV download failed for %s/%s: %s", season_code, code, exc)
                finally:
                    done_work += 1
                    if on_progress is not None:
                        on_progress(done_work, total_work, f"{season_code} {code}")

            await asyncio.gather(*[_process_one(spec, ref) for spec, ref in work_items])

        return summary

    async def download_for_match_records(
        self,
        matches: Sequence[MatchRecord],
        *,
        force: bool = False,
        recent_only: bool = False,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> LnvBatchSummary:
        """Download and archive LNV match reports/sheets from :class:`MatchRecord` entries."""
        specs: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for m in matches:
            if m.entity.strip().upper() != "AALNV":
                continue
            key = (m.season.code, m.code.strip())
            if key in seen:
                continue
            seen.add(key)
            specs.append(
                {
                    "code": m.code.strip(),
                    "season": m.season.code,
                    "scheduled_date": m.date,
                    "home_name": m.a_team or "",
                    "away_name": m.b_team or "",
                }
            )
        return await self.download_for_match_specs(
            specs,
            force=force,
            recent_only=recent_only,
            on_progress=on_progress,
        )

    async def download_from_database(
        self,
        session: Session,
        *,
        seasons: Sequence[str] | None = None,
        force: bool = False,
        recent_only: bool = False,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> LnvBatchSummary:
        """Query played/penalized AALNV matches in DB and fetch DataProject payloads."""
        stmt = (
            select(MatchModel)
            .options(
                selectinload(MatchModel.season),
                selectinload(MatchModel.organizer),
                selectinload(MatchModel.home_team),
                selectinload(MatchModel.away_team),
            )
            .where(
                MatchModel.status.in_([MatchStatus.PLAYED, MatchStatus.PENALTY, MatchStatus.FORFEIT]),
            )
        )
        rows = list(session.scalars(stmt).all())
        allowed_seasons = set(seasons) if seasons else None
        specs: list[dict[str, Any]] = []
        for m in rows:
            if m.organizer.code_ffvb != "AALNV":
                continue
            if allowed_seasons and m.season.code not in allowed_seasons:
                continue
            if comp_group_from_code(m.code) is None:
                continue
            specs.append(
                {
                    "code": m.code,
                    "season": m.season.code,
                    "scheduled_date": m.scheduled_date,
                    "home_name": m.home_team.name if m.home_team else "",
                    "away_name": m.away_team.name if m.away_team else "",
                }
            )
        return await self.download_for_match_specs(
            specs,
            force=force,
            recent_only=recent_only,
            on_progress=on_progress,
        )


def load_lnv_reports_from_archive(
    archive: ArchiveService,
    *,
    seasons: Sequence[str] | None = None,
) -> dict[tuple[str, str], LnvMatchReport]:
    """Load all archived ``LNV_STATS`` JSON payloads keyed by ``(season_code, match_code)``."""
    entries, _ = archive.list_entries(
        category=RawDataCategory.LNV_STATS,
        status=ArchiveStatus.ARCHIVED,
        limit=None,
    )
    allowed_seasons = set(seasons) if seasons else None
    reports: dict[tuple[str, str], LnvMatchReport] = {}
    for entry in entries:
        if not entry.season or not entry.match_code or not entry.file_path:
            continue
        if allowed_seasons and entry.season not in allowed_seasons:
            continue
        path = archive.resolve_path(entry.file_path)
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            reports[(entry.season, entry.match_code)] = LnvMatchReport.from_dict(payload)
        except Exception as exc:
            logger.warning("Failed to load LNV archive report %s: %s", entry.key, exc)
    return reports


def enrich_dataset_with_lnv_reports(
    dataset: Any,
    lnv_reports: dict[tuple[str, str], LnvMatchReport],
    *,
    is_played_fn: Callable[[MatchRecord], bool],
) -> None:
    """Attach DataProject reports to *dataset*, upgrading names and building fallback FDMEs."""
    if not lnv_reports:
        return
    comp_names_by_key = {
        (c.season_start, c.entity_code.upper(), p.code): f"{c.name} - {p.name}"
        for c in dataset.competitions
        for p in c.pools
    }
    cal_by_key = {
        (m.season.code, m.code): m
        for m in dataset.matches
        if m.entity.strip().upper() == "AALNV"
    }
    for (s_code, m_code), report in lnv_reports.items():
        dataset.lnv_reports[(s_code, m_code)] = report.to_dict()
        fdme_key = (s_code, "AALNV", m_code)
        if fdme_key in dataset.fdmes:
            dataset.fdmes[fdme_key] = merge_fdme_with_lnv_report(dataset.fdmes[fdme_key], report)
        else:
            cal_m = cal_by_key.get((s_code, m_code))
            if cal_m is not None and is_played_fn(cal_m):
                s_obj = cal_m.season
                comp_label = comp_names_by_key.get((s_obj.start_year, "AALNV", m_code[:3]))
                dataset.fdmes[fdme_key] = build_fdme_from_lnv_report(
                    report,
                    match_code=m_code,
                    season=s_obj,
                    match_date=cal_m.date,
                    match_time=cal_m.time,
                    competition_name=comp_label,
                )
