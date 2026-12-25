def test_two_scoped_gateway_callbacks_signed_by_actual_decision_core(monkeypatch, tmp_path):
    from application.business_flows.bot_gateway import Route
    from core.actions.catalog import build_schema_registry
    from core.ai.decision_core import DecisionCore
    from core.ai.policy_registry import PolicyRegistry
    from core.ai.snapshot_store import MemorySnapshotStore
    from core.events.log import EventLog
    from core.policies.selector import PolicySelector
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from core.security.keyring import Keyring
    from runtime.entrypoints.telegram_longpoll import _world_state_from_update
    from runtime.guard import RuntimeGuard
    from runtime.platform.event_store.memory_event_store import MemoryEventStore
    from runtime.platform.ledger.sqlite_ledger import SqliteLedger
    from runtime.safety import verified_inbound_reply_scope

    monkeypatch.setenv("TENANT_ID", "t1")
    registry = PolicyRegistry()
    registry.register(UnifiedTelegramPolicyV3())
    keyring = Keyring({"test": {"secret": b"synthetic-test-key"}}, "test")
    schema = build_schema_registry()
    events = EventLog(MemoryEventStore(), tenant="t1")
    core = DecisionCore(PolicySelector(registry), keyring, schema, MemorySnapshotStore(), events)
    update = {"update_id": 123, "callback_query": {"id": "click", "from": {"id": 42}, "data": "bk:list:0",
              "message": {"chat": {"id": 42}, "message_id": 8, "text": "Schedule"}}}
    with SqliteLedger(str(tmp_path/"ledger.db")) as ledger:
        guard = RuntimeGuard(keyring, ledger, schema, event_log=events)
        keys = []
        for business, bot in [("b1", "777"), ("b2", "778")]:
            state = _world_state_from_update(update, transport="customer_bot", customer_route=Route(
                "t1", business, bot, "shop_bot", "vault:dummy", "5001", business_id=business))
            with verified_inbound_reply_scope(tenant_id="t1", channel="telegram", user_id="42",
                                              update_id=123, chat_id="42", bot_id=bot):
                envelope = core.optimize(state)
                assert envelope.decision.action == "bookings@v1"
                payload = envelope.decision.payload
                assert payload["business_id"] == business and payload["callback_query_id"] == "click"
                keys.append(payload["idempotency_key"])
                assert envelope.signature
                guard.verify(envelope)
        assert keys[0] != keys[1]
