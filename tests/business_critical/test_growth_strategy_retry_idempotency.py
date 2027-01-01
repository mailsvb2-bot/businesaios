from __future__ import annotations

import json
from collections.abc import Iterable

import pytest

from core.growth.strategy import service as service_module
from core.growth.strategy.contracts import GrowthGoalV1, GrowthHypothesisV1, GrowthSignalV1
from core.growth.strategy.event_types import (
    GROWTH_HYPOTHESIS_CREATED,
    GROWTH_STRATEGY_GENERATED,
    GROWTH_STRATEGY_PLAN_MANIFEST,
)
from core.growth.strategy.service import GrowthStrategyService


class StrictDuplicateEventStore:
    """Small SQLite-like event store: duplicate primary keys raise."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def append_event(self, event: dict, *, commit: bool = True) -> None:
        event_id = str(event.get("event_id") or "")
        if any(str(item.get("event_id") or "") == event_id for item in self.events):
            raise RuntimeError("duplicate event_id")
        self.events.append(dict(event))

    def _matching(
        self,
        *,
        tenant_id: str,
        event_type: str | None = None,
        event_types: Iterable[str] | None = None,
        user_id: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        after_append_seq: int | None = None,
    ) -> list[dict]:
        types = {
            str(item)
            for item in (event_types or ())
            if str(item)
        }
        if event_type:
            types.add(str(event_type))
        rows = []
        for append_seq, event in enumerate(self.events, 1):
            if after_append_seq is not None and append_seq <= max(0, after_append_seq):
                continue
            if str(event.get("tenant_id") or "") != str(tenant_id):
                continue
            if types and str(event.get("event_type") or "") not in types:
                continue
            if user_id is not None and str(event.get("user_id") or "") != str(user_id):
                continue
            timestamp_ms = int(event.get("timestamp_ms") or 0)
            if start_ms is not None and timestamp_ms < int(start_ms):
                continue
            if end_ms is not None and timestamp_ms >= int(end_ms):
                continue
            rows.append(dict(event) if after_append_seq is None else {**event, "append_seq": append_seq})
        if after_append_seq is not None:
            return rows
        return sorted(rows, key=lambda item: (int(item.get("timestamp_ms") or 0), str(item.get("event_id") or "")))

    def iter_events(
        self,
        *,
        tenant_id: str,
        start_ms: int = 0,
        end_ms: int | None = None,
        event_type: str | None = None,
        event_types: Iterable[str] | None = None,
        user_id: str | None = None,
        limit: int | None = None,
        after_append_seq: int | None = None,
    ):
        rows = self._matching(
            tenant_id=tenant_id,
            event_type=event_type,
            event_types=event_types,
            user_id=user_id,
            start_ms=start_ms,
            end_ms=end_ms,
            after_append_seq=after_append_seq,
        )
        return iter(rows[: int(limit)] if limit is not None else rows)

    def latest_events(
        self,
        *,
        tenant_id: str,
        user_id: str | None = None,
        event_type: str | None = None,
        event_types: Iterable[str] | None = None,
        limit: int = 100,
    ) -> list[dict]:
        rows = self._matching(
            tenant_id=tenant_id,
            event_type=event_type,
            event_types=event_types,
            user_id=user_id,
        )
        return list(reversed(rows[-int(limit) :]))

    def latest_event(self, **kwargs):
        rows = self.latest_events(limit=1, **kwargs)
        return rows[0] if rows else None

    def commit(self) -> None:
        return None


class JsonRoundTripEventStore(StrictDuplicateEventStore):
    """Models JSON serialization used by SQLite/Postgres event stores."""

    def append_event(self, event: dict, *, commit: bool = True) -> None:
        serialized = json.loads(json.dumps(event, ensure_ascii=False))
        super().append_event(serialized, commit=commit)


def _hypothesis(title: str) -> GrowthHypothesisV1:
    return GrowthHypothesisV1(
        title=title,
        mechanism="Проверяем одну бизнес-гипотезу",
        expected_impact="Рост прибыли",
        effort="low",
        risk="low",
        metric="profit_minor",
        horizon_days=14,
    )


@pytest.mark.lock
def test_completed_growth_decision_is_resumed_without_second_llm_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    store = StrictDuplicateEventStore()
    calls = 0

    def fake_generate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return (_hypothesis(f"Гипотеза {calls}"),)

    monkeypatch.setattr(service_module, "generate_hypotheses", fake_generate)
    service = GrowthStrategyService(event_store=store, llm=object())

    first_plan, first_proof = service.generate_backlog_with_proof(
        tenant_id="business-a",
        business_id="business-a",
        user_id="owner-1",
        decision_id="decision-growth-1",
        correlation_id="correlation-growth-1",
    )
    second_plan, second_proof = service.generate_backlog_with_proof(
        tenant_id="business-a",
        business_id="business-a",
        user_id="owner-1",
        decision_id="decision-growth-1",
        correlation_id="correlation-growth-1",
    )

    assert calls == 1
    assert first_proof == second_proof
    assert first_plan.top_hypotheses == second_plan.top_hypotheses
    assert first_plan.top_hypotheses[0].title == "Гипотеза 1"
    assert len({str(event["event_id"]) for event in store.events}) == len(store.events)
    assert sum(event["event_type"] == GROWTH_STRATEGY_PLAN_MANIFEST for event in store.events) == 1
    assert sum(event["event_type"] == GROWTH_STRATEGY_GENERATED for event in store.events) == 1


@pytest.mark.lock
def test_partial_growth_write_resumes_manifest_without_second_llm_call_or_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    store = StrictDuplicateEventStore()
    generation_calls = 0
    completion_calls = 0
    real_append_completion = service_module.append_strategy_generated

    def fake_generate(*_args, **_kwargs):
        nonlocal generation_calls
        generation_calls += 1
        title = "Первоначальная гипотеза" if generation_calls == 1 else "Другая гипотеза на retry"
        return (_hypothesis(title),)

    def fail_completion_once(*args, **kwargs):
        nonlocal completion_calls
        completion_calls += 1
        if completion_calls == 1:
            raise RuntimeError("simulated crash before completion proof")
        return real_append_completion(*args, **kwargs)

    monkeypatch.setattr(service_module, "generate_hypotheses", fake_generate)
    monkeypatch.setattr(service_module, "append_strategy_generated", fail_completion_once)
    service = GrowthStrategyService(event_store=store, llm=object())

    with pytest.raises(RuntimeError, match="simulated crash"):
        service.generate_backlog_with_proof(
            tenant_id="business-a",
            business_id="business-a",
            user_id="owner-1",
            decision_id="decision-growth-partial",
            correlation_id="correlation-growth-partial",
        )

    assert generation_calls == 1
    assert sum(event["event_type"] == GROWTH_STRATEGY_PLAN_MANIFEST for event in store.events) == 1
    assert sum(event["event_type"] == GROWTH_HYPOTHESIS_CREATED for event in store.events) == 1
    assert sum(event["event_type"] == GROWTH_STRATEGY_GENERATED for event in store.events) == 0

    plan, completion_event_id = service.generate_backlog_with_proof(
        tenant_id="business-a",
        business_id="business-a",
        user_id="owner-1",
        decision_id="decision-growth-partial",
        correlation_id="correlation-growth-partial",
    )

    assert generation_calls == 1
    assert completion_event_id
    assert plan.top_hypotheses[0].title == "Первоначальная гипотеза"
    assert sum(event["event_type"] == GROWTH_STRATEGY_PLAN_MANIFEST for event in store.events) == 1
    assert sum(event["event_type"] == GROWTH_HYPOTHESIS_CREATED for event in store.events) == 1
    assert sum(event["event_type"] == GROWTH_STRATEGY_GENERATED for event in store.events) == 1
    assert len({str(event["event_id"]) for event in store.events}) == len(store.events)


@pytest.mark.lock
def test_growth_manifest_preserves_tuple_contracts_across_json_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    store = JsonRoundTripEventStore()
    calls = 0

    def fake_generate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return (_hypothesis("JSON-safe hypothesis"),)

    monkeypatch.setattr(service_module, "generate_hypotheses", fake_generate)
    monkeypatch.setattr(
        service_module,
        "build_signals",
        lambda *_args, **_kwargs: GrowthSignalV1(
            tenant_id="business-a",
            top_channels=("seo", "partners"),
            notes=("no_purchases_recent",),
        ),
    )
    service = GrowthStrategyService(event_store=store, llm=object())
    goal = GrowthGoalV1(constraints=("max_spend", "no_auto_apply"))

    first_plan, first_proof = service.generate_backlog_with_proof(
        tenant_id="business-a",
        business_id="business-a",
        user_id="owner-1",
        decision_id="decision-growth-json",
        correlation_id="correlation-growth-json",
        goal=goal,
    )
    second_plan, second_proof = service.generate_backlog_with_proof(
        tenant_id="business-a",
        business_id="business-a",
        user_id="owner-1",
        decision_id="decision-growth-json",
        correlation_id="correlation-growth-json",
        goal=goal,
    )

    assert calls == 1
    assert first_proof == second_proof
    assert first_plan == second_plan
    assert isinstance(second_plan.goal.constraints, tuple)
    assert isinstance(second_plan.signals.top_channels, tuple)
    assert isinstance(second_plan.signals.notes, tuple)
    assert second_plan.goal.constraints == ("max_spend", "no_auto_apply")
    assert second_plan.signals.top_channels == ("seo", "partners")


def test_growth_funnel_unavailable_on_projection_error_without_legacy_fallback() -> None:
    from config.strategic_growth_policy import DEFAULT_GROWTH_SIGNALS_POLICY
    from core.growth.strategy.signals import _sales_funnel

    class BrokenProjectionStore(StrictDuplicateEventStore):
        def iter_events(self, **kwargs):
            if kwargs.get("after_append_seq") is not None:
                raise RuntimeError("projection storage unavailable")
            pytest.fail("unavailable canonical projection must not fall back to telemetry")

    result = _sales_funnel(
        BrokenProjectionStore(), tenant_id="business-a", business_id="business-a",
        now_ms=1_000_000, policy=DEFAULT_GROWTH_SIGNALS_POLICY,
    )
    assert result["basis"] == "unavailable"
    assert result["total"]["discovered"] == 0
    assert result["total"]["win_percent"] is None


def test_strict_fixture_preserves_append_order_and_scope() -> None:
    store = StrictDuplicateEventStore()
    for event_id, tenant, ts in (("z", "a", 100), ("foreign", "b", 50), ("a", "a", 10)):
        store.append_event({"event_id": event_id, "tenant_id": tenant, "event_type": "sales_pipeline@v1", "timestamp_ms": ts})
    actual = list(store.iter_events(tenant_id="a", event_type="sales_pipeline@v1", after_append_seq=0))
    assert [(ev["event_id"], ev["append_seq"]) for ev in actual] == [("z", 1), ("a", 3)]
    assert [ev["event_id"] for ev in store.iter_events(tenant_id="a", after_append_seq=1)] == ["a"]


def test_growth_latest_events_error_uses_scoped_fallback() -> None:
    from config.strategic_growth_policy import DEFAULT_GROWTH_SIGNALS_POLICY
    from core.growth.strategy.signals import _latest_any_events

    first = DEFAULT_GROWTH_SIGNALS_POLICY.common_event_types[0]

    class UnavailableUnfilteredStore(StrictDuplicateEventStore):
        def latest_events(self, **kwargs):
            if kwargs.get("event_types") is None:
                raise RuntimeError("unfiltered query unavailable")
            assert kwargs["tenant_id"] == "business-a"
            return super().latest_events(**kwargs)

    store = UnavailableUnfilteredStore()
    for tenant in ("business-a", "other"):
        store.append_event({"event_id": tenant, "tenant_id": tenant, "event_type": first, "timestamp_ms": 100})
    assert [row["event_id"] for row in _latest_any_events(store, tenant_id="business-a", limit=20)] == ["business-a"]
