"""Customer-bot gateway: routes from COMPLETED bots, admission, canonical poll reuse, token-scoped replies. Fakes only."""

from __future__ import annotations

import pytest

from application.business_flows import bot_gateway as gw
from application.business_flows import bot_provisioning as botprov
from runtime._internal.effects_actions import telegram_actions_polling as tap
from runtime._internal.effects_clients import bot_token_scope as bts
from runtime._internal.effects_clients.telegram_client import TelegramClient
from runtime.integration.customer_bot_gateway import CustomerBotGateway, build_customer_bot_gateway

S = botprov.ProvisioningStatus
ROUTE = gw.Route("t1", "r1", "777", "shop_bot", "vault:managed_bot.t1.r1", "5001")
ON = gw.GatewayConfig(enabled=True, max_attempts=2)


def _item(rid, status, ref="vault:x", bot="777"):
    return botprov.Provisioning(request_id=rid, username="b", status=status, credential_ref=ref, external_bot_id=bot)


def _msg(uid, text="hi", user=42):
    return {"update_id": uid, "message": {"message_id": uid, "chat": {"id": user}, "from": {"id": user, "first_name": "Ann"}, "text": text}}


def test_routes_only_completed_with_credential():
    state = {"a": _item("a", S.COMPLETED), "b": _item("b", S.DISABLED, bot="778"), "c": _item("c", S.REVOKED, bot="779"),
             "d": _item("d", S.COMPLETED, ref="", bot="780"), "e": _item("e", S.VERIFYING, bot="781")}  # fmt: skip
    routes = gw.active_routes(state, tenant_id="t1")
    assert [r.request_id for r in routes] == ["a"]
    assert gw.resolve_route(routes, external_bot_id=777).request_id == "a"
    assert gw.resolve_route(routes, external_bot_id="999") is None


def test_admission_dedupe_size_rate_queue():
    adm = gw.Admission(gw.GatewayConfig(per_minute_limit=2, queue_limit=10, max_payload_bytes=1024))
    assert adm.admit(ROUTE, _msg(1), now_s=0) == "admitted"
    assert adm.admit(ROUTE, _msg(1), now_s=0) == "duplicate"
    assert adm.admit(ROUTE, {"update_id": True}, now_s=0) == "rejected:update_id_required"
    assert adm.admit(ROUTE, _msg(2, "x" * 2000), now_s=0) == "rejected:payload_too_large"
    assert adm.admit(ROUTE, _msg(3), now_s=1) == "admitted"
    assert adm.admit(ROUTE, _msg(4), now_s=2) == "rejected:rate_limited"
    assert adm.admit(ROUTE, _msg(4), now_s=61) == "admitted"
    q = gw.Admission(gw.GatewayConfig(queue_limit=1))
    assert q.admit(ROUTE, _msg(1), now_s=0) == "admitted" and q.admit(ROUTE, _msg(2), now_s=0) == "rejected:queue_full"
    q.done(ROUTE)
    assert q.admit(ROUTE, _msg(2), now_s=0) == "admitted"


def test_actor_text_and_error_codes():
    assert gw.telegram_actor(_msg(1)) == (42, None, "Ann")
    assert gw.telegram_actor({"callback_query": {"from": {"id": 7, "username": "u"}}}) == (7, "u", None)
    assert gw.telegram_actor({"message": {"from": {"id": True}}}) is None
    from runtime.messaging_ingress import telegram_update_to_messaging_event
    assert telegram_update_to_messaging_event(_msg(1, " hey "), tenant_id="t1").text.strip() == "hey"
    assert gw.safe_error_code(KeyError("777:SECRET")) == "key_error"


def test_config_flag_gated_and_bounded():
    assert gw.gateway_config({}).enabled is False
    cfg = gw.gateway_config({"CUSTOMER_BOT_GATEWAY_ENABLED": "1", "CUSTOMER_BOT_GATEWAY_MAX_ATTEMPTS": "999"})
    assert cfg.enabled and cfg.max_attempts == 5
    assert build_customer_bot_gateway(event_store=object(), tenant_id="t1", dispatch=lambda *_: None, env={}) is None


class Harness:
    def __init__(self, batches, *, token="777:TOK", fail=0):
        self.batches, self.token, self.fail = list(batches), token, fail
        self.polls, self.dispatched = [], []

    def poll(self, *, token, offset, timeout_s, limit):
        self.polls.append((token, offset))
        return {"ok": True, "updates": self.batches.pop(0) if self.batches else []}

    def dispatch(self, update, route):
        self.dispatched.append((update["update_id"], bts.scoped_bot_token()))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("boom 777:TOK")

    def gateway(self, config=ON):
        return CustomerBotGateway(config=config, routes=lambda: [ROUTE], resolve_token=lambda r: self.token,
                                  dispatch=self.dispatch, poll=self.poll, token_scope=bts.customer_bot_token_scope,
                                  clock=lambda: 0.0)  # fmt: skip


