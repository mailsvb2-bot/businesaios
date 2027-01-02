"""Isolated signed support consent routes over real HTTPS; no provider calls."""
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_support_case_routes import register_business_workspace_support_case_routes
from application.business_autonomy.support_case_registry import SupportCaseRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from scripts.support.issue_case_operator_access import issue_operator_access


def main():
    root = Path(sys.argv[1]).resolve()
    assert root.name.startswith("bai-support-consent-proof-") and root.is_dir()
    keys = PersistentApiKeyStore(path=root / "keys.json", pepper="local-synthetic-support-consent")
    policy = ApiKeyPolicy(store=keys)
    claims = SQLiteIdempotencyStore(root / "claims.db")
    dsn = os.environ.get("PROOF_POSTGRES_DSN", "")
    if dsn:
        parsed = urlparse(dsn)
        assert parsed.hostname == "127.0.0.1" and parsed.path == "/bai_operator_proof" and parsed.port
    with (PostgresEventStore(dsn, enabled=True) if dsn else SqliteEventStore(str(root / "events.db"))) as events:
        cases = SupportCaseRegistry(event_store=events, idempotency_store=claims)
        auth = AuthDependencyBundle(
            auth_policy=CompositeAuthPolicy(api_key_policy=policy),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=root / "audit.jsonl").api_surface_guard,
        )
        router = APIRouter()
        register_business_workspace_support_case_routes(router=router, auth_bundle=auth, support_cases=cases)
        app = FastAPI()
        app.include_router(router)
        scope = {}
        with TestClient(app, base_url="https://testserver") as client:
            for name in ("a", "b"):
                _, owner_key = policy.issue_owner_session(tenant_id="fixture-tenant", business_id="fixture-"+name, subject="owner-"+name)
                _, operator = issue_operator_access(store=keys, tenant_id="fixture-tenant", business_id="fixture-"+name, operator_id="operator-"+name)
                created = client.post("/business-workspace/support-cases", headers={"X-API-Key": owner_key},
                    json={"category":"technical","summary":"Fixture case "+name,"idempotency_key":"create-"+name})
                assert created.status_code == 200, created.text
                case_id = created.json()["id"]
                claim = client.post("/platform-support/cases/"+case_id+"/claim", headers={"X-API-Key":operator},
                    json={"expected_revision":1,"idempotency_key":"claim-"+name})
                assert claim.status_code == 200, claim.text
                scope[name] = {"key": owner_key, "case": case_id}
                if os.environ.get("PROOF_OPERATOR") == "1":
                    other = client.post("/business-workspace/support-cases", headers={"X-API-Key": owner_key},
                        json={"category":"technical","summary":"Another case "+name,"idempotency_key":"other-"+name})
                    assert other.status_code == 200, other.text
                    scope[name].update(operator=operator, other=other.json()["id"])
            assert client.get("/business-workspace/support-cases/"+scope["a"]["case"]+"/access",
                headers={"X-API-Key":scope["b"]["key"]}).status_code == 404

        @app.get("/")
        def page():
            return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><div id="root"></div><script type="module" src="/bundle.js"></script>')

        @app.get("/bundle.js")
        def bundle():
            return FileResponse(root / "bundle.js", media_type="application/javascript")

        @app.get("/__fixture__/scope")
        def fixture_scope():
            return scope

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            print("SUPPORT_PROOF_PORT", sock.getsockname()[1], flush=True)
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning",
                ssl_certfile=str(root / "cert.pem"), ssl_keyfile=str(root / "key.pem")))
            server.run(sockets=[sock])


if __name__ == "__main__":
    main()
