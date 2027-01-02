"""Actual signed loopback owner budget read; no model, provider or payment invocation."""
from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from core.llm.budget import BudgetCaps, EventStoreDailyTokenBudget
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert runtime.name.startswith("bai-ai-budget-proof-")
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
    scopes = [{"tenant_id": "budget-tenant-a", "business_id": "budget-business-a"},
              {"tenant_id": "budget-tenant-b", "business_id": "budget-business-b"}]
    actor = "ordinary-owner"
    keys = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-ai-budget"))
    for scope in scopes:
        OrganizationRegistry(event_store=store, idempotency_store=claims).create(
            **scope, organization_id=scope["business_id"], idempotency_key="fixture-" + scope["business_id"], name="AI budget proof",
        )
        store.append_event({"tenant_id": scope["tenant_id"], "event_type": "admin_role_set", "user_id": "admin",
            "timestamp_ms": int(time.time() * 1000), "payload": {"business_id": scope["business_id"],
            "target_user_id": actor, "role": "owner", "enabled": True}})
        scope["key"] = keys.issue_owner_session(**scope, subject=actor)[1]
    tenant = scopes[0]["tenant_id"]
    today = datetime.now(UTC).date()
    # Different admission dates remain in the canonical reservation ledger.
    amounts = [(today - timedelta(days=1), 80000),
               (today - timedelta(days=7), 150000),
               (today - timedelta(days=32), 500000)]
    pending = {"revision": 3, "pending": {
        "fixture-" + str(i): {"day": date.isoformat(), "user_id": actor, "tokens": amount}
        for i, (date, amount) in enumerate(amounts)}}
    key = "llm:pending:v2"
    assert store.compare_and_set_setting(tenant_id=tenant, key=key, expected=None, value=pending)
    caps = BudgetCaps()
    budget = EventStoreDailyTokenBudget(event_store=store, caps=caps)
    assert budget.can_spend(tenant_id=tenant, user_id=actor, tokens=12000)
    starts = {"day": today, "week": today - timedelta(days=today.weekday()), "month": today.replace(day=1)}
    expected = [{ "period": period, "reserved_tokens": sum(amount for date, amount in amounts if date >= starts[period]),
                  "tenant_cap": cap}
                for period, cap, _ in caps.periods()]
    assert len(expected) == 3 and expected[0]["reserved_tokens"] == 0
    assert sum(amount for _, amount in amounts) > caps.tenant_tokens_per_day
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
        return {"owner": scopes[0], "other": scopes[1], "expected": expected}

    @app.get("/__fixture__/counts")
    def counts():
        return {"pending": store.get_setting(tenant_id=tenant, key=key),
                "other": store.get_setting(tenant_id=scopes[1]["tenant_id"], key=key),
                "events": [len(tuple(store.iter_events(tenant_id=s["tenant_id"]))) for s in scopes]}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
        ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
