"""One owner-authenticated review, verified native private actor, durable consent and withdrawal."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_provider_routes import register_business_workspace_provider_routes
from application.organization.registry import OrganizationRegistry
from core.actions.catalog import build_schema_registry
from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW
from core.events.log import EventLog
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from core.safety.controls.action_budget.models import verified_inbound_reply_scope
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.entrypoints.telegram_longpoll import _world_state_from_update
from runtime.execution.context import execution_business_scope
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


def test_private_native_review_confirms_and_withdraws_same_http_owner_record(tmp_path, monkeypatch):
    monkeypatch.setenv("BAI_WEB_TEAM_ROLES_ENABLED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("PRODUCTION_STRICT_EVENTS", "1")
    monkeypatch.setattr("runtime.entrypoints.telegram_longpoll._configured_telegram_tenant_id", lambda: "t")
    key_path, event_path = tmp_path / "keys.json", str(tmp_path / "events.sqlite")
    store = PersistentApiKeyStore(path=key_path, pepper="test")
    policy = ApiKeyPolicy(store=store)
    _, owner = policy.issue_owner_session(tenant_id="t", business_id="a", subject="owner")
    _, alien = policy.issue_owner_session(tenant_id="t", business_id="elsewhere", subject="another")
    _, participant = store.issue(tenant_id="t", actor_id="42", subject="42", roles=(RoleId.OPERATOR,),
        scopes=("account_consolidation_consent",), metadata={"principal_kind":"user", "business_id":"a"})
    base = "/business-workspace/team/account-consolidation"
    review_id, seq = "0123456789abcdef"*2, 0

    def http_for(events):
        auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
        router = APIRouter()
        register_business_workspace_provider_routes(router=router, auth_bundle=auth,
            provider_admin_handlers=ProviderAdminRouteHandlers(customer_event_store=events))
        app = FastAPI()
        app.include_router(router)
        return TestClient(app, base_url="https://testserver")

    def native(events, actor, command, *, group=False, verified=True, bot="primary", scope="", wrong_actor=None):
        nonlocal seq
        seq += 1
        chat = -100 if group else int(actor)
        update = {"update_id": seq, "message":{"message_id":seq,"date":1700000000,"chat":{"id":chat},
                                               "from":{"id": int(actor)},"text":command}}
        state = _world_state_from_update(update)
        proposed = UnifiedTelegramPolicyV3().propose(state)
        payload = {"tenant_id": "t", **proposed.payload}
        build_schema_registry().validate(proposed.action, payload)
        if proposed.action == "send_message@v1":
            return proposed.payload["text"]
        assert proposed.action == "business_admin@v1" and payload["op"] == "account_review"
        reply = []
        fx = SimpleNamespace(send_message=lambda **kw: (reply.append(kw["text"]), {"ok":True})[1])
        env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex))
        with verified_inbound_reply_scope(tenant_id="t", channel="telegram", user_id=wrong_actor or actor,
                        chat_id=str(chat), update_id=seq, bot_id=bot) if verified else nullcontext(), execution_business_scope(scope):
            handle_business_admin(payload, fx, env, event_store=events)
        return reply[-1]

    with SqliteEventStore(event_path) as events:
        org=OrganizationRegistry(event_store=events,idempotency_store=InMemoryIdempotencyStore())
        for business in ("a","elsewhere"):
            org.create(tenant_id="t",business_id=business,organization_id=business,idempotency_key=business)
        log = EventLog(events, tenant="t")
        for actor,business in (("owner","a"),("another","elsewhere")):
            log.emit(event_type="admin_role_set",source="admin_state",user_id="test",payload={"target_user_id":actor,"role":"owner","enabled":True,"business_id":business})
        for actor, business in (("42","a"),("43","a"),("44","elsewhere")):
            log.emit(event_type="admin_role_set", source="admin_state", user_id="owner",
                payload={"target_user_id":actor,"role":"operator","enabled":True,"business_id":business})
        http = http_for(events)
        headers = {"X-API-Key":owner}
        plan = http.get(base+"?source_user_id=42&target_user_id=43", headers=headers).json()
        pair = {k:plan[k] for k in ("source_user_id","target_user_id","preview_fingerprint")}
        fp = plan["preview_fingerprint"]
        path = base + "/review"
        def post(action, key=owner, **fields):
            return http.post(path, headers={"X-API-Key":key}, json={"action":action,"review_id":review_id,**fields})
        assert post("request", **pair).status_code == 200
        code = f"/accountreview {review_id}"
        assert "42 → 43" in native(events,"42",code)
        assert f"{code} confirm {fp}" in native(events,"43",code)
        for kwargs in ({"verified":False},{"bot":"customer-123"},{"scope":"elsewhere"},{"wrong_actor":"43"}):
            assert "недоступна" in native(events,"42",code+" confirm "+fp,**kwargs)
        assert "недоступна" in native(events,"44",code)
        assert "личном чате" in native(events,"42",code,group=True)
        assert "недоступна" in native(events,"42",code+" confirm "+"0"*64)
        assert "подтверждён" in native(events,"42",code+" confirm "+fp)
        assert "подтверждён" in native(events,"42",code+" confirm "+fp)
        assert post("status",key=alien).status_code == 404
        assert post("status").json()["confirmed_account_ids"] == ["42"]
        assert "подтверждён" in native(events,"43",code+" confirm "+fp)
        assert post("status").json()["both_accounts_confirmed"]
        assert "отозвано" in native(events,"43",code+" withdraw "+fp)
        assert "отозвано" in native(events,"43",code+" withdraw "+fp)
        assert "недоступна" in native(events,"42",code+" confirm "+fp)
        status = post("status").json()
        assert status["withdrawn_account_ids"] == ["43"] and not status["review_valid"] and not status["can_apply"]
        assert len(list(events.iter_events(tenant_id="t",event_type=ACCOUNT_CONSOLIDATION_REVIEW))) == 4

    with SqliteEventStore(event_path) as events:
        http = http_for(events)
        assert post("status").json()["withdrawn_account_ids"] == ["43"]
        review_id = "f"*32
        assert post("request", **pair).status_code == 200
        assert "подтверждён" in native(events,"42",f"/accountreview {review_id} confirm {fp}")
        withdrawal = post("withdraw", key=participant, preview_fingerprint=fp).json()
        assert withdrawal["self_withdrawn"] and not withdrawal["self_confirmed"] and not withdrawal["review_valid"]
        assert not post("status").json()["both_accounts_confirmed"]
        assert len(list(events.iter_events(tenant_id="t",event_type="admin_role_set"))) == 5
        review_id="e"*32
        assert post("request",**pair).status_code==200
        assert "подтверждён" in native(events,"42",f"/accountreview {review_id} confirm {fp}")
        log=EventLog(events,tenant="t")
        log.emit(event_type="admin_role_set",source="admin_state",user_id="test",payload={"target_user_id":"owner","role":"owner","enabled":False,"business_id":"a"})
        assert "недоступна" in native(events,"43",f"/accountreview {review_id} confirm {fp}")
        log.emit(event_type="admin_role_set",source="admin_state",user_id="test",payload={"target_user_id":"owner","role":"owner","enabled":True,"business_id":"a"})
        assert "недоступна" in native(events,"43",f"/accountreview {review_id} confirm {fp}")
        assert not post("status").json()["both_accounts_confirmed"]
