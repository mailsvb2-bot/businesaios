from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from interfaces.ads.token_store_adapter import AsyncTokenStoreAdapter
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.ads import connector_wiring as wiring
from runtime.platform.outbox.ads_token_store_sqlite import SqliteAdsTokenStore
from security.key_provider_sqlite import SqliteKeyProvider, SqliteKeyProviderBackend
from security.secret_vault import SqliteSecretVault
from security.secret_vault_sqlite import SqliteSecretVaultBackend

BASE = "/business-workspace/ads/yandex-direct"


@pytest.fixture
def journey(tmp_path, monkeypatch):
    for k, v in {"BAI_ADS_PER_CONNECTION_READINESS_ENABLED": "1", "BUSINESAIOS_AD_CONNECTIONS": "1",
                 "YANDEX_DIRECT_CLIENT_ID": "app", "YANDEX_DIRECT_CLIENT_SECRET_REF": "ref",
                 "BAI_AD_OAUTH_REDIRECT_URI": "https://owner.example/oauth/yandex-direct/callback"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH", str(tmp_path / "master.key"))
    key_path = tmp_path / "keys.json"
    config = dict(path=key_path, pepper="synthetic-key-pepper")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(**config))

    def issue(tenant="ta", business="ba", subject="alice"):
        return policy.issue_owner_session(tenant_id=tenant, business_id=business, subject=subject)[1]

    keys = [issue(), issue(), issue(business="bb"), issue(subject="bob"), issue(tenant="tb")]
    posts = []

    class Http:
        async def post(self, url, *, headers, data=None):
            if url.endswith("/clients"):
                assert "Client-Login" not in headers
                return {"result": {"Clients": [{"Login": "cabinet", "ClientId": 10}]}}
            posts.append(data["code"])
            if data["code"] == "ambiguous":
                raise RuntimeError("exchange unavailable")
            return {"access_token": "fixture-at", "refresh_token": "fixture-rt", "expires_in": 600}

    def restart():
        vault = SqliteSecretVault(SqliteSecretVaultBackend(tmp_path / "vault.sqlite3"),
            key_provider=SqliteKeyProvider(SqliteKeyProviderBackend(tmp_path / "vault-keys.sqlite3")))
        tokens = AsyncTokenStoreAdapter(SqliteAdsTokenStore(tmp_path / "fake-token.db", vault=vault))
        direct = wiring.DirectAdProviderTransport(
            read_service=None, gateway=None, tokens=tokens, http=Http(), idempotency_store=None,
            staging_dir=tmp_path / "staging", oauth_http=Http(),
            oauth_vault=SimpleNamespace(get_secret=lambda _: "test-app-secret"))
        monkeypatch.setitem(wiring._AD_PROVIDER_TRANSPORTS, "ta", direct)
        monkeypatch.setitem(wiring._AD_PROVIDER_TRANSPORTS, "tb", direct)
        auth = AuthDependencyBundle(
            auth_policy=CompositeAuthPolicy(api_key_policy=ApiKeyPolicy(store=PersistentApiKeyStore(**config))),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
        router = APIRouter()
        register_business_workspace_acquisition_routes(router=router, auth_bundle=auth)
        app = FastAPI()
        app.include_router(router)
        return TestClient(app, base_url="https://owner.example"), direct

    return keys, posts, restart, tmp_path


def start(api, key):
    response = api.post(BASE + "/connect", headers={"X-API-Key": key})
    assert response.status_code == 200, response.text
    return parse_qs(urlparse(response.json()["authorize_url"]).query)["state"][0]


def complete(api, key, state, code="synthetic-code", account="cabinet"):
    return api.post(BASE + "/connect/complete", headers={"X-API-Key": key},
                    json={"state": state, "code": code, "account_id": account})


def test_exact_scope_restart_and_no_secrets_in_state(journey, monkeypatch):
    keys, posts, restart, path = journey
    api, _ = restart()
    state = start(api, keys[0])
    assert len(state) == 43 and start(api, keys[0]) != state
    assert api.post(BASE + "/connect", json={}).status_code == 401
    assert complete(api, keys[0], "x" * 43).status_code == 403
    for wrong in keys[1:]:
        assert complete(api, wrong, state).status_code == 403
    monkeypatch.setenv("YANDEX_DIRECT_CLIENT_ID", "different-app")
    assert complete(api, keys[0], state).status_code == 403
    monkeypatch.setenv("YANDEX_DIRECT_CLIENT_ID", "app")
    monkeypatch.setenv("BAI_AD_OAUTH_REDIRECT_URI", "https://wrong.example/callback")
    assert complete(api, keys[0], state).status_code == 403
    monkeypatch.setenv("BAI_AD_OAUTH_REDIRECT_URI", "https://owner.example/oauth/yandex-direct/callback")
    assert not posts
    wrong_account_state = start(api, keys[0])
    assert complete(api, keys[0], wrong_account_state, account="foreign").status_code == 403
    assert api.get(BASE, headers={"X-API-Key": keys[0]}).json()["connections"] == []
    posts.clear()

    api, _ = restart()
    result = complete(api, keys[0], state)
    assert result.status_code == 200, result.text
    assert result.json()["business_id"] == "ba"
    assert posts == ["synthetic-code"]
    api, direct = restart()
    assert complete(api, keys[0], state).status_code == 403
    assert posts == ["synthetic-code"]
    assert api.get(BASE, headers={"X-API-Key": keys[0]}).json()["connections"][0]["connected"]
    assert api.get(BASE, headers={"X-API-Key": keys[2]}).json()["connections"] == []
    for f in [*path.glob("staging.oauth.sqlite3*"), *path.glob("vault*.sqlite3*"), *path.glob("fake-token.db*"), path / "audit.jsonl"]:
        content = Path(f).read_bytes()
        assert all(secret not in content for secret in (state.encode(), b"synthetic-code", b"fixture-at", b"fixture-rt", b"test-app-secret"))
    assert direct.oauth_store.path.is_file()


def test_expired_and_ambiguous_callback_require_new_attempt(journey, monkeypatch):
    keys, posts, restart, _ = journey
    api, _ = restart()
    state = start(api, keys[0])
    monkeypatch.setattr(wiring, "STATE_MAX_AGE_SEC", 0)
    assert complete(api, keys[0], state).status_code == 403
    assert not posts
    monkeypatch.setattr(wiring, "STATE_MAX_AGE_SEC", 900)
    state = start(api, keys[0])
    assert complete(api, keys[0], state, "ambiguous").status_code == 502
    api, _ = restart()
    assert complete(api, keys[0], state).status_code == 403
    assert posts == ["ambiguous"]
    assert complete(api, keys[0], start(api, keys[0])).status_code == 200


def test_atomic_claim_across_independent_sqlite_store_instances(journey):
    keys, posts, restart, _ = journey
    api, d1 = restart()
    state = start(api, keys[0])
    api2, d2 = restart()
    # Independent worker-equivalent SQLite connections; server-side claim is the only lock.
    # Route registry is process-local, direct worker scope tested by calling canonical claim through two stores.
    assert d1.oauth_store is not d2.oauth_store
    original = d2.oauth_store
    context = ("ba", "alice", "alice", "api_key", "same")
    redirect = "https://owner.example/callback"
    own = parse_qs(urlparse(wiring.start_yandex_direct_oauth(tenant_id="ta", redirect_uri=redirect,
        context=context, oauth_store=original)).query)["state"][0]
    barrier = Barrier(2)

    def verify():
        store = SQLiteIdempotencyStore(original.path)
        barrier.wait()
        try:
            wiring.cancel_yandex_direct_oauth(tenant_id="ta", state=own, oauth_store=store,
                                              context=context, redirect_uri=redirect)
            return True
        except PermissionError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(verify), pool.submit(verify)
        assert sorted([a.result(timeout=15), b.result(timeout=15)]) == [False, True]
    barrier = Barrier(2)
    # Two HTTP callbacks racing for one issued attempt, actual auth bundle and provider fake.
    def callback(client):
        barrier.wait()
        return complete(client, keys[0], state).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(callback, api), pool.submit(callback, api2)
        assert sorted([a.result(timeout=15), b.result(timeout=15)]) == [200, 403]
    assert posts == ["synthetic-code"]


def test_cta_redirect_rotates_access_key_but_keeps_verified_account_session(journey, monkeypatch):
    from adapters.api.fastapi.public_site_routes import _OWNER_ACCOUNT_COOKIE, register_public_site_routes
    from tenancy.tenant_registry import InMemoryTenantRegistry

    _, posts, restart, path = journey
    monkeypatch.chdir(path)
    api, direct = restart()
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=path / "keys.json", pepper="synthetic-key-pepper"))
    auth = AuthDependencyBundle(
        auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=path / "audit.jsonl").api_surface_guard)
    router = APIRouter()
    register_public_site_routes(router=router, enforce_public_security=lambda **_: None,
                               auth_bundle=auth, tenant_registry=InMemoryTenantRegistry())
    api.app.include_router(router)
    cta = api.post("/public-site/cta/start", json={"business_name": "OAuth Test", "goal": "growth",
                   "autonomy_mode": "advisor", "email": "owner@example.test"}).json()
    assert cta["ok"]
    t, b = cta["tenant_id"], cta["business_id"]
    monkeypatch.setitem(wiring._AD_PROVIDER_TRANSPORTS, t, direct)
    old = cta["owner_session"]["api_key"]
    cookie = api.cookies.get(_OWNER_ACCOUNT_COOKIE)
    binding = policy.resolve_owner_account_session_binding(resume_key=cookie)
    assert binding
    state = start(api, old)

    # Real callback: browser GET restores workspace and rotates its short-lived key.
    resumed = api.get("/public-site/cta/" + cta["intake_id"]).json()
    new = resumed["owner_session"]["api_key"]
    assert new != old
    assert complete(api, old, state).status_code == 401
    assert not posts

    # A separately issued account cookie for the same owner is not this browser session.
    _, separate = policy.issue_owner_account_session(tenant_id=t, owner_account_id=binding[0], subject=binding[1])
    api.cookies.set(_OWNER_ACCOUNT_COOKIE, separate, domain="owner.example", path="/")
    assert complete(api, new, state).status_code == 403
    assert not posts
    api.cookies.set(_OWNER_ACCOUNT_COOKIE, cookie, domain="owner.example", path="/")
    result = complete(api, new, state)
    assert result.status_code == 200, result.text
    assert result.json()["business_id"] == b and posts == ["synthetic-code"]

    # A legitimate account-cookie refresh retains lineage, but a fresh independent cookie does not.
    next_state = start(api, new)
    _, short = policy.issue_owner_account_session(tenant_id=t, owner_account_id=binding[0],
        subject=binding[1], ttl_seconds=60, session_binding=binding[2])
    api.cookies.set(_OWNER_ACCOUNT_COOKIE, short, domain="owner.example", path="/")
    new_resume = api.get("/public-site/cta/" + cta["intake_id"]).json()
    newest = new_resume["owner_session"]["api_key"]
    fresh = api.cookies.get(_OWNER_ACCOUNT_COOKIE)
    assert fresh != short
    assert policy.resolve_owner_account_session_binding(resume_key=fresh) == binding
    assert complete(api, newest, next_state).status_code == 200
    assert posts == ["synthetic-code", "synthetic-code"]
