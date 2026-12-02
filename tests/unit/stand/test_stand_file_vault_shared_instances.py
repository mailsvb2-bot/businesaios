"""Stand finding (pre-existing on main): with the default file vault backend several FileSecretVault instances
share one file in one process. A VK lead's customer identity was written by one instance and read by another with
a stale cache -> KeyError -> 503 on the webhook, 500 on /business-workspace/customers and the lead context; a stale
instance's flush also dropped records written by the other one."""
from __future__ import annotations

from security.key_provider import InMemoryKeyProvider
from security.secret_contract import SecretRecord, SecretRef, SecretSource
from security.secret_vault import FileSecretVault


def _put(vault, name, value):
    ref = SecretRef(tenant_id="t1", secret_name=name, connector_id="customer_identity", scope="b1")
    vault.put(SecretRecord(ref=ref, ciphertext=b"pending", source=SecretSource.VAULT), plaintext=value)
    return ref


def test_record_written_by_one_instance_is_readable_by_another_and_never_lost(tmp_path):
    keys = InMemoryKeyProvider()
    writer = FileSecretVault(root_dir=tmp_path, key_provider=keys)
    reader = FileSecretVault(root_dir=tmp_path, key_provider=keys)  # loaded before the write: stale cache
    a = _put(writer, "identity:a", b"alpha")
    assert reader.get(a) == b"alpha"
    b = _put(reader, "identity:b", b"beta")  # the reader's flush must keep the writer's record
    fresh = FileSecretVault(root_dir=tmp_path, key_provider=keys)
    assert fresh.get(a) == b"alpha" and fresh.get(b) == b"beta"
    assert writer.get(b) == b"beta"
    assert {r.ref.secret_name for r in writer.list_records()} == {"identity:a", "identity:b"}


def test_separate_file_key_providers_share_keys_instead_of_reissuing(tmp_path):
    from security.key_provider import FileKeyProvider

    writer = FileSecretVault(root_dir=tmp_path, key_provider=FileKeyProvider(tmp_path / "keys.json"))
    reader = FileSecretVault(root_dir=tmp_path, key_provider=FileKeyProvider(tmp_path / "keys.json"))
    a = _put(writer, "identity:a", b"alpha")
    b = _put(reader, "identity:b", b"beta")  # stale reader must reuse the writer's key, not re-issue the same key_id
    assert writer.get(a) == b"alpha" and writer.get(b) == b"beta"
    assert reader.get(a) == b"alpha"
    fresh = FileSecretVault(root_dir=tmp_path, key_provider=FileKeyProvider(tmp_path / "keys.json"))
    assert fresh.get(a) == b"alpha" and fresh.get(b) == b"beta"
