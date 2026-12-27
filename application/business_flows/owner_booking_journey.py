"""Owner booking lifecycle + public storefront connection (port of donor owner_booking_journey).

Pure: returns ``bookings@v1`` / ``sales_pipeline@v1`` facts for the executor to append.
Customer cards are created only through the injected canonical CRM ``ensure_customer``
(executor ``ensure_customer_identity``); nothing here writes or sends.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from application.business_flows import bookings as bk
from application.business_flows.projection import stable_id

CANON_OWNER_BOOKING_JOURNEY = True
BOOKED_CANCEL = "На это время уже записан клиент. Сначала свяжитесь с ним — занятую запись нельзя удалить молча."
BOOKED_REPLACE = "На это время уже записан клиент. Занятую запись нельзя перенести без согласования с клиентом."
STAFF_LINK = ("Это публичная ссылка для клиентов. Владелец и сотрудники могут проверить её "
              "через кнопку «Посмотреть глазами клиента».")


def owner_slot(slots: dict[str, bk.Slot], slot_id: str) -> bk.Slot:
    slot = slots.get(str(slot_id or ""))
    if slot is None:
        raise ValueError("slot_not_found")
    return slot


def cancel_slot(slots: dict[str, bk.Slot], slot_id: str) -> dict[str, Any] | None:
    """Close an unclaimed slot; booked slots are refused, already-closed is a no-op (None)."""
    slot = owner_slot(slots, slot_id)
    if slot.status == "booked":
        raise ValueError(BOOKED_CANCEL)
    if slot.status != "open":
        return None
    return {"step": "slot_closed", "slot_id": slot.slot_id}


def replace_slot(slots: dict[str, bk.Slot], slot_id: str, local_start: str, duration_minutes: int, *,
                 now_ms: int, tz: str = "Europe/Moscow") -> list[dict[str, Any]]:
    """Close one open slot and open its replacement in the same fact batch (atomic append)."""
    old = owner_slot(slots, slot_id)
    if old.status == "booked":
        raise ValueError(BOOKED_REPLACE)
    if old.status != "open":
        raise ValueError("Изменять можно только свободное опубликованное время")
    new = bk.parse_slot(f"{local_start} {int(duration_minutes)} {old.title}", now_ms=now_ms, tz=tz)
    return [{"step": "slot_closed", "slot_id": old.slot_id}, new]


def is_storefront_staff(staff_user_ids: Collection[str], telegram_user_id: int) -> bool:
    if isinstance(telegram_user_id, bool) or not isinstance(telegram_user_id, int) or telegram_user_id <= 0:
        raise ValueError("telegram_user_id must be a positive integer")
    return str(telegram_user_id) in {str(x) for x in staff_user_ids}


def connect_storefront_customer(
    sales_payloads: list[dict[str, Any]], *, staff_user_ids: Collection[str], business_active: bool,
    business_name: str, telegram_user_id: int, display_name: str | None,
    ensure_customer: Callable[..., str], channel: str = "telegram", provider_account_id: str = "",
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Link a public-link visitor as a customer; one stable storefront lead, replay-safe inbound fact."""
    if is_storefront_staff(staff_user_ids, telegram_user_id):
        raise ValueError(STAFF_LINK)
    if not business_active:
        raise LookupError("Публичная страница этого бизнеса больше недоступна")
    uid = str(telegram_user_id)
    route = bk.booking_customer_key(uid, channel, provider_account_id)
    customer_id = ensure_customer(channel=channel, external_subject=uid, display_name=display_name)
    key = f"public-storefront-open:{route}"
    seen = {str(p.get("dedupe_key")) for p in sales_payloads if p.get("step") == "lead_inbound"}
    fact = None if key in seen else {
        "step": "lead_inbound", "lead_id": stable_id("lead", f"public-storefront:{'telegram:' if channel == 'telegram' else ''}{route}"),
        "name": (str(display_name or "").strip() or f"Клиент {uid[-6:]}")[:80], "source": channel,
        "surface": "public_storefront", "customer_id": customer_id, "dedupe_key": key,
    }
    return {"business_name": business_name, "customer_id": customer_id}, fact

def booking_slot_view(slot,facts):
    return {"id":slot.slot_id,"title":slot.title,"starts_at_ms":slot.starts_at_ms,"duration_min":slot.duration_min,"status":slot.status,"revision":slot.revision,"web_editable":slot.status=="open" and not any(p.get("step")=="booked" and p.get("slot_id")==slot.slot_id for p in facts),
            "offering_id":next((p.get("offering_id") for p in facts if p.get("step")=="slot_opened" and p.get("slot_id")==slot.slot_id),None)}


