from __future__ import annotations

import asyncio
import hashlib
import re
import time
from typing import Any

from core.llm.budget import (
    BudgetCaps,
    EventStoreDailyTokenBudget,
    estimate_request_tokens,
    has_durable_budget_store,
    validated_llm_usage,
)
from core.marketing.llm_telemetry import append_event_sync
from core.telemetry.event_types import LLM_BUDGET_BLOCKED, LLM_COMPLETED, LLM_FAILED, LLM_REQUESTED
from core.telemetry.event_writer import TelemetryContext


class LLMProviderOutcomeUnknown(RuntimeError):
    """Provider invocation started; never retry the same logical request elsewhere."""


class AccountedSyncGateway:
    """Single durable boundary for budget reservation, provider execution and usage."""

    def __init__(self, client: Any, *, event_store: Any, provider: str, budget: Any = None, classify_provider_failure: bool = False) -> None:
        self._client, self._store = client, event_store
        self._classify_provider_failure = classify_provider_failure
        self._provider = str(provider or "").strip()
        if not self._provider:
            raise ValueError("LLM_PROVIDER_ID_REQUIRED")
        if budget is not None and (not isinstance(budget, EventStoreDailyTokenBudget)
                                   or getattr(budget, "_es", None) is not event_store):
            raise ValueError("LLM_BUDGET_STORE_MISMATCH")
        self._budget = budget or EventStoreDailyTokenBudget(event_store=event_store, caps=BudgetCaps())

    @staticmethod
    def _provider_call(client: Any, request: Any) -> Any:
        if callable(sync := getattr(client, "generate_sync", None)):
            return sync(request)
        if callable(generate := getattr(client, "generate", None)):
            return asyncio.run(generate(request))
        raise RuntimeError("LLM_PROVIDER_INTERFACE_UNAVAILABLE")

    def generate_sync(self, request: Any) -> Any:
        meta = raw_meta if isinstance(raw_meta := getattr(request, "metadata", None), dict) else {}
        tenant, user = str(meta.get("tenant_id") or "").strip(), str(meta.get("user_id") or "").strip()
        correlation, task = str(meta.get("correlation_key") or "").strip(), str(meta.get("task_type") or "").strip()
        model = str(getattr(request, "model", "") or "").strip()
        if not all((tenant, user, correlation, task, model)) or not has_durable_budget_store(self._store):
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")

        supplied = meta.get("request_id")
        if supplied is not None and (not isinstance(supplied, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", supplied)):
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")
        request_id = supplied or "llm-gateway-" + hashlib.sha256("\0".join((tenant, user, correlation, task, model)).encode()).hexdigest()[:32]
        estimate = estimate_request_tokens(request)
        ctx = TelemetryContext(tenant_id=tenant, user_id=user, message_id=str(meta.get("message_id") or ""), correlation_id=correlation)
        event_meta = {key: meta[key] for key in ("channel", "locale", "message_id", "prompt_version", "prompt_hash", "task_type") if isinstance(meta.get(key), str) and meta[key].strip() and len(meta[key]) <= 512}

        def record(event_type: str, details: dict, *, required: bool = False) -> None:
            append_event_sync(event_store=self._store, event_type=event_type, ctx=ctx, required=required,
                              payload={"request_id": request_id, "provider": self._provider, "model": model, **event_meta, **details})

        try:
            day = self._budget.reserve(tenant_id=tenant, user_id=user, tokens=estimate, request_id=request_id)
        except Exception as exc:
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE") from exc
        if day is None:
            record(LLM_BUDGET_BLOCKED, {"estimated_tokens": estimate})
            raise RuntimeError("LLM_BUDGET_BLOCKED")

        try:
            record(LLM_REQUESTED, {}, required=True)
        except Exception as exc:
            if not self._budget.cancel_unstarted_reservation(tenant_id=tenant, request_id=request_id, day=day):
                raise RuntimeError("LLM_ACCOUNTING_RESERVATION_CANCEL_FAILED") from exc
            raise RuntimeError("LLM_ACCOUNTING_REQUEST_WRITE_FAILED") from exc

        started = time.monotonic()
        try:
            response = self._provider_call(self._client, request)
        except Exception as exc:
            # Keep the durable reservation: the provider may already have billed.
            try:
                record(LLM_FAILED, {"ok": False, "error_code": "provider_outcome_unknown",
                                    "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                                    "outcome_unknown": True}, required=True)
            except Exception as journal_exc:
                raise RuntimeError("LLM_ACCOUNTING_FAILURE_WRITE_FAILED") from journal_exc
            if self._classify_provider_failure:
                raise LLMProviderOutcomeUnknown("LLM_PROVIDER_OUTCOME_UNKNOWN") from exc
            raise
        usage_obj = getattr(response, "usage", None)
        usage = validated_llm_usage(usage_obj)
        if usage is None:
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")
        prompt, completion, total = usage
        categories = tuple(getattr(usage_obj, key, 0) for key in ("cached_input_tokens", "cache_write_input_tokens", "reasoning_output_tokens"))
        if any(type(value) is not int or value < 0 for value in categories):
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")
        cached, cache_write, reasoning = categories
        if cached + cache_write > prompt or reasoning > completion:
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")
        if self._provider == "anthropic" and (cached or cache_write):
            raise RuntimeError("LLM_ACCOUNTING_UNAVAILABLE")

        raw = source if isinstance(source := getattr(response, "raw", None), dict) else {}
        provider_model = raw.get("model") if isinstance(raw.get("model"), str) else ""
        provider_id = next((raw[key] for key in ("id", "request_id", "requestId") if isinstance(raw.get(key), str)
                            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", raw[key])), "")
        try:
            record(LLM_COMPLETED, {
                    "requested_model": model, "provider_model": provider_model,
                    "provider_model_reported": bool(provider_model),
                    "provider_request_id": provider_id, "provider_request_id_reported": bool(provider_id),
                    "prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total,
                    "usage_schema_version": 2, "cached_input_tokens": cached,
                    "cache_write_input_tokens": cache_write, "reasoning_output_tokens": reasoning,
                    "latency_ms": max(0, int((time.monotonic() - started) * 1000)),
                    "finish_reason": str(getattr(response, "finish_reason", "") or ""),
                    "cache_hit": False, "ok": True, "error_code": "",
                }, required=True)
        except Exception as exc:
            raise RuntimeError("LLM_ACCOUNTING_COMPLETION_WRITE_FAILED") from exc
        if not self._budget.release(tenant_id=tenant, request_id=request_id, day=day):
            raise RuntimeError("LLM_ACCOUNTING_RESERVATION_RELEASE_FAILED")
        return response

    async def generate(self, request: Any) -> Any:
        return await asyncio.to_thread(self.generate_sync, request)
