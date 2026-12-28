from datetime import UTC, datetime
from functools import partial

import pytest

from application.business_flows import sales as sl
from application.business_flows import sales_followups as sf
from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline

NOON = int(datetime(2027, 3, 1, 9, 0, tzinfo=UTC).timestamp() * 1000)  # 12:00 MSK
H = 3_600_000


def _lead(**kw):
    return sl.Lead("l1", "Анна", "telegram", sl.Stage.ENGAGED, customer_id="c1", **kw)


def test_night_shift_and_status() -> None:
    late = int(datetime(2027, 3, 1, 20, 0, tzinfo=UTC).timestamp() * 1000)  # 23:00 MSK
    assert sf.shift_out_of_night(late, "Europe/Moscow") == int(
        datetime(2027, 3, 2, 5, 0, tzinfo=UTC).timestamp() * 1000
    )
    assert sf.shift_out_of_night(NOON, "Europe/Moscow") == NOON
    assert "больше не писать" in sf.status(_lead(followup_suppressed=True))
    assert "недоступно" in sf.status(sl.Lead("l2", "Б", "manual", sl.Stage.ENGAGED))


def test_plan_cancel_optout_and_inbound_stop(flow) -> None:
    sales = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON))
    sales(op="inbound", arg="Привет", reply="ok", user_id="cust1")
    assert "недоступно" not in sales(op="followup", arg="1")[1]
    assert "1, 24 или 72" in sales(op="followup_plan", arg="1 | 5 | Текст")[1]
    sales(op="followup_plan", arg="1 | 1 | Напоминаю о записи")
    assert "уже запланировано" in sales(op="followup_plan", arg="1 | 1 | ещё")[1]
    st = sl.replay([e["payload"] for e in flow.store.events])
    (lead,) = st.leads.values()
    assert lead.followup_due_ms == NOON + H
    later = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON + 2 * H))
    before = len(flow.effects.sent)
    later(op="followup_dispatch")
    assert all(row["user_id"] != "cust1" for row in flow.effects.sent[before:])
    assert next(iter(sl.replay([e["payload"] for e in flow.store.events]).leads.values())).followup_id
    sales(op="followup_cancel", arg="1")
    sales(op="followup_plan", arg="1 | 24 | Ещё раз")
    st = sl.replay([e["payload"] for e in flow.store.events])
    assert next(iter(st.leads.values())).followup_id
    assert "подтвердите" in sales(op="optout", arg="1")[1]
    sales(op="optout", arg="1 | подтвердить")
    st = sl.replay([e["payload"] for e in flow.store.events])
    lead = next(iter(st.leads.values()))
    assert lead.followup_suppressed and not lead.followup_id
    with pytest.raises(ValueError):
        sf.plan(st, "1 | 1 | x", now_ms=NOON, tz="Europe/Moscow")


def test_customer_reply_cancels_pending_followup() -> None:
    planned = {"step": "followup_planned", "lead_id": "l1", "followup_id": "f", "due_ms": 1, "text": "x"}
    added = {
        "step": "lead_inbound",
        "lead_id": "l1",
        "name": "А",
        "source": "telegram",
        "customer_id": "c",
        "dedupe_key": "k1",
    }
    reply = {**added, "dedupe_key": "k2"}
    assert not sl.replay([added, planned, reply]).leads["l1"].followup_id


