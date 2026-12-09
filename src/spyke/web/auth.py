"""Authentication, OAuth2/OIDC callbacks, followed entities, and personalized feed REST endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, cast
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from spyke.application.accounts import (
    AccountError,
    AccountService,
    AuthenticationError,
    ConflictError,
    FollowService,
    build_oauth_authorize_url,
    exchange_oauth_callback,
    is_oauth_provider_enabled,
    list_oauth_providers_status,
)
from spyke.application.news.personalized import PersonalizedNewsService
from spyke.config import settings
from spyke.infrastructure.database.models.models import UserAccountModel


class RegisterPayload(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=120)


class LoginPayload(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class ProfileUpdatePayload(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    preferences: dict[str, Any] | None = None


class ChangePasswordPayload(BaseModel):
    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class FollowCreatePayload(BaseModel):
    entity_type: str = Field(min_length=1, max_length=32)
    entity_id: int = Field(ge=1)
    is_pinned: bool = False
    notify_news: bool = True
    note: str | None = Field(default=None, max_length=200)


class FollowUpdatePayload(BaseModel):
    is_pinned: bool | None = None
    notify_news: bool | None = None
    note: str | None = Field(default=None, max_length=200)


def _get_db(request: Request) -> Iterator[Session]:
    factory = cast(sessionmaker[Session], request.app.state.session_maker)
    session = factory()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(_get_db)]


def _extract_session_token(request: Request) -> str | None:
    cookie_val = request.cookies.get(settings.session_cookie_name)
    if cookie_val:
        return cookie_val
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip() or None
    return None


def _set_session_cookie(response: Response, token: str, request: Request) -> None:
    is_secure = settings.session_cookie_secure or request.url.scheme == "https"
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=max(1, settings.session_ttl_days) * 86400,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=settings.session_cookie_name, path="/")


def _resolve_base_url(request: Request) -> str:
    if settings.oauth_redirect_base_url:
        return settings.oauth_redirect_base_url.rstrip("/")
    return str(request.base_url).rstrip("/")


def get_optional_user(request: Request, session: Session) -> UserAccountModel | None:
    """Resolve the currently signed-in user from the request cookie/header, or return None."""
    token = _extract_session_token(request)
    if not token:
        return None
    return AccountService(session).get_user_by_session_token(token)


def _require_user(request: Request, session: DbSession) -> UserAccountModel:
    user = get_optional_user(request, session)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentification requise.")
    return user


CurrentUser = Annotated[UserAccountModel, Depends(_require_user)]


def create_auth_router() -> APIRouter:
    """Build the FastAPI router for user accounts, OAuth, follows, and personalized news."""
    router = APIRouter(tags=["Accounts & Following"])

    @router.get("/api/auth/providers")
    def api_auth_providers(request: Request) -> dict[str, Any]:
        return {
            "email_password_enabled": True,
            "providers": list_oauth_providers_status(_resolve_base_url(request)),
        }

    @router.get("/api/auth/me")
    def api_auth_me(request: Request, session: DbSession) -> dict[str, Any]:
        user = get_optional_user(request, session)
        providers = list_oauth_providers_status(_resolve_base_url(request))
        if user is None:
            return {
                "authenticated": False,
                "user": None,
                "followed_map": {},
                "providers": providers,
            }
        svc = AccountService(session)
        fsvc = FollowService(session)
        return {
            "authenticated": True,
            "user": svc.serialize_user(user),
            "followed_map": fsvc.get_followed_map(user.id),
            "providers": providers,
        }

    @router.post("/api/auth/register", status_code=201)
    def api_auth_register(
        payload: RegisterPayload,
        request: Request,
        response: Response,
        session: DbSession,
    ) -> dict[str, Any]:
        svc = AccountService(session)
        try:
            user, token = svc.register_with_email(
                email=payload.email,
                password=payload.password,
                display_name=payload.display_name,
                user_agent=request.headers.get("User-Agent"),
            )
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except AccountError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        _set_session_cookie(response, token, request)
        return {
            "authenticated": True,
            "user": svc.serialize_user(user),
            "followed_map": {},
        }

    @router.post("/api/auth/login")
    def api_auth_login(
        payload: LoginPayload,
        request: Request,
        response: Response,
        session: DbSession,
    ) -> dict[str, Any]:
        svc = AccountService(session)
        try:
            user, token = svc.login_with_email(
                email=payload.email,
                password=payload.password,
                user_agent=request.headers.get("User-Agent"),
            )
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        _set_session_cookie(response, token, request)
        fsvc = FollowService(session)
        return {
            "authenticated": True,
            "user": svc.serialize_user(user),
            "followed_map": fsvc.get_followed_map(user.id),
        }

    @router.post("/api/auth/logout")
    def api_auth_logout(request: Request, response: Response, session: DbSession) -> dict[str, bool]:
        token = _extract_session_token(request)
        AccountService(session).logout_session(token)
        _clear_session_cookie(response)
        return {"ok": True}

    @router.patch("/api/auth/me")
    def api_auth_update_profile(
        payload: ProfileUpdatePayload,
        user: CurrentUser,
        session: DbSession,
    ) -> dict[str, Any]:
        svc = AccountService(session)
        try:
            updated = svc.update_profile(
                user,
                display_name=payload.display_name,
                preferences=payload.preferences,
            )
        except AccountError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"user": svc.serialize_user(updated)}

    @router.post("/api/auth/change-password")
    def api_auth_change_password(
        payload: ChangePasswordPayload,
        request: Request,
        user: CurrentUser,
        session: DbSession,
    ) -> dict[str, Any]:
        svc = AccountService(session)
        try:
            svc.change_password(
                user,
                current_password=payload.current_password,
                new_password=payload.new_password,
                keep_session_token=_extract_session_token(request),
            )
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "has_password": True}

    @router.delete("/api/auth/me")
    def api_auth_delete_me(
        user: CurrentUser,
        response: Response,
        session: DbSession,
    ) -> dict[str, bool]:
        AccountService(session).delete_account(user)
        _clear_session_cookie(response)
        return {"ok": True}

    # ── OAuth2 / OIDC (Google / Gmail, Microsoft) ─────────────────────────────
    oauth_cookie_name = f"{settings.session_cookie_name}_oauth"

    @router.get("/api/auth/oauth/{provider}/login")
    def api_oauth_login(
        provider: str,
        request: Request,
        next: str = "/following",
    ) -> RedirectResponse:
        from spyke.application.accounts.security import sign_oauth_state

        if not is_oauth_provider_enabled(provider):
            raise HTTPException(
                status_code=503,
                detail=(
                    f"La connexion directe via {provider} n'est pas encore configurée sur ce serveur "
                    f"(variables SPYKE_{provider.upper()}_CLIENT_ID / _CLIENT_SECRET)."
                ),
            )
        redirect_uri = f"{_resolve_base_url(request)}/api/auth/oauth/{provider.lower()}/callback"
        try:
            auth_url, state, verifier = build_oauth_authorize_url(
                provider,
                redirect_uri=redirect_uri,
                next_path=next,
            )
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        resp = RedirectResponse(url=auth_url, status_code=302)
        is_secure = settings.session_cookie_secure or request.url.scheme == "https"
        cookie_val = sign_oauth_state({"state": state, "verifier": verifier}, settings.secret_key)
        resp.set_cookie(
            key=oauth_cookie_name,
            value=cookie_val,
            max_age=600,
            httponly=True,
            samesite="lax",
            secure=is_secure,
            path="/api/auth/oauth",
        )
        return resp

    @router.get("/api/auth/oauth/{provider}/callback")
    def api_oauth_callback(
        provider: str,
        request: Request,
        session: DbSession,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        import hmac

        from spyke.application.accounts.security import verify_oauth_state

        def _err_redirect(msg: str) -> RedirectResponse:
            r = RedirectResponse(url=f"/following?oauth_error={quote(msg)}", status_code=302)
            r.delete_cookie(key=oauth_cookie_name, path="/api/auth/oauth")
            return r

        if error:
            return _err_redirect("Authentification OAuth annulée ou refusée.")
        if not code or not state:
            return _err_redirect("Paramètres OAuth manquants.")

        raw_cookie = request.cookies.get(oauth_cookie_name)
        if not raw_cookie:
            return _err_redirect("Session OAuth expirée ou invalide. Veuillez réessayer.")
        try:
            cookie_payload = verify_oauth_state(raw_cookie, settings.secret_key, max_age_s=600)
        except ValueError as exc:
            return _err_redirect(str(exc))
        expected_state = str(cookie_payload.get("state") or "")
        if not expected_state or not hmac.compare_digest(expected_state, state):
            return _err_redirect("État OAuth invalide (protection CSRF).")
        code_verifier = str(cookie_payload.get("verifier") or "") or None

        redirect_uri = f"{_resolve_base_url(request)}/api/auth/oauth/{provider.lower()}/callback"
        try:
            info, next_path = exchange_oauth_callback(
                provider,
                code=code,
                state=state,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
            )
            _user, session_token = AccountService(session).authenticate_oauth(
                info,
                user_agent=request.headers.get("User-Agent"),
            )
        except (AccountError, ValueError, RuntimeError) as exc:
            return _err_redirect(str(exc))
        except Exception:
            return _err_redirect("Erreur interne lors de l'authentification OAuth.")

        resp = RedirectResponse(url=next_path or "/following", status_code=302)
        resp.delete_cookie(key=oauth_cookie_name, path="/api/auth/oauth")
        _set_session_cookie(resp, session_token, request)
        return resp

    # ── Followed Entities & Targeted News Feed ────────────────────────────────

    @router.get("/api/me/follows")
    def api_me_follows_list(user: CurrentUser, session: DbSession) -> dict[str, Any]:
        fsvc = FollowService(session)
        data = fsvc.list_followed_entities(user.id)
        data["suggestions"] = fsvc.get_follow_suggestions(user.id, limit=8)
        return data

    @router.post("/api/me/follows", status_code=201)
    def api_me_follows_create(
        payload: FollowCreatePayload,
        user: CurrentUser,
        session: DbSession,
    ) -> dict[str, Any]:
        fsvc = FollowService(session)
        try:
            follow = fsvc.follow_entity(
                user.id,
                payload.entity_type,
                payload.entity_id,
                is_pinned=payload.is_pinned,
                notify_news=payload.notify_news,
                note=payload.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "following": True,
            "item": fsvc.hydrate_follow(follow),
            "followed_map": fsvc.get_followed_map(user.id),
        }

    @router.patch("/api/me/follows/{entity_type}/{entity_id}")
    def api_me_follows_update(
        entity_type: str,
        entity_id: int,
        payload: FollowUpdatePayload,
        user: CurrentUser,
        session: DbSession,
    ) -> dict[str, Any]:
        fsvc = FollowService(session)
        try:
            follow = fsvc.update_follow(
                user.id,
                entity_type,
                entity_id,
                is_pinned=payload.is_pinned,
                notify_news=payload.notify_news,
                note=payload.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"item": fsvc.hydrate_follow(follow)}

    @router.delete("/api/me/follows/{entity_type}/{entity_id}")
    def api_me_follows_delete(
        entity_type: str,
        entity_id: int,
        user: CurrentUser,
        session: DbSession,
    ) -> dict[str, Any]:
        fsvc = FollowService(session)
        try:
            removed = fsvc.unfollow_entity(user.id, entity_type, entity_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "ok": True,
            "removed": removed,
            "following": False,
            "followed_map": fsvc.get_followed_map(user.id),
        }

    @router.get("/api/me/feed")
    def api_me_feed(
        user: CurrentUser,
        session: DbSession,
        window_days: Annotated[int | None, Query(ge=1, le=90)] = None,
        entity_type: str | None = None,
        entity_id: int | None = None,
        kind: str = "all",
        limit: Annotated[int, Query(ge=1, le=100)] = 40,
    ) -> dict[str, Any]:
        prefs = user.preferences or {}
        eff_window = window_days or int(prefs.get("news_window_days", 14) or 14)
        include_results = bool(prefs.get("include_results", True))
        include_upcoming = bool(prefs.get("include_upcoming", True))
        return PersonalizedNewsService(session).get_feed(
            user.id,
            window_days=eff_window,
            entity_type=entity_type,
            entity_id=entity_id,
            kind=kind,
            include_results=include_results,
            include_upcoming=include_upcoming,
            limit=limit,
        )

    @router.get("/api/me/calendar.ics")
    def api_me_calendar_ics(user: CurrentUser, session: DbSession) -> Response:
        ics_body = PersonalizedNewsService(session).build_upcoming_ics(user.id)
        return Response(
            content=ics_body,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="spyke-suivis.ics"'},
        )

    return router


def register_auth_routes(app: FastAPI) -> None:
    """Attach account, OAuth, and followed-entities endpoints to ``app``."""
    app.include_router(create_auth_router())
