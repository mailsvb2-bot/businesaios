"""Executor-side reservation for sales follow-ups. A completed claim means reserved, not sent."""
from pathlib import Path
from uuid import uuid4


def _claim_key(tenant_id, business_id, lead):
    from reliability.idempotency_scope import build_idempotency_key
    return build_idempotency_key(tenant_id=tenant_id, namespace="sales_followup",
        operation="dispatch", key=f"{business_id}:{lead.lead_id}:{lead.followup_id}",
        semantic_scope={"business_id": business_id, "lead_id": lead.lead_id,
                        "followup_id": lead.followup_id, "source": lead.source,
                        "recipient": lead.customer_id, "conversation": lead.conversation_ref,
                        "text": lead.followup_text, "provider_account_id": lead.provider_account_id})


def reserve_followup(path, tenant_id, business_id, lead, delivery_key):
    """Return (may_send, original_receipt_key). Completed claims are never resent."""
    from reliability.idempotency_contract import IdempotencyResolution
    from reliability.idempotency_store import JsonlIdempotencyStore

    if not path or not business_id or not lead.followup_id or not delivery_key:
        return False, ""
    store = JsonlIdempotencyStore(Path(path))
    key = _claim_key(tenant_id, business_id, lead)
    owner = uuid4().hex
    claim = store.reserve(key=key, owner_id=owner, lease_ttl_seconds=300)
    if claim.resolution is IdempotencyResolution.REPLAY_COMPLETED:
        record = store.get(key=key)
        ref = str(getattr(record, "result_ref", "") or "")
        # Legacy claims stored a followup ID, not a receipt key. Do not guess.
        if len(ref) != 64 or any(c not in "0123456789abcdef" for c in ref):
            return False, ""
        return False, ref
    if claim.resolution is not IdempotencyResolution.ACCEPTED:
        return False, ""
    store.mark_completed(key=key, owner_id=owner, result_ref=delivery_key)
    return True, delivery_key


def native_context(channel, business_id, recipient, chat, account):
    route = {"telegram": ("telegram_bot", "chat_id"), "vk": ("vk_messaging", "peer_id"), "max": ("max_messaging", "chat_id")}.get(channel)
    if not route or not business_id or (channel != "max" and chat != recipient) or not all(
        value.isascii() and value.isdecimal() and value.strip("0") for value in (recipient, chat, account)
    ):
        return {}
    provider, field = route
    return {"_provider_native": {"provider_key": provider, "business_id": business_id, field: chat, "provider_account_id": account}}


def expected_delivery_key(*, decision_id, correlation_id, tenant_id, business_id, lead, track_payload=None):
    from runtime.messaging.outbound_message import build_outbound_message
    msg = build_outbound_message(decision_id=decision_id, correlation_id=correlation_id,
        tenant_id=tenant_id, business_id=business_id, user_id=lead.customer_id,
        text=lead.followup_text, reply_markup=None, callback_query_id=None,
        track_event_type=None, track_payload=track_payload, channel=lead.source,
        priority="normal", critical=True)
    return msg.delivery_key


def outcome(delivery):
    """Only a provider external ID proves acceptance; a ledger key does not."""
    raw = delivery if isinstance(delivery, dict) else {}
    raw = raw.get("delivery", raw)
    raw = raw if isinstance(raw, dict) else {}
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    receipt = meta.get("receipt") if isinstance(meta.get("receipt"), dict) else {}
    ref = str(meta.get("external_id") or receipt.get("external_id") or "").strip()
    key = str(meta.get("delivery_key") or "").strip()
    if raw.get("ok") is True and ref and ref != key and (
            meta.get("delivery_finalized") is True or meta.get("provider_status") == "live_executed"):
        return {"step": "followup_settled", "delivery_ref": ref, "delivery_key": key}
    return {"step": "followup_pending", "delivery_key": key,
            "reason": str(meta.get("mode") or meta.get("reason") or "acceptance_unknown")[:80]}


def receipt_outcome(receipt, *, tenant_id, business_id, recipient, delivery_key):
    """Settle only an existing, scoped, finalized provider receipt; never resend."""
    if not isinstance(receipt, dict) or not delivery_key:
        return None
    meta = receipt.get("metadata")
    if not isinstance(meta, dict):
        return None
    expected = {"tenant_id": tenant_id, "business_id": business_id, "user_id": recipient}
    if any(not value or str(meta.get(key) or "") != str(value) for key, value in expected.items()):
        return None
    if receipt.get("message_id") != delivery_key or not (receipt.get("delivery_phase") == "finalized" or meta.get("sales_followup_accepted") is True):
        return None
    ref = str(receipt.get("external_id") or "").strip()
    if not ref or ref == delivery_key:
        return None
    return {"step": "followup_settled", "delivery_ref": ref, "delivery_key": delivery_key}


def validate_approved_followup(event_store, tenant_id, business_id, provider_key, provider_payload, followup):
    """The existing sales ledger is authoritative at approval and on each worker attempt."""
    if event_store is None or not isinstance(followup, dict):
        raise RuntimeError('sales_followup_no_longer_eligible')
    from application.business_flows import sales, sales_followups
    from application.business_flows.projection import flow_payloads
    from application.organization.registry import business_timezone
    from time import time
    facts = flow_payloads(event_store, tenant_id=tenant_id, business_id=business_id, event_type='sales_pipeline@v1')
    lead = sales.replay(facts).leads.get(followup.get('lead_id'))
    if (not lead or not lead.followup_id or lead.followup_id != followup.get('followup_id')
            or lead.followup_pending_id != lead.followup_id or lead.followup_pending_key != followup.get('delivery_key')
            or lead.followup_pending_recipient != followup.get('recipient') or not sales_followups.allowed(lead)):
        raise RuntimeError('sales_followup_no_longer_eligible')
    route = native_context(lead.source, business_id, lead.customer_id, lead.conversation_ref, lead.provider_account_id).get('_provider_native', {})
    if (route.get('provider_key') != provider_key or provider_payload.get('provider_account_id') != route.get('provider_account_id')
            or provider_payload.get('peer_id' if lead.source == 'vk' else 'chat_id') != lead.conversation_ref
            or str(provider_payload.get('message') or provider_payload.get('text') or '') != lead.followup_text):
        raise RuntimeError('sales_followup_approved_route_mismatch')
    now = int(time() * 1000)
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=business_id)
    if now < lead.followup_due_ms or sales_followups.shift_out_of_night(now, tz) != now:
        raise RuntimeError('sales_followup_outside_send_window')


def accept_approved_followup(context, tenant_id, business_id, result):
    from runtime.platform.delivery_state import mark_accepted
    external = str(dict(result.metadata.get('parsed_response') or {}).get('resource_id') or '').strip()
    if result.accepted and result.status == 'live_executed' and external and external != context['delivery_key']:
        mark_accepted(context['delivery_key'], external_id=external, metadata={'tenant_id': tenant_id,
            'business_id': business_id, 'user_id': context['recipient'], 'sales_followup_accepted': True})
