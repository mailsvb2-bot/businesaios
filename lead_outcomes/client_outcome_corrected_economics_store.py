from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from lead_outcomes.client_outcome_commercial_state_store import _OrderLeadStateStore
from registry.base_registry import RegistryBackend

CANON_CLIENT_OUTCOME_CORRECTED_ECONOMICS_STORE = True


class ClientOutcomeCorrectedEconomicsStore(_OrderLeadStateStore):
    def __init__(self, *, backend: RegistryBackend | None = None) -> None:
        super().__init__(kind='client_outcome_corrected_economics', backend=backend)


@dataclass(frozen=True, slots=True)
class ClientOutcomeCorrectedEconomicsService:
    store: ClientOutcomeCorrectedEconomicsStore

    def record_snapshot(
        self,
        *,
        order_id: str,
        lead_id: str,
        now: datetime,
        corrected_revenue_payload: Mapping[str, object],
        reversal_payload: Mapping[str, object] | None,
        refund_preview: Mapping[str, object] | None,
        refund_request: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        economics_status = 'corrected' if reversal_payload is not None else 'uncorrected'
        return self.store.upsert_state(
            order_id=order_id,
            lead_id=lead_id,
            now=now,
            patch={
                'economics_status': economics_status,
                'corrected_revenue': dict(corrected_revenue_payload),
                'reversal': None if reversal_payload is None else dict(reversal_payload),
                'refund_preview': None if refund_preview is None else dict(refund_preview),
                'refund_request': None if refund_request is None else dict(refund_request),
            },
        )

    def get_state(self, *, order_id: str, lead_id: str) -> dict[str, Any] | None:
        return self.store.get_state(order_id=order_id, lead_id=lead_id)
