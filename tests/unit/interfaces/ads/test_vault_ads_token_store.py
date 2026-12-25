from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from connectors.platform.ads.sqlite_token_store import SqliteAdsTokenStore
from connectors.platform.ads.token_store import OAuthToken, TokenStoreKey
from interfaces.ads.base import AdsPlatform
from interfaces.ads.token_store_adapter import AsyncTokenStoreAdapter
from security.encryption_policy import EncryptionAlgorithm, EncryptionPolicy
from security.key_provider import InMemoryKeyProvider
from security.key_provider_sqlite import SqliteKeyProvider, SqliteKeyProviderBackend
from security.secret_vault import InMemorySecretVault, SqliteSecretVault
from security.secret_vault_sqlite import SqliteSecretVaultBackend


def _vault(path, *, policy=None, key_provider=None):
    return SqliteSecretVault(SqliteSecretVaultBackend(path/'vault.sqlite3'), policy=policy,
                             key_provider=key_provider or SqliteKeyProvider(SqliteKeyProviderBackend(path/'keys.sqlite3')))


KEY = dict(tenant_id='t1', platform='yandex_direct', account_id='b1::a1')


def test_vault_tokens_scope_expiry_restart_and_revocation(tmp_path, monkeypatch):
    db_path = tmp_path/'tokens.db'
    store = SqliteAdsTokenStore(db_path, vault=_vault(tmp_path))
    async_store = AsyncTokenStoreAdapter(store)
    t0 = datetime.now(UTC)
    asyncio.run(async_store.put(**{**KEY,'platform':AdsPlatform.YANDEX_DIRECT},token={
        'access_token':'synthetic-bearer-not-at-rest','refresh_token':'synthetic-refresh-not-at-rest','expires_in':600}))
    restarted = SqliteAdsTokenStore(db_path, vault=_vault(tmp_path))
    first = restarted.get(**KEY)
    assert first.access_token == 'synthetic-bearer-not-at-rest'
    assert first.refresh_token == 'synthetic-refresh-not-at-rest'
    assert t0+timedelta(seconds=600) <= first.expires_at <= datetime.now(UTC)+timedelta(seconds=600)
    assert 'synthetic-' not in repr(first)
    for wrong in ({'tenant_id':'t2'},{'platform':'vk_ads'},{'account_id':'b2::a1'},{'account_id':'a1'}):
        assert restarted.get(**{**KEY,**wrong}) is None
    assert restarted.list_account_ids(tenant_id='t1',platform='yandex_direct') == ['b1::a1']
    for artifact in tmp_path.iterdir():
        if artifact.is_file():
            assert b'synthetic-bearer-not-at-rest' not in artifact.read_bytes()
            assert b'synthetic-refresh-not-at-rest' not in artifact.read_bytes()
    with monkeypatch.context() as time_patch:
        time_patch.setattr('security.secret_contract.utc_now', lambda: first.expires_at + timedelta(seconds=1))
        assert restarted.get(**KEY) is None
        assert restarted.list_account_ids(tenant_id='t1',platform='yandex_direct') == []
    restarted.delete(**KEY)
    assert restarted.get(**KEY) is None
    assert restarted.list_account_ids(tenant_id='t1',platform='yandex_direct') == []
    # Vault deactivation is authoritative even when index remains after a crash.
    restarted.put(**KEY,token=first)
    restarted._vault.deactivate(restarted._ref(TokenStoreKey(**KEY)))
    assert restarted.list_account_ids(tenant_id='t1',platform='yandex_direct') == []


def test_expired_unknown_scope_and_legacy_index_fail_closed_without_mutation(tmp_path):
    db_path = tmp_path/'tokens.db'
    store = SqliteAdsTokenStore(db_path,vault=_vault(tmp_path))
    with pytest.raises(ValueError,match='ads_token_expiry_unverified'):
        store.put(**KEY,token=OAuthToken(access_token='not-written'))
    with pytest.raises(ValueError,match='ads_token_expiry_unverified'):
        store.put(**KEY,token=OAuthToken(access_token='not-written',expires_at_iso=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()))
    with pytest.raises(ValueError,match='exact nonempty'):
        store.get(**{**KEY,'tenant_id':' t1'})
    with sqlite3.connect(db_path) as c:
        c.execute('CREATE TABLE ads_oauth_tokens (token_json TEXT)')
        c.execute('INSERT INTO ads_oauth_tokens VALUES (?)', ('legacy-raw-token',))
    old = db_path.read_bytes()
    with pytest.raises(RuntimeError,match='legacy_ads_tokens_reconnect_required'):
        store.get(**KEY)
    with pytest.raises(RuntimeError,match='legacy_ads_tokens_reconnect_required'):
        store.list_account_ids(tenant_id='t1',platform='yandex_direct')
    assert db_path.read_bytes() == old


