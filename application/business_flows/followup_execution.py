"""Executor-side reservation for sales follow-ups. A completed claim means reserved, not sent."""
import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from application.business_flows import sales as sl
from application.business_flows.projection import flow_payloads, flow_rows
from application.organization.registry import business_timezone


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
    if not route or not sl.native_followup_route(business_id, channel, recipient, account, chat):
        return {}
    provider, field = route
    return {"_provider_native": {"provider_key": provider, "business_id": business_id, field: chat, "provider_account_id": account}}


def expected_delivery_key(*, decision_id, correlation_id, tenant_id, business_id, lead, track_payload=None):
    from runtime.messaging.outbound_message import build_outbound_message
    return build_outbound_message(decision_id=decision_id, correlation_id=correlation_id,
        tenant_id=tenant_id, business_id=business_id, user_id=lead.customer_id,
        text=lead.followup_text, reply_markup=None, callback_query_id=None,
        track_event_type=None, track_payload=track_payload, channel=lead.source,
        priority="normal", critical=True).delivery_key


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
            "reason": str(meta.get("mode") or meta.get("reason") or "acceptance_unknown")[:80],
            **({"approval_id": str(meta["approval_id"])} if meta.get("mode") == "approval_required" and meta.get("approval_id") else {})}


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


def declined_approval(lead, tenant_id, business_id, approvals):
    from governance.approval_contract import ApprovalStatus

    expected = {"lead_id": lead.lead_id, "followup_id": lead.followup_pending_id, "delivery_key": lead.followup_pending_key, "recipient": lead.followup_pending_recipient}
    channel, account, conversation = lead.followup_pending_route
    route = native_context(channel, business_id, expected["recipient"], conversation, account).get("_provider_native", {})
    if not all(expected.values()) or not route:
        return None
    matches = []
    for record in approvals:
        meta = record.request.metadata
        resume, completion = meta.get("approval_resume_context"), meta.get("approval_completion_context")
        binding = completion.get("sales_followup") if isinstance(completion, Mapping) else None
        if not isinstance(resume, Mapping) or not isinstance(binding, Mapping):
            continue
        provider = resume.get("provider_key")
        if record.request.tenant_id == tenant_id and resume.get("business_id") == business_id and all(binding.get(key) == value for key, value in expected.items()):
            # A matching but malformed or nonterminal record is also ambiguity.
            payload = resume.get("payload")
            if (provider != route["provider_key"] or resume.get("operation") != "message_send"
                    or meta.get("action_name") != f"provider.{provider}.message_send" or not isinstance(payload, Mapping)
                    or str(payload.get("provider_account_id") or "") != account
                    or str(payload.get("peer_id" if channel == "vk" else "chat_id") or "") != conversation):
                return None
            matches.append(record)
    if len(matches) != 1 or matches[0].status not in {ApprovalStatus.REJECTED, ApprovalStatus.CANCELLED, ApprovalStatus.EXPIRED}:
        return None
    record = matches[0]
    return {"step": "followup_declined", "delivery_key": lead.followup_pending_key, "approval_id": record.request.approval_id, "reason": record.status.value}


