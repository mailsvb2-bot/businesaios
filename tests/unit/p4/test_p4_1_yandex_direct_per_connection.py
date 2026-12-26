"""P4-1: Yandex Direct governed path — OAuth/account bound to tenant+business in the single TokenStore,
per-connection readiness (verified rights + execution capability), global production_ready untouched.
Chain: OAuth -> account -> campaign -> group -> rights check -> (DecisionCore op) -> owner approval ->
executor -> AdsWriteGateway -> Ads.add -> Ads.get readback -> actual status. Fake sealed transport only."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

import runtime.ads.connector_wiring as cw
from application.business_flows.ad_proposals import AdDraft, approval_title, approval_verifier
from bootstrap.ads_write_gateway import AdsWriteGateway
from contracts.ad_publication_asset import AdAssetKind, AdAssetSource, AdAssetState, AdPublicationAssetEvidence
from interfaces.ads.registry import CONNECTORS
from interfaces.ads.yandex_direct_governed_execution import DirectPublicationBinding
from reliability.idempotency_store import InMemoryIdempotencyStore

ENV = {"BUSINESAIOS_AD_CONNECTIONS": "1", "YANDEX_DIRECT_CLIENT_ID": "cid", "YANDEX_DIRECT_CLIENT_SECRET_REF": "ref"}


class Tokens:
    def __init__(self):
        self.rows = {}

    async def put(self, *, tenant_id, platform, account_id, token):
        self.rows[(tenant_id, str(getattr(platform, "value", platform)), account_id)] = dict(token)

    async def get(self, *, tenant_id, platform, account_id):
        return self.rows.get((tenant_id, str(getattr(platform, "value", platform)), account_id))

    async def delete(self, *, tenant_id, platform, account_id):
        self.rows.pop((tenant_id, str(getattr(platform, "value", platform)), account_id), None)


@pytest.fixture
def exchanger(monkeypatch):
    class Fake:
        def __init__(self, **_):
            pass

        async def exchange(self, **_):
            return SimpleNamespace(access_token="at", refresh_token="rt", expires_in=3600)
    monkeypatch.setattr(cw, "YandexOAuthExchanger", Fake)


async def _connect(tokens, business_id="b1"):
    ost = InMemoryIdempotencyStore()
    context = (business_id or "", "owner", "owner", "api_key", "key")
    url = cw.start_yandex_direct_oauth(tenant_id="t1", redirect_uri="https://x/cb", env=ENV,
                                     context=context, oauth_store=ost)
    async def own(url, **kwargs):
        return {"result": {"Clients": [{"Login": "acc", "ClientId": 10}]}}

    return await cw.complete_yandex_direct_oauth(
        tenant_id="t1", state=parse_qs(urlparse(url).query)["state"][0], code="c", redirect_uri="https://x/cb", account_id="acc",
        http=None, account_http=SimpleNamespace(post=own), vault=SimpleNamespace(get_secret=lambda ref: "secret"), token_store=tokens, env=ENV,
        business_id=business_id, context=context, oauth_store=ost)


@pytest.mark.asyncio
async def test_flag_off_rejects_new_unscoped_tokens(exchanger, monkeypatch):
    monkeypatch.delenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", raising=False)
    tokens = Tokens()
    with pytest.raises(PermissionError):
        await _connect(tokens)
    assert not tokens.rows


@pytest.mark.asyncio
async def test_connection_is_bound_to_tenant_and_business(exchanger, monkeypatch):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    tokens = Tokens()
    with pytest.raises(PermissionError):
        await _connect(tokens, business_id=None)
    assert (await _connect(tokens))["business_id"] == "b1"
    assert list(tokens.rows) == [("t1", "yandex_direct", "b1::acc")]
    own = await cw.list_ad_connections(tenant_id="t1", account_ids=["acc"], token_store=tokens, business_id="b1")
    other = await cw.list_ad_connections(tenant_id="t1", account_ids=["acc"], token_store=tokens, business_id="b2")
    assert own[0]["connected"] is True and other[0]["connected"] is False
    assert own[0]["production_ready"] is False  # global flag untouched


def _binding():
    return DirectPublicationBinding(
        tenant_id="t1", business_id="b1", account_id="acc", publication_job_id="job-1", execution_reference="exec-1",
        approval_reference="appr-1", campaign_id=7, ad_group_id=11, image_hash="hash-123", title="Консультация",
        description="Запись онлайн", destination_url="https://example.org/book")


def _asset():
    return AdPublicationAssetEvidence(
        tenant_id="t1", business_id="b1", publication_job_id="job-1", asset_id="asset-1", kind=AdAssetKind.IMAGE,
        source=AdAssetSource.UPLOAD, content_type="image/png", sha256="a" * 64, size_bytes=1024,
        state=AdAssetState.READY, provider_image_hash="hash-123")


def _approval(status="approved", title=None):
    draft = AdDraft(draft_id="d1", title="Консультация", text="Запись онлайн", url="https://example.org/book",
                    status="awaiting_approval", approval_id="appr-1", weekly_cap_minor=500000)
    ap = SimpleNamespace(status=status, title=title or approval_title(draft.title, 500000, "RUB"), amount_minor=500000)
    return approval_verifier({"appr-1": ap}, draft)


def _provider(*, grant="YES", campaign_state="ON", group_campaign=7, ad_status="ACCEPTED", currency="RUB"):
    calls = []

    async def read(*, account_id, request, service="ads"):
        calls.append((service, request["method"]))
        if service == "clients":
            return {"result": {"Clients": [{"Login": account_id, "ClientId": 10, "Currency": currency, "Grants": [{"Privilege": "EDIT_CAMPAIGNS", "Value": grant}]}]}}
        if service == "campaigns":
            return {"result": {"Campaigns": [{"Id": 7, "State": campaign_state, "Status": "ACCEPTED"}]}}
        if service == "adgroups":
            return {"result": {"AdGroups": [{"Id": 11, "CampaignId": group_campaign, "Status": "ACCEPTED"}]}}
        return {"result": {"Ads": [{"Id": 109, "AdGroupId": 11, "CampaignId": 7, "Type": "RESPONSIVE_AD",
                                    "Status": ad_status, "State": "ON",
                                    "ResponsiveAd": {"AdImages": [{"AdImageHash": "hash-123"}]}}]}}

    async def send(*, account_id, request):
        calls.append(("ads", request["method"]))
        return {"result": {"AddResults": [{"Id": 109}]}}
    return calls, send, read


def _gateway(writes_enabled=True):
    sink = SimpleNamespace(emit=Mock())
    gw = AdsWriteGateway(registry=SimpleNamespace(get_optional=lambda platform: None),
                         guardrails=SimpleNamespace(allow_apply=lambda **_: True),
                         circuit_breaker=SimpleNamespace(allow=lambda **_: True), sink=sink, writes_enabled=writes_enabled)
    return gw, sink


async def _run(tokens, *, gateway=None, verify=None, store=None, **provider):
    calls, send, read = _provider(**provider)
    gw, sink = gateway or _gateway()
    out = await cw.execute_direct_publication(
        gateway=gw, binding=_binding(), asset=_asset(), verify_approval=verify or _approval(),
        idempotency_store=store or InMemoryIdempotencyStore(), token_store=tokens, send=send, read=read, expected_currency="RUB")
    return out, calls, sink


@pytest.fixture
async def connected(exchanger, monkeypatch):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    tokens = Tokens()
    await _connect(tokens)
    return tokens


@pytest.mark.asyncio
async def test_flag_off_global_gate_stays_closed(exchanger, monkeypatch):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    tokens = Tokens()
    await _connect(tokens)
    monkeypatch.delenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED")
    out, calls, _ = await _run(tokens)
    assert out["reason"] == "provider_write_and_verification_unavailable" and calls == []
    assert CONNECTORS["yandex_direct"]["production_ready"] is False


@pytest.mark.asyncio
async def test_verified_connection_publishes_through_gateway_with_readback(connected):
    out, calls, sink = await _run(connected)
    assert out["status"] == "verified" and out["provider_object_id"] == "109"
    assert calls == [("clients", "get"), ("campaigns", "get"), ("adgroups", "get"), ("ads", "add"), ("ads", "get")]
    assert [call.kwargs["event_type"] for call in sink.emit.call_args_list] == ["ads_plan_acceptance_observed", "ads_publication_verified"]
    assert all(call.kwargs["user_id"] is None for call in sink.emit.call_args_list)
    assert CONNECTORS["yandex_direct"]["production_ready"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"grant": "NO"}, {"campaign_state": "ARCHIVED"}, {"group_campaign": 8}])
async def test_unverified_rights_or_selection_never_write(connected, provider):
    out, calls, _ = await _run(connected, **provider)
    assert out["reason"] == "connection_not_ready" and ("ads", "add") not in calls


@pytest.mark.asyncio
async def test_other_business_or_no_write_capability_is_not_ready(connected):
    other = Tokens()
    other.rows = {("t1", "yandex_direct", "b2::acc"): {"access_token": "x"}}
    out, calls, _ = await _run(other)
    assert out["reason"] == "connection_not_ready" and calls == []
    out, calls, _ = await _run(connected, gateway=_gateway(writes_enabled=False))
    assert out["reason"] == "connection_not_ready" and ("ads", "add") not in calls


@pytest.mark.asyncio
@pytest.mark.parametrize("verify", [lambda: _approval(status="requested"), lambda: _approval(title="другое")])
async def test_owner_approval_is_required(connected, verify):
    out, calls, _ = await _run(connected, verify=verify())
    assert out["reason"] == "owner_approval_not_verified" and ("ads", "add") not in calls


@pytest.mark.asyncio
async def test_replay_never_writes_twice_and_moderation_is_not_published(connected):
    store = InMemoryIdempotencyStore()
    first, _, _ = await _run(connected, store=store, ad_status="MODERATION")
    assert first["reason"] == "provider_publication_unconfirmed"
    again, calls, _ = await _run(connected, store=store)
    assert again["reason"] == "publication_execution_already_reserved" and ("ads", "add") not in calls



@pytest.mark.asyncio
@pytest.mark.parametrize("currency", ["USD", None, "ZZZ"])
async def test_publication_requires_exact_verified_account_currency(connected, currency):
    out, calls, _ = await _run(connected, currency=currency)
    assert out["status"] != "verified" and ("ads", "add") not in calls
