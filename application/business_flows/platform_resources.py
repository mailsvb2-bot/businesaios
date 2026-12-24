"""Operator monitor of generation limits, generation services and the Yandex Cloud balance.

Port of ClientPlatform ``platform_resource_monitor``, ``platform_resource_limits``, ``visual_provider_health`` and
``yandex_billing_health``. Pure rules: a snapshot and the previous state give a new state and the texts to send.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

LEVELS = (70, 85, 95, 100)
LABELS = {"jobs": "Все задачи генерации", "image": "Изображения", "video": "Видео", "active": "Одновременные задачи"}
DEFAULT_BALANCE_THRESHOLDS = "5000,2000,1000,500,100,0"
STEP = "platform_resource_state"
_KINDS = (("image", "изображений"), ("video", "видео"))


def counters(usage: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Gateway reservations as ``name -> (used, limit)``; a malformed answer is an error, not an empty meter."""
    out = {}
    for name in LABELS:
        row = usage.get(name)
        if not isinstance(row, dict):
            raise ValueError(f"visual_usage_{name}_invalid")
        used, limit = row.get("used"), row.get("limit")
        if type(used) is not int or type(limit) is not int or used < 0 or limit < 1:
            raise ValueError(f"visual_usage_{name}_invalid")
        out[name] = (used, limit)
    return out


