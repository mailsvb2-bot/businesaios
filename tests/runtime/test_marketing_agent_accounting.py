from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.llm.agent import LLMTaskContext, TaskType
from core.llm.budget import BudgetCaps, EventStoreDailyTokenBudget
from core.llm.contracts import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from core.telemetry.event_types import LLM_COMPLETED, LLM_REQUESTED
from runtime._internal.effect_router import EffectRouter
from runtime._internal.effect_types import EffectActionType
from runtime._internal.effects_actions import llm_completion_support as module
from runtime.boot.builders import marketing_llm as builder
from runtime.llm import AccountedSyncGateway
from runtime.platform.event_store.memory_event_store import MemoryEventStore


class Provider:
    def __init__(self):
        self.calls = 0

    def generate_sync(self, request):
        self.calls += 1
        return LLMResponse(content="safe text", usage=LLMUsage(prompt_tokens=13, completion_tokens=7, total_tokens=20), raw={"model": "provider-model-v2", "id": "provider-req-123"})


class _BudgetContractEventStore(MemoryEventStore):
    # Test double opts into the exact atomic budget-store contract. The real
    # MemoryEventStore remains unmarked and must be rejected by production code.
    supports_durable_llm_budget = True


def request(**metadata):
    return LLMRequest(model="mock", messages=[LLMMessage(role="user", content="hello")],
                      metadata={"tenant_id": "tenant", "user_id": "user", "correlation_key": "event-1",
                                "task_type": "ads.creative.generate", **metadata})


def test_gateway_rejects_unmarked_memory_store_before_provider():
    store, client = MemoryEventStore(), Provider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    with pytest.raises(RuntimeError, match="LLM_ACCOUNTING_UNAVAILABLE"):
        gateway.generate_sync(request())
    assert client.calls == 0


def test_agent_gateway_records_actual_usage_once_and_isolates_tenants():
    store, client = _BudgetContractEventStore(), Provider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    assert gateway.generate_sync(request()).content == "safe text"
    with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
        gateway.generate_sync(request())
    assert client.calls == 1
    assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 1
    completed = next(store.iter_events(tenant_id="tenant", event_type=LLM_COMPLETED))
    assert completed["payload"]["requested_model"] == "mock"
    assert completed["payload"]["provider_model"] == "provider-model-v2"
    assert completed["payload"]["provider_model_reported"] is True
    assert completed["payload"]["provider_request_id"] == "provider-req-123"
    assert completed["payload"]["provider_request_id_reported"] is True
    assert store.sum_event_payload_int(tenant_id="tenant", event_type=LLM_COMPLETED,
                                       field="total_tokens", user_id="user") == 20
    assert gateway.generate_sync(request(tenant_id="other")).content == "safe text"
    assert client.calls == 2


def test_agent_gateway_persists_provider_token_categories():
    class CategorizedProvider(Provider):
        def generate_sync(self, request):
            self.calls += 1
            return LLMResponse(
                content="safe text",
                usage=LLMUsage(
                    prompt_tokens=100,
                    completion_tokens=20,
                    total_tokens=120,
                    cached_input_tokens=40,
                    cache_write_input_tokens=10,
                    reasoning_output_tokens=8,
                ),
            )

    store, client = _BudgetContractEventStore(), CategorizedProvider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    assert gateway.generate_sync(request()).content == "safe text"
    event = next(store.iter_events(tenant_id="tenant", event_type=LLM_COMPLETED))
    payload = event["payload"]
    assert payload["usage_schema_version"] == 2
    assert payload["prompt_tokens"] == 100
    assert payload["cached_input_tokens"] == 40
    assert payload["cache_write_input_tokens"] == 10
    assert payload["reasoning_output_tokens"] == 8


def test_agent_gateway_rejects_inconsistent_provider_token_categories():
    class InvalidCategoriesProvider(Provider):
        def generate_sync(self, request):
            self.calls += 1
            return LLMResponse(
                content="must not escape",
                usage=LLMUsage(
                    prompt_tokens=10,
                    completion_tokens=5,
                    total_tokens=15,
                    cached_input_tokens=9,
                    cache_write_input_tokens=2,
                ),
            )

    store, client = _BudgetContractEventStore(), InvalidCategoriesProvider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    with pytest.raises(RuntimeError, match="LLM_ACCOUNTING_UNAVAILABLE"):
        gateway.generate_sync(request())
    assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 0
    assert client.calls == 1


