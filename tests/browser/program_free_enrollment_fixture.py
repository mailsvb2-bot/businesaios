"""Actual signed local free program enrollment; no provider delivery or money."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from crm.customer_registry import CustomerRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from security.secret_vault import build_default_secret_vault


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert runtime.name.startswith("bai-program-enroll-proof-")
    assert Path(os.environ["DATA_DIR"]).resolve() == data
    assert os.environ["BUSINESAIOS_ALLOW_NETWORK"] == "0"
    backend = os.environ["STORAGE_BACKEND"]
    if backend == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert backend == "sqlite"
    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    assert type(store).__name__ == ("PostgresEventStore" if backend == "postgres" else "SqliteEventStore")
    claims = SQLiteIdempotencyStore(data / "fixture-claims.sqlite")
    scope = {"tenant_id": "enrollment-tenant", "business_id": "enrollment-business"}
    actor = "ordinary-owner"
    OrganizationRegistry(event_store=store, idempotency_store=claims).create(
        **scope, organization_id=scope["business_id"], idempotency_key="fixture-org", name="Enrollment proof",
    )
    store.append_event({"tenant_id": scope["tenant_id"], "event_type": "admin_role_set", "user_id": "admin",
        "timestamp_ms": int(time.time() * 1000), "payload": {"business_id": scope["business_id"],
        "target_user_id": actor, "role": "owner", "enabled": True}})
    customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=build_default_secret_vault())
    people = [customers.ensure_customer_identity(**scope, channel="telegram", external_subject=ref).customer.customer_id
              for ref in ("1001001", "1001002")]
    programs = ProgramPublicationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
    program = programs.publish(**scope, actor_id=actor, title="Программа бесплатного зачисления",
        access_mode="free", idempotency_key="fixture-free-program",
        lessons=[{"title": "Урок", "content_kind": "text", "content_ref": "Синтетический материал"}])
    existing_customer = customers.ensure_customer_identity(**scope, channel="telegram", external_subject="1001000").customer.customer_id
    old = programs.enroll_customer(**scope, actor_id=actor, program_id=program["id"], customer_id=existing_customer)
    lesson = dict(**scope, program_id=program["id"], enrollment_id=old["id"], lesson_position=1)
    stamp = old["enrolled_at_ms"] + 1
    programs.record_provider_acceptance(**lesson, provider_key="telegram", approval_id="fixture-approval", decision_id="fixture-sent", provider_message_id="fixture-message", history_id="fixture-history", recorded_at_ms=stamp)
    completed = programs.record_lesson_completion(**lesson, attested_by=actor, decision_id="fixture-completed", recorded_at_ms=stamp+1)
    assert completed["status"] == "completed"
    assert programs.list_enrollments(**scope, program_id=program["id"]) == [old]
    assert old["status"] == "awaiting_delivery" and old["progress"] == [{"position": 1, "status": "pending"}]
    keys = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-program-enrollment"))
    key = keys.issue_owner_session(**scope, subject=actor)[1]
    app = surface.http_app

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def bundle():
        return FileResponse(runtime / "bundle.js", media_type="application/javascript")

    @app.get("/styles.css")
    def styles():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def config():
        return {**scope, "key": key, "program": program["id"], "customers": people, "completed_enrollment": old}

    @app.get("/__fixture__/counts")
    def counts():
        enrollments = programs.list_enrollments(**scope, program_id=program["id"])
        outcomes = [programs.list_lesson_provider_outcomes(**scope, program_id=program["id"], enrollment_id=row["id"])
                    for row in enrollments]
        return {"enrollments": len(enrollments), "outcomes": sum(map(len, outcomes))}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
        ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
