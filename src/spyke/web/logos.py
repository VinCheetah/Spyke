"""Query and verification helpers for club logo management in Spyke Web."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from spyke.application.logos.service import PUBLIC_LOGO_STATUSES
from spyke.infrastructure.database.models.models import (
    ClubModel,
    CompetitionModel,
    PoolModel,
    TeamSeasonModel,
)
from spyke.infrastructure.logos.image_utils import club_logos_dir, inspect_cached_logo_file
from spyke.web.common import paginate
from spyke.web.geo import department_info, normalize_department_code, parse_club_colors


def club_public_logo_url(club: ClubModel) -> str | None:
    """Return the local logo API URL only when the logo is VERIFIED, IMPROVABLE, or AUTO."""
    if not club.logo_path or club.logo_status not in PUBLIC_LOGO_STATUSES:
        return None
    ver = int(club.logo_updated_at.timestamp()) if club.logo_updated_at else 1
    return f"/api/clubs/{club.id}/logo?v={ver}"


def club_preview_logo_url(club: ClubModel) -> str | None:
    """Return the local logo API URL for any cached logo (including REVIEW previews)."""
    if not club.logo_path:
        return None
    ver = int(club.logo_updated_at.timestamp()) if club.logo_updated_at else 1
    return f"/api/clubs/{club.id}/logo?v={ver}"


def resolve_club_logo_file(session: Session, club_id: int, *, data_dir: Path | None = None) -> tuple[Path, str] | None:
    """Resolve the cached local image file and MIME type for a club."""
    club = session.get(ClubModel, club_id)
    if club is None or not club.logo_path:
        return None
    base_dir = club_logos_dir(data_dir).resolve()
    file_path = (base_dir / club.logo_path).resolve()
    if base_dir not in file_path.parents or not file_path.is_file():
        return None
    mime = club.logo_mime or "application/octet-stream"
    return file_path, mime


def compute_confidence_tier(confidence: float | None, status: str | None) -> str:
    """Classify numeric match confidence into discrete review tiers."""
    if status in ("MISSING", "REJECTED") or confidence is None:
        return "NONE"
    if confidence >= 0.94:
        return "HIGH"
    if confidence >= 0.88:
        return "MEDIUM"
    return "LOW"


def _club_image_quality(
    club: ClubModel,
    *,
    data_dir: Path | None = None,
) -> tuple[bool, int, bool, bool]:
    """Return ``(has_alpha, file_size_bytes, is_low_res, is_banner)`` for a club."""
    has_alpha = False
    file_size_bytes = 0
    if club.logo_path:
        fpath = club_logos_dir(data_dir) / club.logo_path
        has_alpha, file_size_bytes = inspect_cached_logo_file(fpath)
    w, h = club.logo_width, club.logo_height
    is_low_res = bool(w and h and max(w, h) < 96 and club.logo_mime != "image/svg+xml")
    is_banner = bool(w and h and h > 0 and (w / h > 3.2 or w / h < 0.31))
    return has_alpha, file_size_bytes, is_low_res, is_banner


def serialize_club_logo_item(
    club: ClubModel,
    *,
    echelon: str,
    teams_sample: list[str],
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Serialize one club's logo verification state, league/department info, and candidate list."""
    norm_dept = normalize_department_code(club.department)
    dept_meta = department_info(norm_dept) if norm_dept else None
    has_alpha, file_size_bytes, is_low_res, is_banner = _club_image_quality(club, data_dir=data_dir)
    status = club.logo_status or "MISSING"
    return {
        "id": club.id,
        "code_ffvb": club.code_ffvb,
        "name": club.name,
        "city": club.city,
        "department": norm_dept,
        "department_name": dept_meta.name if dept_meta else None,
        "league_id": club.league_id,
        "league_code": club.league.code_ffvb if club.league else None,
        "league_name": club.league.name if club.league else None,
        "website": club.website,
        "colors": parse_club_colors(club.colors),
        "echelon": echelon,
        "teams_sample": teams_sample,
        "logo_status": status,
        "confidence_tier": compute_confidence_tier(club.logo_confidence, status),
        "logo_source": club.logo_source,
        "logo_confidence": club.logo_confidence,
        "logo_match_reason": club.logo_match_reason,
        "logo_external_id": club.logo_external_id,
        "logo_external_name": club.logo_external_name,
        "logo_url": club.logo_url,
        "active_logo_url": club_preview_logo_url(club),
        "logo_width": club.logo_width,
        "logo_height": club.logo_height,
        "logo_mime": club.logo_mime,
        "file_size_bytes": file_size_bytes,
        "has_alpha": has_alpha,
        "is_low_res": is_low_res,
        "is_banner": is_banner,
        "logo_candidates": list(club.logo_candidates or []),
        "logo_updated_at": club.logo_updated_at.isoformat() if club.logo_updated_at else None,
    }


