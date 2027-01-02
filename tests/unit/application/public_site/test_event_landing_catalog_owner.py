"""Ordinary signed owner catalogue reads through the existing landing registry."""
from __future__ import annotations

import os
from time import perf_counter
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_event_landing_routes import (
    register_business_workspace_event_landing_routes,
)
from application.public_site.event_landing_registry import EventLandingRegistry
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from tests.unit.application.public_site.test_event_landing_registry_phase18 import _content


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_signed_owner_catalog_replays_all_pages_once(tmp_path, monkeypatch, backend):
    dsn = os.getenv("BAI_TEST_EVENT_CATALOG_POSTGRES_DSN") if backend == "postgres" else None
    if backend == "postgres":
        if not dsn:
            pytest.skip("isolated event-catalog PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == (
            "127.0.0.1", "bai_catalog_test", "/bai_catalog_proof")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    tenant, business = "catalog-" + uuid4().hex, "catalog"
    scope = dict(tenant_id=tenant, business_id=business)
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="fixture-catalog"))
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    _, key = policy.issue_owner_session(**scope, subject="owner")
    headers = {"X-API-Key": key}
    claims = SQLiteIdempotencyStore(tmp_path / "claims.db")
    factory = PostgresEventStore(dsn, enabled=True) if dsn else SqliteEventStore(str(tmp_path / "events.db"))
    with factory as store:
        registry = EventLandingRegistry(event_store=store, idempotency_store=claims)
        # Equal millisecond timestamps force the same durable append ordering as production.
        registry._now = lambda: 1_798_000_000_000
        expected = []
        for number in reversed(range(105)):
            event_id = f"page-{number:03d}"
            args = dict(**scope, event_id=event_id, actor_id="owner")
            initial = f"Мероприятие {number}"
            state = registry.create(**args, content=_content(initial), source="manual", idempotency_key=f"create-{number}")
            if number % 3 != 0:
                state = registry.transition(**args, action="publish", expected_revision=state.revision, idempotency_key=f"publish-{number}")
            if number % 3 == 2:
                state = registry.transition(**args, action="save", expected_revision=state.revision, idempotency_key=f"save-{number}", content=_content(initial + " обновлено"))
                state = registry.transition(**args, action="unpublish", expected_revision=state.revision, idempotency_key=f"unpublish-{number}")
            expected.append({"event_id": event_id, "title": state.draft.hero_title, "status": state.status.value, "revision": state.revision})
        expected = sorted(expected, key=lambda row: row["event_id"])
        original_iter = store.iter_events
        calls = 0
        def counted_iter(**kwargs):
            nonlocal calls
            if kwargs.get("event_type") == BUSINESS_FACT_EVENT_TYPE and kwargs.get("after_append_seq") == 0:
                calls += 1
            return original_iter(**kwargs)
        monkeypatch.setattr(store, "iter_events", counted_iter)
        router, app = APIRouter(), FastAPI()
        register_business_workspace_event_landing_routes(router=router, auth_bundle=auth, event_landing_registry=registry)
        app.include_router(router)
        path = "/business-workspace/event-landings"
        with TestClient(app, base_url="https://testserver") as client:
            for attempt in range(2):
                calls = 0
                started = perf_counter()
                response = client.get(path, headers=headers)
                elapsed = perf_counter() - started
                assert response.status_code == 200, response.text
                assert response.json() == {**scope, "items": expected[:100]}
                print(f"EVENT_LANDING_CATALOG_READ {backend} pass={attempt + 1} pages=100 scans={calls} elapsed={elapsed:.6f}s", flush=True)
                assert calls == 1, "catalogue reload must read canonical facts once, not once per page"
            calls = 0
            assert registry.list_pages(**scope, limit=5) == expected[:5]
            assert calls == 1
            # The normal detail surface remains the very same lifecycle owner.
            detail = client.get(path + "/page-002", headers=headers)
            assert detail.status_code == 200
            assert detail.json()["draft"]["hero_title"] == expected[2]["title"]
            assert detail.json()["revision"] == expected[2]["revision"]
