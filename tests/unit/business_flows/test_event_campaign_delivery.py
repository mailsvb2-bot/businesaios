"""Webinar approval -> durable queue -> HTTP request. No provider traffic leaves these tests."""
from __future__ import annotations

import json
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from application.business_autonomy.provider_catalog import provider_map
from application.business_flows import brand_discovery, event_consent, public_events
from application.business_flows.projection import flow_payloads
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from execution.approval_execution_gate import ApprovalExecutionGate
from execution.approval_policy_engine import ApprovalPolicyEngine
from governance.approval_contract import ApprovalDecision, ApprovalOutcome
from governance.approval_store import InMemoryApprovalStore
from governance.approval_workflow import ApprovalWorkflow
from governance.change_control_policy import ChangeControlPolicy
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy import provider_http_live_clients as http
from runtime.business_autonomy.provider_connector_health import ProviderConnectorHealthService
from runtime.business_autonomy.provider_live_sync_runtime import ProviderLiveSyncRuntime
from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
from runtime.handler_impl.domains.business_flow_ops import handle_event_series
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.bridge import MultiChannelEffectsBridge
from runtime.messaging.outbound_message import OutboundMessage
from runtime.queue.job_contract import JobState
from runtime.queue.job_store_sqlite import SqliteJobStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault
from tests.unit.business_flows.test_brand_discovery import _open_business, _route
from tests.unit.business_flows.test_public_event_ops import NOW, _slug


def _button(flow, prefix):
    buttons = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    assert all(len(b["callback_data"].encode()) <= 64 for row in buttons for b in row)
    return next(b["callback_data"] for row in buttons for b in row if b["callback_data"].startswith(prefix))


def _webinar(flow, channel):
    _open_business(flow, "a")
    flow.effects.ensure_customer_identity = lambda **_: {"ok": True, "customer_id": "c1"}
    flow.effects.track_event(event_type="event_series@v1", user_id="u1", payload={
        "tenant_id": "t1", **brand_discovery.save_brand(brand_discovery.Brand("a", display_name="Школа"))})
    owner = partial(flow.run, partial(handle_event_series, now_ms=NOW), business_id="a")
    owner(op="pub_create", arg="Урок | 2027-02-01 19:00 | UTC")
    slug = _slug(flow)
    # The public guest has no business picker. Registration identity must survive a worker reload.
    guest = partial(owner, user_id="77", channel=channel, business_id="")
    assert "Клиент привязан" in guest(op="pub_register", arg=f"{slug} | Ольга | o@example.org")[1]
    guest(op="pub_offers", arg=slug)
    key = _button(flow, "pev:allow:").rsplit(":", 1)[1]
    assert "Согласие сохранено" in guest(op="pub_allow", arg=slug + "|" + key)[1]
    token = guest(op="pub_links", arg=slug)[1].split(channel + ": /event_verify ")[1].split()[0]
    assert "придут сюда" in guest(op="pub_verify", arg=token)[1]
    return slug, owner, guest


def test_controls_scoped_versioned_and_never_implicitly_send(flow, monkeypatch):
    monkeypatch.setattr("runtime.handler_impl.domains.business_flow_ops._now_ms", lambda: NOW)
    slug, owner, _ = _webinar(flow, "max")
    _open_business(flow, "b")
    arg = f"{slug}|4|Текст"
    assert "получателей 1" in owner(op="pub_message", arg=arg)[1]
    stale_send = _button(flow, "pev:send:")
    assert "Без отметок" in _route(flow, f"pev:live:{slug}")
    root = _button(flow, "pev:limits:")
    assert "всех вебинаров" in _route(flow, root)
    assert "max — ✓ MAX" in _route(flow, f"/event_limits {slug}")
    pause = _button(flow, root + ":max:")
    assert "недоступно" in _route(flow, pause, business="b")
    assert "Недостаточно прав" in _route(flow, pause, member="u2")
    assert "max — ✕ MAX" in _route(flow, f"/event_limits {slug} | max | 0")
    assert "Настройки изменились" in _route(flow, pause)
    restore = _button(flow, root + ":max:")
    assert restore != pause
    assert "Нет подтверждённых" in owner(op="pub_message", arg=arg)[1]
    _route(flow, restore)
    assert "изменился" in _route(flow, stale_send)
    _route(flow, root)
    _route(flow, _button(flow, root + ":4:"))
    assert "приостановлена" in owner(op="pub_message", arg=arg)[1]
    _route(flow, root)
    _route(flow, _button(flow, root + ":telegram:"))
    _route(flow, _button(flow, root + ":vk:"))
    _route(flow, _button(flow, root + ":max:"))
    for native in ("line", "viber", "instagram", "messenger"):
        _route(flow, _button(flow, root + f":{native}:"))
    assert "хотя бы" in _route(flow, _button(flow, root + ":slack:"))
    _route(flow, root)
    _route(flow, _button(flow, root + ":all:"))
    assert "приостановлена" in owner(op="pub_message", arg=f"{slug}|1|Текст")[1]
    history = flow_payloads(flow.store, tenant_id="t1", event_type="event_series@v1")
    assert not any(p.get("step") == "event_send_started" for p in history)
    assert event_consent._limits(history, "b") == ({}, 0)


