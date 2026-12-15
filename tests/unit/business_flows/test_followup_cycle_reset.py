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
