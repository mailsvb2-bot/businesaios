from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from runtime.handlers import ActionHandlerRegistry
from runtime.handlers.conference_join import handle_run_conference_join_plan
from runtime.handlers.platform_effects import (
    handle_apply_offer_patch,
    handle_enqueue_evolution_job,
    handle_suggest_offer_patch,
)
from runtime.handlers_ops import (
    handle_admin_set_perm,
    handle_admin_set_role,
    handle_admin_user_card,
    handle_answer_callback,
    handle_apply_pricing_change,
    handle_bookings,
    handle_bot_provisioning,
    handle_business_admin,
    handle_business_ops_summary,
    handle_capture_payment,
    handle_create_payment_and_send_link,
    handle_deploy_policy,
    handle_event_series,
    handle_grant_access,
    handle_log_mood,
    handle_offer_ladder,
    handle_partners,
    handle_privacy_delete,
    handle_privacy_export,
    handle_reconcile_payment,
    handle_reconcile_payments,
    handle_reject_pricing_change,
    handle_request_pricing_change,
    handle_rollback_policy,
    handle_sales_pipeline,
    handle_select_tariff,
    handle_send_audio,
    handle_send_weather,
    handle_set_marketing_copy,
    handle_set_user_setting,
    managed_bot_token_source,
)

CANON_BOOT_WIRING_ONLY = True


def register_ops_handlers(*, handlers: ActionHandlerRegistry, event_store, settings_gateway=None, organization_idempotency_path=None, decision_copies=dict) -> None:
    handlers.register("answer_callback@v1", handle_answer_callback)
    handlers.register("send_audio@v1", handle_send_audio)
    handlers.register("send_weather@v1", handle_send_weather)
    handlers.register("set_user_setting@v1", handle_set_user_setting)
    handlers.register("log_mood@v1", handle_log_mood)
    handlers.register("admin_set_role@v1", lambda payload, effects, env: handle_admin_set_role(payload, effects, env, event_store=event_store))
    handlers.register("admin_set_perm@v1", handle_admin_set_perm)
    handlers.register("set_marketing_copy@v1", handle_set_marketing_copy)
    handlers.register(
        "admin_user_card@v1",
        lambda payload, effects, env: handle_admin_user_card(
            payload,
            effects,
            env,
            event_store=event_store,
        ),
    )
    handlers.register(
        "bot_provisioning@v1",
        lambda payload, effects, env: handle_bot_provisioning(
            payload,
            effects,
            env,
            event_store=event_store,
            vault=_tenant_vault(),
            token_source=managed_bot_token_source(effects),
        ),
    )
    handlers.register(
        "business_admin@v1",
        lambda payload, effects, env: handle_business_admin(payload, effects, env, event_store=event_store, settings_gateway=settings_gateway, organization_idempotency_path=organization_idempotency_path, vault=_tenant_vault()),
    )
    handlers.register(
        "event_series@v1",
        lambda payload, effects, env: handle_event_series(payload, effects, env, event_store=event_store),
    )
    handlers.register(
        "sales_pipeline@v1",
        lambda payload, effects, env: handle_sales_pipeline(
            payload, effects, env, event_store=event_store,
            # D1: canonical LeadRegistry work keeps its own idempotency journal next to the organization one.
            lead_idempotency_path=str(Path(organization_idempotency_path).with_name("lead-idempotency.jsonl")) if organization_idempotency_path else None,
        ),
    )
    handlers.register(
        "bookings@v1",
        lambda payload, effects, env: handle_bookings(payload, effects, env, event_store=event_store, organization_idempotency_path=organization_idempotency_path),
    )
    handlers.register(
        "partners@v1",
        lambda payload, effects, env: handle_partners(payload, effects, env, event_store=event_store),
    )
    handlers.register(
        "offer_ladder@v1",
        lambda payload, effects, env: handle_offer_ladder(payload, effects, env, event_store=event_store),
    )
    handlers.register(
        "privacy_delete@v1",
        lambda payload, effects, env: handle_privacy_delete(payload, effects, env, event_store=event_store, decision_copies=decision_copies()),
    )
    handlers.register(
        "business_ops_summary@v1",
        lambda payload, effects, env: handle_business_ops_summary(payload, effects, env, event_store=event_store),
    )
    handlers.register(
        "privacy_export@v1",
        lambda payload, effects, env: handle_privacy_export(payload, effects, env, event_store=event_store),
    )
    handlers.register("apply_pricing_change@v1", handle_apply_pricing_change)
    handlers.register("request_pricing_change@v1", handle_request_pricing_change)
    handlers.register("reject_pricing_change@v1", handle_reject_pricing_change)
    handlers.register("select_tariff@v1", handle_select_tariff)
    handlers.register("capture_payment@v1", handle_capture_payment)
    handlers.register("create_payment_and_send_link@v1", handle_create_payment_and_send_link)
    handlers.register("reconcile_payments@v1", handle_reconcile_payments)
    handlers.register("reconcile_payment@v1", handle_reconcile_payment)
    handlers.register("grant_access@v1", handle_grant_access)
    handlers.register("deploy_policy@v1", handle_deploy_policy)
    handlers.register("rollback_policy@v1", handle_rollback_policy)
    handlers.register("enqueue_evolution_job@v1", handle_enqueue_evolution_job)
    handlers.register("suggest_offer_patch@v1", handle_suggest_offer_patch)
    handlers.register("apply_offer_patch@v1", handle_apply_offer_patch)
    handlers.register("conference_join_run@v1", handle_run_conference_join_plan)


@lru_cache(maxsize=1)
def _tenant_vault():
    """Lazily built tenant SecretVault for vault: refs; None when unavailable (refs then fail closed)."""
    try:
        from security.secret_vault import build_default_secret_vault

        return build_default_secret_vault()
    except Exception:  # noqa: BLE001 - vault misconfig must not break the handler
        return None
