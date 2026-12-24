from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from runtime._internal.effect_types import EffectActionType
from runtime._internal.effects_actions.telegram.delivery_evidence import (
    build_delivery_evidence,
)
from runtime._internal.effects_actions.telegram.messaging_parts import (
    build_outbound_message,
    build_single_sender,
    execute_delivery_path,
)
from runtime._internal.effects_actions.telegram.transport import (
    telegram_send_audio_transport,
    telegram_send_photo_transport,
)
from runtime._internal.effects_tenant import assert_event_log_tenant
from runtime.execution.context import current_execution_business_id
from runtime.messaging.channel_normalizer import normalize_channel
from runtime.observability.error_handling import swallow
from runtime.platform.config.env_flags import env_bool
from runtime.security.runtime_asserts import assert_called_from_executor


def _record_audio_receipt(state: Any, *, audio_id: str, meta: Mapping[str, Any], user_id: str, finalized: bool) -> None:
    """Queued acceptance and final delivery share metadata, but only delivery records the provider id."""
    try:
        digest, external = meta.get("payload_digest"), meta.get("external_id")
        metadata = {"method": "sendAudio", "chat_id": str(user_id), **meta,
                    "delivery_phase": "finalized" if finalized else "accepted_for_delivery"}
        payload_digest = None if digest is None else str(digest)
        if finalized:
            state.mark_delivered(str(audio_id), external_id=None if external is None else str(external),
                                 payload_digest=payload_digest, metadata=metadata)
        else:
            state.mark_accepted(str(audio_id), payload_digest=payload_digest, metadata=metadata)
    except Exception:
        return


def _existing_receipt(state: Any, *, audio_id: str) -> dict[str, Any] | None:
    if state is None or not hasattr(state, "get_receipt"):
        return None
    try:
        receipt = state.get_receipt(str(audio_id))
    except Exception:
        return None
    return dict(receipt or {}) if isinstance(receipt, Mapping) else None


def _result(*, ok: bool, meta: Mapping[str, Any], action_type: str = str(EffectActionType.TELEGRAM_SEND_AUDIO)) -> dict[str, Any]:
    evidence = build_delivery_evidence(
        ok=bool(ok),
        meta=dict(meta or {}),
        action_type=str(action_type),
    )
    verified = bool(evidence.get("verified"))
    return {
        "ok": bool(ok and verified),
        "status": "verified" if ok and verified else "failed",
        "meta": dict(meta or {}),
        "evidence": evidence,
        "router_evidence": evidence if ok and verified else None,
    }



def _resolve_business_scope(explicit_business_id: str) -> str:
    explicit = str(explicit_business_id or "").strip()
    bound = current_execution_business_id()
    if explicit and bound and explicit != bound:
        raise RuntimeError("BUSINESS_SCOPE_MISMATCH")
    return explicit or bound


