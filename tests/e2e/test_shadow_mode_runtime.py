from __future__ import annotations

from types import SimpleNamespace
from threading import Event, Lock
import time

import pytest

import application.decision_runtime.run as decision_run
from config.staged_rollout_policy import StagedRolloutPolicy
from core.events.event_types import (
    SHADOW_DECISION_EVALUATED,
    SHADOW_OUTCOME_ATTRIBUTED,
    SHADOW_PRODUCTION_OUTCOME_OBSERVED,
    is_known,
)
from core.policies.selector import PolicySelector
from core.policies.shadow import ShadowDecisionLedger, ShadowEvaluator
from core.policies.staged_rollout import RolloutGuard, RolloutStage, StagedRollout
from core.reward.reward_engine import RewardEngine
from kernel.world_state import WorldStateV1
from runtime._internal.effects_actions import policy_actions


class MemoryEvents:
    tenant_id = "t-1"

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def emit(self, *, event_type, source, user_id, payload, decision_id=None, correlation_id=None, **_kwargs):
        row = {
            "event_type": event_type,
            "source": source,
            "user_id": user_id,
            "payload": dict(payload),
            "decision_id": decision_id,
            "correlation_id": correlation_id,
        }
        self.rows.append(row)
        return row

    def get_events(self, decision_id, event_type):
        return [row for row in self.rows if row["decision_id"] == decision_id and row["event_type"] == event_type]

    def iter_events(self):
        return iter(self.rows)

    def has_event(self, decision_id, event_type):
        return bool(self.get_events(decision_id, event_type))


class Schemas:
    def validate(self, action, payload):
        if action == "invalid@v1":
            raise ValueError("invalid")
        return 1


class Candidate:
    __module__ = "core.policies.shadow_candidate_fixture"
    id = "candidate@v2"

    def __init__(self, *, action="send_message@v1") -> None:
        self.action = action

    def propose(self, state):
        state["mutated"] = True
        return SimpleNamespace(
            action=self.action,
            payload={"expected_reward": 2.0, "expected_cost": 3.0, "risk_score": 0.1},
        )


def envelope(*, action="noop@v1", decision_id="d-1"):
    return SimpleNamespace(
        decision=SimpleNamespace(
            decision_id=decision_id,
            correlation_id="c-1",
            policy_id="active@v1",
            action=action,
            payload={"tenant_id": "t-1", "actor_id": "u-1", "expected_cost": 1.0, "amount": 100.0},
            issued_at_ms=0,
            snapshot_id="s-1",
        )
    )


def test_shadow_observation_uses_copy_and_never_describes_an_effect() -> None:
    events = MemoryEvents()
    evaluator = ShadowEvaluator(ShadowDecisionLedger(events), Schemas())
    state = {"value": 1}

    row = evaluator.observe(state, envelope(), Candidate())

    assert state == {"value": 1}
    assert row["candidate_action"] == "send_message@v1"
    assert row["candidate_payload_hash"]
    assert row["simulation"] is True
    assert row["observe_only"] is True
    assert row["writes_outbox"] is False
    assert row["external_effect"] is False
    assert events.rows[0]["event_type"] == SHADOW_DECISION_EVALUATED


def test_shadow_context_mismatch_is_evidence_and_candidate_is_not_run() -> None:
    events = MemoryEvents()
    evaluator = ShadowEvaluator(ShadowDecisionLedger(events), Schemas())
    candidate = Candidate()
    candidate.propose = lambda _state: (_ for _ in ()).throw(AssertionError("candidate must not run"))
    env = envelope()
    env.decision.state_hash = "different-production-state"

    row = evaluator.observe({"value": 1}, env, candidate)

    assert row["status"] == "invalid"
    assert row["context_match"] is False
    assert row["context_error"] == "state_hash_mismatch"
    assert row["candidate_action"] == ""
    assert evaluator.metrics()["critical_violations"] == 1


