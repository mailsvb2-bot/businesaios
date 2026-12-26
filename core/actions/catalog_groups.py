from __future__ import annotations

from core.actions.names import (
    ACTION_ADS_APPLY_EXECUTE_V1,
    ACTION_AI_CEO_PLAN_V1,
    ACTION_CREATE_EXPERIMENT_V1,
    ACTION_DISCARD_EXPERIMENT_DRAFT_V1,
)
from core.ai.schema_registry import DecisionSchema

from .catalog_entry import CatalogEntry

FieldType = type | tuple[type, ...]


def _entry(
    action: str,
    version: int,
    *,
    required: set[str],
    optional: set[str],
    field_types: dict[str, FieldType],
) -> CatalogEntry:
    return CatalogEntry(
        action=action,
        version=version,
        schema=DecisionSchema(
            required=set(required),
            optional=set(optional),
            field_types=dict(field_types),
        ),
    )


def base_catalog() -> dict[str, CatalogEntry]:
    return {
        "noop@v1": _entry("noop@v1", 1, required=set(), optional=set(), field_types={}),
        "poll_telegram_updates@v1": _entry(
            "poll_telegram_updates@v1",
            1,
            required=set(),
            optional={"offset", "timeout_s", "limit"},
            field_types={"offset": int, "timeout_s": int, "limit": int},
        ),
        "send_message@v1": _entry(
            "send_message@v1",
            1,
            required={"tenant_id", "user_id", "text"},
            optional={"chat_id", "subject", "reply_markup", "callback_query_id", "track_event_type", "track_payload", "kind", "priority", "critical", "best_effort", "channel", "channel_policy"},
            field_types={"tenant_id": str, "user_id": str, "text": str, "chat_id": int, "subject": str, "reply_markup": dict, "callback_query_id": str, "track_event_type": str, "track_payload": dict, "kind": str, "priority": str, "critical": bool, "best_effort": bool, "channel": str, "channel_policy": dict},
        ),
        "track_event@v1": _entry("track_event@v1", 1, required={"user_id", "event_type"}, optional={"payload", "source"}, field_types={"user_id": str, "event_type": str, "payload": dict, "source": str}),
        "answer_callback@v1": _entry("answer_callback@v1", 1, required={"callback_query_id"}, optional={"text", "show_alert"}, field_types={"callback_query_id": str, "text": str, "show_alert": bool}),
        "emit_event@v1": _entry("emit_event@v1", 1, required={"user_id", "event_type"}, optional={"payload", "source"}, field_types={"user_id": str, "event_type": str, "payload": dict, "source": str}),
        "enqueue_evolution_job@v1": _entry("enqueue_evolution_job@v1", 1, required={"tenant_id", "user_id", "job_kind"}, optional={"payload", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "job_kind": str, "payload": dict, "channel": str, "channel_policy": dict}),
        "execute_plan@v1": _entry("execute_plan@v1", 1, required={"user_id", "steps"}, optional={"callback_query_id"}, field_types={"user_id": str, "steps": list, "callback_query_id": str}),
    }


def behavior_graph_catalog() -> dict[str, CatalogEntry]:
    return {
        "behavior_graph_build@v1": _entry("behavior_graph_build@v1", 1, required=set(), optional={"tenant_id", "user_id", "scope", "start_ms", "end_ms", "max_events", "enable_sequence_edges"}, field_types={"tenant_id": str, "user_id": str, "scope": str, "start_ms": int, "end_ms": int, "max_events": int, "enable_sequence_edges": bool}),
        "behavior_graph_neighbors@v1": _entry("behavior_graph_neighbors@v1", 1, required={"node_id"}, optional={"tenant_id", "user_id", "scope", "direction", "limit", "edge_type"}, field_types={"tenant_id": str, "user_id": str, "scope": str, "node_id": str, "direction": str, "limit": int, "edge_type": str}),
        "behavior_graph_path@v1": _entry("behavior_graph_path@v1", 1, required={"src", "dst"}, optional={"tenant_id", "user_id", "scope", "max_hops"}, field_types={"tenant_id": str, "user_id": str, "scope": str, "src": str, "dst": str, "max_hops": int}),
        "behavior_graph_node@v1": _entry("behavior_graph_node@v1", 1, required={"node_id"}, optional={"tenant_id", "user_id", "scope"}, field_types={"tenant_id": str, "user_id": str, "scope": str, "node_id": str}),
        "behavior_graph_reset@v1": _entry("behavior_graph_reset@v1", 1, required=set(), optional={"tenant_id", "user_id", "scope"}, field_types={"tenant_id": str, "user_id": str, "scope": str}),
    }


