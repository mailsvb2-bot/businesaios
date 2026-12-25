from __future__ import annotations

from datetime import datetime

from core.behavior.builders.base_spinor_factory import aggregate_scope_spinor
from core.behavior.contracts.micro_spinor import MicroSpinor


def build_window_spinor(
    entity_id: str,
    scope_ref: str,
    started_at: datetime,
    ended_at: datetime,
    source_spinors: list[MicroSpinor],
) -> MicroSpinor:
    return aggregate_scope_spinor(entity_id, "window", scope_ref, source_spinors, window=(started_at, ended_at))