def crm_followup_target(event_store, *, scope, lead_id, leads):
    """Match the CRM lead to a single verified inbound route in the existing sales ledger."""
    from application.commerce.phase18_commercial_order import COMMERCIAL_ORDER_KINDS
    from application.lead.projector import LeadProjector
    from contracts.lead import LeadLifecycleStatus
    from contracts.messaging_event_identity import MessageDirection
    from crm.customer_registry import CustomerRegistry
    from lead_outcomes.client_outcome_order_store import OrderStore
    from runtime.messaging.conversation_registry import (
        ConversationLifecycleStatus,
        ConversationProjector,
        conversation_id_for,
    )
    from runtime.messaging.message_registry import MessageLifecycleStatus, MessageProjector
    from runtime.platform.client_outcome_persistence import ClientOutcomePersistenceOwner

    lead = LeadProjector(event_store).get(**scope, lead_id=lead_id)
    if lead.lifecycle_status is not LeadLifecycleStatus.ACTIVE or lead.status in {"won", "lost", "closed", "do_not_contact"} or not lead.conversation_id:
        raise ValueError("crm_followup_lead_ineligible")
    conversation = ConversationProjector(event_store).get(**scope, conversation_id=lead.conversation_id)
    if conversation.lifecycle_status is not ConversationLifecycleStatus.OPEN or conversation.customer_id != lead.customer_id or conversation.channel != lead.channel:
        raise ValueError("crm_followup_conversation_ineligible")
    orders = OrderStore(backend=ClientOutcomePersistenceOwner.default().registry("order"), event_store=event_store)
    if any(order.order_kind in COMMERCIAL_ORDER_KINDS and orders.get_order_specialization(
        **scope, order_id=order.order_id).get("lead_id") == lead_id for order in orders.list_for_business(**scope)):
        raise ValueError("crm_followup_existing_order")
    matches = [
        item for item in leads if item.source == lead.channel and item.conversation_ref
        and native_context(item.source, scope["business_id"], item.customer_id, item.conversation_ref, item.provider_account_id)
        and conversation_id_for(**scope, channel=item.source, route_ref=item.conversation_ref) == lead.conversation_id
        and CustomerRegistry.owns_active_identity(event_store, **scope, customer_id=lead.customer_id,
                                                  channel=item.source, external_subject=item.customer_id)
    ]
    if len(matches) != 1:
        raise ValueError("crm_followup_verified_route_required")
    inbound = tuple(sorted(item.message_id for item in MessageProjector(event_store).list_for_business(**scope)
        if item.conversation_id == lead.conversation_id and item.customer_id == lead.customer_id
        and item.channel == lead.channel and item.direction is MessageDirection.INBOUND
        and item.lifecycle_status is MessageLifecycleStatus.RECORDED))
    if not inbound:
        raise ValueError("crm_followup_inbound_required")
    return matches[0], hashlib.sha256(json.dumps(inbound).encode()).hexdigest()


def booking_conversion_projection(event_store, scope, state):
    """ClientPlatform booking conversions stop subsequent acquisition follow-ups, even after cancellation."""
    from application.business_flows import bookings as bk
    from crm.customer_registry import CustomerRegistry

    business = scope.get("business_id")
    if not business or not state.leads:
        return state
    try:
        rows = flow_rows(event_store, **scope, event_type="bookings@v1", strict=True)
        changes = []
        bk.replay([fact for _, fact in rows], changes=changes)
        latest, by_customer, created = {}, {}, {}
        def crm(channel, subject):
            return CustomerRegistry.active_identity_owner(event_store, **scope, channel=channel, external_subject=subject)
        for index, step, before, after in changes:
            if step != "booked" or before.status != "open" or after.status != "booked" or not after.customer_id:
                continue
            route = bk.booking_native_route(after.customer_id)
            if not route and not (after.customer_id.isascii() and after.customer_id.isdecimal()):
                continue  # Unclaimed imports and malformed coordinates cannot prove a conversion.
            channel, account, subject = route or ("telegram", "", after.customer_id)
            at = rows[index][0]
            key = (channel, account, subject)
            latest[key] = max(at, latest.get(key, -1))
            if channel in bk.PRIVATE_CUSTOMER_REPLY_RECIPIENTS and not bk.private_booking_active(event_store,scope["tenant_id"],business,after.customer_id):
                continue
            if customer := crm(channel, subject):
                key = (customer, channel)
                by_customer[key] = max(at, by_customer.get(key, -1))
        if not latest:
            return state
        for at, fact in flow_rows(event_store, **scope, event_type="sales_pipeline@v1", strict=True):
            if fact.get("step") in {"lead_added", "lead_inbound"} and fact.get("lead_id"):
                created.setdefault(fact["lead_id"], at)
        for lid, lead in state.leads.items():
            if not sl.native_followup_route(business, lead.source, lead.customer_id, lead.provider_account_id, lead.conversation_ref):
                continue
            key = (lead.source, "" if lead.source == "telegram" else lead.provider_account_id, lead.customer_id)
            customer = crm(lead.source, lead.customer_id)
            latest_at = max(latest.get(key, -1), *(by_customer.get((customer, channel), -1) for channel in {"telegram", "vk", "max", *bk.PRIVATE_CUSTOMER_REPLY_RECIPIENTS} - {lead.source}))
            if lid not in created:
                state.leads[lid] = replace(lead, followup_route_block="booking_evidence_unavailable")
            elif latest_at >= created[lid]:
                state.leads[lid] = replace(lead, followup_route_block="booking_conversion")
    except Exception:  # noqa: BLE001 - booking evidence must fail closed, never falsely cancel
        for lid, lead in state.leads.items():
            state.leads[lid] = replace(lead, followup_route_block="booking_evidence_unavailable")
    return state


