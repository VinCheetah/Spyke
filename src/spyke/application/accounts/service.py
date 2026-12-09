"""Account registration, login, session management, and profile operations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from spyke.application.accounts.oauth import OAuthUserInfo
from spyke.application.accounts.security import (
    generate_session_token,
    hash_password,
    hash_session_token,
    validate_email,
    validate_password,
    verify_password,
)
from spyke.config import settings
from spyke.infrastructure.database.models.models import (
    UserAccountModel,
    UserFollowModel,
    UserOAuthIdentityModel,
    UserSessionModel,
)

DEFAULT_USER_PREFERENCES: dict[str, Any] = {
    "news_window_days": 14,
    "include_results": True,
    "include_upcoming": True,
}


def _as_utc(dt: datetime) -> datetime:
    """Normalize a naive or aware datetime to UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _default_display_name(email: str, display_name: str | None) -> str:
    cleaned = (display_name or "").strip()
    if cleaned:
        return cleaned[:120]
    local_part = email.split("@", 1)[0]
    return (local_part or "Membre")[:120]


def _merge_preferences(raw: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_USER_PREFERENCES)
    if isinstance(raw, dict):
        win = raw.get("news_window_days")
        if isinstance(win, int) and win in {7, 14, 30, 60}:
            merged["news_window_days"] = win
        if "include_results" in raw:
            merged["include_results"] = bool(raw["include_results"])
        if "include_upcoming" in raw:
            merged["include_upcoming"] = bool(raw["include_upcoming"])
    return merged


class AccountError(ValueError):
    """Domain-level authentication or account validation error."""


class AuthenticationError(AccountError):
    """Invalid credentials or unauthenticated access."""


class ConflictError(AccountError):
    """Duplicate account email or conflicting identity."""