def test_shadow_validates_the_same_normalized_payload_as_production() -> None:
    class TenantSchema:
        def validate(self, _action, payload):
            if payload.get("tenant_id") != "t-1": raise ValueError("missing tenant")
    row = ShadowEvaluator(ShadowDecisionLedger(MemoryEvents()), TenantSchema()).observe({}, envelope(), Candidate())
    assert row["status"] == "evaluated" and "schema_error" not in row


def test_shadow_failures_are_evidence_not_production_failures() -> None:
    events = MemoryEvents()
    evaluator = ShadowEvaluator(ShadowDecisionLedger(events), Schemas())
    row = evaluator.observe({}, envelope(), Candidate(action="invalid@v1"))
    assert row["schema_error"] == "ValueError"
    assert row["status"] == "invalid"

    class BrokenEvents(MemoryEvents):
        def emit(self, **_kwargs):
            raise OSError("storage unavailable")

    row = ShadowEvaluator(ShadowDecisionLedger(BrokenEvents()), Schemas()).observe({}, envelope(), Candidate())
    assert row["status"] == "evaluated"


def _shadow_state(*, nested_value: int = 1) -> WorldStateV1:
    return WorldStateV1(
        schema_version=1,
        user={"user_id": "u-1"},
        session={},
        product={"business_id": "b-1"},
        economy={},
        timestamp_ms=1,
        tenant_id="t-1",
        meta={"nested": {"value": nested_value}},
        user_id="u-1",
    )


def test_shadow_dispatch_is_bounded_and_never_delays_production() -> None:
    from core.ai.decision_core import DecisionCore

    started, release, finished = Event(), Event(), Event()
    core = DecisionCore.__new__(DecisionCore)
    core._shadow_busy = Lock()
    core._shadow_observer = object()
    core.observe_shadow = lambda **_kwargs: (started.set(), release.wait(1.0), finished.set())
    before = time.perf_counter()
    assert core.dispatch_shadow(
        state_snapshot_bytes=_shadow_state().canonical_bytes(),
        production_envelope=envelope(),
        production_policy_id="active@v1",
    ) is True
    assert time.perf_counter() - before < 0.1 and started.wait(0.2)
    assert core.dispatch_shadow(
        state_snapshot_bytes=_shadow_state().canonical_bytes(),
        production_envelope=envelope(),
        production_policy_id="active@v1",
    ) is False
    release.set()
    assert finished.wait(0.2)


def test_shadow_state_decode_runs_off_the_production_request_path(monkeypatch) -> None:
    import core.ai.decision_core as decision_core_module
    from core.ai.decision_core import DecisionCore

    entered, release, finished = Event(), Event(), Event()

    def delayed_decode(_raw):
        entered.set()
        release.wait(1.0)
        return _shadow_state()

    monkeypatch.setattr(
        decision_core_module,
        "world_state_from_canonical_bytes",
        delayed_decode,
    )
    core = DecisionCore.__new__(DecisionCore)
    core._shadow_busy = Lock()
    core._shadow_observer = object()
    core.observe_shadow = lambda **_kwargs: finished.set()

    before = time.perf_counter()
    assert core.dispatch_shadow(
        state_snapshot_bytes=b"already-produced-immutable-snapshot",
        production_envelope=envelope(),
        production_policy_id="active@v1",
    ) is True
    assert time.perf_counter() - before < 0.1
    assert entered.wait(0.2)
    release.set()
    assert finished.wait(0.2)


def test_shadow_dispatch_freezes_state_and_envelope_before_background_thread() -> None:
    from core.ai.decision_core import DecisionCore

    entered, release, finished = Event(), Event(), Event()
    seen = {}
    state = _shadow_state()
    state_bytes = state.canonical_bytes()
    production = envelope()
    core = DecisionCore.__new__(DecisionCore)
    core._shadow_busy = Lock()
    core._shadow_observer = object()

    def observe_shadow(**kwargs):
        entered.set()
        release.wait(1.0)
        seen["state"] = kwargs["state"]
        seen["payload"] = kwargs["production_envelope"].decision.payload
        finished.set()

    core.observe_shadow = observe_shadow
    assert core.dispatch_shadow(
        state_snapshot_bytes=state_bytes,
        production_envelope=production,
        production_policy_id="active@v1",
    ) is True
    assert entered.wait(0.2)

    state.meta["nested"]["value"] = 99
    production.decision.payload["amount"] = 999.0
    release.set()

    assert finished.wait(0.2)
    assert seen["state"].meta["nested"]["value"] == 1
    assert seen["payload"]["amount"] == 100.0


