"""Sales pipeline fact owner: monotonic stages, lead work, returns and verified dialog follow-ups. No sends."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from advisory.funnel_intelligence.contracts import DerivedConversationStage as Stage
from application.business_flows.projection import stable_id

CANON_SALES_PIPELINE_FLOW = True
TARGETS = {
    "contact": Stage.ENGAGED,
    "need": Stage.NEED_KNOWN,
    "qualified": Stage.QUALIFIED,
    "offer": Stage.OFFER_PRESENTED,
    "checkout": Stage.CHECKOUT,
}
RANK = {stage: index for index, stage in enumerate((Stage.DISCOVERED, *TARGETS.values(), Stage.WON))}
LABELS = {
    Stage.DISCOVERED: "новый",
    Stage.ENGAGED: "на связи",
    Stage.NEED_KNOWN: "потребность ясна",
    Stage.QUALIFIED: "подходит",
    Stage.OFFER_PRESENTED: "предложение сделано",
    Stage.CHECKOUT: "оплачивает",
    Stage.WON: "купил",
    Stage.LOST: "отказ",
}
EVENTS = (*TARGETS, "paid", "declined", "disqualified", "handoff", "resume")


@dataclass(frozen=True)
class Lead:
    lead_id: str
    name: str
    source: str = ""
    stage: Stage = Stage.DISCOVERED
    next_action: str = ""
    due_ms: int = 0
    notes: tuple[str, ...] = ()
    imported_history: str = ""  # donor history, never a current operational instruction
    handoff_open: bool = False
    customer_id: str = ""
    followup_id: str = ""
    followup_due_ms: int = 0
    followup_text: str = ""
    crm_followup_lead_id: str = ""
    crm_followup_inbound: str = ""
    followup_suppressed: bool = False
    assignee: str = ""
    followup_attempts: int = 0  # failed provider deliveries of the current follow-up (P1-21)
    provider_account_id: str = ""
    conversation_ref: str = ""  # provider conversation, not the CRM customer identifier
    followup_pending_id: str = ""
    followup_pending_reason: str = ""
    followup_pending_key: str = ""
    followup_pending_recipient: str = ""
    followup_pending_route: tuple[str, str, str] = ("", "", "")
    followup_route_block: str = ""  # conflict is permanent for the plan; busy is derived on replay


@dataclass
class State:
    leads: dict[str, Lead] = field(default_factory=dict)
    closed_order: list[str] = field(default_factory=list)


def reduce(current: Stage, event: str) -> Stage:
    """Donor reducer semantics (sales_state_machine.reduce_sales_conversation)."""
    if current == Stage.WON or event in ("handoff", "resume"):
        return current
    if event == "paid":
        return Stage.WON
    if event in ("declined", "disqualified"):
        return Stage.LOST
    if current == Stage.LOST:
        raise ValueError("lead_closed: откройте заново /lead_reopen N")
    target = TARGETS.get(event)
    if target is None:
        raise ValueError("lead_event_unknown: " + ", ".join(EVENTS))
    if RANK[current] >= RANK[target]:
        return current
    if RANK[target] != RANK[current] + 1:
        raise ValueError(f"stage_skip_not_allowed: {LABELS[current]} → {LABELS[target]}")
    return target


def _followup_route(lead: Lead, business: str) -> tuple[str, str, str, str, str] | None:
    if not business or not lead.customer_id:
        return None  # Legacy leads without business attribution stay lead-scoped.
    if lead.source == "telegram":
        return business, lead.source, lead.customer_id, "", ""
    if lead.source in ("vk", "max") and lead.conversation_ref and lead.provider_account_id:
        return business, lead.source, lead.customer_id, lead.provider_account_id, lead.conversation_ref
    return None


def native_followup_route(business: str, channel: str, recipient: str, account: str, chat: str) -> tuple[str, str, str, str, str] | None:
    """Exact executor dialog identity; legacy IDs never join another lead's route."""
    if (channel not in {"telegram", "vk", "max"} or not business
            or (channel != "max" and chat != recipient)
            or not all(isinstance(value, str) and value.isascii() and value.isdecimal() and value.strip("0")
                       for value in (recipient, chat, account))):
        return None
    return business, channel, recipient, account, chat