@pytest.mark.parametrize("missing", ["tenant_id", "user_id", "correlation_key", "task_type"])
def test_agent_gateway_fails_closed_without_scoped_identity(missing):
    store, client = _BudgetContractEventStore(), Provider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    with pytest.raises(RuntimeError, match="LLM_ACCOUNTING_UNAVAILABLE"):
        gateway.generate_sync(request(**{missing: ""}))
    assert client.calls == 0


@pytest.mark.parametrize(
    "failed_event, expected_calls, expected_error",
    [
        (LLM_REQUESTED, 0, "LLM_ACCOUNTING_REQUEST_WRITE_FAILED"),
        (LLM_COMPLETED, 1, "LLM_ACCOUNTING_COMPLETION_WRITE_FAILED"),
    ],
)
def test_agent_gateway_journal_failure_blocks_output_and_replay(
    failed_event, expected_calls, expected_error
):
    class BrokenStore(_BudgetContractEventStore):
        fail = True

        def append_event(self, event):
            if self.fail and event.get("event_type") == failed_event:
                raise OSError("journal unavailable")
            return super().append_event(event)

    store, client = BrokenStore(), Provider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    with pytest.raises(RuntimeError, match=expected_error):
        gateway.generate_sync(request())
    assert client.calls == expected_calls

    day = EventStoreDailyTokenBudget(event_store=store, caps=BudgetCaps())._day()
    pending = store.get_setting(tenant_id="tenant", key=f"llm:pending:v1:{day}")
    assert isinstance(pending, dict)
    assert bool(pending.get("pending")) is (failed_event == LLM_COMPLETED)

    if failed_event == LLM_REQUESTED:
        # Provider was never called; this request's claim must be releasable.
        store.fail = False
        assert gateway.generate_sync(request()).content == "safe text"
        assert client.calls == 1
        assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 1
    else:
        # Provider already ran: keep claim to prevent an accidental double charge.
        with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
            gateway.generate_sync(request())
        assert client.calls == 1



@pytest.mark.parametrize("usage", [None, LLMUsage(),
    LLMUsage(prompt_tokens=-1, completion_tokens=4, total_tokens=3),
    LLMUsage(prompt_tokens=13, completion_tokens=7, total_tokens=0),
    LLMUsage(prompt_tokens=13, completion_tokens=7, total_tokens=19)])
def test_gateway_missing_or_invalid_provider_usage_never_fabricates_spend(usage):
    class Unreported(Provider):
        def generate_sync(self, request):
            self.calls += 1
            return LLMResponse(content="unsafe to release", usage=usage)

    store, client = _BudgetContractEventStore(), Unreported()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    with pytest.raises(RuntimeError, match="LLM_ACCOUNTING_UNAVAILABLE"):
        gateway.generate_sync(request())
    assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 0
    with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
        gateway.generate_sync(request())
    assert client.calls == 1


def test_boot_marketing_agent_reuses_the_composer_accounted_gateway(monkeypatch):
    store, client = _BudgetContractEventStore(), Provider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    composer = SimpleNamespace(accounted_gateway=gateway)
    monkeypatch.setattr(builder, "_provider_settings",
                        lambda settings: ("openai_compat", "", "", "mock", None))
    agent = builder.build_marketing_llm_agent(settings=SimpleNamespace(), composer=composer)
    assert agent._gateway is gateway
    ctx = LLMTaskContext(tenant_id="tenant", user_id="user", correlation_key="creative-1")
    assert agent.run_task(TaskType.ADS_CREATIVE_GENERATE, ctx).text == "safe text"
    with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
        agent.run_task(TaskType.ADS_CREATIVE_GENERATE, ctx)
    assert client.calls == 1
    assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 1

class _Provider:
    calls = 0

    def generate_sync(self, request):
        self.calls += 1
        return LLMResponse(content="safe text", usage=LLMUsage(prompt_tokens=13, completion_tokens=7, total_tokens=20))


def _invoke(store, *, decision_id="decision-1", tenant="tenant", admin="admin"):
    router = EffectRouter(llm_accounting_store=store, llm_tenant_id=tenant)
    return asyncio.run(router.execute(EffectActionType.LLM_MARKETING_COMPLETE, {
        "provider": "openai_compat", "system": "system", "user": "user", "model": "mock",
        "admin_id": admin, "decision_id": decision_id,
    }))


