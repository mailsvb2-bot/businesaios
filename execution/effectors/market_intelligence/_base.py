from __future__ import annotations

from dataclasses import dataclass, field, make_dataclass
from typing import Any

from contracts.platforms.market_intelligence_provider_catalog import (
    FAMILY_OPERATIONS,
    MARKET_INTELLIGENCE_ACTION_TO_FAMILY,
)
from execution.effectors.base import ConnectorEffectorBase
from interfaces.market_intelligence.base import MarketIntelConnectorBase


@dataclass
class MarketIntelEffectorBase(ConnectorEffectorBase):
    connector: Any
    operation: str
    source_family: str

    def __post_init__(self) -> None:
        if not isinstance(self.connector, MarketIntelConnectorBase):
            raise TypeError('connector must be a MarketIntelConnectorBase')


__all__ = ['MarketIntelEffectorBase']

def market_effector_type(name: str, action_type: str, connector_type, *, module: str):
    """The existing action/family catalog owns effector metadata and its primary operation."""
    family = MARKET_INTELLIGENCE_ACTION_TO_FAMILY[action_type]
    if connector_type.__dataclass_fields__["source_family"].default != family:
        raise ValueError(f"effector connector/family mismatch: {action_type}")
    fields = [("action_type", "str", action_type), ("external_system", "str", "market_intelligence"),
              ("connector", "object", field(default_factory=connector_type)), ("operation", "str", FAMILY_OPERATIONS[family][0]),
              ("source_family", "str", family)]
    result = make_dataclass(name, fields, bases=(MarketIntelEffectorBase,))
    result.__module__ = module
    return result
