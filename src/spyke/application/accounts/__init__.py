"""User account authentication, OAuth integration, and followed entity management."""

from spyke.application.accounts.follows import FollowService
from spyke.application.accounts.oauth import (
    OAuthUserInfo,
    build_oauth_authorize_url,
    exchange_oauth_callback,
    is_oauth_provider_enabled,
    list_oauth_providers_status,
)
from spyke.application.accounts.service import AccountError, AccountService, AuthenticationError, ConflictError
from spyke.application.accounts.types import FOLLOWABLE_ENTITY_TYPES, validate_entity_type

__all__ = [
    "AccountError",
    "AccountService",
    "AuthenticationError",
    "ConflictError",
    "FOLLOWABLE_ENTITY_TYPES",
    "FollowService",
    "OAuthUserInfo",
    "build_oauth_authorize_url",
    "exchange_oauth_callback",
    "is_oauth_provider_enabled",
    "list_oauth_providers_status",
    "validate_entity_type",
]
