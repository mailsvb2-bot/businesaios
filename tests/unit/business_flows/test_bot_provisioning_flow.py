from __future__ import annotations

from types import SimpleNamespace

import pytest

from application.business_flows import bot_provisioning as bp
from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes
from core.safety.operational.action_registry import build_default_operational_action_registry
from runtime.handler_impl.domains.bot_provisioning_ops import handle_bot_provisioning


def test_request_status_cancel_roundtrip_through_event_store(flow) -> None:
    out, text = flow.run(handle_bot_provisioning, op="request", arg="@Shop_Helper_bot")
    assert out["ok"] and "@shop_helper_bot" in text
    _, text = flow.run(handle_bot_provisioning, op="request", arg="other_bot")
    assert "already_active" in text
    _, text = flow.run(handle_bot_provisioning, op="status")
    assert "ожидает токен" in text
    _, text = flow.run(handle_bot_provisioning, op="cancel")
    assert "отменено" in text
    _, text = flow.run(handle_bot_provisioning, op="status")
    assert "Активных подключений нет" in text
    assert [e["payload"]["step"] for e in flow.store.events] == ["requested", "cancel"]


def test_state_machine_requires_credential_reference_never_raw_token() -> None:
    item = bp.Provisioning("r1", "shop_bot", bp.ProvisioningStatus.AWAITING_SECRET)
    with pytest.raises(ValueError, match="credential_reference"):
        bp.transition(item, "secret_attached", credential_ref="123456:AAE-raw-token")
    ready = bp.transition(item, "secret_attached", credential_ref="vault:bots/shop")
    verifying = bp.transition(bp.Provisioning("r1", "shop_bot", bp.ProvisioningStatus.READY), "verify_started")
    state = bp.replay([{"request_id": "r1", "step": "requested", "username": "shop_bot"}, ready, verifying])
    assert state["r1"].status is bp.ProvisioningStatus.VERIFYING
    with pytest.raises(ValueError, match="invalid_transition"):
        bp.transition(state["r1"], "retry")


@pytest.mark.parametrize("name", ["ab", "shop", "x" * 40 + "bot", "bad-name_bot"])
def test_invalid_usernames_rejected(name) -> None:
    with pytest.raises(ValueError):
        bp.normalize_username(name)


def test_route_is_owner_only_and_action_needs_no_human_approval() -> None:
    ctx = SimpleNamespace(cmd="/connect_bot", args=" shop_bot ", is_admin=False)
    assert handle_business_flow_routes(ctx, user_id="u1") is None
    proposed = handle_business_flow_routes(
        SimpleNamespace(cmd="/connect_bot", args="shop_bot", is_admin=True, settings={}), user_id="u1"
    )
    assert proposed is not None
    spec = build_default_operational_action_registry().get("bot_provisioning@v1")
    assert spec is not None and not spec.requires_human_approval


def test_scoped_managed_callback_cannot_follow_owner_selection_or_replay(flow, monkeypatch):
    from functools import partial

    from security.secret_vault import InMemorySecretVault
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    for business in ("b1", "b2"):
        _open_business(flow, business)
        flow.store.events.append({"tenant_id": "t1", "user_id": "admin", "timestamp_ms": 2,
                    "event_type": "admin_role_set", "payload": {"target_user_id": "u1", "role": "owner",
                    "business_id": business, "enabled": True}})
    tokens = []
    flow.effects.telegram_self_check = lambda **_: {"ok": True, "bot": {"id": 777, "username": "shop_bot", "is_bot": True}}
    run = partial(handle_bot_provisioning, vault=InMemorySecretVault(),
                  token_source=lambda bot_id: tokens.append(bot_id) or "777:TEST")
    assert "access_denied" in flow.run(run, op="managed_begin", update_id=10)[1]
    assert "Создайте" in flow.run(run, op="managed_begin", business_id="b1", update_id=10)[1]
    assert "pending_other_business" in flow.run(run, op="managed_begin", business_id="b2", update_id=11)[1]
    assert "stale_update" in flow.run(run, op="managed_event", arg="777 shop_bot", update_id=9)[1]
    assert "request_not_found" in flow.run(run, op="managed_event", arg="777 shop_bot", business_id="b2", update_id=12)[1]
    assert tokens == []
    assert "подключён" in flow.run(run, op="managed_event", arg="777 shop_bot", update_id=12)[1]
    assert tokens == ["777"]
    assert flow.store.events[-1]["payload"]["business_id"] == "b1"
    assert "Создайте" in flow.run(run, op="managed_begin", business_id="b2", update_id=13)[1]
    assert "already_bound" in flow.run(run, op="managed_event", arg="777 shop_bot", update_id=14)[1]
    assert tokens == ["777"]