def test_sealed_effect_fails_closed_without_event_store(monkeypatch):
    client = _Provider()
    monkeypatch.setattr(module, "_client_for", lambda **kw: ("openai_compat", "mock", client, None))
    assert _invoke(None)["ok"] is False
    assert client.calls == 0


def test_sealed_effect_records_actual_usage_once_and_blocks_replay(monkeypatch):
    store = _BudgetContractEventStore()
    client = _Provider()
    monkeypatch.setattr(module, "_client_for", lambda **kw: ("openai_compat", "mock", client, None))
    assert _invoke(store)["ok"] is True
    assert _invoke(store)["ok"] is False
    assert client.calls == 1
    assert store.sum_event_payload_int(tenant_id="tenant", event_type=LLM_COMPLETED, field="total_tokens", user_id="admin") == 20
    assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 1
    assert store.count_events(tenant_id="tenant", event_type=LLM_REQUESTED) == 1
    budget = EventStoreDailyTokenBudget(event_store=store, caps=BudgetCaps())
    assert budget.can_spend(tenant_id="tenant", user_id="admin", tokens=BudgetCaps().user_tokens_per_day - 20)
    assert not budget.can_spend(tenant_id="tenant", user_id="admin", tokens=BudgetCaps().user_tokens_per_day - 19)
    assert _invoke(store, decision_id="decision-1", tenant="other")["ok"] is True
    assert client.calls == 2


@pytest.mark.parametrize("failed_event, expected_calls", [(LLM_REQUESTED, 0), (LLM_COMPLETED, 1)])
def test_sealed_effect_journal_failure_is_fail_closed(monkeypatch, failed_event, expected_calls):
    class BrokenStore(_BudgetContractEventStore):
        def append_event(self, event):
            if event.get("event_type") == failed_event:
                raise OSError("journal unavailable")
            return super().append_event(event)

    store, client = BrokenStore(), _Provider()
    monkeypatch.setattr(module, "_client_for", lambda **kw: ("openai_compat", "mock", client, None))
    assert _invoke(store)["ok"] is False
    assert client.calls == expected_calls
    if failed_event == LLM_REQUESTED:
        day = EventStoreDailyTokenBudget(event_store=store, caps=BudgetCaps())._day()
        assert store.get_setting(tenant_id="tenant", key=f"llm:pending:v1:{day}") == {"pending": {}}
    else:
        assert _invoke(store)["ok"] is False
        assert client.calls == 1


def test_sealed_effect_reserves_worst_case_prompt_before_provider(monkeypatch):
    # A short fixed 800-token input allowance permits concurrent long prompts
    # that can exceed the daily cap even when output is limited to 600 tokens.
    store, client = _BudgetContractEventStore(), _Provider()
    monkeypatch.setattr(module, "_client_for", lambda **kw: ("openai_compat", "mock", client, None))
    result = module.call_marketing_llm(
        provider="openai_compat", system="x" * 8000, user="y" * 8000,
        model="mock", event_store=store, tenant_id="tenant", user_id="admin",
        request_id="long-input",
    )
    assert result["ok"] is False
    assert result["error"] == "LLM_BUDGET_BLOCKED"
    assert client.calls == 0
    assert store.count_events(tenant_id="tenant", event_type=LLM_REQUESTED) == 0


def test_budget_over_cap_handles_legacy_empty_pending_state():
    budget_store = _BudgetContractEventStore()
    budget = EventStoreDailyTokenBudget(event_store=budget_store, caps=BudgetCaps())
    budget_store.set_setting(tenant_id="tenant", key=f"llm:pending:v1:{budget._day()}", value={})
    assert budget.reserve(tenant_id="tenant", user_id="admin", tokens=BudgetCaps().user_tokens_per_day + 1, request_id="oversized") is None


