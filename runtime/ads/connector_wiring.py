"""Wave 6: wire Yandex Direct into AdsConnectorRegistry (port of ClientPlatform ad_connections).

Reuses existing owners only: oauth_state/authorize_builder/YandexOAuthExchanger for the
connection and the async TokenStore port for tokens. Governed publication stays with
bootstrap.ads_write_gateway + GovernedYandexDirectConnector. Opt-in: BUSINESAIOS_AD_CONNECTIONS=1.
Client secret comes from a SecretVault reference, never from config text.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from contracts import ad_signal
from interfaces.ads.base import AdsPlatform
from interfaces.ads.oauth.authorize_builder import OAuthAuthorizeParams, build_authorize_url
from interfaces.ads.oauth_exchange import OAuthClientConfig, YandexOAuthExchanger
from interfaces.ads.registry import CONNECTORS, funding_capabilities
from reliability.idempotency_contract import IdempotencyKey, IdempotencyResolution
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore

CANON_ADS_CONNECTOR_WIRING = True
YANDEX_AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
YANDEX_TOKEN_URL = "https://oauth.yandex.ru/token"
STATE_MAX_AGE_SEC = 900

def _oauth_key(tenant_id: str, state: str, context: tuple[str, ...], redirect_uri: str, env: Mapping[str, str]) -> IdempotencyKey:
    if len(context) != 5 or not all(context) or len(state) != 43 or not redirect_uri.startswith("https://"):
        raise PermissionError("oauth_state_invalid")
    scope = (*context, env["YANDEX_DIRECT_CLIENT_ID"], env["YANDEX_DIRECT_CLIENT_SECRET_REF"], redirect_uri)
    return IdempotencyKey(tenant_id, "ads_oauth", "yandex_direct", hashlib.sha256(state.encode()).hexdigest(),
                          hashlib.sha256(json.dumps(scope).encode()).hexdigest())


def _claim_oauth_state(*, store: Any, key: IdempotencyKey, now: datetime, reason: str) -> None:
    record = store.get(key=key)
    if record is None or not record.idempotency_key.same_scope(key) or not 0 <= (now - record.first_seen_at).total_seconds() < STATE_MAX_AGE_SEC:
        raise PermissionError("oauth_state_invalid")
    try:
        # Atomic terminal transition before exchange. Never retry a possibly consumed provider code.
        store.mark_completed(key=key, owner_id=key.scope_hash, now=now, result_ref=reason)
    except (RuntimeError, KeyError) as exc:
        raise PermissionError("oauth_state_consumed") from exc
    if (datetime.now(UTC) - record.first_seen_at).total_seconds() >= STATE_MAX_AGE_SEC:
        raise PermissionError("oauth_state_invalid")


def cancel_yandex_direct_oauth(*, tenant_id: str, state: str, oauth_store: Any, context: tuple[str, ...],
                              redirect_uri: str, env: Mapping[str, str] | None = None) -> None:
    key = _oauth_key(tenant_id, state, context, redirect_uri, env if env is not None else os.environ)
    _claim_oauth_state(store=oauth_store, key=key, now=datetime.now(UTC), reason="cancelled")


def per_connection_readiness_enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((env or os.environ).get("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "0")).lower() in {
        "1", "true", "yes"
    }


def direct_connection_key(*, business_id: str, account_id: str) -> str:
    for label, value in (("business", business_id), ("account", account_id)):
        if (not isinstance(value, str) or not value.strip() or value != value.strip()
                or "::" in value or len(value) > 160):
            raise ValueError(f"direct_connection_{label}_invalid")
    return f"{business_id}::{account_id}"


def _token_key(*, business_id: str | None, account_id: str) -> str:
    if per_connection_readiness_enabled():
        if not business_id:
            raise PermissionError("direct_connection_business_scope_required")
        return direct_connection_key(business_id=business_id, account_id=account_id)
    return account_id


DIRECT_LIVE_CAMPAIGN_STATES = frozenset({"ON", "OFF", "SUSPENDED"})


def prepare_direct_rights_requests(*, campaign_id: int, ad_group_id: int):
    """Official read-only Direct v5 get envelopes; no writes or made-up identifiers."""
    for label, identifier in (("campaign_id", campaign_id), ("ad_group_id", ad_group_id)):
        if type(identifier) is not int or not 0 < identifier < 2**63:
            raise ValueError(f"direct_{label}_invalid")
    return (
        ("clients", {"method": "get", "params": {"FieldNames": ["Login", "Grants", "Currency", "ClientId"]}}),
        ("campaigns", {"method": "get", "params": {"SelectionCriteria": {"Ids": [campaign_id]},
                                                  "FieldNames": ["Id", "State", "Status"]}}),
        ("adgroups", {"method": "get", "params": {"SelectionCriteria": {"Ids": [ad_group_id]},
                                                 "FieldNames": ["Id", "CampaignId", "Status"]}}),
    )


def _required_direct_row(response: object, key: str):
    if not isinstance(response, Mapping) or any(response.get(k) is not None for k in ("error", "error_code")):
        raise ValueError("direct_provider_read_failed")
    result = response.get("result")
    rows = result.get(key) if isinstance(result, Mapping) else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping) or result.get("LimitedBy") is not None or rows[0].get("Errors"):
        raise ValueError("direct_provider_read_ambiguous")
    return rows[0]


def _verified_currency(client: Mapping[str, Any], account_id: str) -> str | None:
    currency, client_id = client.get("Currency"), client.get("ClientId")
    return currency if (client.get("Login") == account_id and type(client_id) is int and 0 < client_id < 2**63
                        and currency in funding_capabilities("yandex_direct")["supported_account_currencies"]) else None


async def direct_connection_readiness(
    *, tenant_id: str, business_id: str, account_id: str,
    campaign_id: int, ad_group_id: int, token_store: Any, read: Any, writes_enabled: bool, expected_currency: str | None = None,
) -> dict[str, Any]:
    """Prove one scoped connection, grants and campaign ownership via sealed reads."""
    key = direct_connection_key(business_id=business_id, account_id=account_id)
    token = await token_store.get(
        tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT, account_id=key,
    )
    checks = [("business_bound_token", bool(token))]
    if token:
        try:
            received = {}
            for endpoint, request in prepare_direct_rights_requests(
                campaign_id=campaign_id, ad_group_id=ad_group_id,
            ):
                received[endpoint] = await read(account_id=account_id, service=endpoint, request=request)
            client = _required_direct_row(received["clients"], "Clients")
            checks.append(("provider_account_matches", client.get("Login") == account_id))
            if expected_currency is not None:
                checks.append(("account_currency_matches", _verified_currency(client, account_id) == expected_currency))
            rights = client.get("Grants")
            checks.append(("edit_campaigns_grant", isinstance(rights, list) and any(
                isinstance(item, Mapping) and item.get("Privilege") == "EDIT_CAMPAIGNS"
                and item.get("Value") == "YES" for item in rights
            )))
            campaign = _required_direct_row(received["campaigns"], "Campaigns")
            checks.append(("campaign_live", campaign.get("Id") == campaign_id
                           and campaign.get("State") in DIRECT_LIVE_CAMPAIGN_STATES
                           and campaign.get("Status") != "REJECTED"))
            group = _required_direct_row(received["adgroups"], "AdGroups")
            checks.append(("ad_group_in_campaign", group.get("Id") == ad_group_id
                           and group.get("CampaignId") == campaign_id))
        except Exception:
            checks.append(("readback_unverified", False))
    truth = CONNECTORS["yandex_direct"]
    checks.append(("execution_capability", bool(
        truth["implemented"] and truth["write"] and truth["verify"] and writes_enabled
    )))
    failed = [name for name, passed in checks if not passed]
    return {"ready": not failed, "reason": failed[0] if failed else "",
            "scope": {"tenant_id": tenant_id, "business_id": business_id, "account_id": account_id},
            "checks": [{"check": name, "passed": bool(passed)} for name, passed in checks],
            "campaign_id": campaign_id, "ad_group_id": ad_group_id,
            "global_production_ready": bool(truth["production_ready"])}


def ad_connections_enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((env if env is not None else os.environ).get("BUSINESAIOS_AD_CONNECTIONS", "0")).strip().lower() in {"1", "true", "yes"}


def yandex_direct_configured(env: Mapping[str, str] | None = None) -> bool:
    e = env if env is not None else os.environ
    return bool(e.get("YANDEX_DIRECT_CLIENT_ID") and e.get("YANDEX_DIRECT_CLIENT_SECRET_REF"))


def start_yandex_direct_oauth(*, tenant_id: str, redirect_uri: str, context: tuple[str, ...], oauth_store: Any,
                             env: Mapping[str, str] | None = None) -> str:
    e = env if env is not None else os.environ
    if not ad_connections_enabled(e) or not yandex_direct_configured(e) or not per_connection_readiness_enabled():
        raise PermissionError("ad_connections_disabled")
    state = secrets.token_urlsafe(32)
    key = _oauth_key(tenant_id, state, context, redirect_uri, e)
    if oauth_store.reserve(key=key, owner_id=key.scope_hash, lease_ttl_seconds=STATE_MAX_AGE_SEC).resolution != IdempotencyResolution.ACCEPTED:
        raise PermissionError("oauth_state_invalid")
    params = OAuthAuthorizeParams(
        base_url=YANDEX_AUTHORIZE_URL,
        client_id=e["YANDEX_DIRECT_CLIENT_ID"],
        redirect_uri=redirect_uri,
        scope="direct:api",
        state=state,
    )
    return build_authorize_url(params).url


async def complete_yandex_direct_oauth(
    *,
    tenant_id: str,
    state: str,
    code: str,
    redirect_uri: str,
    account_id: str,
    http: Any,
    account_http: Any,
    vault: Any,
    token_store: Any,
    env: Mapping[str, str] | None = None,
    context: tuple[str, ...],
    oauth_store: Any,
    business_id: str, authorize=None,
) -> dict[str, Any]:
    """Consume the exact issued attempt before provider exchange; on failure start a new authorization."""
    e = env if env is not None else os.environ
    if not ad_connections_enabled(e) or not yandex_direct_configured(e) or not context or context[0] != business_id:
        raise PermissionError("ad_connections_disabled")
    if not per_connection_readiness_enabled():
        raise PermissionError("direct_connection_business_scope_required")
    token_key = direct_connection_key(business_id=business_id, account_id=account_id)
    key = _oauth_key(tenant_id, state, context, redirect_uri, e)
    _claim_oauth_state(store=oauth_store, key=key, now=datetime.now(UTC), reason="exchange_claimed")
    if authorize is not None and not authorize():
        raise PermissionError("business_owner_revoked")
    cfg = OAuthClientConfig(token_url=YANDEX_TOKEN_URL, client_id=e["YANDEX_DIRECT_CLIENT_ID"],
                            client_secret=vault.get_secret(e["YANDEX_DIRECT_CLIENT_SECRET_REF"]))
    result = await YandexOAuthExchanger(http=http, cfg=cfg).exchange(code=code, redirect_uri=redirect_uri)
    from interfaces.ads.yandex_direct_governed_execution import DIRECT_API_BASE

    # Own-account discovery without user-selected Client-Login or delegated agency access.
    own = _required_direct_row(await account_http.post(DIRECT_API_BASE + "clients",
        headers={"Authorization": f"Bearer {result.access_token}", "Accept-Language": "ru"},
        data={"method": "get", "params": {"FieldNames": ["Login", "ClientId"]}}), "Clients")
    if own.get("Login") != account_id or type(own.get("ClientId")) is not int or own["ClientId"] <= 0:
        raise PermissionError("direct_account_unverified")
    token = {
        "access_token": result.access_token,
        "refresh_token": result.refresh_token,
        "expires_at_iso": (datetime.now(UTC) + timedelta(seconds=result.expires_in)).isoformat() if result.expires_in is not None else None,
    }
    if authorize is not None and not authorize():
        raise PermissionError("business_owner_revoked")
    await token_store.put(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                          account_id=token_key, token=token)
    result = {"platform": "yandex_direct", "account_id": account_id, "connected": True}
    return {**result, "business_id": business_id} if token_key != account_id else result


async def disconnect_ad_connection(*, tenant_id: str, account_id: str, token_store: Any,
                                   business_id: str | None = None) -> None:
    await token_store.delete(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                             account_id=_token_key(business_id=business_id, account_id=account_id))


async def list_ad_connections(*, tenant_id: str, account_ids: list[str], token_store: Any,
                              business_id: str | None = None) -> list[dict[str, object]]:
    """Connection status from registry truth + token presence; never returns token material.

    Registry ownership stays in bootstrap/ads_wiring.py; a governed Yandex Direct
    connector is bound per reviewed publication (DirectPublicationBinding).
    """
    truth = CONNECTORS["yandex_direct"]
    rows: list[dict[str, object]] = []
    for account_id in account_ids:
        token = await token_store.get(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                                      account_id=_token_key(business_id=business_id, account_id=account_id))
        rows.append(
            {
                "platform": "yandex_direct",
                "account_id": account_id,
                "connected": bool(token),
                "production_ready": bool(truth["production_ready"]),
                "requires_human_approval": bool(truth["requires_human_approval"]),
            }
        )
    return rows


# --- P4-1b: executor publication over main's per-connection readiness (820a8584) ---------------------
async def execute_direct_publication(*, gateway: Any, binding: Any, asset: Any, verify_approval: Any,
                                     idempotency_store: Any, token_store: Any, send: Any, read: Any, expected_currency: str) -> dict[str, Any]:
    """Executor step after DecisionCore + owner approval: readiness -> AdsWriteGateway -> Ads.add -> Ads.get.

    The same canonical gateway (guardrails, breaker, audit) performs the write through a connector bound to
    this one publication; ``verified`` only after the authoritative provider read-back."""
    from bootstrap.ads_write_gateway import ReviewedAdPublication, submit_reviewed_ad_publication
    from interfaces.ads.yandex_direct_governed_execution import GovernedYandexDirectConnector
    from reliability.idempotency_contract import IdempotencyResolution
    from reliability.idempotency_scope import build_idempotency_key

    connector = GovernedYandexDirectConnector(binding=binding, send=send, read=read)

    async def readiness(*, tenant_id, business_id, platform, account_id):
        return await direct_connection_readiness(
            tenant_id=tenant_id, business_id=business_id, account_id=account_id, campaign_id=binding.campaign_id,
            ad_group_id=binding.ad_group_id, token_store=token_store, read=read,
            writes_enabled=bool(getattr(gateway, "writes_enabled", False)), expected_currency=expected_currency or "")

    def reserve(*, tenant_id, business_id, publication_job_id, execution_reference):
        key = build_idempotency_key(tenant_id=tenant_id, namespace="ads_publication", operation="yandex_direct_ad_add",
                                    key=execution_reference, semantic_scope={"business_id": business_id,
                                                                             "publication_job_id": publication_job_id})
        decision = idempotency_store.reserve(key=key, owner_id=execution_reference)
        return "claimed" if decision.resolution is IdempotencyResolution.ACCEPTED else "already_reserved"

    request = ReviewedAdPublication(
        tenant_id=binding.tenant_id, business_id=binding.business_id, publication_job_id=binding.publication_job_id,
        platform="yandex_direct", account_id=binding.account_id, object_type="ad",
        payload={"name": binding.title, "text": binding.description, "href": binding.destination_url, "image": binding.image_hash},
        asset=asset, approval_reference=binding.approval_reference, execution_reference=binding.execution_reference)
    return await submit_reviewed_ad_publication(
        gateway=gateway, request=request, verify_approval=verify_approval, reserve_execution=reserve,
        verify_provider=connector.verify_created_ad, connection_readiness=readiness, connector=connector)


# --- P4-1: the executor's Yandex Direct ad-provider transport (registered by build_ads_runtime, flag-gated) ----
CREATIVE_CONTENT_TYPES = {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8\xff", "image/gif": b"GIF8"}
CREATIVE_MAX_BYTES = 10_000_000  # Direct image limit
_AD_PROVIDER_TRANSPORTS: dict[str, Any] = {}


def register_ad_provider_transport(tenant_id: str, transport: Any) -> None:
    _AD_PROVIDER_TRANSPORTS[str(tenant_id)] = transport


def registered_ad_provider_transport(tenant_id: str) -> Any:
    """The one executor transport for this tenant (None when the per-connection flag is off)."""
    return _AD_PROVIDER_TRANSPORTS.get(str(tenant_id)) if per_connection_readiness_enabled() else None


def _run(coro: Any) -> Any:
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:  # called from inside a running loop: isolate the coroutine
        return pool.submit(asyncio.run, coro).result()


class DirectAdProviderTransport:
    """``RuntimeEffects.ad_provider_action`` transport for Yandex Direct; called only by the executor.

    Reads go through AdsReadService (YandexDirectReadConnector), publication through the same AdsWriteGateway
    (execute_direct_publication), tokens from the single ads TokenStore. Never returns token material."""

    def __init__(self, *, read_service: Any, gateway: Any, tokens: Any, http: Any, idempotency_store: Any,
                 staging_dir: Any, oauth_http: Any = None, oauth_vault: Any = None) -> None:
        from pathlib import Path

        self.read, self.gateway, self.tokens, self.http = read_service, gateway, tokens, http
        self.idempotency_store, self.staging_dir, self.oauth_http = idempotency_store, Path(staging_dir), oauth_http
        self.oauth_vault = oauth_vault  # built by bootstrap (the sanctioned vault instantiator)
        self.oauth_store = SQLiteIdempotencyStore(self.staging_dir.with_suffix(".oauth.sqlite3"))

    def transport_for(self, *, tenant_id: str, business_id: str) -> Any:
        from interfaces.ads.yandex_direct_governed_execution import DirectSealedTransport

        return DirectSealedTransport(http=self.http, tokens=self.tokens, tenant_id=tenant_id, business_id=business_id,
                                     connection_key=direct_connection_key)

    async def business_accounts(self, *, tenant_id: str, business_id: str) -> list[str]:
        keys = await self.tokens.list_account_ids(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT)
        return [k.split("::", 1)[1] for k in keys if k.startswith(f"{business_id}::")]

    def _staged(self, tenant_id: str, business_id: str, sha256: str) -> Any:
        if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
            raise ValueError("creative_sha256_invalid")
        return self.staging_dir / hashlib.sha256(f"{tenant_id}\0{business_id}".encode()).hexdigest()[:32] / sha256

    def stage_creative(self, *, tenant_id: str, business_id: str, data: bytes, content_type: str) -> dict[str, Any]:
        """Content-addressed staging of the owner's image (no provider call); the executor uploads it later."""
        magic = CREATIVE_CONTENT_TYPES.get(content_type)
        if magic is None or not isinstance(data, bytes) or not 0 < len(data) <= CREATIVE_MAX_BYTES or not data.startswith(magic):
            raise ValueError("creative_image_invalid")
        sha = hashlib.sha256(data).hexdigest()
        path = self._staged(tenant_id, business_id, sha)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(data)
        return {"sha256": sha, "size_bytes": len(data), "content_type": content_type}

    def __call__(self, *, action: str, params: dict[str, Any], idempotency_key: str, tenant_id: str) -> dict[str, Any]:
        try:
            return _run(self._dispatch(action, dict(params), str(idempotency_key or ""), str(tenant_id)))
        except PermissionError as exc:
            return {"ok": False, "status": "refused", "error": str(exc)[:60] or "direct_permission"}
        except Exception as exc:  # provider/readout failures are reported, never raised into the executor
            return {"ok": False, "status": "failed", "error": str(exc)[:60] or type(exc).__name__}

    def _binding(self, tenant_id: str, p: dict[str, Any], key: str) -> Any:
        from interfaces.ads.yandex_direct_governed_execution import DirectPublicationBinding

        return DirectPublicationBinding(
            tenant_id=tenant_id, business_id=p["business_id"], account_id=p["account_id"],
            publication_job_id=p["publication_job_id"], execution_reference=key, approval_reference=p["approval_reference"],
            campaign_id=int(p["campaign_id"]), ad_group_id=int(p["ad_group_id"]), image_hash=p["image_hash"],
            title=p["title"], description=p["text"], destination_url=p["url"])

    def _asset(self, tenant_id: str, p: dict[str, Any]) -> Any:
        from contracts.ad_publication_asset import AdAssetKind, AdAssetSource, AdAssetState, AdPublicationAssetEvidence

        a = p["asset"]
        return AdPublicationAssetEvidence(
            tenant_id=tenant_id, business_id=p["business_id"], publication_job_id=p["publication_job_id"], asset_id=a["asset_id"],
            kind=AdAssetKind.IMAGE, source=AdAssetSource.UPLOAD, content_type=a["content_type"], sha256=a["sha256"],
            size_bytes=int(a["size_bytes"]), state=AdAssetState.READY, provider_image_hash=p["image_hash"])

    async def _exclusive_account(self, tenant_id: str, business_id: str, account: str) -> None:
        keys = await self.tokens.list_account_ids(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT)
        if [k for k in keys if k.endswith("::" + account)] != [direct_connection_key(business_id=business_id, account_id=account)]:
            raise PermissionError("direct_account_missing_or_shared")

    async def credential_version(self, tenant_id, business_id, account):
        await self._exclusive_account(tenant_id, business_id, account)
        token = await self.tokens.get(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                                      account_id=direct_connection_key(business_id=business_id, account_id=account))
        if not token or not token.get("access_token"):
            raise PermissionError("direct_connection_missing")
        return hashlib.sha256(token["access_token"].encode()).hexdigest()

    async def _account_currency(self, tenant_id, business_id, account, *, exact=False):
        version = await self.credential_version(tenant_id, business_id, account)
        transport = self.transport_for(tenant_id=tenant_id, business_id=business_id)
        raw = await transport.account_currency(account_id=account, credential_version=version) if exact else await transport.read(account_id=account, service="clients", request={
            "method": "get", "params": {"FieldNames": ["Login", "ClientId", "Currency"]}})
        client = _required_direct_row(raw, "Clients")
        currency = _verified_currency(client, account)
        if not currency or version != await self.credential_version(tenant_id, business_id, account):
            raise PermissionError("direct_cost_currency_unverified")
        return transport, client, currency, version

    async def _dispatch(self, action: str, p: dict[str, Any], key: str, tenant_id: str) -> dict[str, Any]:
        from interfaces.ads import yandex_direct_governed_execution as yd

        business_id = str(p.get("business_id") or "")
        if not business_id:
            raise PermissionError("business_scope_required")
        if action == "read_account_balance":
            if not per_connection_readiness_enabled():
                raise PermissionError("direct_connection_business_scope_required")
            account = p["account_id"]
            version = await self.credential_version(tenant_id, business_id, account)
            proof = await self.transport_for(tenant_id=tenant_id, business_id=business_id).account_balance(account_id=account, credential_version=version)
            if version != await self.credential_version(tenant_id, business_id, account):
                raise PermissionError("direct_connection_changed")
            return {"ok": True, "status": "verified", "provider": "yandex_direct", "tenant_id": tenant_id,
                    "business_id": business_id, "observed_at": datetime.now(UTC).isoformat(), "credential_version":version, **proof}
        if action == "read_account_currency":
            if not per_connection_readiness_enabled():
                raise PermissionError("direct_account_currency_disabled")
            account = p["account_id"]
            _, client, currency, version = await self._account_currency(tenant_id, business_id, account, exact=True)
            return {"ok": True, "status": "verified", "provider": "yandex_direct", "tenant_id": tenant_id, "business_id": business_id,
                    "account_id": account, "provider_account_id": client["ClientId"], "currency": currency,
                    "observed_at": datetime.now(UTC).isoformat(), "credential_version": version}
        if action == "read_account_funding_readiness":
            account = p["account_id"]
            if not per_connection_readiness_enabled():
                raise PermissionError("direct_account_readiness_disabled")
            transport, client, currency, version = await self._account_currency(tenant_id,business_id,account,exact=True)
            balance = await transport.account_balance(account_id=account,credential_version=version)
            if balance["currency"] != currency:
                raise PermissionError("direct_account_currency_mismatch")
            observed = datetime.now(UTC)
            end = observed.astimezone(ZoneInfo(ad_signal.DIRECT_REPORT_TIMEZONE)).date()-timedelta(days=1)
            cost = await transport.account_week_cost(account_id=account,end=end,credential_version=version)
            if version != await self.credential_version(tenant_id,business_id,account):
                raise PermissionError("direct_account_scope_changed")
            return {"ok":True,"status":"verified","provider":"yandex_direct","tenant_id":tenant_id,"business_id":business_id,
                    **balance,"client_id":client["ClientId"],"observed_at":observed.isoformat(),"report_observed_at":datetime.now(UTC).isoformat(),
                    "period_start":(end-timedelta(days=6)).isoformat(),"period_end":end.isoformat(),"spend_micros":cost,
                    "credential_version":version,"verification_contract":ad_signal.DIRECT_ACCOUNT_READINESS_CONTRACT}
        if action == "read_campaign_cost":
            account, campaign, day = p["account_id"], p["campaign_id"], p["report_date"]
            if type(campaign) is not int or not 0 < campaign < 2**63 or date.fromisoformat(day).isoformat() != day or date.fromisoformat(day) > datetime.now(ZoneInfo(ad_signal.DIRECT_REPORT_TIMEZONE)).date():
                raise ValueError("direct_cost_scope_invalid")
            transport, client, currency, version = await self._account_currency(tenant_id, business_id, account, exact=True)
            micros = await transport.campaign_day_cost(account_id=account, campaign_id=campaign, day=day, credential_version=version)
            if version != await self.credential_version(tenant_id, business_id, account):
                raise PermissionError("direct_account_changed")
            return {"ok": True, "status": "verified", "account_id": account, "client_id": client["ClientId"],
                    "campaign_id": campaign, "report_date": day, "currency": currency, "cost_micros": micros,
                    "observed_at": datetime.now(UTC).isoformat(), "provider": "yandex_direct", ad_signal.DIRECT_REPORT_TIMEZONE_FIELD: ad_signal.DIRECT_REPORT_TIMEZONE, "verification_contract": ad_signal.DIRECT_COST_VERIFICATION_CONTRACT,
                    "tenant_id": tenant_id, "business_id": business_id}
        if action == "list_campaigns":
            accounts = [str(p["account_id"])] if p.get("account_id") else await self.business_accounts(tenant_id=tenant_id, business_id=business_id)
            if not accounts:
                raise PermissionError("direct_connection_missing")
            rows, currencies, versions = [], {}, {}
            for acc in accounts:
                _, _, currencies[acc], versions[acc] = await self._account_currency(tenant_id,business_id,acc,exact=True)
                for c in await self.read.list_campaigns(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                                                        account_id=direct_connection_key(business_id=business_id, account_id=acc)):
                    rows.append({"campaign_id": c.ref.object_id, "name": c.name, "state": str(c.raw.get("State") or ""),
                                 "status": str(c.raw.get("Status") or ""), "account_id": acc})
            for acc,version in versions.items():
                if version!=await self.credential_version(tenant_id,business_id,acc):
                    raise PermissionError("direct_connection_changed")
            return {"ok": True, "status": "done", "campaigns": rows, "account_currencies": currencies, "credential_versions":versions,
                    "currency_observed_at": datetime.now(UTC).isoformat()}
        if action == "list_ad_groups":
            account, campaign = str(p["account_id"]),int(p["campaign_id"])
            version=await self.credential_version(tenant_id,business_id,account)
            groups = await self.read.list_ad_groups(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT, campaign_id=campaign,
                                                    account_id=direct_connection_key(business_id=business_id, account_id=account))
            if version!=await self.credential_version(tenant_id,business_id,account):
                raise PermissionError("direct_connection_changed")
            return {"ok": True, "status": "done", "ad_groups": groups, "credential_versions":{account:version}, "observed_at":datetime.now(UTC).isoformat()}
        if action == "upload_image":
            import base64

            path = self._staged(tenant_id, business_id, str(p["sha256"]))
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != p["sha256"]:
                raise PermissionError("creative_staging_tampered")
            t = self.transport_for(tenant_id=tenant_id, business_id=business_id)
            image_hash = yd.parse_adimages_add(await t.call(account_id=str(p["account_id"]), service="adimages", request=yd.prepare_adimages_add(
                image_b64=base64.b64encode(data).decode("ascii"), name=f"bai-{p['sha256'][:16]}")))
            yd.verify_adimages_get(await t.read(account_id=str(p["account_id"]), service="adimages",
                                                request=yd.prepare_adimages_get(image_hash)), image_hash=image_hash)
            return {"ok": True, "status": "verified", "image_hash": image_hash, "sha256": p["sha256"], "size_bytes": len(data)}
        if action in {"publish_ad", "ad_status"}:
            from types import SimpleNamespace

            from application.business_flows.ad_proposals import AdDraft, approval_verifier

            if not key:
                raise PermissionError("execution_reference_required")
            binding, asset = self._binding(tenant_id, p, key), self._asset(tenant_id, p)
            t = self.transport_for(tenant_id=tenant_id, business_id=business_id)
            if action == "ad_status":  # read-back only, never a new write
                proof = await yd.GovernedYandexDirectConnector(binding=binding, send=t.send, read=t.read).verify_created_ad(
                    tenant_id=tenant_id, business_id=business_id, platform="yandex_direct", account_id=binding.account_id,
                    publication_job_id=binding.publication_job_id, object_id=str(p["object_id"]), asset=asset)
                return {"ok": proof.get("verified") is True, **proof}
            ap_, d_ = p["approval"], p["draft"]
            draft = AdDraft(draft_id=binding.publication_job_id, title=binding.title, text=binding.description, url=binding.destination_url,
                            approval_id=binding.approval_reference, weekly_cap_minor=int(d_["weekly_cap_minor"]), currency=str(d_["currency"]))
            verify = approval_verifier({binding.approval_reference: SimpleNamespace(**ap_)}, draft)
            out = await execute_direct_publication(gateway=self.gateway, binding=binding, asset=asset, verify_approval=verify,
                                                   idempotency_store=self.idempotency_store, token_store=self.tokens, send=t.send, read=t.read, expected_currency=draft.currency)
            return {**out, "ok": out.get("status") == "verified"}
        raise ValueError("direct_action_unsupported")
