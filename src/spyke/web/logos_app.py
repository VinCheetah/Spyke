"""Dedicated standalone FastAPI web application for Spyke club logo verification."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from spyke.application.logos import ClubLogoService
from spyke.config import settings
from spyke.infrastructure.database.session import get_engine, get_session_factory
from spyke.web.logos import (
    get_single_club_logo_item,
    list_logos_for_review,
    resolve_club_logo_file,
)

LOGOS_STATIC_DIR = Path(__file__).parent / "logos_static"


class LogoVerifyPayload(BaseModel):
    status: Literal["VERIFIED", "IMPROVABLE", "REVIEW"] = "VERIFIED"
    note: str | None = None


class LogoRejectPayload(BaseModel):
    note: str | None = None


class LogoSelectPayload(BaseModel):
    candidate_index: int
    status: Literal["VERIFIED", "IMPROVABLE", "REVIEW"] = "VERIFIED"
    remove_bg: bool = True


class LogoCustomUrlPayload(BaseModel):
    url: str
    status: Literal["VERIFIED", "IMPROVABLE", "REVIEW"] = "VERIFIED"
    remove_bg: bool = True


class LogoUploadPayload(BaseModel):
    filename: str = "upload.png"
    data_base64: str
    status: Literal["VERIFIED", "IMPROVABLE"] = "VERIFIED"
    remove_bg: bool = True


class LogoToggleBgPayload(BaseModel):
    remove_bg: bool = True


def _get_db(request: Request) -> Iterator[Session]:
    factory = cast(sessionmaker[Session], request.app.state.session_maker)
    session = factory()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(_get_db)]


def _decode_base64_image(raw: str) -> bytes:
    from spyke.infrastructure.logos.image_utils import MAX_LOGO_BYTES

    payload = raw.strip()
    if payload.startswith("data:") and "," in payload:
        payload = payload.split(",", 1)[1]
    # Base64 expands bytes by 4/3; reject oversized payloads before decoding into memory
    max_b64_len = ((MAX_LOGO_BYTES + 2) // 3) * 4 + 1024
    if len(payload) > max_b64_len:
        raise HTTPException(status_code=413, detail="Image trop volumineuse (max 8 Mo).")
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Contenu base64 d'image invalide.") from exc


def create_logos_app(
    *,
    engine: Engine | None = None,
    database_url: str | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    """Create the standalone FastAPI application dedicated exclusively to club logo verification."""
    bound_engine = engine or get_engine(database_url)
    session_maker = get_session_factory(bound_engine)
    logos_data_dir = data_dir or settings.data_dir

    app = FastAPI(
        title="Spyke Logos Studio — Vérification dédiée",
        version="0.2.0",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.session_maker = session_maker
    app.state.data_dir = logos_data_dir
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    @app.get("/api/health")
    def api_health() -> dict[str, str]:
        return {"status": "ok", "service": "logos-studio"}

    @app.get("/api/clubs/{club_id}/logo")
    def api_club_logo_file(club_id: int, session: DbSession, request: Request) -> FileResponse:
        resolved = resolve_club_logo_file(session, club_id, data_dir=cast(Path, request.app.state.data_dir))
        if resolved is None:
            raise HTTPException(status_code=404, detail=f"Logo indisponible pour le club #{club_id}")
        file_path, mime = resolved
        headers = {
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        }
        if mime == "image/svg+xml":
            headers["Content-Security-Policy"] = "sandbox"
        return FileResponse(
            str(file_path),
            media_type=mime,
            headers=headers,
        )

    @app.get("/api/logos/review")
    def api_logos_review(
        session: DbSession,
        request: Request,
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
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 40,
    ) -> dict[str, Any]:
        return list_logos_for_review(
            session,
            status=status,
            confidence=confidence,
            source=source,
            echelon=echelon,
            league_id=league_id,
            department=department,
            quality=quality,
            q=q,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
            data_dir=cast(Path, request.app.state.data_dir),
        )

    @app.get("/api/logos/test")
    def api_logos_test(
        session: DbSession,
        request: Request,
        q: Annotated[str, Query(min_length=1, description="ID, code FFVB ou nom de club")],
        live: bool = True,
    ) -> list[dict[str, Any]]:
        svc = ClubLogoService(session, data_dir=cast(Path, request.app.state.data_dir))
        return svc.test_club(q, live=live)

    @app.post("/api/logos/{club_id}/verify")
    def api_logos_verify(
        club_id: int,
        session: DbSession,
        request: Request,
        payload: Annotated[LogoVerifyPayload | None, Body()] = None,
    ) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        svc = ClubLogoService(session, data_dir=d_dir)
        target_status = payload.status if payload else "VERIFIED"
        note = payload.note if payload else None
        try:
            svc.verify_club(club_id, status=target_status, note=note)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.post("/api/logos/{club_id}/reject")
    def api_logos_reject(
        club_id: int,
        session: DbSession,
        request: Request,
        payload: Annotated[LogoRejectPayload | None, Body()] = None,
    ) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        svc = ClubLogoService(session, data_dir=d_dir)
        try:
            svc.reject_club(club_id, note=payload.note if payload else None)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.post("/api/logos/{club_id}/select")
    def api_logos_select(
        club_id: int,
        payload: LogoSelectPayload,
        session: DbSession,
        request: Request,
    ) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        svc = ClubLogoService(session, data_dir=d_dir)
        try:
            svc.select_candidate(
                club_id,
                payload.candidate_index,
                status=payload.status,
                remove_bg=payload.remove_bg,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (IndexError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.post("/api/logos/{club_id}/custom-url")
    def api_logos_custom_url(
        club_id: int,
        payload: LogoCustomUrlPayload,
        session: DbSession,
        request: Request,
    ) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        svc = ClubLogoService(session, data_dir=d_dir)
        try:
            svc.set_custom_url(
                club_id,
                payload.url,
                status=payload.status,
                remove_bg=payload.remove_bg,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.post("/api/logos/{club_id}/upload")
    def api_logos_upload(
        club_id: int,
        payload: LogoUploadPayload,
        session: DbSession,
        request: Request,
    ) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        raw_bytes = _decode_base64_image(payload.data_base64)
        svc = ClubLogoService(session, data_dir=d_dir)
        try:
            svc.set_uploaded_image(
                club_id,
                raw_bytes,
                payload.filename,
                status=payload.status,
                remove_bg=payload.remove_bg,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.post("/api/logos/{club_id}/reprobe")
    def api_logos_reprobe(club_id: int, session: DbSession, request: Request) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        svc = ClubLogoService(session, data_dir=d_dir)
        try:
            svc.reprobe_club(club_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.post("/api/logos/{club_id}/toggle-bg")
    def api_logos_toggle_bg(
        club_id: int,
        payload: LogoToggleBgPayload,
        session: DbSession,
        request: Request,
    ) -> dict[str, Any]:
        d_dir = cast(Path, request.app.state.data_dir)
        svc = ClubLogoService(session, data_dir=d_dir)
        try:
            svc.toggle_background_removal(club_id, remove_bg=payload.remove_bg)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = get_single_club_logo_item(session, club_id, data_dir=d_dir)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Club #{club_id} introuvable")
        return item

    @app.get("/api/{unknown:path}")
    def api_not_found(unknown: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"Endpoint introuvable: /api/{unknown}"})

    if LOGOS_STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(LOGOS_STATIC_DIR)), name="logos_static")

    @app.get("/{full_path:path}")
    def studio_index(full_path: str) -> FileResponse:
        index_path = LOGOS_STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Studio de vérification logos introuvable.")
        return FileResponse(str(index_path))

    return app
