from __future__ import annotations

import logging
import time
from contextlib import suppress
from typing import Any

from core.telemetry.behavior_read_model import behavior_snapshot
from interfaces.telegram.read_models.components.pricing import load_pricing_suggestions
from interfaces.telegram.read_models.components.profile import load_user_profile
from runtime.platform.config.feature_flags import FeatureFlags


def load_user_bundle(*, event_store: Any, tenant_id: str, user_id: str, event_warning: Any,
                     product_id: str | None = None, include_dashboard: bool = True, menu_only: bool = False) -> dict[str, Any]:
    started = time.monotonic()
    stage_ms = {}
    def mark(name: str) -> None:
        now = time.monotonic()
        stage_ms[name] = int((now - started) * 1000) - sum(stage_ms.values())

    try:
        from core.entitlements.read_model import compute_entitlements
        entitlements = compute_entitlements(event_store=event_store, tenant_id=str(tenant_id), user_id=str(user_id),
                                            product_id=product_id)
    except Exception:
        entitlements = {"full_access": False, "reason": "read_error"}

    mark("entitlements")
    try:
        from core.payments.read_model import latest_payment_status
        payments = latest_payment_status(event_store=event_store, tenant_id=str(tenant_id), user_id=str(user_id),
                                         product_id=product_id)
    except Exception:
        payments = {"status": "unknown", "reason": "read_error"}

    mark("payments")
    realtime_state = {}
    if not menu_only and FeatureFlags.CONTINUOUS_STATE:
        try:
            if hasattr(event_store, "get_user_state"):
                realtime_state = event_store.get_user_state(tenant_id=tenant_id, user_id=str(user_id))
        except Exception:
            realtime_state = {}

    if menu_only:
        from core.users.read_model import user_settings
        try:
            settings = user_settings(event_store, tenant_id=str(tenant_id), user_id=str(user_id))
        except Exception:
            settings = {}
        pricing_suggestions, city, tariff, moods = {}, "", None, []
    else:
        pricing_suggestions = load_pricing_suggestions(event_store, tenant_id=str(tenant_id), product_id=product_id)
        settings, city, tariff, moods = load_user_profile(event_store, tenant_id=str(tenant_id), user_id=str(user_id))

    mark("profile")
    try:
        from core.admin.roles_read_model import perms_for_user, roles_for_user
        roles = sorted(list(roles_for_user(event_store, tenant_id=str(tenant_id), user_id=str(user_id))))
        perms = sorted(list(perms_for_user(event_store, tenant_id=str(tenant_id), user_id=str(user_id))))
    except Exception:
        roles, perms = [], []

    mark("rbac")
    try:
        from core.admin.marketing_read_model import marketing_variants
        marketing_variants_payload = {} if menu_only else marketing_variants(event_store, tenant_id=str(tenant_id))
    except Exception:
        marketing_variants_payload = {}

    marketing_bandit = {
        "tariffs_viewed": {
            "a": {"alpha": 1.0, "beta": 1.0},
            "b": {"alpha": 1.0, "beta": 1.0},
        }
    }
    if not menu_only and FeatureFlags.MARKETING_BANDIT:
        try:
            from core.admin.marketing_bandit_read_model import marketing_bandit_stats
            marketing_bandit = marketing_bandit_stats(event_store, tenant_id=str(tenant_id), step_key="tariffs_viewed", window_days=30)
        except Exception as exc:
            event_warning(reason="marketing_bandit_stats_failed", error=exc.__class__.__name__)

    mark("marketing")
    behavior, autopilot_dashboard = {}, {}
    if include_dashboard:
        with suppress(Exception):
            behavior = behavior_snapshot(event_store, tenant_id=tenant_id, user_id=str(user_id))
        try:
            from core.autopilot.read_model import recent_autopilot_actions, today_business_metrics
            autopilot_dashboard = {
                "today": today_business_metrics(event_store, tenant_id=str(tenant_id)),
                "actions_7d": recent_autopilot_actions(event_store, tenant_id=str(tenant_id), days=7),
            }
        except Exception:
            pass
        try:
            from core.growth.today_ledger import build_today_kpi
            kpi = build_today_kpi(event_store, tenant_id=str(tenant_id))
            autopilot_dashboard["growth"] = {"leads": int(kpi.leads), "spend_minor": int(kpi.spend_minor),
                                             "revenue_minor": int(kpi.revenue_minor), "profit_minor": int(kpi.profit_minor)}
        except Exception as exc:
            event_warning(reason="ai_director_growth_kpi_unavailable", error=type(exc).__name__)

    mark("dashboard")
    if sum(stage_ms.values()) >= 500:
        logging.getLogger(__name__).warning("telegram hydration stages menu_only=%s stage_ms=%s", menu_only, stage_ms)
    return {
        "entitlements": entitlements,
        "payments": payments,
        "realtime_state": realtime_state,
        "pricing_suggestions": pricing_suggestions,
        "settings": settings,
        "city": city,
        "selected_tariff": tariff,
        "mood_last": moods,
        "roles": roles,
        "perms": perms,
        "marketing_variants": marketing_variants_payload,
        "marketing_bandit": marketing_bandit,
        "behavior": behavior,
        "autopilot_dashboard": autopilot_dashboard,
    }