class AccountService:
    """Manages email/password accounts, OAuth links, and browser sessions."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def register_with_email(
        self,
        *,
        email: str,
        password: str,
        display_name: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[UserAccountModel, str]:
        """Create a new email/password account and open an authenticated session."""
        norm_email = validate_email(email)
        clean_pw = validate_password(password)

        existing = self.session.scalar(select(UserAccountModel).where(UserAccountModel.email == norm_email))
        if existing is not None:
            raise ConflictError("Un compte existe déjà avec cette adresse e-mail.")

        now = datetime.now(UTC)
        user = UserAccountModel(
            email=norm_email,
            email_verified=False,
            display_name=_default_display_name(norm_email, display_name),
            password_hash=hash_password(clean_pw),
            preferences=dict(DEFAULT_USER_PREFERENCES),
            is_active=True,
            created_at=now,
            updated_at=now,
            last_login_at=now,
        )
        self.session.add(user)
        self.session.flush()
        token = self._create_session(user, user_agent=user_agent)
        self.session.commit()
        self.session.refresh(user)
        return user, token

    def login_with_email(
        self,
        *,
        email: str,
        password: str,
        user_agent: str | None = None,
    ) -> tuple[UserAccountModel, str]:
        """Authenticate an account using email + password and issue a session token."""
        norm_email = validate_email(email)
        user = self.session.scalar(select(UserAccountModel).where(UserAccountModel.email == norm_email))
        if user is None or not user.is_active:
            raise AuthenticationError("Adresse e-mail ou mot de passe incorrect.")

        if not user.password_hash:
            providers = [
                oid.provider
                for oid in self.session.scalars(
                    select(UserOAuthIdentityModel).where(UserOAuthIdentityModel.user_id == user.id)
                ).all()
            ]
            if providers:
                prov_label = ", ".join(p.capitalize() for p in providers)
                raise AuthenticationError(
                    f"Ce compte utilise la connexion directe ({prov_label}). "
                    "Connectez-vous via ce bouton puis définissez un mot de passe dans vos paramètres si souhaité."
                )
            raise AuthenticationError("Adresse e-mail ou mot de passe incorrect.")

        if not verify_password(password, user.password_hash):
            raise AuthenticationError("Adresse e-mail ou mot de passe incorrect.")

        user.last_login_at = datetime.now(UTC)
        token = self._create_session(user, user_agent=user_agent)
        self.session.commit()
        self.session.refresh(user)
        return user, token

    def authenticate_oauth(
        self,
        info: OAuthUserInfo,
        *,
        user_agent: str | None = None,
    ) -> tuple[UserAccountModel, str]:
        """Sign in or register a user via an external OAuth/OIDC provider (e.g. Google)."""
        norm_email = validate_email(info.email)
        now = datetime.now(UTC)

        identity = self.session.scalar(
            select(UserOAuthIdentityModel).where(
                UserOAuthIdentityModel.provider == info.provider,
                UserOAuthIdentityModel.provider_user_id == info.provider_user_id,
            )
        )
        user: UserAccountModel | None = None
        if identity is not None:
            user = self.session.get(UserAccountModel, identity.user_id)
            if user is not None and info.avatar_url and not user.avatar_url:
                user.avatar_url = info.avatar_url[:500]
        else:
            existing_by_email = self.session.scalar(
                select(UserAccountModel).where(UserAccountModel.email == norm_email)
            )
            if existing_by_email is not None:
                if not info.email_verified:
                    raise AuthenticationError(
                        "Impossible d'associer automatiquement ce compte car l'e-mail OAuth n'est pas vérifié."
                    )
                user = existing_by_email
                if not user.email_verified:
                    user.email_verified = True
                if info.avatar_url and not user.avatar_url:
                    user.avatar_url = info.avatar_url[:500]
            else:
                user = UserAccountModel(
                    email=norm_email,
                    email_verified=info.email_verified,
                    display_name=_default_display_name(norm_email, info.display_name),
                    avatar_url=info.avatar_url[:500] if info.avatar_url else None,
                    password_hash=None,
                    preferences=dict(DEFAULT_USER_PREFERENCES),
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                    last_login_at=now,
                )
                self.session.add(user)
                self.session.flush()

            self.session.add(
                UserOAuthIdentityModel(
                    user_id=user.id,
                    provider=info.provider,
                    provider_user_id=info.provider_user_id,
                    provider_email=norm_email,
                    created_at=now,
                )
            )

        if user is None or not user.is_active:
            raise AuthenticationError("Compte désactivé ou introuvable.")

        user.last_login_at = now
        token = self._create_session(user, user_agent=user_agent)
        self.session.commit()
        self.session.refresh(user)
        return user, token

    def get_user_by_session_token(self, token: str | None) -> UserAccountModel | None:
        """Resolve an active user from an opaque session cookie/bearer token."""
        if not token or not token.strip():
            return None
        tok_hash = hash_session_token(token.strip())
        sess = self.session.scalar(select(UserSessionModel).where(UserSessionModel.token_hash == tok_hash))
        if sess is None:
            return None
        now = datetime.now(UTC)
        if _as_utc(sess.expires_at) <= now:
            self.session.delete(sess)
            self.session.commit()
            return None
        user = self.session.get(UserAccountModel, sess.user_id)
        if user is None or not user.is_active:
            return None
        if (now - _as_utc(sess.last_seen_at)).total_seconds() > 300:
            sess.last_seen_at = now
            self.session.commit()
        return user

    def logout_session(self, token: str | None) -> None:
        """Revoke the current session token if present."""
        if not token or not token.strip():
            return
        tok_hash = hash_session_token(token.strip())
        self.session.execute(delete(UserSessionModel).where(UserSessionModel.token_hash == tok_hash))
        self.session.commit()

    def update_profile(
        self,
        user: UserAccountModel,
        *,
        display_name: str | None = None,
        preferences: dict[str, Any] | None = None,
    ) -> UserAccountModel:
        """Update editable profile attributes and news feed preferences."""
        if display_name is not None:
            cleaned = display_name.strip()
            if not cleaned:
                raise AccountError("Le nom d'affichage ne peut pas être vide.")
            user.display_name = cleaned[:120]
        if preferences is not None:
            merged = _merge_preferences({**(user.preferences or {}), **preferences})
            user.preferences = merged
        user.updated_at = datetime.now(UTC)
        self.session.commit()
        self.session.refresh(user)
        return user

    def change_password(
        self,
        user: UserAccountModel,
        *,
        current_password: str | None,
        new_password: str,
        keep_session_token: str | None = None,
    ) -> None:
        """Set or update the user's password and revoke other active sessions."""
        if user.password_hash is not None and not verify_password(current_password or "", user.password_hash):
            raise AuthenticationError("Mot de passe actuel incorrect.")
        clean_new = validate_password(new_password)
        user.password_hash = hash_password(clean_new)
        user.updated_at = datetime.now(UTC)
        stmt = delete(UserSessionModel).where(UserSessionModel.user_id == user.id)
        if keep_session_token and keep_session_token.strip():
            stmt = stmt.where(UserSessionModel.token_hash != hash_session_token(keep_session_token.strip()))
        self.session.execute(stmt)
        self.session.commit()

    def delete_account(self, user: UserAccountModel) -> None:
        """Permanently delete a user account and all cascaded sessions/follows."""
        self.session.delete(user)
        self.session.commit()

    def serialize_user(self, user: UserAccountModel) -> dict[str, Any]:
        """Serialize safe public account details without exposing sensitive hashes."""
        providers = list(
            self.session.scalars(
                select(UserOAuthIdentityModel.provider).where(UserOAuthIdentityModel.user_id == user.id)
            ).all()
        )
        follows_count = int(
            self.session.scalar(select(func.count(UserFollowModel.id)).where(UserFollowModel.user_id == user.id)) or 0
        )
        return {
            "id": user.id,
            "email": user.email,
            "email_verified": user.email_verified,
            "display_name": user.display_name,
            "avatar_url": user.avatar_url,
            "has_password": bool(user.password_hash),
            "oauth_providers": sorted(set(providers)),
            "preferences": _merge_preferences(user.preferences),
            "follows_count": follows_count,
            "created_at": _as_utc(user.created_at).isoformat(),
            "last_login_at": _as_utc(user.last_login_at).isoformat() if user.last_login_at else None,
        }

    def _create_session(self, user: UserAccountModel, *, user_agent: str | None = None) -> str:
        raw_token = generate_session_token()
        now = datetime.now(UTC)
        expires = now + timedelta(days=max(1, settings.session_ttl_days))
        self.session.add(
            UserSessionModel(
                user_id=user.id,
                token_hash=hash_session_token(raw_token),
                user_agent=(user_agent or "")[:300] or None,
                created_at=now,
                last_seen_at=now,
                expires_at=expires,
            )
        )
        return raw_token
