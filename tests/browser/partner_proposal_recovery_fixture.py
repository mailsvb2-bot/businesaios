"""Isolated signed partner advisory browser proof; no external provider or outbound I/O."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.organization.registry import OrganizationRegistry
from application.partner.registry import PartnerRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert runtime.name.startswith("bai-partner-proposal-recovery-") and data == Path(os.environ["DATA_DIR"]).resolve()
    assert os.environ.get("BUSINESAIOS_ALLOW_NETWORK") == "0" and os.environ.get("RUN_MODE") == "demo"
    if os.environ.get("STORAGE_BACKEND") == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert os.environ.get("STORAGE_BACKEND") == "sqlite"
    tenant, actor = "partner-proof-tenant", "partner-proof-owner"
    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    claims = SQLiteIdempotencyStore(data / "partner-claims.sqlite")
    org = OrganizationRegistry(event_store=store, idempotency_store=claims)
    partners = PartnerRegistry(event_store=store, idempotency_store=claims)
    keys = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-proof-pepper"))
    scopes = {}
    for name in ("owner", "foreign"):
        bid = "partner-proof-" + name
        org.create(tenant_id=tenant, business_id=bid, organization_id=bid, name=bid, idempotency_key=bid)
        store.append_event({"tenant_id": tenant, "user_id": "admin", "event_type": "admin_role_set",
                            "payload": {"target_user_id": actor, "role": "owner", "business_id": bid, "enabled": True}})
        scopes[name] = {"tenant_id": tenant, "business_id": bid,
                        "key": keys.issue_owner_session(tenant_id=tenant, business_id=bid, subject=actor)[1]}
    owner_scope = {"tenant_id": tenant, "business_id": scopes["owner"]["business_id"]}
    ids = ("partner-desktop", "partner-mobile")
    for partner_id in ids:
        org.create(**owner_scope, organization_id=partner_id, name=partner_id, idempotency_key="org-" + partner_id)
        partners.create(**owner_scope, partner_id=partner_id, party_kind="organization",
                        party_id=partner_id, idempotency_key="partner-" + partner_id)
    app = surface.http_app

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def bundle():
        return FileResponse(runtime / "bundle.js", media_type="application/javascript")

    @app.get("/styles.css")
    def stylesheet():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def scope():
        return {**scopes, "partner_ids": ids}

    @app.get("/__fixture__/counts")
    def counts():
        return {"events": len(tuple(store.iter_events(tenant_id=tenant))),
                "partners": len(partners.list_for_business(**owner_scope))}

    @app.post("/__fixture__/archive")
    def archive(body: dict):
        partner_id = body["partner_id"]
        assert partner_id in ids
        partners.archive(**owner_scope, partner_id=partner_id, idempotency_key="archive-" + partner_id)
        return {"archived": True}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