_HYDRATED_USER_KEYS = (
    "settings", "city", "selected_tariff", "mood_last", "roles", "perms", "pricing_suggestions",
    "realtime_state", "autopilot_dashboard", "marketing_variants", "marketing_bandit",
)


def hydrate_world_state_user(state: Any, *, event_store: Any) -> Any:
    """Authoritative tenant/product-scoped user projection for platform bot.

    Never promote an aggregate payment or entitlement to product access.
    """
    from dataclasses import replace

    tenant_id = str(getattr(state, "tenant_id", "") or "")
    user_id = str(getattr(state, "user_id", "") or "")
    product = getattr(state, "product", None)
    product_id = str((product if isinstance(product, dict) else {}).get("product_id") or "").strip()
    if not tenant_id or not user_id or event_store is None:
        return state
    session = getattr(state, "session", None) or {}
    menu_only = isinstance(session, dict) and (
        (session.get("command") in {"/start", "/menu"} and not str(session.get("args") or "").strip())
        or session.get("callback_data") in {"menu:main", "menu_main", "settings:menu", "cp:section:connect"}
        or str(session.get("callback_data") or "").startswith(("cpm:", "cpe:", "cp:settings:", "sales:")))
    try:
        bundle = load_user_bundle(
            event_store=event_store, tenant_id=tenant_id, user_id=user_id,
            event_warning=lambda reason, error: None, product_id=product_id or None,
            include_dashboard=not menu_only, menu_only=menu_only,
        )
    except Exception:
        return state
    user = {**dict(getattr(state, "user", None) or {}),
            **{key: bundle[key] for key in _HYDRATED_USER_KEYS}}
    user.pop("admin_metrics", None)
    try:
        from interfaces.telegram.read_models.admin_access import is_superadmin, load_admin_metrics

        if not menu_only and (is_superadmin(user_id) or "admin" in {str(role) for role in bundle["roles"]}):
            admin_started = time.monotonic()
            user["admin_metrics"] = load_admin_metrics(event_store=event_store, tenant_id=tenant_id)
            logging.getLogger(__name__).warning("telegram admin metrics hydration_ms=%d", int((time.monotonic() - admin_started) * 1000))
    except Exception:
        user.pop("admin_metrics", None)
    payments = bundle["payments"] if product_id else {"status": "none", "reason": "unscoped"}
    entitlements = bundle["entitlements"] if product_id else {"full_access": False, "reason": "unscoped"}
    economy = {**dict(getattr(state, "economy", None) or {}),
               "payments": payments, "entitlements": entitlements}
    return replace(state, user=user, economy=economy)
