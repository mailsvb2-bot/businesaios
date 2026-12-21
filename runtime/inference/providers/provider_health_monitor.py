from __future__ import annotations

from time import time

from core.telemetry.event_types import LLM_COMPLETED, LLM_FAILED, LLM_REQUESTED
from execution.inference_provider_contract import InferenceProvider, InferenceProviderHealth

CANON_RUNTIME_INFERENCE_PROVIDER_HEALTH_MONITOR = True


class InferenceProviderHealthMonitor:
    def __init__(self, *, providers: dict[str, InferenceProvider]) -> None:
        self._providers = dict(providers)

    def snapshots(self) -> list[InferenceProviderHealth]:
        return [provider.health() for provider in self._providers.values()]

    def floor_score(self) -> float:
        snapshots = self.snapshots()
        if not snapshots:
            return 0.0
        return min(item.availability_score * (1.0 - item.error_rate) for item in snapshots)


def observed_llm_health(*, event_store, tenant_id: str) -> dict:
    """Read tenant-scoped durable observations, never synthetic availability."""
    if not tenant_id or event_store is None:
        return {"status": "unavailable", "providers": []}
    now_ms = int(time() * 1000)
    start_ms = max(0, now_ms - 86_400_000)
    try:
        rows = list(event_store.iter_events(
            tenant_id=tenant_id, start_ms=start_ms, end_ms=now_ms + 1,
            event_types=(LLM_REQUESTED, LLM_COMPLETED, LLM_FAILED), limit=5001,
        ))
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return {"status": "unavailable", "providers": []}
    if len(rows) > 5000:
        return {"status": "window_overflow", "providers": []}
    observations = {}
    for row in rows:
        if row.get("tenant_id") != tenant_id:
            continue
        payload = row.get("payload") or {}
        provider, request = payload.get("provider"), payload.get("request_id")
        if not isinstance(provider, str) or not provider or not isinstance(request, str) or not request:
            continue
        kind = row.get("event_type")
        # Only gateway completions with provider usage count as evidence.
        if kind == LLM_COMPLETED and not (
            payload.get("ok") is True and payload.get("usage_schema_version") == 2
            and type(payload.get("total_tokens")) is int and payload["total_tokens"] > 0
            and payload.get("cache_hit") is False
        ):
            continue
        if kind == LLM_FAILED and payload.get("outcome_unknown") is not True:
            continue
        if kind not in (LLM_REQUESTED, LLM_COMPLETED, LLM_FAILED):
            continue
        key = (provider, request)
        previous = observations.get(key)
        if previous is None or (kind != LLM_REQUESTED and
                (previous[0] == LLM_REQUESTED or row["timestamp_ms"] >= previous[1])):
            observations[key] = (kind, row["timestamp_ms"])
    providers = {}
    for (provider, _), (kind, ts) in observations.items():
        item = providers.setdefault(provider, {"provider": provider, "completed": 0,
            "unknown_outcomes": 0, "pending": 0, "last_observed_ms": 0, "last_status": "unobserved"})
        bucket = {LLM_COMPLETED: "completed", LLM_FAILED: "unknown_outcomes", LLM_REQUESTED: "pending"}[kind]
        item[bucket] += 1
        if ts >= item["last_observed_ms"]:
            item["last_observed_ms"] = ts
            item["last_status"] = {LLM_COMPLETED: "accounted_response_observed", LLM_FAILED: "outcome_unknown",
                                   LLM_REQUESTED: "pending"}[kind]
    return {"status": "observed" if providers else "unobserved", "window_seconds": 86400,
            "providers": [providers[key] for key in sorted(providers)]}