def test_outcome_attribution_is_explicit_and_event_backed() -> None:
    events = MemoryEvents()
    evaluator = ShadowEvaluator(ShadowDecisionLedger(events), Schemas())
    evaluator.observe({}, envelope(), Candidate())
    production = evaluator.record_production_outcome("d-1", actual_reward=1.0)
    before = evaluator.metrics()
    outcome = evaluator.attribute_counterfactual(
        "d-1", candidate_reward=1.5, evaluator_id="causal-replay@v1", evidence_ref="replay:1"
    )
    metrics = evaluator.metrics()

    assert production["counterfactual"] is False
    assert before["production_outcome_count"] == 1
    assert before["outcome_count"] == 0
    assert outcome["regret"] == 0.0
    assert outcome["counterfactual"] is True
    assert events.rows[-1]["event_type"] == SHADOW_OUTCOME_ATTRIBUTED
    assert metrics["decision_count"] == 1
    assert metrics["production_outcome_count"] == 1
    assert metrics["outcome_count"] == 1
    assert metrics["critical_violations"] == 0
    assert metrics["average_cost_increase"] == 2.0
    assert is_known(SHADOW_DECISION_EVALUATED)
    assert is_known(SHADOW_PRODUCTION_OUTCOME_OBSERVED)
    assert is_known(SHADOW_OUTCOME_ATTRIBUTED)
    events2 = MemoryEvents(); evaluator2 = ShadowEvaluator(ShadowDecisionLedger(events2), Schemas())
    evaluator2.observe({}, envelope(decision_id="d-2"), Candidate()); evaluator2.record_production_outcome("d-2", 2.0)
    assert evaluator2.attribute_counterfactual("d-2", 1.0, evaluator_id="causal@v1", evidence_ref="replay:2")["regret"] == 1.0


def test_promotion_gate_is_fail_closed_and_requires_outcomes() -> None:
    policy = StagedRolloutPolicy(
        min_shadow_decisions=2,
        min_production_outcomes=2,
        min_outcome_observations=2,
        max_disagreement_rate=0.5,
        max_average_cost_increase=1.0,
        max_average_regret=0.1,
        max_p95_latency_ms=50.0,
    )
    good = {
        "decision_count": 2,
        "production_outcome_count": 2,
        "outcome_count": 2,
        "error_rate": 0.0,
        "disagreement_rate": 0.5,
        "critical_violations": 0,
        "average_cost_increase": 1.0,
        "average_regret": 0.1,
        "p95_latency_ms": 50.0,
    }
    assert RolloutGuard.allow_promotion(good, policy=policy) is True
    assert RolloutGuard.allow_promotion({**good, "critical_violations": 1}, policy=policy) is False
    assert RolloutGuard.allow_promotion({}, policy=policy) is False
    runner = SimpleNamespace(run=lambda *_args: good)
    assert StagedRollout(runner, policy).evaluate(has_offline_candidate=True, policy=object(), live_stream=()) is RolloutStage.PROD
    assert StagedRollout(runner, policy).evaluate(has_offline_candidate=False, policy=object(), live_stream=()) is RolloutStage.OFFLINE


def test_policy_selector_exposes_configured_candidate_only_beside_active() -> None:
    candidate = Candidate()
    registry = SimpleNamespace(rollout_config=lambda: (candidate.id, 0), maybe_get=lambda policy_id: candidate if policy_id == candidate.id else None)
    selector = PolicySelector.__new__(PolicySelector)
    selector._registry = registry
    assert selector.resolve_shadow_policy({}, production_policy_id="active@v1") is candidate
    assert selector.resolve_shadow_policy({}, production_policy_id=candidate.id) is None
    selector._registry = SimpleNamespace(rollout_config=lambda: (candidate.id, 10), maybe_get=lambda _policy_id: candidate)
    assert selector.resolve_shadow_policy({}, production_policy_id="active@v1") is None


