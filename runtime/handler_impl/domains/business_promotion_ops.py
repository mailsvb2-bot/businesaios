"""Slot-promotion sub-dispatch; the existing booking owner persists its facts."""
from __future__ import annotations

from application.business_flows import catalog as cg
from application.business_flows import native_channels as nc
from application.business_flows import projection
from application.business_flows import promotions as pm
from runtime.platform.config.env_flags import env_str

PROMO_OPS = frozenset({"promote", "promotions", "promo_open", "promo_book"})

def _destination(camp, *, tenant_id, event_store, business_id=None):
    """Acquisition destination for a campaign over the replayed bot + native channel connections."""
    from application.business_flows import bot_provisioning as botprov

    bots = list(botprov.replay(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="bot_provisioning@v1", business_id=business_id)).values())
    conns = nc.messenger_connections(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1", business_id=business_id))
    return pm.acquisition_destination(camp, base_url=env_str("PUBLIC_BASE_URL", ""), bots=bots, connections=conns)


def _verified_promotion_origin(store, body, tenant, business):
    """Only the native message that created the canonical lead can source a promotion."""
    from contracts.messaging_event_identity import MessageDirection, MessageIdentity
    from core.admin.roles_read_model import platform_admin, role_bindings
    from crm.customer_registry import CustomerRegistry
    from runtime.execution.context import current_execution_business_id
    from runtime.handler_impl.domains.partner_ops import _referral_canonical_lead
    from runtime.messaging.message_registry import (
        MessageProjector,
        message_entity_id_for,
    )
    from runtime.safety import verified_native_inbound_coordinates

    channel, actor, account = body.get("channel"), body.get("user_id"), body.get("provider_account_id")
    if channel not in {"vk", "max"} or not business or not account or current_execution_business_id() != business:
        return None
    if not (coordinates := verified_native_inbound_coordinates(tenant, channel, actor)):
        return None
    transport, chat = coordinates
    try:
        grants = role_bindings(store, tenant_id=tenant, user_id=actor)
        if platform_admin(actor) or grants.get("") or grants.get(business):
            return None
        scope = dict(tenant_id=tenant, business_id=business)
        customer = CustomerRegistry.active_identity_owner(store, **scope, channel=channel, external_subject=actor, provider_account_id=account)
        lead = _referral_canonical_lead(store, tenant, business, channel, chat, customer, return_record=True)
        if not lead:
            return None
        identity = MessageIdentity(transport, tenant, channel, MessageDirection.INBOUND, business)
        mid = message_entity_id_for(identity=identity, business_id=business)
        message = MessageProjector(store).get(**scope, message_id=mid)
        if lead.origin_message_id == mid and (message.customer_id, message.conversation_id, message.channel, message.direction, message.lifecycle_status.value) == (customer, lead.conversation_id, channel, MessageDirection.INBOUND, "recorded") and 0 < message.created_at_ms <= lead.created_at_ms:
            return {"lead_id":lead.lead_id,"customer_id":customer,"message_id":mid,"channel":channel}
    except (ValueError, LookupError, RuntimeError):
        return None
    return None


def _promotions(done, bk, op, arg, now, slots, facts, *, user_id, tenant_id, event_store, tz, business_id=None, body=None):
    """Slot promotions (donor ``promotions``): owner creates/refreshes, customer opens/books with attribution."""
    import secrets

    camps = pm.replay(facts)
    c = cg.replay(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1", business_id=business_id))

    def line(slot_id: str) -> str:
        return bk.fmt(slots[slot_id], tz) if slot_id in slots else "слот удалён"

    if op == "promotions":
        return done(pm.stats_text(camps, line), None)
    if op == "promote":
        n, _, channel = arg.partition(" ")
        opens = bk.upcoming(slots, now_ms=now, status="open")
        if not n.isdigit() and opens:  # donor prepare_nearest_acquisition_destination: no N -> nearest open slot
            n, channel = str(opens.index(pm.nearest_open_slot(opens)) + 1), arg.strip()
        if not n.isdigit() or not 0 < int(n) <= len(opens):
            raise ValueError("/promote [N] [канал] — N из /slots; без N — ближайшее свободное время")
        slot = opens[int(n) - 1]
        oid = next((f.get("offering_id") for f in facts
                    if f.get("step") == "slot_opened" and f.get("slot_id") == slot.slot_id), None)
        selection, off = pm.scope_for_slot(c, tenant_id, business_id, oid)
        brief = pm.Brief(c.activity[:80], c.activity, off.title if off else slot.title,
                         off.description if off else "", bk.fmt(slot, tz), slot.duration_min)
        ch = pm.save(camps, slot_id=slot.slot_id, channel=channel or "telegram", brief=brief, new_token=secrets.token_urlsafe(12), commercial_scope=selection)
        if off:
            ch.update(offering_id=off.offering_id, direction_id=off.direction_id)
        camp = pm.replay([ch])[ch["promotion_id"]]
        links = pm.destination_lines(_destination(camp, tenant_id=tenant_id, event_store=event_store, business_id=business_id))
        return done(
            f"📣 Кампания [{camp.channel}] готова. Ссылка: /start {pm.PREFIX}{camp.token}\n"
            + "".join(x + "\n" for x in links)
            + "\n"
            + pm.card(camp, line(slot.slot_id)),
            ch,
        )
    token = pm.parse_start_payload(arg) or arg
    camp = pm.by_token(camps, token)
    slot = slots.get(camp.slot_id)
    pm.validate_campaign_scope(c, camp, tenant_id, business_id)
    if op == "promo_open":
        change = pm.opened_fact(camp, user_id)
        if change and body and (origin := _verified_promotion_origin(event_store, body, tenant_id, business_id)):
            change["crm_origin"] = origin
        return done(pm.card(camp, line(camp.slot_id)), change)
    if slot is None or slot.status != "open" or slot.starts_at_ms <= now:
        raise ValueError("это время уже недоступно, смотрите /slots")
    ch = {
        **bk.book(slots, slot, customer_id=user_id, now_ms=now),
        "promotion_id": camp.campaign_id,
        "source_token": camp.token,
        **pm.scope_fact(camp.commercial_scope),
    }
    return done(f"✅ Вы записаны: {line(slot.slot_id)}", ch)
