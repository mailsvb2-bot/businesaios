"""Thread-local capability gate for EffectsPort.

Goal:
  Make "direct effects" calls fail by default and succeed only while the
  RuntimeExecutor is actively executing a validated DecisionEnvelope.

This is not meant to be a cryptographic boundary (Python can't provide that),
but it strongly reduces accidental bypasses.
"""

from __future__ import annotations

from dataclasses import dataclass

from runtime.firewall.process_guard import (
    clear_effect_capability,
    require_effect_capability,
    set_effect_capability,
)
from runtime.ports.effects import EffectsPort


@dataclass
class GuardedEffectsPort(EffectsPort):
    """EffectsPort proxy that requires an active capability token."""

    token: str
    impl: EffectsPort

    def _forward(self, name: str, **kwargs):
        require_effect_capability(self.token)
        return getattr(self.impl, name)(**kwargs)

    def send_message(self, **kwargs):  # type: ignore[override]
        return self._forward("send_message", **kwargs)

    def send_audio(self, **kwargs):  # type: ignore[override]
        return self._forward("send_audio", **kwargs)

    def send_photo(self, **kwargs):  # type: ignore[override]
        return self._forward("send_photo", **kwargs)

    def send_weather(self, **kwargs):  # type: ignore[override]
        return self._forward("send_weather", **kwargs)

    def set_user_setting(self, **kwargs):  # type: ignore[override]
        return self._forward("set_user_setting", **kwargs)

    def log_mood(self, **kwargs):  # type: ignore[override]
        return self._forward("log_mood", **kwargs)

    def select_tariff(self, **kwargs):  # type: ignore[override]
        return self._forward("select_tariff", **kwargs)

    def capture_payment(self, **kwargs):  # type: ignore[override]
        return self._forward("capture_payment", **kwargs)

    def deploy_policy(self, **kwargs):  # type: ignore[override]
        return self._forward("deploy_policy", **kwargs)

    def rollback_policy(self, **kwargs):  # type: ignore[override]
        return self._forward("rollback_policy", **kwargs)

    def reconcile_payments(self, **kwargs):  # type: ignore[override]
        return self._forward("reconcile_payments", **kwargs)

    def grant_access(self, **kwargs):  # type: ignore[override]
        return self._forward("grant_access", **kwargs)

    def poll_telegram_updates(self, **kwargs):  # type: ignore[override]
        return self._forward("poll_telegram_updates", **kwargs)

    def track_event(self, **kwargs):  # type: ignore[override]
        return self._forward("track_event", **kwargs)

    def answer_callback_query(self, **kwargs):  # type: ignore[override]
        return self._forward("answer_callback_query", **kwargs)

    def discover_visual_brand(self, **kwargs):
        return self._forward("discover_visual_brand", **kwargs)

    def discover_partners(self, **kwargs):
        return self._forward("discover_partners", **kwargs)

    def read_platform_resources(self, **kwargs):
        return self._forward("read_platform_resources", **kwargs)

    def receive_media(self, **kwargs):
        return self._forward("receive_media", **kwargs)

    def generate_visual_creative(self, **kwargs):  # type: ignore[override]
        return self._forward("generate_visual_creative", **kwargs)

    def ad_provider_action(self, **kwargs):  # type: ignore[override]
        return self._forward("ad_provider_action", **kwargs)

    def poll_visual_creative(self, **kwargs):  # type: ignore[override]
        return self._forward("poll_visual_creative", **kwargs)

    def persist_routed_lead(self, **kwargs):
        return self._forward("persist_routed_lead", **kwargs)

    def ensure_customer_identity(self, **kwargs):  # type: ignore[override]
        return self._forward("ensure_customer_identity", **kwargs)

    def read_conference_attendance(self, **kwargs):
        return self._forward("read_conference_attendance", **kwargs)

    def email_smtp_probe(self, **kwargs):
        return self._forward("email_smtp_probe", **kwargs)

    def email_smtp_send(self, **kwargs):
        return self._forward("email_smtp_send", **kwargs)

    def run_conference_join_plan(self, **kwargs):  # type: ignore[override]
        return self._forward("run_conference_join_plan", **kwargs)

    def enqueue_evolution_job(self, **kwargs):  # type: ignore[override]
        return self._forward("enqueue_evolution_job", **kwargs)

    def suggest_offer_patch(self, **kwargs):  # type: ignore[override]
        return self._forward("suggest_offer_patch", **kwargs)

    def apply_offer_patch(self, **kwargs):  # type: ignore[override]
        return self._forward("apply_offer_patch", **kwargs)


    def admin_set_perm(self, **kwargs):  # type: ignore[override]
        return self._forward("admin_set_perm", **kwargs)

    def admin_set_role(self, **kwargs):  # type: ignore[override]
        return self._forward("admin_set_role", **kwargs)

    def apply_pricing_change(self, **kwargs):  # type: ignore[override]
        return self._forward("apply_pricing_change", **kwargs)

    def marketing_image_generate(self, **kwargs):  # type: ignore[override]
        return self._forward("marketing_image_generate", **kwargs)

    def marketing_llm_complete(self, **kwargs):  # type: ignore[override]
        return self._forward("marketing_llm_complete", **kwargs)

    def reconcile_payment(self, **kwargs):  # type: ignore[override]
        return self._forward("reconcile_payment", **kwargs)

    def reject_pricing_change(self, **kwargs):  # type: ignore[override]
        return self._forward("reject_pricing_change", **kwargs)

    def request_pricing_change(self, **kwargs):  # type: ignore[override]
        return self._forward("request_pricing_change", **kwargs)

    def set_marketing_copy(self, **kwargs):  # type: ignore[override]
        return self._forward("set_marketing_copy", **kwargs)

    def telegram_managed_bot_token(self, **kwargs):  # type: ignore[override]
        return self._forward("telegram_managed_bot_token", **kwargs)

    def telegram_self_check(self, **kwargs):  # type: ignore[override]
        return self._forward("telegram_self_check", **kwargs)



__all__ = ["GuardedEffectsPort", "set_effect_capability", "clear_effect_capability"]