def ads_catalog() -> dict[str, CatalogEntry]:
    return {
        ACTION_ADS_APPLY_EXECUTE_V1: _entry(
            ACTION_ADS_APPLY_EXECUTE_V1,
            1,
            required={"tenant_id", "user_id", "idempotency_key"},
            optional={"plan", "commands", "steps", "gate_settings", "dry_run", "rollback_on_fail", "reason", "callback_query_id", "channel", "channel_policy"},
            field_types={"tenant_id": str, "user_id": str, "idempotency_key": str, "plan": (dict, list), "commands": list, "steps": list, "gate_settings": dict, "dry_run": bool, "rollback_on_fail": bool, "reason": str, "callback_query_id": str, "channel": str, "channel_policy": dict},
        ),
        "ads_rl_suggest@v1": _entry("ads_rl_suggest@v1", 1, required={"tenant_id", "user_id"}, optional={"current_daily_budget_minor", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "current_daily_budget_minor": int, "channel": str, "channel_policy": dict}),
        "ads_rl_train_tick@v1": _entry(
            "ads_rl_train_tick@v1",
            1,
            required={"tenant_id", "user_id"},
            optional={"decision_ids", "lookback_days", "min_matured", "min_transitions", "channel", "channel_policy"},
            field_types={"tenant_id": str, "user_id": str, "decision_ids": list, "lookback_days": int, "min_matured": int, "min_transitions": int, "channel": str, "channel_policy": dict},
        ),
        "ads_autopilot_tick@v1": _entry(
            "ads_autopilot_tick@v1",
            1,
            required={"tenant_id", "user_id"},
            optional={"objective", "offer", "audience", "channels", "constraints", "max_daily_budget_minor", "max_total_budget_minor", "currency", "allowed_platforms", "callback_query_id", "channel", "channel_policy"},
            field_types={"tenant_id": str, "user_id": str, "objective": (str, dict), "offer": dict, "audience": dict, "channels": list, "constraints": dict, "max_daily_budget_minor": int, "max_total_budget_minor": int, "currency": str, "allowed_platforms": list, "callback_query_id": str, "channel": str, "channel_policy": dict},
        ),
        "visual_creative_generate@v1": _entry(
            "visual_creative_generate@v1",
            1,
            required={"tenant_id", "user_id", "kind", "prompt"},
            optional={"country_code", "preferred_provider", "aspect_ratio", "duration_seconds", "negative_prompt", "reference_url", "brand_context", "wait_seconds", "visual_direction", "seed", "variants", "overlay"},
            field_types={"tenant_id": str, "user_id": str, "kind": str, "prompt": str, "country_code": str, "preferred_provider": str, "aspect_ratio": str, "duration_seconds": int, "negative_prompt": str, "reference_url": str, "brand_context": str, "wait_seconds": int, "visual_direction": dict, "seed": int, "variants": int, "overlay": dict},
        ),
        "conference_join_run@v1": _entry(
            "conference_join_run@v1",
            1,
            required={"tenant_id", "user_id", "plan", "integration_id"},
            optional=set(),
            field_types={"tenant_id": str, "user_id": str, "plan": list, "integration_id": str},
        ),
        "visual_creative_poll@v1": _entry(
            "visual_creative_poll@v1",
            1,
            required={"tenant_id", "user_id", "job_id"},
            optional=set(),
            field_types={"tenant_id": str, "user_id": str, "job_id": str},
        ),
    }


