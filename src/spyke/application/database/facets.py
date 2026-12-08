"""Multi-faceted database status reporter covering data, global stats, geocoding, logos, news, and roles."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from spyke.application.news.registry import NEWS_CRITERIA_REGISTRY
from spyke.application.statistics.engine import STATISTICS_VERSION
from spyke.domain.enums import MatchStatus, RolePlayer
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    CompetitionModel,
    DataAnomalyModel,
    DatabaseFacetStateModel,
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


def _pct(part: int, total: int) -> float:
    return round((part / total) * 100.0, 2) if total > 0 else 0.0


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).isoformat() if dt.tzinfo else dt.isoformat()


class DatabaseFacetManager:
    """Computes structured health, coverage, and freshness across all 6 Spyke database facets."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_all_facets(self) -> dict[str, Any]:
        """Return structured telemetry for all 6 management facets plus summary KPIs."""
        stored_states = {
            row.facet: row for row in self.session.scalars(select(DatabaseFacetStateModel)).all()
        }
        cache_stats = ReferenceCacheStore.for_session(self.session).stats()

        data_facet = self._build_data_facet(stored_states.get("ingestion"))
        global_stats_facet = self._build_global_stats_facet(
            stats_state=stored_states.get("statistics"),
            precompute_state=stored_states.get("global_analytics"),
        )
        geocoding_facet = self._build_geocoding_facet(stored_states.get("geocoding"), cache_stats=cache_stats)
        logos_facet = self._build_logos_facet(stored_states.get("logos"), cache_stats=cache_stats)
        news_facet = self._build_news_facet(stored_states.get("news"))
        roles_facet = self._build_roles_facet(stored_states.get("player_roles"))

        facets_list = [
            data_facet,
            global_stats_facet,
            geocoding_facet,
            logos_facet,
            news_facet,
            roles_facet,
        ]
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "facets": facets_list,
            "by_key": {f["key"]: f for f in facets_list},
        }

    def _serialize_state(self, state: DatabaseFacetStateModel | None) -> dict[str, Any] | None:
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

    def _build_data_facet(self, ingestion_state: DatabaseFacetStateModel | None) -> dict[str, Any]:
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

        seasons_count = int(self.session.scalar(select(func.count()).select_from(SeasonModel)) or 0)
        competitions_count = int(self.session.scalar(select(func.count()).select_from(CompetitionModel)) or 0)
        pools_count = int(self.session.scalar(select(func.count()).select_from(PoolModel)) or 0)
        clubs_count = int(self.session.scalar(select(func.count()).select_from(ClubModel)) or 0)
        teams_count = int(self.session.scalar(select(func.count()).select_from(TeamSeasonModel)) or 0)
        persons_count = int(self.session.scalar(select(func.count()).select_from(PersonModel)) or 0)
        sets_count = int(self.session.scalar(select(func.count()).select_from(MatchSetModel)) or 0)
        anomalies_count = int(self.session.scalar(select(func.count()).select_from(DataAnomalyModel)) or 0)

        # Breakdown by season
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

        last_import = self.session.scalar(
            select(ImportRunModel).order_by(ImportRunModel.started_at.desc()).limit(1)
        )
        fdme_pct = _pct(played_with_fdme, matches_played)
        played_pct = _pct(matches_played, matches_total)

        return {
            "key": "data",
            "label": "Données & couverture des matchs",
            "status": "READY" if matches_total > 0 else "EMPTY",
            "primary_metric": f"{fdme_pct:.1f}% FDME",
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
            "recommended_action": "spyke db ingest" if matches_total == 0 else "spyke db ingest (import incrémental)",
        }

    def _build_global_stats_facet(
        self,
        *,
        stats_state: DatabaseFacetStateModel | None,
        precompute_state: DatabaseFacetStateModel | None,
    ) -> dict[str, Any]:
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

        pms_count = int(self.session.scalar(select(func.count()).select_from(PlayerMatchStatisticsModel)) or 0)
        ts_stats_count = int(self.session.scalar(select(func.count()).select_from(TeamSeasonStatisticsModel)) or 0)
        ps_stats_count = int(self.session.scalar(select(func.count()).select_from(PlayerSeasonStatisticsModel)) or 0)
        pc_stats_count = int(self.session.scalar(select(func.count()).select_from(PlayerCareerStatisticsModel)) or 0)
        pool_stats_count = int(self.session.scalar(select(func.count()).select_from(PoolStatisticsModel)) or 0)

        cached_rows = self.session.execute(
            select(
                PrecomputedAnalyticsModel.cache_key,
                PrecomputedAnalyticsModel.category,
                PrecomputedAnalyticsModel.statistics_version,
                PrecomputedAnalyticsModel.duration_ms,
                PrecomputedAnalyticsModel.computed_at,
            ).order_by(PrecomputedAnalyticsModel.cache_key)
        ).all()
        valid_snapshots = sum(1 for _, _, ver, _, _ in cached_rows if ver == STATISTICS_VERSION)
        expected_snapshots = 7

        coverage_pct = _pct(match_stats_count, played_fdme) if played_fdme > 0 else 0.0
        cache_pct = _pct(valid_snapshots, expected_snapshots)

        status = "READY"
        if played_fdme > 0 and match_stats_count < played_fdme:
            status = "PARTIAL"
        elif valid_snapshots == 0:
            status = "STALE" if match_stats_count > 0 else "EMPTY"
        elif valid_snapshots < expected_snapshots:
            status = "PARTIAL"

        return {
            "key": "global_stats",
            "label": "Statistiques globales & précalcul UI",
            "status": status,
            "primary_metric": f"{valid_snapshots}/{expected_snapshots} caches · {coverage_pct:.1f}% stats",
            "coverage_pct": cache_pct if match_stats_count >= played_fdme else coverage_pct,
            "last_run_at": _iso(precompute_state.last_run_at)
            if precompute_state
            else (_iso(stats_state.last_run_at) if stats_state else None),
            "duration_s": precompute_state.duration_s
            if precompute_state
            else (stats_state.duration_s if stats_state else None),
            "metrics": {
                "statistics_version": STATISTICS_VERSION,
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
            },
            "snapshots": [
                {
                    "cache_key": k,
                    "category": cat,
                    "version": ver,
                    "duration_ms": dur,
                    "computed_at": _iso(c_at),
                    "fresh": ver == STATISTICS_VERSION,
                }
                for k, cat, ver, dur, c_at in cached_rows
            ],
            "state": self._serialize_state(precompute_state) or self._serialize_state(stats_state),
            "recommended_action": "spyke stats compute && spyke db precompute",
        }

    def _build_geocoding_facet(
        self,
        state: DatabaseFacetStateModel | None,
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
                        (
                            AddressModel.geocoded_at.is_not(None) & AddressModel.latitude.is_(None),
                            1,
                        ),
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
            "primary_metric": f"{addr_geocoded}/{addr_total} ({cov_pct:.1f}%)",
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

    def _build_logos_facet(
        self,
        state: DatabaseFacetStateModel | None,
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
            "primary_metric": f"{with_logo_file}/{clubs_total} ({cov_pct:.1f}%)",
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
            "recommended_action": "spyke logos sync" if pending > 0 or with_logo_file == 0 else "À jour",
        }

    def _build_news_facet(self, state: DatabaseFacetStateModel | None) -> dict[str, Any]:
        active_rows = self.session.execute(
            select(
                NewsItemModel.category,
                NewsItemModel.criterion_code,
                NewsItemModel.window_start,
                NewsItemModel.window_end,
                NewsItemModel.computed_at,
            ).where(NewsItemModel.is_active.is_(True))
        ).all()
        by_cat: dict[str, int] = {}
        by_crit: dict[str, int] = {}
        win_start = None
        win_end = None
        last_comp = None
        for cat, crit, ws, we, c_at in active_rows:
            by_cat[cat] = by_cat.get(cat, 0) + 1
            by_crit[crit] = by_crit.get(crit, 0) + 1
            win_start = ws or win_start
            win_end = we or win_end
            if last_comp is None or (c_at and c_at > last_comp):
                last_comp = c_at

        criteria_used = len(by_crit)
        criteria_total = len(NEWS_CRITERIA_REGISTRY)
        return {
            "key": "news",
            "label": "Actualités des derniers matchs",
            "status": "READY" if active_rows else "EMPTY",
            "primary_metric": f"{len(active_rows)} brèves · {criteria_used}/{criteria_total} critères",
            "coverage_pct": _pct(criteria_used, criteria_total) if active_rows else 0.0,
            "last_run_at": _iso(state.last_run_at) if state else _iso(last_comp),
            "duration_s": state.duration_s if state else None,
            "metrics": {
                "active_items": len(active_rows),
                "criteria_registered": criteria_total,
                "criteria_represented": criteria_used,
                "window_start": win_start.isoformat() if win_start else None,
                "window_end": win_end.isoformat() if win_end else None,
                "by_category": by_cat,
                "by_criterion": by_crit,
            },
            "state": self._serialize_state(state),
            "recommended_action": "spyke db news",
        }

    def _build_roles_facet(self, state: DatabaseFacetStateModel | None) -> dict[str, Any]:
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

        status = (
            "EMPTY"
            if total_players == 0
            else ("READY" if total_estimated >= total_players else ("PARTIAL" if total_estimated > 0 else "PENDING"))
        )

        return {
            "key": "player_roles",
            "label": "Estimation des rôles des joueurs",
            "status": status,
            "primary_metric": f"{resolved_players}/{total_players} résolus ({cov_pct:.1f}%)",
            "coverage_pct": cov_pct,
            "last_run_at": _iso(state.last_run_at) if state else _iso(last_comp),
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
            "recommended_action": "spyke db roles",
        }
