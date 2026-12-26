"""Yandex Direct governed execution adapter for the existing AdsWriteGateway.

This is NOT a second publisher. Registration and live writes remain disabled
until provider credentials, capability certification and owner approval exist.
Injected transport must be the canonical sealed effects HTTP provider.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from interfaces.ads.base import AdsPlatform
from interfaces.ads.yandex_direct_publication_proof import (
    DirectAdIdentity,
    parse_ads_add_receipt,
    prepare_ads_add,
    prepare_ads_get,
    validate_publication_context,
    verify_ads_get,
)

ProviderTransport = Callable[..., Awaitable[Mapping[str, Any]]]


def _required(label: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 180:
        raise ValueError(f"direct_{label}_invalid")
    return value


@dataclass(frozen=True)
class DirectPublicationBinding:
    tenant_id: str
    business_id: str
    account_id: str
    publication_job_id: str
    execution_reference: str
    approval_reference: str
    campaign_id: int
    ad_group_id: int
    image_hash: str
    title: str
    description: str
    destination_url: str

    def __post_init__(self):
        for key in ("tenant_id", "business_id", "account_id", "publication_job_id",
                    "execution_reference", "approval_reference"):
            _required(key, getattr(self, key))
        validate_publication_context(
            tenant_id=self.tenant_id, business_id=self.business_id,
            account_id=self.account_id, approval_reference=self.approval_reference,
            execution_reference=self.execution_reference, campaign_id=self.campaign_id,
            ad_group_id=self.ad_group_id, image_hash=self.image_hash)
        prepare_ads_add(ad_group_id=self.ad_group_id, title=self.title,
                        description=self.description, destination_url=self.destination_url,
                        image_hash=self.image_hash)


class GovernedYandexDirectConnector:
    """Opt-in adapter. Only the canonical gateway may call create_or_update.

    Transport callable is supplied by existing sealed effects and authenticates
    against a pre-bound provider account. No raw token, client-login or URL enters
    the mutable publication payload.
    """

    platform = AdsPlatform.YANDEX_DIRECT

    def __init__(self, *, binding: DirectPublicationBinding,
                 send: ProviderTransport, read: ProviderTransport):
        if not callable(send) or not callable(read):
            raise ValueError("direct_provider_transport_required")
        self.binding, self._send, self._read = binding, send, read

    async def create_or_update(self, *, tenant_id: str, account_id: str,
                               object_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        bound = self.binding
        if tenant_id != bound.tenant_id or account_id != bound.account_id or object_type != "ad":
            raise PermissionError("direct_publication_scope_mismatch")
        expected = {"name": bound.title, "text": bound.description,
                    "href": bound.destination_url, "image": bound.image_hash}
        if type(payload) is not dict or payload != expected:
            raise PermissionError("direct_publication_payload_changed")
        request = prepare_ads_add(
            ad_group_id=bound.ad_group_id, title=bound.title,
            description=bound.description, destination_url=bound.destination_url,
            image_hash=bound.image_hash)
        response = await self._send(account_id=bound.account_id, request=request)
        ad_id = parse_ads_add_receipt(response)
        # Returning a provider ID only acknowledges creation: the canonical
        # reviewed publication gateway MUST perform independent readback.
        return {"status": "accepted", "object_id": str(ad_id)}

    async def verify_created_ad(self, *, tenant_id: str, business_id: str,
                                platform: str, account_id: str, publication_job_id: str,
                                object_id: str, asset: Any) -> dict[str, Any]:
        bound = self.binding
        if (tenant_id, business_id, platform, account_id, publication_job_id) != (
            bound.tenant_id, bound.business_id, "yandex_direct",
            bound.account_id, bound.publication_job_id):
            raise PermissionError("direct_readback_scope_mismatch")
        if (getattr(asset, "provider_image_hash", None) != bound.image_hash
                or getattr(asset, "tenant_id", None) != bound.tenant_id
                or getattr(asset, "business_id", None) != bound.business_id
                or getattr(asset, "publication_job_id", None) != bound.publication_job_id):
            raise PermissionError("direct_readback_asset_mismatch")
        if not isinstance(object_id, str) or not object_id.isascii() or not object_id.isdecimal():
            raise ValueError("direct_readback_id_invalid")
        ad_id = int(object_id)
        request = prepare_ads_get(ad_id)
        response = await self._read(account_id=bound.account_id, request=request)
        return verify_ads_get(response, expected=DirectAdIdentity(
            ad_id=ad_id, ad_group_id=bound.ad_group_id,
            campaign_id=bound.campaign_id, media_hash=bound.image_hash,
            destination_url=bound.destination_url))


# --- P4-1: sealed Direct API v5 transport + read connector (registered only behind the per-connection flag) ---
DIRECT_API_BASE = "https://api.direct.yandex.com/json/v5/"
DIRECT_SERVICES = frozenset({"ads", "campaigns", "adgroups", "clients", "adimages"})


class DirectSealedTransport:
    """Authenticates one business-bound connection with the token from the single ads TokenStore.

    ``http`` is the sealed EffectsHTTPClient; the token never leaves this object and never enters a
    publication payload or a fact."""

    def __init__(self, *, http: Any, tokens: Any, tenant_id: str, business_id: str, connection_key: Callable[..., str]):
        self._http, self._tokens, self.tenant_id, self.business_id = http, tokens, tenant_id, business_id
        self._key = connection_key

    async def _headers(self, account_id: str) -> dict[str, str]:
        token = await self._tokens.get(tenant_id=self.tenant_id, platform=AdsPlatform.YANDEX_DIRECT,
                                       account_id=self._key(business_id=self.business_id, account_id=account_id))
        if not token or not token.get("access_token"):
            raise PermissionError("direct_connection_missing")
        return {"Authorization": f"Bearer {token['access_token']}", "Client-Login": account_id, "Accept-Language": "ru"}

    async def call(self, *, account_id: str, service: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if service not in DIRECT_SERVICES:
            raise PermissionError("direct_service_not_allowed")
        return await self._http.post(DIRECT_API_BASE + service, headers=await self._headers(account_id), data=dict(request))

    async def _bound_headers(self, account_id: str, version: str) -> dict[str, str]:
        headers = await self._headers(account_id)
        if hashlib.sha256(headers["Authorization"].removeprefix("Bearer ").encode()).hexdigest() != version:
            raise PermissionError("direct_connection_changed")
        return headers

    async def inventory(self, *, account_id, service, request):
        if service not in {"campaigns","adgroups"} or request.get("method")!="get":
            raise PermissionError("direct_inventory_read_only")
        headers=await self._headers(account_id)
        result=_exact_direct_json(await self._http.post_exact(DIRECT_API_BASE+service,headers=headers,data=request))
        if headers!=await self._headers(account_id):
            raise PermissionError("direct_connection_changed")
        rows=_required_inventory_rows(result,"Campaigns" if service=="campaigns" else "AdGroups")
        return rows

    async def account_currency(self, *, account_id: str, credential_version: str) -> Mapping[str, Any]:
        """Strict HTTP/JSON identity read; no redirects, ambiguous duplicate keys or non-success envelope."""
        headers = await self._bound_headers(account_id, credential_version)
        response = await self._http.post_exact(DIRECT_API_BASE+"clients", headers=headers, data={
            "method":"get","params":{"FieldNames":["Login","ClientId","Currency"]}})
        await self._bound_headers(account_id, credential_version)
        return _exact_direct_json(response)

    async def account_balance(self, *, account_id: str, credential_version: str | None = None) -> dict[str, Any]:
        """Official Live4 read-only Get: raw decimal JSON, no redirect or retry."""
        key = self._key(business_id=self.business_id, account_id=account_id)
        async def credential():
            return await self._tokens.get(tenant_id=self.tenant_id, platform=AdsPlatform.YANDEX_DIRECT, account_id=key)

        token = await credential()
        if not token or not token.get("access_token") or credential_version is not None and hashlib.sha256(token["access_token"].encode()).hexdigest() != credential_version:
            raise PermissionError("direct_connection_missing_or_changed")
        try:
            response = await self._http.post_exact("https://api.direct.yandex.ru/live/v4/json/", data={
                "method": "AccountManagement", "param": {"Action": "Get", "SelectionCriteria": {"Logins": [account_id]}},
                "token": token["access_token"], "locale": "ru"})
            proof = _parse_account_balance(response, account_id)
        except (ValueError, KeyError, TypeError, RuntimeError, OSError, AttributeError, RecursionError, OverflowError):
            raise ValueError("direct_balance_unverified") from None
        if await credential() != token:
            raise PermissionError("direct_connection_changed")
        return proof


    async def account_week_cost(self, *, account_id: str, end: date, credential_version: str) -> int:
        """Unfiltered account-level report: require every completed day, no inferred zero on omissions."""
        start = end - timedelta(days=6)
        result = await self._http.post_exact("https://api.direct.yandex.com/json/v501/reports",
            headers={**await self._bound_headers(account_id, credential_version), "processingMode":"online", "skipReportHeader":"true", "skipReportSummary":"true"},
            data={"params":{"SelectionCriteria":{"DateFrom":start.isoformat(),"DateTo":end.isoformat()},
                "FieldNames":["Date","Cost"],"ReportName":f"BAI-account-{start}-{end}","ReportType":"ACCOUNT_PERFORMANCE_REPORT",
                "DateRangeType":"CUSTOM_DATE","Format":"TSV","IncludeVAT":"YES","IncludeDiscount":"YES"}})
        await self._bound_headers(account_id, credential_version)
        if result.get("status") != 200 or not isinstance(result.get("text"), str) or len(result["text"].encode()) > 65536:
            raise ValueError("direct_account_week_report_unverified")
        rows = result["text"].splitlines()
        if len(rows) != 8 or rows[0] != "Date\tCost":
            raise ValueError("direct_account_week_coverage_incomplete")
        values = [row.split("\t") for row in rows[1:]]
        if any(len(row)!=2 or not row[1].isascii() or not row[1].isdecimal() or len(row[1])>18 for row in values) or {row[0] for row in values} != {(start+timedelta(days=i)).isoformat() for i in range(7)}:
            raise ValueError("direct_account_week_report_invalid")
        return sum(int(row[1]) for row in values)

    async def campaign_day_cost(self, *, account_id: str, campaign_id: int, day: str, credential_version: str) -> int:
        """Official Reports read-only POST, one campaign/day, VAT included, unrounded integer micros."""
        result = await self._http.post_exact("https://api.direct.yandex.com/json/v501/reports",
            headers={**await self._bound_headers(account_id, credential_version), "processingMode": "online", "skipReportHeader": "true",
                     "skipReportSummary": "true"}, data={"params": {
                "SelectionCriteria": {"DateFrom": day, "DateTo": day,
                    "Filter": [{"Field": "CampaignId", "Operator": "IN", "Values": [str(campaign_id)]}]},
                "FieldNames": ["Date", "CampaignId", "Cost"], "ReportName": f"BAI-{campaign_id}-{day}",
                "ReportType": "CAMPAIGN_PERFORMANCE_REPORT", "DateRangeType": "CUSTOM_DATE",
                "Format": "TSV", "IncludeVAT": "YES", "IncludeDiscount": "YES"}})
        await self._bound_headers(account_id, credential_version)
        if result.get("status") != 200 or not isinstance(result.get("text"), str) or len(result["text"].encode()) > 65536:
            raise ValueError("direct_cost_report_not_ready")
        rows = result["text"].splitlines()
        if len(rows) != 2 or rows[0] != "Date\tCampaignId\tCost":
            raise ValueError("direct_cost_report_missing_or_ambiguous")
        date, campaign, cost = rows[1].split("\t")
        if (date, campaign) != (day, str(campaign_id)) or not cost.isascii() or not cost.isdecimal() or len(cost) > 18:
            raise ValueError("direct_cost_report_scope_or_amount_invalid")
        return int(cost)

    async def send(self, *, account_id: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return await self.call(account_id=account_id, service="ads", request=request)

    async def read(self, *, account_id: str, request: Mapping[str, Any], service: str = "ads") -> Mapping[str, Any]:
        if request.get("method") != "get":
            raise PermissionError("direct_read_must_be_get")
        return await self.call(account_id=account_id, service=service, request=request)



def _exact_direct_json(response: Mapping[str, Any]) -> Mapping[str, Any]:
    def unique(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError("direct_balance_duplicate_key")
        return row

    raw = response.get("text")
    if response.get("status") != 200 or not isinstance(raw, str) or len(raw.encode()) > 65536:
        raise ValueError("direct_balance_unverified")
    def invalid_constant(_):
        raise ValueError("direct_balance_nonfinite")

    root = json.loads(raw, parse_float=Decimal, parse_constant=invalid_constant, object_pairs_hook=unique)
    if not isinstance(root, Mapping):
        raise ValueError("direct_response_invalid")
    return root


def _parse_account_balance(response: Mapping[str, Any], account_id: str) -> dict[str, Any]:
    from interfaces.ads.registry import funding_capabilities

    root = _exact_direct_json(response)
    result = root["data"]
    rows = result["Accounts"]
    errors = ("error", "error_code", "Errors", "ActionsResult", "LimitedBy")
    if not isinstance(rows, list) or len(rows) != 1 or any(r.get(k) for r in (root, result, rows[0]) for k in errors):
        raise ValueError("direct_balance_unverified")
    row = rows[0]
    identity, currency, amount = row["AccountID"], row["Currency"], row["Amount"]
    if row["Login"] != account_id or type(identity) is not int or not 0 < identity < 2**63 or currency not in funding_capabilities("yandex_direct")["supported_account_currencies"]:
        raise ValueError("direct_balance_scope_invalid")
    if type(amount) is int:
        amount = Decimal(amount)
    if not isinstance(amount, Decimal) or not amount.is_finite() or not -20 <= amount.as_tuple().exponent <= 20 or len(amount.as_tuple().digits) > 38:
        raise ValueError("direct_balance_decimal_invalid")
    n, d = amount.as_integer_ratio()
    minor, remainder = divmod(n * 100, d)
    if remainder or not -2**63 < minor < 2**63:
        raise ValueError("direct_balance_minor_invalid")
    return {"account_id": account_id, "provider_account_id": identity, "currency": currency, "balance_minor": minor}


def _result_rows(response: object, key: str) -> list[Mapping[str, Any]]:
    if not isinstance(response, Mapping) or response.get("error") is not None:
        raise RuntimeError("direct_provider_error")
    result = response.get("result")
    rows = result.get(key, []) if isinstance(result, Mapping) else None
    if not isinstance(rows, list) or not all(isinstance(r, Mapping) for r in rows):
        raise RuntimeError("direct_readout_invalid")
    return rows


def _required_inventory_rows(response, key):
    result=response.get("result")
    if not isinstance(result,Mapping) or result.get("LimitedBy") is not None or any(response.get(k) is not None for k in ("error","error_code")) or key not in result:
        raise ValueError("direct_inventory_incomplete")
    rows=_result_rows(response,key)
    if any(type(r.get("Id")) is not int or not 0<r["Id"]<2**63 or not isinstance(r.get("Name"),str) or not 0<len(r["Name"])<=255 or not isinstance(r.get("Status"),str) or r.get("Errors") for r in rows) or len({r["Id"] for r in rows})!=len(rows):
        raise ValueError("direct_inventory_invalid")
    return rows

def prepare_adimages_add(*, image_b64: str, name: str) -> dict[str, object]:
    return {"method": "add", "params": {"AdImages": [{"ImageData": image_b64, "Name": name[:255]}]}}


def parse_adimages_add(response: object) -> str:
    rows = _result_rows(response, "AddResults")
    if len(rows) != 1 or rows[0].get("Errors") or not isinstance(rows[0].get("AdImageHash"), str):
        raise RuntimeError("direct_image_add_ambiguous")
    return str(rows[0]["AdImageHash"])


def prepare_adimages_get(image_hash: str) -> dict[str, object]:
    return {"method": "get", "params": {"SelectionCriteria": {"AdImageHashes": [image_hash]},
                                        "FieldNames": ["AdImageHash", "Name", "Type"]}}


def verify_adimages_get(response: object, *, image_hash: str) -> dict[str, str]:
    rows = _result_rows(response, "AdImages")
    if len(rows) != 1 or rows[0].get("AdImageHash") != image_hash:
        raise PermissionError("direct_image_readback_mismatch")
    return {"image_hash": image_hash, "type": str(rows[0].get("Type") or "")}


class YandexDirectReadConnector:
    """AdsReadConnector for AdsReadService: campaigns and ad groups of one business-bound connection.

    ``account_id`` handed in by AdsReadService is the connection key ``{business_id}::{account_id}``; OAuth,
    disconnect and metrics stay with runtime.ads.connector_wiring / existing owners."""

    platform = AdsPlatform.YANDEX_DIRECT

    def __init__(self, *, transport_for: Callable[..., DirectSealedTransport]):
        self._transport_for = transport_for

    def _split(self, tenant_id: str, key: str) -> tuple[DirectSealedTransport, str]:
        business_id, sep, account_id = str(key).partition("::")
        if not sep or not business_id or not account_id:
            raise PermissionError("direct_connection_key_required")
        return self._transport_for(tenant_id=tenant_id, business_id=business_id), account_id

    async def connect(self, **_: Any) -> Any:
        raise NotImplementedError("use runtime.ads.connector_wiring.start_yandex_direct_oauth")

    exchange_code = disconnect = fetch_metrics = connect

    async def list_campaigns(self, *, tenant_id: str, account_id: str) -> list[Any]:
        from interfaces.ads.base import AdsObjectRef, Campaign

        transport, login = self._split(tenant_id, account_id)
        rows = await transport.inventory(account_id=login, service="campaigns", request={
            "method": "get", "params": {"SelectionCriteria": {}, "FieldNames": ["Id", "Name", "State", "Status"]}})
        if any(not isinstance(r.get("State"),str) for r in rows):
            raise ValueError("direct_campaign_state_invalid")
        return [Campaign(ref=AdsObjectRef(platform=self.platform, account_id=login, object_type="campaign", object_id=str(r.get("Id"))),
                         name=str(r.get("Name") or ""), status=f"{r.get('State')}/{r.get('Status')}", objective=None, raw=dict(r))
                for r in rows]

    async def list_ad_groups(self, *, tenant_id: str, account_id: str, campaign_id: int) -> list[dict[str, Any]]:
        transport, login = self._split(tenant_id, account_id)
        rows = await transport.inventory(account_id=login, service="adgroups", request={
            "method": "get", "params": {"SelectionCriteria": {"CampaignIds": [int(campaign_id)]},
                                        "FieldNames": ["Id", "Name", "CampaignId", "Status"]}})
        if any(type(r.get("CampaignId")) is not int or r["CampaignId"]!=campaign_id for r in rows):
            raise ValueError("direct_group_campaign_mismatch")
        return [{"ad_group_id": str(r.get("Id")), "name": str(r.get("Name") or ""), "campaign_id": str(r.get("CampaignId")),
                 "status": str(r.get("Status") or "")} for r in rows]
