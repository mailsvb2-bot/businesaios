from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.events.log import EventLog
from core.tenancy.normalization import require_tenant_id
from core.tenancy.scope import TenantScope


@dataclass(frozen=True)
class EventLogSink:
    """Adapter from tenant-scoped EventLog into the small EventSink protocol.

    We accept both the current EventLog and the underlying store explicitly
    to avoid reaching into private fields.
    """

    event_store: Any
    default_event_log: EventLog

    def emit(self, *, tenant_id: str, user_id: str | None, event_type: str, payload: dict[str, Any]) -> None:
        tid = require_tenant_id(tenant_id)
        scoped = self.default_event_log if self.default_event_log.tenant_id == tid else EventLog(self.event_store, tenant=TenantScope(tid))
        if scoped.tenant_id != tid:
            raise PermissionError("ads_event_tenant_scope_mismatch")

        scoped.emit(
            event_type=str(event_type),
            source="ads",
            user_id=str(user_id or "system"),
            payload=dict(payload or {}),
        )