def send_audio_effect(
    effects: Any, *, decision_id: str, correlation_id: str, tenant_id: str,
    business_id: str = "", user_id: str, path: str,
    kind: str = "voice",
    caption: str | None = None,
    callback_query_id: str | None = None,
    channel: str = "telegram",
) -> dict[str, Any]:
    assert_called_from_executor()
    tenant = assert_event_log_tenant(
        effects.event_log,
        tenant_id=str(tenant_id),
        operation="send_audio",
    )
    try:
        selected_channel = normalize_channel(str(channel or "telegram"))
    except ValueError:
        selected_channel = str(channel or "").strip().casefold()
    if selected_channel not in {"telegram", "vk", "max"}:
        return _result(
            ok=False,
            meta={"channel": selected_channel, "error": "UNSUPPORTED_AUDIO_CHANNEL", "delivery_finalized": False},
            action_type="messaging.send_audio",
        )
    resolved_business_id = _resolve_business_scope(business_id)
    if selected_channel != "telegram" and not resolved_business_id:
        return _result(
            ok=False,
            meta={"channel": selected_channel, "error": "NATIVE_BUSINESS_ID_REQUIRED", "delivery_finalized": False},
            action_type="messaging.send_audio",
        )

    if selected_channel == "telegram" and isinstance(callback_query_id, str) and callback_query_id.strip():
        try:
            effects._telegram_answer_callback(
                callback_query_id.strip(),
                user_id=str(user_id),
                decision_id=str(decision_id),
                correlation_id=str(correlation_id),
            )
        except Exception:
            swallow(__name__, "send_audio.answer_callback")

    try:
        if selected_channel == "telegram" and effects._audio_lock is not None and effects._last_audio_sent_at is not None:
            with effects._audio_lock:
                last = float(effects._last_audio_sent_at.get(str(user_id), 0.0))
                delay = float(effects._min_audio_interval_s or 0.0) - (
                    time.monotonic() - last
                )
            if delay > 0:
                time.sleep(delay)
            with effects._audio_lock:
                effects._last_audio_sent_at[str(user_id)] = time.monotonic()
    except Exception:
        swallow(__name__, "send_audio.rate_limit")

    audio_id = f"{selected_channel}_audio:{tenant}:{user_id}:{decision_id}:{str(kind or 'voice')}:{str(path)}"

    def _deliver() -> tuple[bool, dict[str, Any]]:
        if selected_channel == "telegram":
            return telegram_send_audio_transport(
                effects,
                chat_id=str(user_id),
                audio_url=str(path),
                caption=caption,
                priority="normal",
            )
        msg = build_outbound_message(
            decision_id=decision_id,
            correlation_id=correlation_id,
            user_id=user_id,
            text=str(caption or ""),
            tenant_id=tenant,
            business_id=resolved_business_id,
            attachments=({"kind": str(kind or "voice"), "source": str(path)},),
            reply_markup=None,
            callback_query_id=None,
            track_event_type=None,
            track_payload=None,
            channel=selected_channel,
            priority="normal",
            critical=True,
        )
        return execute_delivery_path(effects, msg=msg, channel_policy=None, send_once=build_single_sender(effects))

    if (
        effects.delivery_state is None
        and effects._audio_lock is not None
        and effects._audio_delivery_keys is not None
    ):
        try:
            with effects._audio_lock:
                if audio_id in effects._audio_delivery_keys:
                    ok, meta = True, {
                        "channel": selected_channel,
                        "dedup": True,
                        "mode": "memory",
                        "delivery_phase": "finalized",
                        "delivery_finalized": True,
                    }
                else:
                    now = time.monotonic()
                    for key, timestamp in list(effects._audio_delivery_keys.items()):
                        if now - float(timestamp) > 3600.0:
                            effects._audio_delivery_keys.pop(key, None)
                    effects._audio_delivery_keys[audio_id] = now
                    ok, meta = _deliver()
        except Exception:
            ok, meta = _deliver()
    elif effects.delivery_state is not None:
        existing = _existing_receipt(effects.delivery_state, audio_id=audio_id)
        if existing is not None:
            receipt_metadata = (
                existing.get("metadata")
                if isinstance(existing.get("metadata"), Mapping)
                else {}
            )
            phase = str(
                existing.get("delivery_phase")
                or receipt_metadata.get("delivery_phase")
                or "finalized"
            )
            ok, meta = True, {
                "channel": selected_channel,
                "dedup": True,
                "receipt": existing,
                "delivery_phase": phase,
                "delivery_finalized": phase == "finalized",
            }
        else:
            ok, meta = _deliver()
            mode = str((meta or {}).get("mode") or "")
            finalized = bool(ok) and mode not in {"queued", "accepted", "noop"}
            meta = {**dict(meta or {}), "delivery_finalized": finalized}
            if finalized or (ok and mode in {"queued", "accepted"}):
                if not finalized:
                    meta["delivery_phase"] = "accepted_for_delivery"
                _record_audio_receipt(effects.delivery_state, audio_id=audio_id, meta=meta,
                                      user_id=str(user_id), finalized=finalized)
    else:
        ok, meta = _deliver()

    effects.event_log.emit(
        event_type="audio_sent",
        source="runtime_effects",
        user_id=str(user_id),
        decision_id=str(decision_id),
        correlation_id=str(correlation_id),
        payload={
            "tenant_id": tenant,
            "ok": bool(ok),
            "path": str(path),
            "kind": str(kind or "voice"),
            "channel": selected_channel,
            "meta": dict(meta or {}),
        },
    )
    return _result(ok=bool(ok), meta=dict(meta or {}), action_type=str(EffectActionType.TELEGRAM_SEND_AUDIO) if selected_channel == "telegram" else "messaging.send_audio")


PHOTO_DELIVERY_ENV = "BAI_PHOTO_DELIVERY_ENABLED"


def photo_delivery_enabled() -> bool:
    """Real photo sends are OFF unless the operator sets BAI_PHOTO_DELIVERY_ENABLED=1."""
    return bool(env_bool(PHOTO_DELIVERY_ENV, False))


