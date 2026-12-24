"""Compatibility wrapper preserving monkeypatchable runtime path."""

from __future__ import annotations

from dataclasses import dataclass, field

from entrypoints.api.business_memory_models import (
    BusinessMemoryGetRequest as BusinessMemoryGetRequest,
)
from entrypoints.api.business_memory_models import (
    BusinessMemoryPatternsResponse as BusinessMemoryPatternsResponse,
)
from entrypoints.api.business_memory_models import (
    BusinessMemoryRecentRunsRequest as BusinessMemoryRecentRunsRequest,
)
from entrypoints.api.business_memory_models import (
    BusinessMemoryRecentRunsResponse as BusinessMemoryRecentRunsResponse,
)
from entrypoints.api.business_memory_models import (
    BusinessMemoryResponse as BusinessMemoryResponse,
)
from entrypoints.api.business_memory_models import (
    BusinessMemorySummaryRequest as BusinessMemorySummaryRequest,
)
from entrypoints.api.business_memory_models import (
    BusinessMemorySummaryResponse as BusinessMemorySummaryResponse,
)
from entrypoints.api.business_memory_route_handlers import (
    BusinessMemoryRouteHandlers as _CanonicalBusinessMemoryRouteHandlers,
)
from entrypoints.api.headless_runtime_provider import (
    HeadlessRuntimeProvider,
    build_headless_runtime_provider,
)
from entrypoints.api.headless_runtime_provider import (
    build_headless_runtime as build_headless_runtime,
)

CANON_API_BUSINESS_MEMORY_ROUTE_HANDLERS_COMPAT = True
CANON_API_BUSINESS_MEMORY_ROUTE_HANDLERS_FINAL_OWNER = "entrypoints.api.business_memory_route_handlers"


def _bootstrap_headless_runtime() -> object:
    return globals()["build_headless_runtime"]()


def _default_runtime_provider() -> HeadlessRuntimeProvider:
    return build_headless_runtime_provider(runtime=_bootstrap_headless_runtime())


@dataclass(frozen=True)
class BusinessMemoryRouteHandlers(_CanonicalBusinessMemoryRouteHandlers):
    """Legacy constructor hook; all requests use the canonical route methods."""
    runtime_provider: HeadlessRuntimeProvider = field(default_factory=_default_runtime_provider)


def build_business_memory_route_handlers(*, runtime_provider: HeadlessRuntimeProvider | None = None) -> BusinessMemoryRouteHandlers:
    return BusinessMemoryRouteHandlers(runtime_provider=runtime_provider or _default_runtime_provider())


__all__ = [
    "BusinessMemoryRouteHandlers",
    "build_business_memory_route_handlers",
    "build_headless_runtime",
]
