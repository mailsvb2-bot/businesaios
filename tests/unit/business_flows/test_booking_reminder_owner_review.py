"""Read-only booking reminder evidence, not a second scheduler or delivery owner."""
from __future__ import annotations

import pytest

from application.business_flows import bookings as bk
from application.business_flows import event_notifications as booking_delivery
from application.business_flows.event_notifications import booking_reminder_review
from tests.unit.p5.test_p5_5_business_role_bindings import _store

NOW = 1_800_000_000_000
TENANT, BUSINESS = "t", "b1"


def snapshot(channel="vk"):
    customer = bk.booking_customer_key("778", channel, "901") if channel != "telegram" else "778"
    facts = [{"step":"slot_opened", "slot_id":"slot-a", "title":"Generic service", "duration_min":60,
              "starts_at_ms":NOW+2*3600000}]
    slots = bk.replay(facts)
    facts.append(bk.book(slots, slots["slot-a"], customer_id=customer, now_ms=NOW-3*86400000))
    return facts, bk.replay(facts)["slot-a"]


def read_review(facts, slot, reader):
    return booking_reminder_review(_store(BUSINESS, "foreign"), TENANT, BUSINESS, [slot], facts,
                                   now_ms=NOW, read_history=reader)[0]


def receipt(slot, **updates):
    provider, job_id, _ = booking_delivery.native_reminder_job(slot, 180, TENANT, BUSINESS)
    return {job_id: {"queue_job_id":job_id, "tenant_id":TENANT, "business_id":BUSINESS, "provider_key":provider,
                    "operation":"message_send", "mode":"live", "status":"live_executed", "accepted":True,
                    "parsed_response":{"resource_id":"synthetic-provider-ack"}, **updates}}


@pytest.mark.parametrize("channel", ["vk", "max"])
def test_primary_reminder_scope_and_acceptance_distinct_from_verified_delivery(channel):
    facts, slot = snapshot(channel)
    facts += [{"step":"reminder_sent", "slot_id":slot.slot_id, "customer_id":slot.customer_id,
               "revision":slot.revision, "minutes":1440}]
    calls = []
    def read(**scope):
        calls.append(scope)
        assert scope["tenant_id"] == TENANT and scope["business_id"] == BUSINESS
        assert scope["provider_key"] == channel + "_messaging"
        assert set(scope["queue_job_ids"]) == {booking_delivery.native_reminder_job(slot, m, TENANT, BUSINESS)[1] for m in (1440, 180)}
        return receipt(slot)
    row = read_review(facts, slot, read)
    assert len(calls) == 1
    assert row == {"slot_id":slot.slot_id, "revision":slot.revision, "channel":channel, "route_available":True,
                   "offsets":[{"minutes":1440,"due_at_ms":slot.starts_at_ms-1440*60000,"status":"local_recorded"},
                              {"minutes":180,"due_at_ms":slot.starts_at_ms-180*60000,"status":"provider_accepted"},
                              {"minutes":15,"due_at_ms":slot.starts_at_ms-15*60000,"status":"future"}]}
    assert slot.customer_id not in str(row) and "synthetic-provider-ack" not in str(row)
    delivered = read_review(facts, slot, lambda **_:receipt(slot,parsed_response={"resource_id":"ack","delivery_state":"delivered"}))
    assert delivered["offsets"][1]["status"] == "delivery_verified"


@pytest.mark.parametrize("updates", [
    {"tenant_id":"foreign"},{"business_id":"foreign"},{"provider_key":"max_messaging"},{"queue_job_id":"foreign"},
    {"mode":"dry_run"},{"status":"queued"},{"accepted":False},{"accepted":1},
    {"parsed_response":{"resource_id":[]}}, {"parsed_response":{"resource_id":["wrong"]}},
    {"parsed_response":{"resource_id":""}}, {"parsed_response":None},
])
def test_wrong_or_malformed_history_cannot_become_delivery(updates):
    facts, slot = snapshot()
    row = read_review(facts, slot, lambda **_:receipt(slot, **updates))
    assert [r["status"] for r in row["offsets"]] == ["unconfirmed","unconfirmed","future"]


def test_local_receipt_must_match_current_customer_revision_and_due_offset():
    facts, slot = snapshot("telegram")
    source = {"step":"reminder_sent","slot_id":slot.slot_id,"customer_id":slot.customer_id,"revision":slot.revision,"minutes":180}
    facts += [{**source,"customer_id":"foreign"},{**source,"revision":slot.revision-1},{**source,"minutes":15}]
    def no_read(**_):
        pytest.fail("Telegram local fact is not native provider queue provenance")
    assert [r["status"] for r in read_review(facts, slot, no_read)["offsets"]] == ["unconfirmed","unconfirmed","future"]
    facts.append(source)
    assert read_review(facts, slot, no_read)["offsets"][1]["status"] == "local_recorded"


def test_history_unavailable_does_not_invent_failure_or_dispatch():
    facts, slot = snapshot()
    def unavailable(**_):
        raise RuntimeError("synthetic history unavailable")
    row = read_review(facts, slot, unavailable)
    assert [r["status"] for r in row["offsets"]] == ["history_unavailable","history_unavailable","future"]
