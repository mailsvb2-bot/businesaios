"""Actual signed owner scope over the canonical event store; no ad effects."""
from __future__ import annotations

from urllib.parse import parse_qs, quote, unquote, urlsplit

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from adapters.api.fastapi.business_workspace_event_landing_routes import (
    register_business_workspace_event_landing_routes,
)
from application.public_site.event_landing_registry import EventLandingRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from tests.unit.application.public_site.test_event_landing_registry_phase18 import _content

PLAN = {"target_customers": 10, "total_budget": 300, "daily_budget": 20, "target_days": 30,
        "cost_per_entry": 10, "gross_margin_ltv": 300, "expected_monthly_margin_per_customer": 50,
        "stages": [{"name": "lead_to_customer", "conversion_rate": .5, "avg_stage_days": 3, "touchpoints": 1}]}


def test_signed_owner_event_destination_projection_and_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("BAI_PROMOTION_LAUNCH_ENABLED", "1")
    monkeypatch.setenv("BAI_PROMOTION_APPLY_ENABLED", "1")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test-pepper"))
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    def headers(business):
        _, key = policy.issue_owner_session(tenant_id="t", business_id=business, subject="owner")
        return {"X-API-Key": key}
    owner, foreign = headers("a"), headers("b")
    claims = SQLiteIdempotencyStore(tmp_path / "claims.db")
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        registry = EventLandingRegistry(event_store=store, idempotency_store=claims)
        eid = "Весна + 5%&source=foreign#?"
        ids = {"tenant_id": "t", "business_id": "a", "event_id": eid}
        registry.create(**ids, content=_content("My event"), source="manual", idempotency_key="create-a", actor_id="owner")
        registry.create(tenant_id="t", business_id="b", event_id="other", content=_content("Other"), source="manual",
                        idempotency_key="create-b", actor_id="owner")
        def no_provider(*_args):
            raise AssertionError("event destination review must not contact a provider")
        router, app = APIRouter(), FastAPI()
        register_business_workspace_event_landing_routes(router=router, auth_bundle=auth, event_landing_registry=registry)
        register_business_workspace_acquisition_routes(router=router, auth_bundle=auth, event_landing_registry=registry,
                                                      event_store=store, direct_resolver=no_provider)
        app.include_router(router)
        path = "/business-workspace/acquisition-plan"
        with TestClient(app, base_url="https://testserver") as client:
            def plan(revision, h=owner, ident=eid):
                return client.post(path, headers=h, json={**PLAN, "tenant_id": "forged", "business_id": "forged",
                                                        "event_selection": {"event_id": ident, "revision": revision}})
            assert plan(1).status_code == 409
            published = registry.transition(**ids, action="publish", expected_revision=1, idempotency_key="pub-a", actor_id="owner")
            assert plan(published.revision, foreign).status_code == 404
            assert plan(1, ident="other").status_code == 404
            response = plan(published.revision)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["tenant_id"] == "t" and result["business_id"] == "a"
            assert result["calculation_only"] is True and result["write_actions_enabled"] is False
            dest = result["event_destination"]
            assert dest["event_id"] == eid and dest["revision"] == published.revision and dest["published_revision"] == published.published_revision
            parsed = urlsplit(dest["url"])
            assert not (parsed.scheme or parsed.netloc or parsed.fragment)
            assert unquote(parsed.path) == "/public-site/events/t/a/" + eid
            assert parse_qs(parsed.query, strict_parsing=True) == {"source": ["ads"], "campaign_ref": ["event:" + eid]}
            current = client.get("/business-workspace/event-landings/" + quote(eid, safe=""), headers=owner)
            assert current.status_code == 200 and current.json()["advertising_destination"] == dest["url"]
            launch = client.post(path + "/launch", headers=owner, json={"mode": "apply", "plan_input": {**PLAN, "event_selection": {"event_id": eid, "revision": published.revision}}})
            assert launch.status_code == 409 and launch.json()["detail"] == "event_destination_read_only"
            assert plan(True).status_code == 422
            edited = registry.transition(**ids, action="save", expected_revision=published.revision, content=_content("Changed draft"),
                                         source="manual", idempotency_key="save-a", actor_id="owner")
            assert plan(published.revision).status_code == 409
            if edited.is_published:
                assert plan(edited.revision).json()["event_destination"]["published_revision"] == published.published_revision
            unpublished = registry.transition(**ids, action="unpublish", expected_revision=edited.revision,
                                               idempotency_key="unpub-a", actor_id="owner")
            assert plan(unpublished.revision).status_code == 409
            assert client.post(path, headers=owner, json=PLAN).json()["event_destination"] is None