def booking_reminder_review(store, tenant_id, business_id, slots, facts, *, now_ms, read_history):
    """Bounded primary-route status from existing facts/history, never dispatch or infer delivery."""
    from application.business_autonomy.provider_delivery_truth import provider_approval_completion_truth

    slots = [slot for slot in slots if slot.status == "booked" and slot.starts_at_ms > now_ms]
    if not slots:
        return []
    blocked = bk.inactive_imported_booking_routes(facts, store, tenant_id, business_id, now_ms, slot_ids={s.slot_id for s in slots})
    recorded = {(p["slot_id"], p["customer_id"], p["revision"], p["minutes"]) for p in facts
                if p.get("step") == "reminder_sent" and all(isinstance(p.get(k), str) for k in ("slot_id", "customer_id"))
                and all(type(p.get(k)) is int for k in ("revision", "minutes"))}
    rows, jobs = [], {}
    for slot in slots:
        route = bk.booking_native_route(slot.customer_id)
        available = bool(slot.customer_id and slot.slot_id not in blocked and (route or not slot.customer_id.startswith(("vk:", "max:", "cp:", "private:"))))
        offsets = []
        rows.append({"slot_id": slot.slot_id, "revision": slot.revision, "channel": route[0] if route else "telegram" if available else None,
                     "route_available": available, "offsets": offsets})
        for minutes, _ in bk.REMINDER_OFFSETS_MIN:
            due = slot.starts_at_ms - minutes * 60_000
            status = "route_unavailable" if not available else "future" if due > now_ms else "local_recorded" if (
                slot.slot_id, slot.customer_id, slot.revision, minutes) in recorded else "unconfirmed"
            row = {"minutes": minutes, "due_at_ms": due, "status": status}
            offsets.append(row)
            if available and route and due <= now_ms:
                provider, job_id, _ = bk.native_reminder_job(slot, minutes, tenant_id, business_id)
                jobs.setdefault(provider, {})[job_id] = row
    for provider, pending in jobs.items():
        try:
            history = read_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider, queue_job_ids=tuple(pending))
            if not isinstance(history, dict):
                raise ValueError("reminder_history_invalid")
        except (RuntimeError, OSError, TypeError, ValueError, AttributeError):
            for row in pending.values():
                if row["status"] == "unconfirmed":
                    row["status"] = "history_unavailable"
            continue
        for job_id, row in pending.items():
            receipt = history.get(job_id)
            parsed = receipt.get("parsed_response") if isinstance(receipt, dict) else None
            if (isinstance(parsed, dict) and isinstance(parsed.get("resource_id"), str)
                    and bk.accepted_reminder_receipt(receipt, tenant_id=tenant_id, business_id=business_id, provider=provider, job_id=job_id)):
                row["status"] = "provider_accepted"
                try:
                    if provider_approval_completion_truth(provider_key=provider, result=receipt)[0]:
                        row["status"] = "delivery_verified"
                except (TypeError, ValueError):
                    pass
    return rows


def _local_time(text,tz):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo
    local=datetime.strptime(text,"%Y-%m-%d %H:%M")
    zone=ZoneInfo(tz)
    first,second=(local.replace(tzinfo=zone,fold=n) for n in (0,1))
    if local.strftime("%Y-%m-%d %H:%M")!=text or first.utcoffset()!=second.utcoffset() or first.astimezone(UTC).astimezone(zone).replace(tzinfo=None)!=local:
        raise ValueError("booking_local_time_ambiguous")
    return text


def owner_web_booking_change(store,body,now_ms):
    from application.business_flows import catalog
    from application.business_flows.projection import flow_rows
    from application.organization.registry import business_timezone
    from contracts.action_budget import owner_booking_coordinates, owner_request_timezone_matches

    tenant,business,op=body["tenant_id"],body["business_id"],body["op"]
    req=owner_booking_coordinates("bookings@v1",body)
    tz=business_timezone(store,tenant_id=tenant,business_id=business)
    if not owner_request_timezone_matches(req,tz): raise ValueError("booking_timezone_changed")
    def facts(kind): return [p for _,p in flow_rows(store,tenant_id=tenant,business_id=business,event_type=kind,strict=True)]
    rows=facts("bookings@v1");slots=bk.replay(rows)
    offers={o.offering_id:o for o in catalog.booking_offerings(catalog.replay(facts("business_admin@v1")))}
    if op=="add_slot":
        offer=offers.get(req["offering_id"])
        if offer is None or offer.title!=req["offering_title"]: raise ValueError("booking_offering_changed")
        change=bk.parse_slot(f'{_local_time(req["local_start"],tz)} {req["duration_min"]} {offer.title}',now_ms=now_ms,tz=tz)
        if change["slot_id"] in slots: raise ValueError("booking_slot_exists")
        return {**change,"offering_id":offer.offering_id,"owner_request":req}
    slot=slots.get(req["slot"]["id"])
    if not slot or slot.status!="open" or slot.starts_at_ms<=now_ms or not req["slot"]["web_editable"] or booking_slot_view(slot,rows)!=req["slot"]:
        raise ValueError("booking_slot_changed")
    if op!="close_slot" and req["slot"]["offering_id"] and req["slot"]["offering_id"] not in offers:
        raise ValueError("booking_offering_changed")
    change=(cancel_slot(slots,slot.slot_id) if op=="close_slot" else bk.edit(slot,str(req["duration_min"]),slots=slots) if op=="edit_slot" else bk.reschedule(slot,_local_time(req["local_start"],tz),now_ms=now_ms,tz=tz,slots=slots))
    return {**change,"owner_open_guard":req["slot"],"owner_request":req}


def owner_booking_receipt(store,tenant,business,actor,body,decision,correlation):
    from application.business_flows.projection import exact_owner_transition
    from contracts.action_budget import owner_booking_coordinates
    current,facts,receipt=exact_owner_transition(store,tenant,business,actor,owner_booking_coordinates("bookings@v1",body),decision,correlation,event_type="bookings@v1",source="owner.booking_web",key="slot_id",replay=bk.replay)
    return {"slot":booking_slot_view(current,facts),"receipt_id":receipt}


def verify_owner_booking(store,tenant,business,actor,body,details,*,decision=None,correlation=None):
    from application.business_flows.projection import current_owner_transition_receipt
    return current_owner_transition_receipt(store,tenant,business,actor,body,details,event_type="bookings@v1",result_key="booking_result",read_receipt=owner_booking_receipt,decision=decision,correlation=correlation)



__all__ = [
    "CANON_OWNER_BOOKING_JOURNEY", "cancel_slot", "connect_storefront_customer", "is_storefront_staff",
    "owner_slot", "replace_slot",
]