def payments_catalog() -> dict[str, CatalogEntry]:
    payment_optional = {"business_id", "provider", "metadata", "expected_amount", "pricing_version"}
    payment_delivery_optional = payment_optional | {"channel", "channel_policy"}
    payment_types: dict[str, FieldType] = {"tenant_id": str, "business_id": str, "product_id": str, "order_id": str, "user_id": str, "amount": int, "currency": str, "provider": str, "metadata": dict, "expected_amount": int, "pricing_version": str}
    payment_delivery_types: dict[str, FieldType] = {
        **payment_types,
        "channel": str,
        "channel_policy": dict,
    }
    payment_required = {"tenant_id", "product_id", "order_id", "user_id", "amount", "currency"}
    return {
        "capture_payment@v1": _entry("capture_payment@v1", 1, required=payment_required, optional=payment_optional, field_types=payment_types),
        "create_payment_and_send_link@v1": _entry("create_payment_and_send_link@v1", 1, required=payment_required, optional=payment_delivery_optional, field_types=payment_delivery_types),
        "reconcile_payments@v1": _entry("reconcile_payments@v1", 1, required=set(), optional={"business_id", "window_min"}, field_types={"business_id": str, "window_min": int}),
        "reconcile_payment@v1": _entry("reconcile_payment@v1", 1, required={"external_id"}, optional={"business_id", "notification_id", "event", "user_id"}, field_types={"external_id": str, "business_id": str, "notification_id": str, "event": str, "user_id": str}),
        "grant_access@v1": _entry("grant_access@v1", 1, required={"tenant_id", "product_id", "user_id"}, optional={"grant_key", "full_access", "notify_text", "notify_reply_markup", "track_event_type", "track_payload", "channel", "channel_policy"}, field_types={"tenant_id": str, "product_id": str, "user_id": str, "grant_key": str, "full_access": bool, "notify_text": str, "notify_reply_markup": dict, "track_event_type": str, "track_payload": dict, "channel": str, "channel_policy": dict}),
        "select_tariff@v1": _entry("select_tariff@v1", 1, required={"tenant_id", "product_id", "user_id", "tariff", "days", "period", "amount"}, optional={"plan_id", "title", "expected_price", "notify_text", "notify_reply_markup", "segment", "traffic_source", "utm_source", "channel", "channel_policy"}, field_types={"tenant_id": str, "product_id": str, "user_id": str, "tariff": str, "days": int, "period": str, "amount": int, "plan_id": int, "title": str, "expected_price": int, "notify_text": str, "notify_reply_markup": dict, "segment": str, "traffic_source": str, "utm_source": str, "channel": str, "channel_policy": dict}),
    }


