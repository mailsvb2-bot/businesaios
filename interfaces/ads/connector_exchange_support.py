"""Shared helpers for OAuth code exchange in ads connectors.

These helpers keep connectors thin and avoid each connector re-implementing the
same token persistence + ConnectedAccount assembly flow. They do not contain
business decisions; they only normalize connector I/O.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .base import AdsConnectorError, AdsPlatform, ConnectedAccount
from .connector_oauth_helpers import build_connected_account
from .connector_shared import _first_present


def extract_access_token(*, raw: Mapping[str, Any], candidate_keys: Sequence[str], connector_name: str) -> str:
    token = _first_present(raw, candidate_keys)
    if token is None and isinstance(raw.get("data"), Mapping):
        token = _first_present(raw["data"], candidate_keys)
    if token in (None, ""):
        raise AdsConnectorError(f"{connector_name}: token exchange failed (no access_token)")
    return str(token)


async def persist_connected_account(
    *,
    platform: AdsPlatform,
    tenant_id: str,
    account_id: str,
    access_token: str,
    scope: str,
    display_name: str,
    tokens_put: Any,
    expires_in: int | None = None,
    refresh_token: str | None = None,
) -> ConnectedAccount:
    await tokens_put(
        tenant_id=tenant_id,
        account_id=str(account_id),
        access_token=str(access_token),
        scope=scope,
        **({"expires_in": expires_in} if expires_in is not None else {}),
        **({"refresh_token": refresh_token} if refresh_token is not None else {}),
    )
    return build_connected_account(
        platform=platform,
        account_id=str(account_id),
        display_name=display_name,
        scope=scope,
    )


__all__ = ["extract_access_token", "persist_connected_account"]
