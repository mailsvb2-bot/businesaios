"""Signed synthetic owner calendar, no provider sends or payment operations."""
from __future__ import annotations

import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.business_flows import publications as pb
from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert runtime.name.startswith("bai-publication-locator-proof-")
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
    scopes = [{"tenant_id": "calendar-tenant-a", "business_id": "calendar-business-a"},
              {"tenant_id": "calendar-tenant-b", "business_id": "calendar-business-b"}]
    actor = "ordinary-owner"
    keys = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-publication-locator"))
    now = int(time.time() * 1000)
    selected = []
    for scope in scopes:
        OrganizationRegistry(event_store=store, idempotency_store=claims).create(
            **scope, organization_id=scope["business_id"], idempotency_key="fixture-" + scope["business_id"], name="Calendar proof", timezone_name="UTC",
        )
        store.append_event({"tenant_id": scope["tenant_id"], "event_type": "admin_role_set", "user_id": "admin",
            "timestamp_ms": now, "payload": {"business_id": scope["business_id"],
            "target_user_id": actor, "role": "owner", "enabled": True}})
        scope["key"] = keys.issue_owner_session(**scope, subject=actor)[1]
        pubs = {}
        for i in range(22 if scope is scopes[0] else 1):
            fact = pb.draft(pubs, f"vk Fixture {i:02} | Synthetic body {i}", now_ms=now-10000+i, business_id=scope["business_id"])
            assert fact
            store.append_event({"tenant_id": scope["tenant_id"], "event_type": "business_admin@v1", "user_id": actor,
                "timestamp_ms": now-10000+i, "payload": {"business_id": scope["business_id"], **fact}})
            pubs.update(pb.replay([fact]))
            if scope is scopes[0] and i < 2:
                selected.append(fact["pub_id"])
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
        return {"owner": scopes[0], "other": scopes[1], "selected": selected}

    @app.get("/__fixture__/state")
    def state():
        facts = pb.facts(store, scopes[0]["tenant_id"], scopes[0]["business_id"])
        return {"count": len(facts), "rows": [asdict(row) for row in pb.ordered(pb.replay(facts))]}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
        ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
