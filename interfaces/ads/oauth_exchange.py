from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from interfaces.ads.errors import ValidationError


class HTTPClient(Protocol):
    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any] | None = None) -> dict[str, Any]: ...

    async def post(self, url: str, *, headers: dict[str, str], data: dict[str, Any] | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class OAuthTokenExchangeResult:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_in: int | None = None
    raw: dict[str, Any] | None = field(default=None, repr=False)


class OAuthExchanger(Protocol):
    async def exchange(self, *, code: str, redirect_uri: str) -> OAuthTokenExchangeResult: ...


@dataclass(frozen=True)
class OAuthClientConfig:
    token_url: str
    client_id: str
    client_secret: str = field(repr=False)


class _OAuthCodeExchanger:
    """One authorization-code exchange through the sealed HTTP client port.

    Subclasses declare the provider-specific transport and token response shape;
    validation and result handling must not diverge across providers.
    """

    _post_form = False
    _legacy_token_key = False
    _returns_refresh_token = False

    def __init__(self, *, http: HTTPClient, cfg: OAuthClientConfig) -> None:
        self._http = http
        self._cfg = cfg

    async def exchange(self, *, code: str, redirect_uri: str) -> OAuthTokenExchangeResult:
        if not code:
            raise ValidationError("missing code", field="code")
        fields = {
            "client_id": self._cfg.client_id,
            "client_secret": self._cfg.client_secret,
            "redirect_uri": redirect_uri,
            "code": code,
        }
        if self._post_form:
            raw = await self._http.post(self._cfg.token_url, headers={}, data={"grant_type": "authorization_code", **fields})
        else:
            raw = await self._http.get(self._cfg.token_url, headers={}, params=fields)
        tok = raw.get("access_token")
        if not tok and self._legacy_token_key:
            tok = raw.get("access_token_key")
        if not tok:
            raise ValidationError("token exchange failed", field="access_token")
        return OAuthTokenExchangeResult(
            access_token=str(tok),
            refresh_token=_str_or_none(raw.get("refresh_token")) if self._returns_refresh_token else None,
            expires_in=_int_or_none(raw.get("expires_in")),
            raw=raw if isinstance(raw, dict) else None,
        )


class MetaOAuthExchanger(_OAuthCodeExchanger):
    """Meta OAuth token exchange uses GET with query parameters."""


class YandexOAuthExchanger(_OAuthCodeExchanger):
    """Yandex.Direct uses POST form fields and may issue a refresh token."""

    _post_form = True
    _returns_refresh_token = True


class VkOAuthExchanger(_OAuthCodeExchanger):
    """VK accepts access_token or the provider's legacy access_token_key."""

    _legacy_token_key = True


def _str_or_none(x: Any) -> str | None:
    return str(x) if x is not None else None


def _int_or_none(x: Any) -> int | None:
    if type(x) is int:
        return x if x > 0 else None
    if isinstance(x, str) and x.isascii() and x.isdigit():
        try:
            value = int(x)
            return value if value > 0 else None
        except ValueError:
            pass
    return None
