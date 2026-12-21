from __future__ import annotations

from collections.abc import Callable

from runtime.messaging.outbound_message import OutboundMessage
from runtime.messaging_policy.policy_plan import PolicyPlan
from runtime.messaging_policy_events.execute_with_events import execute_policy_plan_with_events


def execute_policy_plan(
    *,
    plan: PolicyPlan,
    base_message: OutboundMessage,
    send_once: Callable[[OutboundMessage], tuple[bool, dict]],
) -> tuple[bool, dict]:
    return execute_policy_plan_with_events(
        plan=plan, base_message=base_message, send_once=send_once,
        attempt_guard=base_message.transport_guard,
    )