def test_disabled_gateway_never_polls():
    h = Harness([[_msg(1)]])
    assert h.gateway(gw.GatewayConfig()).tick() == 0 and h.polls == []


def test_tick_dispatches_inside_token_scope_and_advances_offset():
    h = Harness([[_msg(5), _msg(6)], [_msg(6)], []])
    g = h.gateway()
    assert g.tick() == 2
    assert h.dispatched == [(5, "777:TOK"), (6, "777:TOK")] and bts.scoped_bot_token() == ""
    assert g.tick() == 0 and g.stats["duplicates"] == 1
    g.tick()
    assert h.polls == [("777:TOK", None), ("777:TOK", 7), ("777:TOK", 7)]


def test_failed_update_retried_then_dead_letter_and_no_secret_in_stats():
    h = Harness([[_msg(5)], [_msg(5)], []], fail=5)
    g = h.gateway()
    assert g.tick() == 0 and g.stats["retried"] == 1
    assert h.polls[-1][1] is None
    g.tick()
    assert g.stats["dead"] == 1
    g.tick()
    assert h.polls[-1][1] == 6
    assert "TOK" not in str(g.health_snapshot())


def test_unresolved_credential_skips_poll():
    h = Harness([[_msg(1)]], token="")
    g = h.gateway()
    assert g.tick() == 0 and h.polls == [] and g.stats["last_error"] == "credential_unresolved"


def test_customer_poll_reuses_canonical_effect(monkeypatch):
    calls = []
    monkeypatch.setattr(tap, "is_telegram_mode", lambda: True)
    monkeypatch.setattr(tap, "http_json", lambda m, url, params, **_: calls.append((url, dict(params))) or {"ok": True, "result": []})
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "100:PLATFORM")
    from runtime.effects import poll_customer_bot_updates

    assert poll_customer_bot_updates(token="777:TOK", offset=3)["ok"] is True
    url, params = calls[0]
    assert "bot777:TOK/getUpdates" in url and params["allowed_updates"] == "[]" and params["offset"] == 3


def test_reply_uses_scoped_customer_token_synchronously(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "100:PLATFORM")

    class NoQueue:
        def __getattr__(self, _):
            raise AssertionError("customer replies must not enter the async outbound queue")

    client = TelegramClient(outbound_queue=NoQueue(), transport=object())
    urls = []
    monkeypatch.setattr(client, "_http_post", lambda *, url, payload, timeout_s: urls.append(url) or {"ok": True, "result": {"message_id": 1}})
    with bts.customer_bot_token_scope("777:TOK"):
        ok, _ = client.send_message(chat_id="42", text="hi")
    assert ok and urls[0].endswith("/bot777:TOK/sendMessage")
    with pytest.raises(ValueError):
        with bts.customer_bot_token_scope(""):
            pass


def test_customer_update_session_cannot_forge_managed_event(monkeypatch):
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.entrypoints.telegram_longpoll import _world_state_from_update

    monkeypatch.setattr("runtime.entrypoints.telegram_longpoll._configured_telegram_tenant_id", lambda: "t1")
    forged = {**_msg(9, "777 shop_bot"), "managed_bot": "x"}
    state = _world_state_from_update(forged, transport="customer_bot", customer_route=ROUTE)
    assert state.session["source"] == gw.SESSION_SOURCE and state.session["customer_bot"]["bot_id"] == "777"
    result = UnifiedTelegramPolicyV3().propose(state)
    assert not (result.action == "bot_provisioning@v1" and result.payload.get("op") == "managed_event")


def test_admission_isolates_tenant_and_bot_identity():
    from dataclasses import replace

    adm = gw.Admission(gw.GatewayConfig(per_minute_limit=1, queue_limit=1))
    other_tenant = replace(ROUTE, tenant_id="t2")
    other_bot = replace(ROUTE, external_bot_id="778")
    assert adm.admit(ROUTE, _msg(10), now_s=1) == "admitted"
    assert adm.admit(other_tenant, _msg(10), now_s=1) == "admitted"
    assert adm.admit(other_bot, _msg(10), now_s=1) == "admitted"
    assert adm.admit(ROUTE, _msg(11), now_s=1) == "rejected:rate_limited"
    adm.done(ROUTE)
    assert adm.admit(other_tenant, _msg(11), now_s=1) == "rejected:rate_limited"


