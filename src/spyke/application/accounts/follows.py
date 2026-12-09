"""Followed entities management, rich metadata hydration, and contextual suggestions."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from spyke.application.accounts.types import (
    ENTITY_TYPE_LABELS,
    ENTITY_TYPE_ROUTES,
    validate_entity_type,
)
from spyke.infrastructure.database.models.models import (
    ClubModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    EntityModel,
    EntityStatisticsModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerMatchStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    RefereeCareerStatisticsModel,
    SeasonModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    UserFollowModel,
    VenueModel,
)


class FollowService:
    """CRUD, hydration, and smart suggestions for a user's followed volleyball entities."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def entity_exists(self, entity_type: str, entity_id: int) -> bool:
        """Check whether the target entity exists in the canonical database."""
        et = validate_entity_type(entity_type)
        if et in {"player", "coach", "referee"}:
            return self.session.scalar(select(PersonModel.id).where(PersonModel.id == entity_id)) is not None
        if et == "club":
            return self.session.scalar(select(ClubModel.id).where(ClubModel.id == entity_id)) is not None
        if et == "team":
            return self.session.scalar(select(TeamSeasonModel.id).where(TeamSeasonModel.id == entity_id)) is not None
        if et == "pool":
            return self.session.scalar(select(PoolModel.id).where(PoolModel.id == entity_id)) is not None
        if et == "competition":
            return self.session.scalar(select(CompetitionModel.id).where(CompetitionModel.id == entity_id)) is not None
        if et == "venue":
            return self.session.scalar(select(VenueModel.id).where(VenueModel.id == entity_id)) is not None
        if et == "entity":
            return self.session.scalar(select(EntityModel.id).where(EntityModel.id == entity_id)) is not None
        return False

    def follow_entity(
        self,
        user_id: int,
        entity_type: str,
        entity_id: int,
        *,
        is_pinned: bool = False,
        notify_news: bool = True,
        note: str | None = None,
    ) -> UserFollowModel:
        """Follow an entity (idempotent), raising ``KeyError`` if the target entity does not exist."""
        et = validate_entity_type(entity_type)
        if not self.entity_exists(et, entity_id):
            raise KeyError(f"{ENTITY_TYPE_LABELS[et]} #{entity_id} introuvable.")

        existing = self.session.scalar(
            select(UserFollowModel).where(
                UserFollowModel.user_id == user_id,
                UserFollowModel.entity_type == et,
                UserFollowModel.entity_id == entity_id,
            )
        )
        clean_note = (note or "").strip()[:200] or None
        if existing is not None:
            if is_pinned:
                existing.is_pinned = True
            existing.notify_news = notify_news
            if note is not None:
                existing.note = clean_note
            self.session.commit()
            self.session.refresh(existing)
            return existing

        follow = UserFollowModel(
            user_id=user_id,
            entity_type=et,
            entity_id=entity_id,
            is_pinned=is_pinned,
            notify_news=notify_news,
            note=clean_note,
            created_at=datetime.now(UTC),
        )
        self.session.add(follow)
        self.session.commit()
        self.session.refresh(follow)
        return follow

    def update_follow(
        self,
        user_id: int,
        entity_type: str,
        entity_id: int,
        *,
        is_pinned: bool | None = None,
        notify_news: bool | None = None,
        note: str | None = None,
    ) -> UserFollowModel:
        """Update pin, news preference, or note on an existing followed entity."""
        et = validate_entity_type(entity_type)
        follow = self.session.scalar(
            select(UserFollowModel).where(
                UserFollowModel.user_id == user_id,
                UserFollowModel.entity_type == et,
                UserFollowModel.entity_id == entity_id,
            )
        )
        if follow is None:
            raise KeyError("Suivi introuvable.")
        if is_pinned is not None:
            follow.is_pinned = is_pinned
        if notify_news is not None:
            follow.notify_news = notify_news
        if note is not None:
            follow.note = note.strip()[:200] or None
        self.session.commit()
        self.session.refresh(follow)
        return follow

    def unfollow_entity(self, user_id: int, entity_type: str, entity_id: int) -> bool:
        """Remove a followed entity. Returns True if a row was deleted."""
        et = validate_entity_type(entity_type)
        follow = self.session.scalar(
            select(UserFollowModel).where(
                UserFollowModel.user_id == user_id,
                UserFollowModel.entity_type == et,
                UserFollowModel.entity_id == entity_id,
            )
        )
        if follow is None:
            return False
        self.session.delete(follow)
        self.session.commit()
        return True

    def is_following(self, user_id: int, entity_type: str, entity_id: int) -> bool:
        """Return True if the user currently follows ``(entity_type, entity_id)``."""
        et = validate_entity_type(entity_type)
        return (
            self.session.scalar(
                select(UserFollowModel.id).where(
                    UserFollowModel.user_id == user_id,
                    UserFollowModel.entity_type == et,
                    UserFollowModel.entity_id == entity_id,
                )
            )
            is not None
        )

    def get_followed_map(self, user_id: int) -> dict[str, list[int]]:
        """Return ``{entity_type: [entity_id, ...]}`` for quick client-side lookup."""
        rows = self.session.scalars(select(UserFollowModel).where(UserFollowModel.user_id == user_id)).all()
        grouped: dict[str, list[int]] = defaultdict(list)
        for row in rows:
            grouped[row.entity_type].append(row.entity_id)
        return dict(grouped)

    def hydrate_follow(self, follow: UserFollowModel) -> dict[str, Any] | None:
        """Hydrate a single follow row."""
        items = self._hydrate_rows([follow])
        return items[0] if items else None

    def list_followed_entities(self, user_id: int) -> dict[str, Any]:
        """List all entities followed by ``user_id`` with hydrated metadata and counts."""
        rows = list(
            self.session.scalars(
                select(UserFollowModel)
                .where(UserFollowModel.user_id == user_id)
                .order_by(desc(UserFollowModel.is_pinned), desc(UserFollowModel.created_at))
            ).all()
        )
        items = self._hydrate_rows(rows)
        counts_by_type: dict[str, int] = defaultdict(int)
        for item in items:
            counts_by_type[item["entity_type"]] += 1
        followed_map: dict[str, list[int]] = defaultdict(list)
        for r in rows:
            followed_map[r.entity_type].append(r.entity_id)
        return {
            "items": items,
            "total": len(items),
            "counts_by_type": dict(counts_by_type),
            "followed_map": dict(followed_map),
        }

    def _hydrate_rows(self, rows: list[UserFollowModel]) -> list[dict[str, Any]]:
        if not rows:
            return []

        from spyke.web.geo import parse_club_colors
        from spyke.web.levels import get_level_meta
        from spyke.web.logos import club_public_logo_url

        ids_by_type: dict[str, list[int]] = defaultdict(list)
        for r in rows:
            ids_by_type[r.entity_type].append(r.entity_id)

        meta_map: dict[tuple[str, int], dict[str, Any]] = {}

        # Persons (player / coach / referee)
        person_ids = list(
            {
                *ids_by_type.get("player", []),
                *ids_by_type.get("coach", []),
                *ids_by_type.get("referee", []),
            }
        )
        if person_ids:
            persons = {
                p.id: p for p in self.session.scalars(select(PersonModel).where(PersonModel.id.in_(person_ids))).all()
            }
            p_stats = {
                s.person_id: s
                for s in self.session.scalars(
                    select(PlayerCareerStatisticsModel).where(PlayerCareerStatisticsModel.person_id.in_(person_ids))
                ).all()
            }
            c_stats = {
                s.person_id: s
                for s in self.session.scalars(
                    select(CoachCareerStatisticsModel).where(CoachCareerStatisticsModel.person_id.in_(person_ids))
                ).all()
            }
            r_stats = {
                s.person_id: s
                for s in self.session.scalars(
                    select(RefereeCareerStatisticsModel).where(RefereeCareerStatisticsModel.person_id.in_(person_ids))
                ).all()
            }
            for pid in ids_by_type.get("player", []):
                p = persons.get(pid)
                if p is None:
                    continue
                st = p_stats.get(pid)
                fallback_sub = f"Licence {p.licence}" if p.licence else ""
                stat_txt = f"{st.matches_played} MJ · {st.wins}V" if st else fallback_sub
                meta_map[("player", pid)] = {
                    "name": p.full_name,
                    "subtitle": f"Licence {p.licence}" if p.licence else "Joueur FFVB",
                    "stat_summary": stat_txt,
                    "logo_url": None,
                    "colors": [],
                    "level_meta": None,
                }
            for pid in ids_by_type.get("coach", []):
                p = persons.get(pid)
                if p is None:
                    continue
                st = c_stats.get(pid)
                stat_txt = f"{st.matches_coached} M dirigés · {st.wins}V" if st else "Coach / Staff"
                meta_map[("coach", pid)] = {
                    "name": p.full_name,
                    "subtitle": f"Licence {p.licence}" if p.licence else "Coach FFVB",
                    "stat_summary": stat_txt,
                    "logo_url": None,
                    "colors": [],
                    "level_meta": None,
                }
            for pid in ids_by_type.get("referee", []):
                p = persons.get(pid)
                if p is None:
                    continue
                st = r_stats.get(pid)
                stat_txt = f"{st.matches_officiated} M officiés" if st else "Arbitre officiel"
                meta_map[("referee", pid)] = {
                    "name": p.full_name,
                    "subtitle": f"Licence {p.licence}" if p.licence else "Arbitre FFVB",
                    "stat_summary": stat_txt,
                    "logo_url": None,
                    "colors": [],
                    "level_meta": None,
                }

        # Clubs
        club_ids = ids_by_type.get("club", [])
        if club_ids:
            c_stats = {
                s.club_id: s
                for s in self.session.scalars(
                    select(ClubStatisticsModel).where(ClubStatisticsModel.club_id.in_(club_ids))
                ).all()
            }
            for c in self.session.scalars(select(ClubModel).where(ClubModel.id.in_(club_ids))).all():
                st = c_stats.get(c.id)
                loc = f"{c.city or ''}{f' ({c.department})' if c.department else ''}".strip()
                stat_txt = f"{st.matches_played} MJ · {st.wins}V" if st else c.code_ffvb
                meta_map[("club", c.id)] = {
                    "name": c.name,
                    "subtitle": loc or f"Club {c.code_ffvb}",
                    "stat_summary": stat_txt,
                    "logo_url": club_public_logo_url(c),
                    "colors": parse_club_colors(c.colors),
                    "level_meta": None,
                }

        # Teams (TeamSeasonModel)
        team_ids = ids_by_type.get("team", [])
        if team_ids:
            ts_rows = self.session.execute(
                select(TeamSeasonModel, PoolModel, SeasonModel, ClubModel)
                .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
                .join(SeasonModel, TeamSeasonModel.season_id == SeasonModel.id)
                .outerjoin(ClubModel, TeamSeasonModel.club_id == ClubModel.id)
                .where(TeamSeasonModel.id.in_(team_ids))
            ).all()
            t_stats = {
                s.team_season_id: s
                for s in self.session.scalars(
                    select(TeamSeasonStatisticsModel).where(TeamSeasonStatisticsModel.team_season_id.in_(team_ids))
                ).all()
            }
            for ts, pool, season, club in ts_rows:
                st = t_stats.get(ts.id)
                stat_txt = f"{st.wins}V–{st.losses}D · {st.matches_played} MJ" if st else pool.code
                meta_map[("team", ts.id)] = {
                    "name": ts.name,
                    "subtitle": f"{season.code} · Poule {pool.code}",
                    "stat_summary": stat_txt,
                    "logo_url": club_public_logo_url(club) if club else None,
                    "colors": parse_club_colors(club.colors) if club else [],
                    "level_meta": get_level_meta(pool.division.value).to_dict(),
                }

        # Pools
        pool_ids = ids_by_type.get("pool", [])
        if pool_ids:
            p_rows = self.session.execute(
                select(PoolModel, SeasonModel, EntityModel)
                .join(SeasonModel, PoolModel.season_id == SeasonModel.id)
                .join(EntityModel, PoolModel.organizer_id == EntityModel.id)
                .where(PoolModel.id.in_(pool_ids))
            ).all()
            pl_stats = {
                s.pool_id: s
                for s in self.session.scalars(
                    select(PoolStatisticsModel).where(PoolStatisticsModel.pool_id.in_(pool_ids))
                ).all()
            }
            for pool, season, ent in p_rows:
                st = pl_stats.get(pool.id)
                stat_txt = f"{st.matches_played} MJ" if st else ent.code_ffvb
                meta_map[("pool", pool.id)] = {
                    "name": f"{pool.code} — {pool.name}",
                    "subtitle": f"{season.code} · {ent.name}",
                    "stat_summary": stat_txt,
                    "logo_url": None,
                    "colors": [],
                    "level_meta": get_level_meta(pool.division.value).to_dict(),
                }

        # Competitions
        comp_ids = ids_by_type.get("competition", [])
        if comp_ids:
            comp_rows = self.session.execute(
                select(CompetitionModel, SeasonModel, EntityModel)
                .join(SeasonModel, CompetitionModel.season_id == SeasonModel.id)
                .join(EntityModel, CompetitionModel.organizer_id == EntityModel.id)
                .where(CompetitionModel.id.in_(comp_ids))
            ).all()
            cp_stats = {
                s.competition_id: s
                for s in self.session.scalars(
                    select(CompetitionStatisticsModel).where(CompetitionStatisticsModel.competition_id.in_(comp_ids))
                ).all()
            }
            for comp, season, ent in comp_rows:
                st = cp_stats.get(comp.id)
                stat_txt = f"{st.matches_played} MJ" if st else comp.echelon.value
                meta_map[("competition", comp.id)] = {
                    "name": comp.name,
                    "subtitle": f"{season.code} · {ent.name}",
                    "stat_summary": stat_txt,
                    "logo_url": None,
                    "colors": [],
                    "level_meta": None,
                }

        # Venues
        venue_ids = ids_by_type.get("venue", [])
        if venue_ids:
            for v in self.session.scalars(select(VenueModel).where(VenueModel.id.in_(venue_ids))).all():
                meta_map[("venue", v.id)] = {
                    "name": v.name,
                    "subtitle": f"{v.postal_code or ''} {v.city or ''}".strip() or "Salle / Gymnase",
                    "stat_summary": "Salle FFVB",
                    "logo_url": None,
                    "colors": [],
                    "level_meta": None,
                }

        # Governing entities (Leagues / Committees)
        ent_ids = ids_by_type.get("entity", [])
        if ent_ids:
            e_stats = {
                s.entity_id: s
                for s in self.session.scalars(
                    select(EntityStatisticsModel).where(EntityStatisticsModel.entity_id.in_(ent_ids))
                ).all()
            }
            for ent in self.session.scalars(select(EntityModel).where(EntityModel.id.in_(ent_ids))).all():
                st = e_stats.get(ent.id)
                stat_txt = f"{st.matches_played} MJ" if st else ent.code_ffvb
                meta_map[("entity", ent.id)] = {
                    "name": ent.name,
                    "subtitle": f"{ent.echelon.value} · {ent.code_ffvb}",
                    "stat_summary": stat_txt,
                    "logo_url": None,
                    "colors": [],
                    "level_meta": None,
                }

        out: list[dict[str, Any]] = []
        for r in rows:
            info = meta_map.get((r.entity_type, r.entity_id))
            if info is None:
                continue
            route_prefix = ENTITY_TYPE_ROUTES[r.entity_type]
            out.append(
                {
                    "id": r.id,
                    "entity_type": r.entity_type,
                    "entity_type_label": ENTITY_TYPE_LABELS[r.entity_type],
                    "entity_id": r.entity_id,
                    "name": info["name"],
                    "subtitle": info["subtitle"],
                    "stat_summary": info["stat_summary"],
                    "route": f"{route_prefix}/{r.entity_id}",
                    "logo_url": info["logo_url"],
                    "colors": info["colors"],
                    "level_meta": info["level_meta"],
                    "is_pinned": r.is_pinned,
                    "notify_news": r.notify_news,
                    "note": r.note,
                    "followed_at": r.created_at.isoformat(),
                }
            )
        return out

    def get_follow_suggestions(self, user_id: int, *, limit: int = 8) -> list[dict[str, Any]]:
        """Suggest related clubs, teams, pools, or leagues based on what the user already follows."""
        rows = list(self.session.scalars(select(UserFollowModel).where(UserFollowModel.user_id == user_id)).all())
        already = {(r.entity_type, r.entity_id) for r in rows}
        suggestions: list[tuple[str, int, str]] = []

        followed_players = [r.entity_id for r in rows if r.entity_type == "player"]
        followed_clubs = [r.entity_id for r in rows if r.entity_type == "club"]
        followed_teams = [r.entity_id for r in rows if r.entity_type == "team"]

        # From followed players -> suggest their most recent team & club
        if followed_players:
            pms_rows = self.session.execute(
                select(PlayerMatchStatisticsModel.person_id, TeamSeasonModel.id, TeamSeasonModel.club_id)
                .join(TeamSeasonModel, PlayerMatchStatisticsModel.team_season_id == TeamSeasonModel.id)
                .where(PlayerMatchStatisticsModel.person_id.in_(followed_players[:10]))
                .order_by(desc(TeamSeasonModel.season_id))
                .limit(20)
            ).all()
            for _pid, ts_id, cid in pms_rows:
                if ("team", ts_id) not in already:
                    suggestions.append(("team", ts_id, "Équipe d'un joueur suivi"))
                if cid is not None and ("club", cid) not in already:
                    suggestions.append(("club", cid, "Club d'un joueur suivi"))

        # From followed teams -> suggest their club & pool
        if followed_teams:
            for _ts_id, cid, pool_id in self.session.execute(
                select(TeamSeasonModel.id, TeamSeasonModel.club_id, TeamSeasonModel.pool_id).where(
                    TeamSeasonModel.id.in_(followed_teams[:10])
                )
            ).all():
                if cid is not None and ("club", cid) not in already:
                    suggestions.append(("club", cid, "Club d'une équipe suivie"))
                if ("pool", pool_id) not in already:
                    suggestions.append(("pool", pool_id, "Poule d'une équipe suivie"))

        # From followed clubs -> suggest latest season active teams & league
        if followed_clubs:
            latest_sid = self.session.scalar(select(SeasonModel.id).order_by(desc(SeasonModel.start_year)).limit(1))
            if latest_sid is not None:
                for ts_id, _cid in self.session.execute(
                    select(TeamSeasonModel.id, TeamSeasonModel.club_id)
                    .where(TeamSeasonModel.club_id.in_(followed_clubs[:10]), TeamSeasonModel.season_id == latest_sid)
                    .limit(12)
                ).all():
                    if ("team", ts_id) not in already:
                        suggestions.append(("team", ts_id, "Équipe du club suivi"))
            for _cid, lid in self.session.execute(
                select(ClubModel.id, ClubModel.league_id).where(ClubModel.id.in_(followed_clubs[:10]))
            ).all():
                if lid is not None and ("entity", lid) not in already:
                    suggestions.append(("entity", lid, "Ligue du club suivi"))

        # Deduplicate while preserving order
        seen: set[tuple[str, int]] = set()
        unique_pairs: list[tuple[str, int, str]] = []
        for et, eid, reason in suggestions:
            if (et, eid) in seen or (et, eid) in already:
                continue
            seen.add((et, eid))
            unique_pairs.append((et, eid, reason))
            if len(unique_pairs) >= limit:
                break

        if not unique_pairs:
            return []

        synthetic_rows = [
            UserFollowModel(
                id=0,
                user_id=user_id,
                entity_type=et,
                entity_id=eid,
                is_pinned=False,
                notify_news=True,
                note=None,
                created_at=datetime.now(UTC),
            )
            for et, eid, _ in unique_pairs
        ]
        hydrated = self._hydrate_rows(synthetic_rows)
        reason_map = {(et, eid): reason for et, eid, reason in unique_pairs}
        for item in hydrated:
            item["reason"] = reason_map.get((item["entity_type"], item["entity_id"]), "Suggestion")
        return hydrated
