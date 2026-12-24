"""Platform-layer adapter: event store as a user-data source.

IMPORTANT:
- platform_layer must NOT import core.* (layering lock).
- Therefore we accept a duck-typed event store with minimal required methods.

Required event_store methods:
- iter_events(tenant_id=..., start_ms=..., end_ms=..., user_id=..., event_type=...)
- delete_user_events(tenant_id=..., user_id=...)

This adapter is used by core/privacy services via dependency injection.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

_PLACEHOLDER_TENANTS = {"", "default", "legacy", "none", "null"}


def _require_tenant_id(value: Any) -> str:
    tenant_id = str(value or "").strip()
    if tenant_id.lower() in _PLACEHOLDER_TENANTS:
        raise ValueError("tenant_id is required (strict)")
    return tenant_id


# A refusal must outlive the data it protects: without it the person could be written to again.
KEPT_REFUSALS = frozenset({"partner_unsubscribed"})
# Facts of the business that name the person as its client; exported to them, kept by the business as its accounts.
CLIENT_FACTS = ("bookings@v1", "business_admin@v1", "sales_pipeline@v1", "event_series@v1")


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _step(event: Any) -> str:
    return str((event.get("payload") or {}).get("step") or "") if isinstance(event, dict) else ""


@dataclass(frozen=True)
class EventStoreUserDataSource:
    event_store: Any

    def export(self, req) -> Iterable[dict[str, Any]]:  # req is core.privacy.data_rights.DataExportRequest
        tenant_id = _require_tenant_id(getattr(req, 'tenant_id', ''))
        user_id = str(getattr(req, 'user_id', '') or '')
        start_ms = int(getattr(req, 'start_ms', 0) or 0)
        end_ms = getattr(req, 'end_ms', None)
        if end_ms is not None:
            end_ms = int(end_ms)
        yield from self.event_store.iter_events(tenant_id=tenant_id, start_ms=start_ms, end_ms=end_ms, user_id=user_id)

    def delete(self, req) -> int:  # req is core.privacy.data_rights.DataDeleteRequest
        tenant_id = _require_tenant_id(getattr(req, 'tenant_id', ''))
        user_id = str(getattr(req, 'user_id', '') or '')
        kept = [str(e.get("event_id") or "") for e in self.event_store.iter_events(tenant_id=tenant_id, start_ms=0, user_id=user_id)
                if _step(e) in KEPT_REFUSALS]
        return int(self.event_store.delete_user_events(tenant_id=tenant_id, user_id=user_id, **({"keep_event_ids": kept} if kept else {})))


@dataclass(frozen=True)
class ClientFactsDataSource:
    """What the business recorded about its client (bookings, payments, programs)."""

    event_store: Any

    def export(self, req) -> Iterable[dict[str, Any]]:
        tenant_id, user_id = _require_tenant_id(getattr(req, "tenant_id", "")), str(req.user_id)
        for kind in CLIENT_FACTS:
            for event in self.event_store.iter_events(tenant_id=tenant_id, start_ms=0, event_type=kind):
                if str(event.get("user_id") or "") != user_id and str((event.get("payload") or {}).get("customer_id") or "") == user_id:
                    yield event

    def delete(self, req) -> int:
        return 0


@dataclass(frozen=True)
class DecisionCopiesDataSource:
    """Archived decisions, state snapshots, sent messages and recovery points repeat what the person wrote."""

    event_store: Any
    archive: Any
    snapshots: Any
    outbox: Any
    checkpoints: Any
    current_decision_id: str

    def export(self, req) -> Iterable[dict[str, Any]]:
        return ()

    def delete(self, req) -> int:
        tenant_id = _require_tenant_id(getattr(req, "tenant_id", ""))
        found = {str(e.get("decision_id") or "") for e in self.event_store.iter_events(tenant_id=tenant_id, start_ms=0, user_id=str(req.user_id))}
        # The erasure itself is still running and stays accountable.
        decisions = found - {"", "-", self.current_decision_id}
        for decision_id in decisions:
            snapshot_id = self.archive.delete(decision_id)
            if snapshot_id:
                self.snapshots.delete(snapshot_id)
            self.outbox.delete_finished(decision_id)
        if self.checkpoints is not None:
            self.checkpoints.delete_decisions(tenant_id=tenant_id, decision_ids=decisions)
        return len(decisions)
