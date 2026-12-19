"""Oct 23: repeat /start and repeat button taps must deliver; poison updates must not block polling."""
from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtime._internal.effect_payloads import normalize_effect_payload
from runtime._internal.effect_types import EffectActionType
from runtime._internal.effects_clients.telegram_client import TelegramClient
from runtime.entrypoints import telegram_longpoll as lp
from runtime.platform.delivery_state import DeliveryState
from runtime.platform.telegram_inbox import TelegramInbox


class _Http:
    def __init__(self):
        self.calls = []

    def __call__(self, *, url, payload, timeout_s):
        self.calls.append(dict(payload))
        return {"ok": True, "result": {"message_id": len(self.calls)}}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:t")
    c = TelegramClient(delivery_state=DeliveryState(db_path=tmp_path / "d.db"))
    http = _Http()
    monkeypatch.setattr(c, "_http_post", http)
    return c, http


def test_same_menu_text_in_new_decisions_is_sent_every_time(client):
    c, http = client
    for scope in ("decision-1", "decision-2", "decision-3"):
        ok, meta = c.send_message(chat_id="4001", text="🏠 ClientPlatform", delivery_scope=scope)
        assert ok and meta["mode"] == "direct"
    assert len(http.calls) == 3


def test_replay_of_the_same_decision_is_still_deduplicated(client):
    c, http = client
    c.send_message(chat_id="4001", text="menu", delivery_scope="decision-1")
    ok, meta = c.send_message(chat_id="4001", text="menu", delivery_scope="decision-1")
    assert ok and meta["mode"] == "dedup"
    assert len(http.calls) == 1


def test_effect_payload_carries_delivery_scope():
    out = normalize_effect_payload(EffectActionType.TELEGRAM_SEND_MESSAGE, {"chat_id": "1", "text": "x", "delivery_scope": "k"})
    assert out["delivery_scope"] == "k"
    assert normalize_effect_payload(EffectActionType.TELEGRAM_SEND_MESSAGE, {"chat_id": "1", "text": "x"})["delivery_scope"] is None


def test_callback_pre_send_answers_without_extra_chat_action_round_trip():
    from runtime._internal.effects_actions.telegram.messaging_parts.transport import telegram_pre_send

    calls = []
    fx = SimpleNamespace(event_log=None, _telegram_answer_callback=lambda *a, **k: calls.append("answer"),
                         _telegram_send_chat_action=lambda **k: calls.append("typing"))
    msg = SimpleNamespace(callback_query_id="cb-1", user_id="4001", decision_id="d", correlation_id="c")
    telegram_pre_send(fx, msg=msg)
    assert calls == ["answer"]


class _Stop(BaseException):
    pass


@pytest.mark.parametrize(("elapsed", "expected"), [(0.99, [1, 2]), (1.0, [1, 2, 1])])
def test_poison_update_is_retained_and_other_update_succeeds(monkeypatch, tmp_path, elapsed, expected):
    """One poisoned update cannot starve unrelated chats or vanish on restart."""
    import runtime.platform.telegram_inbox as inbox_mod

    monkeypatch.setattr(inbox_mod, "_get_db_path", lambda: tmp_path / "delivery.db")
    clock = [100.0]
    monkeypatch.setattr(inbox_mod, "time", SimpleNamespace(time=lambda: clock[0]))
    executed = []
    polls = []

    def fake_http(method, url, payload=None, *, timeout_s=None):
        offset = (payload or {}).get("offset")
        polls.append(offset)
        if len(polls) == 2:
            clock[0] += elapsed
        if len(polls) > 2:
            raise _Stop()
        updates = [{"update_id": 1, "poison": True}, {"update_id": 2}]
        return SimpleNamespace(json={"ok": True, "result": [ update for update in updates if offset is None or update["update_id"] >= offset ]})

    def fake_execute(*, update, **_):
        executed.append(update["update_id"])
        if update.get("poison"):
            raise RuntimeError("boom")
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(lp, "_validate_startup", lambda token: None)
    monkeypatch.setattr(lp, "_start_health_if_enabled", lambda log: None)
    monkeypatch.setattr(lp, "_http_json", fake_http)
    monkeypatch.setattr(lp, "_execute_update", fake_execute)
    monkeypatch.setattr(lp.time, "sleep", lambda s: None)
    with pytest.raises(_Stop):
        lp._run_longpoll(token="t", core=None, executor=None, event_log=None)

    recovered = TelegramInbox("t")
    assert recovered.cursor() == 3
    assert recovered.pending_count() == 1
    assert executed == expected
    assert polls[1] == 3



