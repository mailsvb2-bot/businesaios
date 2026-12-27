"""Canonical runtime surface for LLM contracts and provider factory helpers."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from threading import RLock
from urllib.parse import urlsplit

from core.llm import (
    LLMClient,
    ModelCapability,
    ModelCapabilityRegistry,
    ModelEvaluation,
    ModelPolicy,
    ModelProfile,
    ModelProvider,
    ModelRouteDecision,
    ModelRouter,
    ModelRouteRequest,
    build_anthropic_client,
    build_gigachat_client,
    build_openai_compat,
    build_yandexgpt_client,
)
from core.llm.agent.agent import LLMAgent, LLMAgentConfig
from core.llm.budget import has_durable_budget_store
from core.llm.contracts import LLMMessage, LLMRequest, LLMResponse
from runtime.inference.providers.provider_circuit_breaker import ProviderCircuitBreaker
from runtime.llm.accounted_gateway import AccountedSyncGateway, LLMProviderOutcomeUnknown
from runtime.platform.config.env_flags import env_str
from runtime.public_api_alias import install_public_api_alias

Transport = Callable[[str, str, dict[str, object], int], dict[str, object]]

_PROVIDER_SETTINGS = {
    "openai_compat": ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL",
                      "https://api.openai.com/v1", "gpt-4.1-mini"),
    "gemini": ("GEMINI_BASE_URL", "GEMINI_API_KEY", "GEMINI_MODEL",
               "", ""),
    "deepseek": ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL",
                 "https://api.deepseek.com/chat/completions", ""),
    "qwen": ("QWEN_BASE_URL", "QWEN_API_KEY", "QWEN_MODEL",
             "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions", ""),
    "anthropic": ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL",
                  "https://api.anthropic.com", "claude-3-5-sonnet-latest"),
    "gigachat": ("GIGACHAT_BASE_URL", "GIGACHAT_API_KEY", "GIGACHAT_MODEL",
                 "https://gigachat.devices.sberbank.ru/api/v1", "GigaChat"),
    "yandexgpt": ("YANDEXGPT_BASE_URL", "YANDEXGPT_API_KEY", "YANDEXGPT_MODEL",
                  "https://llm.api.cloud.yandex.net/foundationModels/v1/completion", "yandexgpt-lite"),
}

def normalize_provider(provider: str | None) -> str:
    value = str(provider or "yandexgpt").strip().lower()
    aliases = {
        "openai": "openai_compat",
        "claude": "anthropic",
        "google": "gemini",
        "alibaba": "qwen",
        "giga": "gigachat",
        "yandex": "yandexgpt",
    }
    return aliases.get(value, value or "yandexgpt")


def resolve_runtime_llm_settings(
    *,
    provider: str | None,
    read_value: Callable[[str, str], str],
    model_override: str | None = None,
    openai_legacy_keys: tuple[str, str, str] | None = None,
) -> tuple[str, str, str, str, str | None]:
    """Resolve provider settings without forking mapping logic.

    read_value(name, default) may read from env, settings, or a merged source.
    This keeps provider defaults and key selection canonical while allowing both
    runtime boot and sealed actions to supply their own configuration source.
    """

    normalized = normalize_provider(provider)
    if normalized not in _PROVIDER_SETTINGS:
        raise ValueError("llm_provider_unsupported")
    base_key, api_key_key, model_key, default_url, default_model = _PROVIDER_SETTINGS[normalized]
    if normalized == "gemini":
        from runtime.effects.llm_effects import gemini_endpoint

        default_url = gemini_endpoint()
    base_url = str(read_value(base_key, default_url) or "").strip()
    api_key = str(read_value(api_key_key, "") or "").strip()
    model = str(model_override or read_value(model_key, default_model) or "").strip()

    if normalized == "openai_compat" and openai_legacy_keys is not None:
        legacy_base, legacy_key, legacy_model = openai_legacy_keys
        base_url = str(read_value(legacy_base, base_url) or "").strip() or base_url
        api_key = str(read_value(legacy_key, api_key) or "").strip() or api_key
        model = str(model_override or read_value(legacy_model, model) or "").strip() or model

    anthropic_version = str(read_value("ANTHROPIC_VERSION", "2023-06-01") or "").strip() or "2023-06-01"
    return normalized, base_url, api_key, model, anthropic_version


def resolve_runtime_llm_model(provider: str, model: str) -> str:
    if provider == "yandexgpt" and not model.startswith("gpt://"):
        folder = env_str("YANDEXGPT_FOLDER_ID", "").strip() or env_str("YANDEX_FOLDER_ID", "").strip()
        if not folder:
            raise RuntimeError("llm_yandex_folder_id_missing")
        return f"gpt://{folder}/{model.removesuffix('/latest')}/latest"
    return model


def marketing_target_fingerprint(provider: str, base_url: str, model: str) -> str:
    """Credential-free consent identity for an exact resolved sales LLM target."""
    if provider not in {"yandexgpt", "gigachat"} or not model:
        return ""
    validate_llm_endpoint(provider=provider, url=base_url)
    endpoint = base_url.rstrip("/") if provider == "gigachat" else base_url
    return hashlib.sha256(json.dumps([provider, endpoint, resolve_runtime_llm_model(provider, model)], separators=(",", ":")).encode()).hexdigest()


def llm_deployment_profile() -> str:
    profile = env_str("LLM_DEPLOYMENT_PROFILE", "sovereign").strip().lower()
    if profile not in {"sovereign", "international"}:
        raise RuntimeError("llm_deployment_profile_invalid")
    return profile


def _gemini_endpoint() -> str:
    from runtime.effects.llm_effects import gemini_endpoint

    return gemini_endpoint()


def validate_llm_endpoint(*, provider: str, url: str) -> None:
    """Fail closed at client construction and immediately before sealed I/O."""
    normalized = normalize_provider(provider)
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (parsed.scheme != "https" or not host or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
        raise RuntimeError("llm_endpoint_invalid")
    domestic = ("yandex.net", "yandexcloud.net", "yandex.ru", "cloud.ru", "sberbank.ru", "sber.ru")
    extra = tuple(v.strip().lower() for v in env_str("LLM_SOVEREIGN_HOSTS", "").split(",") if v.strip())
    if llm_deployment_profile() == "sovereign":
        if normalized not in {"openai_compat", "yandexgpt", "gigachat"}:
            raise RuntimeError("llm_provider_non_sovereign_host")
        if not any(host == item or host.endswith("." + item) for item in domestic + extra):
            raise RuntimeError("llm_provider_non_sovereign_host")
        return
    if env_str("LLM_ALLOW_FOREIGN_PROVIDERS", "0") != "1":
        raise RuntimeError("llm_international_permission_required")
    approved = {normalize_provider(v) for v in env_str("LLM_INTERNATIONAL_PROVIDERS", "").split(",") if v.strip()}
    if normalized not in approved:
        raise RuntimeError("llm_provider_not_approved")
    hosts = {
        "openai_compat": {"api.openai.com", "foundation-models.api.cloud.ru"},
        "anthropic": {"api.anthropic.com"},
        "gemini": {urlsplit(_gemini_endpoint()).hostname},
        "deepseek": {"api.deepseek.com"},
        "qwen": {"dashscope-intl.aliyuncs.com", "dashscope.aliyuncs.com"},
        "yandexgpt": {"llm.api.cloud.yandex.net"},
        "gigachat": {"gigachat.devices.sberbank.ru"},
    }
    if host not in hosts.get(normalized, set()):
        raise RuntimeError("llm_endpoint_not_approved")


def build_runtime_llm_client(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    timeout_s: int = 20,
    anthropic_version: str | None = None,
    openai_transport: Transport | None = None,
    anthropic_transport: Transport | None = None,
    gigachat_transport: Transport | None = None,
    yandexgpt_transport: Transport | None = None,
) -> LLMClient:
    normalized = normalize_provider(provider)
    base = str(base_url or "").strip()
    key = str(api_key or "").strip()
    default_model = str(model or "").strip()
    if not base:
        raise RuntimeError("llm_base_url_missing")
    if not key:
        raise RuntimeError("llm_api_key_missing")
    if not default_model:
        raise RuntimeError("llm_model_missing")
    validate_llm_endpoint(provider=normalized, url=base)
    default_model = resolve_runtime_llm_model(normalized, default_model)

    client_settings = {"base_url": base, "api_key": key, "default_model": default_model}
    if normalized in {"openai_compat", "gemini", "deepseek", "qwen"}:
        if normalized != "openai_compat" and not base.rstrip("/").endswith("/chat/completions"):
            raise RuntimeError("llm_chat_endpoint_required")
        if openai_transport is None:
            raise RuntimeError("llm_transport_missing:openai_compat")
        return build_openai_compat(**client_settings, transport=openai_transport)
    if normalized == "anthropic":
        if anthropic_transport is None:
            raise RuntimeError("llm_transport_missing:anthropic")
        return build_anthropic_client(**client_settings, transport=anthropic_transport,
                                      anthropic_version=anthropic_version, timeout_s=int(timeout_s or 20))
    if normalized in {"gigachat", "yandexgpt"}:
        transport = gigachat_transport if normalized == "gigachat" else yandexgpt_transport
        if transport is None:
            raise RuntimeError(f"llm_transport_missing:{normalized}")
        factory = build_gigachat_client if normalized == "gigachat" else build_yandexgpt_client
        return factory(**client_settings, transport=transport, timeout_s=int(timeout_s or 20))
    raise RuntimeError(f"llm_provider_unsupported:{normalized}")


class RoutedLLMClient(LLMClient):
    """Runtime adapter: pure core routing plus the actual provider call."""

    def __init__(
        self,
        *,
        router: ModelRouter,
        clients_by_profile_id: Mapping[str, LLMClient],
        policy: ModelPolicy,
        event_store: object,
        budget: object | None = None,
    ) -> None:
        if not has_durable_budget_store(event_store):
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")
        self._router = router
        self._clients = dict(clients_by_profile_id)
        self._policy = policy
        self._event_store = event_store
        self._budget = budget
        self._breaker = ProviderCircuitBreaker()
        self._routing_lock = RLock()

    @staticmethod
    def _route_request(req: LLMRequest) -> ModelRouteRequest:
        metadata = dict(req.metadata or {})
        raw_capabilities = metadata.get("required_model_capabilities") or ()
        return ModelRouteRequest(
            required_capabilities=frozenset(ModelCapability(str(value)) for value in raw_capabilities),
            context_tokens=max(int(metadata.get("context_tokens") or 0), sum(len(m.content.encode("utf-8")) for m in req.messages)),
            estimated_input_tokens=max(int(metadata.get("estimated_input_tokens") or 0), sum(len(m.content.encode("utf-8")) for m in req.messages)),
            estimated_output_tokens=int(metadata.get("estimated_output_tokens") or req.max_tokens or 0),
            privacy_class=str(metadata.get("privacy_class") or "internal"),
            jurisdiction=str(metadata.get("jurisdiction") or "*"),
            preferred_profile_id=str(metadata["preferred_model_profile_id"]) if metadata.get("preferred_model_profile_id") else req.model_profile_id,
            pinned_profile_id=str(metadata["pinned_model_profile_id"]) if metadata.get("pinned_model_profile_id") else None,
        )

    @staticmethod
    def _request_for_profile(req: LLMRequest, decision: ModelRouteDecision) -> LLMRequest:
        metadata = dict(req.metadata or {})
        if metadata.get("request_id") is None:
            # Stable logical identity, independent of selected provider/model.
            identity = tuple(str(metadata.get(k) or "").strip() for k in ("tenant_id", "user_id", "correlation_key", "task_type"))
            if all(identity):
                metadata["request_id"] = "llm-routed-" + hashlib.sha256("\0".join(identity).encode()).hexdigest()[:32]
        metadata.update({
            "model_profile_id": decision.profile.profile_id,
            "model_provider": decision.profile.provider,
            "model_version": decision.profile.model_version,
            "model_policy_id": decision.policy_id,
            "model_policy_version": decision.policy_version,
            "model_fallback_from_profile_id": decision.fallback_from_profile_id,
        })
        return replace(req, model=decision.profile.model, model_profile_id=decision.profile.profile_id, metadata=metadata)

    @staticmethod
    def _response_with_route(response: LLMResponse, decision: ModelRouteDecision) -> LLMResponse:
        raw = dict(response.raw or {})
        raw["model_route"] = {
            "profile_id": decision.profile.profile_id,
            "provider": decision.profile.provider,
            "model": decision.profile.model,
            "model_version": decision.profile.model_version,
            "estimated_cost": decision.estimated_cost,
            "policy_id": decision.policy_id,
            "policy_version": decision.policy_version,
            "fallback_from_profile_id": decision.fallback_from_profile_id,
        }
        return replace(response, raw=raw)

    def _client_for(self, decision: ModelRouteDecision) -> LLMClient:
        try:
            return self._clients[decision.profile.profile_id]
        except KeyError as exc:
            raise RuntimeError(f"model client is not registered for profile: {decision.profile.profile_id}") from exc

    def generate_sync(self, req: LLMRequest) -> LLMResponse:
        with self._routing_lock:
            decision = self._router.route(self._route_request(req), policy=self._policy,
                                          excluded_providers=self._breaker.blocked_providers())
            if not self._breaker.allows(decision.profile.provider):
                raise RuntimeError("LLM_PROVIDER_CIRCUIT_OPEN")
        routed_request = self._request_for_profile(req, decision)
        gateway = AccountedSyncGateway(
            self._client_for(decision),
            event_store=self._event_store,
            provider=decision.profile.provider,
            budget=self._budget,
            classify_provider_failure=True,
        )
        try:
            response = gateway.generate_sync(routed_request)
        except LLMProviderOutcomeUnknown:
            with self._routing_lock:
                self._breaker.record_failure(decision.profile.provider)
            raise
        with self._routing_lock:
            self._breaker.record_success(decision.profile.provider)
        return self._response_with_route(response, decision)

def build_routed_gateway(*, read_value, build_client, event_store, budget):
    raw = read_value("LLM_MODEL_PROFILES_JSON", "").strip()
    rows = json.loads(raw)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 16:
        raise ValueError("LLM_MODEL_PROFILES_INVALID")
    profiles, clients = [], {}
    for row in rows:
        provider = normalize_provider(row["provider"])
        resolved = resolve_runtime_llm_settings(
            provider=provider, read_value=read_value,
            model_override=row["model"],
        )
        _, _, client = build_client(resolved)
        profile = ModelProfile(
            profile_id=row["profile_id"], provider=provider, model=row["model"],
            model_version=row["model_version"],
            capabilities=frozenset(ModelCapability(v) for v in row["capabilities"]),
            input_cost_per_1k_tokens=float(row["input_cost_per_1k_tokens"]),
            output_cost_per_1k_tokens=float(row["output_cost_per_1k_tokens"]),
            max_context_tokens=int(row["max_context_tokens"]),
            quality_score=float(row.get("quality_score", 0)),
            typical_latency_ms=int(row.get("typical_latency_ms", 0)),
            privacy_class=row.get("privacy_class", "internal"),
            jurisdictions=frozenset(row["jurisdictions"]),
        )
        profiles.append(profile)
        clients[profile.profile_id] = client
    return RoutedLLMClient(
        router=ModelRouter(ModelCapabilityRegistry(profiles)), clients_by_profile_id=clients,
        policy=ModelPolicy(allowed_privacy_classes=frozenset({"public", "internal"})),
        event_store=event_store, budget=budget,
    )


__all__ = [
    "CANON_RUNTIME_LLM_NAMESPACE",
    "LLMClient",
    "LLMMessage",
    "LLMRequest",
    "LLMAgent",
    "LLMAgentConfig",
    "AccountedSyncGateway",
    "ModelCapability",
    "ModelCapabilityRegistry",
    "ModelEvaluation",
    "ModelPolicy",
    "ModelProfile",
    "ModelProvider",
    "ModelRouteDecision",
    "ModelRouteRequest",
    "ModelRouter",
    "RoutedLLMClient",
    "Transport",
    "normalize_provider",
    "llm_deployment_profile",
    "validate_llm_endpoint",
    "resolve_runtime_llm_settings",
    "marketing_target_fingerprint",
    "resolve_runtime_llm_model",
    "build_runtime_llm_client",
    "build_routed_gateway",
    "has_durable_budget_store",
]

CANON_RUNTIME_LLM_NAMESPACE = True
install_public_api_alias(__name__)
