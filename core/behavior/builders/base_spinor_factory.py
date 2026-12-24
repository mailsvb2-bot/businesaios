from __future__ import annotations

from datetime import UTC, datetime

from core.behavior.contracts.micro_spinor import MicroSpinor
from core.behavior.math.aggregation import aggregate_spinors
from core.behavior.math.complex4 import Complex4
from core.behavior.math.vector_ops import clamp


def spinor_from_scores(intent: float, trust: float, value: float, payment: float) -> Complex4:
    scores = tuple(clamp(v) for v in (intent, trust, value, payment))
    return Complex4(scores, (0.0, 0.0, 0.0, 0.0)).renormalize()

def aggregate_scope_spinor(
    entity_id: str, scope_type: str, scope_ref: str, source_spinors: list[MicroSpinor],
    *, window: tuple[datetime, datetime] | None = None,
) -> MicroSpinor:
    """Canonical aggregate of ordered source spinors and their complete evidence trace."""
    if window is None:
        now = datetime.now(UTC)
        started_at = source_spinors[0].started_at if source_spinors else now
        ended_at = source_spinors[-1].ended_at if source_spinors else now
        spinor_id = f"{scope_type}:{entity_id}:{scope_ref}"
    else:
        started_at, ended_at = window
        spinor_id = f"{scope_type}:{entity_id}:{scope_ref}:{int(started_at.timestamp())}"
    psi = aggregate_spinors([Complex4(s.psi_re, s.psi_im) for s in source_spinors])
    return MicroSpinor(
        spinor_id=spinor_id, entity_id=entity_id, scope_type=scope_type, scope_ref=scope_ref,
        started_at=started_at, ended_at=ended_at,
        psi_re=psi.re, psi_im=psi.im, amplitude=psi.magnitude(), phase=psi.phase(),
        source_event_refs=tuple(ref for s in source_spinors for ref in s.source_event_refs),
        operator_trace=tuple(op for s in source_spinors for op in s.operator_trace),
    )