@pytest.mark.parametrize("provider", ["openai_compat", "gigachat", "yandexgpt"])
@pytest.mark.parametrize("usage_case", ["missing_total", "missing_prompt", "missing_completion", "string_total", "bool_total", "string_prompt", "bool_completion", "numeric_strings", "nondecimal_total", "valid"])
def test_provider_transport_usage_is_not_synthesized_or_coerced(provider, usage_case):
    """Real adapter -> accounted gateway: unverified totals never become durable spend."""
    from core.llm import GigaChatClient, OpenAICompatClient, OpenAICompatConfig, YandexGPTClient

    total = {"string_total": "10", "bool_total": True, "string_prompt": 10, "bool_completion": 10, "numeric_strings": "10", "nondecimal_total": "10x", "valid": 10}.get(usage_case)
    if provider == "yandexgpt":
        usage: dict[str, object] = {"inputTextTokens": 6, "completionTokens": 4}
        if usage_case in {"string_prompt", "numeric_strings"}:
            usage["inputTextTokens"] = "6"
        if usage_case == "numeric_strings":
            usage["completionTokens"] = "4"
        if usage_case == "bool_completion":
            usage["completionTokens"] = True
        if usage_case == "missing_prompt":
            usage.pop("inputTextTokens")
        if usage_case == "missing_completion":
            usage.pop("completionTokens")
        if usage_case != "missing_total":
            usage["totalTokens"] = total
        response = {"result": {"usage": usage, "alternatives": [{"message": {"text": "ok"}}]}}
    else:
        usage = {"prompt_tokens": 6, "completion_tokens": 4}
        if usage_case == "string_prompt":
            usage["prompt_tokens"] = "6"
        if usage_case == "bool_completion":
            usage["completion_tokens"] = True
        if usage_case == "missing_prompt":
            usage.pop("prompt_tokens")
        if usage_case == "missing_completion":
            usage.pop("completion_tokens")
        if usage_case != "missing_total":
            usage["total_tokens"] = total
        response = {"usage": usage, "choices": [{"message": {"content": "ok"}}]}
    calls = []

    def transport(*args):
        calls.append(args)
        return response

    if provider == "openai_compat":
        client = OpenAICompatClient(OpenAICompatConfig(
            base_url="https://example.invalid/chat/completions", api_key="unused", transport=transport,
        ))
    elif provider == "gigachat":
        client = GigaChatClient(transport=transport, base_url="https://example.invalid",
                                api_key="unused", model="mock")
    else:
        client = YandexGPTClient(transport=transport, base_url="https://example.invalid",
                                 api_key="unused", model="mock")
    store = _BudgetContractEventStore()
    gateway = AccountedSyncGateway(client, event_store=store, provider=provider)
    verified = usage_case == "valid" or (provider == "yandexgpt" and usage_case in {
        "string_total", "string_prompt", "numeric_strings",
    })
    if verified:
        assert gateway.generate_sync(request()).content == "ok"
        assert store.sum_event_payload_int(tenant_id="tenant", event_type=LLM_COMPLETED,
                                           field="total_tokens", user_id="user") == 10
    else:
        with pytest.raises(RuntimeError, match="LLM_ACCOUNTING_UNAVAILABLE"):
            gateway.generate_sync(request())
        assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 0
    with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
        gateway.generate_sync(request())
    assert len(calls) == 1


@pytest.mark.parametrize("case", ["valid", "missing_input", "missing_output", "bool_input",
                                  "string_output", "cached_read", "cached_creation", "invalid_total", "mismatched_total"])
def test_anthropic_provider_usage_is_measured_and_cache_fail_closed(case):
    """Anthropic totals use measured components; unpriced cache classes block.
    The canonical accounting boundary cannot attribute cached-token costs yet.
    """
    from core.llm import AnthropicClient

    usage = {"input_tokens": 6, "output_tokens": 4}
    if case == "missing_input":
        usage.pop("input_tokens")
    elif case == "missing_output":
        usage.pop("output_tokens")
    elif case == "bool_input":
        usage["input_tokens"] = True
    elif case == "string_output":
        usage["output_tokens"] = "4"
    elif case == "cached_read":
        usage["cache_read_input_tokens"] = 50
    elif case == "cached_creation":
        usage["cache_creation_input_tokens"] = 50
    elif case == "invalid_total":
        usage["total_tokens"] = "10"
    elif case == "mismatched_total":
        usage["total_tokens"] = 11
    calls = []

    def transport(*args):
        calls.append(args)
        return {"usage": usage, "content": [{"type": "text", "text": "ok"}]}

    client = AnthropicClient(transport=transport, base_url="https://example.invalid",
                             api_key="unused", model="mock")
    store = _BudgetContractEventStore()
    gateway = AccountedSyncGateway(client, event_store=store, provider="anthropic")
    if case == "valid":
        assert gateway.generate_sync(request()).content == "ok"
        assert store.sum_event_payload_int(tenant_id="tenant", event_type=LLM_COMPLETED,
                                           field="total_tokens", user_id="user") == 10
    else:
        with pytest.raises(RuntimeError, match="LLM_ACCOUNTING_UNAVAILABLE"):
            gateway.generate_sync(request())
        assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 0
    with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
        gateway.generate_sync(request())
    assert len(calls) == 1


