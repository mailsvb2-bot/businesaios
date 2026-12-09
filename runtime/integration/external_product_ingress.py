"""HTTP ingress for signed external-product webhooks.

Read-only pre-authentication (fact replay + HMAC) rejects forged traffic before any decision is
proposed, so attackers cannot make the bot message the owner. Authenticated bodies go through the
sanctioned path: WorldState -> execute_runtime_decision -> business_admin@v1 ``xp_ingest``, whose
handler re-verifies and records the receipt fact (DecisionCore stays the single decision owner)."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime

from application.business_flows import external_products as xp
from application.business_flows.projection import flow_payloads
from runtime.decision_gateway import execute_runtime_decision
from runtime.integration.external_product_secrets import resolve_secret_ref, resolve_uiii_grant
from runtime.messaging_ingress import MessagingIngressEvent, messaging_event_to_world_state

SOURCE = "external_product_webhook"
MAX_BODY = xp.MAX_BODY_BYTES
_HEADERS = ("x-businesaios-timestamp", "x-businesaios-signature")


def _authenticate_snapshot(st, *, tenant_id, connector_id, raw_body, headers, now_ms, vault):
    if len(raw_body) > MAX_BODY:
        raise xp.SignatureError("external_product_body_too_large")
    connector = st.connectors.get(connector_id)
    secret = connector and resolve_secret_ref(
        connector.secret_ref, tenant_id=tenant_id, connector_id=connector_id, vault=vault,
    )
    h = {str(k).lower(): str(v) for k, v in headers.items()}
    return xp.authenticate(
        st, connector_id, secret=secret, timestamp_header=h.get(_HEADERS[0], ""),
        signature_header=h.get(_HEADERS[1], ""), body=raw_body,
        now=datetime.fromtimestamp(now_ms / 1000, UTC),
    )


def preauthenticate(event_store, *, tenant_id: str, connector_id: str, raw_body: bytes, headers: dict[str, str],
                    now_ms: int, vault=None) -> str | None:  # fmt: skip
    """Read-only authentication using the shared snapshot verifier."""
    st = xp.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"), discover=True)
    try:
        _authenticate_snapshot(st, tenant_id=tenant_id, connector_id=connector_id, raw_body=raw_body,
                               headers=headers, now_ms=now_ms, vault=vault)
    except xp.SignatureError as exc:
        return str(exc)
    return None


def world_state(*, tenant_id: str, owner_user_id: str, connector_id: str, raw_body: bytes,
                headers: dict[str, str], now_ms: int, business_id: str = ""):  # fmt: skip
    base = messaging_event_to_world_state(
        MessagingIngressEvent(channel="telegram", user_id=owner_user_id, chat_id=owner_user_id, tenant_id=tenant_id,
                              timestamp_ms=now_ms)  # fmt: skip
    )
    h = {str(k).lower(): str(v)[:512] for k, v in headers.items() if str(k).lower() in _HEADERS}
    session = {**dict(base.session), "source": SOURCE, "connector_id": connector_id[:64],
               "raw_body": raw_body.decode("utf-8", errors="strict"), "headers": h, "xp_business_id": business_id}  # fmt: skip
    return replace(base, session=session)


def ingest(*, core, executor, event_store, tenant_id: str, owner_user_id: str, connector_id: str, raw_body: bytes,
           headers: dict[str, str], now_ms: int | None = None, vault=None) -> tuple[int, str]:  # fmt: skip
    """Returns (http_status, code). 403 on forged/inactive, 202 after the decision path ran."""
    now = int(now_ms or time.time() * 1000)
    cid = str(connector_id or "").strip()
    if not owner_user_id:
        return 503, "external_product_owner_unconfigured"
    media_type = next((str(v).split(";", 1)[0].strip().lower()
                       for k, v in headers.items() if str(k).lower() == "content-type"), "")
    if media_type == "application/jose":
        # The existing XP route is the sole transport; the grant is loaded by the host.
        customer_ref = next((str(v) for k, v in headers.items()
                             if str(k).lower() == "x-uiii-customer-ref"), "")
        return ingest_provider_proof(
            core=core, executor=executor, event_store=event_store,
            tenant_id=tenant_id, owner_user_id=owner_user_id, connector_id=cid,
            customer_ref=customer_ref, raw_body=raw_body, now_ms=now, vault=vault,
        )
    return _ingest_signed(
        core=core, executor=executor, event_store=event_store, tenant_id=tenant_id,
        owner_user_id=owner_user_id, cid=cid, raw_body=raw_body, headers=headers,
        now=now, vault=vault,
    )


def _ingest_signed(
    *, core, executor, event_store, tenant_id: str, owner_user_id: str, cid: str,
    raw_body: bytes, headers: dict[str, str], now: int, vault=None, uiii_authorization=None,
) -> tuple[int, str]:
    if not owner_user_id:
        return 503, "external_product_owner_unconfigured"
    facts = flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")
    connectors = xp.replay(facts, discover=True)
    try:
        connector, fingerprint = _authenticate_snapshot(
            connectors, tenant_id=tenant_id, connector_id=cid, raw_body=raw_body,
            headers=headers, now_ms=now, vault=vault,
        )
    except xp.SignatureError as exc:
        return 403, str(exc)
    if connector.product_key == "uiii":
        if uiii_authorization is None:
            return 403, "uiii_jws_required"
        context, keys = uiii_authorization
        if not _uiii_connector_allowed(connector, context.customer_ref, business_id=context.business_id):
            return 403, "uiii_customer_or_business_binding_missing"
        try:
            if resolve_uiii_grant(connector, tenant_id=tenant_id, customer_ref=context.customer_ref, vault=vault) != (context, keys):
                return 403, "uiii_grant_changed"
        except ValueError:
            return 403, "uiii_grant_denied"
    elif uiii_authorization is not None:
        return 403, "uiii_connection_scope_mismatch"
    try:
        event = xp.parse_event(raw_body)
    except (ValueError, UnicodeError):
        return 422, "external_product_schema_invalid"
    if connector.business_id and event.get("observation"):
        from crm.customer_registry import CustomerRegistry

        customer_id = connector.bindings.get(event.get("customer_ref") or "", "")
        try:
            active = CustomerRegistry.is_active_customer(event_store, tenant_id=tenant_id,
                                                         business_id=connector.business_id, customer_id=customer_id)
        except (ValueError, RuntimeError, OSError):
            return 503, "external_product_customer_registry_unavailable"
        if not active:
            return 403, "external_product_customer_inactive"
    # Read-only preflight uses exactly the canonical revision and receipt rules.
    # The handler repeats these checks and the database arbitrates concurrent writes.
    scoped = xp.replay(facts, business_id=connector.business_id)
    try:
        pending_fact, receipt_id = xp.ingest_authenticated(
            scoped, connector, event, fingerprint=fingerprint,
            received_at=datetime.fromtimestamp(now / 1000, UTC).isoformat(),
        )
    except ValueError:
        return 409, "external_product_event_conflict"
    if uiii_authorization is not None and pending_fact is None:
        stored = scoped
    else:
        state = world_state(tenant_id=tenant_id, owner_user_id=owner_user_id, connector_id=cid, raw_body=raw_body,
                            headers=headers, now_ms=now, business_id=connector.business_id)  # fmt: skip
        execute_runtime_decision(issuer=core, executor=executor, state=state)
        stored = xp.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"),
                           business_id=connector.business_id)
    receipt = stored.receipts.get(receipt_id)
    if receipt is None:
        return 503, "external_product_receipt_unconfirmed"
    if receipt.get("payload_fingerprint") != fingerprint:
        return 409, "external_product_receipt_conflict"
    if uiii_authorization is not None and receipt.get("customer_id") != connector.bindings.get(event.get("customer_ref") or ""):
        return 409, "uiii_receipt_customer_binding_changed"
    return 202, "accepted"


def _discover_connector(event_store, tenant_id, connector_id):
    return xp.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"),
                     discover=True).connectors.get(connector_id)


def _uiii_connector_allowed(connector, customer_ref, *, business_id=None):
    return bool(connector and connector.status == "active" and connector.product_key == "uiii"
                and connector.business_id and (business_id is None or connector.business_id == business_id)
                and connector.bindings.get(customer_ref))


def ingest_uiii_proof(
    *, core, executor, event_store, tenant_id: str, owner_user_id: str,
    connector_id: str, compact_jws: str, context, verified_keys,
    now_ms: int | None = None, vault=None,
) -> tuple[int, str]:
    """Trusted internal bridge: pinned JWS proof -> existing signed XP ingress.

    Caller must supply a server-authorized MappingContext and canonical pinned
    key registry; no public client may supply either. This function creates no
    new decision or store and fails closed on unbound customer/connection scope.
    """
    from interfaces.uiii.signals import (
        SignalRejected, to_external_product_event, verify_signal, xp_headers,
    )

    now = int(now_ms if now_ms is not None else time.time() * 1000)
    when = datetime.fromtimestamp(now / 1000, UTC)
    if tenant_id != context.tenant_id or connector_id != context.connection_id:
        return 403, "uiii_connection_scope_mismatch"
    connector = _discover_connector(event_store, tenant_id, connector_id)
    if not _uiii_connector_allowed(connector, context.customer_ref, business_id=context.business_id):
        return 403, "uiii_customer_or_business_binding_missing"

    try:
        current_context, current_keys = resolve_uiii_grant(
            connector, tenant_id=tenant_id, customer_ref=context.customer_ref, vault=vault,
        )
    except ValueError:
        return 403, "uiii_grant_denied"
    if context != current_context or verified_keys != current_keys:
        return 403, "uiii_grant_changed"
    context, verified_keys = current_context, current_keys
    secret = resolve_secret_ref(
        connector.secret_ref, tenant_id=tenant_id,
        connector_id=connector_id, vault=vault,
    )
    if not secret or len(secret.encode("utf-8")) < xp.MIN_SECRET_BYTES:
        return 503, "uiii_connector_secret_unavailable"
    try:
        verified = verify_signal(compact_jws, context=context, keys=verified_keys, now=when)
        body = to_external_product_event(
            verified, context=context, keys=verified_keys, now=when,
        )
        headers = xp_headers(body, secret=secret.encode("utf-8"), now=when)
    except SignalRejected as exc:
        return 403, str(exc)
    return _ingest_signed(
        core=core, executor=executor, event_store=event_store,
        tenant_id=tenant_id, owner_user_id=owner_user_id,
        cid=connector_id, raw_body=body, headers=headers,
        now=now, vault=vault, uiii_authorization=(context, verified_keys),
    )


def ingest_provider_proof(
    *, core, executor, event_store, tenant_id: str, owner_user_id: str,
    connector_id: str, customer_ref: str, raw_body: bytes, now_ms: int, vault=None,
) -> tuple[int, str]:
    """Public JWS transport with host-owned keys and rights; never trust request grants."""
    if not raw_body or len(raw_body) > 96000 or not customer_ref or len(customer_ref) > 200:
        return 422, "uiii_proof_or_customer_invalid"
    try:
        compact_jws = raw_body.decode("ascii")
    except UnicodeError:
        return 422, "uiii_proof_invalid"
    connector = _discover_connector(event_store, tenant_id, connector_id)
    if not _uiii_connector_allowed(connector, customer_ref):
        return 403, "uiii_connector_or_customer_denied"
    try:
        context, keys = resolve_uiii_grant(
            connector, tenant_id=tenant_id, customer_ref=customer_ref, vault=vault,
        )
    except ValueError:
        return 403, "uiii_grant_denied"
    return ingest_uiii_proof(
        core=core, executor=executor, event_store=event_store, tenant_id=tenant_id,
        owner_user_id=owner_user_id, connector_id=connector_id, compact_jws=compact_jws,
        context=context, verified_keys=keys, now_ms=now_ms, vault=vault,
    )


__all__ = ["MAX_BODY", "SOURCE", "ingest", "ingest_provider_proof", "ingest_uiii_proof", "preauthenticate", "world_state"]