def _occupies_followup_route(lead: Lead) -> bool:
    return bool(lead.followup_pending_id or (lead.followup_id and lead.followup_route_block != "conflict"
        and not lead.followup_suppressed and lead.stage not in (Stage.WON, Stage.LOST)))


def _stop_followup(lead: Lead, **changes: Any) -> Lead:
    return replace(lead, followup_id="", followup_due_ms=0, followup_text="", followup_attempts=0, followup_route_block="", **changes)


def replay(payloads: list[dict[str, Any]], *, observe_accepted: Callable[[int, Lead], None] | None = None) -> State:
    st = State()
    seen_inbound: set[tuple[str, ...]] = set()
    inbound_businesses: dict[str, str] = {}
    opted_out_routes: set[tuple[str, str, str, str, str]] = set()
    native_routes: dict[tuple[str, str, str, str, str], set[str]] = {}
    lead_routes: dict[str, tuple[str, str, str, str, str]] = {}

    def move_native_route(lid, route):
        if prior := lead_routes.pop(lid, None):
            native_routes[prior].discard(lid)
        if route:
            lead_routes[lid] = route
            native_routes.setdefault(route, set()).add(lid)

    def aliases(lid):
        return native_routes.get(lead_routes.get(lid), set()) - {lid}

    for index, p in enumerate(payloads):
        step, lid = p.get("step"), str(p.get("lead_id") or "")
        lead = st.leads.get(lid)
        if step == "lead_added":
            inbound_businesses.pop(lid, None)
            move_native_route(lid, None)
            st.leads[lid] = Lead(lid, p["name"], p.get("source", ""),
                                 customer_id=str(p.get("customer_id") or ""))
        elif step == "lead_inbound":  # sales_inbound.record_message
            # A replayed receipt is not a new reply and must not cancel a later plan.
            key, business = str(p.get("dedupe_key") or ""), str(p.get("business_id") or "").strip()
            source = str(p.get("source") or "")
            scoped_key = (business, lid, source, key)
            route = native_followup_route(business, source, str(p.get("customer_id") or ""),
                                          str(p.get("provider_account_id") or ""), str(p.get("conversation_ref") or ""))
            exact_key = (*route, key) if route else scoped_key
            if key and (scoped_key in seen_inbound or exact_key in seen_inbound):
                continue
            if key:
                seen_inbound.update((scoped_key, exact_key))
            inbound_businesses[lid] = business
            move_native_route(lid, route)
            lead = lead or Lead(lid, p["name"], source)
            source = source or lead.source
            # A reply cancels the queued plan, but never erases a delivery reservation.
            st.leads[lid] = _stop_followup(
                lead, stage=Stage.ENGAGED if lead.stage == Stage.DISCOVERED else lead.stage,
                notes=(*lead.notes, p["note"])[-20:] if p.get("note") and not p.get("ai_capture_context") else lead.notes, source=source,
                customer_id=str(p.get("customer_id") or (lead.customer_id if source == lead.source else "")),
                conversation_ref=str(p.get("conversation_ref") or ""),
                provider_account_id=str(p.get("provider_account_id") or ""), crm_followup_lead_id="", crm_followup_inbound="",
            )
            for sibling in aliases(lid):  # preserve any reserved receipt while cancelling the plan
                st.leads[sibling] = _stop_followup(st.leads[sibling])
        elif lead is None:
            continue
        elif step == "followup_started" and lead.followup_id == p.get("followup_id"):
            if lead.followup_pending_id:
                continue
            st.leads[lid] = replace(lead, followup_pending_id=lead.followup_id,
                                    followup_pending_reason="execution_reserved",
                                    followup_pending_key=str(p.get("delivery_key") or ""),
                                    followup_pending_recipient=str(p.get("recipient") or lead.customer_id),
                                    followup_pending_route=(lead.source, lead.provider_account_id, lead.conversation_ref))
        elif step == "followup_pending" and lead.followup_pending_id == p.get("followup_id"):
            key = str(p.get("delivery_key") or "")
            if lead.followup_pending_key and key and key != lead.followup_pending_key:
                continue
            st.leads[lid] = replace(lead, followup_pending_reason=str(p.get("reason") or "acceptance_unknown"),
                                    followup_pending_key=lead.followup_pending_key or key)
        elif step in ("followup_settled", "followup_declined") and lead.followup_pending_id == p.get("followup_id"):
            ref, key = p.get("delivery_ref"), p.get("delivery_key")
            accepted = step == "followup_settled" and ref and ref != key and (not lead.followup_pending_key or lead.followup_pending_key == key)
            declined = step == "followup_declined" and key and key == lead.followup_pending_key and p.get("approval_id") and p.get("reason") in {"rejected", "cancelled", "expired"}
            if accepted or declined:
                st.leads[lid] = _stop_followup(lead, followup_pending_id="", followup_pending_reason="",
                                              followup_pending_key="", followup_pending_recipient="", followup_pending_route=("", "", ""))
        elif step == "followup_planned":
            if lead.followup_pending_id or (lead.followup_id and p.get("crm_followup_lead_id")):
                continue
            conflict = any(_occupies_followup_route(st.leads[sibling]) for sibling in aliases(lid))
            st.leads[lid] = replace(
                lead, followup_id=p["followup_id"], followup_due_ms=int(p["due_ms"]), followup_text=p["text"], crm_followup_lead_id=str(p.get("crm_followup_lead_id") or ""),
                followup_attempts=0, crm_followup_inbound=str(p.get("crm_followup_inbound") or ""),
                followup_route_block="conflict" if conflict else "",
            )
        elif step in ("followup_cancelled", "followup_sent") and lead.followup_id == p.get("followup_id"):
            st.leads[lid] = _stop_followup(lead)
        elif step == "followup_failed" and lead.followup_id == p.get("followup_id"):
            # Not delivered: stays queued for the next dispatch; the last allowed attempt drops it.
            st.leads[lid] = _stop_followup(lead) if p.get("final") else replace(lead, followup_attempts=lead.followup_attempts + 1)
        elif step == "followup_optout":
            business = inbound_businesses.get(lid, "")
            if str(p.get("business_id") or "").strip() == business and (route := _followup_route(lead, business)):
                opted_out_routes.add(route)
            st.leads[lid] = _stop_followup(lead, followup_suppressed=True)
        elif step == "lead_event":
            if p["stage"] in (Stage.WON.value, Stage.LOST.value):
                st.closed_order = [x for x in st.closed_order if x != lid] + [lid]
            st.leads[lid] = replace(
                lead,
                stage=Stage(p["stage"]),
                handoff_open=(p["event"] == "handoff") or (lead.handoff_open and p["event"] != "resume"),
            )
        elif step == "lead_reopened":
            st.leads[lid] = replace(lead, stage=Stage.ENGAGED)
        elif step == "lead_next":
            st.leads[lid] = replace(lead, next_action=p["text"], due_ms=int(p["due_ms"]))
        elif step == "lead_assigned":
            st.leads[lid] = replace(lead, assignee=str(p.get("assignee") or ""))
        elif step == "lead_next_cleared":
            st.leads[lid] = replace(lead, next_action="", due_ms=0)
        elif step == "lead_imported_context":
            if p.get("business_id") and p.get("import_source_business_id") and str(p.get("import_ref") or "").startswith("lead:"):
                st.leads[lid] = replace(lead, imported_history=str(p.get("text") or "")[:300])
        elif step == "lead_note" and not p.get("ai_review_token"):
            st.leads[lid] = replace(lead, notes=(*lead.notes, p["text"])[-20:])
        # Existing reducer remains the only judge of accepted state changes.
        # The timeline read-model can observe their exact contemporaneous identity.
        if observe_accepted is not None and (accepted := st.leads.get(lid)) is not None and accepted is not lead:
            observe_accepted(index, accepted)
    for lid, lead in st.leads.items():
        if _followup_route(lead, inbound_businesses.get(lid, "")) in opted_out_routes:
            st.leads[lid] = _stop_followup(lead, followup_suppressed=True)
    for members in native_routes.values():
        occupied = {lid for lid in members if _occupies_followup_route(st.leads[lid])}
        for lid in members:
            if occupied - {lid} and not st.leads[lid].followup_route_block:
                st.leads[lid] = replace(st.leads[lid], followup_route_block="busy")
    return st