def percent(used: int, limit: int) -> int:
    return min(100, used * 100 // limit)


def level(used: int, limit: int) -> int:
    return max((x for x in LEVELS if percent(used, limit) >= x), default=0)


def _line(name: str, used: int, limit: int) -> str:
    return f"{LABELS[name]}: {used}/{limit} ({percent(used, limit)}%), осталось {max(0, limit - used)}"


def next_action(highest: int) -> str:
    if highest >= 100:
        return ("Лимит достигнут: новые генерации блокируются до сброса счётчика или увеличения лимита. Проверьте баланс Yandex Cloud. "
                "Если расход ожидаемый, увеличьте лимит VISUAL_GATEWAY_* на сервере генерации и перезапустите его.")
    if highest >= 95:
        return "Почти исчерпано. Проверьте баланс Yandex Cloud и источник расхода, затем при необходимости увеличьте лимит VISUAL_GATEWAY_*."
    if highest >= 85:
        return "Лимит скоро закончится. Оцените спрос на сегодня; если всплеск неожиданный, сначала выясните причину."
    if highest >= 70:
        return "Вмешательство пока не нужно. Если темп сохранится, подготовьте увеличение лимита."
    return "Запас достаточный. Ничего менять не нужно."


def _usage(part: dict[str, Any], prev: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    if error := part.get("error"):
        # The last known levels stay: recovery must not repeat old warnings.
        first = prev.get("error") != error
        return {**prev, "error": error}, [f"🟠 Счётчики генераций недоступны\nПричина: {error}\nПредупреждения о лимитах временно не работают."] if first else []
    now, before = counters(part), prev.get("levels") or {}
    levels = {name: level(*pair) for name, pair in now.items()}
    alerts = ["🟢 Счётчики генераций снова доступны."] if prev.get("error") else []
    crossed = [n for n, x in levels.items() if x > int(before.get(n) or 0)]
    if crossed:
        top = max(levels[n] for n in crossed)
        alerts.append("\n".join([f"{'🔴' if top >= 95 else '🟠'} Заканчиваются лимиты генераций", *(f"• {_line(n, *now[n])}" for n in crossed),
                                 *([f"• Сброс: {part['resets_at']}"] if part.get("resets_at") else []), next_action(top)]))
    return {"levels": levels}, alerts


def _strings(value: Any) -> list[str]:
    return [str(x) for x in value if str(x).strip()] if isinstance(value, list | tuple) else []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _lifecycle(row: dict[str, Any]) -> int:
    if row.get("status") == "deprecated":
        return 5
    days = row.get("days_remaining")
    return 0 if type(days) is not int else next((rank for limit, rank in ((1, 4), (7, 3), (14, 2), (30, 1)) if days <= limit), 0)


def _model(name: str, row: dict[str, Any], old: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    model, art, error = str(row.get("model") or ""), _strings(row.get("available_art_models")), str(row.get("catalog_error") or "")
    known = _dict(old)
    listed, present, rank = bool(row.get("catalog_available")), bool(row.get("configured_model_present")), _lifecycle(row)
    alerts = []
    if listed:
        if old is not None and not known.get("listed"):
            alerts.append(f"🟢 Каталог моделей {name} снова доступен.")
        fresh = [x for x in art if x not in (known.get("art") or [])]
        if fresh and known.get("art"):
            more = f"\n… и ещё {len(fresh) - 5}" if len(fresh) > 5 else ""
            alerts.append("🆕 Yandex AI Studio: появились новые модели изображений\n" + "\n".join(fresh[:5]) + more + "\nСами по себе они не включаются.")
        if model and not present and not (known.get("model") == model and known.get("present") is False):
            alerts.append(f"🔴 Текущей модели нет в каталоге Yandex AI Studio\n{name}: {model}\n"
                          + ("Доступные модели:\n" + "\n".join(art[:5]) if art else "Каталог не вернул доступных моделей."))
    elif error and known.get("error") != error:
        alerts.append(f"🟠 Каталог моделей Yandex AI Studio недоступен\nПричина: {error}\nСама генерация при этом может работать."
                      + ("\nПроверьте право сервисного аккаунта читать каталог моделей." if error.endswith("_http_403") else ""))
    if known.get("model") and model and known["model"] != model:
        alerts.append(f"🔄 Модель генерации изменена\n{name}: {known['model']} → {model}")
    if rank > int(known.get("rank") or 0):
        text = "🔴 Модель снята с поддержки" if rank == 5 else f"🟠 Модель скоро снимут с поддержки: осталось {row.get('days_remaining')} дн."
        alerts.append(text + f"\n{name}: {row.get('model_id') or model}" + "".join(
            f"\n{title}: {row[key]}" for title, key in (("Дата", "deprecated_at"), ("Замена", "replacement")) if row.get(key)))
    # While the catalogue is unreadable the last known list stays, so its return is not reported as "new models".
    return {"model": model, "rank": rank, "listed": listed, "present": present if listed else known.get("present"), "error": error,
            "art": art if listed else known.get("art") or []}, alerts


def _providers(part: dict[str, Any], prev: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    if error := part.get("error"):
        return {**prev, "error": error}, [] if prev.get("error") else [
            f"🔴 Сервер генерации недоступен\nПричина: {error}\nДо восстановления генерация изображений и видео не работает."]
    alerts = ["🟢 Сервер генерации снова доступен."] if prev.get("error") else []
    state: dict[str, Any] = {"video_mode": str(part.get("video_generation_mode") or "unavailable"), "models": {}, "runtime": {}}
    for kind, title in _KINDS:
        ready, old = _strings(part.get(f"configured_{kind}")), prev.get(kind)
        state[kind] = ready
        if not ready and old != []:
            alerts.append(f"🔴 Нет работающих сервисов для {title}: такая генерация недоступна.")
        elif ready and old == []:
            alerts.append(f"🟢 Сервисы для {title} снова доступны: {', '.join(ready)}.")
    mode, old_mode = state["video_mode"], prev.get("video_mode")
    if old_mode and mode != old_mode:  # the first look only remembers the mode
        if mode == "motion":
            alerts.append("🟠 Полноценная генерация видео недоступна: работает только анимированный кадр.")
        elif mode == "native":
            alerts.append("🟢 Полноценная генерация видео восстановлена.")
    for name, row in _dict(part.get("models")).items():
        if isinstance(row, dict):
            state["models"][name], found = _model(str(name), row, _dict(prev.get("models")).get(name))
            alerts += found
    runtime = _dict(part.get("runtime"))
    for kind, title in _KINDS:
        row, old = _dict(runtime.get(kind)), _dict(_dict(prev.get("runtime")).get(kind))
        if not row:
            continue
        used, error = str(row.get("provider") or ""), str(row.get("error_code") or "")
        state["runtime"][kind] = signature = {"provider": used, "error": error, "failover": bool(row.get("failover"))}
        if signature == old:
            continue
        if used == "none" and error:
            alerts.append(f"🔴 Генерация {title} завершилась без работающего сервиса\nОшибка: {error}")
        elif signature["failover"] and used not in {"", "none"}:
            alerts.append(f"🟠 Генерация {title} перешла на запасной сервис: {used}\nМодель: {row.get('model') or 'не указана'}")
        elif old.get("provider") and used not in {"", "none", old["provider"]}:
            alerts.append(f"🔄 Сервис генерации {title} изменился: {old['provider']} → {used}")
    state["paused"] = sorted(str(n) for n, s in _dict(runtime.get("circuits_open_seconds")).items() if type(s) is int and s > 0)
    paused = prev.get("paused") or []
    alerts += [f"🟠 Сервис {n} временно отключён после повторных ошибок." for n in state["paused"] if n not in paused]
    alerts += [f"🟢 Сервис {n} снова в работе." for n in paused if n not in state["paused"]]
    return state, alerts


def thresholds(raw: str) -> list[Decimal]:
    values = set()
    for item in str(raw or "").split(","):
        if not item.strip():
            continue
        try:
            value = Decimal(item.strip())
        except InvalidOperation:
            raise ValueError("balance_thresholds_invalid") from None
        if not value.is_finite():
            raise ValueError("balance_thresholds_invalid")
        values.add(value)
    return sorted(values)


def _billing(part: dict[str, Any], prev: dict[str, Any], limits: list[Decimal]) -> tuple[dict[str, Any], list[str]]:
    if not part.get("error") and not part.get("configured"):
        return {}, []
    error = str(part.get("error") or ("" if part.get("available") else part.get("error_code") or "unknown"))
    if error:
        return {**prev, "error": error}, [] if prev.get("error") == error else [
            f"🟠 Баланс Yandex Cloud сейчас не проверить\nПричина: {error}"]
    alerts = ["🟢 Баланс Yandex Cloud снова доступен."] if prev.get("error") else []
    balance, money = Decimal(str(part["balance"])), f"{part['balance']} {part.get('currency') or ''}".strip()
    active, auth = part.get("active") is True, str(part.get("auth_mode") or "")
    if auth == "static_iam_token" and prev.get("auth") != auth:
        alerts.append("🟠 Для баланса Yandex Cloud задан временный ключ: его придётся менять вручную. Лучше подключить авторизованный ключ сервисного аккаунта.")
    if not active and prev.get("active") is not False:
        alerts.append("🔴 Платёжный аккаунт Yandex Cloud неактивен. Платные генерации могут остановиться.")
    reached = next((x for x in limits if balance <= x), None)  # the lowest threshold already passed
    old = prev.get("threshold")
    if reached is not None and (old is None or reached < Decimal(old)):
        alerts.append(f"💰 Yandex Cloud: заканчиваются деньги\nБаланс: {money}\nПорог: {reached} {part.get('currency') or ''}".rstrip())
    return {"active": active, "auth": auth, "threshold": None if reached is None else str(reached)}, alerts


def evaluate(snapshot: dict[str, Any], previous: dict[str, Any] | None, *, balance_thresholds: str = DEFAULT_BALANCE_THRESHOLDS) -> tuple[dict[str, Any], list[str]]:
    """``snapshot`` has ``usage``, ``providers`` and ``billing``; a part that could not be read is ``{"error": code}``."""
    prev = _dict(previous)
    providers, alerts = _providers(snapshot["providers"], _dict(prev.get("providers")))
    usage, more = _usage(snapshot["usage"], _dict(prev.get("usage")))
    if providers.get("error"):
        more = []  # one outage, one message
    billing, money = _billing(snapshot["billing"], _dict(prev.get("billing")), thresholds(balance_thresholds))
    if providers.get("error") and snapshot["billing"].get("error"):
        money = []
    return {"providers": providers, "usage": usage, "billing": billing}, alerts + more + money


def status_text(snapshot: dict[str, Any]) -> str:
    usage, providers, billing = snapshot["usage"], snapshot["providers"], snapshot["billing"]
    lines, highest = ["🧯 Ресурсы платформы", "Общие для всех бизнесов.", ""], 0
    if usage.get("error"):
        lines.append(f"Счётчики генераций: ⚠️ недоступны ({usage['error']})")
    else:
        rows = counters(usage)
        highest = max(level(*x) for x in rows.values())
        lines += [_line(name, *x) for name, x in rows.items()]
        if usage.get("resets_at"):
            lines.append(f"Сброс: {usage['resets_at']}")
        lines.append("Это счётчик нашего сервера, а не счёт Яндекса.")
    lines.append("")
    if providers.get("error"):
        lines.append(f"Сервер генерации: ❌ недоступен ({providers['error']})")
    else:
        lines += [f"Сервисы {title}: {', '.join(_strings(providers.get(f'configured_{kind}'))) or 'нет'}" for kind, title in _KINDS]
        lines.append("Видео: " + {"native": "полноценная генерация", "motion": "только анимированный кадр"}.get(str(providers.get("video_generation_mode")), "недоступно"))
    if billing.get("available"):
        lines.append(f"Баланс Yandex Cloud: {billing['balance']} {billing.get('currency') or ''}".rstrip() + ("" if billing.get("active") else " · аккаунт неактивен"))
    elif billing.get("error") or billing.get("configured"):
        lines.append(f"Баланс Yandex Cloud: ⚠️ не проверить ({billing.get('error') or billing.get('error_code')})")
    else:
        lines.append("Баланс Yandex Cloud: проверка не настроена")
    if not usage.get("error"):
        lines += ["", next_action(highest)]
    return "\n".join(lines)


def last_state(facts: list[dict[str, Any]]) -> dict[str, Any]:
    return next((p for p in reversed(facts) if p.get("step") == STEP), {})


__all__ = ["DEFAULT_BALANCE_THRESHOLDS", "STEP", "counters", "evaluate", "last_state", "status_text", "thresholds"]
