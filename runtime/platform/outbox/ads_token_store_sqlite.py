from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from connectors.platform.ads.token_store import AdsTokenStore, OAuthToken, TokenStoreKey
from security.secret_contract import SecretRecord, SecretRef, SecretSource
from security.secret_vault import SecretVault


class SqliteAdsTokenStore(AdsTokenStore):
    """SQLite indexes account keys; canonical persistent vault owns all token bytes.

    Old plaintext databases require credential rotation and a fresh index. Never
    open/use their tokens, copy them, or silently delete them on startup.
    """

    def __init__(self, db_path: str | Path, *, vault: SecretVault | Callable[[], SecretVault] | None):
        path = Path(db_path)
        if path.is_dir():
            raise ValueError("db_path must be a file path, not a directory")
        self.db_path, self._vault = str(path), vault
        self._vault_lock = threading.Lock()

    def _checked_vault(self) -> SecretVault:
        with self._vault_lock:
            if callable(self._vault):
                try:
                    self._vault = self._vault()
                except (RuntimeError, OSError, ValueError):
                    raise RuntimeError("ads_token_persistent_vault_required") from None
            vault = self._vault
        if not isinstance(vault, SecretVault) or not vault.persistent_credential_storage():
            raise RuntimeError("ads_token_persistent_vault_required")
        return vault

    def ensure_schema(self) -> None:
        self._checked_vault()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        if Path(self.db_path).exists():
            with sqlite3.connect(Path(self.db_path).resolve().as_uri() + "?mode=ro", uri=True) as inspect:
                if inspect.execute("SELECT 1 FROM sqlite_master WHERE name='ads_oauth_tokens'").fetchone():
                    raise RuntimeError("legacy_ads_tokens_reconnect_required")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS ads_oauth_vault_index (
                tenant_id TEXT NOT NULL, platform TEXT NOT NULL, account_id TEXT NOT NULL,
                PRIMARY KEY (tenant_id, platform, account_id))""")

    @staticmethod
    def _ref(key: TokenStoreKey) -> SecretRef:
        scope = hashlib.sha256(json.dumps(key.as_dict(), sort_keys=True).encode()).hexdigest()
        return SecretRef(tenant_id=key.tenant_id, connector_id="ads_oauth", scope=scope, secret_name="token")

    def put(self, *, tenant_id: str, platform: str, account_id: str, token: OAuthToken) -> None:
        key = TokenStoreKey(tenant_id, platform, account_id)
        if token.expires_at is None or token.is_expired():
            raise ValueError("ads_token_expiry_unverified")
        self.ensure_schema()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            record = SecretRecord(ref=self._ref(key), ciphertext=b"pending", source=SecretSource.CONNECTOR,
                                  expires_at=token.expires_at)
            self._checked_vault().put(record, plaintext=json.dumps(token.as_dict()).encode())
            conn.execute("INSERT OR IGNORE INTO ads_oauth_vault_index VALUES (?, ?, ?)", tuple(key.as_dict().values()))

    def get(self, *, tenant_id: str, platform: str, account_id: str) -> OAuthToken | None:
        key = TokenStoreKey(tenant_id, platform, account_id)
        self.ensure_schema()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM ads_oauth_vault_index WHERE tenant_id=? AND platform=? AND account_id=?",
                                tuple(key.as_dict().values())).fetchone():
                return None
            try:
                ref = self._ref(key)
                vault = self._checked_vault()
                record = vault.get_record(ref)
                if record.ref != ref or not record.is_active() or record.expires_at is None:
                    return None
                token = OAuthToken(**json.loads(vault.get(ref)))
                return token if token.expires_at == record.expires_at and not token.is_expired() else None
            except KeyError:
                return None
            except (ValueError, TypeError, RuntimeError):
                # No plaintext/parsed payload in exceptions or traceback chain.
                raise RuntimeError("ads_token_vault_unavailable") from None

    def list_account_ids(self, *, tenant_id: str, platform: str) -> list[str]:
        self.ensure_schema()
        with sqlite3.connect(self.db_path) as conn:
            ids = conn.execute("SELECT account_id FROM ads_oauth_vault_index WHERE tenant_id=? AND platform=? ORDER BY account_id",
                               (tenant_id, platform)).fetchall()
        return [r[0] for r in ids if self.get(tenant_id=tenant_id, platform=platform, account_id=r[0]) is not None]

    def delete(self, *, tenant_id: str, platform: str, account_id: str) -> None:
        key = TokenStoreKey(tenant_id, platform, account_id)
        self.ensure_schema()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            with suppress(KeyError):
                self._checked_vault().deactivate(self._ref(key))
            conn.execute("DELETE FROM ads_oauth_vault_index WHERE tenant_id=? AND platform=? AND account_id=?",
                         tuple(key.as_dict().values()))

    def snapshot(self) -> dict:
        path = Path(self.db_path)
        return {"db_path": self.db_path, "exists": path.exists(),
                "size_bytes": path.stat().st_size if path.exists() else 0, "backend": "sqlite"}
