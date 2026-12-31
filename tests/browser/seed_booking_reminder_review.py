"""Isolated synthetic booking history for an actual owner Web readback."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from application.business_flows import bookings as bk
from application.business_flows import event_notifications as booking_delivery
from application.business_flows.projection import flow_payloads
from application.organization.registry import OrganizationRegistry
from core.events.log import EventLog
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
from runtime.business_autonomy.provider_sync_history import ProviderSyncHistory
from tests.support.owner_access import owner_access


def main():
    directory, intake, tenant, business, user, channel = sys.argv[1:]
    root = Path(directory).resolve()
    dsn = urlparse(os.environ.get("POSTGRES_DSN") or os.environ.get("DATABASE_URL", ""))
    if (not root.is_dir() or not root.name.startswith("businessaios-browser-e2e-") or dsn.hostname != "127.0.0.1"
            or dsn.path != "/bai_booking_reminder_proof" or os.environ.get("BUSINESAIOS_ALLOW_NETWORK") != "0"
            or not re.fullmatch(r"cta-[0-9a-f]{16}", intake) or channel not in {"vk", "max"}
            or (tenant,business,user) != tuple(f"{kind}-{intake}" for kind in ("tenant","business","user"))):
        raise RuntimeError("isolated_synthetic_booking_fixture_required")
    scope = {"tenant_id":tenant,"business_id":business}
    claims = InMemoryIdempotencyStore()
    store, stack = build_canonical_ontology_event_store(None)
    with stack:
        OrganizationRegistry(event_store=store,idempotency_store=claims).create(**scope,organization_id=business,idempotency_key="reminder-owner")
        owner_access(store,tenant,business,True,actor=user)
        log = EventLog(store,tenant=tenant)
        now = int(time.time()*1000)
        history = ProviderSyncHistory()
        def emit(fact):
            log.emit(event_type="bookings@v1",source="synthetic-booking-browser-fixture",user_id=user,timestamp_ms=now,payload={**scope,**fact})
        for sid, number in (("proof-slot","778"),("unknown-slot","779")):
            emit({"step":"slot_opened","slot_id":sid,"title":"Confirmed service" if sid=="proof-slot" else "Unknown service",
                  "duration_min":60,"starts_at_ms":now+2*3600000})
            slots=bk.replay(flow_payloads(store,event_type="bookings@v1",**scope))
            emit(bk.book(slots,slots[sid],customer_id=bk.booking_customer_key(number,channel,"901"),now_ms=now))
        slot=bk.replay(flow_payloads(store,event_type="bookings@v1",**scope))["proof-slot"]
        for minutes in (1440,180):
            provider,job_id,_=booking_delivery.native_reminder_job(slot,minutes,tenant,business)
            history.append({**scope,"provider_key":provider,"queue_job_id":job_id,"operation":"message_send","mode":"live",
                            "status":"live_executed","accepted":True,"recorded_at_utc":datetime.now(UTC).isoformat(),
                            "parsed_response":{"resource_id":"synthetic-receipt-"+str(minutes),
                                               **({"delivery_state":"delivered"} if minutes==1440 else {})}})
        print("BOOKING_REMINDER_FIXTURE_OK "+json.dumps({"slot_id":slot.slot_id,"revision":slot.revision}))


if __name__ == "__main__":
    main()