def test_followup_advisory_blocks_closed_and_preserves_business_hours():
    from dataclasses import replace

    lead = _lead(followup_id="f", followup_due_ms=NOON)
    assert sf.allowed(lead)
    for blocked in (replace(lead, stage=sl.Stage.WON), replace(lead, stage=sl.Stage.LOST),
                    replace(lead, followup_suppressed=True), replace(lead, customer_id="")):
        assert not sf.allowed(blocked)
        assert not sf.due(sl.State(leads={"l1": blocked}), now_ms=NOON)
    for hour in (8, 21):
        ms = int(datetime(2027, 3, 1, hour, tzinfo=UTC).timestamp() * 1000)
        assert sf.shift_out_of_night(ms, "UTC") == ms


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_optout_suppresses_other_leads_on_the_same_proven_delivery_route(channel):
    from application.business_flows.sales_inbound import record_message

    def inbound(opportunity, *, business="b1", subject="42", account="91", chat="42"):
        native = {} if channel == "telegram" else {"provider_account_id": account, "conversation_ref": chat}
        return {**record_message([], channel=channel, subject=subject, name="А",
                                 source_ref="account-91", event_id=opportunity, text="Запись",
                                 ai_allowed=False, opportunity_key=opportunity, **native),
                "business_id": business}

    old, waiting, later = [inbound(label) for label in ("old", "waiting", "later")]
    other_business = inbound("another-business", business="b2")
    other_customer = inbound("another-person", subject="43", chat="43")
    other_account = inbound("another-account", account="92") if channel != "telegram" else None
    optout = {"step": "followup_optout", "lead_id": old["lead_id"], "business_id": "b1"}

    plan = {"step": "followup_planned", "lead_id": waiting["lead_id"],
            "followup_id": "scheduled", "due_ms": NOON, "text": "Подтвердите запись"}
    state = sl.replay([old, waiting, plan, optout, later, other_business, other_customer,
                       *([other_account] if other_account else [])])
    for fact in (old, waiting, later):
        lead = state.leads[fact["lead_id"]]
        assert lead.followup_suppressed and not lead.followup_id
    for fact in (other_business, other_customer, other_account):
        if fact:
            assert sf.allowed(state.leads[fact["lead_id"]])
    assert not sf.due(state, now_ms=NOON)

    started = {"step": "followup_started", "lead_id": waiting["lead_id"],
               "followup_id": "scheduled", "delivery_key": "existing", "recipient": "42"}
    uncertain = sl.replay([old, waiting, plan, started, optout]).leads[waiting["lead_id"]]
    assert uncertain.followup_suppressed and not uncertain.followup_id
    assert uncertain.followup_pending_id == "scheduled"
    assert uncertain.followup_pending_key == "existing"


@pytest.mark.parametrize("saved", [True, False])
def test_optout_durability_does_not_depend_on_confirmation_delivery(saved):
    from types import SimpleNamespace

    from application.business_flows.followup_execution import dispatch_sales_followups
    from runtime.platform.event_store.memory_event_store import MemoryEventStore

    original = {"step": "lead_inbound", "lead_id": "lead_old", "business_id": "b1", "name": "А",
                "source": "vk", "customer_id": "42", "provider_account_id": "91", "conversation_ref": "42"}
    sibling = {**original, "lead_id": "lead_other"}
    recorded = []
    feedback = []
    events = MemoryEventStore({"tenant_id":"t1","event_type":"sales_pipeline@v1","user_id":"operator","payload":p} for p in (original,sibling))

    def store(**operation):
        if saved:
            recorded.append(operation["payload"])
            events.append_event({"tenant_id":"t1","event_type":"sales_pipeline@v1","user_id":"operator","payload":operation["payload"]})
        return {"ok": saved}

    def unavailable_confirmation(text, change=None):
        feedback.append((text, change))
        return {"ok": False}

    dispatch_sales_followups(
        unavailable_confirmation, sl.replay([original, sibling]), "optout", "lead_old | подтвердить", NOON,
        body={"business_id": "b1", "user_id": "operator"}, effects=SimpleNamespace(track_event=store),
        env=SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c")),
        tenant_id="t1", event_store=events, lead_idempotency_path=None,
    )
    assert bool(recorded) is saved
    assert feedback[0][1] is None
    assert ("больше не пишем" in feedback[0][0]) is saved
    state = sl.replay([original, sibling, *recorded])
    assert state.leads["lead_other"].followup_suppressed is saved


def _native_inbound(lid, *, key=None, channel="vk", business="b1", customer="42", account="91", chat="42"):
    return {"step": "lead_inbound", "lead_id": lid, "name": "Клиент", "business_id": business,
            "source": channel, "customer_id": customer, "provider_account_id": account,
            "conversation_ref": chat, "dedupe_key": key or lid}


