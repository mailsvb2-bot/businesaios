"""Canonical public alias; runtime owns validated, vault-backed token storage."""
from runtime.platform.outbox.ads_token_store_sqlite import SqliteAdsTokenStore

__all__ = ['SqliteAdsTokenStore']
