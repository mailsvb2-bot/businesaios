"""Secret-reference resolution for external product connectors (secrets never enter facts or chat).

``env:NAME`` reads the process environment; ``vault:NAME`` reads the tenant SecretVault when one is
injected (``connector_id='external_product'``, scope = connector id). Unavailable -> ``None``.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Mapping
from typing import Any

from security.secret_contract import SecretRef


def resolve_secret_ref(
    ref: str, *, tenant_id: str, connector_id: str, vault: Any | None = None, env: Mapping[str, str] | None = None,
    namespace: str = "external_product",
) -> str | None:
    kind, _, name = str(ref or "").partition(":")
    try:
        if kind == "env":
            value = (env if env is not None else os.environ).get(name)
            return None if value is None else str(value)
        if kind == "vault" and vault is not None:
            ref_ = SecretRef(tenant_id=tenant_id, secret_name=name, connector_id=namespace, scope=connector_id)
            return vault.get(ref_).decode("utf-8").strip()
    except Exception:  # noqa: BLE001 - never surface secret-adjacent errors
        return None
    return None


def resolve_uiii_grant(connector, *, tenant_id: str, customer_ref: str, vault=None):
    """Read server-managed grant alongside the existing connector secret reference.

    The grant is scoped to the same tenant and connector in SecretVault. Environment
    deployments use <existing secret name>_UIII_GRANT. No caller-supplied key or
    rights object is accepted by the public transport.
    """
    from interfaces.uiii.signals import MappingContext

    kind, _, name = connector.secret_ref.partition(":")
    if kind not in {"env", "vault"} or not name or not connector.business_id:
        raise ValueError("uiii_grant_unavailable")
    raw = None if connector.uiii_grant is not None else resolve_secret_ref(
        f"{kind}:{name}_UIII_GRANT", tenant_id=tenant_id,
        connector_id=connector.connector_id, vault=vault,
    )
    if connector.uiii_grant is None and (not raw or len(raw) > 65536):
        raise ValueError("uiii_grant_unavailable")
    try:
        grant = connector.uiii_grant if connector.uiii_grant is not None else json.loads(raw)
        if not isinstance(grant, dict) or set(grant) != {
            "issuer", "audience", "controller_id", "purpose", "customers", "keys",
            "tenant_id", "business_id", "connection_id",
        }:
            raise ValueError
        if (grant["tenant_id"], grant["business_id"], grant["connection_id"]) != (
            tenant_id, connector.business_id, connector.connector_id,
        ):
            raise ValueError
        customer = grant["customers"][customer_ref]
        if set(customer) != {"allowed", "kinds", "revoked"} or customer["allowed"] is not True:
            raise ValueError
        kinds = customer["kinds"]
        if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) and k for k in kinds):
            raise ValueError
        revoked = customer["revoked"]
        if not isinstance(revoked, list) or not all(
            isinstance(r, list) and len(r) == 2 and isinstance(r[0], str)
            and type(r[1]) is int and r[1] > 0 for r in revoked
        ):
            raise ValueError
        keys = {}
        for kid, encoded in grant["keys"].items():
            if not isinstance(kid, str) or not kid or not isinstance(encoded, str):
                raise ValueError
            key = base64.b64decode(encoded, validate=True)
            if len(key) != 32:
                raise ValueError
            keys[(grant["issuer"], kid)] = key
        if not keys:
            raise ValueError
        context = MappingContext(
            issuer=grant["issuer"], audience=grant["audience"], tenant_id=tenant_id,
            business_id=connector.business_id, controller_id=grant["controller_id"],
            purpose=grant["purpose"], connection_id=connector.connector_id,
            customer_ref=customer_ref, permitted_observation_kinds=frozenset(kinds),
            data_use_allowed=True, revoked_signal_revisions=frozenset(tuple(r) for r in revoked),
        )
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("uiii_grant_invalid_or_denied") from None
    return context, keys


__all__ = ["resolve_secret_ref", "resolve_uiii_grant"]
