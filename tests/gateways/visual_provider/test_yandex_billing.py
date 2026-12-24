from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from gateways.visual_provider import yandex_billing as yb
from gateways.visual_provider import yandex_iam_token as iam


@pytest.fixture
def cloud(monkeypatch):
    iam.clear_yandex_billing_iam_cache()
    for name in ("YANDEX_BILLING_AUTHORIZED_KEY_JSON", "YANDEX_BILLING_AUTHORIZED_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("YANDEX_BILLING_IAM_TOKEN", "secret-token")
    monkeypatch.setenv("YANDEX_BILLING_ACCOUNT_ID", "acc/1")
    seen = []

    def set_answer(value):
        def urlopen(request, timeout, context):
            seen.append((request.full_url, request.get_header("Authorization")))
            if isinstance(value, Exception):
                raise value
            answer = io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
            answer.headers = {}
            return answer
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return set_answer, seen


def test_balance_is_read_without_exposing_the_token(cloud):
    cloud[0]({"active": True, "balance": "120.50", "currency": "RUB"})
    out = yb.billing_snapshot()
    assert out == {"configured": True, "available": True, "auth_mode": "static_iam_token", "active": True, "balance": "120.50", "currency": "RUB"}
    assert cloud[1] == [(yb._URL + "acc%2F1", "Bearer secret-token")]


@pytest.mark.parametrize(("answer", "code"), [
    (urllib.error.HTTPError("u", 403, "no", {}, None), "yandex_billing_http_403"),
    (urllib.error.URLError(TimeoutError()), "yandex_billing_URLError"),
    ({"active": True}, "yandex_billing_invalid_response"),
    ({"balance": "NaN"}, "yandex_billing_invalid_response"),
    (b"[]", "yandex_billing_invalid_response"),
    (b"x" * (256 * 1024 + 1), "yandex_billing_response_too_large"),
])
def test_unreadable_balance_is_never_reported_as_zero(cloud, answer, code):
    cloud[0](answer)
    out = yb.billing_snapshot()
    assert out["available"] is False and out["error_code"] == code and "balance" not in out


def test_not_configured_without_an_account(cloud, monkeypatch):
    monkeypatch.delenv("YANDEX_BILLING_ACCOUNT_ID")
    assert yb.billing_snapshot() == {"configured": False, "available": False} and cloud[1] == []
