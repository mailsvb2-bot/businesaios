"""Read-only balance of the operator's Yandex Cloud billing account. Keys and tokens never leave the gateway."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from typing import Any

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
    request = urllib.request.Request(_URL + urllib.parse.quote(account, safe=""), method="GET",
                                     headers={"Authorization": "Bearer " + auth.token, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # nosec B310 - fixed Yandex Billing endpoint
            raw = response.read(_LIMIT + 1)
    except urllib.error.HTTPError as exc:
        return {**base, "error_code": f"yandex_billing_http_{int(exc.code)}"}
    except OSError as exc:  # URLError and TimeoutError included
        return {**base, "error_code": f"yandex_billing_transport_{type(getattr(exc, 'reason', exc)).__name__}"}
    if len(raw) > _LIMIT:
        return {**base, "error_code": "yandex_billing_response_too_large"}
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