def test_reward_engine_records_only_the_real_production_outcome() -> None:
    events = MemoryEvents()
    events.emit(
        event_type=SHADOW_DECISION_EVALUATED,
        source="shadow_mode",
        user_id="u-1",
        decision_id="d-1",
        correlation_id="c-1",
        payload={"production_action": "capture_payment@v1", "candidate_action": "noop@v1", "candidate_expected_reward": 2.0},
    )
    events.emit(
        event_type="payment_captured",
        source="test",
        user_id="u-1",
        decision_id="d-1",
        correlation_id="c-1",
        payload={"ok": True},
    )
    reward = RewardEngine(event_log=events).observe(envelope(action="capture_payment@v1"), {"amount": 100.0})
    assert reward == 1.0
    observed = events.get_events("d-1", SHADOW_PRODUCTION_OUTCOME_OBSERVED)
    assert observed[0]["payload"]["actual_reward"] == 1.0
    assert events.get_events("d-1", SHADOW_OUTCOME_ATTRIBUTED) == []


class RuntimePolicyRegistry:
    def __init__(self) -> None:
        self.calls = []

    def snapshot_runtime_state(self):
        return tuple(self.calls)

    def restore_runtime_state(self, snapshot):
        self.calls = list(snapshot)

    def set_rollout(self, **kwargs):
        self.calls.append(dict(kwargs))


class PolicyEffects(policy_actions.PolicyEffectsMixin):
    def __init__(self) -> None:
        self.event_log = MemoryEvents()
        self.policy_registry = RuntimePolicyRegistry()


def test_sealed_deploy_effect_requires_shadow_evidence(monkeypatch) -> None:
    monkeypatch.setattr(policy_actions, "assert_called_from_executor", lambda: None)
    effects = PolicyEffects()
    effects.deploy_policy(decision_id="d-shadow", correlation_id="c-shadow", tenant_id="t-1", candidate_policy_id="candidate@v2", rollout_pct=0)
    assert effects.policy_registry.calls[-1]["rollout_pct"] == 0
    with pytest.raises(RuntimeError, match="SHADOW_PROMOTION_BLOCKED"):
        effects.deploy_policy(decision_id="d-canary", correlation_id="c-canary", tenant_id="t-1", candidate_policy_id="candidate@v2", rollout_pct=10)

    seen = {}
    monkeypatch.setattr(policy_actions.RolloutGuard, "allow_promotion", lambda metrics: seen.update(metrics) or True)
    effects.deploy_policy(decision_id="d-canary", correlation_id="c-canary", tenant_id="t-1", candidate_policy_id="candidate@v2", rollout_pct=10)
    assert effects.policy_registry.calls[-1]["rollout_pct"] == 10
    assert seen["decision_count"] == 0


