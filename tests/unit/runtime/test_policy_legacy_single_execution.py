from runtime.messaging.outbound_message import OutboundMessage
from runtime.messaging_policy.effects_integration import execute_policy_plan
from runtime.messaging_policy.policy_plan import PolicyPlan


def test_compatibility_entrypoint_stops_on_ambiguous_result():
    attempts = []
    def send(msg):
        attempts.append(msg.channel)
        return False, {"delivery_state": "unknown"}
    result, meta = execute_policy_plan(
        plan=PolicyPlan(ordered_channels=("telegram", "vk"), reason_codes=("test",), terminal_reason=""),
        base_message=OutboundMessage("d", "c", "t", "u", "telegram", "hello"), send_once=send,
    )
    assert not result and attempts == ["telegram"]
    assert meta["policy"]["terminal_reason"] == "acceptance_unknown"


def test_compatibility_entrypoint_respects_transport_guard():
    def forbidden(_msg):
        raise AssertionError("blocked transport was called")
    ok, _ = execute_policy_plan(
        plan=PolicyPlan(ordered_channels=("telegram",), reason_codes=("test",), terminal_reason=""),
        base_message=OutboundMessage("d", "c", "t", "u", "telegram", "hello", transport_guard=lambda _: "blocked"),
        send_once=forbidden,
    )
    assert not ok
