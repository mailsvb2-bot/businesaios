from __future__ import annotations

from collections.abc import Mapping

from application.business_autonomy.provider_catalog import (
    MESSAGING_CHANNEL_PROVIDER_KEYS,
    MESSAGING_GUARDED_WRITE_PROVIDER_KEYS,
)
from contracts.owner_decision_provenance import normalize_owner_decision_provenance
from interfaces.messaging.channel_common import (
    make_channel_adapter,
    make_channel_runner,
)
from interfaces.web.api_gateway import Adapter as APIGatewayAdapter
from interfaces.web.chat_widget.adapter import Adapter as WebChatAdapter
from runtime.business_autonomy.provider_payload_normalizers import ProviderPayloadNormalizers
from runtime.messaging import CHANNEL_SPECS
from runtime.messaging.delivery_result import DeliveryResult
from runtime.messaging.dispatcher import MultiChannelDispatcher

_SPECIAL_ADAPTER_FACTORIES = {
    "web_chat": WebChatAdapter,
    "api": APIGatewayAdapter,
}
_PROVIDER_TRANSPORT_KINDS = frozenset({"provider_webhook", "smtp"})
_NATIVE_QUEUE_PROVIDERS = {channel: key for channel, key in MESSAGING_CHANNEL_PROVIDER_KEYS.items()
                           if key in MESSAGING_GUARDED_WRITE_PROVIDER_KEYS}


def _build_provider_adapter(channel: str):
    spec = CHANNEL_SPECS[channel]
    runner_type = make_channel_runner(
        provider=spec.key,
        env_prefix=spec.provider_env_prefix,
        default_mode=spec.mode_default,
    )
    adapter_type = make_channel_adapter(runner_factory=runner_type)
    return adapter_type()

class _ProviderAwareChannelAdapter:
    def __init__(self, *, channel: str, fallback, native: _NativeProviderQueueAdapter) -> None:
        self.channel = str(channel)
        self.fallback = fallback
        self.native = native

    def send(self, msg) -> DeliveryResult:
        native_context = (msg.track_payload or {}).get("_provider_native") if isinstance(msg.track_payload, dict) else None
        if isinstance(native_context, Mapping) and str(native_context.get("provider_key") or "").strip() == self.native.provider_key:
            return self.native.send(msg)
        return self.fallback.send(msg)