def test_marketing_llm_components_build_one_composer_and_reuse_it(monkeypatch):
    from bootstrap import system_builder_steps

    composer, agent, calls = SimpleNamespace(accounted_gateway=object()), object(), []
    monkeypatch.setattr(builder, "build_marketing_llm_composer",
                        lambda **kw: calls.append(("composer", kw)) or composer)
    monkeypatch.setattr(builder, "build_marketing_llm_agent",
                        lambda **kw: calls.append(("agent", kw)) or agent)
    result = system_builder_steps.build_marketing_llm_components(
        settings=SimpleNamespace(), event_store=object(),
        event_log=SimpleNamespace(logger=None),
        logging_mod=SimpleNamespace(getLogger=lambda _name: None),
    )
    assert [name for name, _ in calls] == ["composer", "agent"]
    assert calls[1][1]["composer"] is composer
    assert result == {"marketing_llm_composer": composer, "marketing_llm": agent}


def test_boot_routed_gateway_accounts_only_selected_provider(monkeypatch):
    import json

    store = _BudgetContractEventStore()
    clients = {"openai_compat": Provider(), "anthropic": Provider()}
    monkeypatch.setattr(builder, "_build_llm_client", lambda *, settings, provider_settings:
                        (provider_settings[0], provider_settings[3], clients[provider_settings[0]]))
    rows = [{"profile_id": name, "provider": name, "model": name + "-model",
             "model_version": "v1", "capabilities": ["structured_output"],
             "input_cost_per_1k_tokens": cost, "output_cost_per_1k_tokens": cost,
             "max_context_tokens": 8192, "jurisdictions": ["NL"]}
            for name, cost in (("openai_compat", 0.01), ("anthropic", 0.02))]
    budget = EventStoreDailyTokenBudget(event_store=store, caps=BudgetCaps())
    gateway = builder._build_routed_gateway(settings=SimpleNamespace(LLM_MODEL_PROFILES_JSON=json.dumps(rows)),
                                           event_store=store, budget=budget)
    req = request(jurisdiction="NL", required_model_capabilities=["structured_output"], request_id="stable-request")
    assert gateway.generate_sync(req).raw["model_route"]["provider"] == "openai_compat"
    assert clients["openai_compat"].calls == 1
    assert clients["anthropic"].calls == 0
    assert store.count_events(tenant_id="tenant", event_type=LLM_COMPLETED) == 1
    with pytest.raises(RuntimeError, match="LLM_BUDGET_BLOCKED"):
        gateway.generate_sync(req)
    assert clients["openai_compat"].calls == 1


def test_llm_health_uses_real_accounted_events_and_is_tenant_scoped():
    from runtime.inference.providers.provider_health_monitor import observed_llm_health

    store = _BudgetContractEventStore()
    client = Provider()
    gateway = AccountedSyncGateway(client, event_store=store, provider="openai_compat")
    assert observed_llm_health(event_store=store, tenant_id="tenant")["status"] == "unobserved"
    gateway.generate_sync(request())
    class Broken(Provider):
        def generate_sync(self, request):
            raise TimeoutError("unknown")

    failing = AccountedSyncGateway(Broken(), event_store=store, provider="anthropic",
                                   classify_provider_failure=True)
    with pytest.raises(RuntimeError, match="LLM_PROVIDER_OUTCOME_UNKNOWN"):
        failing.generate_sync(request(correlation_key="other-case"))
    health = observed_llm_health(event_store=store, tenant_id="tenant")
    providers = {row["provider"]: row for row in health["providers"]}
    assert providers["openai_compat"]["completed"] == 1
    assert providers["anthropic"]["unknown_outcomes"] == 1
    assert observed_llm_health(event_store=store, tenant_id="other")["providers"] == []
