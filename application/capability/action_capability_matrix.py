from __future__ import annotations

from typing import Any

from execution.action_catalog import get_action_spec, known_action_types
from execution.action_contracts import ActionSpec

CANON_ACTION_CAPABILITY_MATRIX = True


# The capability view is the catalog's immutable canonical action descriptor.
ActionCapability = ActionSpec


def get_action_capability(action_type: str) -> ActionCapability:
    return get_action_spec(action_type)

def build_action_capability_matrix() -> tuple[ActionCapability, ...]:
    return tuple(get_action_capability(action_type) for action_type in known_action_types())


def build_action_capability_matrix_payload() -> list[dict[str, Any]]:
    return [entry.as_dict() for entry in build_action_capability_matrix()]


__all__ = [
    'CANON_ACTION_CAPABILITY_MATRIX',
    'ActionCapability',
    'build_action_capability_matrix',
    'build_action_capability_matrix_payload',
    'get_action_capability',
]