class FakeSpan:
    def __init__(self, **_kwargs):
        self.extra = {}
        self._t0_ns = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_canonical_decision_run_invokes_shadow_on_enriched_constrained_state(monkeypatch) -> None:
    production = SimpleNamespace(id="active@v1")
    selected = SimpleNamespace(action="noop@v1", payload={})
    built_envelope = envelope()
    observed = {}
    core = SimpleNamespace(
        _world_model=object(),
        _issuer_id="issuer",
        _events=MemoryEvents(),
        _schemas=Schemas(),
        _keyring=object(),
        _ttl_ms=1,
        _archive=None,
        _snapshots=SimpleNamespace(put=lambda *_args: None),
        _selector=object(),
        dispatch_shadow=lambda **kwargs: observed.update(kwargs),
    )
    monkeypatch.setattr(decision_run, "Span", FakeSpan)
    monkeypatch.setattr(decision_run, "enrich_state_with_world_model", lambda **_kwargs: {"stage": "enriched"})
    monkeypatch.setattr(decision_run, "build_trace", lambda **_kwargs: ("u-1", SimpleNamespace(), {}))
    monkeypatch.setattr(decision_run, "apply_state_constraints", lambda **_kwargs: {"stage": "constrained"})
    monkeypatch.setattr(decision_run, "select_and_propose", lambda **_kwargs: (production, selected))
    monkeypatch.setattr(decision_run, "_emit_router_sla", lambda **_kwargs: None)
    monkeypatch.setattr(decision_run, "extract_product_metadata", lambda _state: ({}, "", "", ""))
    monkeypatch.setattr(decision_run, "extract_tenant_id", lambda _state: "t-1")
    monkeypatch.setattr(decision_run, "extract_actor_id", lambda _state: "u-1")
    monkeypatch.setattr(decision_run, "build_payload", lambda **_kwargs: ({}, {}))
    monkeypatch.setattr(decision_run, "validate_and_gate_action", lambda **_kwargs: 1)
    monkeypatch.setattr(decision_run, "build_envelope", lambda **_kwargs: SimpleNamespace(envelope=built_envelope, decision=built_envelope.decision, state_bytes=b"{}"))
    monkeypatch.setattr(decision_run, "build_archive_envelope", lambda **_kwargs: built_envelope)
    monkeypatch.setattr(decision_run, "archive_envelope_safe", lambda **_kwargs: None)
    monkeypatch.setattr(decision_run, "emit_decision_issued", lambda **_kwargs: None)
    monkeypatch.setattr(decision_run, "emit_world_model_pinned", lambda **_kwargs: None)
    monkeypatch.setattr(decision_run, "emit_trace", lambda **_kwargs: None)

    result = decision_run.run_decision(core=core, state={"stage": "raw"}, envelope_version=1, logger=object())

    assert result is built_envelope
    assert observed["state_snapshot_bytes"] == b"{}"
    assert observed["production_envelope"] is built_envelope
    assert observed["production_policy_id"] == production.id


def test_decision_core_owns_shadow_candidate_resolution() -> None:
    from core.ai.decision_core import DecisionCore

    candidate = Candidate()
    observed = {}
    core = DecisionCore.__new__(DecisionCore)
    core._selector = SimpleNamespace(resolve_shadow_policy=lambda state, production_policy_id: candidate)
    core._shadow_observer = SimpleNamespace(observe=lambda **kwargs: observed.update(kwargs) or kwargs)
    result = core.observe_shadow(state={"x": 1}, production_envelope=envelope(), production_policy_id="active@v1")
    assert result["candidate_policy"] is candidate
    assert observed["state"] == {"x": 1}


def test_shadow_selector_rejects_foreign_policy_object() -> None:
    foreign = SimpleNamespace(id="foreign@v1")
    registry = SimpleNamespace(rollout_config=lambda: (foreign.id, 0), maybe_get=lambda _policy_id: foreign)
    selector = PolicySelector.__new__(PolicySelector)
    selector._registry = registry
    assert selector.resolve_shadow_policy({}, production_policy_id="active@v1") is None


def test_shadow_registration_is_not_canary_activation(monkeypatch) -> None:
    import core.ai.policy_registry as registry_module

    monkeypatch.setattr(registry_module, "assert_called_from_bootstrap", lambda: None)
    monkeypatch.setattr(registry_module, "assert_called_from_runtime_executor", lambda: None)
    registry = registry_module.PolicyRegistry()
    registry.register(SimpleNamespace(id="active@v1"))
    registry.register(SimpleNamespace(id="candidate@v2"))
    registry.set_rollout(candidate_policy_id="candidate@v2", rollout_pct=0)
    assert registry.rollout_config() == ("candidate@v2", 0)
    assert registry.canary_ref() is None


def test_counterfactual_reward_requires_governed_evidence() -> None:
    evaluator = ShadowEvaluator(ShadowDecisionLedger(MemoryEvents()), Schemas())
    evaluator.observe({}, envelope(), Candidate())
    evaluator.record_production_outcome("d-1", 1.0)
    assert evaluator.attribute_counterfactual("d-1", 2.0, evaluator_id="", evidence_ref="replay:1") is None
    assert evaluator.attribute_counterfactual("d-1", 2.0, evaluator_id="causal@v1", evidence_ref="") is None
    assert evaluator.metrics()["outcome_count"] == 0