def ordered(st: State) -> list[Lead]:
    return sorted(st.leads.values(), key=lambda x: (x.stage in (Stage.WON, Stage.LOST), x.lead_id))


def pick(st: State, ref: str) -> Lead:
    ref = str(ref or "").strip()
    if ref.startswith("lead_") and ref in st.leads:  # buttons address a lead by its stable id
        return st.leads[ref]
    leads = ordered(st)
    if not ref.isdigit() or not 0 < int(ref) <= len(leads):
        raise ValueError("lead_number_unknown: /leads")
    return leads[int(ref) - 1]


def add_lead(arg: str) -> dict[str, Any]:
    name, _, source = (x.strip() for x in str(arg or "").partition("|"))
    if not name:
        raise ValueError("lead_format: /lead_add Имя | источник")
    return {
        "step": "lead_added",
        "lead_id": stable_id("lead", name.casefold(), source.casefold()),
        "name": name[:80],
        "source": source[:60],
    }


def apply_event(st: State, arg: str) -> dict[str, Any]:
    ref, _, event = str(arg or "").strip().partition(" ")
    lead, event = pick(st, ref), event.strip().casefold()
    if event not in EVENTS:
        raise ValueError("lead_event_unknown: " + ", ".join(EVENTS))
    return {"step": "lead_event", "lead_id": lead.lead_id, "event": event, "stage": reduce(lead.stage, event).value}


