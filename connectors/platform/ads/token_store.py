from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

CANON_ADS_TOKEN_STORE_CONTRACT = True


def _clean(value: object, *, field_name: str) -> str:
    text = str(value or '').strip()
    if not text:
        raise ValueError(f'{field_name} is required')
    return text


def _parse_iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError("ads_token_expiry_unverified")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class TokenStoreKey:
    tenant_id: str
    platform: str
    account_id: str

    def __post_init__(self) -> None:
        for name in ("tenant_id", "platform", "account_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 32 for c in value):
                raise ValueError(f"{name} must be an exact nonempty key")

    def as_dict(self) -> dict[str, str]:
        return {
            'tenant_id': str(self.tenant_id),
            'platform': str(self.platform),
            'account_id': str(self.account_id),
        }


@dataclass(frozen=True)
class OAuthToken:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at_iso: str | None = None
    token_type: str = 'Bearer'
    scope: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'access_token', _clean(self.access_token, field_name='access_token'))
        token_type = str(self.token_type or 'Bearer').strip() or 'Bearer'
        object.__setattr__(self, 'token_type', token_type)
        if self.refresh_token is not None:
            refresh = str(self.refresh_token).strip()
            object.__setattr__(self, 'refresh_token', refresh or None)
        if self.scope is not None:
            scope = str(self.scope).strip()
            object.__setattr__(self, 'scope', scope or None)
        if self.expires_at_iso is not None:
            parsed = _parse_iso(self.expires_at_iso)
            object.__setattr__(self, 'expires_at_iso', parsed.isoformat() if parsed is not None else None)

    @property
    def expires_at(self) -> datetime | None:
        return _parse_iso(self.expires_at_iso)

    def is_expired(self, *, at: datetime | None = None, skew_seconds: int = 0) -> bool:
        expires_at = self.expires_at
        if expires_at is None:
            return False
        now = at or datetime.now(UTC)
        return now.timestamp() + max(0, int(skew_seconds)) >= expires_at.timestamp()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class AdsTokenStore(Protocol):
    """Tenant-scoped OAuth token storage.

    This protocol intentionally stays minimal so storage can be backed by sqlite,
    vault, KMS, or a remote secret service without duplicating logic elsewhere.
    """

    def ensure_schema(self) -> None: ...

    def put(self, *, tenant_id: str, platform: str, account_id: str, token: OAuthToken) -> None: ...

    def get(self, *, tenant_id: str, platform: str, account_id: str) -> OAuthToken | None: ...

    def delete(self, *, tenant_id: str, platform: str, account_id: str) -> None: ...


class SecretVault(Protocol):
    """Minimal secret provider (env/file/KMS)."""

    def get_secret(self, key: str) -> str: ...


__all__ = [
    'AdsTokenStore',
    'CANON_ADS_TOKEN_STORE_CONTRACT',
    'OAuthToken',
    'SecretVault',
    'TokenStoreKey',
]