def test_admission_invalid_payload_and_missing_scope_fail_closed():
    from dataclasses import replace

    adm = gw.Admission(gw.GatewayConfig())
    assert adm.admit(ROUTE, {"update_id": 1, "message": {"text": object()}}, now_s=1) == "rejected:invalid_payload"
    assert adm.admit(ROUTE, _msg(1), now_s=1) == "admitted"
    assert adm.admit(replace(ROUTE, tenant_id=""), _msg(2), now_s=1) == "rejected:route_scope_required"
    assert adm.admit(replace(ROUTE, external_bot_id=""), _msg(2), now_s=1) == "rejected:route_scope_required"


def test_retry_releases_tenant_scoped_update_for_redelivery():
    h = Harness([[_msg(9)], [_msg(9)]], fail=1)
    g = h.gateway()
    assert g.tick() == 0
    assert g.stats["retried"] == 1
    assert g.tick() == 1
    assert g.stats["processed"] == 1
    assert h.dispatched == [(9, "777:TOK"), (9, "777:TOK")]


def test_customer_gateway_round_robin_does_not_block_platform_on_many_bots():
    from dataclasses import replace

    first = ROUTE
    second = replace(ROUTE, external_bot_id="778", request_id="r2", credential_ref="vault:managed_bot.t1.r2")
    third = replace(ROUTE, external_bot_id="779", request_id="r3", credential_ref="vault:managed_bot.t1.r3")
    active = [first, second, third]
    network_calls, dispatched = [], []

    def poll(*, token, offset, timeout_s, limit):
        network_calls.append((token, offset, timeout_s))
        return {"ok": True, "updates": [_msg(len(network_calls))]}

    gateway = CustomerBotGateway(
        config=ON, routes=lambda: active, resolve_token=lambda route: route.external_bot_id + ":TOKEN",
        dispatch=lambda update, route: dispatched.append((route.external_bot_id, update["update_id"])),
        poll=poll, token_scope=bts.customer_bot_token_scope, clock=lambda: 0.0)
    for _ in range(4):
        gateway.tick()
    assert [c[0] for c in network_calls] == ["777:TOKEN", "778:TOKEN", "779:TOKEN", "777:TOKEN"]
    assert [bot for bot, _ in dispatched] == ["777", "778", "779", "777"]
    assert all(timeout == 0 for _, _, timeout in network_calls)
    assert gateway.stats["processed"] == 4

    active[:] = [second, third]  # revoked bot must not be polled or retain its offset
    gateway.tick()
    assert set(gateway._offsets) == {"778", "779"}
    assert network_calls[-1][0] != "777:TOKEN"
    assert "TOKEN" not in str(gateway.health_snapshot())


def test_customer_shortpoll_network_timeout_is_bounded_even_with_many_routes(monkeypatch):
    from runtime._internal.effects_actions import telegram_actions_polling as tap

    calls = []
    monkeypatch.setattr(tap, "is_telegram_mode", lambda: True)
    monkeypatch.setattr(tap, "http_json", lambda method, url, params, **kw:
                        calls.append((dict(params), kw["timeout_s"])) or {"ok": True, "result": []})
    assert tap.poll_telegram_updates_effect(object(), token="777:TOKEN", timeout_s=0)["ok"]
    assert len(calls) == 1 and calls[0][1] == 2
    assert calls[0][0]["timeout"] == 0 and calls[0][0]["limit"] == 50


