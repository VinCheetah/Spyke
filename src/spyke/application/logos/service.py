"""Application service orchestrating multi-source club logo enrichment and verification."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from spyke.application.logos.matcher import (
    ClubMatchInput,
    VolleyboxClubMatcher,
    VolleyboxMatchCandidate,
)
from spyke.config import settings
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    DatabaseFacetStateModel,
    PoolModel,
    TeamSeasonModel,
)
from spyke.infrastructure.logos.image_utils import (
    ImageMetadata,
    async_download_image,
    club_logos_dir,
    delete_club_logo_file,
    download_image_sync,
    inspect_image_bytes,
    process_logo_image,
    save_club_logo_file,
)
from spyke.infrastructure.logos.volleybox import VolleyboxClient, VolleyboxClubEntry
from spyke.infrastructure.logos.website_extractor import (
    DEFAULT_WEBSITE_HEADERS,
    WebsiteLogoCandidate,
    fetch_website_logos,
    normalize_club_website,
)
from spyke.infrastructure.storage.reference_cache import (
    ClubCacheEntry,
    ReferenceCacheStore,
    WebsiteProbeCacheEntry,
)

logger = logging.getLogger(__name__)

LogoSourceFilter = Literal["all", "volleybox", "website"]
LogoStatus = Literal["VERIFIED", "IMPROVABLE", "AUTO", "REVIEW", "REJECTED", "MISSING"]
PUBLIC_LOGO_STATUSES: tuple[str, ...] = ("VERIFIED", "IMPROVABLE", "AUTO")
LOCKED_LOGO_STATUSES: tuple[str, ...] = ("VERIFIED", "IMPROVABLE", "REJECTED")
ProgressCallback = Callable[[str, int, int, str], None]

_WEBSITE_CACHE_TTL_SECONDS = 14 * 86400


def _empty_int_dict() -> dict[str, int]:
    return {}


@dataclass(slots=True)
class LogoSyncReport:
    """Summary metrics produced by ``ClubLogoService.sync``."""

    source: str
    total_clubs: int = 0
    processed: int = 0
    auto_matched: int = 0
    needs_review: int = 0
    missing: int = 0
    skipped_locked: int = 0
    restored_from_cache: int = 0
    website_cache_hits: int = 0
    download_failures: int = 0
    duration_s: float = 0.0
    dry_run: bool = False
    by_source: dict[str, int] = field(default_factory=_empty_int_dict)


def _aspect_adjusted_website_score(cand: WebsiteLogoCandidate, meta: ImageMetadata) -> tuple[float, str]:
    score = cand.score
    notes: list[str] = [cand.reason]
    ratio = meta.aspect_ratio
    if ratio is not None and (ratio > 4.0 or ratio < 0.25):
        score = max(0.38, score - 0.25)
        notes.append(f"banner ratio {ratio:.1f}")
    if meta.width is not None and meta.height is not None and max(meta.width, meta.height) < 32:
        score = max(0.38, score - 0.20)
        notes.append(f"tiny {meta.width}x{meta.height}")
    if (
        meta.width is not None
        and meta.height is not None
        and min(meta.width, meta.height) >= 96
        and 0.55 <= (ratio or 1.0) <= 1.85
        and cand.kind
        in (
            "clubeo_logo",
            "sportsregions_logo",
            "kalisport_logo",
            "asptt_logo",
            "wp_custom_logo",
            "json_ld_logo",
            "img",
        )
    ):
        score = min(0.96, score + 0.03)
    return round(score, 3), ", ".join(notes)


def _serialize_vb_candidate(cand: VolleyboxMatchCandidate) -> dict[str, Any]:
    return {
        "source": "volleybox",
        "url": cand.entry.logo_url,
        "external_id": cand.entry.vb_id,
        "external_name": cand.entry.name,
        "external_city": cand.entry.city,
        "page_url": cand.entry.url,
        "confidence": cand.confidence,
        "reason": cand.reason,
        "kind": "volleybox",
    }


def _serialize_web_candidate(cand: WebsiteLogoCandidate, *, page_url: str | None) -> dict[str, Any]:
    return {
        "source": "website",
        "url": cand.url,
        "external_id": None,
        "external_name": None,
        "external_city": None,
        "page_url": page_url,
        "confidence": cand.score,
        "reason": cand.reason,
        "kind": cand.kind,
    }


def _club_model_to_cache_entry(club: ClubModel) -> ClubCacheEntry:
    return ClubCacheEntry(
        code_ffvb=club.code_ffvb,
        name=club.name,
        city=club.city,
        department=club.department,
        email=club.email,
        website=club.website,
        phone=club.phone,
        phones=list(club.phones or []),
        correspondent=club.correspondent,
        president=club.president,
        colors=list(club.colors or []),
        logo_path=club.logo_path,
        logo_url=club.logo_url,
        logo_source=club.logo_source,
        logo_status=club.logo_status,
        logo_confidence=club.logo_confidence,
        logo_match_reason=club.logo_match_reason,
        logo_external_id=club.logo_external_id,
        logo_external_name=club.logo_external_name,
        logo_width=club.logo_width,
        logo_height=club.logo_height,
        logo_mime=club.logo_mime,
        logo_candidates=list(club.logo_candidates or []),
        logo_updated_at=club.logo_updated_at.isoformat() if club.logo_updated_at else None,
    )


def _is_probe_fresh(entry: WebsiteProbeCacheEntry) -> bool:
    try:
        dt = datetime.fromisoformat(entry.updated_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - dt).total_seconds()
        return age <= _WEBSITE_CACHE_TTL_SECONDS
    except Exception:
        return False


class ClubLogoService:
    """Enrich FFVB clubs with logos from Volleybox & official websites and manage human verification."""

    def __init__(
        self,
        session: Session,
        *,
        data_dir: Path | None = None,
        archive_dir: Path | None = None,
        cache_store: ReferenceCacheStore | None = None,
    ) -> None:
        self.session = session
        self.data_dir = data_dir or settings.data_dir
        self.archive_dir = archive_dir or settings.archive_dir
        self.vb_client = VolleyboxClient(archive_dir=self.archive_dir)
        self.cache_store = ReferenceCacheStore.for_session(
            session,
            cache_store=cache_store,
            data_dir=data_dir,
        )

    def _sync_clubs_to_cache(self, clubs: list[ClubModel]) -> None:
        if not self.cache_store.enabled or not clubs:
            return
        self.cache_store.upsert_clubs([_club_model_to_cache_entry(c) for c in clubs], preserve_logo_state=False)

    def _restore_from_club_cache(self, clubs: list[ClubModel]) -> int:
        """Restore previously persisted logo decisions/files from ``club_cache`` onto unpopulated clubs."""
        if not self.cache_store.enabled or not clubs:
            return 0
        uninitialized = [c for c in clubs if c.logo_status is None]
        if not uninitialized:
            return 0
        cached = self.cache_store.get_clubs([c.code_ffvb for c in uninitialized])
        if not cached:
            return 0

        logos_dir = club_logos_dir(self.data_dir)
        restored = 0
        for club in uninitialized:
            entry = cached.get(club.code_ffvb)
            if entry is None or entry.logo_status is None:
                continue
            has_local_file = bool(entry.logo_path and (logos_dir / entry.logo_path).is_file())
            if entry.logo_status in ("VERIFIED", "IMPROVABLE", "AUTO", "REVIEW") and not has_local_file:
                # Metadata/candidates can still be restored, but clear missing file reference
                club.logo_candidates = list(entry.logo_candidates or [])
                continue
            club.logo_path = entry.logo_path if has_local_file else None
            club.logo_url = entry.logo_url
            club.logo_source = entry.logo_source
            club.logo_status = entry.logo_status
            club.logo_confidence = entry.logo_confidence
            club.logo_match_reason = entry.logo_match_reason
            club.logo_external_id = entry.logo_external_id
            club.logo_external_name = entry.logo_external_name
            club.logo_width = entry.logo_width
            club.logo_height = entry.logo_height
            club.logo_mime = entry.logo_mime
            club.logo_candidates = list(entry.logo_candidates or [])
            if entry.logo_updated_at:
                try:
                    club.logo_updated_at = datetime.fromisoformat(entry.logo_updated_at)
                except ValueError:
                    club.logo_updated_at = datetime.now(UTC)
            restored += 1
        return restored

    def _load_club_inputs(self, club_ids: list[int] | None = None) -> tuple[list[ClubModel], dict[int, ClubMatchInput]]:
        stmt = select(ClubModel).order_by(ClubModel.id)
        if club_ids is not None:
            stmt = stmt.where(ClubModel.id.in_(club_ids))
        clubs = list(self.session.scalars(stmt).all())

        ts_stmt = select(TeamSeasonModel.club_id, TeamSeasonModel.name).where(TeamSeasonModel.club_id.is_not(None))
        if club_ids is not None:
            ts_stmt = ts_stmt.where(TeamSeasonModel.club_id.in_(club_ids))
        team_names_by_club: dict[int, list[str]] = defaultdict(list)
        for cid, tname in self.session.execute(ts_stmt).all():
            if cid is not None and tname and tname not in team_names_by_club[cid]:
                team_names_by_club[cid].append(tname)

        inputs = {
            c.id: ClubMatchInput(
                club_id=c.id,
                code_ffvb=c.code_ffvb,
                name=c.name,
                city=c.city,
                department=c.department,
                website=c.website,
                team_names=tuple(team_names_by_club.get(c.id, ())),
            )
            for c in clubs
        }
        return clubs, inputs

    def _build_matcher(
        self, *, refresh: bool = False, entries: list[VolleyboxClubEntry] | None = None
    ) -> VolleyboxClubMatcher:
        vb_entries = entries if entries is not None else self.vb_client.load_french_clubs(refresh=refresh)
        details = self.vb_client.load_detail_cache()
        return VolleyboxClubMatcher(vb_entries, details_by_url=details)

    async def _probe_websites_and_download(
        self,
        clubs_to_process: list[ClubModel],
        vb_results: dict[int, tuple[str, list[VolleyboxMatchCandidate]]],
        *,
        use_website: bool,
        download_images: bool,
        refresh: bool = False,
        concurrency: int = 20,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[dict[int, dict[str, Any]], int]:
        sem = asyncio.Semaphore(concurrency)
        limits = httpx.Limits(max_connections=concurrency + 10, max_keepalive_connections=concurrency)
        timeout = httpx.Timeout(connect=6.0, read=12.0, write=5.0, pool=5.0)
        outcomes: dict[int, dict[str, Any]] = {}

        # Load cached website probe results upfront
        cached_probes: dict[str, WebsiteProbeCacheEntry] = {}
        if use_website and not refresh and self.cache_store.enabled:
            norm_urls = [u for c in clubs_to_process if (u := normalize_club_website(c.website))]
            cached_probes = self.cache_store.get_website_probes(norm_urls)

        probe_updates: list[WebsiteProbeCacheEntry] = []
        website_cache_hits = 0
        total_clubs = len(clubs_to_process)
        completed_clubs = 0

        async with httpx.AsyncClient(
            headers=DEFAULT_WEBSITE_HEADERS,
            follow_redirects=True,
            timeout=timeout,
            limits=limits,
        ) as client:

            async def handle_one(club: ClubModel) -> tuple[int, dict[str, Any]]:
                nonlocal website_cache_hits
                async with sem:
                    vb_hint, vb_cands = vb_results.get(club.id, ("MISSING", []))
                    web_page_url: str | None = None
                    web_cands: list[WebsiteLogoCandidate] = []
                    norm_site = normalize_club_website(club.website) if use_website else None
                    if norm_site:
                        cached_p = cached_probes.get(norm_site)
                        if cached_p is not None and _is_probe_fresh(cached_p):
                            website_cache_hits += 1
                            web_page_url = cached_p.resolved_page_url
                            web_cands = [
                                WebsiteLogoCandidate(
                                    url=str(item["url"]),
                                    score=float(item.get("score", 0.5)),
                                    kind=str(item.get("kind", "img")),
                                    reason=str(item.get("reason", "cached")),
                                )
                                for item in cached_p.candidates
                                if item.get("url")
                            ]
                        else:
                            web_page_url, web_cands = await fetch_website_logos(
                                club.website, club.name, client, club_city=club.city
                            )
                            probe_updates.append(
                                WebsiteProbeCacheEntry(
                                    website_url=norm_site,
                                    resolved_page_url=web_page_url,
                                    status="OK" if web_cands else "EMPTY",
                                    candidates=[
                                        {
                                            "url": wc.url,
                                            "score": wc.score,
                                            "kind": wc.kind,
                                            "reason": wc.reason,
                                        }
                                        for wc in web_cands[:8]
                                    ],
                                )
                            )

                    combined: list[dict[str, Any]] = [_serialize_vb_candidate(c) for c in vb_cands]
                    for wc in web_cands:
                        combined.append(_serialize_web_candidate(wc, page_url=web_page_url))

                    chosen: dict[str, Any] | None = None
                    chosen_status: str = "MISSING"
                    downloaded_bytes: bytes | None = None
                    downloaded_meta: ImageMetadata | None = None

                    # Priority 1: Volleybox AUTO match
                    if vb_hint == "AUTO" and vb_cands:
                        cand_dict = _serialize_vb_candidate(vb_cands[0])
                        if download_images:
                            dl = await async_download_image(client, cand_dict["url"])
                            if dl is not None:
                                downloaded_bytes, downloaded_meta = dl
                                chosen = cand_dict
                                chosen_status = "AUTO"
                        else:
                            chosen = cand_dict
                            chosen_status = "AUTO"

                    # Priority 2: High-confidence official website logo (when VB isn't AUTO)
                    if chosen is None and web_cands:
                        best_web: tuple[float, dict[str, Any], bytes | None, ImageMetadata | None] | None = None
                        for wc in web_cands[:5]:
                            cand_dict = _serialize_web_candidate(wc, page_url=web_page_url)
                            if download_images:
                                dl = await async_download_image(client, wc.url)
                                if dl is None:
                                    continue
                                raw_bytes, meta = dl
                                adj_score, adj_reason = _aspect_adjusted_website_score(wc, meta)
                                cand_dict["confidence"] = adj_score
                                cand_dict["reason"] = adj_reason
                                for item in combined:
                                    if item["source"] == "website" and item["url"] == wc.url:
                                        item["confidence"] = adj_score
                                        item["reason"] = adj_reason
                                if best_web is None or adj_score > best_web[0]:
                                    best_web = (adj_score, cand_dict, raw_bytes, meta)
                                # Stop early on a very strong square/crest candidate
                                if adj_score >= 0.92:
                                    break
                            else:
                                if best_web is None or wc.score > best_web[0]:
                                    best_web = (wc.score, cand_dict, None, None)
                                if wc.score >= 0.92:
                                    break

                        if best_web is not None:
                            top_score, top_cand, top_bytes, top_meta = best_web
                            is_auto = top_score >= 0.90 or (top_score >= 0.88 and vb_hint != "REVIEW")
                            chosen = top_cand
                            chosen_status = "AUTO" if is_auto else "REVIEW"
                            downloaded_bytes, downloaded_meta = top_bytes, top_meta

                    # Priority 3: Volleybox REVIEW candidate (preferred over weak website candidate)
                    if vb_hint == "REVIEW" and vb_cands and chosen_status != "AUTO":
                        vb_top = _serialize_vb_candidate(vb_cands[0])
                        if chosen is None or vb_top["confidence"] >= float(chosen.get("confidence", 0.0)):
                            if download_images:
                                dl = await async_download_image(client, vb_top["url"])
                                if dl is not None:
                                    downloaded_bytes, downloaded_meta = dl
                                    chosen = vb_top
                                    chosen_status = "REVIEW"
                            else:
                                chosen = vb_top
                                chosen_status = "REVIEW"

                    combined.sort(key=lambda x: -float(x.get("confidence") or 0.0))

                    return club.id, {
                        "status": chosen_status,
                        "chosen": chosen,
                        "candidates": combined[:8],
                        "bytes": downloaded_bytes,
                        "meta": downloaded_meta,
                        "had_candidates": bool(combined),
                    }

            if on_progress is not None and total_clubs > 0:
                on_progress("probe_and_download", 0, total_clubs, "sites web & téléchargements")
            tasks = [asyncio.create_task(handle_one(c)) for c in clubs_to_process]
            for fut in asyncio.as_completed(tasks):
                cid, res = await fut
                outcomes[cid] = res
                completed_clubs += 1
                if on_progress is not None:
                    on_progress("probe_and_download", completed_clubs, total_clubs, f"{completed_clubs}/{total_clubs}")

        if probe_updates and self.cache_store.enabled:
            self.cache_store.upsert_website_probes(probe_updates)

        return outcomes, website_cache_hits

    def sync(
        self,
        *,
        source: LogoSourceFilter = "all",
        limit: int | None = None,
        refresh: bool = False,
        fetch_details: bool = True,
        only_missing: bool = False,
        force_verified: bool = False,
        dry_run: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> LogoSyncReport:
        """Run the multi-source club logo enrichment pipeline and persist results."""
        t0 = time.perf_counter()
        use_vb = source in ("all", "volleybox")
        use_web = source in ("all", "website")

        def _emit(phase: str, done: int, total: int, detail: str = "") -> None:
            if on_progress is not None:
                on_progress(phase, done, total, detail)

        clubs, club_inputs = self._load_club_inputs()
        report = LogoSyncReport(source=source, total_clubs=len(clubs), dry_run=dry_run)

        # Backfill auxiliary cache with any already-set DB statuses, then restore missing ones from cache
        if self.cache_store.enabled:
            already_set = [c for c in clubs if c.logo_status is not None]
            if already_set:
                self._sync_clubs_to_cache(already_set)
            if not dry_run:
                _emit("cache_restore", 0, len(clubs), "restauration cache clubs")
                report.restored_from_cache = self._restore_from_club_cache(clubs)
                _emit(
                    "cache_restore",
                    len(clubs),
                    len(clubs),
                    f"{report.restored_from_cache} restauré(s)",
                )

        eligible: list[ClubModel] = []
        for c in clubs:
            if not force_verified and c.logo_status in LOCKED_LOGO_STATUSES:
                report.skipped_locked += 1
                continue
            if only_missing and c.logo_status in ("AUTO", "VERIFIED", "IMPROVABLE", "REVIEW"):
                report.skipped_locked += 1
                continue
            eligible.append(c)

        if limit is not None:
            eligible = eligible[:limit]
        report.processed = len(eligible)

        vb_results: dict[int, tuple[str, list[VolleyboxMatchCandidate]]] = {}
        if use_vb and eligible:
            _emit("volleybox_match", 0, len(eligible), "index Volleybox")
            entries = self.vb_client.load_french_clubs(refresh=refresh)
            matcher = self._build_matcher(entries=entries)
            for idx, c in enumerate(eligible, start=1):
                vb_results[c.id] = matcher.match_club(club_inputs[c.id])
                if idx % 200 == 0 or idx == len(eligible):
                    _emit("volleybox_match", idx, len(eligible), c.name[:32])

            if fetch_details:
                detail_urls: list[str] = []
                for c in eligible:
                    hint, cands = vb_results[c.id]
                    if hint == "REVIEW" and normalize_club_website(c.website):
                        for cand in cands[:2]:
                            detail_urls.append(cand.entry.url)
                if detail_urls:
                    unique_urls = list(dict.fromkeys(detail_urls))
                    _emit("volleybox_details", 0, len(unique_urls), f"{len(unique_urls)} fiches Volleybox")
                    updated_details = self.vb_client.fetch_club_details(unique_urls, refresh=refresh)
                    _emit("volleybox_details", len(unique_urls), len(unique_urls), "terminé")
                    matcher = VolleyboxClubMatcher(entries, details_by_url=updated_details)
                    for c in eligible:
                        vb_results[c.id] = matcher.match_club(club_inputs[c.id])

        outcomes, website_cache_hits = asyncio.run(
            self._probe_websites_and_download(
                eligible,
                vb_results,
                use_website=use_web,
                download_images=not dry_run,
                refresh=refresh,
                on_progress=on_progress,
            )
        )
        report.website_cache_hits = website_cache_hits

        by_src: Counter[str] = Counter()
        now = datetime.now(UTC)

        for c in eligible:
            res = outcomes[c.id]
            status: str = res["status"]
            chosen: dict[str, Any] | None = res["chosen"]
            candidates: list[dict[str, Any]] = res["candidates"]
            raw_bytes: bytes | None = res["bytes"]
            meta: ImageMetadata | None = res["meta"]

            if status == "AUTO":
                report.auto_matched += 1
                if chosen:
                    by_src[str(chosen["source"])] += 1
            elif status == "REVIEW":
                report.needs_review += 1
                if chosen:
                    by_src[str(chosen["source"])] += 1
            else:
                report.missing += 1
                if res["had_candidates"]:
                    report.download_failures += 1

            if dry_run:
                continue

            c.logo_candidates = candidates
            c.logo_updated_at = now
            if chosen is not None and raw_bytes is not None and meta is not None:
                self._persist_processed_logo(
                    c,
                    raw_bytes=raw_bytes,
                    meta=meta,
                    chosen=chosen,
                    status=status,
                    remove_bg=True,
                    now=now,
                )
            else:
                self._clear_club_logo(c, status="MISSING", reason=None, now=now)

        report.duration_s = round(time.perf_counter() - t0, 3)
        report.by_source = dict(by_src)

        if not dry_run:
            self._sync_clubs_to_cache(eligible)
            self._update_logos_facet_state(clubs, report)
            self.session.commit()

        return report

    def _update_logos_facet_state(self, all_clubs: list[ClubModel], report: LogoSyncReport) -> None:
        total = len(all_clubs)
        with_file = sum(1 for c in all_clubs if c.logo_path is not None)
        pending = sum(1 for c in all_clubs if c.logo_status is None)
        cov = round((with_file / total) * 100.0, 2) if total > 0 else 0.0
        now = datetime.now(UTC)
        details: dict[str, Any] = {
            "source": report.source,
            "processed": report.processed,
            "auto_matched": report.auto_matched,
            "needs_review": report.needs_review,
            "missing": report.missing,
            "skipped_locked": report.skipped_locked,
            "restored_from_cache": report.restored_from_cache,
            "website_cache_hits": report.website_cache_hits,
            "by_source": dict(report.by_source),
        }
        status_str = "EMPTY" if total == 0 else ("READY" if pending == 0 else "PARTIAL")
        stmt = sqlite_insert(DatabaseFacetStateModel).values(
            facet="logos",
            status=status_str,
            last_run_at=now,
            duration_s=report.duration_s,
            items_total=total,
            items_covered=with_file,
            coverage_pct=cov,
            version="2026.2",
            details=details,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["facet"],
            set_={
                "status": status_str,
                "last_run_at": now,
                "duration_s": report.duration_s,
                "items_total": total,
                "items_covered": with_file,
                "coverage_pct": cov,
                "version": "2026.2",
                "details": details,
            },
        )
        self.session.execute(stmt)

    def test_club(self, query_or_id: str, *, live: bool = True) -> list[dict[str, Any]]:
        """Dry-run logo matching & extraction on clubs matching an ID, FFVB code, or name."""
        q = query_or_id.strip()
        stmt = select(ClubModel)
        if q.isdigit():
            clubs = list(
                self.session.scalars(stmt.where((ClubModel.id == int(q)) | (ClubModel.code_ffvb == q.zfill(7)))).all()
            )
            if not clubs:
                clubs = list(self.session.scalars(stmt.where(ClubModel.code_ffvb == q)).all())
        else:
            like = f"%{q}%"
            clubs = list(
                self.session.scalars(
                    stmt.where(ClubModel.name.ilike(like) | ClubModel.city.ilike(like)).limit(10)
                ).all()
            )

        if not clubs:
            return []

        club_ids = [c.id for c in clubs]
        clubs, inputs = self._load_club_inputs(club_ids)
        matcher = self._build_matcher(refresh=False)
        vb_results = {c.id: matcher.match_club(inputs[c.id]) for c in clubs}
        outcomes, _ = asyncio.run(
            self._probe_websites_and_download(
                clubs,
                vb_results,
                use_website=live,
                download_images=live,
            )
        )

        out: list[dict[str, Any]] = []
        for c in clubs:
            res = outcomes[c.id]
            meta: ImageMetadata | None = res["meta"]
            out.append(
                {
                    "club_id": c.id,
                    "code_ffvb": c.code_ffvb,
                    "name": c.name,
                    "city": c.city,
                    "department": c.department,
                    "website": c.website,
                    "current_status": c.logo_status,
                    "predicted_status": res["status"],
                    "chosen": res["chosen"],
                    "image_meta": (
                        {
                            "mime": meta.mime,
                            "width": meta.width,
                            "height": meta.height,
                            "size_bytes": meta.size_bytes,
                        }
                        if meta is not None
                        else None
                    ),
                    "candidates": res["candidates"],
                }
            )
        return out

    def _persist_processed_logo(
        self,
        club: ClubModel,
        *,
        raw_bytes: bytes,
        meta: ImageMetadata,
        chosen: dict[str, Any],
        status: str,
        remove_bg: bool = True,
        now: datetime | None = None,
    ) -> None:
        proc_bytes, proc_meta = process_logo_image(raw_bytes, meta, remove_bg=remove_bg)
        filename = save_club_logo_file(club.code_ffvb, proc_bytes, proc_meta, data_dir=self.data_dir)
        club.logo_path = filename
        club.logo_url = str(chosen["url"]) if chosen.get("url") else None
        club.logo_source = str(chosen.get("source") or "manual")
        club.logo_status = status
        club.logo_confidence = float(chosen["confidence"]) if chosen.get("confidence") is not None else 1.0
        club.logo_match_reason = str(chosen.get("reason") or "human selection")[:255]
        club.logo_external_id = str(chosen["external_id"]) if chosen.get("external_id") else None
        club.logo_external_name = str(chosen["external_name"])[:255] if chosen.get("external_name") else None
        club.logo_width = proc_meta.width
        club.logo_height = proc_meta.height
        club.logo_mime = proc_meta.mime
        club.logo_updated_at = now or datetime.now(UTC)

    def _clear_club_logo(
        self,
        club: ClubModel,
        *,
        status: str,
        reason: str | None,
        now: datetime | None = None,
    ) -> None:
        delete_club_logo_file(club.code_ffvb, data_dir=self.data_dir)
        club.logo_path = None
        club.logo_url = None
        club.logo_source = None
        club.logo_status = status
        club.logo_confidence = None
        club.logo_match_reason = reason[:255] if reason else None
        club.logo_external_id = None
        club.logo_external_name = None
        club.logo_width = None
        club.logo_height = None
        club.logo_mime = None
        club.logo_updated_at = now or datetime.now(UTC)

    def _apply_candidate_download(
        self,
        club: ClubModel,
        cand: dict[str, Any],
        status: str,
        *,
        remove_bg: bool = True,
    ) -> ClubModel:
        dl = download_image_sync(str(cand["url"]))
        if dl is None:
            raise ValueError(f"Impossible de télécharger ou valider l'image : {cand['url']}")
        raw_bytes, meta = dl
        self._persist_processed_logo(
            club,
            raw_bytes=raw_bytes,
            meta=meta,
            chosen=cand,
            status=status,
            remove_bg=remove_bg,
        )
        self._sync_clubs_to_cache([club])
        self.session.commit()
        return club

    def verify_club(
        self,
        club_id: int,
        *,
        status: Literal["VERIFIED", "IMPROVABLE", "REVIEW"] = "VERIFIED",
        note: str | None = None,
    ) -> ClubModel:
        """Set human verification status (``VERIFIED``, ``IMPROVABLE``, or ``REVIEW``) for a club's active logo."""
        if status not in ("VERIFIED", "IMPROVABLE", "REVIEW"):
            raise ValueError(f"Statut de vérification invalide : {status}")
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")
        reason_override = note.strip()[:255] if note and note.strip() else None
        if not club.logo_path and club.logo_url:
            return self._apply_candidate_download(
                club,
                {
                    "url": club.logo_url,
                    "source": club.logo_source or "manual",
                    "confidence": 1.0,
                    "reason": reason_override or club.logo_match_reason or status.lower(),
                    "external_id": club.logo_external_id,
                    "external_name": club.logo_external_name,
                },
                status,
            )
        if not club.logo_path:
            raise ValueError("Ce club n'a aucun logo actif à valider.")
        club.logo_status = status
        if reason_override:
            club.logo_match_reason = reason_override
        club.logo_updated_at = datetime.now(UTC)
        self._sync_clubs_to_cache([club])
        self.session.commit()
        return club

    def reject_club(self, club_id: int, *, note: str | None = None) -> ClubModel:
        """Reject the proposed logo for a club and remove its active cached image."""
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")
        reason = note.strip() if note and note.strip() else "rejected by reviewer"
        self._clear_club_logo(club, status="REJECTED", reason=reason)
        self._sync_clubs_to_cache([club])
        self.session.commit()
        return club

    def select_candidate(
        self,
        club_id: int,
        candidate_index: int,
        *,
        status: Literal["VERIFIED", "IMPROVABLE", "REVIEW"] = "VERIFIED",
        remove_bg: bool = True,
    ) -> ClubModel:
        """Select a specific candidate from ``club.logo_candidates``, download & process it, and set status."""
        if status not in ("VERIFIED", "IMPROVABLE", "REVIEW"):
            raise ValueError(f"Statut cible invalide : {status}")
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")
        cands = list(club.logo_candidates or [])
        if candidate_index < 0 or candidate_index >= len(cands):
            raise IndexError(f"Candidat #{candidate_index} hors limites")
        chosen = dict(cands[candidate_index])
        return self._apply_candidate_download(club, chosen, status, remove_bg=remove_bg)

    def set_custom_url(
        self,
        club_id: int,
        image_url: str,
        *,
        status: Literal["VERIFIED", "IMPROVABLE", "REVIEW"] = "VERIFIED",
        remove_bg: bool = True,
    ) -> ClubModel:
        """Fetch, validate, process, cache, and verify a custom logo URL supplied by a reviewer."""
        if status not in ("VERIFIED", "IMPROVABLE", "REVIEW"):
            raise ValueError(f"Statut cible invalide : {status}")
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")
        clean_url = image_url.strip()
        if not clean_url.startswith(("http://", "https://")):
            raise ValueError("L'URL doit commencer par http:// ou https://")
        cand = {
            "source": "manual",
            "url": clean_url,
            "external_id": None,
            "external_name": None,
            "external_city": None,
            "page_url": None,
            "confidence": 1.0,
            "reason": "manual URL",
            "kind": "manual",
        }
        updated = self._apply_candidate_download(club, cand, status, remove_bg=remove_bg)
        existing = [c for c in (updated.logo_candidates or []) if c.get("url") != clean_url]
        updated.logo_candidates = [cand, *existing][:8]
        self._sync_clubs_to_cache([updated])
        self.session.commit()
        return updated

    def set_uploaded_image(
        self,
        club_id: int,
        data: bytes,
        filename: str = "upload.png",
        *,
        status: Literal["VERIFIED", "IMPROVABLE"] = "VERIFIED",
        remove_bg: bool = True,
    ) -> ClubModel:
        """Validate, process, cache, and save an image uploaded or pasted by a reviewer."""
        if status not in ("VERIFIED", "IMPROVABLE"):
            raise ValueError(f"Statut cible invalide : {status}")
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")
        meta = inspect_image_bytes(data)
        if meta is None:
            raise ValueError("Fichier image invalide, corrompu ou dimensions insuffisantes.")
        cand = {
            "source": "manual",
            "url": None,
            "external_id": None,
            "external_name": None,
            "external_city": None,
            "page_url": None,
            "confidence": 1.0,
            "reason": f"upload: {filename}"[:255],
            "kind": "upload",
        }
        self._persist_processed_logo(
            club,
            raw_bytes=data,
            meta=meta,
            chosen=cand,
            status=status,
            remove_bg=remove_bg,
        )
        self._sync_clubs_to_cache([club])
        self.session.commit()
        return club

    def toggle_background_removal(self, club_id: int, *, remove_bg: bool) -> ClubModel:
        """Re-apply or revert automatic background removal for a club's active logo."""
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")

        raw_bytes: bytes | None = None
        meta: ImageMetadata | None = None
        if club.logo_url and club.logo_url.startswith(("http://", "https://")):
            dl = download_image_sync(club.logo_url)
            if dl is not None:
                raw_bytes, meta = dl

        if raw_bytes is None or meta is None:
            if not remove_bg:
                raise ValueError("Impossible de restaurer l'original : aucune URL source téléchargeable.")
            if not club.logo_path:
                raise ValueError("Aucun logo actif à traiter.")
            local_file = club_logos_dir(self.data_dir) / club.logo_path
            if not local_file.is_file():
                raise ValueError("Fichier logo local introuvable.")
            raw_bytes = local_file.read_bytes()
            meta = inspect_image_bytes(raw_bytes, club.logo_mime)
            if meta is None:
                raise ValueError("Impossible de lire le fichier logo local.")

        chosen = {
            "url": club.logo_url,
            "source": club.logo_source or "manual",
            "confidence": club.logo_confidence if club.logo_confidence is not None else 1.0,
            "reason": club.logo_match_reason or "reprocessed",
            "external_id": club.logo_external_id,
            "external_name": club.logo_external_name,
        }
        self._persist_processed_logo(
            club,
            raw_bytes=raw_bytes,
            meta=meta,
            chosen=chosen,
            status=club.logo_status or "REVIEW",
            remove_bg=remove_bg,
        )
        self._sync_clubs_to_cache([club])
        self.session.commit()
        return club

    def optimize_existing_logos(self, *, remove_bg: bool = True, limit: int | None = None) -> dict[str, int]:
        """Optimize (resize, trim, optional bg-removal) all already-downloaded club logos on disk."""
        stmt = select(ClubModel).where(ClubModel.logo_path.is_not(None)).order_by(ClubModel.id)
        if limit is not None:
            stmt = stmt.limit(limit)
        clubs = list(self.session.scalars(stmt).all())
        logos_dir = club_logos_dir(self.data_dir)
        processed = 0
        bytes_before = 0
        bytes_after = 0
        alpha_count = 0
        updated: list[ClubModel] = []
        now = datetime.now(UTC)

        for club in clubs:
            if not club.logo_path:
                continue
            fpath = logos_dir / club.logo_path
            if not fpath.is_file():
                continue
            raw = fpath.read_bytes()
            meta = inspect_image_bytes(raw, club.logo_mime)
            if meta is None:
                continue
            proc_bytes, proc_meta = process_logo_image(raw, meta, remove_bg=remove_bg)
            bytes_before += len(raw)
            bytes_after += len(proc_bytes)
            if proc_meta.has_alpha:
                alpha_count += 1
            new_name = save_club_logo_file(club.code_ffvb, proc_bytes, proc_meta, data_dir=self.data_dir)
            club.logo_path = new_name
            club.logo_width = proc_meta.width
            club.logo_height = proc_meta.height
            club.logo_mime = proc_meta.mime
            club.logo_updated_at = now
            processed += 1
            updated.append(club)

        if updated:
            self._sync_clubs_to_cache(updated)
            self.session.commit()
        return {
            "processed": processed,
            "bytes_before": bytes_before,
            "bytes_after": bytes_after,
            "alpha_count": alpha_count,
        }

    def reprobe_club(self, club_id: int) -> ClubModel:
        """Re-run live Volleybox + website matching for one club and refresh its candidates."""
        club = self.session.get(ClubModel, club_id)
        if club is None:
            raise KeyError(f"Club {club_id} introuvable")
        clubs, inputs = self._load_club_inputs([club_id])
        matcher = self._build_matcher(refresh=False)
        vb_results = {club.id: matcher.match_club(inputs[club.id])}
        hint, cands = vb_results[club.id]
        if hint == "REVIEW" and normalize_club_website(club.website):
            detail_urls = [c.entry.url for c in cands[:2]]
            if detail_urls:
                details = self.vb_client.fetch_club_details(detail_urls, refresh=False)
                entries = self.vb_client.load_french_clubs(refresh=False)
                matcher = VolleyboxClubMatcher(entries, details_by_url=details)
                vb_results[club.id] = matcher.match_club(inputs[club.id])

        outcomes, _ = asyncio.run(
            self._probe_websites_and_download(
                clubs,
                vb_results,
                use_website=True,
                download_images=True,
                refresh=True,
            )
        )
        res = outcomes[club.id]
        club.logo_candidates = res["candidates"]
        now = datetime.now(UTC)
        club.logo_updated_at = now
        chosen = res["chosen"]
        raw_bytes = res["bytes"]
        meta = res["meta"]
        if chosen is not None and raw_bytes is not None and meta is not None:
            self._persist_processed_logo(
                club,
                raw_bytes=raw_bytes,
                meta=meta,
                chosen=chosen,
                status=str(res["status"]),
                remove_bg=True,
                now=now,
            )
        else:
            self._clear_club_logo(club, status="MISSING", reason=None, now=now)
        self._sync_clubs_to_cache([club])
        self.session.commit()
        return club

    def status_summary(self) -> dict[str, Any]:
        """Compute coverage statistics by status, source, and highest competition echelon."""
        clubs = list(self.session.scalars(select(ClubModel)).all())
        by_status: Counter[str] = Counter()
        by_source: Counter[str] = Counter()
        for c in clubs:
            by_status[c.logo_status or "MISSING"] += 1
            if c.logo_source:
                by_source[c.logo_source] += 1

        echelon_rows = self.session.execute(
            select(TeamSeasonModel.club_id, CompetitionModel.echelon)
            .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
            .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
            .where(TeamSeasonModel.club_id.is_not(None))
        ).all()
        club_echelons: dict[int, set[str]] = defaultdict(set)
        for cid, ech in echelon_rows:
            if cid is not None:
                club_echelons[cid].add(ech.value)

        rank = {"NATIONAL": 3, "REGIONAL": 2, "DEPARTEMENTAL": 1}
        by_echelon: dict[str, dict[str, int]] = {}
        for c in clubs:
            echelons = club_echelons.get(c.id, set())
            highest = max(echelons, key=lambda e: rank.get(e, 0)) if echelons else "SANS_COMPETITION"
            bucket = by_echelon.setdefault(
                highest, {"total": 0, "with_logo": 0, "verified": 0, "improvable": 0, "auto": 0, "review": 0}
            )
            bucket["total"] += 1
            st = c.logo_status or "MISSING"
            if st in PUBLIC_LOGO_STATUSES:
                bucket["with_logo"] += 1
            if st == "VERIFIED":
                bucket["verified"] += 1
            elif st == "IMPROVABLE":
                bucket["improvable"] += 1
            elif st == "AUTO":
                bucket["auto"] += 1
            elif st == "REVIEW":
                bucket["review"] += 1

        return {
            "total_clubs": len(clubs),
            "by_status": dict(by_status),
            "by_source": dict(by_source),
            "by_echelon": by_echelon,
            "cache": self.cache_store.stats(),
        }
