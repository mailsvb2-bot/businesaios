"""P4-1 (full chain): web/Telegram business_admin@v1 ops -> DecisionCore -> executor -> ad provider transport
(sealed EffectsHTTPClient, single ads TokenStore) -> AdsReadService for campaigns/groups, image upload + read-back,
publish through the same AdsWriteGateway with per-connection readiness and Ads.get read-back. Fake HTTP only."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import adapters.api.fastapi.business_workspace_acquisition_routes as routes
import runtime.ads.connector_wiring as cw
from application.business_flows import ad_proposals as ap
from bootstrap.ads_write_gateway import AdsWriteGateway
from connectors.platform.ads.vault_env import EnvSecretVault
from interfaces.ads.read_service import AdsReadService
from interfaces.ads.registry import CONNECTORS, AdsConnectorRegistry
from interfaces.ads.yandex_direct_governed_execution import YandexDirectReadConnector
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.admin_ops import _direct_ad_op
from tests.unit.p4.test_p4_1_yandex_direct_per_connection import Tokens

ROOT = Path(__file__).resolve().parents[3]
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 200


class ListingTokens(Tokens):
    async def list_account_ids(self, *, tenant_id, platform):
        return sorted(k[2] for k in self.rows if k[0] == tenant_id and k[1] == str(getattr(platform, "value", platform)))


class Http:
    def __init__(self, ad_status="ACCEPTED"):
        self.calls, self.ad_status = [], ad_status

    async def post_exact(self,url,*,headers,data):
        return {"status":200,"text":json.dumps(await self.post(url,headers=headers,data=data))}

    async def post(self, url, *, headers, data):
        service = url.rsplit("/", 1)[1]
        self.calls.append((service, data["method"], headers.get("Client-Login"), headers.get("Authorization")))
        if service == "clients":
            if headers.get("Client-Login") is None:
                return {"result": {"Clients": [{"Login": "acc2", "ClientId": 10}]}}
            return {"result": {"Clients": [{"Login": "acc", "ClientId": 10, "Currency": "RUB", "Grants": [{"Privilege": "EDIT_CAMPAIGNS", "Value": "YES"}]}]}}
        if service == "campaigns":
            ids = (data["params"]["SelectionCriteria"] or {}).get("Ids")
            return {"result": {"Campaigns": [{"Id": 7, "Name": "Весна", "State": "ON", "Status": "ACCEPTED"}]}} if ids in (None, [7]) else {"result": {"Campaigns": []}}
        if service == "adgroups":
            return {"result": {"AdGroups": [{"Id": 11, "Name": "Йога", "CampaignId": 7, "Status": "ACCEPTED"}]}}
        if service == "adimages":
            if data["method"] == "add":
                return {"result": {"AddResults": [{"AdImageHash": "hash-abc"}]}}
            return {"result": {"AdImages": [{"AdImageHash": "hash-abc", "Name": "x", "Type": "REGULAR"}]}}
        if data["method"] == "add":
            return {"result": {"AddResults": [{"Id": 109}]}}
        return {"result": {"Ads": [{"Id": 109, "AdGroupId": 11, "CampaignId": 7, "Type": "RESPONSIVE_AD", "Status": self.ad_status,
                                    "State": "ON", "ResponsiveAd": {"AdImages": [{"AdImageHash": "hash-abc"}]}}]}}


@pytest.fixture
def direct(monkeypatch, tmp_path):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    monkeypatch.setenv("BAI_PROMOTION_APPLY_ENABLED", "1")
    tokens, http = ListingTokens(), Http()
    tokens.rows[("t1", "yandex_direct", "b1::acc")] = {"access_token": "secret-token"}
    registry = AdsConnectorRegistry()
    sink = SimpleNamespace(emit=Mock())
    gateway = AdsWriteGateway(registry=SimpleNamespace(get_optional=lambda p: None), guardrails=SimpleNamespace(allow_apply=lambda **_: True),
                              circuit_breaker=SimpleNamespace(allow=lambda **_: True), sink=sink, writes_enabled=True)
    transport = cw.DirectAdProviderTransport(read_service=AdsReadService(registry=registry), gateway=gateway, tokens=tokens, http=http,
                                             idempotency_store=InMemoryIdempotencyStore(), staging_dir=tmp_path / "staging",
                                             oauth_vault=EnvSecretVault())
    registry.register(YandexDirectReadConnector(transport_for=transport.transport_for))
    cw.register_ad_provider_transport("t1", transport)
    return SimpleNamespace(transport=transport, http=http, tokens=tokens, sink=sink)


class Effects:
    """RuntimeEffects.ad_provider_action shape (flags on) over the registered transport."""

    def __init__(self):
        self.actions = []

    def ad_provider_action(self, *, tenant_id, action, params, idempotency_key, **_):
        self.actions.append(action)
        out = cw.registered_ad_provider_transport(tenant_id)(action=action, params=params, idempotency_key=idempotency_key, tenant_id=tenant_id)
        return {"ok": bool(out.get("ok")), "status": str(out.get("status") or ""), "action": action, "result": out}


BODY = {"tenant_id": "t1", "user_id": "owner", "business_id": "b1"}
ENV = SimpleNamespace(decision=SimpleNamespace(decision_id="d-1", correlation_id="c-1"))


def _state():
    facts = [ap.draft("Консультация | Запись онлайн | https://example.org/book")]
    drafts = ap.replay(facts)
    consent = ap.consent(drafts, "1 | 5000 RUB", min_weekly_minor=30000)
    facts.append(consent)
    approvals = {consent["approval_id"]: SimpleNamespace(status="approved", title=consent["title"], amount_minor=consent["amount_minor"])}
    return facts, approvals


def _op(facts, approvals, op, arg, effects):
    text, fact = _direct_ad_op(BODY, effects, ENV, ap.replay(facts), approvals, op, arg)
    if fact:
        facts.append(fact)
    return text, fact


@pytest.mark.parametrize("reply",[
    {"result":{}},
    {"result":{"Campaigns":[],"LimitedBy":7}},
    {"result":{"Campaigns":[{"Id":7,"Name":"x","State":"ON","Status":"ACCEPTED"}]*2}},
    {"result":{"Campaigns":[{"Id":True,"Name":"x","State":"ON","Status":"ACCEPTED"}]}},
])
def test_inventory_refuses_incomplete_or_ambiguous_provider_rows(direct,monkeypatch,reply):
    original=direct.http.post_exact
    async def exact(url,**kwargs):
        return {"status":200,"text":json.dumps(reply)} if url.endswith("/campaigns") else await original(url,**kwargs)
    monkeypatch.setattr(direct.http,"post_exact",exact)
    out=direct.transport(action="list_campaigns",params={"business_id":"b1"},idempotency_key="",tenant_id="t1")
    assert not out["ok"] and "campaigns" not in out


def test_inventory_refuses_wrong_group_and_changed_credential(direct,monkeypatch):
    original=direct.http.post_exact
    async def wrong(url,**kwargs):
        if url.endswith("/adgroups"):
            return {"status":200,"text":json.dumps({"result":{"AdGroups":[{"Id":11,"Name":"x","CampaignId":8,"Status":"ACCEPTED"}]}})}
        return await original(url,**kwargs)
    monkeypatch.setattr(direct.http,"post_exact",wrong)
    assert not direct.transport(action="list_ad_groups",params={"business_id":"b1","account_id":"acc","campaign_id":"7"},idempotency_key="",tenant_id="t1")["ok"]
    async def rotate(url,**kwargs):
        out=await original(url,**kwargs)
        if url.endswith("/campaigns"):
            direct.tokens.rows[("t1","yandex_direct","b1::acc")]={"access_token":"synthetic-rotated-token"}
        return out
    monkeypatch.setattr(direct.http,"post_exact",rotate)
    assert not direct.transport(action="list_campaigns",params={"business_id":"b1"},idempotency_key="",tenant_id="t1")["ok"]


def test_full_chain_targets_creative_publish_readback(direct):
    facts, approvals = _state()
    fx = Effects()
    text, fact = _op(facts, approvals, "ad_targets", "", fx)
    assert fact["step"] == "ad_cabinet_campaigns" and fact["campaigns"][0]["campaign_id"] == "7" and "Весна" in text
    assert fact["account_currencies"] == {"acc": "RUB"} and fact["currency_observed_at"] and "acc: RUB" in text
    _, fact = _op(facts, approvals, "ad_targets", "acc | 7", fx)
    assert fact["ad_groups"][0]["ad_group_id"] == "11"
    _, fact = _op(facts, approvals, "ad_target", "1 | acc | 7 | 11", fx)
    assert fact == {"step": "ad_target_selected", "draft_id": fact["draft_id"], "account_id": "acc", "campaign_id": "7", "ad_group_id": "11"}
    staged = direct.transport.stage_creative(tenant_id="t1", business_id="b1", data=PNG, content_type="image/png")
    _, fact = _op(facts, approvals, "ad_creative", f"1 | {staged['sha256']} | image/png", fx)
    assert fact["step"] == "ad_creative_verified" and fact["image_hash"] == "hash-abc" and fact["size_bytes"] == len(PNG)
    direct.http.calls.clear()
    text, fact = _op(facts, approvals, "ad_publish", "1", fx)
    assert fact["step"] == "ad_publish_authorized" and fact["publication"] == {"status": "verified", "provider_object_id": "109"}
    assert "объявление принято и включено" in text and "Показы не проверены" in text
    assert [(c[0], c[1]) for c in direct.http.calls] == [("clients", "get"), ("campaigns", "get"), ("adgroups", "get"), ("ads", "add"), ("ads", "get")]
    assert all(c[2] == "acc" and c[3] == "Bearer secret-token" for c in direct.http.calls)
    assert [call.kwargs["event_type"] for call in direct.sink.emit.call_args_list] == ["ads_plan_acceptance_observed", "ads_publication_verified"]
    assert all(call.kwargs["user_id"] is None for call in direct.sink.emit.call_args_list)
    assert "secret-token" not in repr(facts)  # token never enters a fact
    assert CONNECTORS["yandex_direct"]["production_ready"] is False
    assert ap.replay(facts)[fact["draft_id"]].status == "publish_authorized"


def test_publish_requires_target_creative_and_approval(direct):
    facts, approvals = _state()
    fx = Effects()
    text, fact = _op(facts, approvals, "ad_publish", "1", fx)
    assert fact is None and "/ad_target" in text and fx.actions == []
    text, fact = _op(facts, {}, "ad_publish", "1", fx)
    assert fact is None and fx.actions == []
    text, fact = _op(facts, approvals, "ad_target", "1 | acc | 7 | 99", fx)
    assert fact is None and "не найдена" in text


def test_pending_moderation_then_status_readback_without_second_write(direct):
    facts, approvals = _state()
    fx = Effects()
    _op(facts, approvals, "ad_targets", "acc | 7", fx)
    _op(facts, approvals, "ad_target", "1 | acc | 7 | 11", fx)
    staged = direct.transport.stage_creative(tenant_id="t1", business_id="b1", data=PNG, content_type="image/png")
    _op(facts, approvals, "ad_creative", f"1 | {staged['sha256']} | image/png", fx)
    direct.http.ad_status = "MODERATION"
    text, fact = _op(facts, approvals, "ad_publish", "1", fx)
    assert fact["publication"]["status"] == "pending" and fact["publication"]["provider_object_id"] == "109"
    direct.http.ad_status = "ACCEPTED"
    direct.http.calls.clear()
    text, fact = _op(facts, approvals, "ad_status", "1", fx)
    assert fact["publication"]["status"] == "verified" and [c[1] for c in direct.http.calls] == ["get"]
    text, fact = _op(facts, approvals, "ad_publish", "1", fx)  # already authorized: no second add
    assert fact is None and "add" not in [c[1] for c in direct.http.calls]


def test_other_business_has_no_connection(direct):
    fx = Effects()
    out = direct.transport(action="list_campaigns", params={"business_id": "b2"}, idempotency_key="", tenant_id="t1")
    assert out == {"ok": False, "status": "refused", "error": "direct_connection_missing"}
    assert direct.transport(action="list_campaigns", params={}, idempotency_key="", tenant_id="t1")["error"] == "business_scope_required"
    with pytest.raises(ValueError):
        direct.transport.stage_creative(tenant_id="t1", business_id="b1", data=b"<svg/>", content_type="image/png")
    assert fx.actions == []


def test_build_ads_runtime_registers_sealed_transport_only_behind_flag(monkeypatch, tmp_path):
    from bootstrap.ads_wiring import build_ads_runtime
    from interfaces.ads.effects_http_client import EffectsHTTPClient
    from runtime.tenancy.paths import TenantPaths

    paths = TenantPaths(tenant_id="t-boot", base_root=tmp_path)
    monkeypatch.delenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", raising=False)
    build_ads_runtime(tenant_paths=paths, event_store=None, event_log=None)
    assert cw.registered_ad_provider_transport("t-boot") is None
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    on = build_ads_runtime(tenant_paths=paths, event_store=None, event_log=None)
    direct = cw.registered_ad_provider_transport("t-boot")
    assert isinstance(direct.http, EffectsHTTPClient) and direct.oauth_vault is not None
    assert direct.gateway is on.write_gateway  # the one gateway
    assert set(vars(on)) == {"read", "write_gateway"}  # AdsRuntime surface stays narrow
    assert CONNECTORS["yandex_direct"]["production_ready"] is False


def test_marketing_actions_and_flags():
    from runtime._internal.effects_domains.marketing import AD_MUTATING_ACTIONS, AD_READ_ACTIONS

    assert {"list_campaigns", "list_ad_groups", "ad_status"} <= AD_READ_ACTIONS
    assert {"upload_image", "publish_ad"} <= AD_MUTATING_ACTIONS  # need BAI_AD_SPEND_MUTATIONS_ENABLED + idempotency key


@pytest.fixture
def client(direct, monkeypatch):
    monkeypatch.setattr(routes, "business_owner_scope", lambda **_: (SimpleNamespace(actor_id="owner", subject="owner", session_id="session", metadata={"auth_type":"jwt"}), "t1", "b1"))
    router = APIRouter()
    routes.register_business_workspace_acquisition_routes(router=router, auth_bundle=None, event_store=None)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_web_routes_bind_to_the_current_business(client, direct, monkeypatch):
    view = client.get("/business-workspace/ads/yandex-direct").json()
    assert view["connections"][0]["account_id"] == "acc" and view["connections"][0]["connected"] is True
    assert view["global_production_ready"] is False and view["action"]["business_id"] == "b1"
    staged = client.post("/business-workspace/ads/yandex-direct/creative",
                         json={"content_type": "image/png", "image_b64": base64.b64encode(PNG).decode()}).json()
    assert staged["size_bytes"] == len(PNG) and len(staged["sha256"]) == 64
    assert client.post("/business-workspace/ads/yandex-direct/creative", json={"content_type": "image/png", "image_b64": "!!"}).status_code == 422

    class Fake:
        def __init__(self, **_):
            pass

        async def exchange(self, **_):
            return SimpleNamespace(access_token="new-token", refresh_token=None, expires_in=10)
    monkeypatch.setattr(cw, "YandexOAuthExchanger", Fake)
    monkeypatch.setenv("YANDEX_DIRECT_CLIENT_ID", "cid")
    monkeypatch.setenv("BAI_DOMAIN", "ws.example")
    monkeypatch.setenv("YANDEX_DIRECT_CLIENT_SECRET_REF", "ref")
    monkeypatch.setenv("ref", "secret")
    from urllib.parse import parse_qs, urlparse
    monkeypatch.setenv("BUSINESAIOS_AD_CONNECTIONS", "1")
    start = client.post("/business-workspace/ads/yandex-direct/connect")
    assert start.status_code == 200
    state = parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]
    done = client.post("/business-workspace/ads/yandex-direct/connect/complete",
                       json={"state": state, "code": "c", "account_id": "acc2"})
    assert done.status_code == 200 and done.json()["business_id"] == "b1"
    assert ("t1", "yandex_direct", "b1::acc2") in direct.tokens.rows
    assert "new-token" not in done.text
    monkeypatch.delenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED")
    assert client.get("/business-workspace/ads/yandex-direct").status_code == 404


def test_launch_plan_adds_target_and_creative_steps():
    from headless.acquisition_execution import promotion_apply_plan, promotion_launch_preview

    preview = promotion_launch_preview(plan={"feasible": True, "recommended_daily_budget": 1000.0}, sustainable=True,
                                       provider="yandex_direct", connectors=CONNECTORS, connection_bound=True)
    assert not preview["blockers"] and {"check": "provider_connection_bound", "passed": True} in preview["checks"]
    plan = promotion_apply_plan(preview=preview, ad={"title": "Консультация", "text": "Запись", "url": "https://example.org/b"},
                                min_weekly_minor=30000, target={"account_id": "acc", "campaign_id": "7", "ad_group_id": "11"},
                                creative={"sha256": "a" * 64, "content_type": "image/png"})
    assert [o["op"] for o in plan["operations"]] == ["ad_draft", "ad_target", "ad_creative", "ad_consent", "approve", "ad_publish"]
    with pytest.raises(ValueError):
        promotion_apply_plan(preview=preview, ad={"title": "К", "text": "З", "url": "https://example.org/b"}, min_weekly_minor=30000,
                             target={}, creative={})
    unbound = promotion_launch_preview(plan={"feasible": True, "recommended_daily_budget": 1000.0}, sustainable=True,
                                       provider="yandex_direct", connectors=CONNECTORS, connection_bound=False)
    assert "provider_connection_bound" in unbound["blockers"]


def test_ui_and_telegram_use_the_executor_only():
    ui = (ROOT / "frontend/src/AcquisitionPlanner.jsx").read_text(encoding="utf-8")
    assert "VITE_BAI_DIRECT_CONNECTION" in ui and "api.direct.yandex" not in ui and "oauth.yandex" not in ui
    cabinet = ui[ui.index("export function DirectCabinet"):ui.index("export function AcquisitionPlanner")]
    assert "onExecute(" in cabinet and "fetch(" not in cabinet  # ops go to /actions/execute; no provider call from React
    tg = (ROOT / "core/policies/telegram/routes/business_flow_routes.py").read_text(encoding="utf-8")
    for cmd in ("/ad_targets", "/ad_target", "/ad_creative", "/ad_status"):
        assert f'"{cmd}": ("business_admin@v1"' in tg


def test_cabinet_projection_shows_only_its_drafts_and_verified_status():
    copy = "Консультация | Запись | https://example.org/book"
    a, b = [dict(ap.draft(copy, business_id=scope), business_id=scope) for scope in ("a", "b")]
    checked = {"step": "ad_publication_checked", "publication": {"status": "verified", "provider_object_id": "109"}}
    facts = [ap.draft(copy), a, b, dict(checked, draft_id=a["draft_id"], business_id="a")]
    assert [(r["draft_id"], r["publication"]) for r in routes.direct_cabinet_view(facts, business_id="a")["drafts"]] == [
        (a["draft_id"], checked["publication"]),
    ]
    assert [(r["draft_id"], r["publication"]) for r in routes.direct_cabinet_view(facts, business_id="b")["drafts"]] == [
        (b["draft_id"], None),
    ]


def test_unconfirmed_provider_receipt_never_claims_publication_or_no_spend():
    text, record = ap.publication_outcome({"result": {"status": "blocked", "reason": "publication_outcome_ambiguous"}})
    assert record["status"] == "blocked" and "не подтверждена" in text and "Деньги не тратятся" not in text
    text, record = ap.publication_outcome({"result": {"status": "blocked", "reason": "verification_evidence_persistence_failed",
                                                    "provider_object_id": "109"}})
    assert record["status"] == "pending" and record["provider_object_id"] == "109"
    assert "/ad_status" in text



def test_signed_owner_currency_readback_from_durable_canonical_facts(direct, tmp_path):
    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "key.json", pepper="test-billing"))
    def key(business, tenant="t1"):
        return policy.issue_owner_session(tenant_id=tenant, business_id=business, subject="owner")[1]
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    _, fact = _op([], {}, "ad_targets", "", Effects())
    assert fact["account_currencies"] == {"acc": "RUB"}
    path = str(tmp_path / "facts.sqlite")
    with SqliteEventStore(path) as store:
        store.append_event({"tenant_id": "t1", "user_id": "owner", "source": "test-effect",
                            "event_type": "business_admin@v1", "timestamp_ms": 1, "payload": fact})
        store.append_event({"tenant_id": "t1", "user_id": "owner", "source": "test-effect",
                            "event_type": "business_admin@v1", "timestamp_ms": 2, "payload": {
                                **fact, "business_id": "b2", "account_currencies": {"acc": "USD"}}})
    with SqliteEventStore(path) as store:
        router, app = APIRouter(), FastAPI()
        routes.register_business_workspace_acquisition_routes(router=router, auth_bundle=auth, event_store=store)
        app.include_router(router)
        client = TestClient(app, base_url="https://owner.example")
        url = "/business-workspace/ads/yandex-direct"
        owner, foreign = {"X-API-Key": key("b1")}, {"X-API-Key": key("b2")}
        assert client.get(url).status_code == 401
        before = len(direct.http.calls)
        result = client.get(url, headers=owner).json()
        assert result["account_currencies"] == {"acc": "RUB"}
        assert result["currency_observed_at"] == fact["currency_observed_at"]
        assert result["funding_capabilities"]["funding_api_supported"] is False
        assert result["funding_capabilities"]["supported_funding_currencies"] == []
        assert client.get(url, headers=foreign).json()["account_currencies"] == {}
        assert len(direct.http.calls) == before  # owner GET reads receipts only, never provider
        direct.tokens.rows.pop(("t1", "yandex_direct", "b1::acc"))
        assert client.get(url, headers=owner).json()["account_currencies"] == {}
