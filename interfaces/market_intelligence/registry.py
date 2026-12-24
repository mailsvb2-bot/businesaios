from __future__ import annotations

from contracts.platforms.market_intelligence_provider_catalog import (
    MARKET_INTELLIGENCE_ACTION_TO_FAMILY,
    PROVIDER_FAMILY_MAP,
)
from interfaces.common.registry_capability_contract import build_registry_entry
from interfaces.market_intelligence.provider_factory import provider_supported

CANON_MARKET_INTELLIGENCE_REGISTRY = True


_READ_ONLY_ACTIONS = {family: (action,) for action, family in MARKET_INTELLIGENCE_ACTION_TO_FAMILY.items()}

def _entry(name: str, family: str) -> dict[str, object]:
    _ = bool(provider_supported(name))
    return build_registry_entry(
        name=name,
        status='implemented',
        read=True,
        write=False,
        verify=True,
        supports_dry_run=True,
        supports_idempotency=True,
        production_ready=False,
        requires_human_approval=False,
        action_types=_READ_ONLY_ACTIONS[family],
    )


CONNECTORS = {name: _entry(name, family) for name, family in PROVIDER_FAMILY_MAP.items()}


__all__ = ['CANON_MARKET_INTELLIGENCE_REGISTRY', 'CONNECTORS']
