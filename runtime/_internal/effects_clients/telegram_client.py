"""Sealed transport: Telegram Bot API client."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runtime._internal.http_transport import HttpTransport, build_http_transport
from runtime.observability.error_handling import swallow
from runtime.platform.config.env_flags import env_bool, env_str
from runtime.platform.delivery_state import ACCEPTED_PHASE, FINALIZED_PHASE, RECOVERY_PHASE

from ._telegram_delivery_state import (
    accepted_receipt_stale,
    delivery_metadata,
    existing_receipt,
    mark_transport_accepted,
    mark_transport_delivered,
    receipt_phase,
    recover_stale_receipt,
)
from ._telegram_delivery_state import (
    recover_inflight_accepted_receipts as recover_inflight_receipts,
)
from ._telegram_delivery_support import delivery_key as build_delivery_key
from ._telegram_delivery_support import payload_digest as build_payload_digest
from ._telegram_delivery_support import stable_json
from .bot_token_scope import scope_tag, scoped_bot_token
from .http_client import http_json, http_multipart_file


def telegram_api_base() -> str:
    return env_str("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")


def _token() -> str:
    return env_str("TELEGRAM_BOT_TOKEN", "").strip()


def _strict_token_required() -> bool:
    env = env_str("APP_ENV", env_str("ENV", "dev")).lower().strip()
    if env in {"prod", "production"}:
        return True
    return env_bool("TELEGRAM_STRICT_TOKEN", False)


def _stable_json(payload: Mapping[str, Any]) -> str:
    return stable_json(payload)


def _payload_digest(payload: Mapping[str, Any]) -> str:
    return build_payload_digest(payload)


def _delivery_key(*, method: str, chat_id: str, payload: Mapping[str, Any]) -> str:
    return build_delivery_key(method=method, chat_id=chat_id, payload=payload)


def _transport_guard_reason(transport_guard: Callable[[], str] | None) -> str:
    if transport_guard is None:
        return ""
    try:
        return str(transport_guard() or "").strip()
    except Exception:
        return "transport_guard_error"


@dataclass
class TelegramClient:
    outbound_queue: Any | None = None
    transport: HttpTransport | None = None
    delivery_state: Any | None = None

    def __post_init__(self) -> None:
        if self.transport is None:
            self.transport = build_http_transport()

    def get_me(self, *, token: str | None = None, timeout_s: int = 20) -> dict[str, Any]:
        t = (token or _token()).strip()
        if not t:
            raise RuntimeError("TELEGRAM_BOT_TOKEN_MISSING")
        base = f"{telegram_api_base()}/bot{t}"
        return http_json("GET", f"{base}/getMe", None, timeout_s=int(timeout_s or 20), transport=self.transport)

    def get_webhook_info(self, *, token: str | None = None, timeout_s: int = 20) -> dict[str, Any]:
        t = (token or _token()).strip()
        if not t:
            raise RuntimeError("TELEGRAM_BOT_TOKEN_MISSING")
        base = f"{telegram_api_base()}/bot{t}"
        return http_json("GET", f"{base}/getWebhookInfo", None, timeout_s=int(timeout_s or 20), transport=self.transport)

    def download_file(self, file_id: str, *, limit: int) -> bytes:
        """getFile + download. The address holds the bot token, so errors carry a code and never the address."""
        import re

        token = _token()
        if not token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN_MISSING")
        try:
            answer = http_json("GET", f"{telegram_api_base()}/bot{token}/getFile", {"file_id": str(file_id)}, timeout_s=20, transport=self.transport)
            info = answer.get("result") if isinstance(answer, dict) and answer.get("ok") else None
            path = str((info or {}).get("file_path") or "")
            if not re.fullmatch(r"[A-Za-z0-9_./-]{1,300}", path) or ".." in path:
                raise RuntimeError("telegram_file_unavailable")
            if int((info or {}).get("file_size") or 0) > limit:
                raise ValueError("media_too_large")
            return (self.transport or build_http_transport()).get_bytes(url=f"{telegram_api_base()}/file/bot{token}/{path}", headers={}, limit=limit)
        except OSError:
            raise RuntimeError("telegram_file_unavailable") from None

    def _stars_call(self, method: str, payload: Mapping[str, Any]) -> Any:
        """All financial Bot API I/O stays inside the existing sealed client."""
        from .telegram_endpoint import telegram_method_url

        token = _token()
        if not token:
            raise RuntimeError("stars_bot_token_missing")
        response = self._http_post(
            url=telegram_method_url(token, method),
            payload=payload, timeout_s=8 if method == "answerPreCheckoutQuery" else 25,
        )
        if not isinstance(response, dict) or response.get("ok") is not True:
            raise RuntimeError("stars_provider_request_failed")
        return response.get("result")

    def create_stars_invoice_link(
        self, *, title: str, description: str, invoice_payload: str,
        amount_stars: int,
    ) -> str:
        """Create the exact one-price XTR invoice, never use fiat provider_token."""
        from urllib.parse import urlsplit

        if (not isinstance(title, str) or not 1 <= len(title) <= 32
                or not isinstance(description, str) or not 1 <= len(description) <= 255
                or not isinstance(invoice_payload, str)
                or not 1 <= len(invoice_payload.encode("utf-8")) <= 128
                or type(amount_stars) is not int or amount_stars <= 0):
            raise ValueError("stars_invoice_invalid")
        link = self._stars_call("createInvoiceLink", {
            "title": title, "description": description, "payload": invoice_payload,
            "currency": "XTR", "prices": [{"label": title, "amount": amount_stars}],
        })
        if not isinstance(link, str):
            raise RuntimeError("stars_invoice_link_invalid")
        parts = urlsplit(link)
        if (parts.scheme != "https" or parts.hostname not in {"t.me", "telegram.me"}
                or parts.username or parts.password or parts.fragment):
            raise RuntimeError("stars_invoice_link_invalid")
        return link

    def answer_stars_pre_checkout(self, *, query_id: str, approved: bool) -> None:
        """A provider answer must be explicit; never silently accept an order."""
        if (not isinstance(query_id, str) or not 1 <= len(query_id) <= 256
                or type(approved) is not bool):
            raise ValueError("stars_pre_checkout_answer_invalid")
        body: dict[str, Any] = {
            "pre_checkout_query_id": query_id, "ok": approved,
        }
        if not approved:
            body["error_message"] = "Платёж не подтверждён. Попробуйте ещё раз."
        if self._stars_call("answerPreCheckoutQuery", body) is not True:
            raise RuntimeError("stars_pre_checkout_answer_unconfirmed")

    def list_stars_transactions(self, *, maximum: int = 10000) -> tuple[dict[str, Any], ...]:
        """Read complete provider transactions or fail closed on truncation."""
        if type(maximum) is not int or not 1 <= maximum <= 10000:
            raise ValueError("stars_transaction_scan_limit_invalid")
        rows: list[dict[str, Any]] = []
        for offset in range(0, maximum + 100, 100):
            result = self._stars_call("getStarTransactions", {
                "offset": offset, "limit": 100,
            })
            if not isinstance(result, dict) or not isinstance(result.get("transactions"), list):
                raise RuntimeError("stars_transaction_history_invalid")
            page = result["transactions"]
            if any(not isinstance(item, dict) for item in page):
                raise RuntimeError("stars_transaction_history_invalid")
            if len(rows) + len(page) > maximum:
                raise RuntimeError("stars_transaction_history_truncated")
            rows.extend(page)
            if len(page) < 100:
                return tuple(rows)
        raise RuntimeError("stars_transaction_history_truncated")

    def refund_stars_payment(self, *, payer_user_id: int, charge_id: str) -> None:
        """Sealed effect only: caller must hold canonical refund authorization."""
        if (type(payer_user_id) is not int or payer_user_id <= 0
                or not isinstance(charge_id, str) or not 1 <= len(charge_id) <= 256):
            raise ValueError("stars_refund_identity_invalid")
        if self._stars_call("refundStarPayment", {
            "user_id": payer_user_id,
            "telegram_payment_charge_id": charge_id,
        }) is not True:
            raise RuntimeError("stars_provider_refund_unconfirmed")

    def answer_callback_query(self, callback_query_id: str, *, text: str | None = None, show_alert: bool = False) -> None:
        token = _token()
        if not token:
            return
        url = f"{telegram_api_base()}/bot{token}/answerCallbackQuery"
        payload: dict[str, Any] = {"callback_query_id": str(callback_query_id), "cache_time": 0}
        if isinstance(text, str) and text.strip():
            payload["text"] = text.strip()
        if bool(show_alert) is True:
            payload["show_alert"] = True
        try:
            if self._enqueue_transport(
                method="answerCallbackQuery",
                chat_id=None,
                payload=payload,
                priority="high",
                critical=False,
                meta={"callback_query_id": str(callback_query_id), "delivery_phase": "queued", "timeout_s": 15, "priority": "high", "critical": False, "mode": "queued"},
                fn=self._queue_callable(url=url, payload=payload, timeout_s=15),
            ):
                return
        except Exception:
            swallow(__name__, "answer_callback.queue")
        try:
            self._http_post(url=url, payload=payload, timeout_s=15)
        except Exception:
            return

    def send_chat_action(self, *, chat_id: str, action: str = "typing") -> None:
        token = _token()
        if not token:
            return
        url = f"{telegram_api_base()}/bot{token}/sendChatAction"
        payload = {"chat_id": str(chat_id), "action": str(action or "typing")}
        try:
            if self._enqueue_transport(
                method="sendChatAction",
                chat_id=str(chat_id),
                payload=payload,
                priority="high",
                critical=False,
                meta={"chat_id": str(chat_id), "delivery_phase": "queued", "timeout_s": 15, "priority": "high", "critical": False, "mode": "queued"},
                fn=self._queue_callable(url=url, payload=payload, timeout_s=15),
            ):
                return
        except Exception:
            swallow(__name__, "chat_action.queue")
        try:
            self._http_post(url=url, payload=payload, timeout_s=15)
        except Exception:
            return

    def recover_inflight_accepted_receipts(self, *, stale_after_ms: int, limit: int = 100) -> list[dict[str, Any]]:
        return recover_inflight_receipts(self.delivery_state, stale_after_ms=int(stale_after_ms), limit=int(limit))

    def _maybe_requeue_existing_receipt(
        self,
        *,
        existing: Mapping[str, Any] | None,
        method: str,
        chat_id: str,
        payload: Mapping[str, Any],
        priority: Any,
        critical: bool,
        timeout_s: int,
        url: str,
        delivery_key: str,
        payload_digest: str,
        request_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(existing, Mapping):
            return None
        if self.outbound_queue is None:
            return None
        if not accepted_receipt_stale(existing):
            return None
        accepted_metadata = delivery_metadata(
            method=method,
            chat_id=str(chat_id),
            payload=payload,
            timeout_s=int(timeout_s or 0),
            priority=priority,
            critical=bool(critical),
            mode="queued_recovery",
            delivery_key=delivery_key,
            payload_digest=payload_digest,
            extra={"delivery_phase": RECOVERY_PHASE, "recovered_from_phase": receipt_phase(existing, default=ACCEPTED_PHASE)},
        )
        queued = self._enqueue_transport(
            method=method,
            chat_id=str(chat_id),
            payload=payload,
            priority=priority,
            critical=bool(critical),
            meta={**accepted_metadata, "delivery_phase": "queued"},
            fn=self._queue_callable(
                url=url,
                payload=payload,
                timeout_s=int(timeout_s or 0),
                delivery_key=delivery_key,
                payload_digest=payload_digest,
                request_fn=request_fn,
                delivered_metadata=delivery_metadata(
                    method=method,
                    chat_id=str(chat_id),
                    payload=payload,
                    timeout_s=int(timeout_s or 0),
                    priority=priority,
                    critical=bool(critical),
                    mode="queued_worker",
                    delivery_key=delivery_key,
                    payload_digest=payload_digest,
                    extra={"delivery_phase": FINALIZED_PHASE},
                ),
            ),
        )
        if not queued:
            return None
        receipt = recover_stale_receipt(self.delivery_state, delivery_key=delivery_key, payload_digest=payload_digest, metadata=accepted_metadata)
        return dict(receipt or existing) if isinstance(receipt or existing, Mapping) else None

    def _http_post(self, *, url: str, payload: Mapping[str, Any], timeout_s: int) -> dict[str, Any]:
        return http_json("POST", url, dict(payload), timeout_s=int(timeout_s or 30), transport=self.transport)

    def _http_audio_post(self, *, url: str, payload: Mapping[str, Any], timeout_s: int) -> dict[str, Any]:
        source = Path(str(payload.get("audio") or ""))
        if not source.is_file():
            return self._http_post(url=url, payload=payload, timeout_s=timeout_s)
        fields = {"chat_id": str(payload.get("chat_id") or "")}
        for key in ("caption", "parse_mode"):
            if str(payload.get(key) or "").strip():
                fields[key] = str(payload[key])
        return http_multipart_file(
            url,
            path=str(source),
            field_name="audio",
            fields=fields,
            timeout_s=int(timeout_s or 60),
            transport=self.transport,
        )

    def _queue_callable(self, *, url: str, payload: Mapping[str, Any], timeout_s: int, delivery_key: str | None = None, payload_digest: str | None = None, request_fn: Callable[[], dict[str, Any]] | None = None, delivered_metadata: Mapping[str, Any] | None = None) -> Callable[[], dict[str, Any]]:
        def _run() -> dict[str, Any]:
            out = request_fn() if request_fn is not None else self._http_post(url=url, payload=payload, timeout_s=timeout_s)
            result = dict(out or {}) if isinstance(out, dict) else {}
            ok = bool(result.get("ok")) if isinstance(result, dict) else True
            if ok and delivery_key and payload_digest:
                external_id = None
                if isinstance(result.get("result"), Mapping):
                    external_id = result.get("result", {}).get("message_id")
                mark_transport_delivered(
                    self.delivery_state,
                    delivery_key=str(delivery_key),
                    external_id=None if external_id is None else str(external_id),
                    payload_digest=str(payload_digest),
                    metadata=dict(delivered_metadata or {}),
                )
            return result

        return _run

    def _enqueue_transport(self, *, method: str, chat_id: str | None, payload: Mapping[str, Any], priority: Any, critical: bool, meta: Mapping[str, Any], fn: Callable[[], Any]) -> bool:
        queue = self.outbound_queue
        if queue is None or not hasattr(queue, "enqueue"):
            return False
        enqueue = queue.enqueue
        numeric_chat_id = int(chat_id) if isinstance(chat_id, str) and chat_id.isdigit() else None
        payload_dict = dict(payload)
        meta_dict = dict(meta or {})
        attempts = (
            {"method": method, "chat_id": numeric_chat_id, "fn": fn, "meta": meta_dict, "priority": priority, "critical": bool(critical)},
            {"method": method, "chat_id": numeric_chat_id, "meta": meta_dict, "payload": payload_dict, "priority": priority, "critical": bool(critical), "fn": fn},
            {"method": method, "chat_id": numeric_chat_id, "meta": meta_dict, "payload": payload_dict, "priority": priority, "critical": bool(critical)},
        )
        for kwargs in attempts:
            try:
                result = enqueue(**kwargs)
                return True if result is None else bool(result)
            except TypeError:
                continue
            except Exception:
                raise
        try:
            sig = inspect.signature(enqueue)
            filtered = {key: value for key, value in attempts[0].items() if key in sig.parameters}
            if filtered:
                result = enqueue(**filtered)
                return True if result is None else bool(result)
        except Exception:
            pass
        return False

    def send_message(
        self,
        *,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        priority: Any = "normal",
        critical: bool = True,
        timeout_s: int = 30,
        transport_guard: Callable[[], str] | None = None,
        delivery_scope: str | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        customer_tag = scope_tag()  # customer-bot reply: that bot's token, synchronous, own delivery key
        token = scoped_bot_token() or _token()
        if customer_tag:
            delivery_scope = f"{delivery_scope or ''}|{customer_tag}"
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "text": str(text),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if isinstance(reply_markup, dict):
            payload["reply_markup"] = reply_markup
        payload_digest = _payload_digest(payload)
        # Decision-scoped: identical text (repeat /start, same button) is a new delivery.
        delivery_key = _delivery_key(method="sendMessage", chat_id=str(chat_id), payload={**payload, "_scope": delivery_scope} if delivery_scope else payload)
        existing = existing_receipt(self.delivery_state, delivery_key=delivery_key)
        url = f"{telegram_api_base()}/bot{token}/sendMessage" if token else ""
        if existing is not None:
            phase = receipt_phase(existing)
            if transport_guard is not None and phase != FINALIZED_PHASE:
                return False, {
                    "mode": "guarded_inflight",
                    "transport_guard_reason": "guarded_delivery_inflight",
                    "delivery_key": delivery_key,
                    "payload_digest": payload_digest,
                    "receipt": existing,
                    "delivery_phase": phase,
                    "delivery_finalized": False,
                }
            recovered = self._maybe_requeue_existing_receipt(
                existing=existing,
                method="sendMessage",
                chat_id=str(chat_id),
                payload=payload,
                priority=priority,
                critical=bool(critical),
                timeout_s=int(timeout_s or 30),
                url=url,
                delivery_key=delivery_key,
                payload_digest=payload_digest,
            )
            current = recovered or existing
            phase = receipt_phase(current)
            return True, {
                "mode": "queued_recovery" if recovered is not None else "dedup",
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "external_id": current.get("external_id"),
                "receipt": current,
                "delivery_phase": phase,
                "delivery_finalized": phase == FINALIZED_PHASE,
            }
        guard_reason = _transport_guard_reason(transport_guard)
        if guard_reason:
            return False, {
                "mode": "blocked",
                "transport_guard_reason": guard_reason,
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "delivery_finalized": False,
            }
        if not token:
            if _strict_token_required():
                return False, {"error": "TELEGRAM_BOT_TOKEN_MISSING", "delivery_key": delivery_key, "payload_digest": payload_digest}
            return True, {"mode": "noop", "reason": "TELEGRAM_BOT_TOKEN_MISSING", "delivery_key": delivery_key, "payload_digest": payload_digest}

        if self.outbound_queue is not None and transport_guard is None and not customer_tag:
            try:
                accepted_metadata = delivery_metadata(
                    method="sendMessage",
                    chat_id=str(chat_id),
                    payload=payload,
                    timeout_s=int(timeout_s or 30),
                    priority=priority,
                    critical=bool(critical),
                    mode="queued",
                    delivery_key=delivery_key,
                    payload_digest=payload_digest,
                    extra={"delivery_phase": ACCEPTED_PHASE},
                )
                queued = self._enqueue_transport(
                    method="sendMessage",
                    chat_id=str(chat_id),
                    payload=payload,
                    priority=priority,
                    critical=bool(critical),
                    meta={**accepted_metadata, "delivery_phase": "queued"},
                    fn=self._queue_callable(
                        url=url,
                        payload=payload,
                        timeout_s=int(timeout_s or 30),
                        delivery_key=delivery_key,
                        payload_digest=payload_digest,
                        delivered_metadata=delivery_metadata(
                            method="sendMessage",
                            chat_id=str(chat_id),
                            payload=payload,
                            timeout_s=int(timeout_s or 30),
                            priority=priority,
                            critical=bool(critical),
                            mode="queued_worker",
                            delivery_key=delivery_key,
                            payload_digest=payload_digest,
                            extra={"delivery_phase": FINALIZED_PHASE},
                        ),
                    ),
                )
                if queued:
                    mark_transport_accepted(
                        self.delivery_state,
                        delivery_key=delivery_key,
                        payload_digest=payload_digest,
                        metadata=accepted_metadata,
                    )
                    receipt = existing_receipt(self.delivery_state, delivery_key=delivery_key)
                    phase = receipt_phase(receipt, default=ACCEPTED_PHASE)
                    return True, {"mode": "queued", "delivery_key": delivery_key, "payload_digest": payload_digest, "delivery_finalized": phase == "finalized", "delivery_phase": phase, "receipt": receipt}
            except Exception:
                swallow(__name__, "send_message.queue")

        guard_reason = _transport_guard_reason(transport_guard)
        if guard_reason:
            return False, {
                "mode": "blocked",
                "transport_guard_reason": guard_reason,
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "delivery_finalized": False,
            }
        try:
            out = self._http_post(url=url, payload=payload, timeout_s=int(timeout_s or 30))
            ok = bool(out.get("ok")) if isinstance(out, dict) else True
            result = dict(out or {}) if isinstance(out, dict) else {}
            external_id = None
            if isinstance(result.get("result"), Mapping):
                external_id = result.get("result", {}).get("message_id")
            meta = {"mode": "direct", "delivery_key": delivery_key, "payload_digest": payload_digest, "result": result, "external_id": None if external_id is None else str(external_id), "delivery_finalized": bool(ok)}
            if ok:
                mark_transport_delivered(self.delivery_state, delivery_key=delivery_key, external_id=external_id, payload_digest=payload_digest, metadata={"method": "sendMessage", "chat_id": str(chat_id), "mode": "direct"})
            return ok, meta
        except Exception as exc:
            return False, {"mode": "direct", "error": str(exc)[:200], "delivery_key": delivery_key, "payload_digest": payload_digest, "delivery_finalized": False}

    def send_audio(
        self,
        *,
        chat_id: str,
        audio_url: str,
        caption: str | None = None,
        priority: Any = "normal",
        critical: bool = True,
        timeout_s: int = 60,
    ) -> tuple[bool, dict[str, Any]]:
        token = _token()
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "audio": str(audio_url),
        }
        if isinstance(caption, str) and caption.strip():
            payload["caption"] = caption.strip()
            payload["parse_mode"] = "HTML"
        payload_digest = _payload_digest(payload)
        delivery_key = _delivery_key(
            method="sendAudio",
            chat_id=str(chat_id),
            payload=payload,
        )
        existing = existing_receipt(
            self.delivery_state,
            delivery_key=delivery_key,
        )
        url = (
            f"{telegram_api_base()}/bot{token}/sendAudio"
            if token
            else ""
        )
        if existing is not None:
            recovered = self._maybe_requeue_existing_receipt(
                existing=existing,
                method="sendAudio",
                chat_id=str(chat_id),
                payload=payload,
                priority=priority,
                critical=bool(critical),
                timeout_s=int(timeout_s or 60),
                url=url,
                delivery_key=delivery_key,
                payload_digest=payload_digest,
                request_fn=lambda: self._http_audio_post(url=url, payload=payload, timeout_s=int(timeout_s or 60)),
            )
            current = recovered or existing
            phase = receipt_phase(current)
            return True, {
                "mode": "queued_recovery" if recovered is not None else "dedup",
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "external_id": current.get("external_id"),
                "receipt": current,
                "delivery_phase": phase,
                "delivery_finalized": phase == FINALIZED_PHASE,
            }
        if not token:
            if _strict_token_required():
                return False, {
                    "error": "TELEGRAM_BOT_TOKEN_MISSING",
                    "delivery_key": delivery_key,
                    "payload_digest": payload_digest,
                    "delivery_finalized": False,
                }
            return True, {
                "mode": "noop",
                "reason": "TELEGRAM_BOT_TOKEN_MISSING",
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "delivery_finalized": False,
            }

        if self.outbound_queue is not None:
            try:
                accepted_metadata = delivery_metadata(
                    method="sendAudio",
                    chat_id=str(chat_id),
                    payload=payload,
                    timeout_s=int(timeout_s or 60),
                    priority=priority,
                    critical=bool(critical),
                    mode="queued",
                    delivery_key=delivery_key,
                    payload_digest=payload_digest,
                    extra={"delivery_phase": ACCEPTED_PHASE},
                )
                queued = self._enqueue_transport(
                    method="sendAudio",
                    chat_id=str(chat_id),
                    payload=payload,
                    priority=priority,
                    critical=bool(critical),
                    meta={**accepted_metadata, "delivery_phase": "queued"},
                    fn=self._queue_callable(
                        url=url,
                        payload=payload,
                        timeout_s=int(timeout_s or 60),
                        delivery_key=delivery_key,
                        payload_digest=payload_digest,
                        request_fn=lambda: self._http_audio_post(url=url, payload=payload, timeout_s=int(timeout_s or 60)),
                        delivered_metadata=delivery_metadata(
                            method="sendAudio",
                            chat_id=str(chat_id),
                            payload=payload,
                            timeout_s=int(timeout_s or 60),
                            priority=priority,
                            critical=bool(critical),
                            mode="queued_worker",
                            delivery_key=delivery_key,
                            payload_digest=payload_digest,
                            extra={"delivery_phase": FINALIZED_PHASE},
                        ),
                    ),
                )
                if queued:
                    mark_transport_accepted(
                        self.delivery_state,
                        delivery_key=delivery_key,
                        payload_digest=payload_digest,
                        metadata=accepted_metadata,
                    )
                    receipt = existing_receipt(
                        self.delivery_state,
                        delivery_key=delivery_key,
                    )
                    phase = receipt_phase(
                        receipt,
                        default=ACCEPTED_PHASE,
                    )
                    return True, {
                        "mode": "queued",
                        "delivery_key": delivery_key,
                        "payload_digest": payload_digest,
                        "delivery_finalized": phase == FINALIZED_PHASE,
                        "delivery_phase": phase,
                        "receipt": receipt,
                    }
            except Exception:
                swallow(__name__, "send_audio.queue")

        try:
            output = self._http_audio_post(
                url=url,
                payload=payload,
                timeout_s=int(timeout_s or 60),
            )
            ok = bool(output.get("ok")) if isinstance(output, dict) else True
            result = dict(output or {}) if isinstance(output, dict) else {}
            external_id = None
            if isinstance(result.get("result"), Mapping):
                external_id = result.get("result", {}).get("message_id")
            meta = {
                "mode": "direct",
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "result": result,
                "external_id": (
                    None
                    if external_id is None
                    else str(external_id)
                ),
                "delivery_finalized": bool(ok),
            }
            if ok:
                mark_transport_delivered(
                    self.delivery_state,
                    delivery_key=delivery_key,
                    external_id=external_id,
                    payload_digest=payload_digest,
                    metadata={
                        "method": "sendAudio",
                        "chat_id": str(chat_id),
                        "mode": "direct",
                    },
                )
            return ok, meta
        except Exception as exc:
            return False, {
                "mode": "direct",
                "error": str(exc)[:200],
                "delivery_key": delivery_key,
                "payload_digest": payload_digest,
                "delivery_finalized": False,
            }

    def send_photo(self, *, chat_id: str, photo_url: str, caption: str | None = None, timeout_s: int = 60) -> tuple[bool, dict[str, Any]]:
        """Direct sendPhoto (URL, file_id or local file); a local clip goes as sendVideo. Dedup by receipt; never raises."""
        token = _token()
        clip = Path(str(photo_url)).suffix.lower() in {".mp4", ".mov"} and "://" not in str(photo_url)
        method, field = ("sendVideo", "video") if clip else ("sendPhoto", "photo")
        payload: dict[str, Any] = {"chat_id": str(chat_id), field: str(photo_url)}
        if isinstance(caption, str) and caption.strip():
            payload.update(caption=caption.strip(), parse_mode="HTML")
        digest = _payload_digest(payload)
        key = _delivery_key(method=method, chat_id=str(chat_id), payload=payload)
        existing = existing_receipt(self.delivery_state, delivery_key=key)
        if existing is not None:
            phase = receipt_phase(existing)
            return True, {"mode": "dedup", "delivery_key": key, "payload_digest": digest, "external_id": existing.get("external_id"), "receipt": existing, "delivery_phase": phase, "delivery_finalized": phase == FINALIZED_PHASE}
        if not token:
            return False, {"error": "TELEGRAM_BOT_TOKEN_MISSING", "delivery_key": key, "payload_digest": digest, "delivery_finalized": False}
        url = f"{telegram_api_base()}/bot{token}/{method}"
        try:
            source = Path(str(photo_url))
            if source.is_file():
                fields = {k: str(v) for k, v in payload.items() if k in {"chat_id", "caption", "parse_mode"}}
                out = http_multipart_file(url, path=str(source), field_name=field, fields=fields, timeout_s=int(timeout_s or 60), transport=self.transport)
            else:
                out = self._http_post(url=url, payload=payload, timeout_s=int(timeout_s or 60))
            result = dict(out or {}) if isinstance(out, dict) else {}
            ok = bool(result.get("ok")) if isinstance(out, dict) else True
            external_id = result.get("result", {}).get("message_id") if isinstance(result.get("result"), Mapping) else None
            if ok:
                mark_transport_delivered(self.delivery_state, delivery_key=key, external_id=external_id, payload_digest=digest, metadata={"method": method, "chat_id": str(chat_id), "mode": "direct"})
            return ok, {"mode": "direct", "delivery_key": key, "payload_digest": digest, "result": result, "external_id": None if external_id is None else str(external_id), "delivery_finalized": ok}
        except Exception as exc:
            return False, {"mode": "direct", "error": str(exc)[:200], "delivery_key": key, "payload_digest": digest, "delivery_finalized": False}
