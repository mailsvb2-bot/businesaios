"""Operator monitor: limits, generation services and balance; one message per change, only to the operator chats."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from application.business_flows import platform_resources as pr
from runtime._internal.effects_domains import marketing

GOOD = {
    "usage": {**{k: {"used": 1, "limit": 100} for k in pr.LABELS}, "resets_at": "2027-01-16T00:00:00Z"},
    "providers": {"configured_image": ["yandexart"], "configured_video": ["yandexart_motion"], "video_generation_mode": "motion",
                  "models": {"yandexart": {"model": "art-3", "catalog_available": True, "configured_model_present": True, "available_art_models": ["art-3"]}},
                  "runtime": {"image": {}, "video": {}, "circuits_open_seconds": {}}},
    "billing": {"configured": True, "available": True, "active": True, "balance": "9000.5", "currency": "RUB", "auth_mode": "authorized_key"},
}
DOWN = {k: {"error": "visual_gateway_http_502"} for k in GOOD}


def change(path, value):
    out = copy.deepcopy(GOOD)
    *parents, last = path.split(".")
    node = out
    for key in parents:
        node = node[key]
    node[last] = value
    return out


def after_good(snapshot):
    return pr.evaluate(snapshot, pr.evaluate(GOOD, None)[0])


def test_healthy_platform_is_silent():
    state, alerts = pr.evaluate(GOOD, None)
    assert alerts == [] and pr.evaluate(GOOD, state) == (state, [])


@pytest.mark.parametrize(("path", "value", "text"), [
    ("usage.image.used", 86, "Изображения: 86/100 (86%), осталось 14"),
    ("usage.jobs.used", 100, "Лимит достигнут"),
    ("providers.configured_image", [], "Нет работающих сервисов для изображений"),
    ("providers.video_generation_mode", "native", "генерация видео восстановлена"),
    ("providers.runtime.image", {"provider": "gigachat", "model": "g", "failover": True}, "перешла на запасной сервис: gigachat"),
    ("providers.runtime.video", {"provider": "none", "error_code": "timeout"}, "без работающего сервиса"),
    ("providers.runtime.circuits_open_seconds", {"yandexart": 40}, "временно отключён"),
    ("providers.models.yandexart.configured_model_present", False, "нет в каталоге"),
    ("providers.models.yandexart.available_art_models", ["art-3", "art-4"], "новые модели изображений\nart-4"),
    ("providers.models.yandexart.model", "art-4", "art-3 → art-4"),
    ("providers.models.yandexart.days_remaining", 6, "осталось 6 дн."),
    ("providers.models.yandexart.status", "deprecated", "снята с поддержки"),
    ("billing.balance", "1500", "Баланс: 1500 RUB\nПорог: 2000 RUB"),
    ("billing.active", False, "аккаунт Yandex Cloud неактивен"),
    ("billing.auth_mode", "static_iam_token", "временный ключ"),
])
def test_each_change_is_reported_once(path, value, text):
    snapshot = change(path, value)
    state, alerts = after_good(snapshot)
    assert len(alerts) == 1 and text in alerts[0]
    assert pr.evaluate(snapshot, state)[1] == []


def test_outage_is_one_message_and_recovery_does_not_repeat_old_warnings():
    low = change("billing.balance", "1500")
    low["usage"]["image"]["used"] = 90
    known, first = pr.evaluate(low, None)
    assert len(first) == 2
    down, alerts = pr.evaluate(DOWN, known)
    assert len(alerts) == 1 and "Сервер генерации недоступен" in alerts[0] and pr.evaluate(DOWN, down)[1] == []
    back, alerts = pr.evaluate(low, down)
    assert back == known and len(alerts) == 3 and all(a.startswith("🟢") for a in alerts)


def test_balance_warns_again_only_after_a_top_up_or_a_lower_threshold():
    state = None
    seen = []
    for balance in ("4000", "3000", "1900", "9000", "4000", "-1"):
        state, alerts = pr.evaluate(change("billing.balance", balance), state)
        seen.append(len(alerts))
    assert seen == [1, 0, 1, 0, 1, 1]
    with pytest.raises(ValueError, match="balance_thresholds_invalid"):
        pr.thresholds("5000,много")


def test_malformed_counter_is_an_error_not_an_empty_meter():
    with pytest.raises(ValueError, match="visual_usage_image_invalid"):
        pr.counters({**GOOD["usage"], "image": {"used": 1, "limit": 0}})


def test_effect_reads_three_parts_and_names_the_one_that_failed(monkeypatch):
    class Fx(marketing.MarketingEffectsMixin):
        event_log, http_transport = SimpleNamespace(tenant_id="t1"), None

    def answer(_method, path, *_a, **_k):
        if path.endswith("billing"):
            raise RuntimeError("visual_gateway_http_404")
        if path.endswith("usage"):
            raise ValueError("https://host/?token=secret")
        return {"configured_image": []}

    monkeypatch.setattr(marketing, "assert_called_from_executor", lambda: None)
    monkeypatch.setattr(marketing, "assert_event_log_tenant", lambda *_a, tenant_id, **_k: tenant_id)
    monkeypatch.setattr(marketing, "visual_gateway_json", answer)
    assert Fx().read_platform_resources(tenant_id="t1", user_id="1", decision_id="d", correlation_id="c") == {
        "usage": {"error": "visual_gateway_ValueError"}, "providers": {"configured_image": []}, "billing": {"error": "visual_gateway_http_404"}}
