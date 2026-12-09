"""OAuth 2.0 / OpenID Connect integration for Google (Gmail) and Microsoft accounts."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from spyke.application.accounts.security import generate_pkce_pair, sign_oauth_state, verify_oauth_state
from spyke.config import settings


@dataclass(frozen=True, slots=True)
class OAuthProviderSpec:
    """Static endpoints and display metadata for an OAuth2 / OIDC provider."""

    name: str
    label: str
    authorize_url: str
    token_url: str
    userinfo_url: str
    scopes: tuple[str, ...]
    extra_auth_params: dict[str, str]


@dataclass(frozen=True, slots=True)
class OAuthUserInfo:
    """Normalized identity attributes returned by an OIDC userinfo endpoint."""

    provider: str
    provider_user_id: str
    email: str
    email_verified: bool
    display_name: str | None = None
    avatar_url: str | None = None


_PROVIDERS: dict[str, OAuthProviderSpec] = {
    "google": OAuthProviderSpec(
        name="google",
        label="Google (Gmail)",
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        userinfo_url="https://openidconnect.googleapis.com/v1/userinfo",
        scopes=("openid", "email", "profile"),
        extra_auth_params={"access_type": "online", "prompt": "select_account"},
    ),
    "microsoft": OAuthProviderSpec(
        name="microsoft",
        label="Microsoft (Outlook / Live)",
        authorize_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
        userinfo_url="https://graph.microsoft.com/oidc/userinfo",
        scopes=("openid", "email", "profile"),
        extra_auth_params={"prompt": "select_account"},
    ),
}


def get_oauth_credentials(provider: str) -> tuple[str | None, str | None]:
    """Return ``(client_id, client_secret)`` configured for ``provider``."""
    key = provider.strip().lower()
    if key == "google":
        return settings.google_client_id, settings.google_client_secret
    if key == "microsoft":
        return settings.microsoft_client_id, settings.microsoft_client_secret
    return None, None


def is_oauth_provider_enabled(provider: str) -> bool:
    """Return True if ``provider`` exists and has both client_id and client_secret configured."""
    if provider.strip().lower() not in _PROVIDERS:
        return False
    cid, csec = get_oauth_credentials(provider)
    return bool(cid and cid.strip() and csec and csec.strip())


def list_oauth_providers_status(base_url: str = "") -> list[dict[str, Any]]:
    """Return availability and callback URI info for every supported OAuth provider."""
    clean_base = base_url.rstrip("/")
    out: list[dict[str, Any]] = []
    for spec in _PROVIDERS.values():
        enabled = is_oauth_provider_enabled(spec.name)
        callback_url = f"{clean_base}/api/auth/oauth/{spec.name}/callback" if clean_base else ""
        out.append(
            {
                "provider": spec.name,
                "label": spec.label,
                "enabled": enabled,
                "login_url": f"/api/auth/oauth/{spec.name}/login",
                "callback_url": callback_url,
                "env_vars": [
                    f"SPYKE_{spec.name.upper()}_CLIENT_ID",
                    f"SPYKE_{spec.name.upper()}_CLIENT_SECRET",
                ],
            }
        )
    return out


def sanitize_next_path(next_path: str | None, default: str = "/following") -> str:
    """Ensure post-login redirect targets remain relative local SPA paths."""
    if not next_path:
        return default
    cleaned = next_path.strip()
    if (
        not cleaned.startswith("/")
        or cleaned.startswith("//")
        or "\\" in cleaned
        or any(ord(ch) < 32 for ch in cleaned)
    ):
        return default
    return cleaned


def build_oauth_authorize_url(
    provider: str,
    *,
    redirect_uri: str,
    next_path: str | None = "/following",
) -> tuple[str, str, str]:
    """Build the OAuth2 authorization URL with PKCE and return ``(authorize_url, signed_state, code_verifier)``."""
    key = provider.strip().lower()
    spec = _PROVIDERS.get(key)
    if spec is None:
        raise ValueError(f"Fournisseur OAuth inconnu : {provider}")
    cid, csec = get_oauth_credentials(key)
    if not cid or not csec:
        raise RuntimeError(f"Connexion {spec.label} non configurée sur ce serveur.")

    verifier, challenge = generate_pkce_pair()
    safe_next = sanitize_next_path(next_path)
    state = sign_oauth_state(
        {
            "provider": key,
            "nonce": secrets.token_urlsafe(12),
            "next": safe_next,
        },
        settings.secret_key,
    )
    params = {
        "client_id": cid.strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(spec.scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **spec.extra_auth_params,
    }
    return f"{spec.authorize_url}?{urlencode(params)}", state, verifier


def exchange_oauth_callback(
    provider: str,
    *,
    code: str,
    state: str,
    redirect_uri: str,
    code_verifier: str | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[OAuthUserInfo, str]:
    """Validate OAuth state, exchange ``code`` for tokens, and fetch OIDC user profile.

    Returns ``(OAuthUserInfo, next_path)``.
    """
    key = provider.strip().lower()
    spec = _PROVIDERS.get(key)
    if spec is None:
        raise ValueError(f"Fournisseur OAuth inconnu : {provider}")
    cid, csec = get_oauth_credentials(key)
    if not cid or not csec:
        raise RuntimeError(f"Connexion {spec.label} non configurée sur ce serveur.")

    state_payload = verify_oauth_state(state, settings.secret_key)
    if state_payload.get("provider") != key:
        raise ValueError("État OAuth incohérent avec le fournisseur.")
    verifier = (code_verifier or "").strip()
    next_path = sanitize_next_path(str(state_payload.get("next") or "/following"))

    token_data = {
        "client_id": cid.strip(),
        "client_secret": csec.strip(),
        "code": code,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if verifier:
        token_data["code_verifier"] = verifier

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        tok_resp = client.post(
            spec.token_url,
            data=token_data,
            headers={"Accept": "application/json"},
        )
        if tok_resp.status_code >= 400:
            raise ValueError(f"Échec d'authentification {spec.label} (token HTTP {tok_resp.status_code}).")
        tok_json = tok_resp.json()
        access_token = str(tok_json.get("access_token") or "")
        if not access_token:
            raise ValueError(f"Jeton d'accès manquant dans la réponse {spec.label}.")

        user_resp = client.get(
            spec.userinfo_url,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if user_resp.status_code >= 400:
            raise ValueError(f"Impossible de lire le profil {spec.label} (HTTP {user_resp.status_code}).")
        u = user_resp.json()
    finally:
        if own_client:
            client.close()

    sub = str(u.get("sub") or u.get("id") or "").strip()
    email = str(u.get("email") or u.get("preferred_username") or "").strip().lower()
    if not sub or not email:
        raise ValueError(f"Le profil {spec.label} ne fournit pas d'identifiant ou d'adresse e-mail.")
    email_verified = bool(u.get("email_verified", False))
    display_name = str(u.get("name") or u.get("given_name") or email.split("@", 1)[0]).strip()
    avatar_url = str(u.get("picture") or "").strip() or None

    return (
        OAuthUserInfo(
            provider=key,
            provider_user_id=sub,
            email=email,
            email_verified=email_verified,
            display_name=display_name,
            avatar_url=avatar_url,
        ),
        next_path,
    )
