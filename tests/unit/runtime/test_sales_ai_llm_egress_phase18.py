"""The real sealed effect checks exact consent target before provider/budget use."""
import asyncio

import pytest

from application.business_flows.sales_ai import provider_target
from runtime._internal.effect_payloads import EffectPayloadError
from runtime._internal.effect_router import EffectRouter
from runtime._internal.effect_types import EffectActionType
from runtime._internal.effects_actions import llm_completion_support as support
from tests.runtime.test_marketing_agent_accounting import _BudgetContractEventStore, _Provider


def test_sales_ai_target_survives_typed_effect_and_mismatch_never_builds_provider(monkeypatch):
    monkeypatch.setenv("MARKETING_LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("GIGACHAT_API_KEY", "synthetic-test-secret")
    monkeypatch.setenv("GIGACHAT_MODEL", "GigaChat")
    monkeypatch.setenv("GIGACHAT_BASE_URL", "https://gigachat.devices.sberbank.ru/api/v1")
    target = provider_target("gigachat")
    assert len(target) == 64 and "secret" not in target
    store = _BudgetContractEventStore()
    client = _Provider()
    builds = []
    monkeypatch.setattr(support, "build_runtime_llm_client", lambda **kw: builds.append(kw["provider"]) or client)
    router = EffectRouter(llm_accounting_store=store, llm_tenant_id="tenant")
    def invoke(ident, fingerprint=target, provider="gigachat", model="GigaChat"):
        return asyncio.run(router.execute(EffectActionType.LLM_MARKETING_COMPLETE, {
            "provider":provider,"system":"system","user":"synthetic-only","model":model,
            "admin_id":"admin","decision_id":ident,"expected_target":fingerprint}))
    with pytest.raises(EffectPayloadError, match="expected_target_invalid"):
        invoke("malformed", "not-a-hash")
    monkeypatch.setenv("GIGACHAT_BASE_URL", "https://other.sberbank.ru/api/v1")
    assert invoke("same-brand-change")["error"] == "sales_ai_target_changed"
    monkeypatch.setenv("GIGACHAT_BASE_URL", "https://gigachat.devices.sberbank.ru/api/v1")
    assert invoke("model-changed", model="GigaChat-Pro")["error"] == "sales_ai_target_changed"
    monkeypatch.setenv("MARKETING_LLM_PROVIDER", "yandexgpt")
    assert invoke("brand-changed")["error"] == "sales_ai_target_changed"
    assert builds == [] and client.calls == 0
    monkeypatch.setenv("MARKETING_LLM_PROVIDER", "gigachat")
    assert invoke("same-target")["ok"] is True
    assert builds == ["gigachat"] and client.calls == 1


def test_yandex_folder_rebinding_is_rejected_before_provider_creation(monkeypatch):
    monkeypatch.setenv("MARKETING_LLM_PROVIDER", "yandexgpt")
    monkeypatch.setenv("YANDEXGPT_API_KEY", "synthetic-test-secret")
    monkeypatch.setenv("YANDEXGPT_MODEL", "yandexgpt-lite")
    monkeypatch.setenv("YANDEXGPT_FOLDER_ID", "first-synthetic-folder")
    target = provider_target("yandexgpt")
    monkeypatch.setenv("YANDEXGPT_FOLDER_ID", "second-synthetic-folder")
    assert target and provider_target("yandexgpt") != target
    def no_provider(**_):
        pytest.fail("a changed cloud folder may not construct a provider")
    monkeypatch.setattr(support, "build_runtime_llm_client", no_provider)
    _, _, client, error = support._client_for(provider="yandexgpt", model="yandexgpt-lite", expected_target=target)
    assert client is None and error == "sales_ai_target_changed"