def reopen(st: State, ref: str) -> dict[str, Any]:
    lead = pick(st, ref.strip())
    if lead.stage != Stage.LOST:
        raise ValueError("lead_not_lost")
    return {"step": "lead_reopened", "lead_id": lead.lead_id}


def local_to_utc(local: datetime, zone: ZoneInfo) -> datetime:
    """Donor cockpit_sales_management._local_due_to_utc: reject non-existent/ambiguous DST wall times."""
    from datetime import UTC

    hits = []
    for fold in (0, 1):
        cand = local.replace(tzinfo=zone, fold=fold)
        back = cand.astimezone(UTC).astimezone(zone)
        if back.replace(tzinfo=None) == local and back.fold == fold:
            hits.append(cand)
    if len(hits) != 1:
        raise ValueError("next_time_ambiguous_by_tz_transition" if hits else "next_time_missing_by_tz_transition")
    return hits[0].astimezone(UTC)


def recent_closed(st: State, *, limit: int = 12) -> list[Lead]:
    return [st.leads[x] for x in reversed(st.closed_order) if st.leads[x].stage in (Stage.WON, Stage.LOST)][:limit]


def set_next(st: State, arg: str, *, now_ms: int, tz: str = "Europe/Moscow") -> dict[str, Any]:
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) != 3 or not parts[2]:
        raise ValueError("next_format: /lead_next N | 2027-01-20 10:00 | позвонить")
    lead = pick(st, parts[0])
    try:
        due = int(local_to_utc(datetime.strptime(parts[1], "%Y-%m-%d %H:%M"), ZoneInfo(tz)).timestamp() * 1000)
    except ValueError as exc:
        raise ValueError(str(exc) if "transition" in str(exc) else "next_datetime_invalid") from exc
    if due <= now_ms:
        raise ValueError("next_in_past")
    return {"step": "lead_next", "lead_id": lead.lead_id, "text": parts[2][:200], "due_ms": due}


