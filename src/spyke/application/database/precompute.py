"""Persistence manager for precomputed heavy global analytics snapshots."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from spyke.application.statistics.engine import STATISTICS_VERSION
from spyke.infrastructure.database.models.models import (
    DatabaseFacetStateModel,
    PrecomputedAnalyticsModel,
)


@dataclass(slots=True)
class PrecomputeReport:
    """Summary returned by ``PrecomputeService.precompute_all``."""

    snapshots_written: int
    keys: list[str]
    duration_s: float
    timings_ms: dict[str, float] = field(default_factory=lambda: dict[str, float]())


class PrecomputeService:
    """Read/write-through manager for ``precomputed_analytics`` UI snapshots."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_cached(self, cache_key: str) -> dict[str, Any] | None:
        """Return cached snapshot payload if present and matching the current statistics version."""
        row = self.session.execute(
            select(PrecomputedAnalyticsModel.payload, PrecomputedAnalyticsModel.statistics_version).where(
                PrecomputedAnalyticsModel.cache_key == cache_key
            )
        ).first()
        if row is None:
            return None
        payload, stats_ver = row
        if stats_ver != STATISTICS_VERSION:
            return None
        return dict(payload)

    def set_cached(
        self,
        *,
        cache_key: str,
        category: str,
        payload: dict[str, Any],
        duration_ms: float = 0.0,
    ) -> None:
        """Upsert a precomputed analytics snapshot."""
        now = datetime.now(UTC)
        stmt = sqlite_insert(PrecomputedAnalyticsModel).values(
            cache_key=cache_key,
            category=category,
            payload=payload,
            statistics_version=STATISTICS_VERSION,
            duration_ms=round(duration_ms, 2),
            computed_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["cache_key"],
            set_={
                "category": category,
                "payload": payload,
                "statistics_version": STATISTICS_VERSION,
                "duration_ms": round(duration_ms, 2),
                "computed_at": now,
            },
        )
        self.session.execute(stmt)

    def invalidate_all(self) -> int:
        """Clear all precomputed snapshots and mark the global_analytics facet STALE."""
        prev_count = int(self.session.scalar(select(func.count()).select_from(PrecomputedAnalyticsModel)) or 0)
        self.session.execute(delete(PrecomputedAnalyticsModel))
        now = datetime.now(UTC)
        stmt = sqlite_insert(DatabaseFacetStateModel).values(
            facet="global_analytics",
            status="STALE",
            last_run_at=now,
            duration_s=None,
            items_total=7,
            items_covered=0,
            coverage_pct=0.0,
            version=STATISTICS_VERSION,
            details={"reason": "invalidated"},
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["facet"],
            set_={
                "status": "STALE",
                "items_covered": 0,
                "coverage_pct": 0.0,
                "version": STATISTICS_VERSION,
                "details": {"reason": "invalidated"},
            },
        )
        self.session.execute(stmt)
        return prev_count

    def precompute_all(
        self,
        *,
        on_progress: Callable[[str, int, int, str], None] | None = None,
    ) -> PrecomputeReport:
        """Compute and persist all heavy default Web UI analytics views."""
        from spyke.web.analytics import compute_france_overview, compute_home_showcase, compute_notable_records
        from spyke.web.common import compute_filter_options

        t_start = time.perf_counter()
        tasks: list[tuple[str, str, Callable[[], dict[str, Any]]]] = [
            ("filters:default", "filters", lambda: compute_filter_options(self.session)),
            ("home:default", "home", lambda: compute_home_showcase(self.session)),
            ("france:default", "france", lambda: compute_france_overview(self.session)),
            (
                "records:players:default",
                "records",
                lambda: compute_notable_records(self.session, entity_type="players"),
            ),
            (
                "records:teams:default",
                "records",
                lambda: compute_notable_records(self.session, entity_type="teams"),
            ),
            (
                "records:clubs:default",
                "records",
                lambda: compute_notable_records(self.session, entity_type="clubs"),
            ),
            (
                "records:matches:default",
                "records",
                lambda: compute_notable_records(self.session, entity_type="matches"),
            ),
        ]

        timings_ms: dict[str, float] = {}
        written_keys: list[str] = []
        total_tasks = len(tasks)
        for idx, (cache_key, category, compute_fn) in enumerate(tasks):
            if on_progress is not None:
                on_progress("precompute", idx, total_tasks, f"calcul {cache_key}...")
            t0 = time.perf_counter()
            payload = compute_fn()
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.set_cached(
                cache_key=cache_key,
                category=category,
                payload=payload,
                duration_ms=elapsed_ms,
            )
            timings_ms[cache_key] = round(elapsed_ms, 2)
            written_keys.append(cache_key)
            if on_progress is not None:
                on_progress("precompute", idx + 1, total_tasks, f"{cache_key} ({elapsed_ms / 1000:.2f}s)")

        total_s = round(time.perf_counter() - t_start, 3)
        now = datetime.now(UTC)
        total_cached = (
            self.session.scalar(
                select(func.count())
                .select_from(PrecomputedAnalyticsModel)
                .where(PrecomputedAnalyticsModel.statistics_version == STATISTICS_VERSION)
            )
            or 0
        )
        stmt = sqlite_insert(DatabaseFacetStateModel).values(
            facet="global_analytics",
            status="READY",
            last_run_at=now,
            duration_s=total_s,
            items_total=len(tasks),
            items_covered=int(total_cached),
            coverage_pct=round(min(100.0, (len(written_keys) / max(1, len(tasks))) * 100.0), 2),
            version=STATISTICS_VERSION,
            details={"keys": written_keys, "timings_ms": timings_ms},
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["facet"],
            set_={
                "status": "READY",
                "last_run_at": now,
                "duration_s": total_s,
                "items_total": len(tasks),
                "items_covered": int(total_cached),
                "coverage_pct": round(min(100.0, (len(written_keys) / max(1, len(tasks))) * 100.0), 2),
                "version": STATISTICS_VERSION,
                "details": {"keys": written_keys, "timings_ms": timings_ms},
            },
        )
        self.session.execute(stmt)

        return PrecomputeReport(
            snapshots_written=len(written_keys),
            keys=written_keys,
            duration_s=total_s,
            timings_ms=timings_ms,
        )


def build_records_cache_key(
    *,
    entity_type: str,
    season: str | None,
    gender: str | None,
    category: str | None,
    division: str | None,
    entity_id: int | None,
    min_sample: int | None,
    limit: int,
) -> str | None:
    """Return canonical cache key when notable-records params match the precomputed default view."""
    if (
        season is None
        and gender is None
        and category is None
        and division is None
        and entity_id is None
        and min_sample is None
        and limit == 15
        and entity_type in {"players", "teams", "clubs", "matches"}
    ):
        return f"records:{entity_type}:default"
    return None


def build_france_cache_key(
    *,
    season: str | None,
    entity_id: int | None,
    gender: str | None,
    category: str | None,
) -> str | None:
    """Return canonical cache key when France overview params match the precomputed default view."""
    if season is None and entity_id is None and gender is None and category is None:
        return "france:default"
    return None