# Durable ingress: crash recovery, negative outcomes, per-bot isolation.

@pytest.fixture
def db(monkeypatch, tmp_path):
    import runtime.platform.telegram_inbox as inbox_mod
    path = tmp_path / "delivery.db"
    monkeypatch.setattr(inbox_mod, "_get_db_path", lambda: path)
    return path


def test_crash_recovery_and_scope_isolation(db):
    a = TelegramInbox("bot-A")
    a.stage([{"update_id": 21, "message": {"text": "/start"}}, {"update_id": 22, "message": {"text": "hello"}}])
    assert a.cursor() == 23
    assert [u["update_id"] for u in TelegramInbox("bot-A").due()] == [21, 22]
    assert TelegramInbox("bot-B").due() == []
    a.complete(21)
    assert [u["update_id"] for u in TelegramInbox("bot-A").due()] == [22]
    assert a.pending_count() == 1


def test_batch_rollback_never_advances_cursor(db):
    a = TelegramInbox("bot")
    with pytest.raises(ValueError):
        a.stage([{"update_id": 7}, {"no_update_id": True}])
    assert a.cursor() is None
    assert a.pending_count() == 0


def test_failure_kept_durable_and_recovers_after_retry(db, monkeypatch):
    import runtime.platform.telegram_inbox as mod
    clock = [100.0]
    monkeypatch.setattr(mod.time, "time", lambda: clock[0])
    a = TelegramInbox("bot")
    a.stage([{"update_id": 9}])
    a.failed(9, RuntimeError("sensitive credentials must not persist"))
    assert a.pending_count() == 1
    assert a.due() == []
    clock[0] = 101.0
    assert a.due() == [{"update_id": 9}]
    a.complete(9)
    assert TelegramInbox("bot").pending_count() == 0


class StopPolling(BaseException):
    pass


def test_unconfirmed_outcome_is_not_dropped_on_poll_and_recovers(db, monkeypatch):
    import runtime.platform.telegram_inbox as mod
    monkeypatch.setattr(lp, "_validate_startup", lambda token: None)
    monkeypatch.setattr(lp, "_start_health_if_enabled", lambda log: None)
    monkeypatch.setattr(lp, "_append_event", lambda *a, **kw: None)
    monkeypatch.setattr(lp.time, "sleep", lambda delay: None)
    seen = []
    def execute(**kw):
        seen.append(kw["update"]["update_id"])
        return SimpleNamespace(ok=False)
    monkeypatch.setattr(lp, "_execute_update", execute)
    calls = []
    def poll(method, url, payload=None, *, timeout_s=30):
        calls.append(dict(payload or {}))
        if len(calls) == 2:
            raise StopPolling()
        return SimpleNamespace(json={"ok": True, "result": [{"update_id": 42}]})
    monkeypatch.setattr(lp, "_http_json", poll)
    with pytest.raises(StopPolling):
        lp._run_longpoll(token="bot", core=None, executor=None, event_log=None)
    assert seen == [42]
    assert TelegramInbox("bot").pending_count() == 1
    assert calls[1]["offset"] == 43
    monkeypatch.setattr(lp, "_execute_update", lambda **kw: SimpleNamespace(ok=True))
    recovered = TelegramInbox("bot")
    # The original backoff has passed after the simulated clock moves.
    monkeypatch.setattr(mod.time, "time", lambda: 10**12)
    for update in recovered.due():
        outcome = lp._execute_update(core=None, executor=None, event_log=None, update=update, transport="longpoll")
        if outcome.ok:
            recovered.complete(update["update_id"])
    assert recovered.pending_count() == 0

