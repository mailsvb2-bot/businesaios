import pytest
from application.business_flows import sales as sl, sales_followups as sf


def test_pending_followup_blocks_new_plan_after_customer_reply():
    inbound = {"step": "lead_inbound", "lead_id": "lead_1", "name": "A",
               "source": "telegram", "customer_id": "123", "conversation_ref": "123"}
    planned = {"step": "followup_planned", "lead_id": "lead_1", "followup_id": "f1",
               "due_ms": 1, "text": "hello"}
    started = {"step": "followup_started", "lead_id": "lead_1", "followup_id": "f1",
               "delivery_key": "a" * 64, "recipient": "123"}
    state = sl.replay([inbound, planned, started, inbound])
    lead = state.leads["lead_1"]
    assert lead.followup_pending_id == "f1"
    assert lead.followup_id == ""
    assert "сверки" in sf.status(lead)
    assert sf.due(state, now_ms=10) == []
    with pytest.raises(ValueError, match="сверки"):
        sf.plan(state, "1 | 24 | next", now_ms=10, tz="UTC")