def list_logos_for_review(
    session: Session,
    *,
    status: str | None = None,
    confidence: str | None = None,
    source: str | None = None,
    echelon: str | None = None,
    league_id: str | None = None,
    department: str | None = None,
    quality: str | None = None,
    q: str | None = None,
    sort_by: str = "priority",
    sort_dir: str = "asc",
    page: int = 1,
    per_page: int = 24,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Return KPIs, league/department facets, and a filtered/sorted/paginated list of clubs."""
    all_clubs = list(
        session.scalars(select(ClubModel).options(selectinload(ClubModel.league)).order_by(ClubModel.id)).all()
    )

    status_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    confidence_counts: Counter[str] = Counter()
    league_counts: Counter[int] = Counter()
    league_info: dict[int, tuple[str, str]] = {}
    dept_counts: Counter[str] = Counter()
    no_league_count = 0

    for c in all_clubs:
        st = c.logo_status or "MISSING"
        status_counts[st] += 1
        confidence_counts[compute_confidence_tier(c.logo_confidence, st)] += 1
        if c.logo_source:
            source_counts[c.logo_source] += 1
        if c.league_id and c.league:
            league_counts[c.league_id] += 1
            league_info[c.league_id] = (c.league.code_ffvb, c.league.name)
        else:
            no_league_count += 1
        nd = normalize_department_code(c.department)
        if nd:
            dept_counts[nd] += 1

    # Map clubs to highest echelon + sample team names
    ts_rows = session.execute(
        select(TeamSeasonModel.club_id, TeamSeasonModel.name, CompetitionModel.echelon)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
        .where(TeamSeasonModel.club_id.is_not(None))
    ).all()

    ech_rank = {"NATIONAL": 3, "REGIONAL": 2, "DEPARTEMENTAL": 1}
    club_echelons: dict[int, set[str]] = defaultdict(set)
    club_teams: dict[int, list[str]] = defaultdict(list)
    for cid, tname, ech in ts_rows:
        if cid is None:
            continue
        club_echelons[cid].add(ech.value)
        if tname and tname not in club_teams[cid] and len(club_teams[cid]) < 4:
            club_teams[cid].append(tname)

    def highest_echelon(cid: int) -> str:
        echs = club_echelons.get(cid)
        if not echs:
            return "SANS_COMPETITION"
        return max(echs, key=lambda e: ech_rank.get(e, 0))

    norm_dept = normalize_department_code(department)
    q_clean = (q or "").strip().lower()
    st_filter = (status or "").strip().upper()
    conf_filter = (confidence or "").strip().upper()
    src_filter = (source or "").strip().lower()
    ech_filter = (echelon or "").strip().upper()
    qual_filter = (quality or "").strip().lower()
    league_raw = (league_id or "").strip().upper()
    league_int: int | None = int(league_raw) if league_raw.isdigit() else None

    filtered: list[tuple[ClubModel, str]] = []
    for c in all_clubs:
        st = c.logo_status or "MISSING"
        if st_filter and st_filter != "ALL":
            if st_filter == "UNVERIFIED":
                if st not in ("AUTO", "REVIEW", "MISSING"):
                    continue
            elif st != st_filter:
                continue

        if conf_filter and conf_filter != "ALL" and compute_confidence_tier(c.logo_confidence, st) != conf_filter:
            continue

        if src_filter:
            if src_filter == "none":
                if c.logo_source:
                    continue
            elif (c.logo_source or "").lower() != src_filter:
                continue

        c_ech = highest_echelon(c.id)
        if ech_filter and c_ech != ech_filter:
            continue

        if league_raw == "NONE":
            if c.league_id is not None:
                continue
        elif league_int is not None and c.league_id != league_int:
            continue

        c_dept = normalize_department_code(c.department)
        if norm_dept and c_dept != norm_dept:
            continue

        if qual_filter:
            has_alpha, _, is_low_res, is_banner = _club_image_quality(c, data_dir=data_dir)
            if qual_filter == "low_res" and not is_low_res:
                continue
            if qual_filter == "opaque" and (not c.logo_path or has_alpha):
                continue
            if qual_filter == "banner" and not is_banner:
                continue

        if q_clean:
            league_txt = c.league.name if c.league else ""
            hay = f"{c.name} {c.code_ffvb} {c.city or ''} {c.logo_external_name or ''} {league_txt}".lower()
            if q_clean not in hay:
                continue

        filtered.append((c, c_ech))

    status_priority = {"REVIEW": 0, "AUTO": 1, "MISSING": 2, "IMPROVABLE": 3, "REJECTED": 4, "VERIFIED": 5}
    sort_key_name = (sort_by or "priority").strip().lower()
    desc_order = (sort_dir or "asc").strip().lower() == "desc"

    if sort_key_name == "league":
        filtered.sort(
            key=lambda item: (
                item[0].league.name if item[0].league else "ZZZ",
                normalize_department_code(item[0].department) or "ZZZ",
                item[0].name,
            ),
            reverse=desc_order,
        )
    elif sort_key_name == "department":
        filtered.sort(
            key=lambda item: (
                normalize_department_code(item[0].department) or "ZZZ",
                item[0].name,
            ),
            reverse=desc_order,
        )
    elif sort_key_name == "confidence":
        filtered.sort(
            key=lambda item: (
                item[0].logo_confidence if item[0].logo_confidence is not None else -1.0,
                item[0].name,
            ),
            reverse=desc_order,
        )
    elif sort_key_name == "name":
        filtered.sort(key=lambda item: item[0].name, reverse=desc_order)
    elif sort_key_name == "echelon":
        filtered.sort(
            key=lambda item: (
                ech_rank.get(item[1], 0),
                item[0].logo_confidence or 0.0,
                item[0].name,
            ),
            reverse=not desc_order if sort_dir == "asc" else desc_order,
        )
    else:
        filtered.sort(
            key=lambda item: (
                status_priority.get(item[0].logo_status or "MISSING", 9),
                -ech_rank.get(item[1], 0),
                -(item[0].logo_confidence or 0.0),
                item[0].name,
            ),
            reverse=desc_order,
        )

    paged = paginate(filtered, page=page, per_page=per_page)
    items = [
        serialize_club_logo_item(c, echelon=ech, teams_sample=club_teams.get(c.id, []), data_dir=data_dir)
        for c, ech in paged["items"]
    ]
    pagination = paged["pagination"]

    total = len(all_clubs)
    with_logo = sum(status_counts.get(st, 0) for st in PUBLIC_LOGO_STATUSES)

    leagues_list = sorted(
        [
            {
                "id": lid,
                "code_ffvb": league_info[lid][0],
                "name": league_info[lid][1],
                "clubs_count": cnt,
            }
            for lid, cnt in league_counts.items()
        ],
        key=lambda x: str(x["name"]),
    )
    if no_league_count:
        leagues_list.append(
            {"id": "NONE", "code_ffvb": "—", "name": "Sans ligue rattachée", "clubs_count": no_league_count}
        )

    departments_list = sorted(
        [
            {
                "code": code,
                "name": (info.name if (info := department_info(code)) else f"Département {code}"),
                "clubs_count": cnt,
            }
            for code, cnt in dept_counts.items()
        ],
        key=lambda x: str(x["code"]),
    )

    return {
        "summary": {
            "total_clubs": total,
            "with_logo": with_logo,
            "coverage_pct": round(with_logo / total * 100.0, 1) if total else 0.0,
            "verified": status_counts.get("VERIFIED", 0),
            "improvable": status_counts.get("IMPROVABLE", 0),
            "auto": status_counts.get("AUTO", 0),
            "review": status_counts.get("REVIEW", 0),
            "rejected": status_counts.get("REJECTED", 0),
            "missing": status_counts.get("MISSING", 0),
            "by_source": dict(source_counts),
            "by_confidence": dict(confidence_counts),
        },
        "facets": {
            "leagues": leagues_list,
            "departments": departments_list,
        },
        "items": items,
        "pagination": pagination,
    }


def get_single_club_logo_item(
    session: Session,
    club_id: int,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Serialize one club's logo verification record with echelon and sample teams."""
    club = session.scalar(select(ClubModel).options(selectinload(ClubModel.league)).where(ClubModel.id == club_id))
    if club is None:
        return None
    ts_rows = session.execute(
        select(TeamSeasonModel.name, CompetitionModel.echelon)
        .join(PoolModel, TeamSeasonModel.pool_id == PoolModel.id)
        .join(CompetitionModel, PoolModel.competition_id == CompetitionModel.id)
        .where(TeamSeasonModel.club_id == club_id)
    ).all()
    ech_rank = {"NATIONAL": 3, "REGIONAL": 2, "DEPARTEMENTAL": 1}
    echs = {ech.value for _, ech in ts_rows}
    highest = max(echs, key=lambda e: ech_rank.get(e, 0)) if echs else "SANS_COMPETITION"
    teams: list[str] = []
    for tname, _ in ts_rows:
        if tname and tname not in teams and len(teams) < 4:
            teams.append(tname)
    return serialize_club_logo_item(club, echelon=highest, teams_sample=teams, data_dir=data_dir)
