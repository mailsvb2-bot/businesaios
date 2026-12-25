import asyncio
from urllib.parse import parse_qs, urlparse

import pytest

from interfaces.ads.registry import CONNECTORS
from interfaces.ads.yandex_direct_governed_execution import GovernedYandexDirectConnector
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.ads import connector_wiring as w
from tests.integration.ads.test_phase18_governed_yandex_execution_journey import bound

ENV = {
    "BUSINESAIOS_AD_CONNECTIONS": "1",
    "YANDEX_DIRECT_CLIENT_ID": "cid",
    "YANDEX_DIRECT_CLIENT_SECRET_REF": "vault:yd",
}


class Http:
    def __init__(self):
        self.posts = []

    async def post(self, url, *, headers, data=None):
        if url.endswith("/clients"):
            assert "Client-Login" not in headers
            return {"result": {"Clients": [{"Login": "acc", "ClientId": 10}]}}
        self.posts.append((url, data))
        return {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600}


class Vault:
    def get_secret(self, key):
        assert key == "vault:yd"
        return "secret"


class Store:
    def __init__(self):
        self.items = {}

    async def put(self, *, tenant_id, platform, account_id, token):
        self.items[(tenant_id, platform.value, account_id)] = token

    async def delete(self, *, tenant_id, platform, account_id):
        self.items.pop((tenant_id, platform.value, account_id), None)


CONTEXT = ("b1", "owner", "owner", "api_key", "key")
REDIRECT = "https://x/cb"


def _state(ost, context=CONTEXT):
    return parse_qs(urlparse(w.start_yandex_direct_oauth(tenant_id="t1", redirect_uri=REDIRECT,
        context=context, oauth_store=ost, env=ENV)).query)["state"][0]


def _complete(state, http, store, oauth_store, tenant="t1", context=CONTEXT, env=ENV):
    return asyncio.run(w.complete_yandex_direct_oauth(tenant_id=tenant, state=state, code="c",
        redirect_uri=REDIRECT, account_id="acc", http=http, account_http=http, vault=Vault(), token_store=store,
        env=env, oauth_store=oauth_store, context=context, business_id=context[0]))


def test_oauth_disabled_by_default(tmp_path):
    with pytest.raises(PermissionError):
        w.start_yandex_direct_oauth(tenant_id="t1", redirect_uri=REDIRECT, context=CONTEXT,
                                    oauth_store=SQLiteIdempotencyStore(tmp_path / "state.db"), env={})


def test_oauth_roundtrip_stores_token_and_returns_no_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    path = tmp_path / "state.db"
    ost = SQLiteIdempotencyStore(path)
    state = _state(ost)
    assert len(state) == 43 and _state(ost) != state
    http, store = Http(), Store()
    assert _complete(state, http, store, SQLiteIdempotencyStore(path)) == {
        "platform": "yandex_direct", "account_id": "acc", "connected": True, "business_id": "b1"}
    assert store.items[("t1", "yandex_direct", "b1::acc")]["access_token"] == "AT"
    assert store.items[("t1", "yandex_direct", "b1::acc")]["expires_at_iso"]
    assert http.posts[0][1]["client_secret"] == "secret"
    with pytest.raises(PermissionError):
        _complete(state, http, store, SQLiteIdempotencyStore(path))
    asyncio.run(w.disconnect_ad_connection(tenant_id="t1", account_id="acc", token_store=store, business_id="b1"))
    assert not store.items


def test_list_connections_and_registry_registration():
    from interfaces.ads.registry import AdsConnectorRegistry

    store = Store()
    store.items[("t1", "yandex_direct", "a1")] = {"access_token": "AT"}

    async def get(*, tenant_id, platform, account_id):
        return store.items.get((tenant_id, platform.value, account_id))

    store.get = get
    rows = asyncio.run(w.list_ad_connections(tenant_id="t1", account_ids=["a1", "a2"], token_store=store))
    assert [r["connected"] for r in rows] == [True, False]
    assert "AT" not in repr(rows) and rows[0]["production_ready"] is False

    async def t(**_):
        return {}

    reg = AdsConnectorRegistry()
    reg.register(GovernedYandexDirectConnector(binding=bound(), send=t, read=t))
    assert reg.has("yandex_direct")
    # Real writes stay blocked by the canonical gateway until production readiness is proven.
    assert CONNECTORS["yandex_direct"]["production_ready"] is False


def test_cancelled_and_failed_states_never_reach_provider_again(tmp_path, monkeypatch):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    ost, http, store = SQLiteIdempotencyStore(tmp_path / "state.db"), Http(), Store()
    state = _state(ost)
    with pytest.raises(PermissionError):
        w.cancel_yandex_direct_oauth(tenant_id="t2", state=state, oauth_store=ost, context=CONTEXT,
                                    redirect_uri=REDIRECT, env=ENV)
    w.cancel_yandex_direct_oauth(tenant_id="t1", state=state, oauth_store=ost, context=CONTEXT,
                                redirect_uri=REDIRECT, env=ENV)
    with pytest.raises(PermissionError, match="oauth_state_consumed"):
        _complete(state, http, store, ost)
    assert not http.posts and not store.items

    class Boom(Http):
        async def post(self, url, *, headers, data=None):
            raise RuntimeError("ambiguous")

    state = _state(ost)
    with pytest.raises(RuntimeError):
        _complete(state, Boom(), store, ost)
    with pytest.raises(PermissionError, match="oauth_state_consumed"):
        _complete(state, http, store, ost)
    assert not http.posts and not store.items