def _plan_fact(lid, fid):
    return {"step": "followup_planned", "lead_id": lid, "followup_id": fid, "due_ms": NOON, "text": "Запись"}


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_new_native_reply_cancels_alias_plans_but_retains_uncertain_provider_receipt(channel):
    entry = _native_inbound("a", channel=channel)
    alias = _native_inbound("b", channel=channel)
    other_account = _native_inbound("different-bot", channel=channel, account="92")
    other_business = _native_inbound("different-business", channel=channel, business="b2")
    plan = _plan_fact("a", "f-a")
    started = {"step": "followup_started", "lead_id": "a", "followup_id": "f-a",
               "recipient": "42", "delivery_key": "a" * 64}
    old = [entry, alias, other_account, other_business, plan,
           _plan_fact("different-bot", "f-bot"), _plan_fact("different-business", "f-business"), started]
    reply = {**alias, "dedupe_key": "new-verified-event"}
    after = sl.replay([*old, reply])
    assert not after.leads["a"].followup_id
    assert after.leads["a"].followup_pending_id == "f-a"
    assert after.leads["a"].followup_pending_key == "a" * 64
    assert after.leads["different-bot"].followup_id == "f-bot"
    assert after.leads["different-business"].followup_id == "f-business"
    assert {lead.lead_id for lead in sf.due(after, now_ms=NOON)} == {"different-bot", "different-business"}
    with pytest.raises(ValueError):
        sf.plan_for_lead(after.leads["b"], "Не дублировать", now_ms=NOON, tz="UTC", hours=1)


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_duplicate_alias_planning_is_blocked_and_never_automatically_released(channel):
    first = _native_inbound("a", channel=channel)
    alias = _native_inbound("b", channel=channel)
    plan_a, plan_b = _plan_fact("a", "f-a"), _plan_fact("b", "f-b")
    state = sl.replay([first, alias, plan_a])
    with pytest.raises(ValueError):
        sf.plan_for_lead(state.leads["b"], "another", now_ms=NOON, tz="UTC", hours=1)
    racing = sl.replay([first, alias, plan_a, plan_b])
    assert [lead.lead_id for lead in sf.due(racing, now_ms=NOON)] == ["a"]
    cancelled = {"step": "followup_cancelled", "lead_id": "a", "followup_id": "f-a"}
    after = sl.replay([first, alias, plan_a, plan_b, cancelled])
    assert not sf.due(after, now_ms=NOON)
    assert "другом обращении" in sf.status(after.leads["b"])
    # A new owner decision can re-plan only after explicit cancellation of the conflict.
    discard = {"step": "followup_cancelled", "lead_id": "b", "followup_id": "f-b"}
    after_discard = sl.replay([first, alias, plan_a, plan_b, cancelled, discard])
    assert sf.plan_for_lead(after_discard.leads["b"], "новое решение", now_ms=NOON, tz="UTC", hours=1)
    # Historical in-flight receipt must not disappear, even if its plan conflicts.
    started = {"step": "followup_started", "lead_id": "b", "followup_id": "f-b",
               "recipient": "42", "delivery_key": "b" * 64}
    historical = sl.replay([first, alias, plan_a, plan_b, started])
    assert historical.leads["b"].followup_pending_key == "b" * 64
    assert not sf.due(historical, now_ms=NOON)


def test_same_native_inbound_replay_does_not_cancel_later_plan_via_alias():
    first = _native_inbound("a", key="same-provider-event")
    alias = _native_inbound("b", key="same-provider-event")
    state = sl.replay([first, _plan_fact("a", "f-a"), alias])
    assert state.leads["a"].followup_id == "f-a"
    assert "b" not in state.leads

@pytest.mark.parametrize("operation", ["followup_plan", "followup_cancel"])
def test_owner_feedback_cannot_be_authority_for_followup_plan_or_cancellation(flow, monkeypatch, operation):
    sales = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON))
    sales(op="inbound", arg="Привет", reply="ok", user_id="cust1")
    if operation == "followup_cancel":
        sales(op="followup_plan", arg="1 | 1 | Напоминание")
    arg = "1 | 1 | Напоминание" if operation == "followup_plan" else "1"
    send = flow.effects.send_message
    def unavailable_confirmation(**kw):
        assert not kw.get("track_event_type")
        send(**kw)
        return {"ok": False}
    monkeypatch.setattr(flow.effects, "send_message", unavailable_confirmation)
    sales(op=operation, arg=arg)
    lead, = sl.replay([e["payload"] for e in flow.store.events]).leads.values()
    assert bool(lead.followup_id) == (operation == "followup_plan")
    assert len([e for e in flow.store.events if e["payload"].get("step") ==
                ("followup_planned" if operation == "followup_plan" else "followup_cancelled")]) == 1


def test_owner_must_not_see_success_if_plan_was_not_persisted(flow, monkeypatch):
    sales = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON))
    sales(op="inbound", arg="Привет", reply="ok", user_id="cust1")
    monkeypatch.setattr(flow.effects, "track_event", lambda **_: {"ok": True})
    _, text = sales(op="followup_plan", arg="1 | 1 | Напоминание")
    assert "не подтверждено" in text
    assert not next(iter(sl.replay([e["payload"] for e in flow.store.events]).leads.values())).followup_id