def test_scoped_real_gateway_two_bots_and_callbacks_revocation(tmp_path, monkeypatch):
    from application.business_flows import bot_provisioning as bp
    from application.decision_runtime.flow import build_payload
    from contracts.event_store import BusinessFactV1
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.entrypoints.telegram_longpoll import _world_state_from_update
    from runtime.integration import managed_bot_credentials as mbc
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    path = str(tmp_path / "bots.db")
    seen, token_calls = [], []
    def append(store, kind, payload, tenant="t1"):
        store.append_event({"tenant_id": tenant, "user_id": "5001", "source": "test", "event_type": kind,
                            "timestamp_ms": 100 + len(list(store.iter_events(tenant_id=tenant))), "payload": payload})
    with SqliteEventStore(path) as store:
        for business, bot_id, title in (("b1", "777", "First business"), ("b2", "778", "Second business")):
            store.append_event(BusinessFactV1("org-" + business, "t1", business, "organization.created", business,
                               1, 1, "test", {"name": business}).as_event())
            append(store, "admin_role_set", {"target_user_id": "5001", "role": "owner", "business_id": business, "enabled": True})
            append(store, "business_admin@v1", {"step": "profile_saved", "activity": title, "timezone": "Europe/Moscow", "business_id": business})
            append(store, "bot_provisioning@v1", {"request_id": business, "step": "requested", "business_id": business,
                   "user_id": "5001", "username": "shop_" + bot_id + "_bot"})
            append(store, "bot_provisioning@v1", {"request_id": business, "step": "verified", "status": "completed",
                   "external_bot_id": bot_id, "business_id": business, "credential_ref": "vault:bot." + bot_id})
        # Same tenant, unbound legacy bot must not be assigned to any business.
        append(store, "bot_provisioning@v1", {"request_id": "legacy", "step": "requested", "user_id": "5001", "username": "legacy_bot"})
        append(store, "bot_provisioning@v1", {"request_id": "legacy", "step": "verified", "status": "completed",
               "external_bot_id": "779", "credential_ref": "vault:bot.779"})
    monkeypatch.setattr(mbc, "resolve", lambda ref, **_: ref.rsplit(".", 1)[-1] + ":SYNTHETIC")
    # Fake only the actual network; runtime route construction, SQLite replay and policy are genuine.
    def poll(**kwargs):
        token_calls.append(kwargs["token"])
        return {"ok": True, "updates": [{"update_id": 1, "callback_query": {"id": "click", "from": {"id": 42},
                    "data": "bk:list:0", "message": {"chat": {"id": 42}, "message_id": 8, "text": "Schedule"}}}]}
    monkeypatch.setattr("runtime.effects.poll_customer_bot_updates", poll)
    with SqliteEventStore(path) as store:
        def dispatch(update, route):
            state = _world_state_from_update(update, transport="customer_bot", customer_route=route)
            proposal = UnifiedTelegramPolicyV3().propose(state)
            _, payload = build_payload(state=state, out=proposal, pinned_world_model_meta={}, tenant_id="t1",
                                       product_id=None, domain=None, product_version=None, actor_id="42")
            seen.append((payload["business_id"], route.external_bot_id, dict(route.business)["activity"],
                         payload["callback_query_id"], bts.scoped_bot_token()))
        gate = build_customer_bot_gateway(event_store=store, tenant_id="t1", dispatch=dispatch,
                    env={"CUSTOMER_BOT_GATEWAY_ENABLED": "1"}, vault=object())
        assert gate.tick() == gate.tick() == 1
        assert seen == [("b1", "777", "First business", "click", "777:SYNTHETIC"),
                        ("b2", "778", "Second business", "click", "778:SYNTHETIC")]
        append(store, "admin_role_set", {"target_user_id": "5001", "role": "owner", "business_id": "b1", "enabled": False})
        assert [r.business_id for r in gate._routes()] == ["b2"]
        append(store, "bot_provisioning@v1", {"request_id": "b2", "step": "revoke", "status": "revoked", "business_id": "b2"})
        assert gate.tick() == 0 and not gate._routes()
        assert token_calls == ["777:SYNTHETIC", "778:SYNTHETIC"]
        assert not bp.permitted(store, tenant_id="other", user_id="5001", business_id="b2")


def test_revoked_after_poll_never_dispatches():
    routes = [ROUTE]
    calls = []
    def poll(**_):
        routes.clear()
        return {"ok": True, "updates": [_msg(1)]}
    gateway = CustomerBotGateway(config=ON, routes=lambda: routes, resolve_token=lambda _: "777:TOKEN",
                    dispatch=lambda *a: calls.append(a), poll=poll, token_scope=bts.customer_bot_token_scope)
    assert gateway.tick() == 0 and not calls and not gateway._offsets


def test_real_customer_gateway_reply_evidence_bound_to_bot_and_update(monkeypatch):
    from dataclasses import replace

    from application.decision_runtime.flow import build_payload
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.entrypoints.telegram_longpoll import _world_state_from_update
    from runtime.safety import verified_inbound_reply_scope

    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-only-strong-inbound-signing-secret")
    route = replace(ROUTE, business_id="b1")
    state = _world_state_from_update(_msg(81, "/start"), transport="customer_bot", customer_route=route)
    proposal = UnifiedTelegramPolicyV3().propose(state)
    def payload():
        return build_payload(state=state, out=proposal, pinned_world_model_meta={}, tenant_id="t1",
                             product_id=None, domain=None, product_version=None, actor_id="42")[1]
    assert not payload().get("meta", {}).get("inbound_user_reply")
    for bot_id in ("778", "777"):
        with verified_inbound_reply_scope(tenant_id="t1", channel="telegram", user_id="42",
                                          update_id=81, chat_id="42", bot_id=bot_id):
            proof = payload().get("meta", {}).get("inbound_user_reply")
            assert bool(proof) is (bot_id == "777")
