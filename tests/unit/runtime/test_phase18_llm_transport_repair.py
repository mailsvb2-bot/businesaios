"""Regression proof for the canonical sealed Russian LLM transport."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.llm import LLMMessage, LLMRequest, build_anthropic_client, build_openai_compat
from runtime._internal import llm_transport
from runtime.effects import llm_effects
from runtime.llm import build_runtime_llm_client


def test_effect_facade_reaches_sealed_transport(monkeypatch):
    calls = []
    monkeypatch.setattr(llm_transport, "llm_generate_yandexgpt", lambda **kw: calls.append(kw) or {"result": {}})
    result = llm_effects.llm_generate_yandexgpt(base_url="https://llm.api.cloud.yandex.net", api_key="demo", payload={})
    assert result == {"result": {}}
    assert len(calls) == 1


def test_gigachat_oauth_and_token_cache(monkeypatch):
    llm_transport._GIGACHAT_TOKENS.clear()
    network = []
    def fake_request(**kwargs):
        network.append(kwargs)
        return SimpleNamespace(status=200, json={"access_token": "token", "expires_at": 9999999999999})
    monkeypatch.setattr(llm_transport, "sync_request", fake_request)
    token = llm_transport._gigachat_access_token("key", 20)
    assert token == llm_transport._gigachat_access_token("key", 20) == "token"
    assert len(network) == 1
    assert network[0]["headers"]["Authorization"] == "Basic key"
    assert network[0]["url"].startswith("https://ngw.devices.sberbank.ru")


def test_gigachat_oauth_failure_blocks_chat(monkeypatch):
    llm_transport._GIGACHAT_TOKENS.clear()
    monkeypatch.setattr(llm_transport, "sync_request", lambda **_: SimpleNamespace(status=401, json={}))
    monkeypatch.setattr(llm_transport, "sync_post_json", lambda **_: pytest.fail("chat must never execute"))
    with pytest.raises(RuntimeError):
        llm_transport.llm_generate_gigachat(base_url="https://gigachat.devices.sberbank.ru/api/v1", api_key="invalid", payload={})


def test_foreign_host_fails_closed(monkeypatch):
    monkeypatch.delenv("LLM_ALLOW_FOREIGN_PROVIDERS", raising=False)
    monkeypatch.delenv("LLM_SOVEREIGN_HOSTS", raising=False)
    with pytest.raises(RuntimeError, match="non_sovereign"):
        build_runtime_llm_client(provider="openai_compat", base_url="https://api.openai.com/v1",
                                 api_key="fake", model="test", openai_transport=lambda *_: {})


def test_yandex_model_uri_and_metadata_not_sent(monkeypatch):
    monkeypatch.setenv("YANDEXGPT_FOLDER_ID", "folder")
    captured = []
    client = build_runtime_llm_client(provider="yandexgpt",
        base_url="https://llm.api.cloud.yandex.net/foundationModels/v1/completion",
        api_key="dummy", model="yandexgpt-lite",
        yandexgpt_transport=lambda base, key, body, timeout: captured.append(body) or {"result": {"alternatives": [{"message": {"text": "ok"}}]}})
    from core.llm.contracts import LLMMessage, LLMRequest
    request = LLMRequest(messages=[LLMMessage(role="user", content="hello")], model="yandexgpt-lite", metadata={"tenant_id": "secret"})
    client.generate_sync(request)
    assert captured[0]["modelUri"] == "gpt://folder/yandexgpt-lite/latest"
    assert "metadata" not in captured[0]


def test_anthropic_cache_usage_is_normalized_without_dropping_tokens():
    raw = {"usage": {"input_tokens": 100, "output_tokens": 20,
                     "cache_creation_input_tokens": 10, "cache_read_input_tokens": 40}}
    client = build_anthropic_client(
        base_url="https://example.invalid", api_key="test", default_model="claude",
        transport=lambda *_args: raw,
    )
    usage = client.generate_sync(LLMRequest(
        messages=[LLMMessage(role="user", content="hello")], model="claude",
    )).usage
    assert usage is not None
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (150, 20, 170)
    assert usage.cached_input_tokens == 40
    assert usage.cache_write_input_tokens == 10


def test_anthropic_unknown_cache_creation_breakdown_fails_closed():
    raw = {"usage": {"input_tokens": 100, "output_tokens": 20,
                     "cache_creation_input_tokens": 10, "cache_read_input_tokens": 40,
                     "cache_creation": {"ephemeral_5m_input_tokens": 10}}}
    client = build_anthropic_client(
        base_url="https://example.invalid", api_key="test", default_model="claude",
        transport=lambda *_args: raw,
    )
    assert client.generate_sync(LLMRequest(
        messages=[LLMMessage(role="user", content="hello")], model="claude",
    )).usage is None


def test_openai_cached_and_reasoning_tokens_are_preserved():
    raw = {"id": "resp-1", "model": "gpt-test", "usage": {
        "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 40},
        "completion_tokens_details": {"reasoning_tokens": 8},
    }}
    client = build_openai_compat(
        base_url="https://example.invalid/v1", api_key="test", default_model="gpt-test",
        transport=lambda *_args: raw,
    )
    usage = client.generate_sync(LLMRequest(
        messages=[LLMMessage(role="user", content="hello")], model="gpt-test",
    )).usage
    assert usage is not None
    assert usage.cached_input_tokens == 40
    assert usage.reasoning_output_tokens == 8


@pytest.mark.parametrize("provider,base", [
    ("openai_compat", "https://api.openai.com/v1"),
    ("anthropic", "https://api.anthropic.com"),
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
    ("deepseek", "https://api.deepseek.com/chat/completions"),
    ("qwen", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"),
])
def test_international_provider_requires_explicit_profile_and_allowlist(monkeypatch, provider, base):
    monkeypatch.setenv("LLM_DEPLOYMENT_PROFILE", "international")
    monkeypatch.setenv("LLM_ALLOW_FOREIGN_PROVIDERS", "1")
    monkeypatch.setenv("LLM_INTERNATIONAL_PROVIDERS", provider)
    calls = []
    def transport(*args):
        calls.append(args)
        return {"output_text": "ok"}
    client = build_runtime_llm_client(provider=provider, base_url=base, api_key="dummy", model="model",
                                      openai_transport=transport, anthropic_transport=transport)
    assert client.generate_sync(LLMRequest(messages=[LLMMessage(role="user", content="hello")], model="model")).content == "ok"
    assert len(calls) == 1
    monkeypatch.setenv("LLM_INTERNATIONAL_PROVIDERS", "yandexgpt")
    with pytest.raises(RuntimeError, match="not_approved"):
        build_runtime_llm_client(provider=provider, base_url=base, api_key="dummy", model="model",
                                 openai_transport=transport, anthropic_transport=transport)


def test_international_transport_rejects_unapproved_host_before_network(monkeypatch):
    monkeypatch.setenv("LLM_DEPLOYMENT_PROFILE", "international")
    monkeypatch.setenv("LLM_ALLOW_FOREIGN_PROVIDERS", "1")
    monkeypatch.setenv("LLM_INTERNATIONAL_PROVIDERS", "openai_compat")
    monkeypatch.setattr(llm_transport, "sync_post_json", lambda **_: pytest.fail("network must not execute"))
    with pytest.raises(RuntimeError, match="endpoint_not_approved"):
        llm_transport.llm_generate_openai_compat(base_url="https://api.openai.com.evil.example/v1", api_key="dummy", payload={})


def test_anthropic_transport_does_not_duplicate_messages_path(monkeypatch):
    monkeypatch.setenv("LLM_DEPLOYMENT_PROFILE", "international")
    monkeypatch.setenv("LLM_ALLOW_FOREIGN_PROVIDERS", "1")
    monkeypatch.setenv("LLM_INTERNATIONAL_PROVIDERS", "anthropic")
    calls = []
    monkeypatch.setattr(llm_transport, "sync_post_json", lambda **kw: calls.append(kw) or SimpleNamespace(status=200, json={"content": [{"text": "ok"}]}))
    llm_transport.llm_generate_anthropic(base_url="https://api.anthropic.com/v1/messages", api_key="dummy", payload={})
    assert calls[0]["url"] == "https://api.anthropic.com/v1/messages"
