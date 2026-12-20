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

    original = {"step": "lead_inbound", "lead_id": "lead_old", "business_id": "b1", "name": "А",
                "source": "vk", "customer_id": "42", "provider_account_id": "91", "conversation_ref": "42"}
    sibling = {**original, "lead_id": "lead_other"}
    recorded = []
    feedback = []

    def store(**operation):
        if saved:
            recorded.append(operation["payload"])
        return {"ok": saved}

    def unavailable_confirmation(text, change=None):
        feedback.append((text, change))
        return {"ok": False}

    dispatch_sales_followups(
        unavailable_confirmation, sl.replay([original, sibling]), "optout", "lead_old | подтвердить", NOON,
        body={"business_id": "b1", "user_id": "operator"}, effects=SimpleNamespace(track_event=store),
        env=SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c")),
        tenant_id="t1", event_store=None, lead_idempotency_path=None,
    )
    assert bool(recorded) is saved
    assert feedback[0][1] is None
    assert ("больше не пишем" in feedback[0][0]) is saved
    state = sl.replay([original, sibling, *recorded])
    assert state.leads["lead_other"].followup_suppressed is saved
