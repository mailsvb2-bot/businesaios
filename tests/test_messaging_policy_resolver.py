from types import SimpleNamespace

import pytest

from runtime.messaging.channel_preference import ChannelPreference
from runtime.messaging.outbound_message import OutboundMessage
from runtime.messaging_policy.delivery_snapshot import DeliverySnapshot
from runtime.messaging_policy.discipline import MessagingPolicyDisciplineViolation, ensure_policy_input_disciplined
from runtime.messaging_policy.policy_plan import PolicyPlan
from runtime.messaging_policy.policy_request import PolicyRequest
from runtime.messaging_policy.resolver import MessagingPolicyResolver
from runtime.messaging_policy.unanswered_snapshot import UnansweredSnapshot


def test_resolver_uses_primary_then_enabled():
    plan = MessagingPolicyResolver().resolve(
        PolicyRequest(preference=ChannelPreference(primary="whatsapp", enabled=("telegram", "whatsapp", "email"), verified=("whatsapp", "email")), preferred_channel=None, fallback_channels=(), verified_only=False, critical=False)
    )
    assert plan.ordered_channels == ("whatsapp", "telegram", "email")


def test_resolver_moves_current_channel_back_if_unanswered_threshold_reached():
    plan = MessagingPolicyResolver().resolve(
        PolicyRequest(preference=ChannelPreference(primary="telegram", enabled=("telegram", "whatsapp", "sms"), verified=("telegram", "whatsapp", "sms")), preferred_channel="telegram", fallback_channels=("whatsapp", "sms"), unanswered_threshold_s=3600, unanswered_snapshot=UnansweredSnapshot(current_channel="telegram", seconds_since_last_user_reply=7200))
    )
    assert plan.ordered_channels == ("whatsapp", "sms", "telegram")


def test_resolver_drops_failed_and_blocked():
    plan = MessagingPolicyResolver().resolve(
        PolicyRequest(preference=ChannelPreference(primary="telegram", enabled=("telegram", "whatsapp", "sms", "email"), verified=("telegram", "whatsapp", "sms", "email")), preferred_channel="telegram", fallback_channels=("whatsapp", "sms", "email"), delivery_snapshot=DeliverySnapshot(failed=("telegram", "whatsapp"), blocked=("sms",)))
    )
    assert plan.ordered_channels == ("email",)


def test_resolver_verified_only_filters_non_verified():
    plan = MessagingPolicyResolver().resolve(
        PolicyRequest(preference=ChannelPreference(primary="telegram", enabled=("telegram", "whatsapp", "email"), verified=("email",)), preferred_channel="telegram", fallback_channels=("whatsapp", "email"), verified_only=True)
    )
    assert plan.ordered_channels == ("email",)


def test_explicit_missing_contact_basis_blocks_outbound_before_channel_selection():
    preference = ChannelPreference(primary="whatsapp", enabled=("whatsapp", "email"))
    plan = MessagingPolicyResolver().resolve(PolicyRequest(preference=preference, contact_basis="none"))
    assert plan.ordered_channels == ()
    assert plan.terminal_reason == "outbound_forbidden"
    assert "outbound_forbidden" in plan.reason_codes


@pytest.mark.parametrize("contact_basis", [False, 0, ""])
def test_malformed_explicit_contact_basis_fails_closed(contact_basis: object) -> None:
    preference = ChannelPreference(primary="whatsapp", enabled=("whatsapp", "email"))
    with pytest.raises(ValueError, match="contact_basis"):
        PolicyRequest(preference=preference, contact_basis=contact_basis)


def test_approval_preference_snapshot_is_not_a_public_policy_input() -> None:
    with pytest.raises(MessagingPolicyDisciplineViolation, match="preference_snapshot"):
        ensure_policy_input_disciplined({"preference_snapshot": {"primary": "telegram", "enabled": ["telegram"]}})


def test_malformed_contact_basis_returns_deterministic_delivery_block(monkeypatch):
    from runtime._internal.effects_actions.telegram.messaging_parts import policy as delivery_policy

    preference = ChannelPreference(primary="whatsapp", enabled=("whatsapp", "email"))
    monkeypatch.setattr(delivery_policy, "load_channel_preference", lambda **_kwargs: preference)
    msg = SimpleNamespace(tenant_id="tenant-a", channel="whatsapp", critical=False, transport_guard=None)
    result = delivery_policy.execute_delivery_path(SimpleNamespace(settings_gateway=None), msg=msg, channel_policy={"contact_basis": False}, send_once=lambda _msg: (_ for _ in ()).throw(AssertionError("must not send")))
    assert result[0] is False
    assert result[1]["policy"]["terminal_reason"] == "discipline_violation"