def test_scheduler_registers_shadow_before_canary(monkeypatch) -> None:
    from runtime.scheduler_parts import deploy_flow
    captured = []
    monkeypatch.setattr(deploy_flow, "build_system_world_state", lambda **kwargs: SimpleNamespace(timestamp_ms=kwargs["now_ms"], safe_mode=False))
    monkeypatch.setattr(deploy_flow, "request_scheduler_decision_execution", lambda **kwargs: captured.append(dict(kwargs["proposal"])) or SimpleNamespace(ok=True, decision_id="d-stage"))
    rollout = SimpleNamespace(calls=[], state=lambda: SimpleNamespace(active_policy_id="active@v1"), begin_rollout=lambda policy_id, pct: rollout.calls.append((policy_id, pct)))
    manager = SimpleNamespace(start_rollout=lambda **kwargs: None)
    core = SimpleNamespace(shadow_rollout_status=lambda _pid: {"registered": False, "promotable": False})
    result = deploy_flow.request_rollout_execution(decision_core=core, executor=object(), policy_rollout_manager=manager, rollout=rollout, auto_deploy_guard=None, best_policy_id="candidate@v2", rollout_pct=10, now_ms=1, rollout_id="r-1", on_cleanup_error_module="test")
    assert result.status == "shadow_registered" and captured == [{"kind": "deploy", "candidate_policy_id": "candidate@v2", "rollout_pct": 0}]
    assert rollout.calls == []

    core.shadow_rollout_status = lambda _pid: {"registered": True, "promotable": False}
    pending = deploy_flow.request_rollout_execution(decision_core=core, executor=object(), policy_rollout_manager=manager, rollout=rollout, auto_deploy_guard=None, best_policy_id="candidate@v2", rollout_pct=10, now_ms=2, rollout_id="r-2", on_cleanup_error_module="test")
    assert pending.status == "shadow_evidence_pending" and len(captured) == 1

    core.shadow_rollout_status = lambda _pid: {"registered": True, "promotable": True}
    promoted = deploy_flow.request_rollout_execution(decision_core=core, executor=object(), policy_rollout_manager=manager, rollout=rollout, auto_deploy_guard=None, best_policy_id="candidate@v2", rollout_pct=10, now_ms=3, rollout_id="r-3", on_cleanup_error_module="test")
    assert promoted.status == "deploy_requested" and captured[-1]["rollout_pct"] == 10
    assert rollout.calls == [("candidate@v2", 10)]


def test_learning_candidates_enter_shadow_at_zero_percent() -> None:
    from core.learning.learning_system import LearningSystem
    learning = LearningSystem(min_samples=1); learning.observe_reward(policy_id="candidate@v2", reward=1.0)
    assert learning.maybe_propose_deployment()["rollout_pct"] == 0


def test_online_evaluation_compatibility_exports_remain_available() -> None:
    from runtime.platform.support.evaluation.online import HoldoutEval, LiveRewardTracking, LiveSafetyEval, ShadowEval
    assert HoldoutEval().evaluate("c", {"holdout_score": 0.5}).metrics["holdout_score"] == 0.5
    assert LiveRewardTracking().track([1.0, 3.0]) == 2.0
    assert LiveSafetyEval().evaluate("c", {"violations": 0.25}).metrics["live_safety"] == 0.75
    assert ShadowEval().evaluate("c", {"shadow_score": 0.4}).metrics["shadow_score"] == 0.4


def test_shadow_dispatch_releases_lock_when_thread_start_fails(monkeypatch) -> None:
    import core.ai.decision_core as decision_core_module
    from core.ai.decision_core import DecisionCore

    def failing_thread(**_kwargs):
        def fail_start():
            raise RuntimeError("native thread unavailable")

        return SimpleNamespace(start=fail_start)

    monkeypatch.setattr(decision_core_module, "Thread", failing_thread)
    core = DecisionCore.__new__(DecisionCore)
    core._shadow_busy = Lock()
    core._shadow_observer = object()

    assert core.dispatch_shadow(
        state_snapshot_bytes=_shadow_state().canonical_bytes(),
        production_envelope=envelope(),
        production_policy_id="active@v1",
    ) is False
    assert core._shadow_busy.acquire(blocking=False) is True
    core._shadow_busy.release()


