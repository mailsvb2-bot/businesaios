"""Wave 6: wire Yandex Direct into AdsConnectorRegistry (port of ClientPlatform ad_connections).

Reuses existing owners only: oauth_state/authorize_builder/YandexOAuthExchanger for the
connection and the async TokenStore port for tokens. Governed publication stays with
bootstrap.ads_write_gateway + GovernedYandexDirectConnector. Opt-in: BUSINESAIOS_AD_CONNECTIONS=1.
Client secret comes from a SecretVault reference, never from config text.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Mapping
from typing import Any

from interfaces.ads.base import AdsPlatform
from interfaces.ads.oauth.authorize_builder import OAuthAuthorizeParams, build_authorize_url
from interfaces.ads.oauth_exchange import OAuthClientConfig, YandexOAuthExchanger
from interfaces.ads.oauth_state import build_state, parse_state
from interfaces.ads.registry import CONNECTORS

CANON_ADS_CONNECTOR_WIRING = True
YANDEX_AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
YANDEX_TOKEN_URL = "https://oauth.yandex.ru/token"
STATE_MAX_AGE_SEC = 900
REUSABLE_OAUTH_CODE_ERRORS = frozenset({"provider_invalid_grant", "provider_bad_verification_code"})


def oauth_state_digest(state: str) -> str:
    """Only the digest of an OAuth state is ever persisted, never the state itself."""
    return hashlib.sha256(str(state).encode()).hexdigest()


class InMemoryOAuthStateStore:
    """Single-use bookkeeping for stateless OAuth states (reserve -> consume | release).

    In-process reference/fake implementation of the store port; production wiring injects a durable one.
    """

    def __init__(self) -> None:
        self.consumed: dict[str, str] = {}
        self.reserved: set[str] = set()

    def reserve(self, digest: str) -> bool:
        if digest in self.consumed or digest in self.reserved:
            return False
        self.reserved.add(digest)
        return True

    def release(self, digest: str) -> None:
        self.reserved.discard(digest)

    def consume(self, digest: str, reason: str = "completed") -> bool:
        self.reserved.discard(digest)
        if digest in self.consumed:
            return False
        self.consumed[digest] = reason
        return True


def _checked_state(tenant_id: str, state: str, now: float | None) -> None:
    parsed = parse_state(state)
    age = (now or time.time()) - (parsed.issued_at_ts if parsed else 0)
    if parsed is None or parsed.tenant_id != tenant_id or not 0 <= age <= STATE_MAX_AGE_SEC:
        raise PermissionError("oauth_state_invalid")


def cancel_yandex_direct_oauth(*, tenant_id: str, state: str, oauth_store: Any, now: float | None = None) -> bool:
    """Consume an outstanding OAuth state without contacting the provider (donor cancel). True = newly cancelled."""
    _checked_state(tenant_id, state, now)
    return bool(oauth_store.consume(oauth_state_digest(state), "cancelled"))


def settle_failed_oauth_completion(*, oauth_store: Any, digest: str, reusable: bool) -> None:
    """After a failed code exchange: a provider-reported reusable error releases the state, anything else burns it."""
    if reusable:
        oauth_store.release(digest)
    else:
        oauth_store.consume(digest, "failed")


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
        ("clients", {"method": "get", "params": {"FieldNames": ["Login", "Grants"]}}),
        ("campaigns", {"method": "get", "params": {"SelectionCriteria": {"Ids": [campaign_id]},
                                                  "FieldNames": ["Id", "State", "Status"]}}),
        ("adgroups", {"method": "get", "params": {"SelectionCriteria": {"Ids": [ad_group_id]},
                                                 "FieldNames": ["Id", "CampaignId", "Status"]}}),
    )


def _required_direct_row(response: object, key: str):
    if not isinstance(response, Mapping) or response.get("error") is not None:
        raise ValueError("direct_provider_read_failed")
    result = response.get("result")
    rows = result.get(key) if isinstance(result, Mapping) else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        raise ValueError("direct_provider_read_ambiguous")
    return rows[0]


async def direct_connection_readiness(
    *, tenant_id: str, business_id: str, account_id: str,
    campaign_id: int, ad_group_id: int, token_store: Any, read: Any, writes_enabled: bool,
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
            rights = _required_direct_row(received["clients"], "Clients").get("Grants")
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
    return str((env or os.environ).get("BUSINESAIOS_AD_CONNECTIONS", "0")).strip().lower() in {"1", "true", "yes"}


def yandex_direct_configured(env: Mapping[str, str] | None = None) -> bool:
    e = env or os.environ
    return bool(e.get("YANDEX_DIRECT_CLIENT_ID") and e.get("YANDEX_DIRECT_CLIENT_SECRET_REF"))


def start_yandex_direct_oauth(*, tenant_id: str, redirect_uri: str, env: Mapping[str, str] | None = None) -> str:
    e = env or os.environ
    if not ad_connections_enabled(e) or not yandex_direct_configured(e):
        raise PermissionError("ad_connections_disabled")
    params = OAuthAuthorizeParams(
        base_url=YANDEX_AUTHORIZE_URL,
        client_id=e["YANDEX_DIRECT_CLIENT_ID"],
        redirect_uri=redirect_uri,
        scope="direct:api",
        state=build_state(tenant_id=tenant_id),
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
    vault: Any,
    token_store: Any,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
    oauth_store: Any = None,
    business_id: str | None = None,
) -> dict[str, Any]:
    """Validate state (tenant + age), exchange the code, store the token; returns no token material.

    With ``oauth_store`` the state is single-use: a cancelled/used state is rejected and a failed exchange
    releases (reusable provider error) or burns the state.
    """
    e = env or os.environ
    _checked_state(tenant_id, state, now)
    token_key = _token_key(business_id=business_id, account_id=account_id)
    digest = oauth_state_digest(state)
    if oauth_store is not None and not oauth_store.reserve(digest):
        raise PermissionError("oauth_state_consumed")
    try:
        cfg = OAuthClientConfig(
            token_url=YANDEX_TOKEN_URL,
            client_id=e["YANDEX_DIRECT_CLIENT_ID"],
            client_secret=vault.get_secret(e["YANDEX_DIRECT_CLIENT_SECRET_REF"]),
        )
        result = await YandexOAuthExchanger(http=http, cfg=cfg).exchange(code=code, redirect_uri=redirect_uri)
    except Exception as exc:
        if oauth_store is not None:
            settle_failed_oauth_completion(
                oauth_store=oauth_store, digest=digest, reusable=getattr(exc, "code", "") in REUSABLE_OAUTH_CODE_ERRORS
            )
        raise
    token = {
        "access_token": result.access_token,
        "refresh_token": result.refresh_token,
        "expires_in": result.expires_in,
    }
    await token_store.put(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                          account_id=token_key, token=token)
    if oauth_store is not None:
        oauth_store.consume(digest, "completed")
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
                                     idempotency_store: Any, token_store: Any, send: Any, read: Any) -> dict[str, Any]:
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
            writes_enabled=bool(getattr(gateway, "writes_enabled", False)))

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
SPEND_CONTROL_ACTIONS = frozenset({"read_budget", "configure_budget", "moderate_ad", "suspend_ad", "create_campaign",
                                  "performance_report", "upload_video", "attach_video"})
VIDEO_CONTENT_TYPES = {"video/mp4": (4, b"ftyp"), "video/quicktime": (4, b"ftyp"), "video/webm": (0, b"\x1aE\xdf\xa3")}
VIDEO_MAX_BYTES = 100_000_000  # Direct video limit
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
        self.oauth_store = InMemoryOAuthStateStore()  # process-local single-use OAuth states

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

    def _staged_bytes(self, tenant_id: str, business_id: str, sha256: str) -> bytes:
        data: bytes = self._staged(tenant_id, business_id, sha256).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise PermissionError("creative_staging_tampered")
        return data

    def stage_creative(self, *, tenant_id: str, business_id: str, data: bytes, content_type: str) -> dict[str, Any]:
        """Content-addressed staging of the owner's image or clip (no provider call); the executor uploads it later."""
        video = content_type in VIDEO_CONTENT_TYPES
        offset, magic = VIDEO_CONTENT_TYPES[content_type] if video else (0, CREATIVE_CONTENT_TYPES.get(content_type))
        if (magic is None or not isinstance(data, bytes) or not 0 < len(data) <= (VIDEO_MAX_BYTES if video else CREATIVE_MAX_BYTES)
                or not data.startswith(magic, offset)):
            raise ValueError("creative_image_invalid")
        if not video:  # Direct takes one square: every picture becomes a clean 1080x1080 JPEG without metadata
            from application.business_flows.ad_media import AssetError, normalize_image

            try:
                data, content_type = normalize_image(data), "image/jpeg"
            except AssetError as exc:
                raise ValueError("creative_image_invalid") from exc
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

    async def _spend_control(self, action: str, p: dict[str, Any], tenant_id: str, business_id: str) -> dict[str, Any]:
        """Budget reads, consented caps, exact-ad moderation/suspension and managed drafts for one bound account."""
        from interfaces.ads.yandex_direct_spend_control import DirectSpendControl

        accounts = await self.business_accounts(tenant_id=tenant_id, business_id=business_id)
        account = str(p.get("account_id") or (accounts[0] if len(accounts) == 1 else ""))
        if account not in accounts:
            raise PermissionError("direct_account_ambiguous" if accounts and not account else "direct_connection_missing")
        control = DirectSpendControl(account_id=account, transport=self.transport_for(tenant_id=tenant_id, business_id=business_id))
        if action == "create_campaign":
            result = await control.ensure_managed_campaign(name=str(p["name"]), region_ids=list(p["region_ids"]), start_date=str(p["start_date"]))
        elif action == "read_budget":
            result = await control.read_budget(campaign_id=p["campaign_id"], report_date=str(p["report_date"]))
        elif action == "configure_budget":
            result = await control.configure_budget(campaign_id=p["campaign_id"], hard_cap_minor=p["hard_cap_minor"], daily_cap_minor=p["daily_cap_minor"])
        elif action == "performance_report":
            rows = await control.performance(by=str(p["by"]), ids=p["ids"], date_from=str(p["date_from"]), date_to=str(p["date_to"]))
            result = {"rows": rows, "account_id": account, "currency": (await control.campaign(p["currency_campaign_id"]))["currency"]}
        elif action == "upload_video":
            data = self._staged_bytes(tenant_id, business_id, str(p["sha256"]))
            result = await control.upload_video(data=data, name=f"bai-{p['sha256'][:16]}")
        elif action == "attach_video":
            result = await control.attach_video(campaign_id=p["campaign_id"], ad_id=p["ad_id"], video_id=str(p["video_id"]), creative_id=str(p.get("creative_id") or ""))
        else:
            result = await control.act_on_ads(action.removesuffix("_ad"), campaign_id=p["campaign_id"], ad_ids=p.get("ad_ids") or ())
        return {"ok": True, "status": "verified", **result}

    async def _dispatch(self, action: str, p: dict[str, Any], key: str, tenant_id: str) -> dict[str, Any]:
        from interfaces.ads import yandex_direct_governed_execution as yd

        business_id = str(p.get("business_id") or "")
        if not business_id:
            raise PermissionError("business_scope_required")
        if action in SPEND_CONTROL_ACTIONS:
            return await self._spend_control(action, p, tenant_id, business_id)
        if action == "list_campaigns":
            accounts = [str(p["account_id"])] if p.get("account_id") else await self.business_accounts(tenant_id=tenant_id, business_id=business_id)
            if not accounts:
                raise PermissionError("direct_connection_missing")
            rows = []
            for acc in accounts:
                for c in await self.read.list_campaigns(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                                                        account_id=direct_connection_key(business_id=business_id, account_id=acc)):
                    rows.append({"campaign_id": c.ref.object_id, "name": c.name, "state": str(c.raw.get("State") or ""),
                                 "status": str(c.raw.get("Status") or ""), "account_id": acc})
            return {"ok": True, "status": "done", "campaigns": rows}
        if action == "list_ad_groups":
            groups = await self.read.list_ad_groups(tenant_id=tenant_id, platform=AdsPlatform.YANDEX_DIRECT, campaign_id=int(p["campaign_id"]),
                                                    account_id=direct_connection_key(business_id=business_id, account_id=str(p["account_id"])))
            return {"ok": True, "status": "done", "ad_groups": groups}
        if action == "upload_image":
            import base64

            data = self._staged_bytes(tenant_id, business_id, str(p["sha256"]))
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
                                                   idempotency_store=self.idempotency_store, token_store=self.tokens, send=t.send, read=t.read)
            return {**out, "ok": out.get("status") == "verified"}
        raise ValueError("direct_action_unsupported")