class _NativeProviderQueueAdapter:
    def __init__(self, channel: str, service_factory=None) -> None:
        self.channel, self.provider_key = str(channel), _NATIVE_QUEUE_PROVIDERS[str(channel)]
        self._service_factory, self._cached_service = service_factory, None
    def _service(self):
        if self._cached_service is None:
            if self._service_factory is None:
                from runtime.business_autonomy.bootstrap import build_business_autonomy_guarded_service
                self._service_factory = build_business_autonomy_guarded_service
            service = self._service_factory()
            self._cached_service = getattr(service, "_provider_admin_service", service)
        return self._cached_service
    def send(self, msg) -> DeliveryResult:
        native_context = (msg.track_payload or {}).get("_provider_native") if isinstance(msg.track_payload, dict) else None
        if native_context is None and self.provider_key != "email_connector":
            return DeliveryResult(False, self.channel, "blocked", "", {"provider": self.provider_key, "reason": "native_context_required"})
        context = dict(native_context or {})
        if str(context.get("provider_key") or self.provider_key).strip() != self.provider_key:
            return DeliveryResult(False, self.channel, "blocked", "", {"provider": self.provider_key, "reason": "native_provider_context_mismatch"})
        business_id = str(context.get("business_id") or getattr(msg, "business_id", "") or "").strip()
        if not business_id:
            return DeliveryResult(False, self.channel, "blocked", "", {"provider": self.provider_key, "reason": "native_business_id_required"})
        if self.provider_key in {"slack_messaging", "discord_messaging"} and not str(context.get("channel_id") or "").strip():
            return DeliveryResult(False, self.channel, "blocked", "", {"provider": self.provider_key, "reason": "native_channel_id_required"})
        if (recipient_key := {"telegram_bot": "chat_id", "whatsapp_cloud": "to", "instagram_messaging": "recipient_id", "messenger_messaging": "recipient_id", "line_messaging": "to", "viber_messaging": "receiver"}.get(self.provider_key)) and not str(context.get(recipient_key) or "").strip():
            return DeliveryResult(False, self.channel, "blocked", "", {"provider": self.provider_key, "reason": "native_recipient_id_required"})
        service = self._service()
        message_payload = dict(getattr(msg, "payload", {}) or {})
        payload = ProviderPayloadNormalizers().normalize_outbound(provider=service.provider_registry.get(self.provider_key), operation="message_send", payload={"user_id": msg.user_id, "text": msg.text, "reply_markup": msg.reply_markup, **({"subject": message_payload.get("subject")} if self.provider_key == "email_connector" and message_payload.get("subject") else {}), **({"attachments": [dict(item) for item in msg.attachments]} if msg.attachments else {}), **{key: context[key] for key in ("peer_id", "chat_id", "random_id", "channel_id", "recipient_id", "to", "receiver") if key in context}})
        if self.provider_key == "whatsapp_cloud" and isinstance(context.get("whatsapp_policy_attestation"), Mapping):
            payload["whatsapp_policy_attestation"] = dict(context["whatsapp_policy_attestation"])
        if context.get("provider_account_id"):
            payload["provider_account_id"] = str(context["provider_account_id"])
        provenance = normalize_owner_decision_provenance(msg.track_payload)
        if provenance:
            payload["_decision_provenance"] = provenance
        payload["_approval"] = {"decision_id": str(msg.decision_id), "execution_id": str(msg.decision_id), **({"approval_id": str(context["approval_id"])} if context.get("approval_id") else {})}
        dedup_context = (msg.track_payload or {}).get("_alert_dedup") if isinstance(msg.track_payload, dict) else None
        completion_context = {key: str(dedup_context.get(key) or "").strip() for key in ("dedup_key", "reservation_id")} if isinstance(dedup_context, Mapping) else {}
        followup = (msg.track_payload or {}).get("_sales_followup")
        if self.channel in {"telegram", "vk", "max"} and isinstance(followup, Mapping):
            completion_context = {"sales_followup": {**followup, "delivery_key": msg.delivery_key, "recipient": msg.user_id}}
        for key in ("event_campaign", "booking_reminder", "booking_notice", "program_lesson", "program_customer_reply", "event_participant_room"):
            context_value = (msg.track_payload or {}).get("_provider_"+key if key.startswith("booking_") else "_"+key)
            if context_value is not None:
                from application.business_autonomy.provider_messaging_binding import PRIVATE_CUSTOMER_REPLY_RECIPIENTS
                if (key not in {"program_lesson", "program_customer_reply", "event_participant_room"} and self.channel not in ({"vk", "max", *PRIVATE_CUSTOMER_REPLY_RECIPIENTS} if key.startswith("booking_") else {"vk", "max"})) or not isinstance(context_value, Mapping) or not context_value or completion_context:
                    return DeliveryResult(False, self.channel, "blocked", "", {"reason": f"{key}_context_invalid"})
                completion_context = {key: {**context_value, "recipient": msg.user_id}}
        # Keep the canonical rows in the approved payload. HTTP revalidates and renders them at write time.
        if self.channel in {"vk", "max"} and payload.get("keyboard"):
            payload["reply_markup"] = {"inline_keyboard": msg.reply_markup["inline_keyboard"]}
        outcome = service.execute_queued_provider_sync(tenant_id=msg.tenant_id, business_id=business_id, provider_key=self.provider_key, operation="message_send", mode="live", payload=payload, worker_id="provider-messaging-effect", approval_completion_context=completion_context if completion_context and all(completion_context.values()) else None)
        dispatch, result = dict(outcome.get("dispatch") or {}), outcome.get("result")
        if not bool(dispatch.get("queued")):
            guard = dict(dict(dispatch.get("metadata") or {}).get("provider_write_guard") or {})
            approval = dict(dict(guard.get("metadata") or {}).get("approval") or {})
            detail = {"provider": self.provider_key, "reason": str(approval.get("reason") or guard.get("reason") or dispatch.get("status") or "provider_write_blocked"), "approval_id": approval.get("approval_id"), "approval_required": bool(approval.get("approval_required")), "job_id": dispatch.get("job_id")}
            return DeliveryResult(False, self.channel, "approval_required" if approval.get("approval_id") else "blocked", "", detail)
        if not isinstance(result, dict):
            return DeliveryResult(False, self.channel, "in_progress", "", {"provider": self.provider_key, "reason": "provider_queue_result_pending", "job_id": dispatch.get("job_id")})
        if bool(result.get("accepted")) and str(result.get("status")) == "live_executed" and (external_id := str(dict(result.get("parsed_response") or {}).get("resource_id") or "").strip()):
            return DeliveryResult(True, self.channel, "accepted", external_id, {"provider": self.provider_key, "accepted": True, "delivered": False, "job_id": dispatch.get("job_id"), "provider_status": result.get("status")})
        worker_state = str(dict(outcome.get("worker") or {}).get("job_state") or "").strip().casefold()
        dispatch_state = str(dict(dispatch.get("metadata") or {}).get("job_state") or "").strip().casefold()
        queue_state = worker_state or dispatch_state
        if queue_state in {"pending", "claimed"}:
            return DeliveryResult(False, self.channel, "in_progress", "", {"provider": self.provider_key, "reason": "provider_queue_retry_pending", "job_id": dispatch.get("job_id"), "provider_status": result.get("status"), "job_state": queue_state})
        reason = "provider_receipt_missing" if bool(result.get("accepted")) else str(dict(result.get("error") or {}).get("category") or result.get("status") or "provider_send_failed")
        parsed = dict(result.get("parsed_response") or {})
        delivery_state = str(parsed.get("delivery_state") or "").strip().casefold()
        # A terminal queue failure is not proof of provider non-acceptance.
        # Only the existing provider response contract can prove rejection.
        uncertain = bool(result.get("accepted")) or delivery_state not in {"rejected", "not_attempted"}
        return DeliveryResult(False, self.channel, "acceptance_unknown" if uncertain else "failed", "", {
            "provider": self.provider_key, "reason": reason, "job_id": dispatch.get("job_id"),
            "provider_status": result.get("status"),
            "delivery_state": "unknown" if uncertain else delivery_state,
        })
def build_multichannel_dispatcher() -> MultiChannelDispatcher:
    adapters = {}
    for channel, spec in CHANNEL_SPECS.items():
        if spec.transport_kind == "bot_api":
            continue
        if channel == "whatsapp":
            adapters[channel] = _ProviderAwareChannelAdapter(channel=channel, fallback=_build_provider_adapter(channel), native=_NativeProviderQueueAdapter(channel))
            continue
        if channel in _NATIVE_QUEUE_PROVIDERS:
            adapters[channel] = _NativeProviderQueueAdapter(channel)
            continue
        special_factory = _SPECIAL_ADAPTER_FACTORIES.get(channel)
        if special_factory is not None:
            adapters[channel] = special_factory()
            continue
        if spec.transport_kind not in _PROVIDER_TRANSPORT_KINDS:
            raise RuntimeError(f"messaging adapter factory missing for {channel}: {spec.transport_kind}")
        adapters[channel] = _build_provider_adapter(channel)
    return MultiChannelDispatcher(adapters=adapters)

__all__ = ["_NativeProviderQueueAdapter", "_ProviderAwareChannelAdapter", "build_multichannel_dispatcher"]
