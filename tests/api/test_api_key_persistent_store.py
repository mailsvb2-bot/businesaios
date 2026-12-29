from __future__ import annotations

from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore, RequestAuthentication
from governance.rbac_contract import RoleId


def test_persistent_api_key_store_roundtrip(tmp_path) -> None:
    path = tmp_path / 'api_keys.json'
    store = PersistentApiKeyStore(path=path, pepper='pep')
    record, token = store.issue(tenant_id='tenant-a', subject='svc', roles=(RoleId.OWNER,))
    reloaded = PersistentApiKeyStore(path=path, pepper='pep')
    verdict = ApiKeyPolicy(store=reloaded).authenticate(RequestAuthentication(api_key=token, tenant_id='tenant-a'))
    assert verdict.allowed is True
    assert verdict.principal is not None
    assert verdict.principal.tenant_id == 'tenant-a'


def test_authentication_loads_one_current_registry_snapshot_and_never_caches_authority(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    from entrypoints.api.api_key_policy import _derive_secret_hash

    path = tmp_path / 'keys.json'
    writer = PersistentApiKeyStore(path=path, pepper='pep')
    record, token = writer.issue(tenant_id='tenant-a', subject='owner', roles=(RoleId.OWNER,),
                                 metadata={'business_id': 'a'})
    reader = PersistentApiKeyStore(path=path, pepper='pep')
    policy = ApiKeyPolicy(store=reader)
    loads = 0
    original_load = reader._load

    def count_load():
        nonlocal loads
        loads += 1
        original_load()

    monkeypatch.setattr(reader, '_load', count_load)

    def authenticate(raw=token, tenant='tenant-a'):
        before = loads
        verdict = policy.authenticate(RequestAuthentication(api_key=raw, tenant_id=tenant))
        assert loads == before + 1
        return verdict

    initial = authenticate()
    assert initial.allowed and initial.principal.roles == (RoleId.OWNER,)
    assert initial.principal.metadata['business_id'] == 'a'
    assert authenticate(tenant='tenant-b').reason == 'tenant_mismatch'
    assert authenticate(raw=record.key_id + '.wrong').reason == 'bad_api_key_secret'
    assert authenticate(raw=record.key_id + '.').reason == 'bad_api_key_secret'
    writer.register(replace(record, roles=(RoleId.SYSTEM,), metadata={'business_id': 'b'}))
    changed = authenticate()
    assert changed.allowed and changed.principal.roles == (RoleId.SYSTEM,)
    assert changed.principal.metadata['business_id'] == 'b'
    replacement = record.key_id + '.new-synthetic-secret'
    writer.register(replace(record, roles=(RoleId.SYSTEM,), metadata={'business_id': 'b'},
                            secret_hash=_derive_secret_hash(secret='new-synthetic-secret', pepper='pep')))
    assert authenticate().reason == 'bad_api_key_secret'
    assert authenticate(raw=replacement).principal.roles == (RoleId.SYSTEM,)
    writer.revoke(record.key_id)
    assert authenticate(raw=replacement).reason == 'inactive_api_key'


def test_corrupt_registry_cannot_reuse_previous_authenticated_record(tmp_path) -> None:
    import pytest

    path = tmp_path / 'keys.json'
    writer = PersistentApiKeyStore(path=path, pepper='pep')
    _, token = writer.issue(tenant_id='tenant-a', subject='owner', roles=(RoleId.OWNER,))
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=path, pepper='pep'))
    request = RequestAuthentication(api_key=token)
    assert policy.authenticate(request).allowed
    path.write_text('{invalid', encoding='utf-8')
    with pytest.raises(ValueError):
        policy.authenticate(request)
    path.write_text('{"records": []}', encoding='utf-8')
    assert policy.authenticate(request).reason == 'unknown_api_key'


def test_persistence_codec_reuses_schema_not_decoded_records(tmp_path, monkeypatch) -> None:
    from entrypoints.api.api_key_policy import ApiKeyRecord
    from governance import persistence_codec

    persistence_codec._dataclass_type_hints.cache_clear()
    calls = []
    reflected = persistence_codec.get_type_hints

    def count_reflection(cls):
        calls.append(cls)
        return reflected(cls)

    monkeypatch.setattr(persistence_codec, 'get_type_hints', count_reflection)
    path = tmp_path / 'keys.json'
    store = PersistentApiKeyStore(path=path, pepper='pep')
    first, first_token = store.issue(tenant_id='tenant-a', subject='owner-a', roles=(RoleId.OWNER,),
                                    metadata={'business_id': 'business-a'})
    _, second_token = store.issue(tenant_id='tenant-b', subject='owner-b', roles=(RoleId.SYSTEM,),
                                  metadata={'business_id': 'business-b'})
    policy = ApiKeyPolicy(store=store)
    try:
        for _ in range(3):
            assert policy.authenticate(RequestAuthentication(api_key=first_token)).principal.metadata['business_id'] == 'business-a'
            assert policy.authenticate(RequestAuthentication(api_key=second_token)).principal.roles == (RoleId.SYSTEM,)
        store.revoke(first.key_id)
        assert policy.authenticate(RequestAuthentication(api_key=first_token)).reason == 'inactive_api_key'
        assert calls == [ApiKeyRecord]
        assert persistence_codec._dataclass_type_hints.cache_info().currsize == 1
    finally:
        persistence_codec._dataclass_type_hints.cache_clear()