def test_scheduler_cannot_promote_without_shadow_authority(monkeypatch):
    from runtime.scheduler_parts import deploy_flow

    def unexpected_execution(**kwargs):
        raise AssertionError("missing shadow authority must not execute")

    monkeypatch.setattr(deploy_flow, "request_scheduler_decision_execution", unexpected_execution)
    result = deploy_flow.request_rollout_execution(
        decision_core=object(), executor=object(), policy_rollout_manager=object(),
        rollout=object(), auto_deploy_guard=None, best_policy_id="candidate@v2",
        rollout_pct=10, now_ms=1, rollout_id="r-1", on_cleanup_error_module="test",
    )
    assert result.status == "skip"
    assert result.reason == "shadow_authority_unavailable"


def test_scheduler_rejects_external_shadow_status_and_inconsistent_owner_verdict(monkeypatch):
    import inspect
    from runtime.scheduler_parts import deploy_flow

    assert "shadow_status" not in inspect.signature(deploy_flow.request_rollout_execution).parameters
    def unexpected_execution(**kwargs):
        raise AssertionError("invalid authority verdict must not execute")
    monkeypatch.setattr(deploy_flow, "request_scheduler_decision_execution", unexpected_execution)
    for status in ({"registered": False, "promotable": True}, {"registered": True, "promotable": "true"}, {}):
        result = deploy_flow.request_rollout_execution(
            decision_core=SimpleNamespace(shadow_rollout_status=lambda _pid: status),
            executor=object(), policy_rollout_manager=object(), rollout=object(),
            auto_deploy_guard=None, best_policy_id="candidate@v2", rollout_pct=10,
            now_ms=1, rollout_id="r-1", on_cleanup_error_module="test",
        )
        assert result.status == "skip"
        assert result.reason == "shadow_authority_invalid"


def test_scheduler_respects_zero_rollout_and_existing_autodeploy_owner(monkeypatch):
    from runtime.governance.auto_deploy_guard import AutoDeployGuard
    from runtime.scheduler_parts.deploy_flow import apply_auto_deploy_guard

    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("ENABLE_AUTODEPLOY", "1")
    guard = AutoDeployGuard(max_rollout_pct=5)
    def apply(pct):
        return apply_auto_deploy_guard(auto_deploy_guard=guard, best_policy_id="candidate@v2", rollout_pct=pct, skip_result=lambda reason: reason)
    assert apply(0) == 0
    assert apply(10) == 5
    assert apply(-1) == "autodeploy_guard:invalid_rollout_pct"
    monkeypatch.setenv("ENABLE_AUTODEPLOY", "0")
    assert apply(10) == "autodeploy_guard:autodeploy_disabled"


def test_scheduler_cleans_pending_rollout_on_execution_exception(monkeypatch):
    import pytest
    from runtime.scheduler_parts import deploy_flow

    started, deleted = [], []
    manager = SimpleNamespace(start_rollout=lambda **kwargs: started.append(kwargs),
                              delete_rollout=lambda key: deleted.append(key))
    rollout = SimpleNamespace(state=lambda: SimpleNamespace(active_policy_id="active@v1"))
    def fail(**kwargs):
        raise RuntimeError("execution unavailable")
    monkeypatch.setattr(deploy_flow, "request_scheduler_decision_execution", fail)
    monkeypatch.setattr(deploy_flow, "build_system_world_state", lambda **kwargs: object())
    with pytest.raises(RuntimeError, match="execution unavailable"):
        deploy_flow.request_rollout_execution(
            decision_core=SimpleNamespace(shadow_rollout_status=lambda key: {"registered": True, "promotable": True}),
            executor=object(), policy_rollout_manager=manager, rollout=rollout,
            auto_deploy_guard=None, best_policy_id="candidate@v2", rollout_pct=10,
            now_ms=1, rollout_id="r-1", on_cleanup_error_module="test",
        )
    assert len(started) == 1
    assert deleted == ["r-1"]
