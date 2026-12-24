"""Read-only balance of the operator's Yandex Cloud billing account. Keys and tokens never leave the gateway."""
from __future__ import annotations

import json
import os
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

from .providers import ProviderTransportError, _request
from .yandex_iam_token import get_yandex_billing_iam_token

_URL = "https://billing.api.cloud.yandex.net/billing/v1/billingAccounts/"
_LIMIT = 256 * 1024


def billing_snapshot() -> dict[str, Any]:
    account = str(os.getenv("YANDEX_BILLING_ACCOUNT_ID", "") or "").strip()
    auth = get_yandex_billing_iam_token() if account else None
    if auth is None or not auth.configured:
        return {"configured": False, "available": False}
    base = {"configured": True, "available": False, "auth_mode": auth.auth_mode}
    if not auth.available or not auth.token:
        return {**base, "error_code": auth.error_code or "yandex_billing_auth_unavailable"}
    try:
        _status, _headers, raw = _request("GET", _URL + quote(account, safe=""), timeout=10, max_bytes=_LIMIT,
                                          headers={"Authorization": "Bearer " + auth.token, "Accept": "application/json"})
    except ProviderTransportError as exc:
        return {**base, "error_code": f"yandex_billing_{exc}"}
    try:
        payload = json.loads(raw.decode("utf-8"))
        # A missing balance is an unreadable answer, never "zero money left".
        balance = Decimal(str(payload["balance"]))
        if not balance.is_finite():
            raise ValueError("balance")
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return {**base, "error_code": "yandex_billing_invalid_response"}
    return {**base, "available": True, "active": payload.get("active") is True, "balance": str(balance),
            "currency": str(payload.get("currency") or "")[:8]}


__all__ = ["billing_snapshot"]