def test_canonical_execution_returns_outcome(monkeypatch):
    from contextlib import contextmanager

    outcome = SimpleNamespace(ok=False, decision_id="d-1")
    state = SimpleNamespace(tenant_id="tenant-a", user_id="user-a", session={"messaging_chat_id": "chat-a"})
    scopes = []

    @contextmanager
    def record_verified_ingress(**identity):
        scopes.append(identity)
        yield

    monkeypatch.setattr(lp, "_world_state_from_update", lambda *a, **kw: state)
    monkeypatch.setattr(lp, "verified_inbound_reply_scope", record_verified_ingress)
    monkeypatch.setattr(lp, "execute_runtime_decision", lambda **kw: outcome)
    monkeypatch.setattr(lp, "_append_event", lambda *a, **kw: None)
    assert lp._execute_update(core=None, executor=None, event_log=None, update={"update_id": 17}, transport="longpoll") is outcome
    assert scopes == [{"tenant_id": "tenant-a", "channel": "telegram", "user_id": "user-a", "update_id": 17, "chat_id": "chat-a", "bot_id": "primary"}]


def test_diagnostic_failure_does_not_abort_delivery():
    log = SimpleNamespace(append=lambda event: (_ for _ in ()).throw(OSError("log unavailable")))
    lp._append_event(log, event_type="telegram_test", payload={"update_id": 17})


def _proposed_actions(path: str) -> set[str]:
    tree = ast.parse((Path(__file__).resolve().parents[3] / path).read_text(encoding="utf-8"))
    actions = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "propose" and node.args:
            if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                actions.add(node.args[0].value)
    return actions


def test_autopilot_launch_never_issues_unsigned_composite_plan():
    actions = _proposed_actions("core/policies/telegram/handlers/autopilot_parts/flow_launch.py")
    assert "execute_plan@v1" not in actions
    assert "set_user_setting@v1" in actions


def test_profit_sprint_callbacks_never_issue_unsigned_composite_plan():
    actions = _proposed_actions("core/policies/telegram/handlers/autopilot_parts/flow.py")
    assert "execute_plan@v1" not in actions
    assert "set_user_setting@v1" in actions
    assert "profit_sprint_onboarding_lead_source@v1" in actions


def test_production_guard_still_rejects_non_noop_inline_plan():
    from runtime.enforcement.action_contracts import validate_execute_plan_payload

    with pytest.raises(RuntimeError, match="EXECUTE_PLAN_STEP_REQUIRES_SEPARATE_DECISION_ENVELOPE"):
        validate_execute_plan_payload( action="execute_plan@v1", payload={"steps": [{"action": "send_message@v1", "action_schema_version": 1}]},
            schemas=object(),
        )




def test_retry_limit_dead_letters_without_deleting_and_allows_explicit_requeue( monkeypatch, tmp_path, ):
    db_path = tmp_path / "delivery_state.db"
    monkeypatch.setenv("DELIVERY_STATE_DB_PATH", str(db_path))
    inbox = TelegramInbox("test-token")
    update = { "update_id": 42, "callback_query": { "id": "callback-42", "data": "cp:section:sales", }, }

    assert inbox.stage([update]) == 43
    assert inbox.backlog_counts() == {"pending": 1, "dead_letter": 0}
    assert inbox.failed(42, ValueError("schema"), max_attempts=2) == "pending"
    assert inbox.failed(42, ValueError("schema"), max_attempts=2) == "dead_letter"
    assert inbox.backlog_counts() == {"pending": 0, "dead_letter": 1}
    assert inbox.due() == []

    with sqlite3.connect(str(db_path)) as db:
        row = db.execute( "SELECT status,payload FROM telegram_ingress_inbox WHERE bot_scope=? AND update_id=?", (inbox.scope, 42), ).fetchone()
    assert row is not None
    assert row[0] == "dead_letter"
    assert json.loads(row[1]) == update

    assert inbox.requeue_dead_letter(42) is True
    assert inbox.requeue_dead_letter(42) is False
    assert inbox.backlog_counts() == {"pending": 1, "dead_letter": 0}
    assert inbox.due() == [update]
    inbox.complete(42)
    with sqlite3.connect(str(db_path)) as db:
        row = db.execute( "SELECT status,payload FROM telegram_ingress_inbox WHERE bot_scope=? AND update_id=?", (inbox.scope, 42), ).fetchone()
    assert row is not None
    assert row[0] == "completed"
    assert json.loads(row[1]) == update