def _native_photo(stored: Any, tenant: str, business_id: str) -> str:
    """VK and MAX take a JPEG copy that stays the same until the approved message leaves."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from application.business_flows.visual_creatives import normalize_image
    from runtime.business_autonomy.provider_media import stage_provider_photo

    with TemporaryDirectory() as folder:
        photo = Path(folder) / "photo.jpg"
        photo.write_bytes(stored.read_bytes())
        normalize_image(photo, repair_blank_bands=False)
        return stage_provider_photo(photo, tenant, business_id)


def send_photo_effect(
    effects: Any, *, decision_id: str, correlation_id: str, tenant_id: str,
    business_id: str = "", user_id: str, path: str,
    visual_job_id: str = "", render_preview: tuple[Any, str] | None = None,
    caption: str | None = None,
    channel: str = "telegram",
) -> dict[str, Any]:
    """Executor-only photo delivery; dry-run (no network) while the env flag is off."""
    assert_called_from_executor()
    tenant = assert_event_log_tenant(effects.event_log, tenant_id=str(tenant_id), operation="send_photo")
    try:
        selected = normalize_channel(str(channel or "telegram"))
    except ValueError:
        selected = str(channel or "").strip().casefold()
    base = {"channel": selected, "path": str(path), "user_id": str(user_id)}
    if selected not in {"telegram", "vk", "max"}:
        return _result(ok=False, meta={**base, "error": "UNSUPPORTED_PHOTO_CHANNEL", "delivery_finalized": False}, action_type="messaging.send_photo")
    if not photo_delivery_enabled():
        effects.event_log.emit(event_type="photo_dry_run", source="runtime_effects", user_id=str(user_id), decision_id=str(decision_id), correlation_id=str(correlation_id), payload={"tenant_id": tenant, **base, "flag": PHOTO_DELIVERY_ENV})
        return {"ok": True, "status": "dry_run", "meta": {**base, "mode": "dry_run", "flag": PHOTO_DELIVERY_ENV, "delivery_finalized": False}}
    resolved = _resolve_business_scope(business_id)
    if selected != "telegram" and not resolved:
        return _result(ok=False, meta={**base, "error": "NATIVE_BUSINESS_ID_REQUIRED", "delivery_finalized": False}, action_type="messaging.send_photo")
    if visual_job_id or render_preview is not None:
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from application.business_flows.visual_creatives import normalize_image
        from runtime._internal.effects_clients.visual_gateway_client import visual_image_bytes

        if path or not resolved:
            raise ValueError("invalid_visual_delivery_scope")
        with TemporaryDirectory() as folder:
            photo = Path(folder) / "preview.jpg"
            photo.write_bytes(visual_image_bytes(visual_job_id, tenant, effects.http_transport, render_preview))
            normalize_image(photo, repair_blank_bands=False)
            if selected == "telegram":
                ok, meta = telegram_send_photo_transport(effects, chat_id=str(user_id), photo_url=str(photo), caption=caption)
            else:
                from runtime.business_autonomy.provider_media import stage_provider_photo
                path = stage_provider_photo(photo, tenant, resolved)
    elif str(path).startswith("media:"):
        from application.business_flows.media_library import path_of

        try:
            stored = path_of(str(path), tenant_id=tenant, business_id=resolved or tenant)
        except (OSError, ValueError):
            return _result(ok=False, meta={**base, "error": "MEDIA_FILE_MISSING", "delivery_finalized": False}, action_type="messaging.send_photo")
        if selected == "telegram":
            ok, meta = telegram_send_photo_transport(effects, chat_id=str(user_id), photo_url=str(stored), caption=caption)
        elif stored.suffix in {".jpg", ".png", ".webp"}:
            path = _native_photo(stored, tenant, resolved)
        else:
            return _result(ok=False, meta={**base, "error": "NATIVE_VISUAL_REQUIRED", "delivery_finalized": False}, action_type="messaging.send_photo")
    elif selected == "telegram":
        ok, meta = telegram_send_photo_transport(effects, chat_id=str(user_id), photo_url=str(path), caption=caption, priority="normal")
    else:
        return _result(ok=False, meta={**base, "error": "NATIVE_VISUAL_REQUIRED", "delivery_finalized": False}, action_type="messaging.send_photo")
    if selected != "telegram":
        import hashlib
        # The owner ID identifies a MAX user, not a group chat. VK deduplicates sends by random_id.
        seed = f"{tenant}|{resolved}|{user_id}|{decision_id}|{path}".encode()
        target = {"chat_id": ""} if selected == "max" else {"random_id": int(hashlib.sha256(seed).hexdigest()[:7], 16) or 1}
        msg = build_outbound_message(decision_id=decision_id, correlation_id=correlation_id, user_id=user_id,
            text=str(caption or ""), tenant_id=tenant, business_id=resolved, attachments=({"kind": "photo", "source": str(path)},),
            reply_markup=None, callback_query_id=None, track_event_type=None, track_payload={"_provider_native": target},
            channel=selected, priority="normal", critical=True)
        ok, meta = execute_delivery_path(effects, msg=msg, channel_policy=None, send_once=build_single_sender(effects))
    effects.event_log.emit(event_type="photo_sent" if ok and (meta or {}).get("delivery_finalized") else "photo_delivery_unconfirmed", source="runtime_effects", user_id=str(user_id), decision_id=str(decision_id), correlation_id=str(correlation_id), payload={"tenant_id": tenant, "ok": bool(ok), **base, "meta": dict(meta or {})})
    return _result(ok=bool(ok), meta=dict(meta or {}), action_type=str(EffectActionType.TELEGRAM_SEND_PHOTO) if selected == "telegram" else "messaging.send_photo")
