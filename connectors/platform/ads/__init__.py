"""Ads platform layer.

This package contains infrastructure concerns for Ads connectors:
- token storage (OAuth)
- secret vault adapters

Core/business logic lives under `core/growth/*`.
"""

from .token_store import AdsTokenStore, OAuthToken, SecretVault
from .vault_env import EnvSecretVault

__all__ = ["AdsTokenStore", "OAuthToken", "SecretVault", "SqliteAdsTokenStore", "EnvSecretVault"]


def __getattr__(name: str):
    if name == "SqliteAdsTokenStore":
        from .sqlite_token_store import SqliteAdsTokenStore

        return SqliteAdsTokenStore
    raise AttributeError(name)