def test_terminal_contact_block_skips_capability_routing(monkeypatch):
    from runtime._internal.effects_actions.telegram.messaging_parts import policy as delivery_policy

    preference = ChannelPreference(primary="whatsapp", enabled=("whatsapp", "email"))
    monkeypatch.setattr(delivery_policy, "load_channel_preference", lambda **_kwargs: preference)
    monkeypatch.setattr(delivery_policy, "_apply_capability_routing", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("terminal plans must not be rerouted")))
    monkeypatch.setattr(delivery_policy, "build_policy_event_recorder_from_runtime", lambda _runtime: None)
    monkeypatch.setattr(delivery_policy, "_with_health_feedback", lambda _runtime, *, send_once: send_once)
    monkeypatch.setattr(delivery_policy, "execute_policy_plan_with_events", lambda **kwargs: kwargs["plan"])
    msg = SimpleNamespace(tenant_id="tenant-a", channel="whatsapp", critical=False, transport_guard=None)
    plan = delivery_policy.execute_with_policy(SimpleNamespace(settings_gateway=None), msg=msg, channel_policy={"contact_basis": "none"}, send_once=lambda _msg: (True, {}))
    assert isinstance(plan, PolicyPlan)
    assert plan.ordered_channels == ()
    assert plan.terminal_reason == "outbound_forbidden"


def test_approval_guard_blocks_even_without_channel_policy_before_send():
    from runtime._internal.effects_actions.telegram.messaging_parts import policy as delivery_policy

    msg = OutboundMessage(decision_id="decision-1", correlation_id="correlation-1", tenant_id="tenant-a", user_id="user-1", channel="telegram", text="approved", transport_guard=lambda _msg: "preference_changed")
    ok, meta = delivery_policy.execute_delivery_path(SimpleNamespace(settings_gateway=None), msg=msg, channel_policy=None, send_once=lambda _msg: (_ for _ in ()).throw(AssertionError("stale approval must not send")))
    assert ok is False
    assert meta == {}


def test_policy_message_guard_is_rechecked_before_every_attempt(monkeypatch):
    from runtime._internal.effects_actions.telegram.messaging_parts import policy as delivery_policy

    preference = ChannelPreference(primary="telegram", enabled=("telegram", "email"), verified=("telegram", "email"))
    monkeypatch.setattr(delivery_policy, "load_channel_preference", lambda **_kwargs: preference)
    monkeypatch.setattr(delivery_policy, "_apply_capability_routing", lambda _runtime, *, ordered_channels, disciplined_policy: PolicyPlan(ordered_channels=ordered_channels, reason_codes=("capability_route_applied",)))
    monkeypatch.setattr(delivery_policy, "build_policy_event_recorder_from_runtime", lambda _runtime: None)
    monkeypatch.setattr(delivery_policy, "_with_health_feedback", lambda _runtime, *, send_once: send_once)
    guard_results = iter(("", "preference_changed"))
    attempted: list[str] = []
    msg = OutboundMessage(decision_id="decision-1", correlation_id="correlation-1", tenant_id="tenant-a", user_id="user-1", channel="telegram", text="approved", critical=False, transport_guard=lambda _msg: next(guard_results))

    def send_once(selected_msg):
        assert callable(selected_msg.transport_guard)
        attempted.append(selected_msg.channel)
        return False, {}

    ok, meta = delivery_policy.execute_with_policy(SimpleNamespace(settings_gateway=object()), msg=msg, channel_policy={"contact_basis": "existing_customer", "fallback_channels": ["email"]}, send_once=send_once)
    assert ok is False
    assert attempted == ["telegram"]
    assert meta["policy"]["terminal_reason"] == "all_attempts_failed"
    assert "scoped_recipient_fallback_blocked" in meta["policy"]["reason_codes"]


def test_policy_without_approval_guard_uses_existing_resolver(monkeypatch):
    from runtime._internal.effects_actions.telegram.messaging_parts import policy as delivery_policy

    preference = ChannelPreference(primary="telegram", enabled=("telegram", "email"), verified=("telegram", "email"))
    monkeypatch.setattr(delivery_policy, "load_channel_preference", lambda **_kwargs: preference)
    monkeypatch.setattr(delivery_policy, "_apply_capability_routing", lambda _runtime, *, ordered_channels, disciplined_policy: PolicyPlan(ordered_channels=ordered_channels, reason_codes=("capability_route_applied",)))
    monkeypatch.setattr(delivery_policy, "build_policy_event_recorder_from_runtime", lambda _runtime: None)
    monkeypatch.setattr(delivery_policy, "_with_health_feedback", lambda _runtime, *, send_once: send_once)
    monkeypatch.setattr(delivery_policy, "execute_policy_plan_with_events", lambda **kwargs: kwargs["plan"])
    msg = OutboundMessage(decision_id="d", correlation_id="c", tenant_id="tenant-a", user_id="u", channel="telegram", text="ordinary", critical=False)
    plan = delivery_policy.execute_with_policy(SimpleNamespace(settings_gateway=object()), msg=msg, channel_policy={"contact_basis": "existing_customer"}, send_once=lambda _msg: (True, {}))
    assert plan.ordered_channels == ("telegram",)
    assert "scoped_recipient_fallback_blocked" in plan.reason_codes
    assert msg.transport_guard is None