def test_scoped_role_and_unrelated_campaign_pauses(flow, monkeypatch):
    slug, owner, _ = _webinar(flow, "max")
    _open_business(flow, "b")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "other")
    for business in ["b", "a"]:
        flow.effects.track_event(event_type="admin_role_set", user_id="admin",
            payload={"tenant_id": "t1", "target_user_id": "u1", "role": "owner", "business_id": business})
        screen = owner(op="pub_limits", arg=slug)[1]
        assert ("Недостаточно прав" in screen) == (business == "b")
    assert "получателей 1" in owner(op="pub_message", arg=f"{slug}|4|Текст")[1]
    key = _button(flow, "pev:send:").rsplit(":", 1)[1]
    owner(op="pub_limits", arg=f"{slug}|vk|0")
    owner(op="pub_limits", arg=f"{slug}|3|1")
    assert "из 1" in owner(op="pub_send", arg=f"{slug}|{key}")[1]


@pytest.mark.parametrize("channel", ["vk", "max"])
def test_native_inbound_actions_survive_pending_acknowledgements_without_delivery_claim(flow, channel, tmp_path, monkeypatch):
    monkeypatch.setenv("BAI_MAX_NATIVE_BUTTONS_ENABLED", "1")
    approvals = InMemoryApprovalStore()
    gate = ApprovalExecutionGate(approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),
                                 approval_workflow=ApprovalWorkflow(store=approvals))
    guard = ProviderRuntimeWriteGuard(approval_gate=gate, approval_store=approvals)
    vault = InMemorySecretVault()
    worker = ProviderQueueExecutionRuntime(vault, ProviderLiveSyncRuntime(vault, write_guard=guard),
        store=SqliteJobStore(tmp_path / "acks.db"), idempotency_store=InMemoryIdempotencyStore(), write_guard=guard)
    pending = []

    class Service:
        provider_registry = provider_map()

        def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
            dispatch = worker.enqueue_sync(provider=self.provider_registry[provider_key], **kwargs)
            assert not dispatch.queued
            return {"dispatch": vars(dispatch)}

    bridge = MultiChannelEffectsBridge()
    bridge._dispatcher.register_adapter(channel, _NativeProviderQueueAdapter(channel, service_factory=Service))

    def submit(**kwargs):
        flow.effects.sent.append(kwargs)
        kwargs.pop("channel_policy", None)
        result = bridge.send(OutboundMessage(**kwargs))
        assert result.mode == "approval_required" and not result.ok, result
        stored = approvals.get(result.detail["approval_id"]).request.metadata
        request = stored["approval_resume_context"]["payload"]
        if channel == "max":
            assert not request.get("chat_id") and request["user_id"] == kwargs["user_id"]
        else:
            assert request["peer_id"] == kwargs["user_id"]
        if kwargs.get("reply_markup"):
            assert request["reply_markup"] == kwargs["reply_markup"] and request["keyboard"]
        pending.append(stored)
        return {"ok": False, "meta": {"mode": result.mode, **result.detail}}

    _open_business(flow, "a")
    flow.effects.ensure_customer_identity = lambda **_: {"ok": True, "customer_id": "c1"}
    flow.effects.track_event(event_type="event_series@v1", user_id="u1", payload={
        "tenant_id": "t1", **brand_discovery.save_brand(brand_discovery.Brand("a", display_name="Курсы"))})
    flow.effects.send_message = submit

    def command(op, arg, uid="77"):
        flow.env.decision.decision_id = f"action-{len(pending)}"
        result, text = flow.run(partial(handle_event_series, now_ms=NOW), user_id=uid,
                                channel=channel, business_id="a", op=op, arg=arg)
        assert not result["ok"] and not result["router_evidence"]
        return text

    assert "Опубликовано" in command("pub_create", "Урок | 2027-02-01 19:00 | UTC", "u1")
    slug = _slug(flow)
    assert "Клиент привязан" in command("pub_register", f"{slug} | Анна | a@example.org")
    command("pub_offers", slug)
    key = _button(flow, "pev:allow:").rsplit(":", 1)[1]
    assert "сохранено" in command("pub_allow", f"{slug}|{key}")
    token = command("pub_links", slug).split(channel + ": /event_verify ")[1].split()[0]
    assert "придут сюда" in command("pub_verify", token)
    assert "получателей 1" in command("pub_message", f"{slug}|4|Текст", "u1")
    confirm = _button(flow, "pev:send:").rsplit(":", 1)[1]
    assert "0 из 1" in command("pub_send", f"{slug}|{confirm}", "u1")
    assert "уже запускалась" in command("pub_send", f"{slug}|{confirm}", "u1")
    campaign, = [p for p in pending if "event_campaign" in p.get("approval_completion_context", {})]
    assert campaign["approval_completion_context"]["event_campaign"]["recipient"] == "77"
    history = flow_payloads(flow.store, tenant_id="t1", event_type="event_series@v1")
    assert all("_provider_native" not in p for p in history)
    outcome, = [p for p in history if p.get("step") == "event_send_result"]
    assert outcome["confirmed"] == 0 and outcome["pending"] == 1


