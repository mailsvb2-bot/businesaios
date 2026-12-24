"""Yandex Direct budget, reports, video, moderation, suspension and managed campaigns over the sealed Direct transport.

Port of ClientPlatform ``yandex_direct_{budget,actions}`` and the managed-campaign half of ``yandex_direct``.
Not a decision owner: reached only from the executor's ad provider effect, after DecisionCore, owner consent, flags
and the spend ceiling. Every write acts on exact ids, is reconciled by a read and never resumes or broadens serving.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

MICROS_PER_MINOR = 10_000
CURRENCIES = frozenset({"BYN", "CHF", "EUR", "KZT", "RUB", "TRY", "UAH", "USD"})
MANAGED_STRATEGY_PREFIX = "bai-managed:weekly="  # same text as ad_spend_guard.managed_strategy
SUBMITTED = frozenset({"MODERATION", "PREACCEPTED", "ACCEPTED"})
MANAGED_BIDDING = {"Search": {"BiddingStrategyType": "HIGHEST_POSITION"}, "Network": {"BiddingStrategyType": "SERVING_OFF"}}
REPORT_HEADERS = {"returnMoneyInMicros": "true", "skipReportHeader": "true", "skipColumnHeader": "true", "skipReportSummary": "true"}


class DirectSpendError(RuntimeError):
    """Provider answer that must not be treated as success; the text is a stable reason code."""


def _positive(value: object, name: str) -> int:
    text = str(value) if type(value) in {int, str} else ""
    if not (text.isascii() and text.isdecimal()) or not 0 < int(text) < 2**63:
        raise DirectSpendError(f"{name}_invalid")
    return int(text)


def _amount(value: object, name: str) -> int:
    return 0 if type(value) in {int, str} and str(value) == "0" else _positive(value, name)


def _minor(micros: int, name: str) -> int:
    minor, rest = divmod(micros, MICROS_PER_MINOR)
    if rest:
        raise DirectSpendError(f"{name}_minor_unit_inexact")
    return minor


def _map(value: object, code: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise DirectSpendError(code)
    return value


def _token(value: object) -> str:
    return str(value or "UNKNOWN").strip().upper()


def parse_daily_spend(text: str, *, campaign_id: int, day: str) -> int:
    """Net spend in micros from a header-less TSV; an empty report is a real zero, a foreign row is an error."""
    total = 0
    for line in filter(str.strip, text.splitlines()):
        columns = [x.strip() for x in line.split("\t")]
        if len(columns) != 3 or columns[:2] != [day, str(campaign_id)]:
            raise DirectSpendError("daily_spend_report_invalid")
        total += _amount(columns[2], "daily_spend")
    return total


def parse_performance(text: str, *, by: str, ids: Iterable[int]) -> list[dict[str, Any]]:
    """Header-less TSV -> one row per requested id; a finished report omits idle ids, so these are real zeros."""
    rows: dict[int, dict[str, Any]] = {}
    wanted = set(ids)
    for line in filter(str.strip, text.splitlines()):
        columns = [x.strip() for x in line.split("\t")]
        if len(columns) != 6:
            raise DirectSpendError("performance_report_invalid")
        ad_id, campaign_id = (_amount(x, "report_id") for x in columns[:2])
        key = ad_id if by == "ad" else campaign_id
        if key not in wanted or key in rows:
            raise DirectSpendError("performance_report_identity_mismatch")
        shows, clicks, cost = (_amount(x, "report_metric") for x in columns[3:])
        if clicks > shows:
            raise DirectSpendError("performance_report_invalid")
        rows[key] = {"id": str(key), "campaign_id": str(campaign_id), "name": columns[2][:255], "impressions": shows, "clicks": clicks, "cost_micros": cost}
    return [rows.get(x) or {"id": str(x), "campaign_id": str(x) if by == "campaign" else "", "name": "", "impressions": 0, "clicks": 0,
                            "cost_micros": 0} for x in sorted(wanted)]


class DirectSpendControl:
    def __init__(self, *, transport: Any, account_id: str) -> None:
        self._transport, self.account_id = transport, account_id

    async def _call(self, service: str, method: str, params: dict[str, Any]) -> Mapping[str, Any]:
        response = await self._transport.call(account_id=self.account_id, service=service,
                                              request={"method": method, "params": params})
        error = response.get("error") if isinstance(response, Mapping) else "invalid"
        if error:
            code = error.get("error_code") if isinstance(error, Mapping) else error
            raise DirectSpendError(f"provider_{code}"[:60])
        return _map(response.get("result"), "provider_result_missing")

    async def _one(self, service: str, key: str, identifier: int, params: dict[str, Any]) -> Mapping[str, Any]:
        rows = (await self._call(service, "get", {"SelectionCriteria": {"Ids": [identifier]}, **params})).get(key)
        if not isinstance(rows, list) or len(rows) != 1 or _map(rows[0], "provider_identity_ambiguous").get("Id") != identifier:
            raise DirectSpendError("provider_identity_ambiguous")
        return rows[0]

    async def _write(self, service: str, method: str, result_key: str, params: dict[str, Any], expected: int | None = None,
                     *, text_id: bool = False) -> Any:
        rows = (await self._call(service, method, params)).get(result_key)
        row = rows[0] if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], Mapping) else {}
        if row.get("Errors") or not row.get("Id"):
            errors = row.get("Errors") or [{}]
            raise DirectSpendError(f"{service}_{method}_failed_{errors[0].get('Code', '')}".rstrip("_"))
        if expected is not None and row["Id"] != expected:
            raise DirectSpendError("provider_action_identity_mismatch")
        if text_id:  # video ids are opaque strings
            return str(row["Id"])[:120]
        return _positive(row["Id"], "provider_id")

    async def campaign(self, campaign_id: object) -> dict[str, Any]:
        """One normalized campaign; managed = search-only serving that this product created or may cap."""
        row = await self._one("campaigns", "Campaigns", _positive(campaign_id, "campaign_id"), {
            "FieldNames": ["Id", "Name", "Type", "State", "Status", "StatusPayment", "Currency", "Funds"],
            "TextCampaignFieldNames": ["BiddingStrategy"], "UnifiedCampaignFieldNames": ["BiddingStrategy"]})
        kind = _token(row.get("Type"))
        settings = {"TEXT_CAMPAIGN": "TextCampaign", "UNIFIED_CAMPAIGN": "UnifiedCampaign"}.get(kind)
        if settings is None:
            raise DirectSpendError("campaign_type_unsupported")
        bidding = _map(_map(row.get(settings), "campaign_settings_missing").get("BiddingStrategy"), "campaign_strategy_missing")
        search, network = (_map(bidding.get(side), "campaign_strategy_missing") for side in ("Search", "Network"))
        modes = tuple(_token(side.get("BiddingStrategyType")) for side in (search, network))
        managed = kind == "UNIFIED_CAMPAIGN" and modes == ("HIGHEST_POSITION", "SERVING_OFF")
        limit = (search.get("HighestPosition") or {}).get("WeeklySpendLimit") if managed else None
        limit = None if limit in (None, "") else _positive(limit, "weekly_spend_limit")
        currency = _token(row.get("Currency"))
        if currency not in CURRENCIES:
            raise DirectSpendError("campaign_currency_unsupported")
        return {"id": row["Id"], "name": str(row.get("Name") or ""), "type": kind, "managed": managed, "weekly_limit": limit,
                "currency": currency, "state": _token(row.get("State")), "status": _token(row.get("Status")),
                "payment": _token(row.get("StatusPayment")), "funds": row.get("Funds"), "strategies": modes,
                "strategy": f"{MANAGED_STRATEGY_PREFIX}{limit or 'none'}" if managed else "search={};network={}".format(*modes)}

    async def minimum_weekly_micros(self, currency: str) -> int:
        rows = (await self._call("dictionaries", "get", {"DictionaryNames": ["Currencies"]})).get("Currencies") or []
        found = [prop.get("Value") for row in rows if row.get("Currency") == currency
                 for prop in row.get("Properties") or [] if prop.get("Name") == "MinimumWeeklySpendLimit"]
        if len(found) != 1:
            raise DirectSpendError("minimum_weekly_spend_limit_missing")
        return _positive(found[0], "minimum_weekly_spend_limit")

    async def daily_spend_micros(self, campaign_id: int, day: str) -> int:
        text = await self._report("daily_spend_report", {
            "SelectionCriteria": {"DateFrom": day, "DateTo": day, "Filter": [
                {"Field": "CampaignId", "Operator": "IN", "Values": [str(campaign_id)]}]},
            "FieldNames": ["Date", "CampaignId", "Cost"], "ReportName": f"bai-{campaign_id}-{day}-net-spend",
            "ReportType": "CAMPAIGN_PERFORMANCE_REPORT"})
        return parse_daily_spend(text, campaign_id=campaign_id, day=day)

    async def _report(self, code: str, params: dict[str, Any]) -> str:
        response = await self._transport.call(account_id=self.account_id, service="reports", headers=REPORT_HEADERS, request={
            "params": {**params, "DateRangeType": "CUSTOM_DATE", "Format": "TSV", "IncludeVAT": "NO", "IncludeDiscount": "NO"}})
        status = response.get("status")
        if status in {201, 202}:
            raise DirectSpendError(f"{code}_pending")
        if status != 200 or not isinstance(response.get("text"), str):
            raise DirectSpendError(f"{code}_failed")
        return response["text"]

    async def performance(self, *, by: str, ids: Iterable[object], date_from: str, date_to: str) -> list[dict[str, Any]]:
        """Impressions, clicks and net cost of exactly the given ads or campaigns."""
        field, kind = {"ad": ("AdId", "AD"), "campaign": ("CampaignId", "CAMPAIGN")}[by]
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        wanted = sorted({_positive(x, f"{by}_id") for x in ids})
        if start > end or not wanted or len(wanted) > 500:
            raise ValueError("performance_report_terms_invalid")
        mark = hashlib.sha256(f"{by}|{start}|{end}|{wanted}".encode()).hexdigest()[:16]
        text = await self._report("performance_report", {
            "SelectionCriteria": {"DateFrom": start.isoformat(), "DateTo": end.isoformat(), "Filter": [
                {"Field": field, "Operator": "IN", "Values": [str(x) for x in wanted]}]},
            "FieldNames": [*(["AdId"] if by == "ad" else []), "CampaignId", "CampaignName", "Impressions", "Clicks", "Cost"],
            "ReportName": f"bai-{by}-{mark}", "ReportType": f"{kind}_PERFORMANCE_REPORT"})
        if by == "campaign":  # the campaign report has no ad column
            text = "\n".join(f"0\t{line}" for line in text.splitlines() if line.strip())
        return parse_performance(text, by=by, ids=wanted)

    async def upload_video(self, *, data: bytes, name: str) -> dict[str, Any]:
        """Send the owner's clip; Yandex converts it later, so the ad is not touched here."""
        video_id = await self._write("advideos", "add", "AddResults", {"AdVideos": [
            {"VideoData": base64.b64encode(data).decode("ascii"), "Name": name[:255]}]}, text_id=True)
        return {"video_id": video_id, "video_status": await self.video_status(video_id)}

    async def video_status(self, video_id: str) -> str:
        rows = (await self._call("advideos", "get", {"SelectionCriteria": {"Ids": [video_id]}, "FieldNames": ["Id", "Status"]})).get("AdVideos")
        if not isinstance(rows, list) or len(rows) != 1 or str(_map(rows[0], "ad_video_status_missing").get("Id")) != video_id:
            raise DirectSpendError("ad_video_status_missing")
        status = _token(rows[0].get("Status"))
        if status not in {"READY", "ERROR", "CONVERTING", "NEW"}:
            raise DirectSpendError("ad_video_status_invalid")
        return status

    async def _video_creative(self, ad_id: int) -> str:
        row = await self._one("ads", "Ads", ad_id, {"FieldNames": ["Id"], "TextAdFieldNames": ["VideoExtension"]})
        return str(((row.get("TextAd") or {}).get("VideoExtension") or {}).get("CreativeId") or "")

    async def attach_video(self, *, campaign_id: object, ad_id: object, video_id: str, creative_id: str = "") -> dict[str, Any]:
        """Attach a converted clip to one of our ads, confirmed by a second read; the image stays."""
        campaign, ad = _positive(campaign_id, "campaign_id"), _positive(ad_id, "ad_id")
        await self._ad(ad, campaign)
        status = await self.video_status(video_id)
        if status == "ERROR":
            raise DirectSpendError("ad_video_processing_failed")
        out = {"video_id": video_id, "video_status": status, "creative_id": creative_id}
        if status != "READY":
            return {**out, "attached": False}
        creative = creative_id or await self._write("creatives", "add", "AddResults",
                                                    {"Creatives": [{"VideoExtensionCreative": {"VideoId": video_id}}]}, text_id=True)
        if await self._video_creative(ad) != creative:
            await self._write("ads", "update", "UpdateResults", {"Ads": [
                {"Id": ad, "TextAd": {"VideoExtension": {"CreativeId": _positive(creative, "creative_id")}}}]}, ad)
            if await self._video_creative(ad) != creative:
                raise DirectSpendError("ad_video_not_reconciled")
        return {**out, "creative_id": creative, "attached": True}

    async def read_budget(self, *, campaign_id: object, report_date: str) -> dict[str, Any]:
        """Balance, today's net spend, strategy and the provider minimum; a shared account has no usable balance."""
        day = date.fromisoformat(str(report_date)).isoformat()
        camp = await self.campaign(campaign_id)
        funds = _map(camp["funds"], "campaign_funds_missing")
        if funds.get("Mode") != "CAMPAIGN_FUNDS":
            raise PermissionError("shared_account_balance_unavailable")
        balance = _amount(_map(funds.get("CampaignFunds"), "campaign_funds_missing").get("Balance"), "campaign_balance")
        accepted = camp["status"] == "ACCEPTED" and camp["payment"] == "ALLOWED"
        draft = camp["state"] == "OFF" and camp["status"] in {"DRAFT", "MODERATION"} and camp["payment"] in {"ALLOWED", "DISALLOWED"}
        ready = (accepted and camp["state"] in {"OFF", "ON"} or draft) if camp["managed"] else (
            camp["type"] == "TEXT_CAMPAIGN" and accepted and camp["state"] == "ON" and "UNKNOWN" not in camp["strategies"])
        return {"external_account_id": self.account_id, "external_campaign_id": str(camp["id"]), "currency": camp["currency"],
                "strategy": camp["strategy"], "report_date": day, "available_budget_minor": _minor(balance, "campaign_balance"),
                "spent_today_minor": _minor(await self.daily_spend_micros(camp["id"], day), "daily_spend"),
                "minimum_weekly_micros": await self.minimum_weekly_micros(camp["currency"]),
                "launch_eligible": bool(ready and balance > 0)}

    async def configure_budget(self, *, campaign_id: object, hard_cap_minor: int, daily_cap_minor: int) -> dict[str, Any]:
        """Put the consented cap on a managed draft; a text campaign keeps its own strategy and is capped by the guard."""
        camp = await self.campaign(campaign_id)
        weekly = min(_positive(hard_cap_minor, "hard_cap"), _positive(daily_cap_minor, "daily_cap") * 7) * MICROS_PER_MINOR
        out = {"campaign_id": str(camp["id"]), "campaign_type": camp["type"], "weekly_spend_limit_micros": weekly, "reconciled": True}
        if camp["type"] == "TEXT_CAMPAIGN":
            return {**out, "weekly_spend_limit_micros": None}
        if not camp["managed"]:
            raise PermissionError("managed_campaign_strategy_unsafe")
        if camp["weekly_limit"] == weekly:
            return out
        if (camp["state"], camp["status"]) != ("OFF", "DRAFT"):
            raise PermissionError("managed_campaign_not_draft_off")
        bidding = {**MANAGED_BIDDING, "Search": {**MANAGED_BIDDING["Search"], "HighestPosition": {"WeeklySpendLimit": weekly}}}
        await self._write("campaigns", "update", "UpdateResults",
                          {"Campaigns": [{"Id": camp["id"], "UnifiedCampaign": {"BiddingStrategy": bidding}}]}, camp["id"])
        after = await self.campaign(camp["id"])
        if not after["managed"] or after["weekly_limit"] != weekly or (after["state"], after["status"]) != ("OFF", "DRAFT"):
            raise DirectSpendError("managed_campaign_budget_not_reconciled")
        return {**out, "reconciled": False}

    async def _ad(self, ad_id: int, campaign_id: int) -> tuple[str, str]:
        row = await self._one("ads", "Ads", ad_id, {"FieldNames": ["Id", "CampaignId", "State", "Status"]})
        if row.get("CampaignId") != campaign_id:
            raise PermissionError("ad_campaign_identity_mismatch")
        return _token(row.get("State")), _token(row.get("Status"))

    async def act_on_ads(self, method: str, *, campaign_id: object, ad_ids: Iterable[object]) -> dict[str, Any]:
        """``moderate`` or ``suspend`` exactly the given ads of this campaign, each verified by a second read."""
        campaign, ids = _positive(campaign_id, "campaign_id"), sorted({_positive(x, "ad_id") for x in ad_ids})
        if not ids:
            raise PermissionError("published_ads_missing")
        before = {ad_id: await self._ad(ad_id, campaign) for ad_id in ids}  # every identity is proven before any write
        done = (lambda state, status: status in SUBMITTED) if method == "moderate" else (
            lambda state, status: state in {"SUSPENDED", "ARCHIVED"} or status == "DRAFT")
        if method == "moderate" and any(not done(*x) and x[1] != "DRAFT" for x in before.values()):
            raise PermissionError("ad_not_launchable")
        changed = []
        for ad_id in (x for x in ids if not done(*before[x])):
            await self._write("ads", method, f"{method.capitalize()}Results", {"SelectionCriteria": {"Ids": [ad_id]}}, ad_id)
            if not done(*await self._ad(ad_id, campaign)):
                raise DirectSpendError(f"ad_{method}_not_reconciled")
            changed.append(str(ad_id))
        return {"campaign_id": str(campaign), "ad_ids": [str(x) for x in ids], "changed_ad_ids": changed}

    async def ensure_managed_campaign(self, *, name: str, region_ids: list[int], start_date: str) -> dict[str, Any]:
        """Find by exact name or create one campaign and its group; it is OFF, a draft, and spends nothing."""
        regions = sorted({_positive(x, "region") for x in region_ids})
        if not regions or not name.strip() or len(name) > 255:
            raise ValueError("managed_campaign_terms_invalid")
        rows = (await self._call("campaigns", "get", {"SelectionCriteria": {
            "Types": ["UNIFIED_CAMPAIGN"], "States": ["ON", "OFF", "SUSPENDED"]}, "FieldNames": ["Id", "Name"]})).get("Campaigns") or []
        found = [row["Id"] for row in rows if row.get("Name") == name]
        if len(found) > 1:
            raise PermissionError("managed_campaign_marker_ambiguous")
        campaign_id = found[0] if found else await self._write("campaigns", "add", "AddResults", {"Campaigns": [
            {"Name": name, "StartDate": date.fromisoformat(start_date).isoformat(), "UnifiedCampaign": {"BiddingStrategy": MANAGED_BIDDING}}]})
        camp = await self.campaign(campaign_id)
        if not camp["managed"] or camp["name"] != name or (camp["state"], camp["status"]) != ("OFF", "DRAFT"):
            raise PermissionError("managed_campaign_not_draft_off")
        rows = (await self._call("adgroups", "get", {"SelectionCriteria": {"CampaignIds": [campaign_id]},
                                                     "FieldNames": ["Id", "Name"]})).get("AdGroups") or []
        groups = [row["Id"] for row in rows if row.get("Name") == name]
        if len(groups) > 1:
            raise PermissionError("managed_ad_group_marker_ambiguous")
        group_id = groups[0] if groups else await self._write("adgroups", "add", "AddResults", {"AdGroups": [
            {"Name": name, "CampaignId": campaign_id, "RegionIds": regions, "UnifiedAdGroup": {"OfferRetargeting": "NO"}}]})
        return {"account_id": self.account_id, "campaign_id": str(campaign_id), "ad_group_id": str(group_id), "name": name,
                "created": not found}


__all__ = ["DirectSpendControl", "DirectSpendError", "parse_daily_spend", "parse_performance"]
