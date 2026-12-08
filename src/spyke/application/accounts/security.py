"""Cryptographic helpers for password hashing, session tokens, and signed OAuth state."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any, cast

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64


def normalize_email(raw_email: str) -> str:
    """Normalize an email address by stripping whitespace and lowercasing."""
    return raw_email.strip().lower()


def validate_email(raw_email: str) -> str:
    """Validate and return a normalized email address, raising ``ValueError`` if invalid."""
    email = normalize_email(raw_email)
    if not email or len(email) > 320 or not _EMAIL_RE.match(email):
        raise ValueError("Adresse e-mail invalide.")
    return email


def validate_password(password: str) -> str:
    """Validate password length constraints."""
    if not password or len(password) < 8:
        raise ValueError("Le mot de passe doit contenir au moins 8 caractères.")
    if len(password) > 128:
        raise ValueError("Le mot de passe ne doit pas dépasser 128 caractères.")
    return password


def hash_password(password: str) -> str:
    """Hash a plaintext password with a random salt using scrypt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    hash_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify a plaintext password against a stored scrypt or pbkdf2 hash."""
    if not stored_hash or not password:
        return False
    parts = stored_hash.split("$")
    try:
        if parts[0] == "scrypt" and len(parts) == 6:
            n = int(parts[1])
            r = int(parts[2])
            p = int(parts[3])
            salt = base64.urlsafe_b64decode(parts[4].encode("ascii"))
            expected = base64.urlsafe_b64decode(parts[5].encode("ascii"))
            actual = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                dklen=len(expected),
            )
            return hmac.compare_digest(actual, expected)
        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            iterations = int(parts[1])
            salt = base64.urlsafe_b64decode(parts[2].encode("ascii"))
            expected = base64.urlsafe_b64decode(parts[3].encode("ascii"))
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=len(expected))
            return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False
    return False


def generate_session_token() -> str:
    """Return a high-entropy opaque session token."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """Hash a session token using SHA-256 for database lookup."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_pkce_pair() -> tuple[str, str]:
    """Generate an OAuth 2.0 PKCE ``(code_verifier, code_challenge)`` pair (S256)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def sign_oauth_state(payload: dict[str, Any], secret_key: str) -> str:
    """Sign an OAuth state payload with HMAC-SHA256 and an issuance timestamp."""
    body = {**payload, "iat": int(time.time())}
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded = _b64url_encode(raw)
    sig = hmac.new(secret_key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(sig)}"


def verify_oauth_state(token: str, secret_key: str, *, max_age_s: int = 600) -> dict[str, Any]:
    """Verify and decode a signed OAuth state token, raising ``ValueError`` if invalid or expired."""
    if not token or "." not in token:
        raise ValueError("Paramètre OAuth state invalide.")
    encoded, sig_b64 = token.split(".", 1)
    expected_sig = hmac.new(secret_key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    try:
        actual_sig = _b64url_decode(sig_b64)
    except ValueError as exc:
        raise ValueError("Signature OAuth state corrompue.") from exc
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise ValueError("Signature OAuth state invalide.")
    try:
        parsed = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Contenu OAuth state illisible.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Format OAuth state invalide.")
    payload = cast(dict[str, Any], parsed)
    iat = int(payload.get("iat", 0) or 0)
    if iat <= 0 or (time.time() - iat) > max_age_s:
        raise ValueError("Session de connexion OAuth expirée. Veuillez réessayer.")
    return payload