def stop_converted_followups(event_store, scope, effects, env):
    """Only existing active plans are cancelled; uncertain delivery reservations remain intact."""
    if not scope.get("business_id"):
        return
    state = booking_conversion_projection(event_store, scope, sl.replay(flow_payloads(event_store, **scope, event_type="sales_pipeline@v1")))
    for lead in state.leads.values():
        if lead.followup_id and lead.followup_route_block == "booking_conversion":
            try:
                effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                    user_id=lead.customer_id, event_type="sales_pipeline@v1", payload={
                        **scope, "step": "followup_cancelled", "lead_id": lead.lead_id, "followup_id": lead.followup_id, "reason": "booking"})
            except Exception:
                from core.observability.silent import swallow
                swallow(__name__, "booking_followup_cancel")  # Booking is durable; subsequent delivery rechecks its evidence.


class FollowupOutsideSendWindow(RuntimeError):
    def __init__(self, delay_seconds: int):
        super().__init__('sales_followup_outside_send_window')
        self.delay_seconds = delay_seconds

def validate_approved_followup(event_store, tenant_id, business_id, provider_key, provider_payload, followup):
    """The existing sales ledger is authoritative at approval and on each worker attempt."""
    if event_store is None or not isinstance(followup, dict):
        raise RuntimeError('sales_followup_no_longer_eligible')
    from application.business_flows import sales_followups
    facts = flow_payloads(event_store, tenant_id=tenant_id, business_id=business_id, event_type='sales_pipeline@v1')
    lead = booking_conversion_projection(event_store, {'tenant_id': tenant_id, 'business_id': business_id}, sl.replay(facts)).leads.get(followup.get('lead_id'))
    if (not lead or not lead.followup_id or lead.followup_id != followup.get('followup_id')
            or lead.followup_pending_id != lead.followup_id or lead.followup_pending_key != followup.get('delivery_key')
            or lead.followup_pending_recipient != followup.get('recipient') or not sales_followups.allowed(lead)):
        raise RuntimeError('sales_followup_no_longer_eligible')
    if (followup.get('crm_lead_id') or '') != lead.crm_followup_lead_id:
        raise RuntimeError('crm_followup_binding_mismatch')
    if crm_lead_id := followup.get('crm_lead_id'):
        try:
            _, current = crm_followup_target(event_store, scope={"tenant_id": tenant_id, "business_id": business_id},
                                             lead_id=crm_lead_id, leads=[lead])
            if current != followup.get('crm_inbound_fingerprint'):
                raise ValueError("crm_followup_inbound_changed")
        except (ValueError, LookupError) as exc:
            raise RuntimeError('crm_followup_no_longer_eligible') from exc
    route = native_context(lead.source, business_id, lead.customer_id, lead.conversation_ref, lead.provider_account_id).get('_provider_native', {})
    if (route.get('provider_key') != provider_key or provider_payload.get('provider_account_id') != route.get('provider_account_id')
            or provider_payload.get('peer_id' if lead.source == 'vk' else 'chat_id') != lead.conversation_ref
            or str(provider_payload.get('message') or provider_payload.get('text') or '') != lead.followup_text):
        raise RuntimeError('sales_followup_approved_route_mismatch')
    now = int(time.time() * 1000)
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=business_id)
    next_send = sales_followups.shift_out_of_night(max(now, lead.followup_due_ms), tz)
    if next_send > now:
        raise FollowupOutsideSendWindow((next_send - now + 999) // 1000)


def accept_approved_followup(context, tenant_id, business_id, result):
    from runtime.platform.delivery_state import mark_accepted
    external = str(dict(result.metadata.get('parsed_response') or {}).get('resource_id') or '').strip()
    if result.accepted and result.status == 'live_executed' and external and external != context['delivery_key']:
        mark_accepted(context['delivery_key'], external_id=external, metadata={'tenant_id': tenant_id,
            'business_id': business_id, 'user_id': context['recipient'], 'sales_followup_accepted': True})


FOLLOWUP_OPS = frozenset({"followup", "followup_plan", "followup_cancel", "optout", "followup_dispatch", "crm_followup"})


def _recorded_lead(event_store, scope, record, change, actor):
    saved = record(change["lead_id"], change.get("followup_id", ""), actor, change)
    if isinstance(saved, dict) and saved.get("ok") is True:
        return booking_conversion_projection(event_store, scope, sl.replay([p for _, p in flow_rows(event_store, **scope, event_type="sales_pipeline@v1", strict=True)])).leads.get(change["lead_id"])


def _followups(done, st, op, arg, now, *, tenant_id, event_store, business_id="", dispatch, record, actor):
    from application.business_flows import automation_policy as ap
    from application.business_flows import sales_ai as sa
    from application.business_flows import sales_followups as sf
    coords = {"tenant_id": tenant_id, "business_id": business_id or None}
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=business_id)
    try:
        if op == "followup":
            if not arg:
                return done(f"✉️ К отправке: {len(sf.due(st, now_ms=now))}. Откройте карточку лида для плана; /send_followups — обработать готовые.")
            lead = sl.pick(st, arg)
            return done(f"✉️ Напоминание клиенту {lead.name}\n\n{sf.status(lead)}")
        if op in {"followup_plan", "followup_cancel"}:
            change = (sf.plan(st, arg, now_ms=now, tz=tz) if op == "followup_plan" else sf.cancel(st, arg))
            current = _recorded_lead(event_store, coords, record, change, actor)
            if current is None:
                return done("⚠️ Изменение напоминания не подтверждено: откройте карточку лида.")
            if op == "followup_plan":
                if current.followup_id != change["followup_id"] or current.followup_text != change["text"] or not sf.allowed(current):
                    return done("⚠️ Напоминание не подтверждено. " + sf.status(current))
                return done("✉️ Напоминание запланировано")
            if current.followup_id:
                return done("⚠️ Отмена не подтверждена: проверьте текущий план.")
            return done("✖️ Напоминание отменено" + ("; предыдущая отправка требует сверки." if current.followup_pending_id else ""))
        if op == "optout":
            change = sf.optout(st, arg)
            with sa.consent_serialization(event_store, tenant_id, business_id):
                current = _recorded_lead(event_store, coords, record, change, actor)
            return done("🚫 Клиенту больше не пишем по этому каналу" if current and current.followup_suppressed
                        else "⚠️ Запрет не подтверждён: повторите команду.")
    except ValueError as exc:
        return done(f"⚠️ Не получилось: {exc}")
    if ap.in_quiet_hours(now, tz):
        return done("🌙 Сейчас тихие часы (22:00–08:00), отправка отложена.")
    due, sent, pending = sf.due(st, now_ms=now), 0, 0
    for x in due:
        result = dispatch(x)
        sent += result == "settled"
        pending += result == "pending"
    return done(f"Подтверждено провайдером: {sent}; требуют сверки: {pending}; всего: {len(due)}.")

