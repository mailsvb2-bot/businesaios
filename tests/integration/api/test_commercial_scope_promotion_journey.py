"""Signed commercial scope preview over the same durable catalog as native promotions."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from application.business_flows import catalog
from application.organization.registry import OrganizationRegistry
from contracts.product_contract import CommercialScope
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("fields", [
    {}, {"scope_type": "BUSINESS", "offering_id": "o"}, {"scope_type": "DIRECTION"},
    {"scope_type": "OFFERING", "offering_ids": ["o"]}, {"scope_type": "OFFERING_GROUP", "offering_ids": []},
    {"scope_type": "OFFERING_GROUP", "offering_ids": ["a", "a"]},
    {"scope_type": "OFFERING_GROUP", "offering_ids": [None]}, {"scope_type": "OFFERING", "offering_id": " "},
])
def test_scope_requires_explicit_type_and_exact_nonempty_selection(fields):
    with pytest.raises((TypeError, ValueError)):
        CommercialScope.from_mapping({"tenant_id": "tenant", "business_id": "business", **fields})


def test_all_four_scope_types_signed_product_promotion_preview_and_reopen(tmp_path):
    path = str(tmp_path / "events.sqlite")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="fixture"))
    tenants = {"a": ("tenant-one", "a", "owner-a"), "b": ("tenant-one", "b", "owner-b"), "c": ("tenant-two", "a", "owner-c")}
    headers = {k: {"X-API-Key": policy.issue_owner_session(tenant_id=t, business_id=b, subject=u)[1]} for k, (t, b, u) in tenants.items()}
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy), security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    idem = InMemoryIdempotencyStore()

    def append(store, t, b, fact, kind="business_admin@v1"):
        store.append_event({"tenant_id": t, "user_id": "fixture", "event_type": kind, "payload": {**fact, "tenant_id": t, "business_id": b}})

    def revoke_or_grant(store, k, enabled):
        t, b, u = tenants[k]
        append(store, t, b, {"target_user_id": u, "role": "owner", "enabled": enabled}, "admin_role_set")

    def open_client(store):
        app, router = FastAPI(), APIRouter()
        class NoAI:
            def run_task(self, *_a, **_kw):
                pytest.fail("scoped draft must not invoke a paid model")
        register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=None, event_store=store, scene_agent=NoAI())
        app.include_router(router)
        return TestClient(app, base_url="https://testserver")

    def prepare_scope(kind, **fields):
        return {"tenant_id": "tenant-one", "business_id": "a", "scope_type": kind, **fields}

    payload = {"campaign_id": "draft-only", "headline": "Untrusted foreign title", "description": "Caller claim", "brand_context": "Neutral", "campaign_goal": "Leads", "kind": "image", "formats": ["square"]}
    endpoint = "/business-workspace/commercial/advertising/creatives/prepare"

    def request(client, scope, user="a", **extra):
        return client.post(endpoint, headers=headers[user], json={**payload, "commercial_scope": scope, **extra})

    with SqliteEventStore(path) as store:
        identifiers = {}
        for k, label in (("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")):
            t, b, _ = tenants[k]
            OrganizationRegistry(event_store=store, idempotency_store=idem).create(tenant_id=t, business_id=b, organization_id=b, name=label, idempotency_key=k)
            revoke_or_grant(store, k, True)
            facts = []
            for title in ("Retail", "Service"):
                fact = catalog.create_direction(catalog.replay(facts), f"{label} {title}")
                facts.append(fact)
                append(store, t, b, fact)
            for title, direction in (("One", "1"), ("Two", "1"), ("Three", "2")):
                fact = catalog.create_offering(catalog.replay(facts), f"individual | {label} {title} | product {label} {title} | {direction}")
                facts.append(fact)
                append(store, t, b, fact)
            c = catalog.replay(facts)
            identifiers[k] = (tuple(c.directions), tuple(c.offerings))
        (d1, d2), (o1, o2, o3) = identifiers["a"]
        (_, _), (foreign, _, _) = identifiers["b"]
        (_, _), (other_tenant, _, _) = identifiers["c"]
        with open_client(store) as client:
            def read(selection, **kwargs):
                r = request(client, selection, **kwargs)
                assert r.status_code == 200, r.text
                result = r.json()
                assert result["draft_only"] and not result["generation_submitted"] and not result["campaign_launched"] and not result["spend_authorized"]
                return result["creatives"]
            business_rows = read(prepare_scope("BUSINESS"))
            assert len(business_rows) == 3 and all(row["commercial_selection"]["offering"] is None for row in business_rows)
            product = read(prepare_scope("OFFERING", offering_id=o1))
            assert len(product) == 3 and {row["headline"] for row in product} == {"Alpha One"}
            assert product[0]["commercial_selection"]["scope"]["direction_id"] == d1
            direction = read(prepare_scope("DIRECTION", direction_id=d1))
            assert len(direction) == 6 and {row["headline"] for row in direction} == {"Alpha One", "Alpha Two"}
            group = read(prepare_scope("OFFERING_GROUP", offering_ids=[o3, o1]))
            assert len(group) == 6 and {row["headline"] for row in group} == {"Alpha One", "Alpha Three"}
            assert read(prepare_scope("OFFERING_GROUP", offering_ids=[o1, o3])) == group
            fingerprint = product[0]["approval_fingerprint"]
            assert fingerprint != group[0]["approval_fingerprint"]
            assert request(client, prepare_scope("OFFERING", offering_id=o1), user="b").status_code == 403
            assert request(client, prepare_scope("OFFERING", offering_id=o1), user="c").status_code == 403
            assert request(client, prepare_scope("OFFERING", offering_id=foreign)).status_code == 422
            assert request(client, prepare_scope("OFFERING", offering_id=other_tenant)).status_code == 422
            assert request(client, prepare_scope("OFFERING_GROUP", offering_ids=[o1, foreign])).status_code == 422
            assert request(client, prepare_scope("OFFERING_GROUP", direction_id=d1, offering_ids=[o1, o3])).status_code == 422
            assert request(client, prepare_scope("OFFERING", direction_id=d2, offering_id=o1)).status_code == 422
            assert request(client, prepare_scope("OFFERING", offering_id=o1), use_ai=True).status_code == 422
            revoke_or_grant(store, "a", False)
            assert request(client, prepare_scope("OFFERING", offering_id=o1)).status_code == 403
            revoke_or_grant(store, "a", True)
    with SqliteEventStore(path) as reopened:
        with open_client(reopened) as client:
            assert request(client, prepare_scope("OFFERING", offering_id=o1)).json()["creatives"] == product
            append(reopened, "tenant-one", "a", {"step": "offering_renamed", "offering_id": o1, "title": "Alpha Renamed"})
            changed = request(client, prepare_scope("OFFERING", offering_id=o1)).json()["creatives"]
            assert changed[0]["headline"] == "Alpha Renamed" and changed[0]["approval_fingerprint"] != fingerprint
            append(reopened, "tenant-one", "a", {"step": "direction_archived", "direction_id": d1})
            assert request(client, prepare_scope("OFFERING", offering_id=o1)).status_code == 422
            assert request(client, prepare_scope("DIRECTION", direction_id=d1)).status_code == 422
            assert request(client, prepare_scope("OFFERING_GROUP", offering_ids=[o1, o3])).status_code == 422
            append(reopened, "tenant-one", "a", {"step": "offering_archived", "offering_id": o3})
            assert request(client, prepare_scope("OFFERING", offering_id=o3)).status_code == 422
