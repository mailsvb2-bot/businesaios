from __future__ import annotations

import json
import time
from pathlib import Path

from contracts.event_store import canonical_business_event_contract
from core.growth.strategy import backlog_store as growth_backlog_store
from core.growth.strategy.contracts import GROWTH_PARTNERSHIP_VISIBILITY_NOTE, GrowthGoalV1
from core.growth.strategy.service import GrowthStrategyService
from core.growth.strategy.signals import build_signals
from core.llm.budget import BudgetCaps, EventStoreDailyTokenBudget
from core.llm.contracts import LLMUsage
from runtime.handler_impl.growth_strategy_generate import _render_plan, _visible_hypotheses
from runtime.llm import AccountedSyncGateway, LLMAgent, LLMAgentConfig
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


class _BudgetMarkedMemoryStore(MemoryEventStore):
    """Test double that opts into the durable LLM budget contract (#560)."""

    supports_durable_llm_budget = True


class _LLMResponse:
    def __init__(self, content: str) -> None:
        self.content = content


class _UnrelatedGrowthLLM:
    def generate_sync(self, _request):
        return _LLMResponse(
            json.dumps(
                [
                    {
                        "stage": "activation",
                        "channel": "telegram",
                        "title": "Existing LLM hypothesis",
                        "mechanism": "Test a shorter activation path with measured conversion evidence.",
                        "expected_impact": "+5% conversion in 14 days",
                        "effort": "low",
                        "risk": "low",
                        "metric": "conversion_lead_to_purchase_pct",
                        "horizon_days": 14,
                        "action_hints": {"type": "messaging_flow"},
                    }
                ]
            )
        )


class _UnsafePartnerLLM:
    def generate_sync(self, _request):
        partner = {
            "stage": "referral",
            "channel": "partnerships",
            "title": "Existing partner idea",
            "mechanism": "Test a partner channel against measurable lead evidence.",
            "expected_impact": "+5% leads in 14 days",
            "effort": "low",
            "risk": "low",
            "metric": "leads",
            "horizon_days": 14,
            "action_hints": {
                "type": "partner_acquisition",
                "executable_actions": ["send"],
                "provider": "vk",
                "contact_target": "somebody",
                "evidence_key": "also_not_authoritative",
            },
        }
        return _LLMResponse(json.dumps([partner, {**partner, "title": "Duplicate partner idea"}]))


class _FullHighScoreLLM:
    def generate_sync(self, _request):
        return _LLMResponse(
            json.dumps(
                [
                    {
                        "stage": "revenue",
                        "channel": "meta_ads",
                        "title": f"High score hypothesis {index}",
                        "mechanism": "Use data from a controlled A/B experiment and attribution evidence to validate the change before rollout.",
                        "expected_impact": "+50% profit in 14 days",
                        "effort": "low",
                        "risk": "low",
                        "metric": "profit_minor",
                        "horizon_days": 14,
                        "action_hints": {},
                    }
                    for index in range(8)
                ]
            )
        )


def test_generate_backlog_fallback_creates_hypotheses(tmp_path: Path):
    db = tmp_path / "events.db"
    with SqliteEventStore(str(db)) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        plan = svc.generate_backlog(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="d1", correlation_id="c1", n=4)
        assert plan.tenant_id == "t1"
        assert len(plan.top_hypotheses) >= 2
        assert all(h.channel != "partnerships" for h in plan.top_hypotheses)
        assert "канал не выбран" in _render_plan(plan)
        channel_review = next(h for h in plan.top_hypotheses if h.action_hints.get("channel_selection_required"))
        assert channel_review.action_hints["advisory_only"] is True
        assert channel_review.action_hints["external_writes"] is False
        # A channel-review advisory must not own an alternate experiment writer.
        assert not hasattr(svc, "create_experiment_from_hypothesis")
        assert not hasattr(growth_backlog_store, "append_experiment")

        backlog = svc.backlog(tenant_id="t1", business_id="business-a", limit=20)
        assert len(backlog) >= 2
        h, s, state = backlog[0]
        assert h.hypothesis_id
        assert state in {"new", "accepted", "rejected", "archived"}
        assert s is None or s.hypothesis_id == h.hypothesis_id


