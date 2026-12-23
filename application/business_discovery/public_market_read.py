"""Owner-authorized input data collection through the canonical market loop.

An observation is not a decision, a conversion, or a dispatched commercial action.
The only external request here is a bounded anonymous public-source GET.
"""
from __future__ import annotations

import re
from uuid import uuid4
from collections.abc import Mapping
from typing import Any

from execution.market_intelligence_models import MarketIntelligenceIngestionRequest
from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
from reliability.idempotency_contract import IdempotencyResolution
from reliability.idempotency_scope import build_idempotency_key


class PublicMarketReadConflict(RuntimeError):
    pass


def observe_public_market(*, loop, idempotency_store, tenant_id: str, business_id: str, query: str, idempotency_key: str) -> dict[str, Any]:
    tenant, business = tenant_id.strip(), business_id.strip()
    if not tenant or not business:
        raise ValueError("verified_business_scope_required")
    query = " ".join(query.split())
    if not re.fullmatch(r"[\w -]{3,120}", query, re.UNICODE) or re.search(r"\d{7,}", query):
        raise ValueError("public_market_query_invalid")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", idempotency_key):
        raise ValueError("public_market_idempotency_key_required")
    key = build_idempotency_key(tenant_id=tenant, namespace="business_discovery.public_market",
        operation="observe", key=idempotency_key, semantic_scope={"business_id": business, "query": query})
    owner = "market-observation:" + uuid4().hex
    reservation = idempotency_store.reserve(key=key, owner_id=owner, lease_ttl_seconds=300)
    if reservation.resolution is IdempotencyResolution.REPLAY_COMPLETED:
        recorded = reservation.record.metadata.get("response_payload")
        if not isinstance(recorded, Mapping) or recorded.get("business_id") != business:
            raise PublicMarketReadConflict("public_market_replay_not_available")
        return dict(recorded)
    if reservation.resolution is not IdempotencyResolution.ACCEPTED:
        raise PublicMarketReadConflict(reservation.resolution.value)
    try:
        observation = _read(loop=loop, tenant=tenant, business=business, query=query,
                            idempotency_key=idempotency_key)
    except Exception:
        idempotency_store.mark_failed(key=key, owner_id=owner, reason="public_market_observation_failed")
        raise
    idempotency_store.mark_completed(key=key, owner_id=owner,
        result_ref=observation["observation_id"], metadata_patch={"response_payload": observation})
    return observation


def _read(*, loop, tenant: str, business: str, query: str, idempotency_key: str) -> dict[str, Any]:
    request = MarketIntelligenceIngestionRequest(
        tenant_id=tenant, provider="github_open_products", source_family="content_platform",
        action_type="sync_content_publications", query=query, limit=10,
        metadata={"schedule_occurrence": idempotency_key},
    )
    scope = MarketIntelligenceTenancyScope(tenant_id=tenant, business_id=business,
        allowed_providers=("github_open_products",), max_limit=10)
    result = loop.run(request, tenancy_scope=scope)
    summary = dict(result.get("world_state_patch", {}).get("summary") or {})
    if (result.get("ok") is False or result.get("executed") is False
            or result.get("business_id") != business
            or not result.get("governance", {}).get("provider_validated")
            or summary.get("evidence_kind") != "public_repository_activity" or not summary.get("observed_at")):
        raise RuntimeError("public_market_observation_unverified")
    summary["observation_replayed"] = bool(summary.get("observation_replayed") or result.get("idempotency_hit"))
    rows = []
    for row in result.get("records", []):
        if not isinstance(row, Mapping):
            continue
        evidence = row.get("evidence") or {}
        rows.append({"title": row.get("title"), "url": row.get("url"),
                     "description": row.get("body"), "stars": evidence.get("stars"),
                     "forks": evidence.get("forks"), "updated_at": evidence.get("updated_at")})
    return {"tenant_id": tenant, "business_id": business, "query": query,
            "provider": "github_open_products", "status": "verified_observation",
            "summary": summary, "records": rows, "observation_id": str(result["idempotency_key"]),
            "commercial_action_executed": False, "ad_spend": False}