def test_terminal_ambiguous_effect_is_dead_lettered_immediately_without_dropping_payload(db):
    from runtime.platform.telegram_inbox import TelegramTerminalOutcome

    inbox = TelegramInbox("bot")
    update = {"update_id": 101, "callback_query": {"id": "cb", "data": "cp:section:sales"}}
    inbox.stage([update])
    assert inbox.failed(101, TelegramTerminalOutcome("reconciliation_required")) == "dead_letter"
    assert inbox.backlog_counts() == {"pending": 0, "dead_letter": 1}
    with sqlite3.connect(str(db)) as conn:
        row = conn.execute(
            "SELECT payload,last_error,attempts FROM telegram_ingress_inbox WHERE bot_scope=? AND update_id=?",
            (inbox.scope, 101),
        ).fetchone()
    assert json.loads(row[0]) == update
    assert row[1] == "TelegramTerminalOutcome"
    assert row[2] == 1
    assert inbox.requeue_dead_letter(101) is True
    assert inbox.due() == [update]


def test_terminal_executor_rejection_is_reconciled_not_retried_indefinitely(db, monkeypatch):
    monkeypatch.setattr(lp, "_validate_startup", lambda token: None)
    monkeypatch.setattr(lp, "_start_health_if_enabled", lambda log: None)
    monkeypatch.setattr(lp, "_append_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(lp.time, "sleep", lambda delay: None)
    monkeypatch.setattr(lp, "_execute_update", lambda **kwargs: SimpleNamespace(
        ok=False, output={"idempotency_resolution": "rejected_terminal_failed"}
    ))
    polls = []

    def poll(method, url, payload=None, *, timeout_s=30):
        polls.append(dict(payload or {}))
        if len(polls) > 1:
            raise StopPolling()
        return SimpleNamespace(json={"ok": True, "result": [{"update_id": 102}]})

    monkeypatch.setattr(lp, "_http_json", poll)
    with pytest.raises(StopPolling):
        lp._run_longpoll(token="bot", core=None, executor=None, event_log=None)
    inbox = TelegramInbox("bot")
    assert inbox.backlog_counts() == {"pending": 0, "dead_letter": 1}


def test_telegram_start_diagnostics_split_normalize_hydration_and_execution(monkeypatch):
    from contextlib import nullcontext

    events = []
    clocks = iter((0.0, 0.010, 0.022, 2.080))
    state = SimpleNamespace(tenant_id="tenant-a", user_id="user-a", session={"messaging_chat_id": "chat-a"})
    result = SimpleNamespace(ok=True, decision_id="decision-a")
    monkeypatch.setattr(lp.time, "monotonic", lambda: next(clocks))
    monkeypatch.setattr(lp, "_world_state_from_update", lambda *args, **kwargs: state)
    monkeypatch.setattr(lp, "verified_inbound_reply_scope", lambda **kwargs: nullcontext())
    monkeypatch.setattr(lp, "execute_runtime_decision", lambda **kwargs: result)
    monkeypatch.setattr(lp, "_append_event", lambda *args, **kwargs: events.append(kwargs))
    assert lp._execute_update(core=object(), executor=object(), event_log=None,
                              update={"update_id": 43}, transport="longpoll") is result
    event = events[-1]
    assert event["event_type"] == "telegram_update_executed"
    metrics = event["payload"]
    assert metrics["normalized_ms"] == 10
    assert metrics["hydrated_ms"] == 12
    assert metrics["execution_ms"] == 2058
    assert metrics["total_ms"] == 2080
    assert "user_id" not in metrics
    assert "chat_id" not in metrics
    assert "token" not in metrics


def test_exhausted_action_budget_replies_through_same_canonical_gateway(monkeypatch):
    """The blocked mutation never reaches Executor; a separately gated reply does."""
    from contextlib import contextmanager
    from dataclasses import make_dataclass

    State = make_dataclass("State", [("tenant_id", str), ("user_id", str), ("session", dict)])
    state = State("tenant-one", "owner-one", {"chat_id": "4001", "callback_query_id": "cb-1"})
    issuer, executor = object(), object()
    calls, scopes, events = [], [], []

    @contextmanager
    def inbound_scope(**identity):
        scopes.append(identity)
        yield

    def execute(**kwargs):
        assert kwargs["issuer"] is issuer and kwargs["executor"] is executor
        calls.append(kwargs["state"])
        if len(calls) == 1:
            raise RuntimeError("DECISION_BLOCKED:action_budget_exceeded")
        assert kwargs["state"].session["action_budget_denial_notice"] is True
        return SimpleNamespace(ok=True, decision_id="refusal-1")

    monkeypatch.setattr(lp, "_world_state_from_update", lambda *a, **kw: state)
    monkeypatch.setattr(lp, "verified_inbound_reply_scope", inbound_scope)
    monkeypatch.setattr(lp, "execute_runtime_decision", execute)
    monkeypatch.setattr(lp, "_append_event", lambda log, *, event_type, payload: events.append((event_type, payload)))
    outcome = lp._execute_update(
        core=issuer, executor=executor, event_log=None,
        update={"update_id": 42, "callback_query": {"id": "cb-1"}}, transport="longpoll")
    assert outcome.ok
    assert len(calls) == 2
    assert calls[0].session.get("action_budget_denial_notice") is None
    assert scopes == [{"tenant_id": "tenant-one", "channel": "telegram", "user_id": "owner-one",
                       "update_id": 42, "chat_id": "4001", "bot_id": "primary"}]
    assert events[-1][0] == "telegram_update_executed"
    assert events[-1][1]["ok"] is True


@pytest.mark.parametrize("reason", [
    "DECISION_BLOCKED:missing_tenant",
    "DECISION_BLOCKED:action_budget_invalid_cost",
    "DECISION_BLOCKED:action_budget_idempotency_conflict",
    "DECISION_BLOCKED:action_safety_gate_error",
])
def test_budget_refusal_never_masks_unrelated_safety_failure(monkeypatch, reason):
    from dataclasses import make_dataclass
    State = make_dataclass("State", [("tenant_id", str), ("user_id", str), ("session", dict)])
    monkeypatch.setattr(lp, "_world_state_from_update", lambda *a, **kw: State("t", "u", {}))
    calls = []
    def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError(reason)
    monkeypatch.setattr(lp, "execute_runtime_decision", fail)
    with pytest.raises(RuntimeError, match=reason):
        lp._execute_update(core=None, executor=None, event_log=None,
                           update={"update_id": 17}, transport="longpoll")
    assert len(calls) == 1


def test_failed_budget_notice_is_not_reported_as_completed(monkeypatch):
    from dataclasses import make_dataclass
    State = make_dataclass("State", [("tenant_id", str), ("user_id", str), ("session", dict)])
    monkeypatch.setattr(lp, "_world_state_from_update", lambda *a, **kw: State("t", "u", {}))
    calls = []
    def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("DECISION_BLOCKED:action_budget_exceeded" if len(calls) == 1
                           else "telegram_update_outcome_unconfirmed")
    monkeypatch.setattr(lp, "execute_runtime_decision", fail)
    with pytest.raises(RuntimeError, match="telegram_update_outcome_unconfirmed"):
        lp._execute_update(core=None, executor=None, event_log=None,
                           update={"update_id": 17}, transport="longpoll")
    assert len(calls) == 2


def test_budget_refusal_policy_is_single_zero_cost_action_for_owner(monkeypatch):
    from dataclasses import replace

    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from core.safety.controls.action_budget.guard import ActionBudgetGuard
    from core.safety.controls.action_budget.ledger import InMemoryActionBudgetLedger
    from core.safety.controls.action_budget.models import ActionBudget
    from core.safety.controls.action_context import SafetyActionContext
    from core.safety.controls.control_result import ControlStatus

    monkeypatch.setattr(lp, "_configured_telegram_tenant_id", lambda: "tenant-one")
    state = lp._world_state_from_update({"update_id": 42, "callback_query": {
        "id": "cb-1", "from": {"id": 4001}, "data": "cp:section:partners",
        "message": {"message_id": 4, "chat": {"id": 4001}, "date": 1700000000},
    }})
    state = replace(state, session={**state.session, "action_budget_denial_notice": True})
    proposals = UnifiedTelegramPolicyV3().propose_many(state)
    assert len(proposals) == 1
    proposal = proposals[0]
    assert proposal.action == "send_message@v1"
    assert proposal.payload["callback_query_id"] == "cb-1"
    assert "не выполнено" in proposal.payload["text"]
    assert not proposal.payload.get("track_event_type")
    ledger = InMemoryActionBudgetLedger()
    ledger.record("tenant-one", estimated_cost=1.0)
    guard = ActionBudgetGuard(ledger, ActionBudget(max_cost=1.0, max_actions=1))
    payload = {**proposal.payload, "tenant_id": "tenant-one"}
    verdict = guard.evaluate(SafetyActionContext(proposal.action, "tenant-one", "4001", payload))
    assert verdict.status == ControlStatus.ALLOW
    assert ledger.snapshot("tenant-one") == (1.0, 1)


def test_customer_bot_exhausted_budget_uses_same_verified_owner_reply_path(monkeypatch):
    from contextlib import contextmanager
    from dataclasses import make_dataclass

    State = make_dataclass("State", [("tenant_id", str), ("user_id", str), ("session", dict)])
    state = State("tenant-two", "visitor", {"chat_id": "visitor", "customer_bot": {"bot_id": "777"}})
    route = SimpleNamespace(external_bot_id="777", tenant_id="tenant-two")
    scopes, calls, events = [], [], []

    @contextmanager
    def scope(**identity):
        scopes.append(identity)
        yield

    def emulate_canonical_decision(**kwargs):
        calls.append(kwargs["state"])
        if len(calls) == 1:
            raise RuntimeError("DECISION_BLOCKED:action_budget_exceeded")
        assert kwargs["state"].session["action_budget_denial_notice"] is True
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(lp, "_world_state_from_update", lambda *args, **kw: state)
    monkeypatch.setattr(lp, "verified_inbound_reply_scope", scope)
    monkeypatch.setattr(lp, "execute_runtime_decision", emulate_canonical_decision)
    monkeypatch.setattr(lp, "_append_event", lambda _log, *, event_type, payload:
                        events.append((event_type, payload)))

    dispatch = lp._customer_dispatch(core=object(), executor=object(), event_log=None)
    dispatch({"update_id": 19}, route)
    assert len(calls) == 2
    assert scopes == [{"tenant_id": "tenant-two", "channel": "telegram", "user_id": "visitor",
                       "update_id": 19, "chat_id": "visitor", "bot_id": "777"}]
    assert events[-1] == ("customer_bot_update_executed", {
        "bot_id": "777", "update_id": 19, "ok": True,
    })


def test_all_canonical_action_handler_refs_bind_real_owner_functions():
    """No green UI/schema test may hide a missing canonical executor owner."""
    import importlib

    from runtime.boot.actions_registry import INLINE_ALLOWLIST, SPECS

    assert SPECS
    checked = 0
    for action, spec in SPECS.items():
        module, sep, name = spec.handler_ref.partition(":")
        assert sep and module and name, (action, spec.handler_ref)
        if name == "inline":
            assert action in INLINE_ALLOWLIST, action
            continue
        target = importlib.import_module(module)
        for part in name.split("."):
            target = getattr(target, part)
        assert callable(target), (action, spec.handler_ref)
        checked += 1
    assert checked >= 50
    assert SPECS["execute_plan@v1"].handler_ref.endswith("ActionHandlerRegistry.dispatch")


def test_visible_telegram_callbacks_in_both_product_scopes_are_owned_by_real_handlers(monkeypatch):
    from dataclasses import replace

    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.boot.actions_registry import SPECS
    from tests.business_critical.test_telegram_full_button_contract import (
        _callbacks,
        _owner_update,
        _verified_owner_state,
    )

    monkeypatch.setattr(lp, "_configured_telegram_tenant_id", lambda: "tenant-one")
    from core.ux.keyboards.admin import kb_staff_menu

    callbacks = set(_callbacks())
    audio_callbacks = {button["callback_data"] for row in kb_staff_menu(audio_course=True)["inline_keyboard"]
                       for button in row}
    # ClientPlatform replaces three audio-only entries with one business KPI.
    assert len(callbacks) == 74
    assert "admin:kpi" in callbacks
    assert audio_callbacks - callbacks == {"admin:demo:brief", "admin:demo:full", "admin:state:last"}
    assert len(callbacks | audio_callbacks) == 77
    for callback in sorted(callbacks | audio_callbacks):
        state = _verified_owner_state(_owner_update(callback))
        state = replace(state, user={**state.user, "roles": ["admin"]})
        proposal = UnifiedTelegramPolicyV3(admin_user_ids=("4001",)).propose(state)
        assert proposal.action in SPECS, callback
        assert SPECS[proposal.action].handler_ref, (callback, proposal.action)
