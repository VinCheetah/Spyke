"""Multi-layer database status reporter covering data, stats, geocoding, logos, news, and player roles."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from spyke.application.database.precompute import EXPECTED_PRECOMPUTED_SNAPSHOTS
from spyke.application.news.registry import NEWS_CRITERIA_REGISTRY
from spyke.application.statistics.engine import STATISTICS_VERSION
from spyke.domain.enums import MatchStatus, RolePlayer
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    CompetitionModel,
    DataAnomalyModel,
    DatabaseLayerStateModel,
    ImportRunModel,
    MatchModel,
    MatchPlayerModel,
    MatchSetModel,
    MatchStatisticsModel,
    NewsItemModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerMatchRoleModel,
    PlayerMatchStatisticsModel,
    PlayerRoleEstimateModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    PrecomputedAnalyticsModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    VenueModel,
)
from spyke.infrastructure.storage.reference_cache import ReferenceCacheStore

_NON_PLAYED_STATUSES: tuple[MatchStatus, ...] = (
    MatchStatus.SCHEDULED,
    MatchStatus.EXEMPT,
    MatchStatus.CANCELLED,
    MatchStatus.POSTPONED,
    MatchStatus.UNKNOWN,
)

REFRESH_PIPELINE_STEPS: tuple[str, ...] = (
    "ingest",
    "geocode",
    "logos",
    "stats",
    "roles",
    "news",
    "precompute",
)


def _pct(part: int, total: int, *, cap: float = 100.0) -> float:
    if total <= 0:
        return 0.0
    return round(min(cap, (part / total) * 100.0), 2)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iso(dt: datetime | None) -> str | None:
    norm = _as_utc(dt)
    return norm.isoformat() if norm is not None else None


def _is_older_than(candidate: datetime | None, *upstream: datetime | None, tolerance_s: float = 1.0) -> bool:
    """Return True if ``candidate`` is strictly older than any non-null ``upstream`` timestamp."""
    cand_utc = _as_utc(candidate)
    if cand_utc is None:
        return False
    for up in upstream:
        up_utc = _as_utc(up)
        if up_utc is not None and (up_utc - cand_utc).total_seconds() > tolerance_s:
            return True
    return False


def upsert_layer_state(
    session: Session,
    *,
    layer: str,
    status: str,
    last_run_at: datetime | None = None,
    duration_s: float | None = None,
    items_total: int = 0,
    items_covered: int = 0,
    coverage_pct: float | None = None,
    version: str | None = None,
    details: dict[str, Any] | None = None,
) -> DatabaseLayerStateModel:
    """Dialect-agnostic upsert of a ``database_layer_state`` row."""
    now = last_run_at or datetime.now(UTC)
    existing = session.scalar(select(DatabaseLayerStateModel).where(DatabaseLayerStateModel.layer == layer))
    rounded_dur = round(float(duration_s), 3) if duration_s is not None else None
    payload_details = dict(details) if details is not None else {}

    if existing is None:
        row = DatabaseLayerStateModel(
            layer=layer,
            status=status,
            last_run_at=now,
            duration_s=rounded_dur,
            items_total=int(items_total),
            items_covered=int(items_covered),
            coverage_pct=coverage_pct,
            version=version,
            details=payload_details,
        )
        session.add(row)
        return row

    existing.status = status
    existing.last_run_at = now
    if duration_s is not None:
        existing.duration_s = rounded_dur
    existing.items_total = int(items_total)
    existing.items_covered = int(items_covered)
    existing.coverage_pct = coverage_pct
    if version is not None:
        existing.version = version
    if details is not None:
        existing.details = payload_details
    return existing


class DatabaseLayerManager:
    """Computes structured health, coverage, and freshness across all 6 Spyke database layers."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_all_layers(self) -> dict[str, Any]:
        """Return structured telemetry for all 6 database layers plus summary KPIs."""
        stored_states = {row.layer: row for row in self.session.scalars(select(DatabaseLayerStateModel)).all()}
        cache_stats = ReferenceCacheStore.for_session(self.session).stats()

        ingestion_state = stored_states.get("ingestion")
        stats_state = stored_states.get("statistics")
        precompute_state = stored_states.get("global_analytics")
        geo_state = stored_states.get("geocoding")
        logos_state = stored_states.get("logos")
        news_state = stored_states.get("news")
        roles_state = stored_states.get("player_roles")

        data_layer = self._build_data_layer(ingestion_state)
        geocoding_layer = self._build_geocoding_layer(geo_state, cache_stats=cache_stats)
        logos_layer = self._build_logos_layer(logos_state, cache_stats=cache_stats)
        roles_layer = self._build_roles_layer(roles_state, ingestion_state=ingestion_state)
        news_layer = self._build_news_layer(
            news_state,
            ingestion_state=ingestion_state,
            stats_state=stats_state,
        )
        global_stats_layer = self._build_global_stats_layer(
            stats_state=stats_state,
            precompute_state=precompute_state,
            ingestion_state=ingestion_state,
            upstream_for_precompute=(stats_state, roles_state, news_state, geo_state, logos_state),
        )

        layers_list = [
            data_layer,
            global_stats_layer,
            geocoding_layer,
            logos_layer,
            news_layer,
            roles_layer,
        ]

        ready_count = sum(1 for item in layers_list if item["status"] == "READY")
        stale_layers = [item["key"] for item in layers_list if item["status"] == "STALE"]
        pending_layers = [item["key"] for item in layers_list if item["status"] in {"EMPTY", "PENDING", "PARTIAL"}]

        if ready_count == len(layers_list):
            overall_status = "READY"
            rec_cmd = "À jour"
        elif data_layer["status"] == "EMPTY":
            overall_status = "EMPTY"
            rec_cmd = "spyke db refresh"
        elif stale_layers:
            overall_status = "STALE"
            rec_cmd = "spyke db refresh"
        else:
            overall_status = "PARTIAL"
            rec_cmd = "spyke db refresh"

        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "summary": {
                "overall_status": overall_status,
                "ready_count": ready_count,
                "total_layers": len(layers_list),
                "stale_layers": stale_layers,
                "pending_layers": pending_layers,
                "recommended_action": rec_cmd,
            },
            "layers": layers_list,
            "by_key": {item["key"]: item for item in layers_list},
        }

    def _serialize_state(self, state: DatabaseLayerStateModel | None) -> dict[str, Any] | None:
        if state is None:
            return None
        return {
            "status": state.status,
            "last_run_at": _iso(state.last_run_at),
            "duration_s": state.duration_s,
            "items_total": state.items_total,
            "items_covered": state.items_covered,
            "coverage_pct": state.coverage_pct,
            "version": state.version,
            "details": state.details,
        }

    def _build_data_layer(self, ingestion_state: DatabaseLayerStateModel | None) -> dict[str, Any]:
        match_agg = self.session.execute(
            select(
                func.count(MatchModel.id),
                func.sum(case((MatchModel.status == MatchStatus.PLAYED, 1), else_=0)),
                func.sum(case((MatchModel.status == MatchStatus.SCHEDULED, 1), else_=0)),
                func.sum(case((MatchModel.is_forfeit.is_(True), 1), else_=0)),
                func.sum(case((MatchModel.is_exempt.is_(True), 1), else_=0)),
                func.sum(case((MatchModel.has_fdme.is_(True), 1), else_=0)),
                func.sum(
                    case(
                        ((MatchModel.status == MatchStatus.PLAYED) & (MatchModel.has_fdme.is_(True)), 1),
                        else_=0,
                    )
                ),
            )
        ).one()

        matches_total = int(match_agg[0] or 0)
        matches_played = int(match_agg[1] or 0)
        matches_scheduled = int(match_agg[2] or 0)
        matches_forfeit = int(match_agg[3] or 0)
        matches_exempt = int(match_agg[4] or 0)
        matches_with_fdme = int(match_agg[5] or 0)
        played_with_fdme = int(match_agg[6] or 0)

        counts_row = self.session.execute(
            select(
                select(func.count()).select_from(SeasonModel).scalar_subquery(),
                select(func.count()).select_from(CompetitionModel).scalar_subquery(),
                select(func.count()).select_from(PoolModel).scalar_subquery(),
                select(func.count()).select_from(ClubModel).scalar_subquery(),
                select(func.count()).select_from(TeamSeasonModel).scalar_subquery(),
                select(func.count()).select_from(PersonModel).scalar_subquery(),
                select(func.count()).select_from(MatchSetModel).scalar_subquery(),
                select(func.count()).select_from(DataAnomalyModel).scalar_subquery(),
            )
        ).one()
        (
            seasons_count,
            competitions_count,
            pools_count,
            clubs_count,
            teams_count,
            persons_count,
            sets_count,
            anomalies_count,
        ) = (int(v or 0) for v in counts_row)

        season_rows = self.session.execute(
            select(
                SeasonModel.code,
                func.count(MatchModel.id),
                func.sum(case((MatchModel.status == MatchStatus.PLAYED, 1), else_=0)),
                func.sum(
                    case(
                        ((MatchModel.status == MatchStatus.PLAYED) & (MatchModel.has_fdme.is_(True)), 1),
                        else_=0,
                    )
                ),
                func.min(MatchModel.scheduled_date),
                func.max(MatchModel.scheduled_date),
            )
            .outerjoin(MatchModel, MatchModel.season_id == SeasonModel.id)
            .group_by(SeasonModel.id, SeasonModel.code)
            .order_by(SeasonModel.code.desc())
        ).all()

        seasons_breakdown = [
            {
                "season": str(code),
                "matches_total": int(tot or 0),
                "matches_played": int(pl or 0),
                "played_with_fdme": int(fd or 0),
                "played_pct": _pct(int(pl or 0), int(tot or 0)),
                "fdme_pct": _pct(int(fd or 0), int(pl or 0)),
                "min_date": min_d.isoformat() if min_d else None,
                "max_date": max_d.isoformat() if max_d else None,
            }
            for code, tot, pl, fd, min_d, max_d in season_rows
        ]

        last_import = self.session.scalar(select(ImportRunModel).order_by(ImportRunModel.started_at.desc()).limit(1))
        fdme_pct = _pct(played_with_fdme, matches_played)
        played_pct = _pct(matches_played, matches_total)
        status = "READY" if matches_total > 0 else "EMPTY"

        return {
            "key": "data",
            "label": "Données & couverture des matchs",
            "status": status,
            "stale_reason": None,
            "primary_metric": f"{matches_total:,} matchs · {fdme_pct:.1f}% FDME",
            "coverage_pct": fdme_pct,
            "last_run_at": _iso(ingestion_state.last_run_at)
            if ingestion_state
            else (_iso(last_import.finished_at or last_import.started_at) if last_import else None),
            "duration_s": ingestion_state.duration_s if ingestion_state else None,
            "metrics": {
                "seasons": seasons_count,
                "competitions": competitions_count,
                "pools": pools_count,
                "clubs": clubs_count,
                "teams": teams_count,
                "persons": persons_count,
                "sets": sets_count,
                "anomalies": anomalies_count,
                "matches_total": matches_total,
                "matches_played": matches_played,
                "matches_scheduled": matches_scheduled,
                "matches_forfeit": matches_forfeit,
                "matches_exempt": matches_exempt,
                "matches_with_fdme": matches_with_fdme,
                "played_with_fdme": played_with_fdme,
                "played_pct": played_pct,
                "fdme_coverage_pct": fdme_pct,
            },
            "seasons_breakdown": seasons_breakdown,
            "last_import_run": (
                {
                    "id": last_import.id,
                    "source_system": last_import.source_system,
                    "import_type": last_import.import_type,
                    "status": last_import.status,
                    "seen_count": last_import.seen_count,
                    "success_count": last_import.success_count,
                    "error_count": last_import.error_count,
                    "started_at": _iso(last_import.started_at),
                    "finished_at": _iso(last_import.finished_at),
                }
                if last_import
                else None
            ),
            "state": self._serialize_state(ingestion_state),
            "recommended_action": "spyke db ingest" if status == "EMPTY" else "À jour",
        }

    def _build_global_stats_layer(
        self,
        *,
        stats_state: DatabaseLayerStateModel | None,
        precompute_state: DatabaseLayerStateModel | None,
        ingestion_state: DatabaseLayerStateModel | None,
        upstream_for_precompute: tuple[DatabaseLayerStateModel | None, ...],
    ) -> dict[str, Any]:
        playable_matches = int(
            self.session.scalar(
                select(func.count()).select_from(MatchModel).where(MatchModel.status.not_in(list(_NON_PLAYED_STATUSES)))
            )
            or 0
        )
        played_fdme = int(
            self.session.scalar(
                select(func.count())
                .select_from(MatchModel)
                .where(MatchModel.status == MatchStatus.PLAYED, MatchModel.has_fdme.is_(True))
            )
            or 0
        )
        match_stats_agg = self.session.execute(
            select(
                func.count(MatchStatisticsModel.id),
                func.sum(case((MatchStatisticsModel.all_timelines_valid.is_(True), 1), else_=0)),
            )
        ).one()
        match_stats_count = int(match_stats_agg[0] or 0)
        timelines_valid = int(match_stats_agg[1] or 0)

        stat_counts = self.session.execute(
            select(
                select(func.count()).select_from(PlayerMatchStatisticsModel).scalar_subquery(),
                select(func.count()).select_from(TeamSeasonStatisticsModel).scalar_subquery(),
                select(func.count()).select_from(PlayerSeasonStatisticsModel).scalar_subquery(),
                select(func.count()).select_from(PlayerCareerStatisticsModel).scalar_subquery(),
                select(func.count()).select_from(PoolStatisticsModel).scalar_subquery(),
            )
        ).one()
        pms_count, ts_stats_count, ps_stats_count, pc_stats_count, pool_stats_count = (int(v or 0) for v in stat_counts)

        cached_rows = self.session.execute(
            select(
                PrecomputedAnalyticsModel.cache_key,
                PrecomputedAnalyticsModel.category,
                PrecomputedAnalyticsModel.statistics_version,
                PrecomputedAnalyticsModel.duration_ms,
                PrecomputedAnalyticsModel.computed_at,
            ).order_by(PrecomputedAnalyticsModel.cache_key)
        ).all()
        expected_snapshots = EXPECTED_PRECOMPUTED_SNAPSHOTS
        valid_snapshots = sum(1 for _, _, ver, _, _ in cached_rows if ver == STATISTICS_VERSION)

        coverage_pct = _pct(match_stats_count, playable_matches) if playable_matches > 0 else 0.0
        cache_pct = _pct(valid_snapshots, expected_snapshots)

        stats_stale = (
            ingestion_state is not None
            and stats_state is not None
            and _is_older_than(stats_state.last_run_at, ingestion_state.last_run_at)
        )
        precompute_stale = (precompute_state is not None and precompute_state.status == "STALE") or (
            precompute_state is not None
            and _is_older_than(
                precompute_state.last_run_at,
                *(st.last_run_at if st else None for st in upstream_for_precompute),
            )
        )

        stale_reason: str | None = None
        if playable_matches == 0 and match_stats_count == 0 and valid_snapshots == 0:
            status = "EMPTY"
        elif playable_matches > 0 and match_stats_count < playable_matches:
            status = "PARTIAL"
        elif stats_stale:
            status = "STALE"
            stale_reason = "Ingestion plus récente que les statistiques"
        elif valid_snapshots == 0:
            status = "STALE" if match_stats_count > 0 else "EMPTY"
            if status == "STALE":
                stale_reason = "Snapshots UI non précalculés"
        elif valid_snapshots < expected_snapshots:
            status = "PARTIAL"
        elif precompute_stale:
            status = "STALE"
            stale_reason = "Couches en amont actualisées depuis le dernier précalcul UI"
        else:
            status = "READY"

        if status == "READY":
            rec_action = "À jour"
        elif playable_matches > 0 and (match_stats_count < playable_matches or stats_stale):
            rec_action = "spyke db refresh --only stats,precompute"
        else:
            rec_action = "spyke db precompute"

        return {
            "key": "global_stats",
            "label": "Statistiques globales & précalcul UI",
            "status": status,
            "stale_reason": stale_reason,
            "primary_metric": f"{valid_snapshots}/{expected_snapshots} caches · {coverage_pct:.1f}% stats",
            "coverage_pct": cache_pct if match_stats_count >= playable_matches else coverage_pct,
            "last_run_at": _iso(precompute_state.last_run_at)
            if precompute_state
            else (_iso(stats_state.last_run_at) if stats_state else None),
            "duration_s": precompute_state.duration_s
            if precompute_state
            else (stats_state.duration_s if stats_state else None),
            "metrics": {
                "statistics_version": STATISTICS_VERSION,
                "playable_matches": playable_matches,
                "played_fdme_matches": played_fdme,
                "match_statistics_rows": match_stats_count,
                "timelines_valid_matches": timelines_valid,
                "timeline_valid_pct": _pct(timelines_valid, match_stats_count),
                "player_match_statistics_rows": pms_count,
                "team_season_statistics_rows": ts_stats_count,
                "player_season_statistics_rows": ps_stats_count,
                "player_career_statistics_rows": pc_stats_count,
                "pool_statistics_rows": pool_stats_count,
                "precomputed_snapshots_valid": valid_snapshots,
                "precomputed_snapshots_expected": expected_snapshots,
                "precomputed_cache_pct": cache_pct,
                "stats_stale": stats_stale,
                "precompute_stale": precompute_stale,
            },
            "snapshots": [
                {
                    "cache_key": k,
                    "category": cat,
                    "version": ver,
                    "duration_ms": dur,
                    "computed_at": _iso(c_at),
                    "fresh": ver == STATISTICS_VERSION and not precompute_stale,
                }
                for k, cat, ver, dur, c_at in cached_rows
            ],
            "state": self._serialize_state(precompute_state) or self._serialize_state(stats_state),
            "stats_state": self._serialize_state(stats_state),
            "recommended_action": rec_action,
        }

    def _build_geocoding_layer(
        self,
        state: DatabaseLayerStateModel | None,
        *,
        cache_stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        addr_agg = self.session.execute(
            select(
                func.count(AddressModel.id),
                func.sum(
                    case(
                        (AddressModel.latitude.is_not(None) & AddressModel.longitude.is_not(None), 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (AddressModel.geocoded_at.is_not(None) & AddressModel.latitude.is_(None), 1),
                        else_=0,
                    )
                ),
                func.sum(case((AddressModel.geocoded_at.is_(None), 1), else_=0)),
            )
        ).one()
        addr_total = int(addr_agg[0] or 0)
        addr_geocoded = int(addr_agg[1] or 0)
        addr_failed = int(addr_agg[2] or 0)
        addr_pending = int(addr_agg[3] or 0)

        venue_agg = self.session.execute(
            select(
                func.count(VenueModel.id),
                func.sum(
                    case(
                        (VenueModel.latitude.is_not(None) & VenueModel.longitude.is_not(None), 1),
                        else_=0,
                    )
                ),
            )
        ).one()
        venues_total = int(venue_agg[0] or 0)
        venues_geocoded = int(venue_agg[1] or 0)

        prec_rows = self.session.execute(
            select(AddressModel.geocoder_precision, func.count(AddressModel.id))
            .where(AddressModel.latitude.is_not(None))
            .group_by(AddressModel.geocoder_precision)
        ).all()
        by_precision = {str(p or "unknown"): int(cnt) for p, cnt in prec_rows}

        last_geo = self.session.scalar(select(func.max(AddressModel.geocoded_at)))
        cov_pct = _pct(addr_geocoded, addr_total)
        status = "EMPTY" if addr_total == 0 else ("READY" if addr_pending == 0 else "PARTIAL")

        return {
            "key": "geocoding",
            "label": "Géocodage des adresses & salles",
            "status": status,
            "stale_reason": None,
            "primary_metric": f"{addr_geocoded:,}/{addr_total:,} ({cov_pct:.1f}%)",
            "coverage_pct": cov_pct,
            "last_run_at": _iso(state.last_run_at) if state else _iso(last_geo),
            "duration_s": state.duration_s if state else None,
            "metrics": {
                "addresses_total": addr_total,
                "addresses_geocoded": addr_geocoded,
                "addresses_failed": addr_failed,
                "addresses_pending": addr_pending,
                "venues_total": venues_total,
                "venues_geocoded": venues_geocoded,
                "venues_coverage_pct": _pct(venues_geocoded, venues_total),
                "by_precision": by_precision,
                "auxiliary_cache": (
                    {
                        "ok": cache_stats.get("geocode_ok", 0),
                        "failed": cache_stats.get("geocode_failed", 0),
                        "path": cache_stats.get("path"),
                    }
                    if cache_stats and cache_stats.get("enabled")
                    else None
                ),
            },
            "state": self._serialize_state(state),
            "recommended_action": "spyke geocode run" if addr_pending > 0 else "À jour",
        }

    def _build_logos_layer(
        self,
        state: DatabaseLayerStateModel | None,
        *,
        cache_stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clubs_total = int(self.session.scalar(select(func.count()).select_from(ClubModel)) or 0)
        with_logo_file = int(
            self.session.scalar(select(func.count()).select_from(ClubModel).where(ClubModel.logo_path.is_not(None)))
            or 0
        )
        status_rows = self.session.execute(
            select(ClubModel.logo_status, func.count(ClubModel.id)).group_by(ClubModel.logo_status)
        ).all()
        by_status = {str(st or "UNCHECKED"): int(cnt) for st, cnt in status_rows}
        source_rows = self.session.execute(
            select(ClubModel.logo_source, func.count(ClubModel.id))
            .where(ClubModel.logo_source.is_not(None))
            .group_by(ClubModel.logo_source)
        ).all()
        by_source = {str(src): int(cnt) for src, cnt in source_rows}
        last_logo = self.session.scalar(select(func.max(ClubModel.logo_updated_at)))

        cov_pct = _pct(with_logo_file, clubs_total)
        pending = by_status.get("UNCHECKED", 0)
        status = (
            "EMPTY"
            if clubs_total == 0
            else ("READY" if pending == 0 else ("PARTIAL" if with_logo_file > 0 else "PENDING"))
        )

        return {
            "key": "logos",
            "label": "Identification des logos de clubs",
            "status": status,
            "stale_reason": None,
            "primary_metric": f"{with_logo_file:,}/{clubs_total:,} ({cov_pct:.1f}%)",
            "coverage_pct": cov_pct,
            "last_run_at": _iso(state.last_run_at) if state else _iso(last_logo),
            "duration_s": state.duration_s if state else None,
            "metrics": {
                "clubs_total": clubs_total,
                "clubs_with_logo": with_logo_file,
                "clubs_pending": pending,
                "by_status": by_status,
                "by_source": by_source,
                "auxiliary_cache": (
                    {
                        "clubs_total": cache_stats.get("clubs_total", 0),
                        "website_probes": cache_stats.get("website_probes", 0),
                        "by_logo_status": cache_stats.get("clubs_by_logo_status", {}),
                        "path": cache_stats.get("path"),
                    }
                    if cache_stats and cache_stats.get("enabled")
                    else None
                ),
            },
            "state": self._serialize_state(state),
            "recommended_action": (
                "spyke logos sync" if pending > 0 or (clubs_total > 0 and with_logo_file == 0) else "À jour"
            ),
        }

    def _build_news_layer(
        self,
        state: DatabaseLayerStateModel | None,
        *,
        ingestion_state: DatabaseLayerStateModel | None,
        stats_state: DatabaseLayerStateModel | None,
    ) -> dict[str, Any]:
        news_agg = self.session.execute(
            select(
                func.count(NewsItemModel.id),
                func.min(NewsItemModel.window_start),
                func.max(NewsItemModel.window_end),
                func.max(NewsItemModel.computed_at),
            ).where(NewsItemModel.is_active.is_(True))
        ).one()
        active_count = int(news_agg[0] or 0)
        win_start = news_agg[1]
        win_end = news_agg[2]
        last_comp = news_agg[3]

        cat_rows = self.session.execute(
            select(NewsItemModel.category, func.count(NewsItemModel.id))
            .where(NewsItemModel.is_active.is_(True))
            .group_by(NewsItemModel.category)
        ).all()
        by_cat = {str(cat): int(cnt) for cat, cnt in cat_rows}

        crit_rows = self.session.execute(
            select(NewsItemModel.criterion_code, func.count(NewsItemModel.id))
            .where(NewsItemModel.is_active.is_(True))
            .group_by(NewsItemModel.criterion_code)
        ).all()
        by_crit = {str(crit): int(cnt) for crit, cnt in crit_rows}

        criteria_used = len(by_crit)
        criteria_total = len(NEWS_CRITERIA_REGISTRY)

        news_ts = state.last_run_at if state else last_comp
        is_stale = active_count > 0 and _is_older_than(
            news_ts,
            ingestion_state.last_run_at if ingestion_state else None,
            stats_state.last_run_at if stats_state else None,
        )
        if active_count == 0:
            status = "EMPTY"
            stale_reason = None
        elif is_stale:
            status = "STALE"
            stale_reason = "Données ou statistiques plus récentes que les actualités"
        else:
            status = "READY"
            stale_reason = None

        return {
            "key": "news",
            "label": "Actualités des derniers matchs",
            "status": status,
            "stale_reason": stale_reason,
            "primary_metric": f"{active_count} brèves · {criteria_used}/{criteria_total} critères",
            "coverage_pct": _pct(criteria_used, criteria_total) if active_count > 0 else 0.0,
            "last_run_at": _iso(news_ts),
            "duration_s": state.duration_s if state else None,
            "metrics": {
                "active_items": active_count,
                "criteria_registered": criteria_total,
                "criteria_represented": criteria_used,
                "window_start": win_start.isoformat() if win_start else None,
                "window_end": win_end.isoformat() if win_end else None,
                "by_category": by_cat,
                "by_criterion": by_crit,
            },
            "state": self._serialize_state(state),
            "recommended_action": "À jour" if status == "READY" else "spyke db news",
        }

    def _build_roles_layer(
        self,
        state: DatabaseLayerStateModel | None,
        *,
        ingestion_state: DatabaseLayerStateModel | None,
    ) -> dict[str, Any]:
        total_players = int(
            self.session.scalar(
                select(func.count(func.distinct(MatchPlayerModel.person_id))).select_from(MatchPlayerModel)
            )
            or 0
        )
        est_rows = self.session.execute(
            select(PlayerRoleEstimateModel.primary_role, func.count(PlayerRoleEstimateModel.id)).group_by(
                PlayerRoleEstimateModel.primary_role
            )
        ).all()
        by_role: dict[str, int] = {}
        total_estimated = 0
        resolved_players = 0
        for role_val, cnt in est_rows:
            role_key = role_val.value
            c_int = int(cnt)
            by_role[role_key] = c_int
            total_estimated += c_int
            if role_key != RolePlayer.INDETERMINE.value:
                resolved_players += c_int

        match_roles_count = int(self.session.scalar(select(func.count()).select_from(PlayerMatchRoleModel)) or 0)
        avg_conf = self.session.scalar(
            select(func.avg(PlayerRoleEstimateModel.confidence)).where(
                PlayerRoleEstimateModel.primary_role != RolePlayer.INDETERMINE
            )
        )
        last_comp = self.session.scalar(select(func.max(PlayerRoleEstimateModel.computed_at)))
        cov_pct = _pct(resolved_players, total_players)

        roles_ts = state.last_run_at if state else last_comp
        is_stale = total_estimated > 0 and _is_older_than(
            roles_ts,
            ingestion_state.last_run_at if ingestion_state else None,
        )

        stale_reason: str | None = None
        if total_players == 0:
            status = "EMPTY"
        elif total_estimated == 0:
            status = "PENDING"
        elif total_estimated < total_players:
            status = "PARTIAL"
        elif is_stale:
            status = "STALE"
            stale_reason = "Nouvelles feuilles ingérées depuis la dernière estimation"
        else:
            status = "READY"

        return {
            "key": "player_roles",
            "label": "Estimation des rôles des joueurs",
            "status": status,
            "stale_reason": stale_reason,
            "primary_metric": f"{resolved_players:,}/{total_players:,} résolus ({cov_pct:.1f}%)",
            "coverage_pct": cov_pct,
            "last_run_at": _iso(roles_ts),
            "duration_s": state.duration_s if state else None,
            "metrics": {
                "players_with_matches": total_players,
                "players_estimated": total_estimated,
                "players_resolved": resolved_players,
                "players_indetermine": by_role.get(RolePlayer.INDETERMINE.value, 0),
                "resolved_pct": cov_pct,
                "match_roles_rows": match_roles_count,
                "avg_resolved_confidence": round(float(avg_conf), 4) if avg_conf is not None else None,
                "by_role": by_role,
            },
            "state": self._serialize_state(state),
            "recommended_action": "À jour" if status == "READY" else "spyke db roles",
        }
