"""Personalized & targeted news, recent results, and upcoming schedule engine for followed entities."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from spyke.application.accounts.types import ENTITY_TYPE_LABELS, ENTITY_TYPE_ROUTES
from spyke.domain.enums import MatchStatus
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    EntityModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchRefereeModel,
    MatchSetModel,
    MatchStatisticsModel,
    NewsItemModel,
    PersonModel,
    PlayerMatchStatisticsModel,
    PoolModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    UserFollowModel,
    VenueModel,
)
from spyke.infrastructure.database.session import chunked


def _format_ics_dt(d: date, t_str: str | None) -> str:
    if t_str and ":" in t_str:
        parts = t_str.split(":")
        hh = parts[0].zfill(2)[:2]
        mm = parts[1].zfill(2)[:2]
        return f"{d.strftime('%Y%m%d')}T{hh}{mm}00"
    return d.strftime("%Y%m%d")


def _escape_ics(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


class PersonalizedNewsService:
    """Builds a targeted feed of highlights, recent results, and upcoming matches for followed entities."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_feed(
        self,
        user_id: int,
        *,
        window_days: int = 14,
        entity_type: str | None = None,
        entity_id: int | None = None,
        kind: str = "all",
        include_results: bool = True,
        include_upcoming: bool = True,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Compute targeted highlights, recent results, and upcoming matches for a user's follows."""
        follow_rows = list(
            self.session.scalars(
                select(UserFollowModel)
                .where(UserFollowModel.user_id == user_id, UserFollowModel.notify_news.is_(True))
                .order_by(desc(UserFollowModel.is_pinned), desc(UserFollowModel.created_at))
            ).all()
        )
        if entity_type and entity_id is not None:
            et_clean = entity_type.strip().lower()
            follow_rows = [f for f in follow_rows if f.entity_type == et_clean and f.entity_id == entity_id]
        elif entity_type:
            et_clean = entity_type.strip().lower()
            follow_rows = [f for f in follow_rows if f.entity_type == et_clean]

        if not follow_rows:
            return {
                "items": [],
                "highlights": [],
                "results": [],
                "upcoming": [],
                "followed_count": 0,
                "window_days": window_days,
                "window_start": None,
                "window_end": None,
                "summary": {"highlights": 0, "results": 0, "upcoming": 0, "total": 0},
            }

        scopes = self._resolve_scopes(follow_rows)
        anchor = self._resolve_anchor_date(scopes)
        window_end = anchor
        window_start = anchor - timedelta(days=max(1, window_days - 1))

        # 1. Global active news matching any followed entity
        global_items = self._load_matching_global_news(scopes)

        # 2. Targeted played matches in window (plus recent fallback if window is quiet)
        played_matches = self._load_played_matches(scopes, window_start=window_start, window_end=window_end)
        if not played_matches:
            # Expand to latest 30 matches regardless of window so newly followed historical entities show activity
            played_matches = self._load_played_matches(scopes, window_start=None, window_end=None, limit=30)

        # 3. Upcoming scheduled matches
        upcoming_matches = (
            self._load_upcoming_matches(scopes, from_date=anchor, limit=40) if include_upcoming else []
        )

        # Hydrate teams, clubs, sets, and player stats for played + upcoming matches
        all_match_rows = played_matches + upcoming_matches
        ts_ids: set[int] = set()
        for m in all_match_rows:
            if m.home_team_id is not None:
                ts_ids.add(m.home_team_id)
            if m.away_team_id is not None:
                ts_ids.add(m.away_team_id)

        ts_map = self._load_team_club_map(ts_ids)
        sets_by_match = self._load_sets_map([m.id for m in played_matches])

        # Build targeted highlights from recent played matches & followed players/teams/clubs
        targeted_highlights = self._build_targeted_highlights(
            scopes=scopes,
            played_matches=played_matches,
            ts_map=ts_map,
            sets_by_match=sets_by_match,
        )

        highlights = self._merge_highlights(global_items, targeted_highlights, scopes)
        results = (
            self._build_result_items(played_matches, scopes=scopes, ts_map=ts_map, sets_by_match=sets_by_match)
            if include_results
            else []
        )
        upcoming = (
            self._build_upcoming_items(upcoming_matches, scopes=scopes, ts_map=ts_map)
            if include_upcoming
            else []
        )

        if kind == "highlight":
            combined = highlights[:limit]
        elif kind == "result":
            combined = results[:limit]
        elif kind == "upcoming":
            combined = upcoming[:limit]
        else:
            combined = sorted(
                highlights + results + upcoming,
                key=lambda item: (
                    -float(item["relevance_score"]),
                    str(item.get("event_date") or ""),
                ),
            )[:limit]

        return {
            "items": combined,
            "highlights": highlights[:limit],
            "results": results[:limit],
            "upcoming": upcoming[:limit],
            "followed_count": len(follow_rows),
            "window_days": window_days,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "summary": {
                "highlights": len(highlights),
                "results": len(results),
                "upcoming": len(upcoming),
                "total": len(highlights) + len(results) + len(upcoming),
            },
        }

    def build_upcoming_ics(self, user_id: int) -> str:
        """Generate an RFC 5545 iCalendar feed of upcoming matches for followed entities."""
        feed = self.get_feed(
            user_id,
            window_days=30,
            kind="upcoming",
            include_results=False,
            include_upcoming=True,
            limit=80,
        )
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Spyke FFVB//Mon Agenda Volley//FR",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            "X-WR-CALNAME:Spyke — Matchs suivis",
        ]
        now_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        for item in feed["upcoming"]:
            ev_date_str = item.get("event_date")
            if not ev_date_str:
                continue
            ev_date = date.fromisoformat(ev_date_str)
            meta = cast(dict[str, Any], item.get("metadata") or {})
            raw_time = meta.get("scheduled_time")
            time_str = str(raw_time) if raw_time else None
            venue_val = meta.get("venue_label")
            venue_str = str(venue_val) if venue_val else None
            dtstart = _format_ics_dt(ev_date, time_str)
            is_all_day = len(dtstart) == 8
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:spyke-match-{item.get('match_id')}@spyke.local",
                    f"DTSTAMP:{now_stamp}",
                    f"DTSTART{';VALUE=DATE' if is_all_day else ''}:{dtstart}",
                    f"SUMMARY:{_escape_ics(str(item.get('headline') or 'Match FFVB'))}",
                    f"DESCRIPTION:{_escape_ics(str(item.get('summary') or ''))}",
                    *([f"LOCATION:{_escape_ics(venue_str)}"] if venue_str else []),
                    "END:VEVENT",
                ]
            )
        lines.append("END:VCALENDAR")
        return "\r\n".join(lines) + "\r\n"

    # ── Scope Resolution ──────────────────────────────────────────────────────

    def _resolve_scopes(self, follow_rows: list[UserFollowModel]) -> dict[str, Any]:
        follows_by_key: dict[tuple[str, int], dict[str, Any]] = {}
        followed_players: set[int] = set()
        followed_coaches: set[int] = set()
        followed_referees: set[int] = set()
        followed_clubs: set[int] = set()
        followed_teams: set[int] = set()
        followed_pools: set[int] = set()
        followed_competitions: set[int] = set()
        followed_venues: set[int] = set()
        followed_entities: set[int] = set()

        for f in follow_rows:
            et = f.entity_type
            eid = f.entity_id
            follows_by_key[(et, eid)] = {
                "entity_type": et,
                "entity_type_label": ENTITY_TYPE_LABELS.get(et, et),
                "entity_id": eid,
                "route": f"{ENTITY_TYPE_ROUTES.get(et, '')}/{eid}",
                "is_pinned": f.is_pinned,
                "label": f"{ENTITY_TYPE_LABELS.get(et, et)} #{eid}",
            }
            if et == "player":
                followed_players.add(eid)
            elif et == "coach":
                followed_coaches.add(eid)
            elif et == "referee":
                followed_referees.add(eid)
            elif et == "club":
                followed_clubs.add(eid)
            elif et == "team":
                followed_teams.add(eid)
            elif et == "pool":
                followed_pools.add(eid)
            elif et == "competition":
                followed_competitions.add(eid)
            elif et == "venue":
                followed_venues.add(eid)
            elif et == "entity":
                followed_entities.add(eid)

        # Hydrate display labels for matched badges
        person_ids = followed_players | followed_coaches | followed_referees
        if person_ids:
            for pid, fname in self.session.execute(
                select(PersonModel.id, PersonModel.full_name).where(PersonModel.id.in_(list(person_ids)))
            ):
                for role_type in ("player", "coach", "referee"):
                    if (role_type, pid) in follows_by_key:
                        follows_by_key[(role_type, pid)]["label"] = fname
        if followed_clubs:
            for cid, cname in self.session.execute(
                select(ClubModel.id, ClubModel.name).where(ClubModel.id.in_(list(followed_clubs)))
            ):
                follows_by_key[("club", cid)]["label"] = cname
        if followed_teams:
            for tid, tname in self.session.execute(
                select(TeamSeasonModel.id, TeamSeasonModel.name).where(TeamSeasonModel.id.in_(list(followed_teams)))
            ):
                follows_by_key[("team", tid)]["label"] = tname
        if followed_pools:
            for plid, pcode in self.session.execute(
                select(PoolModel.id, PoolModel.code).where(PoolModel.id.in_(list(followed_pools)))
            ):
                follows_by_key[("pool", plid)]["label"] = f"Poule {pcode}"
        if followed_competitions:
            for cpid, cpname in self.session.execute(
                select(CompetitionModel.id, CompetitionModel.name).where(
                    CompetitionModel.id.in_(list(followed_competitions))
                )
            ):
                follows_by_key[("competition", cpid)]["label"] = cpname
        if followed_venues:
            for vid, vname in self.session.execute(
                select(VenueModel.id, VenueModel.name).where(VenueModel.id.in_(list(followed_venues)))
            ):
                follows_by_key[("venue", vid)]["label"] = vname
        if followed_entities:
            for eid, ename in self.session.execute(
                select(EntityModel.id, EntityModel.name).where(EntityModel.id.in_(list(followed_entities)))
            ):
                follows_by_key[("entity", eid)]["label"] = ename

        # Expand clubs -> their TeamSeasonModel IDs
        club_team_ids: dict[int, int] = {}
        if followed_clubs:
            for ts_id, cid in self.session.execute(
                select(TeamSeasonModel.id, TeamSeasonModel.club_id).where(
                    TeamSeasonModel.club_id.in_(list(followed_clubs))
                )
            ):
                if cid is not None:
                    club_team_ids[ts_id] = cid

        all_team_ids = followed_teams | set(club_team_ids.keys())

        # Expand person-based roles -> match IDs
        player_match_ids: dict[int, set[int]] = defaultdict(set)
        if followed_players:
            for mid, pid in self.session.execute(
                select(MatchPlayerModel.match_id, MatchPlayerModel.person_id).where(
                    MatchPlayerModel.person_id.in_(list(followed_players))
                )
            ):
                player_match_ids[mid].add(pid)

        coach_match_ids: dict[int, set[int]] = defaultdict(set)
        if followed_coaches:
            for mid, pid in self.session.execute(
                select(MatchCoachModel.match_id, MatchCoachModel.person_id).where(
                    MatchCoachModel.person_id.in_(list(followed_coaches))
                )
            ):
                coach_match_ids[mid].add(pid)

        referee_match_ids: dict[int, set[int]] = defaultdict(set)
        if followed_referees:
            for mid, pid in self.session.execute(
                select(MatchRefereeModel.match_id, MatchRefereeModel.person_id).where(
                    MatchRefereeModel.person_id.in_(list(followed_referees))
                )
            ):
                referee_match_ids[mid].add(pid)

        person_linked_match_ids = (
            set(player_match_ids.keys()) | set(coach_match_ids.keys()) | set(referee_match_ids.keys())
        )

        return {
            "follows_by_key": follows_by_key,
            "players": followed_players,
            "coaches": followed_coaches,
            "referees": followed_referees,
            "clubs": followed_clubs,
            "teams": followed_teams,
            "club_team_ids": club_team_ids,
            "all_team_ids": all_team_ids,
            "pools": followed_pools,
            "competitions": followed_competitions,
            "venues": followed_venues,
            "entities": followed_entities,
            "player_match_ids": player_match_ids,
            "coach_match_ids": coach_match_ids,
            "referee_match_ids": referee_match_ids,
            "person_linked_match_ids": person_linked_match_ids,
        }

    def _match_filter_clauses(self, scopes: dict[str, Any]) -> list[Any]:
        clauses: list[Any] = []
        if scopes["all_team_ids"]:
            tids = list(scopes["all_team_ids"])
            for ch in chunked(tids, size=400):
                clauses.append(MatchModel.home_team_id.in_(ch))
                clauses.append(MatchModel.away_team_id.in_(ch))
        if scopes["pools"]:
            clauses.append(MatchModel.pool_id.in_(list(scopes["pools"])))
        if scopes["competitions"]:
            clauses.append(MatchModel.competition_id.in_(list(scopes["competitions"])))
        if scopes["venues"]:
            clauses.append(MatchModel.venue_id.in_(list(scopes["venues"])))
        if scopes["entities"]:
            clauses.append(MatchModel.organizer_id.in_(list(scopes["entities"])))
        if scopes["person_linked_match_ids"]:
            for ch in chunked(list(scopes["person_linked_match_ids"]), size=400):
                clauses.append(MatchModel.id.in_(ch))
        return clauses

    def _resolve_anchor_date(self, scopes: dict[str, Any]) -> date:
        clauses = self._match_filter_clauses(scopes)
        if clauses:
            anchor = self.session.scalar(
                select(func.max(MatchModel.scheduled_date)).where(
                    MatchModel.status == MatchStatus.PLAYED,
                    MatchModel.scheduled_date.is_not(None),
                    or_(*clauses),
                )
            )
            if anchor is not None:
                return anchor
        global_anchor = self.session.scalar(
            select(func.max(MatchModel.scheduled_date)).where(
                MatchModel.status == MatchStatus.PLAYED,
                MatchModel.scheduled_date.is_not(None),
            )
        )
        return global_anchor or date.today()

    def _load_played_matches(
        self,
        scopes: dict[str, Any],
        *,
        window_start: date | None,
        window_end: date | None,
        limit: int = 160,
    ) -> list[Any]:
        clauses = self._match_filter_clauses(scopes)
        if not clauses:
            return []
        stmt = (
            select(
                MatchModel.id,
                MatchModel.code,
                MatchModel.scheduled_date,
                MatchModel.scheduled_time,
                MatchModel.season_id,
                MatchModel.organizer_id,
                MatchModel.competition_id,
                MatchModel.pool_id,
                MatchModel.venue_id,
                MatchModel.home_team_id,
                MatchModel.away_team_id,
                MatchModel.winner_team_id,
                MatchModel.home_sets,
                MatchModel.away_sets,
                MatchModel.home_total_points,
                MatchModel.away_total_points,
                MatchModel.duration_minutes,
                MatchModel.has_fdme,
                PoolModel.code.label("pool_code"),
                PoolModel.name.label("pool_name"),
                PoolModel.division.label("division"),
                PoolModel.category.label("category"),
                PoolModel.gender.label("gender"),
                PoolModel.echelon.label("echelon"),
                SeasonModel.code.label("season_code"),
                VenueModel.name.label("venue_name"),
                VenueModel.city.label("venue_city"),
                MatchStatisticsModel.total_rallies,
                MatchStatisticsModel.max_service_run,
                MatchStatisticsModel.lead_changes,
                MatchStatisticsModel.ties_count,
                MatchStatisticsModel.tiebreak_played,
                MatchStatisticsModel.comeback_match,
                MatchStatisticsModel.metrics.label("ms_metrics"),
            )
            .join(PoolModel, MatchModel.pool_id == PoolModel.id)
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .outerjoin(VenueModel, MatchModel.venue_id == VenueModel.id)
            .outerjoin(MatchStatisticsModel, MatchStatisticsModel.match_id == MatchModel.id)
            .where(MatchModel.status == MatchStatus.PLAYED, or_(*clauses))
        )
        if window_start is not None:
            stmt = stmt.where(MatchModel.scheduled_date >= window_start)
        if window_end is not None:
            stmt = stmt.where(MatchModel.scheduled_date <= window_end)
        stmt = stmt.order_by(desc(MatchModel.scheduled_date), desc(MatchModel.id)).limit(limit)
        return list(self.session.execute(stmt).all())

    def _load_upcoming_matches(
        self,
        scopes: dict[str, Any],
        *,
        from_date: date,
        limit: int = 40,
    ) -> list[Any]:
        clauses = self._match_filter_clauses(scopes)
        if not clauses:
            return []
        # Exclude pure person-match links since upcoming matches don't have FDME rosters yet
        upcoming_clauses: list[Any] = []
        if scopes["all_team_ids"]:
            for ch in chunked(list(scopes["all_team_ids"]), size=400):
                upcoming_clauses.append(MatchModel.home_team_id.in_(ch))
                upcoming_clauses.append(MatchModel.away_team_id.in_(ch))
        if scopes["pools"]:
            upcoming_clauses.append(MatchModel.pool_id.in_(list(scopes["pools"])))
        if scopes["competitions"]:
            upcoming_clauses.append(MatchModel.competition_id.in_(list(scopes["competitions"])))
        if scopes["venues"]:
            upcoming_clauses.append(MatchModel.venue_id.in_(list(scopes["venues"])))
        if scopes["entities"]:
            upcoming_clauses.append(MatchModel.organizer_id.in_(list(scopes["entities"])))
        if not upcoming_clauses:
            return []

        stmt = (
            select(
                MatchModel.id,
                MatchModel.code,
                MatchModel.scheduled_date,
                MatchModel.scheduled_time,
                MatchModel.season_id,
                MatchModel.organizer_id,
                MatchModel.competition_id,
                MatchModel.pool_id,
                MatchModel.venue_id,
                MatchModel.home_team_id,
                MatchModel.away_team_id,
                PoolModel.code.label("pool_code"),
                PoolModel.name.label("pool_name"),
                PoolModel.division.label("division"),
                PoolModel.category.label("category"),
                PoolModel.gender.label("gender"),
                PoolModel.echelon.label("echelon"),
                SeasonModel.code.label("season_code"),
                VenueModel.name.label("venue_name"),
                VenueModel.city.label("venue_city"),
            )
            .join(PoolModel, MatchModel.pool_id == PoolModel.id)
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .outerjoin(VenueModel, MatchModel.venue_id == VenueModel.id)
            .where(
                MatchModel.status == MatchStatus.SCHEDULED,
                MatchModel.scheduled_date.is_not(None),
                MatchModel.scheduled_date >= from_date,
                or_(*upcoming_clauses),
            )
            .order_by(MatchModel.scheduled_date.asc(), MatchModel.scheduled_time.asc(), MatchModel.id.asc())
            .limit(limit)
        )
        return list(self.session.execute(stmt).all())

    def _load_team_club_map(self, ts_ids: set[int]) -> dict[int, dict[str, Any]]:
        out: dict[int, dict[str, Any]] = {}
        if not ts_ids:
            return out
        from spyke.web.geo import parse_club_colors
        from spyke.web.logos import club_public_logo_url
        for ch in chunked(list(ts_ids), size=400):
            for ts, club in self.session.execute(
                select(TeamSeasonModel, ClubModel)
                .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
                .where(TeamSeasonModel.id.in_(ch))
            ):
                out[ts.id] = {
                    "id": ts.id,
                    "name": ts.name,
                    "club_id": ts.club_id,
                    "club_name": club.name if club else None,
                    "logo_url": club_public_logo_url(club) if club else None,
                    "colors": parse_club_colors(club.colors) if club else [],
                }
        return out

    def _load_sets_map(self, match_ids: list[int]) -> dict[int, list[tuple[int, int, int]]]:
        out: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
        if not match_ids:
            return out
        for ch in chunked(match_ids, size=400):
            for mid, num, hs, as_ in self.session.execute(
                select(
                    MatchSetModel.match_id,
                    MatchSetModel.number,
                    MatchSetModel.home_score,
                    MatchSetModel.away_score,
                )
                .where(MatchSetModel.match_id.in_(ch))
                .order_by(MatchSetModel.number)
            ):
                out[mid].append((num, hs, as_))
        return out

    def _matched_entities_for_match(self, m: Any, scopes: dict[str, Any]) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        fb = scopes["follows_by_key"]

        def _add(et: str, eid: int | None) -> None:
            if eid is None or (et, eid) in seen or (et, eid) not in fb:
                return
            seen.add((et, eid))
            matched.append(fb[(et, eid)])

        for pid in scopes["player_match_ids"].get(m.id, ()):
            _add("player", pid)
        for pid in scopes["coach_match_ids"].get(m.id, ()):
            _add("coach", pid)
        for pid in scopes["referee_match_ids"].get(m.id, ()):
            _add("referee", pid)
        _add("team", m.home_team_id)
        _add("team", m.away_team_id)
        _add("club", scopes["club_team_ids"].get(m.home_team_id))
        _add("club", scopes["club_team_ids"].get(m.away_team_id))
        _add("pool", m.pool_id)
        _add("competition", m.competition_id)
        _add("venue", m.venue_id)
        _add("entity", m.organizer_id)

        matched.sort(key=lambda x: (not x["is_pinned"], x["entity_type"], x["label"]))
        return matched

    @staticmethod
    def _relevance_boost(matched: list[dict[str, Any]]) -> float:
        if not matched:
            return 1.0
        pin_bonus = 0.45 if any(m["is_pinned"] for m in matched) else 0.0
        multi_bonus = min(0.5, 0.18 * (len(matched) - 1))
        return 1.0 + pin_bonus + multi_bonus

    def _load_matching_global_news(self, scopes: dict[str, Any]) -> list[dict[str, Any]]:
        clauses: list[Any] = []
        if scopes["players"]:
            clauses.append(NewsItemModel.person_id.in_(list(scopes["players"])))
        if scopes["clubs"]:
            clauses.append(NewsItemModel.club_id.in_(list(scopes["clubs"])))
        if scopes["all_team_ids"]:
            for ch in chunked(list(scopes["all_team_ids"]), size=400):
                clauses.append(NewsItemModel.team_season_id.in_(ch))
        if scopes["pools"]:
            clauses.append(NewsItemModel.pool_id.in_(list(scopes["pools"])))
        if not clauses:
            return []

        rows = list(
            self.session.scalars(
                select(NewsItemModel)
                .where(NewsItemModel.is_active.is_(True), or_(*clauses))
                .order_by(desc(NewsItemModel.score))
            ).all()
        )
        fb = scopes["follows_by_key"]
        out: list[dict[str, Any]] = []
        for n in rows:
            matched: list[dict[str, Any]] = []
            for et, eid in (
                ("player", n.person_id),
                ("club", n.club_id),
                ("team", n.team_season_id),
                ("pool", n.pool_id),
            ):
                if eid is not None and (et, eid) in fb:
                    matched.append(fb[(et, eid)])
            boost = self._relevance_boost(matched)
            out.append(
                {
                    "feed_id": f"global-{n.id}",
                    "kind": "highlight",
                    "criterion_code": n.criterion_code,
                    "category": n.category,
                    "title": n.title,
                    "headline": n.headline,
                    "summary": n.summary,
                    "highlight_value": n.highlight_value,
                    "route": n.route,
                    "match_id": n.match_id,
                    "event_date": n.event_date.isoformat() if n.event_date else None,
                    "relevance_score": round(float(n.score) * 1.15 * boost, 3),
                    "matched_entities": matched,
                    "metadata": dict(n.metadata_json or {}),
                }
            )
        return out

    def _build_targeted_highlights(
        self,
        *,
        scopes: dict[str, Any],
        played_matches: list[Any],
        ts_map: dict[int, dict[str, Any]],
        sets_by_match: dict[int, list[tuple[int, int, int]]],
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not played_matches:
            return items

        match_by_id = {m.id: m for m in played_matches}
        from spyke.web.levels import get_level_meta

        # A. Match-level targeted highlights
        for m in played_matches:
            matched = self._matched_entities_for_match(m, scopes)
            if not matched:
                continue
            boost = self._relevance_boost(matched)
            h_name = ts_map[m.home_team_id]["name"] if m.home_team_id in ts_map else "Domicile"
            a_name = ts_map[m.away_team_id]["name"] if m.away_team_id in ts_map else "Extérieur"
            ms_m = cast(dict[str, Any], m.ms_metrics or {})
            ev_iso = m.scheduled_date.isoformat() if m.scheduled_date else None
            div_lbl = get_level_meta(m.division.value).short

            # 1. Comeback 0-2 -> 3-2
            if ms_m.get("comeback_from_0_2") and m.winner_team_id is not None:
                w_name = h_name if m.winner_team_id == m.home_team_id else a_name
                l_name = a_name if m.winner_team_id == m.home_team_id else h_name
                items.append(
                    {
                        "feed_id": f"hl-cb02-{m.id}",
                        "kind": "highlight",
                        "criterion_code": "TARGETED_COMEBACK_0_2",
                        "category": "match",
                        "title": "Remontada 0–2 → 3–2",
                        "headline": f"{w_name} renverse {l_name} après avoir été mené 0–2",
                        "summary": f"{m.pool_code} ({div_lbl}) · Score {m.home_sets}–{m.away_sets}.",
                        "highlight_value": "3–2 (0–2)",
                        "route": f"/matches/{m.id}",
                        "match_id": m.id,
                        "event_date": ev_iso,
                        "relevance_score": round(1.55 * boost, 3),
                        "matched_entities": matched,
                        "metadata": {"division": m.division.value, "pool_code": m.pool_code},
                    }
                )

            # 2. Tie-break thriller / ultra close finish
            elif m.tiebreak_played or (
                m.home_sets is not None and m.away_sets is not None and m.home_sets + m.away_sets == 5
            ):
                w_name = h_name if m.winner_team_id == m.home_team_id else a_name
                l_name = a_name if m.winner_team_id == m.home_team_id else h_name
                sets_txt = " · ".join(f"{hs}-{as_}" for _, hs, as_ in sets_by_match.get(m.id, []))
                items.append(
                    {
                        "feed_id": f"hl-tb-{m.id}",
                        "kind": "highlight",
                        "criterion_code": "TARGETED_TIEBREAK",
                        "category": "match",
                        "title": "Thriller en 5 sets",
                        "headline": f"{w_name} s'impose au tie-break face à {l_name} ({m.home_sets}–{m.away_sets})",
                        "summary": f"{m.pool_code} ({div_lbl}){f' · {sets_txt}' if sets_txt else ''}.",
                        "highlight_value": "3–2",
                        "route": f"/matches/{m.id}",
                        "match_id": m.id,
                        "event_date": ev_iso,
                        "relevance_score": round(1.25 * boost, 3),
                        "matched_entities": matched,
                        "metadata": {"division": m.division.value, "pool_code": m.pool_code},
                    }
                )

            # 3. Overtime set in followed match
            for _num, hs, as_ in sets_by_match.get(m.id, []):
                hi = max(hs, as_)
                lo = min(hs, as_)
                if hi - lo == 2 and ((_num < 5 and hi >= 27) or (_num == 5 and hi >= 17)):
                    items.append(
                        {
                            "feed_id": f"hl-setot-{m.id}-{_num}",
                            "kind": "highlight",
                            "criterion_code": "TARGETED_SET_OVERTIME",
                            "category": "set",
                            "title": "Set sous tension",
                            "headline": f"Set {_num} accroché ({hs}–{as_}) entre {h_name} et {a_name}",
                            "summary": f"{m.pool_code} ({div_lbl}) · Score final {m.home_sets}–{m.away_sets}.",
                            "highlight_value": f"{hs}–{as_}",
                            "route": f"/matches/{m.id}",
                            "match_id": m.id,
                            "event_date": ev_iso,
                            "relevance_score": round(1.18 * boost, 3),
                            "matched_entities": matched,
                            "metadata": {"set_number": _num, "pool_code": m.pool_code},
                        }
                    )
                    break

            # 4. Comeback in a set (>= 5 pts overcome)
            best_def = 0
            best_set_n = 0
            best_w_name = ""
            for s_dict in cast(list[dict[str, Any]], ms_m.get("sets") or []):
                d_over = int(s_dict.get("max_deficit_overcome_winner", 0) or 0)
                if d_over >= 5 and d_over > best_def:
                    best_def = d_over
                    best_set_n = int(s_dict.get("set_number", 0) or 0)
                    w_side = s_dict.get("winner_side")
                    best_w_name = h_name if w_side == "HOME" else a_name
            if best_def >= 5:
                items.append(
                    {
                        "feed_id": f"hl-setcb-{m.id}",
                        "kind": "highlight",
                        "criterion_code": "TARGETED_SET_COMEBACK",
                        "category": "set",
                        "title": "Grosse remontée dans un set",
                        "headline": f"{best_w_name} efface un retard de {best_def} pts au set {best_set_n}",
                        "summary": f"{h_name} vs {a_name} · {m.pool_code} ({div_lbl}).",
                        "highlight_value": f"-{best_def} pts",
                        "route": f"/matches/{m.id}",
                        "match_id": m.id,
                        "event_date": ev_iso,
                        "relevance_score": round(1.22 * boost, 3),
                        "matched_entities": matched,
                        "metadata": {"pool_code": m.pool_code},
                    }
                )

        # B. Followed Player individual performances in recent matches
        if scopes["players"]:
            p_names = {
                pid: fname
                for pid, fname in self.session.execute(
                    select(PersonModel.id, PersonModel.full_name).where(PersonModel.id.in_(list(scopes["players"])))
                )
            }
            recent_mids = [m.id for m in played_matches]
            for ch in chunked(recent_mids, size=400):
                pms_rows = self.session.execute(
                    select(
                        PlayerMatchStatisticsModel.match_id,
                        PlayerMatchStatisticsModel.person_id,
                        PlayerMatchStatisticsModel.team_season_id,
                        PlayerMatchStatisticsModel.points_won_serving,
                        PlayerMatchStatisticsModel.max_service_run,
                        PlayerMatchStatisticsModel.sets_played,
                        PlayerMatchStatisticsModel.metrics,
                    ).where(
                        PlayerMatchStatisticsModel.match_id.in_(ch),
                        PlayerMatchStatisticsModel.person_id.in_(list(scopes["players"])),
                    )
                ).all()
                for pms in pms_rows:
                    m = match_by_id.get(pms.match_id)
                    if m is None:
                        continue
                    pname = p_names.get(pms.person_id, f"Joueur #{pms.person_id}")
                    tname = ts_map[pms.team_season_id]["name"] if pms.team_season_id in ts_map else "Équipe"
                    opp_id = m.away_team_id if pms.team_season_id == m.home_team_id else m.home_team_id
                    opp_name = ts_map[opp_id]["name"] if opp_id in ts_map else "Adversaire"
                    pm = cast(dict[str, Any], pms.metrics or {})
                    bp_pct = float(pm.get("break_point_pct") or 0.0)
                    mp_saved = int(pm.get("serves_under_mp_saved", 0) or 0)
                    won = m.winner_team_id == pms.team_season_id
                    matched = [scopes["follows_by_key"][("player", pms.person_id)]]
                    boost = self._relevance_boost(matched)
                    ev_iso = m.scheduled_date.isoformat() if m.scheduled_date else None

                    if mp_saved >= 1 and won:
                        items.append(
                            {
                                "feed_id": f"hl-pl-mp-{m.id}-{pms.person_id}",
                                "kind": "highlight",
                                "criterion_code": "TARGETED_PLAYER_CLUTCH",
                                "category": "player",
                                "title": "Moment décisif au service",
                                "headline": f"{pname} ({tname}) sauve {mp_saved} balle(s) de match contre {opp_name}",
                                "summary": (
                                    f"Victoire {m.home_sets}–{m.away_sets} · {pms.points_won_serving} BP inscrits."
                                ),
                                "highlight_value": f"{mp_saved} BM sauv.",
                                "route": f"/matches/{m.id}",
                                "match_id": m.id,
                                "event_date": ev_iso,
                                "relevance_score": round(1.42 * boost, 3),
                                "matched_entities": matched,
                                "metadata": {"person_id": pms.person_id},
                            }
                        )
                    elif pms.max_service_run >= 5:
                        items.append(
                            {
                                "feed_id": f"hl-pl-srv-{m.id}-{pms.person_id}",
                                "kind": "highlight",
                                "criterion_code": "TARGETED_PLAYER_SERVICE_RUN",
                                "category": "player",
                                "title": "Série au service",
                                "headline": f"{pname} aligne {pms.max_service_run} services de suite face à {opp_name}",
                                "summary": (
                                    f"{tname} ({m.home_sets}–{m.away_sets}) · "
                                    f"{pms.points_won_serving} BP ({bp_pct:.0f}%)."
                                ),
                                "highlight_value": f"{pms.max_service_run} srv",
                                "route": f"/players/{pms.person_id}",
                                "match_id": m.id,
                                "event_date": ev_iso,
                                "relevance_score": round(1.30 * boost, 3),
                                "matched_entities": matched,
                                "metadata": {"person_id": pms.person_id},
                            }
                        )
                    elif pms.points_won_serving >= 6:
                        items.append(
                            {
                                "feed_id": f"hl-pl-bp-{m.id}-{pms.person_id}",
                                "kind": "highlight",
                                "criterion_code": "TARGETED_PLAYER_PERFORMANCE",
                                "category": "player",
                                "title": "Performance joueur suivi",
                                "headline": f"{pname} inscrit {pms.points_won_serving} points au service vs {opp_name}",
                                "summary": f"{tname} · {bp_pct:.0f}% de break points · {pms.sets_played} set(s) joués.",
                                "highlight_value": f"{pms.points_won_serving} BP",
                                "route": f"/players/{pms.person_id}",
                                "match_id": m.id,
                                "event_date": ev_iso,
                                "relevance_score": round(1.16 * boost, 3),
                                "matched_entities": matched,
                                "metadata": {"person_id": pms.person_id},
                            }
                        )

        # C. Followed Team active win streaks (>= 3)
        if scopes["all_team_ids"]:
            for ch in chunked(list(scopes["all_team_ids"]), size=400):
                for ts_id, tname, pool_code, st_metrics in self.session.execute(
                    select(
                        TeamSeasonModel.id,
                        TeamSeasonModel.name,
                        PoolModel.code,
                        TeamSeasonStatisticsModel.metrics,
                    )
                    .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
                    .join(TeamSeasonStatisticsModel, TeamSeasonStatisticsModel.team_season_id == TeamSeasonModel.id)
                    .where(TeamSeasonModel.id.in_(ch))
                ):
                    streak = int((st_metrics or {}).get("current_win_streak", 0) or 0)
                    if streak >= 3:
                        matched: list[dict[str, Any]] = []
                        if ("team", ts_id) in scopes["follows_by_key"]:
                            matched.append(scopes["follows_by_key"][("team", ts_id)])
                        cid = scopes["club_team_ids"].get(ts_id)
                        if cid is not None and ("club", cid) in scopes["follows_by_key"]:
                            matched.append(scopes["follows_by_key"][("club", cid)])
                        if matched:
                            boost = self._relevance_boost(matched)
                            items.append(
                                {
                                    "feed_id": f"hl-streak-team-{ts_id}",
                                    "kind": "highlight",
                                    "criterion_code": "TARGETED_TEAM_STREAK",
                                    "category": "streak",
                                    "title": "Série en cours",
                                    "headline": f"{tname} reste sur {streak} victoires consécutives",
                                    "summary": f"Dynamique actuelle en poule {pool_code}.",
                                    "highlight_value": f"{streak} V de suite",
                                    "route": f"/teams/{ts_id}",
                                    "match_id": None,
                                    "event_date": played_matches[0].scheduled_date.isoformat()
                                    if played_matches and played_matches[0].scheduled_date
                                    else None,
                                    "relevance_score": round(1.24 * boost, 3),
                                    "matched_entities": matched,
                                    "metadata": {"streak": streak, "pool_code": pool_code},
                                }
                            )

        # D. Followed Club recent weekend digest
        if scopes["clubs"]:
            club_tally: dict[int, dict[str, Any]] = defaultdict(
                lambda: {"played": 0, "wins": 0, "last_date": None}
            )
            for m in played_matches:
                if m.winner_team_id is None:
                    continue
                for tid in (m.home_team_id, m.away_team_id):
                    cid = scopes["club_team_ids"].get(tid)
                    if cid is None:
                        continue
                    ct = club_tally[cid]
                    ct["played"] += 1
                    if m.winner_team_id == tid:
                        ct["wins"] += 1
                    if m.scheduled_date and (ct["last_date"] is None or m.scheduled_date > ct["last_date"]):
                        ct["last_date"] = m.scheduled_date

            for cid, ct in club_tally.items():
                if ct["played"] >= 2 and ("club", cid) in scopes["follows_by_key"]:
                    follow_info = scopes["follows_by_key"][("club", cid)]
                    boost = self._relevance_boost([follow_info])
                    pct = round(ct["wins"] / ct["played"] * 100.0)
                    items.append(
                        {
                            "feed_id": f"hl-club-digest-{cid}",
                            "kind": "highlight",
                            "criterion_code": "TARGETED_CLUB_DIGEST",
                            "category": "club",
                            "title": "Bilan récent du club",
                            "headline": (
                                f"{follow_info['label']} : {ct['wins']}/{ct['played']} victoire(s) sur la période"
                            ),
                            "summary": f"{pct} % de réussite sur les dernières rencontres disputées.",
                            "highlight_value": f"{ct['wins']}/{ct['played']} V",
                            "route": f"/clubs/{cid}",
                            "match_id": None,
                            "event_date": ct["last_date"].isoformat() if ct["last_date"] else None,
                            "relevance_score": round((1.28 if ct["wins"] == ct["played"] else 1.08) * boost, 3),
                            "matched_entities": [follow_info],
                            "metadata": {"wins": ct["wins"], "played": ct["played"]},
                        }
                    )

        return items

    def _merge_highlights(
        self,
        global_items: list[dict[str, Any]],
        targeted_items: list[dict[str, Any]],
        scopes: dict[str, Any],
    ) -> list[dict[str, Any]]:
        seen_matches: set[int] = set()
        seen_ids: set[str] = set()
        merged: list[dict[str, Any]] = []

        # Prefer global curated items first when they match a match_id, then add targeted ones
        all_candidates = sorted(
            global_items + targeted_items,
            key=lambda x: (-float(x["relevance_score"]), str(x.get("event_date") or "")),
        )
        crit_counter: Counter[str] = Counter()
        for item in all_candidates:
            fid = str(item["feed_id"])
            if fid in seen_ids:
                continue
            mid = item.get("match_id")
            if mid is not None and mid in seen_matches and item.get("category") != "player":
                continue
            if crit_counter[item["criterion_code"]] >= 6:
                continue
            seen_ids.add(fid)
            if mid is not None and item.get("category") != "player":
                seen_matches.add(int(mid))
            crit_counter[item["criterion_code"]] += 1
            merged.append(item)
        return merged

    def _build_result_items(
        self,
        played_matches: list[Any],
        *,
        scopes: dict[str, Any],
        ts_map: dict[int, dict[str, Any]],
        sets_by_match: dict[int, list[tuple[int, int, int]]],
    ) -> list[dict[str, Any]]:
        from spyke.web.levels import get_level_meta

        results: list[dict[str, Any]] = []
        for m in played_matches[:50]:
            matched = self._matched_entities_for_match(m, scopes)
            if not matched:
                continue
            h_info = ts_map.get(m.home_team_id or -1, {"name": "Domicile", "logo_url": None, "colors": []})
            a_info = ts_map.get(m.away_team_id or -1, {"name": "Extérieur", "logo_url": None, "colors": []})
            sets_txt = " · ".join(f"{hs}-{as_}" for _, hs, as_ in sets_by_match.get(m.id, []))
            div_meta = get_level_meta(m.division.value).to_dict()

            # Determine perspective outcome if a followed team/club played
            outcome: str | None = None
            for tid in (m.home_team_id, m.away_team_id):
                if tid is not None and (tid in scopes["all_team_ids"]):
                    if m.winner_team_id is not None:
                        outcome = "Victoire" if m.winner_team_id == tid else "Défaite"
                    break

            boost = self._relevance_boost(matched)
            h_sets = m.home_sets if m.home_sets is not None else "—"
            a_sets = m.away_sets if m.away_sets is not None else "—"
            results.append(
                {
                    "feed_id": f"res-{m.id}",
                    "kind": "result",
                    "criterion_code": "RECENT_RESULT",
                    "category": "result",
                    "title": outcome or "Résultat récent",
                    "headline": f"{h_info['name']} {h_sets}–{a_sets} {a_info['name']}",
                    "summary": f"{m.pool_code} ({div_meta['short']}){f' · {sets_txt}' if sets_txt else ''}",
                    "highlight_value": f"{h_sets}–{a_sets}",
                    "route": f"/matches/{m.id}",
                    "match_id": m.id,
                    "event_date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "relevance_score": round(0.95 * boost, 3),
                    "matched_entities": matched,
                    "metadata": {
                        "outcome": outcome,
                        "pool_code": m.pool_code,
                        "pool_id": m.pool_id,
                        "level_meta": div_meta,
                        "home_name": h_info["name"],
                        "away_name": a_info["name"],
                        "home_logo_url": h_info["logo_url"],
                        "away_logo_url": a_info["logo_url"],
                        "set_scores": [f"{hs}-{as_}" for _, hs, as_ in sets_by_match.get(m.id, [])],
                        "has_fdme": bool(m.has_fdme),
                    },
                }
            )
        return results

    def _build_upcoming_items(
        self,
        upcoming_matches: list[Any],
        *,
        scopes: dict[str, Any],
        ts_map: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        from spyke.web.levels import get_level_meta

        upcoming: list[dict[str, Any]] = []
        for m in upcoming_matches:
            matched = self._matched_entities_for_match(m, scopes)
            if not matched:
                continue
            h_info = ts_map.get(m.home_team_id or -1, {"name": "Domicile", "logo_url": None})
            a_info = ts_map.get(m.away_team_id or -1, {"name": "Extérieur", "logo_url": None})
            div_meta = get_level_meta(m.division.value).to_dict()
            t_str = m.scheduled_time.strftime("%H:%M") if m.scheduled_time else None
            venue_lbl = " · ".join(p for p in (m.venue_name, m.venue_city) if p)
            boost = self._relevance_boost(matched)
            upcoming.append(
                {
                    "feed_id": f"up-{m.id}",
                    "kind": "upcoming",
                    "criterion_code": "UPCOMING_FIXTURE",
                    "category": "upcoming",
                    "title": "Match à venir",
                    "headline": f"{h_info['name']} vs {a_info['name']}",
                    "summary": " · ".join(
                        p for p in (f"{m.pool_code} ({div_meta['short']})", t_str, venue_lbl) if p
                    ),
                    "highlight_value": t_str or "À venir",
                    "route": f"/matches/{m.id}",
                    "match_id": m.id,
                    "event_date": m.scheduled_date.isoformat() if m.scheduled_date else None,
                    "relevance_score": round(0.92 * boost, 3),
                    "matched_entities": matched,
                    "metadata": {
                        "scheduled_time": t_str,
                        "venue_label": venue_lbl or None,
                        "pool_code": m.pool_code,
                        "pool_id": m.pool_id,
                        "level_meta": div_meta,
                        "home_name": h_info["name"],
                        "away_name": a_info["name"],
                        "home_logo_url": h_info["logo_url"],
                        "away_logo_url": a_info["logo_url"],
                    },
                }
            )
        return upcoming
