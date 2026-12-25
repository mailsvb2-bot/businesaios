"""Validate the existing OAuth providers against one sealed transport contract."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from interfaces.ads.errors import ValidationError
from interfaces.ads.oauth_exchange import (
    MetaOAuthExchanger,
    OAuthClientConfig,
    VkOAuthExchanger,
    YandexOAuthExchanger,
)
from runtime.platform.security_sqlite_backends.common import (
    denormalize_scope_token,
    from_iso,
    normalize_scope_token,
    to_iso,
)
from security.key_provider_sqlite import SqliteKeyProviderBackend
from security.secret_vault import InMemorySecretVault, SqliteSecretVault
from security.secret_vault_sqlite import SqliteSecretVaultBackend


class HTTPReceipt:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def get(self, url, *, headers, params):
        self.calls.append(("get", url, headers, params))
        return self.response

    async def post(self, url, *, headers, data):
        self.calls.append(("post", url, headers, data))
        return self.response


@pytest.mark.parametrize("owner,method,raw,token,refresh,expires", [
    (MetaOAuthExchanger, "get", {"access_token": "fixture-access", "refresh_token": "ignore", "expires_in": "120"}, "fixture-access", None, 120),
    (VkOAuthExchanger, "get", {"access_token_key": "fixture-legacy", "refresh_token": "ignore", "expires_in": "bad"}, "fixture-legacy", None, None),
    (VkOAuthExchanger, "get", {"access_token": "primary", "access_token_key": "secondary"}, "primary", None, None),
    (YandexOAuthExchanger, "post", {"access_token": "fixture-access", "refresh_token": "fixture-refresh", "expires_in": 3600}, "fixture-access", "fixture-refresh", 3600),
])
@pytest.mark.asyncio
async def test_provider_specific_transport_and_token_semantics(owner, method, raw, token, refresh, expires):
    http = HTTPReceipt(raw)
    exchanger = owner(http=http, cfg=OAuthClientConfig("https://fixture.invalid/token", "fixture-client", "fixture-secret"))
    result = await exchanger.exchange(code="fixture-code", redirect_uri="https://fixture.invalid/callback")
    fields = {"client_id": "fixture-client", "client_secret": "fixture-secret", "redirect_uri": "https://fixture.invalid/callback", "code": "fixture-code"}
    if method == "post":
        fields["grant_type"] = "authorization_code"
    assert http.calls == [(method, "https://fixture.invalid/token", {}, fields)]
    assert (result.access_token, result.refresh_token, result.expires_in, result.raw) == (token, refresh, expires, raw)


@pytest.mark.parametrize("owner", [MetaOAuthExchanger, VkOAuthExchanger, YandexOAuthExchanger])
@pytest.mark.asyncio
async def test_empty_code_does_not_call_transport_and_missing_token_is_rejected(owner):
    http = HTTPReceipt({"error": "fixture"})
    exchanger = owner(http=http, cfg=OAuthClientConfig("https://fixture.invalid/token", "fixture-client", "fixture-secret"))
    with pytest.raises(ValidationError, match="missing code"):
        await exchanger.exchange(code="", redirect_uri="https://fixture.invalid/callback")
    assert http.calls == []
    with pytest.raises(ValidationError, match="token exchange failed"):
        await exchanger.exchange(code="fixture-code", redirect_uri="https://fixture.invalid/callback")
    assert len(http.calls) == 1


@pytest.mark.parametrize("backend", [SqliteKeyProviderBackend, SqliteSecretVaultBackend])
def test_credential_sqlite_keeps_full_durability_and_strict_scope_codec(backend, tmp_path):
    store = backend(tmp_path / "nested" / "credentials.sqlite", busy_timeout_ms=1234)
    assert store.path == tmp_path / "nested" / "credentials.sqlite"
    with store._connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
        assert conn.execute("SELECT 1 AS verified").fetchone()["verified"] == 1
    assert normalize_scope_token(None) == "-"
    assert denormalize_scope_token("-") is None
    assert normalize_scope_token(" business-a ") == "business-a"
    assert denormalize_scope_token("business-a") == "business-a"
    timestamp = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    assert from_iso(to_iso(timestamp)) == timestamp
    assert from_iso("2026-12-25T12:00:00Z") == timestamp
    with pytest.raises(ValueError, match="timezone-aware"):
        to_iso(datetime(2026, 12, 25))
    with pytest.raises(ValueError, match="timezone-aware"):
        from_iso("2026-12-25T12:00:00")


def test_vault_backends_share_exact_sealing_and_seed_owner_without_merging_lifecycle():
    assert InMemorySecretVault.seed_plaintext is SqliteSecretVault.seed_plaintext
    assert InMemorySecretVault._encrypt is SqliteSecretVault._encrypt
    assert InMemorySecretVault._decrypt is SqliteSecretVault._decrypt
    assert InMemorySecretVault.delete is not SqliteSecretVault.delete


@pytest.mark.parametrize("storage", ["file", "sqlite"])
def test_only_actual_durable_sealed_vault_and_key_storage_admit_credentials(storage, tmp_path, monkeypatch):
    from security.encryption_policy import EncryptionAlgorithm, EncryptionPolicy
    from security.key_provider import FileKeyProvider, InMemoryKeyProvider
    from security.key_provider_sqlite import SqliteKeyProvider
    from security.secret_contract import SecretRef
    from security.secret_vault import FileSecretVault

    monkeypatch.setenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH", str(tmp_path / "key-master"))
    monkeypatch.delenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_B64", raising=False)

    def make_provider():
        if storage == "file":
            return FileKeyProvider(path=tmp_path / "keys.json")
        return SqliteKeyProvider(SqliteKeyProviderBackend(tmp_path / "keys.sqlite"))

    def make_vault(provider, policy=None):
        if storage == "file":
            return FileSecretVault(root_dir=tmp_path / "vault", key_provider=provider, policy=policy)
        return SqliteSecretVault(SqliteSecretVaultBackend(tmp_path / "vault.sqlite"), key_provider=provider, policy=policy)

    provider = make_provider()
    vault = make_vault(provider)
    assert vault.persistent_credential_storage()
    ref = SecretRef(tenant_id="tenant-fixture", connector_id="google", scope="business-fixture", secret_name="fixture-oauth")
    record = vault.seed_plaintext(ref=ref, plaintext="fixture-access-token")
    assert b"fixture-access-token" not in record.ciphertext
    reopened = make_vault(make_provider())
    assert reopened.persistent_credential_storage() and reopened.get(ref) == b"fixture-access-token"
    assert not InMemorySecretVault(key_provider=provider).persistent_credential_storage()
    assert not make_vault(InMemoryKeyProvider()).persistent_credential_storage()
    for policy in (EncryptionPolicy(algorithm=EncryptionAlgorithm.XOR_DEMO_ONLY), EncryptionPolicy(require_encryption_at_rest=False), EncryptionPolicy(require_tenant_binding=False)):
        assert not make_vault(provider, policy=policy).persistent_credential_storage()


@pytest.mark.asyncio
async def test_existing_connected_account_owner_preserves_provider_credentials_metadata():
    from interfaces.ads.base import AdsPlatform
    from interfaces.ads.connector_exchange_support import persist_connected_account

    calls = []

    async def put(**kwargs):
        calls.append(kwargs)

    shared = dict(platform=AdsPlatform.GOOGLE_ADS, tenant_id="fixture-tenant", account_id="fixture-account", access_token="fixture-access", scope="fixture-scope", display_name="Fixture", tokens_put=put)
    await persist_connected_account(**shared, expires_in=600, refresh_token="fixture-refresh")
    assert calls[-1] == {"tenant_id": "fixture-tenant", "account_id": "fixture-account", "access_token": "fixture-access", "scope": "fixture-scope", "expires_in": 600, "refresh_token": "fixture-refresh"}
    await persist_connected_account(**shared)
    assert calls[-1] == {"tenant_id": "fixture-tenant", "account_id": "fixture-account", "access_token": "fixture-access", "scope": "fixture-scope"}


@pytest.mark.parametrize("value,expected", [(True, None), (120.1, None), (0, None), (-1, None), ("1.5", None), (" 120", None), ("１２", None), ("120", 120), (120, 120)])
@pytest.mark.asyncio
async def test_expiry_never_coerces_unverified_values_and_secret_reprs_are_redacted(value, expected):
    cfg = OAuthClientConfig("https://fixture.invalid/token", "fixture-client", "fixture-client-secret")
    result = await YandexOAuthExchanger(http=HTTPReceipt({"access_token": "fixture-access-secret", "refresh_token": "fixture-refresh-secret", "expires_in": value}), cfg=cfg).exchange(code="fixture-code", redirect_uri="https://fixture.invalid/callback")
    assert result.expires_in == expected
    assert "fixture-client-secret" not in repr(cfg)
    assert "fixture-access-secret" not in repr(result)
    assert "fixture-refresh-secret" not in repr(result)
