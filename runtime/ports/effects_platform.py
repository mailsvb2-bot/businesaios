from __future__ import annotations

from typing import Any, Protocol


class EffectsPlatformPort(Protocol):
    def persist_routed_lead(self, *, decision_id: str, correlation_id: str, tenant_id: str, business_id: str, request_id: str, idempotency_key: str) -> Any: ...
    def discover_visual_brand(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, url: str, current: Any) -> Any: ...
    def discover_partners(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, terms: list[str], limit: int) -> Any: ...
    def read_platform_resources(self, *, tenant_id: str, user_id: str, decision_id: str, correlation_id: str) -> Any: ...
    def receive_media(self, *, tenant_id: str, business_id: str, user_id: str, decision_id: str, correlation_id: str, attachment: dict[str, Any] | None = None, visual_job_id: str = "", render_preview: Any = None, visual_kind: str = "image", target: str = "library") -> Any: ...
    def generate_visual_creative(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, kind: str, prompt: str, country_code: str = "", preferred_provider: str = "", aspect_ratio: str = "1:1", duration_seconds: int = 5, negative_prompt: str = "", reference_url: str = "", brand_context: str = "", wait_seconds: int = 0, visual_direction: dict[str, Any] | None = None, seed: int | None = None, variants: int = 1, overlay: dict[str, Any] | None = None, frozen_prompt: bool = False) -> Any: ...
    def ad_provider_action(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, action: str, params: dict[str, Any], idempotency_key: str = "") -> Any: ...
    def poll_visual_creative(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, job_id: str) -> Any: ...
    def ensure_customer_identity(self, *, decision_id: str, correlation_id: str, tenant_id: str, business_id: str, channel: str, external_subject: str, display_name: str | None = None, customer_id: str | None = None) -> Any: ...
    def read_conference_attendance(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, conference_ref: str, external_user_id: str, integration_id: str) -> Any: ...
    def email_smtp_probe(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, connection_id: str, host: str, port: int, security: str, username_ref: str, password_ref: str, sender_email: str) -> Any: ...
    def email_smtp_send(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, connection_id: str, host: str, port: int, security: str, username_ref: str, password_ref: str, sender_email: str, recipient: str, subject: str, text: str) -> Any: ...
    def run_conference_join_plan(self, *, decision_id: str, correlation_id: str, tenant_id: str, user_id: str, plan: list[dict[str, Any]], integration_id: str) -> Any: ...

    def enqueue_evolution_job(
        self,
        *,
        decision_id: str,
        correlation_id: str,
        tenant_id: str,
        user_id: str,
        job_kind: str,
        payload: dict[str, Any] | None = None,
        channel: str = "telegram",
        channel_policy: dict[str, Any] | None = None,
    ) -> Any: ...

    def suggest_offer_patch(
        self,
        *,
        decision_id: str,
        correlation_id: str,
        tenant_id: str,
        business_id: str,
        product: str,
        env: str,
        offer_id: str,
        action: str,
        notify_user_id: str | None = None,
        callback_query_id: str | None = None,
        channel: str = "telegram",
        channel_policy: dict[str, Any] | None = None,
    ) -> Any: ...

    def apply_offer_patch(
        self,
        *,
        decision_id: str,
        correlation_id: str,
        tenant_id: str,
        business_id: str,
        product: str,
        env: str,
        offer_id: str,
        patch: dict[str, Any],
        mode: str = "dry_run",
        notify_user_id: str | None = None,
        callback_query_id: str | None = None,
        channel: str = "telegram",
        channel_policy: dict[str, Any] | None = None,
    ) -> Any: ...


__all__ = ["EffectsPlatformPort"]
