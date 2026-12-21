from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Json = dict[str, Any]


@dataclass(frozen=True)
class LLMTaskContext:
    """Stable, serializable context for LLM tasks."""

    tenant_id: str
    user_id: str = ""
    product_id: str = ""
    locale: str = "ru"

    business: Json = field(default_factory=dict)
    offer: Json = field(default_factory=dict)
    audience: Json = field(default_factory=dict)
    campaign: Json = field(default_factory=dict)
    metrics: Json = field(default_factory=dict)
    constraints: Json = field(default_factory=dict)

    context_provenance: Json = field(default_factory=dict)
    context_evidence_ids: Json = field(default_factory=dict)
    context_privacy_classes: Json = field(default_factory=dict)
    context_observed_at: Json = field(default_factory=dict)
    context_critical_fields: tuple[str, ...] = ()

    correlation_key: str = ""
    engineering: Json = field(default_factory=dict)


@dataclass(frozen=True)
class LLMTaskResult:
    """Normalized task result."""

    text: str
    json: Json = field(default_factory=dict)
    meta: Json = field(default_factory=dict)
