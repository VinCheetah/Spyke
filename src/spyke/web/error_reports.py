"""User error reporting categories, submission, and management REST endpoints."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from spyke.infrastructure.database.models.models import ErrorReportCategoryModel, ErrorReportModel, UserAccountModel
from spyke.web.auth import get_optional_user


def _require_authenticated_user(request: Request, session: Session) -> UserAccountModel:
    user = get_optional_user(request, session)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentification requise.")
    return user


PREDEFINED_ERROR_CATEGORIES: tuple[dict[str, Any], ...] = (
    {
        "slug": "WRONG_LOGO",
        "label": "Mauvais logo / logo manquant",
        "description": "Logo incorrect, obsolète, inversé ou manquant pour un club.",
        "entity_hints": ["club", "team", "match"],
        "sort_order": 10,
    },
    {
        "slug": "WRONG_LEVEL_CLASSIFICATION",
        "label": "Mauvaise classification de niveau",
        "description": "Division, échelon ou niveau de compétition mal interprété.",
        "entity_hints": ["competition", "pool", "team", "match", "player", "coach", "referee"],
        "sort_order": 20,
    },
    {
        "slug": "WRONG_MATCH_SCORE",
        "label": "Score ou résultat de match erroné",
        "description": "Score en sets, score par set, forfait ou vainqueur incorrect.",
        "entity_hints": ["match", "pool", "team"],
        "sort_order": 30,
    },
    {
        "slug": "WRONG_DATE_OR_TIME",
        "label": "Date ou horaire erroné",
        "description": "Date, heure de coup d'envoi ou durée du match incorrecte.",
        "entity_hints": ["match", "pool", "team"],
        "sort_order": 40,
    },
    {
        "slug": "WRONG_VENUE_OR_MAP",
        "label": "Gymnase, adresse ou carte incorrecte",
        "description": "Mauvaise salle, adresse erronée ou marqueur mal placé sur la carte.",
        "entity_hints": ["venue", "club", "match"],
        "sort_order": 50,
    },
    {
        "slug": "PLAYER_IDENTITY_OR_DUPLICATE",
        "label": "Doublon de personne ou erreur d'identité",
        "description": "Profil en double, fusion erronée, numéro de licence ou nom incorrect.",
        "entity_hints": ["player", "coach", "referee"],
        "sort_order": 60,
    },
    {
        "slug": "WRONG_ROLE_ESTIMATE",
        "label": "Mauvaise détection de poste",
        "description": "Poste estimé (passeur, pointu, R4, central, libéro) inexact.",
        "entity_hints": ["player", "match"],
        "sort_order": 70,
    },
    {
        "slug": "WRONG_STATS_OR_TIMELINE",
        "label": "Statistiques ou déroulé incohérents",
        "description": "Chiffres, rotations, séries de service ou événements de set erronés.",
        "entity_hints": ["match", "player", "team", "pool"],
        "sort_order": 80,
    },
    {
        "slug": "WRONG_CLUB_OR_TEAM_LINK",
        "label": "Mauvais rattachement club / équipe / ligue",
        "description": "Équipe rattachée au mauvais club ou mauvaise ligue/comité.",
        "entity_hints": ["club", "team", "entity", "competition"],
        "sort_order": 90,
    },
    {
        "slug": "UI_OR_DISPLAY_BUG",
        "label": "Bug d'affichage ou lien cassé",
        "description": "Problème visuel, graphique cassé, erreur de mise en page ou lien invalide.",
        "entity_hints": [],
        "sort_order": 100,
    },
    {
        "slug": "OTHER",
        "label": "Autre erreur",
        "description": "Autre anomalie non listée ci-dessus.",
        "entity_hints": [],
        "sort_order": 999,
    },
)

VALID_REPORT_STATUSES = ("OPEN", "IN_REVIEW", "RESOLVED", "DISMISSED")


class CategoryCreatePayload(BaseModel):
    label: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=255)
    entity_hints: list[str] = Field(default_factory=list)


class ErrorReportCreatePayload(BaseModel):
    category_id: int | None = Field(default=None, ge=1)
    category_slug: str | None = Field(default=None, max_length=64)
    new_category_label: str | None = Field(default=None, max_length=120)
    entity_type: str | None = Field(default=None, max_length=32)
    entity_id: int | None = Field(default=None, ge=1)
    entity_label: str | None = Field(default=None, max_length=255)
    page_url: str = Field(min_length=1, max_length=500)
    season_code: str | None = Field(default=None, max_length=16)
    message: str = Field(min_length=3, max_length=4000)
    expected_value: str | None = Field(default=None, max_length=1000)


class ErrorReportUpdatePayload(BaseModel):
    status: Literal["OPEN", "IN_REVIEW", "RESOLVED", "DISMISSED"] | None = None
    resolution_note: str | None = Field(default=None, max_length=2000)


def _get_db(request: Request) -> Iterator[Session]:
    factory = cast(sessionmaker[Session], request.app.state.session_maker)
    session = factory()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(_get_db)]


def _normalize_label_key(label: str) -> str:
    decomposed = unicodedata.normalize("NFKD", label.strip().lower())
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_only).strip()


def _slugify_custom_category(label: str) -> str:
    norm = _normalize_label_key(label).upper()
    slug_body = re.sub(r"[^A-Z0-9]+", "_", norm).strip("_")
    if not slug_body:
        slug_body = "CUSTOM"
    return f"CUSTOM_{slug_body}"[:60]


def ensure_default_error_categories(session: Session) -> None:
    """Idempotently ensure predefined error report categories exist in the database."""
    existing_slugs = set(session.scalars(select(ErrorReportCategoryModel.slug)).all())
    added = False
    for entry in PREDEFINED_ERROR_CATEGORIES:
        if entry["slug"] in existing_slugs:
            continue
        session.add(
            ErrorReportCategoryModel(
                slug=entry["slug"],
                label=entry["label"],
                description=entry["description"],
                entity_hints=list(entry["entity_hints"]),
                is_predefined=True,
                sort_order=entry["sort_order"],
            )
        )
        added = True
    if added:
        session.commit()


def _serialize_category(
    cat: ErrorReportCategoryModel,
    *,
    entity_type: str | None = None,
    reports_count: int | None = None,
) -> dict[str, Any]:
    hints = list(cat.entity_hints or [])
    recommended = bool(entity_type and entity_type.lower() in {h.lower() for h in hints})
    payload: dict[str, Any] = {
        "id": cat.id,
        "slug": cat.slug,
        "label": cat.label,
        "description": cat.description,
        "entity_hints": hints,
        "is_predefined": cat.is_predefined,
        "sort_order": cat.sort_order,
        "recommended": recommended,
    }
    if reports_count is not None:
        payload["reports_count"] = reports_count
    return payload


def _serialize_report(report: ErrorReportModel) -> dict[str, Any]:
    return {
        "id": report.id,
        "category_id": report.category_id,
        "category_slug": report.category.slug if report.category else None,
        "category_label": report.category.label if report.category else None,
        "category_is_predefined": report.category.is_predefined if report.category else True,
        "entity_type": report.entity_type,
        "entity_id": report.entity_id,
        "entity_label": report.entity_label,
        "page_url": report.page_url,
        "season_code": report.season_code,
        "message": report.message,
        "expected_value": report.expected_value,
        "status": report.status,
        "resolution_note": report.resolution_note,
        "reporter_user_id": report.reporter_user_id,
        "reporter_name": report.reporter_name,
        "created_at": report.created_at.isoformat() if report.created_at else None,
        "updated_at": report.updated_at.isoformat() if report.updated_at else None,
        "resolved_at": report.resolved_at.isoformat() if report.resolved_at else None,
    }


def _find_or_create_category(
    session: Session,
    *,
    label: str,
    description: str | None = None,
    entity_hints: list[str] | None = None,
    created_by_user_id: int | None = None,
) -> tuple[ErrorReportCategoryModel, bool]:
    clean_label = re.sub(r"\s+", " ", label.strip())
    if len(clean_label) < 2:
        raise HTTPException(status_code=400, detail="Le nom de la catégorie doit contenir au moins 2 caractères.")

    norm_key = _normalize_label_key(clean_label)
    all_cats = list(session.scalars(select(ErrorReportCategoryModel)).all())
    for cat in all_cats:
        if _normalize_label_key(cat.label) == norm_key:
            return cat, False

    base_slug = _slugify_custom_category(clean_label)
    existing_slugs = {c.slug for c in all_cats}
    slug = base_slug
    idx = 2
    while slug in existing_slugs:
        suffix = f"_{idx}"
        slug = f"{base_slug[: 64 - len(suffix)]}{suffix}"
        idx += 1

    created = ErrorReportCategoryModel(
        slug=slug,
        label=clean_label[:120],
        description=(description.strip()[:255] if description and description.strip() else None),
        entity_hints=[h.strip().lower() for h in (entity_hints or []) if h and h.strip()],
        is_predefined=False,
        sort_order=500,
        created_by_user_id=created_by_user_id,
    )
    session.add(created)
    session.flush()
    return created, True


def register_error_report_routes(app: FastAPI) -> None:
    """Register error reporting & custom category REST endpoints."""

    @app.get("/api/error-reports/categories")
    def api_list_error_categories(
        session: DbSession,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        cats = list(session.scalars(select(ErrorReportCategoryModel)).all())
        counts = {
            int(cid): int(cnt)
            for cid, cnt in session.execute(
                select(ErrorReportModel.category_id, func.count(ErrorReportModel.id)).group_by(
                    ErrorReportModel.category_id
                )
            ).all()
        }
        et_norm = entity_type.strip().lower() if entity_type and entity_type.strip() else None

        def _sort_key(c: ErrorReportCategoryModel) -> tuple[int, int, int, str]:
            is_other = 1 if c.slug == "OTHER" else 0
            hints = {h.lower() for h in (c.entity_hints or [])}
            is_rec = 0 if (et_norm and et_norm in hints) else 1
            return (is_other, is_rec, c.sort_order, c.label.lower())

        cats.sort(key=_sort_key)
        return {
            "categories": [_serialize_category(c, entity_type=et_norm, reports_count=counts.get(c.id, 0)) for c in cats]
        }

    @app.post("/api/error-reports/categories", status_code=201)
    def api_create_error_category(
        payload: CategoryCreatePayload,
        request: Request,
        session: DbSession,
    ) -> dict[str, Any]:
        user = _require_authenticated_user(request, session)
        cat, created = _find_or_create_category(
            session,
            label=payload.label,
            description=payload.description,
            entity_hints=payload.entity_hints,
            created_by_user_id=user.id,
        )
        session.commit()
        return {"created": created, "category": _serialize_category(cat)}

    @app.get("/api/error-reports")
    def api_list_error_reports(
        session: DbSession,
        status: str | None = None,
        category_id: int | None = None,
        category_slug: str | None = None,
        entity_type: str | None = None,
        entity_id: int | None = None,
        q: str | None = None,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=200)] = 40,
    ) -> dict[str, Any]:
        by_status = {
            st: int(cnt)
            for st, cnt in session.execute(
                select(ErrorReportModel.status, func.count(ErrorReportModel.id)).group_by(ErrorReportModel.status)
            ).all()
        }
        cat_rows = session.execute(
            select(
                ErrorReportCategoryModel.id,
                ErrorReportCategoryModel.slug,
                ErrorReportCategoryModel.label,
                ErrorReportCategoryModel.is_predefined,
                func.count(ErrorReportModel.id),
            )
            .join(ErrorReportModel, ErrorReportModel.category_id == ErrorReportCategoryModel.id)
            .group_by(
                ErrorReportCategoryModel.id,
                ErrorReportCategoryModel.slug,
                ErrorReportCategoryModel.label,
                ErrorReportCategoryModel.is_predefined,
            )
            .order_by(desc(func.count(ErrorReportModel.id)))
        ).all()

        stmt = select(ErrorReportModel).options(joinedload(ErrorReportModel.category))
        if status:
            stmt = stmt.where(ErrorReportModel.status == status.upper())
        if category_id is not None:
            stmt = stmt.where(ErrorReportModel.category_id == category_id)
        if category_slug:
            stmt = stmt.join(ErrorReportCategoryModel).where(ErrorReportCategoryModel.slug == category_slug)
        if entity_type:
            stmt = stmt.where(ErrorReportModel.entity_type == entity_type.lower())
        if entity_id is not None:
            stmt = stmt.where(ErrorReportModel.entity_id == entity_id)
        if q and q.strip():
            pat = f"%{q.strip()}%"
            stmt = stmt.where(
                or_(
                    ErrorReportModel.message.ilike(pat),
                    ErrorReportModel.expected_value.ilike(pat),
                    ErrorReportModel.entity_label.ilike(pat),
                    ErrorReportModel.page_url.ilike(pat),
                    ErrorReportModel.reporter_name.ilike(pat),
                )
            )

        total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        lim = max(1, min(per_page, 200))
        pg = max(1, page)
        items = list(
            session.scalars(
                stmt.order_by(desc(ErrorReportModel.created_at), desc(ErrorReportModel.id))
                .offset((pg - 1) * lim)
                .limit(lim)
            ).all()
        )

        return {
            "total": total,
            "page": pg,
            "per_page": lim,
            "pages": max(1, (total + lim - 1) // lim),
            "summary": {
                "total_all": sum(by_status.values()),
                "open_count": by_status.get("OPEN", 0),
                "by_status": by_status,
                "by_category": [
                    {
                        "category_id": int(cid),
                        "slug": slug,
                        "label": lbl,
                        "is_predefined": bool(is_pre),
                        "count": int(cnt),
                    }
                    for cid, slug, lbl, is_pre, cnt in cat_rows
                ],
            },
            "items": [_serialize_report(r) for r in items],
        }

    @app.post("/api/error-reports", status_code=201)
    def api_create_error_report(
        payload: ErrorReportCreatePayload,
        request: Request,
        session: DbSession,
    ) -> dict[str, Any]:
        ensure_default_error_categories(session)
        user = get_optional_user(request, session)

        category: ErrorReportCategoryModel | None = None
        created_category = False
        if payload.new_category_label and payload.new_category_label.strip():
            hints = [payload.entity_type.strip().lower()] if payload.entity_type and payload.entity_type.strip() else []
            category, created_category = _find_or_create_category(
                session,
                label=payload.new_category_label,
                entity_hints=hints,
                created_by_user_id=user.id if user else None,
            )
        elif payload.category_id is not None:
            category = session.get(ErrorReportCategoryModel, payload.category_id)
        elif payload.category_slug:
            category = session.scalar(
                select(ErrorReportCategoryModel).where(ErrorReportCategoryModel.slug == payload.category_slug.strip())
            )

        if category is None:
            raise HTTPException(
                status_code=400,
                detail="Veuillez sélectionner une catégorie d'erreur ou en créer une nouvelle.",
            )

        clean_msg = payload.message.strip()
        if len(clean_msg) < 3:
            raise HTTPException(status_code=400, detail="Veuillez préciser un message d'erreur (3 caractères min.).")

        clean_entity_type = (
            payload.entity_type.strip().lower() if payload.entity_type and payload.entity_type.strip() else None
        )
        clean_entity_label = (
            payload.entity_label.strip()[:255] if payload.entity_label and payload.entity_label.strip() else None
        )
        clean_season = payload.season_code.strip()[:16] if payload.season_code and payload.season_code.strip() else None
        clean_expected = (
            payload.expected_value.strip() if payload.expected_value and payload.expected_value.strip() else None
        )

        report = ErrorReportModel(
            category_id=category.id,
            entity_type=clean_entity_type,
            entity_id=payload.entity_id,
            entity_label=clean_entity_label,
            page_url=payload.page_url.strip()[:500],
            season_code=clean_season,
            message=clean_msg,
            expected_value=clean_expected,
            status="OPEN",
            reporter_user_id=user.id if user else None,
            reporter_name=user.display_name if user else None,
        )
        session.add(report)
        session.commit()
        session.refresh(report)
        report.category = category

        return {
            "report": _serialize_report(report),
            "category": _serialize_category(category),
            "created_category": created_category,
        }

    @app.patch("/api/error-reports/{report_id}")
    def api_update_error_report(
        report_id: int,
        payload: ErrorReportUpdatePayload,
        request: Request,
        session: DbSession,
    ) -> dict[str, Any]:
        _require_authenticated_user(request, session)
        report = session.scalar(
            select(ErrorReportModel)
            .options(joinedload(ErrorReportModel.category))
            .where(ErrorReportModel.id == report_id)
        )
        if report is None:
            raise HTTPException(status_code=404, detail="Signalement introuvable.")

        if payload.status is not None:
            report.status = payload.status
            if payload.status in ("RESOLVED", "DISMISSED"):
                report.resolved_at = datetime.now(UTC)
            else:
                report.resolved_at = None
        if payload.resolution_note is not None:
            report.resolution_note = payload.resolution_note.strip() or None
        report.updated_at = datetime.now(UTC)
        session.commit()
        session.refresh(report)
        return {"report": _serialize_report(report)}

    @app.delete("/api/error-reports/{report_id}")
    def api_delete_error_report(report_id: int, request: Request, session: DbSession) -> dict[str, Any]:
        _require_authenticated_user(request, session)
        report = session.get(ErrorReportModel, report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="Signalement introuvable.")
        session.delete(report)
        session.commit()
        return {"deleted": True, "id": report_id}