def test_zero_budget_goal_adds_partnership_through_canonical_growth_owner(tmp_path: Path):
    zero_budget_constraints = (
        "бюджет 0",
        "бюджет: 0,00",
        "budget 0",
        "budget: 0",
        "budget = 0",
        "budget=0.00",
    )
    with SqliteEventStore(str(tmp_path / "partner.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        for index, constraint in enumerate(zero_budget_constraints):
            plan = svc.generate_backlog(
                tenant_id="t1",
                business_id="business-a",
                user_id="u1",
                decision_id=f"partner-d{index}",
                correlation_id=f"partner-c{index}",
                goal=GrowthGoalV1(
                    primary_stage="acquisition",
                    horizon_days=14,
                    constraints=(constraint, "цель 300 регистраций"),
                ),
            )
            partners = [h for h in plan.top_hypotheses if h.channel == "partnerships"]
            assert len(partners) == 1
            hints = partners[0].action_hints
            assert hints["intent"] == "partnership_opportunity"
            assert hints["advisory_only"] is True
            assert hints["discovery_mode"] == "read_only"
            assert hints["decision_core_required"] is True
            assert hints["runtime_executor_required"] is True
            assert hints["separate_decision_per_external_contact"] is True
            assert hints["contact_policy_required"] is True
            assert hints["followup_requires_delivery_and_no_reply_evidence"] is True
            assert "type" not in hints
            assert "executable_actions" not in hints

        paid_plan = svc.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="partner-paid",
            correlation_id="partner-paid-c",
            goal=GrowthGoalV1(primary_stage="acquisition", constraints=("budget 0.5",)),
        )
        assert all(h.channel != "partnerships" for h in paid_plan.top_hypotheses)


def test_explicit_partnership_exclusion_overrides_referral_and_zero_budget(tmp_path: Path):
    with SqliteEventStore(str(tmp_path / "partner-excluded.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        goals = (
            GrowthGoalV1(primary_stage="referral", constraints=("no partnerships",)),
            GrowthGoalV1(primary_stage="referral", constraints=("never use partnerships",)),
            GrowthGoalV1(primary_stage="acquisition", constraints=("budget 0", "без партнёров")),
            GrowthGoalV1(primary_stage="acquisition", constraints=("zero paid", "не использовать партнерства")),
        )
        for index, goal in enumerate(goals):
            plan = svc.generate_backlog(
                tenant_id="t1",
                business_id="business-a",
                user_id="u1",
                decision_id=f"excluded-d{index}",
                correlation_id=f"excluded-c{index}",
                goal=goal,
            )
            assert all(h.channel != "partnerships" for h in plan.top_hypotheses)

        llm_plan = GrowthStrategyService(event_store=store, llm=_UnsafePartnerLLM()).generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="excluded-llm-d",
            correlation_id="excluded-llm-c",
            goal=GrowthGoalV1(primary_stage="referral", constraints=("without partnerships",)),
        )
        assert all(h.channel != "partnerships" for h in llm_plan.top_hypotheses)


def test_llm_cannot_drop_relevant_partnership_hypothesis(tmp_path: Path):
    with SqliteEventStore(str(tmp_path / "partner-llm.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=_UnrelatedGrowthLLM())
        plan = svc.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="partner-d2",
            correlation_id="partner-c2",
            goal=GrowthGoalV1(
                primary_stage="referral",
                horizon_days=21,
                constraints=("приоритет — партнёрства",),
            ),
        )
        assert any(h.title == "Existing LLM hypothesis" for h in plan.top_hypotheses)
        partners = [h for h in plan.top_hypotheses if h.channel == "partnerships"]
        assert len(partners) == 1
        assert partners[0].stage == "referral"
        assert partners[0].action_hints["advisory_only"] is True


def test_required_partnership_visibility_is_a_render_projection_not_ranking_override(tmp_path: Path):
    with SqliteEventStore(str(tmp_path / "partner-visible.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=_FullHighScoreLLM())
        plan = svc.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="partner-visible-d",
            correlation_id="partner-visible-c",
            goal=GrowthGoalV1(primary_stage="referral"),
            n=8,
        )
        assert len(plan.top_hypotheses) == 9
        assert sum(h.title.startswith("High score hypothesis") for h in plan.top_hypotheses) == 8
        assert all(h.channel != "partnerships" for h in plan.top_hypotheses[:8])
        assert plan.top_hypotheses[8].channel == "partnerships"
        assert GROWTH_PARTNERSHIP_VISIBILITY_NOTE in plan.notes

        visible = _visible_hypotheses(plan, limit=8)
        assert len(visible) == 8
        assert any(h.channel == "partnerships" for h in visible)
        rendered = _render_plan(plan, limit=8)
        assert "[referral/partnerships]" in rendered
        assert "High score hypothesis 0" in rendered
        assert "High score hypothesis 7" not in rendered
        assert len(plan.top_hypotheses) == 9
        assert plan.top_hypotheses[8].channel == "partnerships"

        limited = svc.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="partner-visible-limited-d",
            correlation_id="partner-visible-limited-c",
            goal=GrowthGoalV1(primary_stage="referral"),
            n=3,
        )
        assert len(limited.top_hypotheses) == 4
        assert limited.top_hypotheses[3].channel == "partnerships"
        limited_rendered = _render_plan(limited, limit=3)
        assert limited_rendered.count("   id=") == 3
        assert "[referral/partnerships]" in limited_rendered
        assert len(limited.top_hypotheses) == 4


def test_llm_partnership_cannot_smuggle_executable_authority(tmp_path: Path):
    with SqliteEventStore(str(tmp_path / "partner-unsafe-llm.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=_UnsafePartnerLLM())
        plan = svc.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="partner-safe-d",
            correlation_id="partner-safe-c",
            goal=GrowthGoalV1(primary_stage="referral"),
        )
        partners = [h for h in plan.top_hypotheses if h.channel == "partnerships"]
        assert len(partners) == 1
        assert partners[0].title == "Existing partner idea"
        hints = partners[0].action_hints
        assert set(hints) == {
            "intent",
            "advisory_only",
            "discovery_mode",
            "decision_core_required",
            "runtime_executor_required",
            "separate_decision_per_external_contact",
            "contact_policy_required",
            "followup_requires_delivery_and_no_reply_evidence",
        }
        assert hints["advisory_only"] is True
        assert hints["decision_core_required"] is True


def test_accept_reject_updates_state(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(growth_backlog_store, "now_ms", lambda: 1_700_000_000_000)
    db = tmp_path / "events.db"
    with SqliteEventStore(str(db)) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        plan = svc.generate_backlog(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="d1", correlation_id="c1", n=3)
        hid = plan.top_hypotheses[0].hypothesis_id

        svc.accept_hypothesis(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="d2", correlation_id="c2", hypothesis_id=hid)
        backlog = svc.backlog(tenant_id="t1", business_id="business-a", limit=10)
        states = {h.hypothesis_id: st for (h, _, st) in backlog}
        assert states.get(hid) == "accepted"

        svc.reject_hypothesis(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="d3", correlation_id="c3", hypothesis_id=hid)
        backlog2 = svc.backlog(tenant_id="t1", business_id="business-a", limit=10)
        states2 = {h.hypothesis_id: st for (h, _, st) in backlog2}
        assert states2.get(hid) == "rejected"


def test_sales_funnel_replays_hard_tenant_evidence(tmp_path: Path):
    now = int(time.time() * 1000)
    with SqliteEventStore(str(tmp_path / "sales.db")) as store:
        rows = (
            ("t1", "lead-1", "sales_qualified", {"business_id": "business-a", "source": "telegram"}),
            ("t1", "lead-1", "sales_declined", {"business_id": "business-a", "source": "telegram"}),
            ("t1", "lead-1", "purchase_completed@v1", {"business_id": "business-a", "source": "telegram"}),
            ("t1", "operator", "sales_qualification_failed", {"business_id": "business-a", "subject_id": "lead-2", "source": "website"}),
            ("t1", "foreign", "purchase_completed@v1", {"business_id": "business-b", "source": "telegram"}),
            ("t2", "other", "purchase_completed@v1", {"business_id": "business-a", "source": "telegram"}),
        )
        for index, (tenant, user, kind, payload) in enumerate(rows):
            store.append_event({"tenant_id": tenant, "timestamp_ms": now - 5000 + index, "user_id": user, "event_type": kind, "payload": payload})
        total = build_signals(store, tenant_id="t1", business_id="business-a").sales_funnel["total"]
        assert total["discovered"] == 2 and total["qualified"] == 1 and total["won"] == 1 and total["lost"] == 1


def test_growth_backlog_is_isolated_by_business_within_one_tenant(tmp_path: Path) -> None:
    with SqliteEventStore(str(tmp_path / "business-isolation.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        plan_a = svc.generate_backlog(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="isolation-a", correlation_id="isolation-ca", n=3)
        plan_b = svc.generate_backlog(tenant_id="t1", business_id="business-b", user_id="u1", decision_id="isolation-b", correlation_id="isolation-cb", n=3)

        ids_a = {hypothesis.hypothesis_id for hypothesis, _score, _state in svc.backlog(tenant_id="t1", business_id="business-a", limit=20)}
        ids_b = {hypothesis.hypothesis_id for hypothesis, _score, _state in svc.backlog(tenant_id="t1", business_id="business-b", limit=20)}
        assert ids_a == {item.hypothesis_id for item in plan_a.top_hypotheses}
        assert ids_b == {item.hypothesis_id for item in plan_b.top_hypotheses}
        assert ids_a.isdisjoint(ids_b)
        assert all(item.business_id == "business-a" for item in plan_a.top_hypotheses)
        assert all(item.business_id == "business-b" for item in plan_b.top_hypotheses)


def test_growth_chronology_uses_canonical_business_event_contract(tmp_path: Path) -> None:
    with SqliteEventStore(str(tmp_path / "canonical-growth-events.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        plan = svc.generate_backlog(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="canonical-d1", correlation_id="canonical-c1", n=3)
        svc.accept_hypothesis(tenant_id="t1", business_id="business-a", user_id="u1", decision_id="canonical-d2", correlation_id="canonical-c2", hypothesis_id=plan.top_hypotheses[0].hypothesis_id)

        events = list(store.iter_events(tenant_id="t1", start_ms=0))
        growth_events = [event for event in events if str(event.get("source") or "") == "growth_strategy"]
        assert growth_events
        for event in growth_events:
            contract = canonical_business_event_contract(event)
            assert contract["schema_version"] == 1
            assert contract["business_id"] == "business-a"


def test_growth_backlog_limit_is_applied_after_business_filter(tmp_path: Path) -> None:
    with SqliteEventStore(str(tmp_path / "business-limit-isolation.db")) as store:
        svc = GrowthStrategyService(event_store=store, llm=None)
        plan_a = svc.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="limit-a",
            correlation_id="limit-ca",
            n=3,
        )
        for index in range(6):
            svc.generate_backlog(
                tenant_id="t1",
                business_id="business-b",
                user_id="u1",
                decision_id=f"limit-b-{index}",
                correlation_id=f"limit-cb-{index}",
                n=3,
            )

        backlog_a = svc.backlog(tenant_id="t1", business_id="business-a", limit=3)
        assert {item.hypothesis_id for item, _score, _state in backlog_a} == {
            item.hypothesis_id for item in plan_a.top_hypotheses[:3]
        }

class _AccountedLLMResponse:
    def __init__(self, content: str) -> None:
        self.content = content
        self.usage = LLMUsage(prompt_tokens=11, completion_tokens=19, total_tokens=30)
        self.finish_reason = "stop"


class _AccountedGrowthLLMClient:
    def __init__(self) -> None:
        self.requests = []

    def generate_sync(self, request):
        self.requests.append(request)
        return _AccountedLLMResponse(
            json.dumps(
                [
                    {
                        "stage": "acquisition",
                        "channel": "telegram",
                        "title": "Accounted growth hypothesis",
                        "mechanism": "Run a controlled message test and measure verified purchases.",
                        "expected_impact": "+5% conversion in 14 days",
                        "effort": "low",
                        "risk": "low",
                        "metric": "conversion_lead_to_purchase_pct",
                        "horizon_days": 14,
                        "action_hints": {},
                    }
                ]
            )
        )


def test_growth_strategy_llm_uses_the_single_accounted_gateway_and_is_idempotent():
    store = _BudgetMarkedMemoryStore()
    client = _AccountedGrowthLLMClient()
    agent = LLMAgent(
        AccountedSyncGateway(client, event_store=store, provider="test"),
        LLMAgentConfig(default_model="test-model"),
    )
    service = GrowthStrategyService(event_store=store, llm=agent)

    plan, completion_event_id = service.generate_backlog_with_proof(
        tenant_id="t1",
        business_id="business-a",
        user_id="u1",
        decision_id="growth-accounted-d1",
        correlation_id="growth-accounted-c1",
        goal=GrowthGoalV1(primary_stage="acquisition"),
        n=1,
    )

    assert completion_event_id
    assert client.requests and len(client.requests) == 1
    request = client.requests[0]
    assert request.metadata["tenant_id"] == "t1"
    assert request.metadata["user_id"] == "u1"
    assert request.metadata["correlation_key"] == "growth-accounted-c1"
    assert request.metadata["task_type"] == "growth_strategy"
    assert plan.top_hypotheses[0].title == "Accounted growth hypothesis"
    assert "llm" in plan.notes

    budget = EventStoreDailyTokenBudget(event_store=store, caps=BudgetCaps())
    assert budget._sum(tenant_id="t1", user_id="u1") == (30, 30)
    pending = store.get_setting(tenant_id="t1", key=f"llm:pending:v1:{budget._day()}")
    assert pending == {"pending": {}}

    replay = service.generate_backlog(
        tenant_id="t1",
        business_id="business-a",
        user_id="u1",
        decision_id="growth-accounted-d1",
        correlation_id="growth-accounted-c1",
        goal=GrowthGoalV1(primary_stage="acquisition"),
        n=1,
    )
    assert replay.top_hypotheses[0].title == "Accounted growth hypothesis"
    assert len(client.requests) == 1


def test_growth_provider_failure_is_reported_as_deterministic_fallback(tmp_path: Path) -> None:
    class _UnavailableProvider:
        def generate_sync(self, _request):
            raise ConnectionError("provider unavailable")

    with SqliteEventStore(str(tmp_path / "provider-fallback.db")) as store:
        service = GrowthStrategyService(event_store=store, llm=_UnavailableProvider())
        plan = service.generate_backlog(
            tenant_id="t1",
            business_id="business-a",
            user_id="u1",
            decision_id="provider-fallback-d1",
            correlation_id="provider-fallback-c1",
            goal=GrowthGoalV1(primary_stage="acquisition"),
            n=2,
        )

    assert plan.top_hypotheses
    assert "llm_fallback" in plan.notes
    assert "llm" not in plan.notes


def test_growth_accounting_failures_never_fall_back_to_unaccounted_plan(tmp_path: Path) -> None:
    import pytest

    class _BlockedGateway:
        def __init__(self, code: str) -> None:
            self.code = code

        def generate_sync(self, _request):
            raise RuntimeError(self.code)

    for code in ("LLM_ACCOUNTING_UNAVAILABLE", "LLM_BUDGET_BLOCKED"):
        with SqliteEventStore(str(tmp_path / f"{code}.db")) as store:
            service = GrowthStrategyService(event_store=store, llm=_BlockedGateway(code))
            with pytest.raises(RuntimeError, match=code):
                service.generate_backlog(
                    tenant_id="t1",
                    business_id="business-a",
                    user_id="u1",
                    decision_id=f"blocked-{code}",
                    correlation_id=f"blocked-{code}-correlation",
                    goal=GrowthGoalV1(primary_stage="acquisition"),
                    n=2,
                )
            assert service.backlog(tenant_id="t1", business_id="business-a", limit=20) == ()


def test_growth_uses_real_sales_pipeline_cohort_not_shadow_telemetry(tmp_path):
    now = int(time.time() * 1000)
    day = 86_400_000
    with SqliteEventStore(str(tmp_path / "commercial.db")) as store:
        def add(kind, payload, *, ts=now - 1000, business="b1", tenant="t1"):
            store.append_event({"tenant_id": tenant, "timestamp_ms": ts, "user_id": "operator",
                                "event_type": kind, "payload": {"business_id": business, **payload}})

        add("sales_pipeline@v1", {"step": "lead_added", "lead_id": "old"}, ts=now - 1000 * day)
        add("sales_pipeline@v1", {"step": "lead_inbound", "lead_id": "old", "source": "vk"})
        for lid in ("one", "two", "three", "open"):
            add("sales_pipeline@v1", {"step": "lead_inbound", "lead_id": lid, "source": "vk"})
            add("sales_pipeline@v1", {"step": "lead_event", "lead_id": lid, "stage": "qualified"})
            if lid != "open":
                add("sales_pipeline@v1", {"step": "lead_event", "lead_id": lid, "stage": "lost"})
        add("sales_pipeline@v1", {"step": "lead_inbound", "lead_id": "foreign"}, business="b2")
        add("sales_pipeline@v1", {"step": "lead_inbound", "lead_id": "other-tenant"}, tenant="t2")
        add("sales_qualified", {"lead_id": "one", "source": "telegram"})
        add("purchase_completed@v1", {"amount_minor": 8000, "customer_id": "unknown"}, business="b2")
        signals = build_signals(store, tenant_id="t1", business_id="b1", limit=1)
        funnel = signals.sales_funnel
        assert funnel["basis"] == "sales_pipeline"
        assert funnel["total"]["discovered"] == 4 and funnel["total"]["lost"] == 3
        assert funnel["total"]["won"] == 0
        assert funnel["loss_stages"]["qualified"] == 3
        assert sum(funnel["loss_stages"].values()) == 3
        assert funnel["by_source"][0]["source"] == "vk"
        assert signals.revenue_today_minor == 0
        plan = GrowthStrategyService(event_store=store, llm=None).generate_backlog(
            tenant_id="t1", business_id="b1", user_id="operator",
            decision_id="growth-d", correlation_id="growth-c", n=3)
        assert plan.signals.sales_funnel["loss_stages"]["qualified"] == 3