def test_durable_vault_and_key_material_required(tmp_path):
    # Wiring can instantiate the store while advertisements remain disabled;
    # only a credential operation needs an eligible persistent vault.
    for name, vault in (('unavailable', None), ('memory', InMemorySecretVault()),
                        ('memory-key', _vault(tmp_path, key_provider=InMemoryKeyProvider())),
                        ('demo-crypto', _vault(tmp_path, policy=EncryptionPolicy(algorithm=EncryptionAlgorithm.XOR_DEMO_ONLY)))):
        store = SqliteAdsTokenStore(tmp_path/f'{name}.db', vault=vault)
        with pytest.raises(RuntimeError, match='ads_token_persistent_vault_required'):
            store.get(**KEY)
        with pytest.raises(RuntimeError, match='ads_token_persistent_vault_required'):
            store.list_account_ids(tenant_id='t1', platform='yandex_direct')
    assert not list(tmp_path.glob('*.db'))


def test_google_token_compat_cannot_silently_discard_expiry_or_refresh(tmp_path):
    from interfaces.ads.base import AdsConnectorError
    from interfaces.ads.connector_shared import tokens_put_compat

    store = SqliteAdsTokenStore(tmp_path/'tokens.db', vault=_vault(tmp_path))
    args = dict(tenant_id='tenant', platform=AdsPlatform.GOOGLE_ADS, account_id='account',
                access_token='google-bearer-fixture', scope='scope', connector_name='GoogleAdsConnector',
                expires_in=600, refresh_token='google-refresh-fixture')
    asyncio.run(tokens_put_compat(tokens=AsyncTokenStoreAdapter(store), **args))
    saved = store.get(tenant_id='tenant',platform='google_ads',account_id='account')
    assert saved.refresh_token == 'google-refresh-fixture' and saved.expires_at is not None

    class LegacyStore:
        def put_token(self, **payload):
            pytest.fail('must not discard expiry metadata through legacy fallback')
    with pytest.raises(AdsConnectorError, match='must expose'):
        asyncio.run(tokens_put_compat(tokens=LegacyStore(), **args))


def test_lazy_vault_factory_is_cached_only_for_credential_operations(tmp_path):
    calls = []
    def build():
        calls.append(True)
        return _vault(tmp_path)
    store = SqliteAdsTokenStore(tmp_path/'lazy.db', vault=build)
    assert not calls and not (tmp_path/'lazy.db').exists()
    assert store.get(**KEY) is None
    assert store.list_account_ids(tenant_id='t1', platform='yandex_direct') == []
    assert calls == [True]

    def unavailable():
        raise RuntimeError('private bootstrap error')
    blocked = SqliteAdsTokenStore(tmp_path/'failed.db', vault=unavailable)
    with pytest.raises(RuntimeError, match='ads_token_persistent_vault_required') as caught:
        blocked.get(**KEY)
    assert 'private bootstrap error' not in str(caught.value)
    assert not (tmp_path/'failed.db').exists()


@pytest.mark.parametrize('first', ['runtime.platform.outbox.ads_token_store_sqlite', 'connectors.platform.ads'])
def test_canonical_ads_store_public_alias_imports_in_both_orders(first):
    import subprocess
    import sys

    subprocess.run([sys.executable, '-c', (
        'import importlib,sys; importlib.import_module(sys.argv[1]); '
        'from connectors.platform.ads import SqliteAdsTokenStore as facade; '
        'from runtime.platform.outbox.ads_token_store_sqlite import SqliteAdsTokenStore as owner; '
        'assert facade is owner'
    ), first], check=True, capture_output=True, timeout=30)