@pytest.mark.parametrize("channel", ["vk", "max"])
@pytest.mark.parametrize("stop", [
    "before_approval", "revoke", "paid", "leave", "cancel", "role", "brand", "channel", "group", "all",
    "retry", "regrant", "offer", "after_probe", "wrong_action", "mismatched_peer", "missing_store",
    "other_channel", "other_withdrawal", None,
])
def test_native_campaign_replays_approval_and_rechecks_at_write(flow, tmp_path, monkeypatch, channel, stop):
    monkeypatch.setenv("BAI_MAX_NATIVE_BUTTONS_ENABLED", "1")
    slug, owner, guest = _webinar(flow, channel)
    mixed = stop in {"other_channel", "other_withdrawal"}
    if mixed:
        other_channel = "vk" if channel == "max" else "max"
        other = partial(owner, user_id="78", channel=other_channel)
        flow.effects.ensure_customer_identity = lambda **_: {"ok": True, "customer_id": "c2"}
        other(op="pub_register", arg=f"{slug}|Анна|a@example.org")
        other(op="pub_offers", arg=slug)
        grant = _button(flow, "pev:allow:").rsplit(":", 1)[1]
        other(op="pub_allow", arg=f"{slug}|{grant}")
        token = other(op="pub_links", arg=slug)[1].split(other_channel + ": /event_verify ")[1].split()[0]
        other(op="pub_verify", arg=token)
    count = 2 if mixed else 1
    assert f"получателей {count}" in owner(op="pub_message", arg=f"{slug}|4|Приглашение")[1]
    arg = _button(flow, "pev:send:").removeprefix("pev:send:").replace(":", "|")
    decision = flow.env.decision
    decision.action = "event_series@v1"
    decision.payload = dict(tenant_id="t1", business_id="a", user_id="u1", op="pub_send", arg=arg)
    approvals = InMemoryApprovalStore()
    workflow = ApprovalWorkflow(store=approvals)
    gate = ApprovalExecutionGate(approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),
                                 approval_workflow=workflow)
    guard = ProviderRuntimeWriteGuard(approval_gate=gate, approval_store=approvals)
    providers = provider_map()
    provider = providers[channel + "_messaging"]
    vault = InMemorySecretVault()
    for name in ("webhook_secret", "access_token", "bot_id", "group_id"):
        vault.seed_plaintext(ref=SecretRef(tenant_id="t1", connector_id=provider.connector_id, scope="a",
            secret_name=f"{provider.connector_id}.{name}"), plaintext="123456")
    calls, enqueued, requested = [], [], []

    def request(**kwargs):
        calls.append(kwargs)
        if stop == "retry":
            return SimpleNamespace(status=429, text='{"message":"rate limited"}', headers={"Retry-After": "1"}, error_kind=None)
        response = '{"response":777}' if channel == "vk" else '{"message":{"body":{"mid":"mid.777"}}}'
        return SimpleNamespace(status=200, text=response, headers={}, error_kind=None)

    monkeypatch.setattr(http, "_sync_request", request)
    claims = InMemoryIdempotencyStore()

    def queue():
        transport = http.VendorHttpLiveTransport(vault, provider.provider_key, bind_live_network=True)
        runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: transport}, write_guard=guard,
                                          customer_event_store=flow.store)
        return ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "jobs.db"),
            idempotency_store=claims, write_guard=guard, customer_event_store=flow.store)

    class Service:
        provider_registry = providers

        def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
            dispatch = queue().enqueue_sync(provider=providers[provider_key], **kwargs)
            if dispatch.queued:
                enqueued.append(dispatch.job_id)
            return {"dispatch": vars(dispatch), "result": None}

    bridge = MultiChannelEffectsBridge()
    bridge._dispatcher.register_adapter(channel, _NativeProviderQueueAdapter(channel, service_factory=Service))
    if mixed:
        bridge._dispatcher.register_adapter(other_channel, _NativeProviderQueueAdapter(other_channel, service_factory=Service))
    send = flow.effects.send_message

    def send_message(**kwargs):
        if not kwargs.get("transport_guard"):
            return send(**kwargs)
        msg = OutboundMessage(**kwargs)
        assert not msg.transport_guard(msg)
        result = bridge.send(msg)
        assert result.mode == "approval_required", result
        requested.append((msg.channel, result.detail["approval_id"]))
        return {"ok": False, "meta": {"mode": result.mode, **result.detail}}

    flow.effects.send_message = send_message
    summary = owner(op="pub_send", arg=arg)[1]
    assert f"0 из {count}" in summary and f"согласования или доставки — {count}" in summary
    assert not enqueued and not calls
    assert len(dict(requested)) == count and len(requested) == count
    approval = dict(requested)[channel]
    metadata = approvals.get(approval).request.metadata
    binding = metadata["approval_completion_context"]["event_campaign"]
    assert binding["recipient"] == "77"
    workflow.evaluate(ApprovalDecision(approval_id=approval, tenant_id="t1", actor_id="reviewer", role_id=RoleId.OWNER,
                                        outcome=ApprovalOutcome.APPROVE, rationale="verified"))
    api = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), customer_event_store=flow.store,
        decision_loader=lambda **_: flow.env, approval_store_factory=lambda: approvals)
    resume = partial(api.resume_approved_message, tenant_id="t1", approval_id=approval)
    if stop == "before_approval":
        guest(op="pub_revoke", arg=slug)
    if stop == "other_channel":
        owner(op="pub_limits", arg=f"{slug}|{other_channel}|0")
    if stop == "wrong_action":
        decision.payload["op"] = "pub_message"
    if stop in {"before_approval", "wrong_action"}:
        with pytest.raises(RuntimeError, match="event_campaign"):
            resume()
        assert not calls and not enqueued
        return
    resume()
    job_id, = enqueued
    worker = queue()
    get_job = partial(worker.store.get, tenant_id="t1", job_id=job_id)
    job = get_job()
    assert job.payload["event_campaign"] == binding
    provider_payload = job.payload["payload"]
    for altered in (None, {"event_campaign": {**binding, "key": "other"}}):
        denied = guard.evaluate(provider=provider, operation="message_send", mode="live", tenant_id="t1", business_id="a",
                                payload=provider_payload, approval_completion_context=altered)
        assert not denied.allowed and denied.reason == "event_campaign_approval_context_mismatch"

    def record(change):
        flow.effects.track_event(event_type="event_series@v1", user_id="u1", payload={"tenant_id": "t1", **change})

    if stop == "revoke":
        flow.effects.send_message = lambda **_: {"ok": False}
        guest(op="pub_revoke", arg=slug)
    elif stop == "other_withdrawal":
        other(op="pub_revoke", arg=slug)
    elif stop == "regrant":
        guest(op="pub_revoke", arg=slug)
        guest(op="pub_offers", arg=slug)
        fresh = _button(flow, "pev:allow:").rsplit(":", 1)[1]
        assert "сохранено" in guest(op="pub_allow", arg=f"{slug}|{fresh}")[1]
    elif stop == "retry":
        outcome = worker.tick(provider_registry=providers, tenant_id="t1", job_id=job_id)
        assert len(calls) == 1 and outcome["retried"] == 1, (outcome, get_job().last_error)
        assert get_job().payload["event_campaign"] == binding
        due = get_job().run_at + timedelta(seconds=1)
        monkeypatch.setattr("runtime.queue.job_contract.utc_now", lambda: due)
        calls.clear()
        guest(op="pub_revoke", arg=slug)
        worker = queue()
    elif stop == "offer":
        owner(op="pub_set_offer", arg=f"{slug}|https://example.org/offer")
    elif stop == "paid":
        history = flow_payloads(flow.store, tenant_id="t1", event_type="event_series@v1")
        reg, = public_events.replay(history).registrations.values()
        record({"step": "event_payment_linked", "registration_id": reg.registration_id,
                "event_id": reg.event_id, "payment_ref": "verified"})
    elif stop == "leave":
        guest(op="pub_leave_yes", arg=slug)
    elif stop == "cancel":
        owner(op="pub_cancel_yes", arg=slug)
    elif stop == "role":
        monkeypatch.setenv("ADMIN_USER_IDS", "other")
    elif stop == "brand":
        record(brand_discovery.save_brand(brand_discovery.Brand("a", display_name="Смена")))
    elif stop in {"channel", "group", "all"}:
        key = {"channel": channel, "group": "4", "all": "all"}[stop]
        owner(op="pub_limits", arg=f"{slug}|{key}|0")
        owner(op="pub_limits", arg=f"{slug}|{key}|1")
    elif stop == "after_probe":
        probe = ProviderConnectorHealthService.probe

        def revoke_at_probe(*args, **kwargs):
            guest(op="pub_revoke", arg=slug)
            return probe(*args, **kwargs)
        monkeypatch.setattr(ProviderConnectorHealthService, "probe", revoke_at_probe)
    elif stop == "mismatched_peer":
        with pytest.raises(RuntimeError, match="event_campaign"):
            event_consent.validate_approved_campaign(flow.store, "t1", "a", provider.provider_key,
                {**provider_payload, "chat_id": "77", "peer_id": "78"}, binding)
        return
    elif stop == "missing_store":
        from dataclasses import replace
        worker = replace(worker, customer_event_store=None)
    for _ in range(2):
        worker.tick(provider_registry=providers, tenant_id="t1", job_id=job_id)
    if stop and not mixed:
        assert calls == [] and get_job().state is JobState.DEAD_LETTER, get_job()
        if stop == "retry":
            assert get_job().attempts == 2 and "event_campaign_no_longer_eligible" in get_job().last_error
        return
    assert get_job().state is JobState.SUCCEEDED, get_job().last_error
    if mixed:
        second = dict(requested)[other_channel]
        workflow.evaluate(ApprovalDecision(approval_id=second, tenant_id="t1", actor_id="reviewer", role_id=RoleId.OWNER,
                                            outcome=ApprovalOutcome.APPROVE, rationale="verified"))
        with pytest.raises(RuntimeError, match="event_campaign_no_longer_eligible"):
            api.resume_approved_message(tenant_id="t1", approval_id=second)
        assert enqueued == [job_id]
    call, = calls
    if channel == "max":
        assert parse_qs(urlsplit(call["url"]).query) == {"user_id": ["77"]}
        body = json.loads(call["body"])
        assert body["attachments"][0]["payload"]["buttons"][0][0]["payload"] == f"pev:revoke:{slug}"
        assert "Приглашение" in body["text"]
    else:
        body = parse_qs(call["body"].decode())
        assert body["peer_id"] == ["77"] and "Приглашение" in body["message"][0]
        assert f"pev:revoke:{slug}" in body["keyboard"][0]


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_scoped_offer_click_moves_one_registration_without_claiming_payment(flow, channel, monkeypatch):
    from core.policies.telegram.router import handle
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    monkeypatch.setattr("runtime.handler_impl.domains.business_flow_ops._now_ms", lambda: NOW)
    slug, owner, guest = _webinar(flow, channel)
    setter = f"/event_offer_set {slug} | "
    link = "https://example.org/course/?q=" + "a" * 250
    for bad in ("http://example.org", "https://a@b", "https://", "https://example.org:0", "https://example.org/a b"):
        assert "HTTPS" in _route(flow, setter + bad)
    assert "Недостаточно прав" in _route(flow, setter + link, member="u2")
    assert "обновлена" in _route(flow, setter + link)
    preview = f"/event_message {slug} | 4 | Запись"
    assert link in _route(flow, preview)
    stale = _button(flow, "pev:send:")
    assert "убрано" in _route(flow, setter + "-")
    assert "изменился" in _route(flow, stale)
    _route(flow, setter + link)
    confirmation = _route(flow, preview)
    assert link in confirmation
    assert "из 1" in _route(flow, confirmation.split("15 минут — ")[1])
    delivery, = (m for m in flow.effects.sent if m.get("transport_guard"))
    assert link not in delivery["text"]
    callback = delivery["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert callback.startswith(f"pev:offer:{slug}:") and len(callback.encode()) <= 64
    command = next(s for s in delivery["text"].splitlines() if "/event_offer " in s).split(" — ")[1]

    def click(text, scope="a", uid="77", op="pub_offer"):
        inbound = map_inbound_to_world_state(InboundMessage(tenant_id="t1", channel=channel, user_id=uid,
            text=text, verified_business_id=scope, transport_message_id="m1"))
        session = inbound.session
        ctx = make_ctx(user_id=uid, tenant="t1", roles=[], is_admin=False, product=inbound.product, session=session,
                       cmd=session["command"], args=session["args"], text=text, callback_data=session["callback_data"])
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "event_series@v1" and payload["op"] == op
        answer = flow.run(handle_event_series, **payload)[1]
        if channel == "max":
            assert flow.effects.sent[-1]["track_payload"]["_provider_native"]["chat_id"] == ""
        return answer

    assert link not in click(callback, scope="b")
    assert link not in click(command, uid="88")
    assert link not in click(callback[:-1] + ("1" if callback[-1] != "1" else "0"))
    assert "Запросов предложения — 0" in owner(op="pub_live", arg=slug)[1]
    assert link in click(callback) and link in click(command)
    summary = owner(op="pub_live", arg=slug)[1]
    assert "Запросов предложения — 1. Оплат — 0" in summary
    assert "Открыли предложение — 1" in summary
    assert "Без отметок — 0" in summary
    assert "получателей 1" in owner(op="pub_message", arg=f"{slug}|1|Вопросы")[1]
    assert "Нет подтверждённых" in owner(op="pub_message", arg=f"{slug}|4|Текст")[1]
    _route(flow, setter + "https://example.org/replacement")
    assert "изменилось" in click(callback)
    _route(flow, setter + link)
    assert "изменилось" in click(command)
    owner(op="pub_message", arg=f"{slug}|1|Новая ссылка")
    _route(flow, _button(flow, "pev:send:"))
    latest = next(m for m in reversed(flow.effects.sent) if m.get("transport_guard"))
    updated = latest["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert updated != callback
    revoke = delivery["text"].split("Отозвать согласие — ")[1]
    assert "отозвано" in click(revoke, op="pub_revoke")
    assert "Нет подтверждённых" in owner(op="pub_message", arg=f"{slug}|1|Вопросы")[1]
    prompt = click(f"/event_offers {slug}", op="pub_offers")
    allow = prompt.split("Согласен — ")[1].splitlines()[0]
    assert "Согласие сохранено" in click(allow, op="pub_allow")
    assert "получателей 1" in owner(op="pub_message", arg=f"{slug}|1|Вопросы")[1]
    guest(op="pub_leave_yes", arg=slug)
    assert link not in click(updated)


@pytest.mark.parametrize("channel", ["vk", "max"])
@pytest.mark.parametrize("stop", ["before_approval", "cancel", "rebook", "reschedule", "revoke", "primary", "notice_current", "notice_before_approval", "notice_cancel", "notice_rebook", "notice_scope_revoked", "notice_reschedule_current", "notice_reschedule_before_approval", "notice_reschedule_after_queue", "edit_terms", "edit_terms_before_approval", "notice_edit_current", "notice_edit_before_approval", "notice_edit_after_queue", None])
def test_booking_reminder_approval_cannot_outlive_booking(flow, tmp_path, monkeypatch, channel, stop):
    from time import time

    from runtime.handler_impl.domains.business_flow_ops import handle_bookings
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    _open_business(flow, "a")
    now = int(time()*1000)
    def record(step, **values):
        flow.effects.track_event(event_type="bookings@v1", user_id="u1", payload={
            "tenant_id": "t1", "business_id": "a", "slot_id": "slot-test", "step": step, **values})
    record("slot_opened", starts_at_ms=now+7200000, title="Встреча", duration_min=60)
    primary = stop == "primary"
    notice = bool(stop and stop.startswith("notice_"))
    reschedule_notice = bool(stop and stop.startswith("notice_reschedule_"))
    edit_notice = bool(stop and stop.startswith("notice_edit_"))
    schedule_notice = reschedule_notice or edit_notice
    customer = f"{channel}:123456:78" if primary or notice else "77"
    if not notice or stop == "notice_rebook" or schedule_notice:
        record("booked", customer_id=customer, revision=1)
    if not primary and not notice:
        record("channel_verified", customer_id=customer, platform=channel, external_subject="78")
    decision = flow.env.decision
    decision.action = "bookings@v1"
    op = "edit_slot" if edit_notice else "reschedule_slot" if reschedule_notice else ("cancel" if stop == "notice_rebook" else "book") if notice else "dispatch"
    decision.payload = dict(tenant_id="t1", business_id="a", user_id="78" if notice and not schedule_notice else "u1", op=op)
    approvals = InMemoryApprovalStore()
    workflow = ApprovalWorkflow(store=approvals)
    gate = ApprovalExecutionGate(approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),
                                 approval_workflow=workflow)
    guard = ProviderRuntimeWriteGuard(approval_gate=gate, approval_store=approvals)
    providers = provider_map()
    provider = providers[channel+"_messaging"]
    vault = InMemorySecretVault()
    for name in ("webhook_secret", "access_token", "bot_id", "group_id"):
        vault.seed_plaintext(ref=SecretRef(tenant_id="t1", connector_id=provider.connector_id, scope="a",
            secret_name=f"{provider.connector_id}.{name}"), plaintext="123456")
    calls, enqueued, requested, sent = [], [], [], []
    def request(**kwargs):
        calls.append(kwargs)
        response = '{"response":777}' if channel == "vk" else '{"message":{"body":{"mid":"mid.777"}}}'
        return SimpleNamespace(status=200, text=response, headers={}, error_kind=None)
    monkeypatch.setattr(http, "_sync_request", request)
    store = SqliteJobStore(tmp_path/"reminders.db")
    claims = InMemoryIdempotencyStore()
    from runtime.business_autonomy import provider_sync_history as history_module
    history = history_module.ProviderSyncHistory(store=history_module.InMemoryProviderSyncHistoryStore())
    runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: http.VendorHttpLiveTransport(
        vault, provider.provider_key, bind_live_network=True)}, write_guard=guard, customer_event_store=flow.store, sync_history=history)
    monkeypatch.setattr(history_module, "ProviderSyncHistory", lambda: history)
    worker = ProviderQueueExecutionRuntime(vault, runtime, store=store, idempotency_store=claims,
        write_guard=guard, customer_event_store=flow.store)
    class Service:
        provider_registry = providers
        def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
            result = worker.enqueue_sync(provider=providers[provider_key], **kwargs)
            if result.queued:
                enqueued.append(result.job_id)
            return {"dispatch": vars(result), "result": None}
    bridge = MultiChannelEffectsBridge()
    bridge._dispatcher.register_adapter(channel, _NativeProviderQueueAdapter(channel, service_factory=Service))
    send = flow.effects.send_message
    def submit(**kwargs):
        if kwargs.get("channel") != channel:
            return send(**kwargs)
        kwargs.pop("channel_policy", None)
        sent.append(dict(kwargs))
        result = bridge.send(OutboundMessage(**kwargs))
        assert result.mode == "approval_required", result
        requested.append(result.detail["approval_id"])
        return {"ok": False, "meta": {"mode": result.mode, **result.detail}}
    flow.effects.send_message = submit
    if edit_notice:
        flow.run(partial(handle_bookings, now_ms=now), **decision.payload, arg="1 90 Обновлённая встреча")
        assert "Уведомления подтверждены провайдером: 0 из 1" in flow.effects.sent[-1]["text"]
        assert "Условия записи изменены" in sent[-1]["text"]
    elif reschedule_notice:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        new_time = datetime.fromtimestamp((now + 5*3600000)/1000, ZoneInfo("Europe/Moscow")).strftime("%Y-%m-%d %H:%M")
        flow.run(partial(handle_bookings, now_ms=now), **decision.payload, arg="1 "+new_time)
        assert "Уведомления подтверждены провайдером: 0 из 1" in flow.effects.sent[-1]["text"]
    elif notice:
        handle_bookings({**decision.payload,"arg":"1","channel":channel,"provider_account_id":"123456"}, flow.effects, flow.env, event_store=flow.store, now_ms=now)
    else:
        flow.run(partial(handle_bookings, now_ms=now), user_id="u1", business_id="a", op="dispatch")
    approval, = requested
    assert not calls and not enqueued
    kind = "booking_notice" if notice else "booking_reminder"
    binding = approvals.get(approval).request.metadata["approval_completion_context"][kind]
    assert binding["recipient"] == "78" and binding["revision"] == (2 if schedule_notice else 1)
    if schedule_notice:
        assert binding["step"] == ("slot_edited" if edit_notice else "slot_rescheduled") and binding["customer_id"] == customer

    def change_terms():
        from application.business_flows import bookings as bk
        current = bk.replay(flow_payloads(flow.store, tenant_id="t1", event_type="bookings@v1"))["slot-test"]
        change = bk.edit_fact(current, title="Новые условия", duration=45)
        record("slot_edited", **{k:v for k,v in change.items() if k not in ("step", "slot_id")})
    workflow.evaluate(ApprovalDecision(approval_id=approval, tenant_id="t1", actor_id="reviewer", role_id=RoleId.OWNER,
                                        outcome=ApprovalOutcome.APPROVE, rationale="verified"))
    api = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), customer_event_store=flow.store,
        decision_loader=lambda **_: flow.env, approval_store_factory=lambda: approvals)
    resume = partial(api.resume_approved_message, tenant_id="t1", approval_id=approval)
    if primary:
        # A queued approval is not yet a receipt and must not be recorded as sent.
        assert not any(e["payload"].get("step") == "reminder_sent" for e in flow.store.events)
    if stop in ("before_approval","notice_before_approval","notice_reschedule_before_approval","edit_terms_before_approval","notice_edit_before_approval"):
        if stop in ("edit_terms_before_approval","notice_edit_before_approval"):
            change_terms()
        elif reschedule_notice:
            record("slot_rescheduled", starts_at_ms=now+6*3600000, revision=3)
        else:
            record("booking_cancelled", customer_id=customer, revision=1)
        with pytest.raises(RuntimeError, match=kind):
            resume()
        assert not calls and not enqueued
        return
    resume()
    job_id, = enqueued
    job = store.get(tenant_id="t1", job_id=job_id)
    assert job.payload[kind] == binding
    denied = guard.evaluate(provider=provider, operation="message_send", mode="live", tenant_id="t1", business_id="a",
        payload=job.payload["payload"], approval_completion_context={kind: {**binding, "revision": binding["revision"]+1}})
    assert not denied.allowed
    if stop in ("cancel", "rebook", "notice_cancel"):
        record("booking_cancelled", customer_id=customer, revision=1)
    if stop == "notice_rebook":
        record("booked", customer_id=customer, revision=2)
    if stop == "notice_scope_revoked":
        monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED","0")
    if stop == "rebook":
        record("booked", customer_id="77", revision=2)
        record("channel_verified", customer_id="77", platform=channel, external_subject="78")
    elif stop in ("reschedule", "notice_reschedule_after_queue"):
        record("slot_rescheduled", starts_at_ms=now+6*3600000 if reschedule_notice else now+3600000, revision=3 if reschedule_notice else 2)
    elif stop == "revoke":
        record("channel_revoked", customer_id="77", platform=channel)
    elif stop in ("edit_terms","notice_edit_after_queue"):
        change_terms()
    worker.tick(provider_registry=providers, tenant_id="t1", job_id=job_id)
    if primary:
        assert len(calls) == 1
        assert not any(e["payload"].get("step") == "reminder_sent" for e in flow.store.events)
        # Missing or mismatched provider receipt may not advance booking state.
        from application.business_flows import bookings as bk
        from runtime.handler_impl.domains.business_catalog_ops import reconcile_native_reminders
        facts = flow_payloads(flow.store, tenant_id="t1", event_type="bookings@v1")
        original = dict(history.store.rows[-1])
        for overrides in ({"business_id":"other"},{"parsed_response":{}},{"status":"live_execution_failed"}):
            history.store.rows[-1] = {**original, **overrides}
            assert reconcile_native_reminders(decision.payload, flow.effects, flow.env, bk.replay(facts), facts, now, None) == facts
        history.store.rows[-1] = original
        # Reopen the owner's dispatch -> canonical history -> tracked booking fact.
        flow.run(partial(handle_bookings, now_ms=now), user_id="u1", business_id="a", op="dispatch")
        facts = [e["payload"] for e in flow.store.events if e["payload"].get("step") == "reminder_sent"]
        assert len(facts) == 1 and facts[0]["receipt_state"] == "provider_accepted" and facts[0]["customer_id"] == customer
        assert len(requested) == 1 and len(calls) == 1
        flow.run(partial(handle_bookings, now_ms=now), user_id="u1", business_id="a", op="dispatch")
        assert len([e for e in flow.store.events if e["payload"].get("step") == "reminder_sent"]) == 1
        return
    if stop is None:
        # A separate owner approval cannot enqueue a second copy of this exact reminder.
        decision.decision_id = "second-dispatch"
        submit(**{**sent[0], "decision_id": decision.decision_id})
        second = requested[-1]
        assert second != approval
        workflow.evaluate(ApprovalDecision(approval_id=second, tenant_id="t1", actor_id="reviewer", role_id=RoleId.OWNER,
                                            outcome=ApprovalOutcome.APPROVE, rationale="verified"))
        api.resume_approved_message(tenant_id="t1", approval_id=second)
        assert enqueued == [job_id, job_id]
        worker.tick(provider_registry=providers, tenant_id="t1", job_id=job_id)
    if stop and stop not in ("notice_current", "notice_reschedule_current", "notice_edit_current"):
        assert not calls
        assert store.get(tenant_id="t1", job_id=job_id).state != JobState.SUCCEEDED
    else:
        assert len(calls) == 1
        assert store.get(tenant_id="t1", job_id=job_id).state == JobState.SUCCEEDED
