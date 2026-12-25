"""Existing Sales AI handler -> canonical SQLite facts -> signed owner CRM readback."""
import json
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_provider_routes import register_business_workspace_provider_routes
from application.business_flows import sales_ai as sa
from application.organization.registry import OrganizationRegistry
from crm.customer_registry import CustomerRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.execution.context import execution_business_scope
from runtime.handler_impl.domains.business_flow_ops import (
    handle_business_admin,
    handle_business_ops_summary,
    handle_sales_pipeline,
)
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from security.secret_vault import InMemorySecretVault


def test_sales_ai_readback_is_current_scoped_and_never_egresses_after_optout(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("BAI_CUSTOMER_CARD_SALES_ENABLED", "1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    claims, vault = InMemoryIdempotencyStore(), InMemorySecretVault()
    path = str(tmp_path / "events.sqlite")
    with SqliteEventStore(path) as store:
        owners = OrganizationRegistry(event_store=store, idempotency_store=claims)
        customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        for business, actor in (("a", "100"), ("b", "200")):
            owners.create(tenant_id="t", business_id=business, organization_id=business, name=business, idempotency_key=business)
            store.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "root",
                "payload": {"target_user_id": actor, "role": "owner", "business_id": business, "enabled": True}})
        identity = customers.ensure_customer_identity(tenant_id="t", business_id="a", channel="telegram", external_subject="300")
        other = customers.ensure_customer_identity(tenant_id="t", business_id="b", channel="telegram", external_subject="300")
        calls, replied = [], []
        event_at = int(time.time() * 1000) - 1000

        def track(**kw):
            # Deliberately use the same timestamp for every decision; consent must use durable append order.
            store.append_event({"tenant_id": "t", "timestamp_ms": event_at, **kw})
            return {"ok": True}

        def send(**kw):
            replied.append(kw)
            if kw.get("track_event_type"):
                track(event_type=kw["track_event_type"], payload=kw["track_payload"], user_id=kw["user_id"])
            return {"ok": True, "router_evidence": {"source": "telegram", "message_id": len(replied)}}

        def llm(**kw):
            calls.append(kw)
            return {"ok": True, "text": json.dumps({"intent": "booking", "reply": "Согласуем дату",
                "need_is_specific": True, "purchase_intent_explicit": True, "explicit_human_request": False,
                "sensitive_context": False, "negative_sentiment": False, "purchase_readiness": 0.9, "confidence": 0.95})}

        effects = SimpleNamespace(track_event=track, send_message=send, marketing_llm_complete=llm)
        def run(handler, op, arg, *, actor="100", business="a"):
            env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex))
            extra = {"lead_idempotency_path": str(tmp_path / "draft-claims.jsonl")} if handler is handle_sales_pipeline else {}
            with execution_business_scope(business):
                handler({"tenant_id": "t", "business_id": business, "user_id": actor, "op": op, "arg": arg},
                        effects, env, event_store=store, **extra)
            return replied[-1]

        run(handle_business_admin, "setting", "sales_ai = on")
        run(handle_sales_pipeline, "inbound", "Запись: user@example.org", actor="300")
        facts, _ = sa.read_snapshot(store, "t", "a")
        lead = facts[-1]["lead_id"]
        draft = run(handle_sales_pipeline, "ai", lead)
        button = next(b["callback_data"] for row in draft["reply_markup"]["inline_keyboard"]
                      for b in row if b["callback_data"].endswith(":need"))
        assert len(calls) == 1 and "user@example.org" not in calls[0]["user"]

        keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="sales-ai-test-pepper")
        policy = ApiKeyPolicy(store=keys)
        _, owner_key = policy.issue_owner_session(tenant_id="t", business_id="a", subject="100")
        _, other_key = policy.issue_owner_session(tenant_id="t", business_id="b", subject="200")
        _, support_key = keys.issue(tenant_id="t", subject="support", roles=(RoleId.SUPPORT,),
                                    scopes=("support_case_manage",), ttl_seconds=3600,
                                    metadata={"business_id": "a", "principal_kind": "user"})
        auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
        router = APIRouter()
        register_business_workspace_provider_routes(router=router, auth_bundle=auth,
            provider_admin_handlers=ProviderAdminRouteHandlers(customer_event_store=store, customer_registry=customers))
        app = FastAPI()
        app.include_router(router)
        url = "/business-workspace/customers?customer_id="
        with TestClient(app, base_url="https://testserver") as client:
            owner = {"X-API-Key": owner_key}
            stranger = {"X-API-Key": other_key}
            def current():
                response = client.get(url + identity.customer.customer_id, headers=owner)
                assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
                return response.json()["sales"]["leads"][0]
            assert current()["ai_draft"] == "🤖 Черновик: Согласуем дату"
            assert current()["notes"] == []
            assert client.get(url + identity.customer.customer_id, headers=stranger).status_code == 404
            assert client.get(url + other.customer.customer_id, headers=stranger).json()["sales"]["leads"] == []
            assert client.get(url + identity.customer.customer_id, headers={"X-API-Key": support_key}).status_code == 403
            run(handle_business_admin, "setting", "sales_ai = off")
            assert current()["ai_draft"] is None
            run(handle_business_admin, "setting", "sales_ai = on")
            assert current()["ai_draft"] is None
            run(handle_sales_pipeline, "inbound", "Есть новое обращение", actor="300")
            fresh = run(handle_sales_pipeline, "ai", lead)
            assert "не отправлен клиенту" in fresh["text"] and current()["ai_draft"]
            fresh_button = next(b["callback_data"] for row in fresh["reply_markup"]["inline_keyboard"]
                                for b in row if b["callback_data"].endswith(":need"))
            assert fresh_button != button
            run(handle_sales_pipeline, "optout", f"{lead} | подтвердить")
            assert current()["ai_draft"] is None
            assert "устарел" in run(handle_business_ops_summary, "cockpit", fresh_button)["text"]
            assert "отказался" in run(handle_sales_pipeline, "ai", f"{lead} | вручную")["text"]
            assert len(calls) == 2
