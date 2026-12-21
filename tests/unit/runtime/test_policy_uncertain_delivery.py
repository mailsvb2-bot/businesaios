import pytest
from runtime.messaging.outbound_message import OutboundMessage
from runtime.messaging_policy.policy_plan import PolicyPlan
from runtime.messaging_policy_events.execute_with_events import execute_policy_plan_with_events


@pytest.mark.parametrize("meta", [
    {"mode": "acceptance_unknown"}, {"delivery_state": "unknown"},
    {"reason": "provider_receipt_missing"}, {"status_code": 408},
    {"status_code": 503}, {"accepted": True},
    {"reason": "provider_transport_error"},
])
def test_uncertain_attempt_does_not_send_on_another_channel(meta):
    msg = OutboundMessage("d", "c", "t", "u", "telegram", "hello")
    plan = PolicyPlan(ordered_channels=("telegram", "vk"), reason_codes=("test",), terminal_reason="")
    attempts = []
    def send(message):
        attempts.append(message.channel)
        return False, meta
    ok, result = execute_policy_plan_with_events(plan=plan, base_message=msg, send_once=send)
    assert not ok
    assert attempts == ["telegram"]
    assert result["policy"]["terminal_reason"] == "acceptance_unknown"
