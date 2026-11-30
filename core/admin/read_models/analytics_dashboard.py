from __future__ import annotations

from typing import Any

from application.analytics.dashboard_service import ApplicationAnalyticsDashboardService

CANON_ADMIN_ANALYTICS_DASHBOARD = True


def build_admin_analytics_dashboard(event_store: Any, *, tenant_id: str = 'default', window_days: int = 30) -> dict:
    return ApplicationAnalyticsDashboardService(event_store=event_store).build_dashboard_bundle(tenant_id=str(tenant_id), window_days=int(window_days))


_LLM_ERROR_TYPES = ('llm_failed', 'llm_budget_blocked', 'llm_skipped', 'llm_circuit_open')


def ai_budget_overview(event_store: Any, *, tenant_id: str, caps: Any = None, now_ms: int | None = None, recent: int = 5) -> dict:
    """P1-32: read-only AI spend vs caps over the single budget owner (core.llm.budget); never reserves or writes.

    Daily caps always exist; week/month caps are shown only if the budget owner exposes them
    (BudgetCaps.periods(), bai-prs 0004) and are configured, otherwise they are reported as absent.
    """
    import time

    from core.llm.budget import BudgetCaps, EventStoreDailyTokenBudget, _utc_day_bounds_ms
    from core.telemetry.trace_utils import day_key_utc

    caps = caps if caps is not None else BudgetCaps()
    tenant = str(tenant_id)
    budget = EventStoreDailyTokenBudget(event_store=event_store, caps=caps)
    periods = caps.periods() if callable(getattr(caps, 'periods', None)) else (('day', caps.tenant_tokens_per_day, caps.user_tokens_per_day),)
    out: dict[str, Any] = {'tenant_id': tenant, 'scope': 'tenant', 'unit': 'tokens', 'periods': [], 'available': True,
                           'period_caps_supported': callable(getattr(caps, 'periods', None))}
    reserved = 0
    try:
        # Main's budget owner keeps multi-period holds in llm:pending:v2 and day-only holds in llm:pending:v1:<day>.
        pending = dict((event_store.get_setting(tenant_id=tenant, key=f'llm:pending:v1:{day_key_utc()}') or {}).get('pending') or {})
        pending.update((event_store.get_setting(tenant_id=tenant, key='llm:pending:v2') or {}).get('pending') or {})
        reserved = sum(max(0, int(row.get('tokens') or 0)) for row in pending.values() if isinstance(row, dict))
    except Exception:  # noqa: BLE001 - an unreadable pending set is shown, never guessed
        out['available'] = False
    out['reserved_tokens'] = reserved
    for period, tenant_cap, user_cap in periods:
        try:
            spent = budget._sum(tenant_id=tenant, user_id='', period=period)[0]
        except Exception:  # noqa: BLE001 - corrupt/unavailable spend: show "unknown", fail closed in the owner
            spent, out['available'] = None, False
        remaining = None if spent is None else max(0, int(tenant_cap) - int(spent) - reserved)
        out['periods'].append({'period': period, 'tenant_cap': int(tenant_cap), 'user_cap': int(user_cap), 'spent_tokens': spent,
                               'remaining_tokens': remaining,
                               'used_pct': None if spent is None or not tenant_cap else round(100.0 * (spent + reserved) / tenant_cap, 1)})
    start, end = _utc_day_bounds_ms(now_ms if now_ms is not None else int(time.time() * 1000))
    errors = {name: 0 for name in _LLM_ERROR_TYPES}
    last: list[dict] = []
    users: dict[str, int] = {}
    calls = 0
    it = getattr(event_store, 'iter_events', None)
    if callable(it):
        try:
            for event in it(tenant_id=tenant, start_ms=start, end_ms=end, event_types=('llm_completed', *_LLM_ERROR_TYPES)):
                kind, payload = str(event.get('event_type') or ''), event.get('payload') or {}
                if kind == 'llm_completed':
                    calls += 1
                    tokens = payload.get('total_tokens')
                    if type(tokens) is int and tokens > 0:
                        users[str(event.get('user_id') or '')] = users.get(str(event.get('user_id') or ''), 0) + tokens
                    continue
                errors[kind] = errors.get(kind, 0) + 1
                last.append({'type': kind, 'at': event.get('ts_iso') or event.get('ts_ms'), 'provider': payload.get('provider'),
                             'reason': payload.get('reason') or payload.get('error_code') or ''})
        except Exception:  # noqa: BLE001
            out['available'] = False
    out.update(calls_today=calls, errors_today=errors, recent_errors=last[-int(recent):][::-1],
               top_users_today=[{'user_id': uid, 'tokens': tok} for uid, tok in sorted(users.items(), key=lambda kv: -kv[1])[:5]])
    return out
