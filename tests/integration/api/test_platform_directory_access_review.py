"""Operator directory: real authenticated HTTP, canonical SQLite facts and append-only audit."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.control_plane_routes import register_control_plane_routes
from application.organization.registry import OrganizationRegistry
from application.public_site.cta_intake import CTALandingIntakeService
from entrypoints.api.admin_route_handlers import AdminRouteHandlers
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.authz_dependencies import AuthzDependencyBundle
from entrypoints.api.control_plane_security_guard import ControlPlaneSecurityGuard
from entrypoints.api.rate_limit_dependencies import RateLimitDependencyBundle
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from entrypoints.api.tenant_route_guards import TenantRouteGuard
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from tenancy.tenant_contract import TenantRecord, TenantStatus
from tenancy.tenant_policy_store import InMemoryTenantPolicyStore
from tenancy.tenant_quota_guard import TenantQuotaGuard
from tenancy.tenant_registry import InMemoryTenantRegistry
from tests.api.test_control_plane_auth_and_guards import _bundle


def test_platform_directory_uses_canonical_membership_and_never_grants_access(tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("API_PLATFORM_OPERATOR_TENANT_IDS", "operator-tenant")
    intake = CTALandingIntakeService()
    onboarded = intake.submit(payload={"business_name": "Old Studio", "email": "not-in-results@example.test"},
                              owner_account_id="owner-account", owner_subject="owner-identity")
    registry = InMemoryTenantRegistry(tuple(TenantRecord(tenant_id=t, display_name=t) for t in
                                           ("operator-tenant", onboarded.tenant_id, "other-tenant", "suspended")))
    registry.set_status(tenant_id="suspended", status=TenantStatus.SUSPENDED)
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test-pepper")
    op_record, operator = keys.issue(tenant_id="operator-tenant", subject="platform-operator", roles=(RoleId.OWNER, RoleId.OPERATOR), scopes=("control_plane:read", "control_plane:admin"))
    _, owner = keys.issue(tenant_id=onboarded.tenant_id, subject="owner", roles=(RoleId.OWNER,))
    _, alien = keys.issue(tenant_id="other-tenant", subject="alien", roles=(RoleId.OWNER, RoleId.OPERATOR), scopes=("control_plane:read", "control_plane:admin"))
    policies = InMemoryTenantPolicyStore()
    policies.save(replace(_bundle("operator-tenant"), quotas={"api_requests_per_hour": 100}))
    security = ApiSecurityOwnerBundle.default(audit_path=tmp_path / "security.jsonl").api_surface_guard
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=ApiKeyPolicy(store=keys)), security_guard=security)
    with SqliteEventStore(str(tmp_path / "canonical.sqlite")) as events:
        organizations = OrganizationRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())
        for tenant, business, name in ((onboarded.tenant_id, onboarded.business_id, "Studio Current"),
                                        ("other-tenant", "studio-alternate", "Studio Alternate"),
                                        ("suspended", "studio-secret", "Studio Suspended")):
            organizations.create(tenant_id=tenant, business_id=business, organization_id=business, name=name,
                                 idempotency_key="create-"+business)
        organizations.archive(tenant_id="other-tenant", business_id="studio-alternate", organization_id="studio-alternate",
                              idempotency_key="archive-alternate")
        def grant(tenant, business, user, role, enabled, timestamp):
            events.append_event({"tenant_id": tenant, "event_id": str(uuid4()), "user_id": "admin", "event_type": "admin_role_set",
                                 "timestamp_ms": timestamp, "source": "test", "payload": {"target_user_id": user, "business_id": business,
                                                                                         "role": role, "enabled": enabled}})
        grant(onboarded.tenant_id, onboarded.business_id, "member-7", "operator", True, 10)
        grant(onboarded.tenant_id, onboarded.business_id, "member-7", "operator", False, 20)
        grant(onboarded.tenant_id, onboarded.business_id, "owner-identity", "owner", True, 30)
        grant("other-tenant", "studio-alternate", "member-7", "operator", True, 40)
        grant("suspended", "studio-secret", "member-7", "owner", True, 50)
        handlers = AdminRouteHandlers(tenant_registry=registry, tenant_policy_store=policies, directory_event_store=events,
                                      business_autonomy_routes=SimpleNamespace(stack={}))
        router = APIRouter()
        register_control_plane_routes(router=router, auth_bundle=auth, authz_bundle=AuthzDependencyBundle.default(),
             tenant_guard=TenantRouteGuard(tenant_registry=registry, require_active_tenant=True, security_guard=security),
             rate_limit_bundle=RateLimitDependencyBundle(tenant_quota_guard=TenantQuotaGuard(policy_store=policies)),
             audit_handlers=None, approval_handlers=None, admin_handlers=handlers, connector_admin_handlers=None,
             provider_admin_handlers=None, metrics_handlers=None, webhook_handlers=None, queue_ops_handlers=None,
             security_guard=ControlPlaneSecurityGuard(security_guard=security))
        app = FastAPI()
        app.include_router(router)
        path = "/control-plane/admin/directory"
        with TestClient(app, base_url="https://testserver") as client:
            def lookup(key, **query):
                return client.post(path, headers={"X-API-Key": key}, json=query)
            for key in (owner, alien):
                assert lookup(key, query_kind="business_name", query="Studio").status_code == 403
            assert client.post(path, json={"query_kind":"business_name", "query":"Studio"}).status_code == 401
            invalid = lookup(operator, query_kind="business_name", query="*")
            assert invalid.status_code == 422, invalid.text
            assert lookup(operator, query_kind="business_name", query="Studio", tenant_id="suspended").status_code == 422
            response = lookup(operator, query_kind="business_name", query="Studio", limit=1)
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            assert response.json()["truncated"] and len(response.json()["matches"]) == 1
            by_user = lookup(operator, query_kind="user_id", query="member-7").json()
            assert by_user["scope"] == "registered_active_tenants"
            matches = {r["business_id"]: r for r in by_user["matches"]}
            assert set(matches) == {onboarded.business_id, "studio-alternate"}
            assert matches[onboarded.business_id]["matched_membership_status"] == "revoked"
            assert matches[onboarded.business_id]["matched_roles"] == []
            assert matches[onboarded.business_id]["business_name"] == "Studio Current"
            assert matches[onboarded.business_id]["active_owner_count"] == 1
            assert matches["studio-alternate"]["matched_membership_status"] == "active"
            assert matches["studio-alternate"]["business_status"] == "archived"
            assert lookup(operator, query_kind="business_id", query="studio-secret").json()["matches"] == []
            assert "not-in-results" not in response.text
            audits = [json.loads(row) for row in (tmp_path / "runtime_state/pilot_applications.jsonl").read_text().splitlines() if '"directory_lookup"' in row]
            assert len(audits) == 3
            assert all("member-7" not in json.dumps(row) and "Studio" not in json.dumps(row) for row in audits)
            assert audits[1]["result_count"] == 2 and audits[1]["owner_account_id"] == "operator:operator-tenant/platform-operator"
            with monkeypatch.context() as unavailable:
                def audit_failed(*args, **kwargs):
                    raise OSError("test audit storage unavailable")
                unavailable.setattr(CTALandingIntakeService, "_put_kind", audit_failed)
                denied = lookup(operator, query_kind="business_name", query="Studio")
                assert denied.status_code == 503 and "matches" not in denied.json()
            keys.revoke(op_record.key_id)
            assert lookup(operator, query_kind="business_name", query="Studio").status_code == 401


def test_business_approval_http_does_not_expose_or_decide_another_business(tmp_path, monkeypatch):
    from dataclasses import replace

    from entrypoints.api.approval_route_handlers import ApprovalRouteHandlers
    from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
    from governance.approval_store import PersistentApprovalStore
    from governance.control_plane_audit_log import PersistentGovernanceAuditLog

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('BAI_WEB_DECISION_INBOX_ENABLED', '1')
    registry = InMemoryTenantRegistry((TenantRecord(tenant_id='shared-tenant', display_name='Shared'),))
    policies = InMemoryTenantPolicyStore()
    policies.save(replace(_bundle('shared-tenant'), quotas={'api_requests_per_hour': 100}))
    keys = PersistentApiKeyStore(path=tmp_path / 'keys.json', pepper='test-pepper')
    policy = ApiKeyPolicy(store=keys)
    _, owner_a = policy.issue_owner_session(tenant_id='shared-tenant', business_id='studio-a', subject='owner-a')
    _, owner_b = policy.issue_owner_session(tenant_id='shared-tenant', business_id='studio-b', subject='owner-b')
    security = ApiSecurityOwnerBundle.default(audit_path=tmp_path / 'security.jsonl').api_surface_guard
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy), security_guard=security)
    handlers = ApprovalRouteHandlers(approval_store=PersistentApprovalStore(tmp_path/'approvals.json'),
                                     audit_log=PersistentGovernanceAuditLog(tmp_path/'approvals-audit.jsonl'))
    def request(business, message):
        return handlers.submit(tenant_id='shared-tenant', subject_type='action_execution', subject_id=message,
                               requested_by='runtime', reason=message, required_role_groups=((RoleId.OWNER,),),
                               metadata={'approval_resume_context': {'business_id': business, 'payload': {'text':message}}})['approval_id']
    id_a, id_b, unknown = request('studio-a','lesson A'), request('studio-b','foreign lesson B'), request('','unbound old request')
    router = APIRouter()
    register_control_plane_routes(router=router, auth_bundle=auth, authz_bundle=AuthzDependencyBundle.default(),
        tenant_guard=TenantRouteGuard(tenant_registry=registry, require_active_tenant=True, security_guard=security),
        rate_limit_bundle=RateLimitDependencyBundle(tenant_quota_guard=TenantQuotaGuard(policy_store=policies)),
        audit_handlers=None, approval_handlers=handlers, admin_handlers=None, connector_admin_handlers=None,
        provider_admin_handlers=ProviderAdminRouteHandlers(service_factory=lambda **_: SimpleNamespace()),
        metrics_handlers=None, webhook_handlers=None, queue_ops_handlers=None,
        security_guard=ControlPlaneSecurityGuard(security_guard=security))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, base_url='https://testserver') as client:
        a, b = {'X-API-Key': owner_a}, {'X-API-Key': owner_b}
        path = '/control-plane/approvals/open'
        r = client.get(path, headers=a, params={'business_id':'studio-b','approval_id':id_b})
        assert r.status_code == 200, r.text
        assert [x['approval_id'] for x in r.json()['records']] == [id_a]
        assert r.json()['lookup'] is None and r.json()['history_count'] == 1
        assert id_b not in r.text and unknown not in r.text and 'foreign lesson B' not in r.text
        inbox = client.get('/control-plane/approvals/owner-inbox', headers=b)
        assert inbox.status_code == 200, inbox.text
        assert [x['approval_id'] for x in inbox.json()['cards']] == [id_b]
        def submit_approval_outcome(key, approval, idem):
            return client.post(f'/control-plane/approvals/{approval}/decide', headers={**key,'X-Idempotency-Key':idem}, json={'outcome':'approve','rationale':'synthetic'})
        denied = submit_approval_outcome(a,id_b,'denied-b')
        assert denied.status_code == 404, denied.text
        assert handlers.get(approval_id=id_b)['status'] == 'requested'
        allowed = submit_approval_outcome(b,id_b,'allowed-b')
        assert allowed.status_code == 200 and allowed.json()['status'] == 'approved', allowed.text
        assert handlers.get(approval_id=id_a)['status'] == 'requested'
        resumed = []
        def synthetic_resume(self, *, tenant_id, approval_id, resolve_only=False):
            assert not resolve_only
            resumed.append((tenant_id, approval_id))
            return {'synthetic': True, 'approval_id': approval_id}
        monkeypatch.setattr(ProviderAdminRouteHandlers, 'resume_approved_message', synthetic_resume)
        resume_path = '/control-plane/provider-runtime/approval-resume'
        denied_resume = client.post(resume_path, headers={**a,'X-Idempotency-Key':'resume-foreign'}, json={'approval_id':id_b})
        assert denied_resume.status_code == 404 and resumed == [], denied_resume.text
        allowed_resume = client.post(resume_path, headers={**b,'X-Idempotency-Key':'resume-own'}, json={'approval_id':id_b})
        assert allowed_resume.status_code == 200 and resumed == [('shared-tenant',id_b)], allowed_resume.text
        submitted = client.post('/control-plane/approvals/submit', headers={**a, 'X-Idempotency-Key':'scoped-submit'},
            json={'subject_type':'change','subject_id':'owner-change','reason':'synthetic request','business_id':'studio-b',
                  'required_role_groups':[['owner']]})
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()['metadata']['business_id'] == 'studio-a'
        hidden = client.get(path, headers=b, params={'approval_id':submitted.json()['approval_id']})
        assert hidden.status_code == 200 and hidden.json()['lookup'] is None, hidden.text