def dispatch_sales_followups(done, st, op, arg, now, *, body, effects, env, tenant_id, event_store, lead_idempotency_path):
    from application.business_flows import sales_followups as sf
    from runtime.platform.delivery_state import get_receipt

    scope = str(body.get("business_id") or "").strip()
    coords = {"tenant_id": tenant_id, "business_id": scope}

    approvals = None
    def reconciled(lead, key, recipient):
        nonlocal approvals
        receipt = get_receipt(key)
        if receipt is not None:
            return receipt_outcome(receipt, tenant_id=tenant_id, business_id=scope, recipient=recipient, delivery_key=key)
        if not lead.followup_pending_id:
            return None
        if approvals is None:
            from governance.approval_store import build_default_approval_store
            try:
                approvals = build_default_approval_store().list_for_tenant(tenant_id=tenant_id)
            except Exception:
                approvals = ()  # Unavailable authority is not proof of non-delivery.
        return declined_approval(lead, tenant_id, scope, approvals)

    def record(lead_id, followup_id, recipient, fact):
        return effects.track_event(decision_id=env.decision.decision_id,
            correlation_id=env.decision.correlation_id, user_id=recipient,
            event_type="sales_pipeline@v1", payload={
                "lead_id": lead_id, "followup_id": followup_id, "business_id": scope,
                "tenant_id": tenant_id, "user_id": recipient, **fact})

    # Read-only at the provider boundary. Never resend an uncertain operation.
    if scope and op in {"followup_dispatch", "crm_followup", "followup_plan", "followup"}:
        settled = False
        for lead in st.leads.values():
            if lead.followup_pending_id and lead.followup_pending_key and lead.followup_pending_recipient:
                fact = reconciled(lead, lead.followup_pending_key, lead.followup_pending_recipient)
                if fact is not None:
                    saved = record(lead.lead_id, lead.followup_pending_id, lead.followup_pending_recipient, fact)
                    settled |= isinstance(saved, dict) and saved.get("ok") is True
        if settled:
            st = sl.replay(flow_payloads(event_store, **coords, event_type="sales_pipeline@v1"))

    st = booking_conversion_projection(event_store, coords, st)
    approval = {}

    def dispatch(lead):
        if booking_conversion_projection(event_store, coords, sl.State(leads={lead.lead_id: lead})).leads[lead.lead_id].followup_route_block:
            return "blocked"
        route = native_context(lead.source, scope, lead.customer_id, lead.conversation_ref, lead.provider_account_id)
        if not route:
            return "blocked"
        completion = {"lead_id": lead.lead_id, "followup_id": lead.followup_id}
        if lead.crm_followup_lead_id:
            try:
                _, inbound = crm_followup_target(event_store, scope=coords, lead_id=lead.crm_followup_lead_id, leads=[lead])
                if inbound != lead.crm_followup_inbound:
                    return "blocked"
                completion["crm_inbound_fingerprint"] = inbound
            except (LookupError, ValueError):
                return "blocked"
            completion["crm_lead_id"] = lead.crm_followup_lead_id
        route["_sales_followup"] = completion
        delivery_key = expected_delivery_key(decision_id=env.decision.decision_id,
            correlation_id=env.decision.correlation_id, tenant_id=tenant_id,
            business_id=scope, lead=lead, track_payload=route)
        if not delivery_key:
            return "blocked"
        may_send, original_key = reserve_followup(lead_idempotency_path, tenant_id, scope, lead, delivery_key)
        if not original_key:
            return "pending"
        delivery_key = original_key
        identity = (lead.lead_id, lead.followup_id, lead.customer_id)
        started = record(*identity, {"step": "followup_started", "delivery_key": delivery_key, "recipient": lead.customer_id})
        if not isinstance(started, dict) or started.get("ok") is not True:
            return "pending"
        if not may_send:
            fact = reconciled(lead, delivery_key, lead.customer_id)
            saved = record(*identity, fact) if fact is not None else None
            return "settled" if isinstance(saved, dict) and saved.get("ok") is True else "pending"
        try:
            delivery = effects.send_message(decision_id=env.decision.decision_id,
                correlation_id=env.decision.correlation_id, tenant_id=tenant_id,
                business_id=scope, user_id=lead.customer_id, text=lead.followup_text,
                channel=lead.source, track_payload=route)
        except Exception:
            delivery = None
        fact = outcome(delivery)
        if fact.get("delivery_key") != delivery_key:
            fact = {"step": "followup_pending", "reason": "receipt_key_unconfirmed",
                    "delivery_key": delivery_key}
        saved = record(*identity, fact)
        if fact.get("approval_id") and isinstance(saved, dict) and saved.get("ok") is True:
            approval["approval_id"] = fact["approval_id"]
        return "settled" if (fact["step"] == "followup_settled" and
                             isinstance(saved, dict) and saved.get("ok") is True) else "pending"

    if op == "crm_followup":
        try:
            request = json.loads(arg)
            if not isinstance(request, dict) or set(request) != {"lead_id", "text"}:
                raise ValueError("crm_followup_fields_invalid")
            if not isinstance(request["lead_id"], str) or not request["lead_id"].strip():
                raise ValueError("crm_followup_lead_id_invalid")
            text = request["text"]
            if not isinstance(text, str) or not text.strip() or len(text.strip()) > 1000:
                raise ValueError("crm_followup_text_invalid")
            target, inbound = crm_followup_target(event_store, scope=coords, lead_id=request["lead_id"], leads=st.leads.values())
            tz = business_timezone(event_store, tenant_id=tenant_id, business_id=scope)
            if sf.shift_out_of_night(now, tz) != now:
                raise ValueError("sales_followup_outside_send_window")
            plan = sf.plan_for_lead(target, text.strip(), now_ms=now, tz=tz, hours=0)
        except (LookupError, ValueError, TypeError) as exc:
            return {"ok": False, "reason": str(exc)}
        plan.update(crm_followup_lead_id=request["lead_id"], crm_followup_inbound=inbound)
        target = _recorded_lead(event_store, coords, record, plan, target.customer_id)
        if not target or target.followup_id != plan["followup_id"] or target.followup_text != plan["text"] or not sf.allowed(target):
            return {"ok": False, "reason": "crm_followup_plan_unconfirmed"}
        dispatch(target)
        return {"ok": bool(approval), "reason": "approval_requested" if approval else "approval_unconfirmed", **approval}
    return _followups(done, st, op, arg, now, tenant_id=tenant_id,
                      event_store=event_store, business_id=scope, dispatch=dispatch, record=record, actor=body["user_id"])
