from application.business_flows import sales as sl


def test_new_followup_cycle_does_not_inherit_failed_attempts():
    inbound = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A",
               "source": "telegram", "customer_id": "customer_1"}
    plan = {"step": "followup_planned", "lead_id": "lead_1", "followup_id": "first",
            "due_ms": 1, "text": "hello"}
    failure = {"step": "followup_failed", "lead_id": "lead_1",
               "followup_id": "first", "final": False}
    facts = [inbound, plan, failure, failure]
    assert sl.replay(facts).leads["lead_1"].followup_attempts == 2
    assert sl.replay([*facts, inbound]).leads["lead_1"].followup_attempts == 0
    next_plan = {**plan, "followup_id": "second"}
    assert sl.replay([*facts, next_plan]).leads["lead_1"].followup_attempts == 0


def test_provider_retry_preserves_plan_but_new_reply_cancels_it():
    first = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A", "source": "telegram",
             "customer_id": "123", "business_id": "school", "conversation_ref": "123",
             "provider_account_id": "42", "dedupe_key": "message-1", "note": "first"}
    reply = {**first, "dedupe_key": "message-2", "note": "second"}
    plan = {"step": "followup_planned", "lead_id": "lead_1", "followup_id": "next",
            "due_ms": 1, "text": "hello"}
    facts = [first, plan, first]
    lead = sl.replay(facts).leads["lead_1"]
    assert (lead.followup_id, lead.notes, lead.provider_account_id) == ("next", ("first",), "42")
    lead = sl.replay([*facts, reply]).leads["lead_1"]
    assert (lead.followup_id, lead.notes) == ("", ("first", "second"))


def test_replayed_inbound_keys_are_scoped_by_business():
    first = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A", "source": "telegram",
             "customer_id": "123", "business_id": "school", "dedupe_key": "message-1", "note": "first"}
    other = {**first, "business_id": "studio", "note": "other"}
    assert sl.replay([first, other, first]).leads["lead_1"].notes == ("first", "other")