def test_provider_bound_guard_is_opaque_and_not_a_health_or_policy_event(monkeypatch):
    from runtime._internal.effects_actions.telegram.messaging_parts import policy as delivery_policy
    from runtime.messaging_policy_events.execute_with_events import execute_policy_plan_with_events

    health_calls: list[dict] = []
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(delivery_policy, "resolve_capability_telemetry_updater", lambda _runtime: SimpleNamespace(record_delivery_outcome=lambda **kwargs: health_calls.append(kwargs)))
    sender = delivery_policy._with_health_feedback(SimpleNamespace(), send_once=lambda _msg: (False, {"mode": "blocked"}))

    class Recorder:
        def record_plan(self, **kwargs):
            events.append(("plan", kwargs))

        def record_attempt(self, **kwargs):
            events.append(("attempt", kwargs))

        def record_finished(self, **kwargs):
            events.append(("finished", kwargs))

    plan = PolicyPlan(ordered_channels=("telegram", "email"), reason_codes=("catalog_delivery_route",))
    msg = OutboundMessage(decision_id="d", correlation_id="c", tenant_id="tenant-a", user_id="u", channel="telegram", text="x")
    ok, meta = execute_policy_plan_with_events(plan=plan, base_message=msg, send_once=sender, recorder=Recorder())
    assert ok is False
    assert meta == {}
    assert health_calls == []
    assert [name for name, _payload in events] == ["plan"]


def test_blocked_provider_detail_does_not_expose_transport_guard_reason():
    from interfaces.messaging._shared.delivery_mapper import map_delivery_result

    msg = OutboundMessage(decision_id="d", correlation_id="c", tenant_id="tenant-a", user_id="u", channel="email", text="x")
    result = map_delivery_result(msg=msg, raw={"ok": False, "mode": "blocked", "transport_guard_reason": "preference_changed", "reason": "transport_guard_blocked"})
    assert result.ok is False
    assert result.mode == "blocked"
    assert result.detail == {}


def test_guarded_telegram_send_bypasses_async_queue_and_checks_before_http(monkeypatch):
    from runtime._internal.effects_clients.telegram_client import TelegramClient

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")

    class Queue:
        def __init__(self):
            self.calls: list[dict] = []

        def enqueue(self, **kwargs):
            self.calls.append(dict(kwargs))
            return True

    queue = Queue()
    client = TelegramClient(outbound_queue=queue)
    http_calls: list[dict] = []
    monkeypatch.setattr(client, "_http_post", lambda **kwargs: http_calls.append(dict(kwargs)) or {"ok": True, "result": {"message_id": 1}})

    ok, meta = client.send_message(chat_id="123", text="approved", transport_guard=lambda: "preference_changed")
    assert ok is False and meta["mode"] == "blocked"
    assert queue.calls == [] and http_calls == []

    ok, meta = client.send_message(chat_id="124", text="approved", transport_guard=lambda: "")
    assert ok is True and meta["mode"] == "direct"
    assert queue.calls == [] and len(http_calls) == 1

    ok, meta = client.send_message(chat_id="125", text="ordinary")
    assert ok is True and meta["mode"] == "queued"
    assert len(queue.calls) == 1 and len(http_calls) == 1


@pytest.mark.parametrize("mode", ["webhook", "smtp"])
def test_multichannel_provider_guard_blocks_before_network(monkeypatch, mode: str):
    from runtime._internal.effects_clients import provider_outbound_sender as sender
    from runtime.messaging.provider_config import ProviderConfig

    cfg = ProviderConfig(provider="email" if mode == "smtp" else "whatsapp", env_prefix="TEST_PROVIDER", mode=mode, endpoint="smtp://smtp.example:25" if mode == "smtp" else "https://provider.example/send", sender="from@example.com", token_present=False)
    msg = OutboundMessage(decision_id="decision-1", correlation_id="correlation-1", tenant_id="tenant-a", user_id="to@example.com" if mode == "smtp" else "user-1", channel="email" if mode == "smtp" else "whatsapp", text="approved", transport_guard=lambda _msg: "preference_changed")
    monkeypatch.setattr(sender.urllib_request, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("webhook must not run")))
    monkeypatch.setattr(sender.smtplib, "SMTP", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("smtp must not run")))
    monkeypatch.setattr(sender.smtplib, "SMTP_SSL", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("smtp must not run")))

    result = sender.send_outbound(cfg=cfg, msg=msg)
    assert result["ok"] is False
    assert result["mode"] == "blocked"
    assert result["delivery_disposition"] == "suppressed"