def add_note(st: State, arg: str) -> dict[str, Any]:
    ref, _, text = (x.strip() for x in str(arg or "").partition("|"))
    if not text:
        raise ValueError("note_format: /lead_note N | текст")
    return {"step": "lead_note", "lead_id": pick(st, ref).lead_id, "text": text[:300]}


def _open(lead: Lead) -> None:
    if lead.stage in (Stage.WON, Stage.LOST):
        raise ValueError("lead_closed: откройте заново /lead_reopen N")


def assign(st: State, arg: str, *, members: set[str]) -> dict[str, Any] | None:
    """Donor assign/unassign_sales_lead: ``N user_id`` (a team member) or ``N -``; None when unchanged."""
    ref, _, who = (x.strip() for x in str(arg or "").partition(" "))
    lead = pick(st, ref)
    _open(lead)
    who = "" if who == "-" else who
    if who and who not in members:
        raise ValueError("assignee_not_member: /lead_assign N user_id|- (участник из /team)")
    return None if lead.assignee == who else {"step": "lead_assigned", "lead_id": lead.lead_id, "assignee": who}


def claim_handoff(st: State, ref: str, *, user_id: str) -> dict[str, Any] | None:
    lead = pick(st, str(ref or "").strip())
    _open(lead)
    if not lead.handoff_open:
        raise ValueError("handoff_not_open")
    if lead.assignee and lead.assignee != user_id:
        raise ValueError("handoff_already_claimed")
    return None if lead.assignee == user_id else {"step": "lead_assigned", "lead_id": lead.lead_id, "assignee": user_id}


def clear_next(st: State, ref: str) -> dict[str, Any] | None:
    lead = pick(st, str(ref or "").strip())
    return {"step": "lead_next_cleared", "lead_id": lead.lead_id} if lead.next_action else None


def handoff_work(st: State) -> list[Lead]:
    return [x for x in ordered(st) if x.handoff_open and x.stage not in (Stage.WON, Stage.LOST)]


def funnel(st: State) -> dict[str, int]:
    out = {LABELS[s]: 0 for s in LABELS}
    for lead in st.leads.values():
        out[LABELS[lead.stage]] += 1
    return out


def due_actions(st: State, *, now_ms: int) -> list[Lead]:
    return [x for x in ordered(st) if x.next_action and x.due_ms <= now_ms and x.stage not in (Stage.WON, Stage.LOST)]


def render(st: State, *, now_ms: int) -> str:
    rows, due_ids = [], {lead.lead_id for lead in due_actions(st, now_ms=now_ms)}
    for i, x in enumerate(ordered(st), 1):
        flag = " 🙋 нужен человек" if x.handoff_open else ""
        flag += f" · ведёт {x.assignee}" if x.assignee else ""
        due = " ⏰" if x.lead_id in due_ids else ""
        nxt = f" · дальше: {x.next_action}{due}" if x.next_action else ""
        rows.append(f"{i}. {x.name} — {LABELS[x.stage]}{flag}{nxt}")
    body = "\n".join(rows) or "Лидов нет. Добавить: /lead_add Имя | источник"
    counts = ", ".join(f"{k}: {v}" for k, v in funnel(st).items() if v)
    return "🎯 Продажи\n\n" + body + (f"\n\nВоронка: {counts}" if counts else "")


__all__ = [
    "CANON_SALES_PIPELINE_FLOW", "Lead", "State", "add_lead", "add_note", "apply_event", "assign",
    "claim_handoff", "clear_next", "handoff_work", "local_to_utc", "recent_closed", "due_actions", "funnel",
    "ordered", "pick", "reduce", "render", "reopen", "replay", "set_next", "native_followup_route",
]