def growth_catalog() -> dict[str, CatalogEntry]:
    return {
        "send_marketing_offer@v1": _entry("send_marketing_offer@v1", 1, required={"tenant_id", "user_id", "offer"}, optional={"locale", "channel", "subject", "features", "last_user_text", "fallback_text", "reply_markup", "callback_query_id", "track_event_type", "track_payload", "priority", "critical", "best_effort", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "locale": str, "channel": str, "subject": str, "offer": dict, "features": dict, "last_user_text": str, "fallback_text": str, "reply_markup": dict, "callback_query_id": str, "track_event_type": str, "track_payload": dict, "priority": str, "critical": bool, "best_effort": bool, "channel_policy": dict}),
        "one_click_value@v1": _entry("one_click_value@v1", 1, required={"tenant_id", "user_id", "locale", "channel", "offer"}, optional={"features", "last_user_text", "reply_markup", "callback_query_id", "track_event_type", "track_payload", "fallback_text", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "locale": str, "channel": str, "offer": dict, "features": dict, "last_user_text": str, "reply_markup": dict, "callback_query_id": str, "track_event_type": str, "track_payload": dict, "fallback_text": str, "channel_policy": dict}),
        "send_audio@v1": _entry("send_audio@v1", 1, required={"tenant_id", "user_id", "path"}, optional={"kind", "caption", "callback_query_id", "channel", "business_id"}, field_types={"tenant_id": str, "user_id": str, "path": str, "kind": str, "caption": str, "callback_query_id": str, "channel": str, "business_id": str}),
        "send_weather@v1": _entry("send_weather@v1", 1, required={"tenant_id", "user_id", "city"}, optional={"channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "city": str, "channel": str, "channel_policy": dict}),
        ACTION_AI_CEO_PLAN_V1: _entry(ACTION_AI_CEO_PLAN_V1, 1, required={"tenant_id", "user_id"}, optional={"objective", "horizon", "channel", "channel_policy", "text", "reply_markup", "callback_query_id", "track_event_type", "track_payload"}, field_types={"tenant_id": str, "user_id": str, "objective": str, "horizon": str, "channel": str, "channel_policy": dict, "text": str, "reply_markup": dict, "callback_query_id": str, "track_event_type": str, "track_payload": dict}),
        "pricing_select@v1": _entry("pricing_select@v1", 1, required={"tenant_id", "product_id", "user_id"}, optional={"candidates", "evidence", "channel", "channel_policy"}, field_types={"tenant_id": str, "product_id": str, "user_id": str, "candidates": list, "evidence": dict, "channel": str, "channel_policy": dict}),
        "reward_observe@v1": _entry("reward_observe@v1", 1, required={"tenant_id", "user_id"}, optional={"metrics", "lookback_days", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "metrics": dict, "lookback_days": int, "channel": str, "channel_policy": dict}),
        "growth_propose@v1": _entry("growth_propose@v1", 1, required={"tenant_id", "user_id"}, optional={"objective", "signals", "goal", "n", "model", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "objective": str, "signals": dict, "goal": dict, "n": int, "model": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        ACTION_CREATE_EXPERIMENT_V1: _entry(
            ACTION_CREATE_EXPERIMENT_V1,
            1,
            required={"tenant_id", "business_id", "name", "hypothesis"},
            optional={"draft_only", "experiment_id", "subject_key", "audience_key", "owner", "variants", "metrics", "primary_metric", "minimum_sample_size", "duration_days", "overlap_keys", "metadata"},
            field_types={"tenant_id": str, "business_id": str, "name": str, "hypothesis": str, "draft_only": bool, "experiment_id": str, "subject_key": str, "audience_key": str, "owner": str, "variants": list, "metrics": list, "primary_metric": str, "minimum_sample_size": int, "duration_days": int, "overlap_keys": list, "metadata": dict},
        ),
        ACTION_DISCARD_EXPERIMENT_DRAFT_V1: _entry(ACTION_DISCARD_EXPERIMENT_DRAFT_V1, 1, required={"tenant_id", "business_id", "experiment_id", "expected_plan_fingerprint", "confirmed_discard"}, optional=set(), field_types={"tenant_id": str, "business_id": str, "experiment_id": str, "expected_plan_fingerprint": str, "confirmed_discard": bool}),
        "profit_sprint_onboarding_start@v1": _entry("profit_sprint_onboarding_start@v1", 1, required={"tenant_id", "user_id"}, optional={"product_id", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "product_id": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "profit_sprint_onboarding_text@v1": _entry("profit_sprint_onboarding_text@v1", 1, required={"tenant_id", "user_id"}, optional={"product_id", "text", "value", "answer", "step", "field", "question", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "product_id": str, "text": str, "value": str, "answer": str, "step": str, "field": str, "question": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "profit_sprint_onboarding_lead_source@v1": _entry("profit_sprint_onboarding_lead_source@v1", 1, required={"tenant_id", "user_id"}, optional={"product_id", "lead_source", "value", "source", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "product_id": str, "lead_source": str, "value": str, "source": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "growth_strategy_generate@v1": _entry("growth_strategy_generate@v1", 1, required={"tenant_id", "user_id"}, optional={"business_id", "goal", "n", "model", "callback_query_id", "channel", "channel_policy", "command_source", "correlation_id", "request_id", "subject"}, field_types={"tenant_id": str, "business_id": str, "user_id": str, "goal": dict, "n": int, "model": str, "callback_query_id": str, "channel": str, "channel_policy": dict, "command_source": str, "correlation_id": str, "request_id": str, "subject": str}),
        "growth_strategy_backlog@v1": _entry("growth_strategy_backlog@v1", 1, required={"tenant_id", "user_id"}, optional={"business_id", "limit", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "business_id": str, "user_id": str, "limit": int, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "growth_strategy_accept@v1": _entry("growth_strategy_accept@v1", 1, required={"tenant_id", "user_id", "hypothesis_id"}, optional={"business_id", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "business_id": str, "user_id": str, "hypothesis_id": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "growth_strategy_reject@v1": _entry("growth_strategy_reject@v1", 1, required={"tenant_id", "user_id", "hypothesis_id"}, optional={"business_id", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "business_id": str, "user_id": str, "hypothesis_id": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
    }


def user_state_catalog() -> dict[str, CatalogEntry]:
    return {
        "set_user_setting@v1": _entry("set_user_setting@v1", 1, required={"tenant_id", "user_id", "key"}, optional={"value", "notify_text", "notify_reply_markup", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "key": str, "value": object, "notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "log_mood@v1": _entry("log_mood@v1", 1, required={"tenant_id", "user_id", "score"}, optional={"note", "notify_text", "notify_reply_markup", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "score": int, "note": str, "notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "channel": str, "channel_policy": dict}),
    }


def governance_catalog() -> dict[str, CatalogEntry]:
    return {
        "deploy_policy@v1": _entry("deploy_policy@v1", 1, required={"tenant_id", "candidate_policy_id", "rollout_pct"}, optional=set(), field_types={"tenant_id": str, "candidate_policy_id": str, "rollout_pct": int}),
        "rollback_policy@v1": _entry("rollback_policy@v1", 1, required={"tenant_id", "reason"}, optional=set(), field_types={"tenant_id": str, "reason": str}),
        "admin_user_card@v1": _entry("admin_user_card@v1", 1, required={"tenant_id", "admin_id", "target_user_id"}, optional={"product_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "product_id": str, "admin_id": str, "target_user_id": str, "channel": str, "channel_policy": dict}),
        "bot_provisioning@v1": _entry("bot_provisioning@v1", 1, required={"tenant_id", "user_id"}, optional={"op", "arg", "business_id", "update_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "op": str, "arg": str, "business_id": str, "update_id": int, "channel": str, "channel_policy": dict}),
        "sales_pipeline@v1": _entry("sales_pipeline@v1", 1, required={"tenant_id", "user_id"}, optional={"op", "arg", "reply", "channel", "channel_policy", "callback_query_id", "input_session", "business_id", "chat_id", "provider_account_id"}, field_types={"tenant_id": str, "user_id": str, "op": str, "arg": str, "reply": str, "channel": str, "channel_policy": dict, "callback_query_id": str, "input_session": bool, "business_id": str, "chat_id": str, "provider_account_id": str}),
        "event_series@v1": _entry("event_series@v1", 1, required={"tenant_id", "user_id"}, optional={"op", "arg", "business_id", "channel", "channel_policy", "callback_query_id", "provider_account_id", "verified_interaction_at_ms"}, field_types={"tenant_id": str, "user_id": str, "op": str, "arg": str, "business_id": str, "channel": str, "channel_policy": dict, "callback_query_id": str, "provider_account_id": str, "verified_interaction_at_ms": int}),
        "business_admin@v1": _entry("business_admin@v1", 1, required={"tenant_id", "user_id"}, optional={"business_id", "op", "arg", "channel", "channel_policy", "connector_id", "raw_body", "headers", "callback_query_id"}, field_types={"tenant_id": str, "user_id": str, "business_id": str, "op": str, "arg": str, "channel": str, "channel_policy": dict, "connector_id": str, "raw_body": str, "headers": dict, "callback_query_id": str}),
        "bookings@v1": _entry("bookings@v1", 1, required={"tenant_id", "user_id"}, optional={"source_chat_id", "op", "arg", "business_id", "channel", "channel_policy", "callback_query_id", "provider_account_id"}, field_types={"source_chat_id": str, "tenant_id": str, "user_id": str, "op": str, "arg": str, "business_id": str, "channel": str, "channel_policy": dict, "callback_query_id": str, "provider_account_id": str}),
        "partners@v1": _entry("partners@v1", 1, required={"tenant_id", "user_id"}, optional={"business_id", "op", "arg", "channel", "channel_policy", "callback_query_id", "source_chat_id", "source_message_key"}, field_types={"business_id": str, "tenant_id": str, "user_id": str, "op": str, "arg": str, "channel": str, "channel_policy": dict, "callback_query_id": str, "source_chat_id": str, "source_message_key": str}),
        "offer_ladder@v1": _entry("offer_ladder@v1", 1, required={"tenant_id", "user_id"}, optional={"business_id", "op", "arg", "channel", "channel_policy"}, field_types={"business_id": str, "tenant_id": str, "user_id": str, "op": str, "arg": str, "channel": str, "channel_policy": dict}),
        "privacy_delete@v1": _entry("privacy_delete@v1", 1, required={"tenant_id", "user_id"}, optional={"op", "arg", "channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "op": str, "arg": str, "channel": str, "channel_policy": dict}),
        "business_ops_summary@v1": _entry("business_ops_summary@v1", 1, required={"tenant_id", "user_id"}, optional={"op", "arg", "channel", "channel_policy", "callback_query_id"}, field_types={"tenant_id": str, "user_id": str, "op": str, "arg": str, "channel": str, "channel_policy": dict, "callback_query_id": str}),
        "privacy_export@v1": _entry("privacy_export@v1", 1, required={"tenant_id", "user_id"}, optional={"channel", "channel_policy"}, field_types={"tenant_id": str, "user_id": str, "channel": str, "channel_policy": dict}),
        "admin_set_role@v1": _entry("admin_set_role@v1", 1, required={"tenant_id", "admin_id", "target_user_id", "role", "enabled"}, optional={"business_id", "notify_text", "notify_reply_markup", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "admin_id": str, "target_user_id": str, "role": str, "enabled": bool, "business_id": str, "notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "admin_set_perm@v1": _entry("admin_set_perm@v1", 1, required={"tenant_id", "admin_id", "target_user_id", "perm", "enabled"}, optional={"notify_text", "notify_reply_markup", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "admin_id": str, "target_user_id": str, "perm": str, "enabled": bool, "notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "set_marketing_copy@v1": _entry("set_marketing_copy@v1", 1, required={"tenant_id", "admin_id", "step_key", "variant_a", "variant_b"}, optional={"notify_text", "notify_reply_markup", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "admin_id": str, "step_key": str, "variant_a": str, "variant_b": str, "notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "apply_pricing_change@v1": _entry("apply_pricing_change@v1", 1, required={"tenant_id", "business_id", "product_id", "admin_id", "new_price", "pricing_version", "request_id"}, optional={"notify_text", "notify_reply_markup", "callback_query_id", "environment", "offer_id", "plan_id", "reason"}, field_types={"notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "tenant_id": str, "business_id": str, "product_id": str, "admin_id": str, "environment": str, "offer_id": str, "plan_id": int, "new_price": int, "pricing_version": str, "request_id": str, "reason": str}),
        "request_pricing_change@v1": _entry("request_pricing_change@v1", 1, required={"tenant_id", "business_id", "product_id", "admin_id", "new_price", "request_id"}, optional={"notify_text", "notify_reply_markup", "callback_query_id", "environment", "offer_id", "plan_id", "suggested_pricing_version", "reason"}, field_types={"notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "tenant_id": str, "business_id": str, "product_id": str, "admin_id": str, "environment": str, "offer_id": str, "plan_id": int, "new_price": int, "request_id": str, "suggested_pricing_version": str, "reason": str}),
        "reject_pricing_change@v1": _entry("reject_pricing_change@v1", 1, required={"tenant_id", "business_id", "admin_id", "request_id"}, optional={"notify_text", "notify_reply_markup", "callback_query_id", "product_id", "reason"}, field_types={"notify_text": str, "notify_reply_markup": dict, "callback_query_id": str, "tenant_id": str, "business_id": str, "product_id": str, "admin_id": str, "request_id": str, "reason": str}),
        "suggest_offer_patch@v1": _entry("suggest_offer_patch@v1", 1, required={"tenant_id", "business_id", "product", "env", "offer_id", "action"}, optional={"notify_user_id", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "business_id": str, "product": str, "env": str, "offer_id": str, "action": str, "notify_user_id": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
        "apply_offer_patch@v1": _entry("apply_offer_patch@v1", 1, required={"tenant_id", "business_id", "product", "env", "offer_id"}, optional={"patch", "mode", "notify_user_id", "callback_query_id", "channel", "channel_policy"}, field_types={"tenant_id": str, "business_id": str, "product": str, "env": str, "offer_id": str, "patch": dict, "mode": str, "notify_user_id": str, "callback_query_id": str, "channel": str, "channel_policy": dict}),
    }


def build_catalog_groups() -> tuple[dict[str, CatalogEntry], ...]:
    return (
        base_catalog(),
        behavior_graph_catalog(),
        ads_catalog(),
        payments_catalog(),
        growth_catalog(),
        user_state_catalog(),
        governance_catalog(),
    )


CANON_ACTION_CATALOG_GROUPS = True


def telegram_actions() -> dict[str, CatalogEntry]:
    return dict(base_catalog())


def payments_actions() -> dict[str, CatalogEntry]:
    return dict(payments_catalog())


def growth_actions() -> dict[str, CatalogEntry]:
    return dict(growth_catalog())


def ads_actions() -> dict[str, CatalogEntry]:
    return dict(ads_catalog())


def admin_actions() -> dict[str, CatalogEntry]:
    return dict(governance_catalog())


__all__ = [
    "base_catalog",
    "behavior_graph_catalog",
    "ads_catalog",
    "payments_catalog",
    "growth_catalog",
    "user_state_catalog",
    "governance_catalog",
    "build_catalog_groups",
    "telegram_actions",
    "payments_actions",
    "growth_actions",
    "ads_actions",
    "admin_actions",
    "CANON_ACTION_CATALOG_GROUPS",
]
