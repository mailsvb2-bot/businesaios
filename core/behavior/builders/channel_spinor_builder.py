from __future__ import annotations

from core.behavior.builders.base_spinor_factory import aggregate_scope_spinor
from core.behavior.contracts.micro_spinor import MicroSpinor


def build_channel_spinor(entity_id: str, channel: str, source_spinors: list[MicroSpinor]) -> MicroSpinor:
    return aggregate_scope_spinor(entity_id, "channel", channel, source_spinors)
