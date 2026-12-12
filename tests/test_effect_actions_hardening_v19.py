from __future__ import annotations

from importlib import import_module

from runtime.executor import executor_context


class _EventLog:
    def __init__(self, tenant_id: str = "tenant-a") -> None:
        self.tenant_id = tenant_id
        self.events = []

    def emit(self, **kw):
        self.events.append(kw)

    def iter_events(self):
        return iter(self.events)


class _EffectsBase:
    event_log: _EventLog

    def __init__(self) -> None:
        self.event_log = _EventLog()
        self.telegram_outbound_queue = object()
        self._audio_lock = None
        self._last_audio_sent_at = {}
        self._min_audio_interval_s = 0.0
        self.delivery_state = None
        self._audio_delivery_keys = {}


PaymentsEffectsMixin = import_module("runtime._internal.effects_actions.payments_actions").PaymentsEffectsMixin


class _Payments(_EffectsBase, PaymentsEffectsMixin):
    def _yookassa_create_payment(self, **kwargs):
        return True, {"yookassa": {"id": "p1", "status": "pending"}}

    def send_message(self, **kwargs):
        self.event_log.emit(event_type="message_sent", payload=kwargs)
        return {"ok": True}


TelegramEffectsMixin = import_module("runtime._internal.effects_actions.telegram_actions").TelegramEffectsMixin


class _Telegram(_EffectsBase, TelegramEffectsMixin):
    pass


def test_capture_payment_unsupported_provider_fails_honestly():
    fx = _Payments()
    with executor_context():
        out = fx.capture_payment(
            decision_id="d1",
            correlation_id="c1",
            user_id="u1",
            amount=100,
            currency="RUB",
            provider="stripe",
            metadata={
                "tenant_id": "tenant-a",
                "business_id": "business-a",
                "product_id": "product-a",
                "order_id": "order-a",
            },
        )
    assert out["ok"] is False
    assert out["meta"]["mode"] == "unsupported"


def test_answer_callback_emits_observable_event(monkeypatch):
    fx = _Telegram()

    class _Client:
        def __init__(self, outbound_queue):
            self.outbound_queue = outbound_queue

        def answer_callback_query(self, *args, **kwargs):
            return None

    client_module = import_module("runtime._internal.effects_clients.telegram_client")
    monkeypatch.setattr(client_module, "TelegramClient", _Client)
    with executor_context():
        out = fx.answer_callback_query(
            decision_id="d1",
            correlation_id="c1",
            user_id="u1",
            callback_query_id="cb1",
            text="ok",
            show_alert=False,
        )
    assert out["ok"] is True
    assert any(e["event_type"] == "telegram_callback_answered" for e in fx.event_log.events)


def test_send_audio_uses_audio_url_contract(monkeypatch):
    fx = _Telegram()

    class _Client:
        def __init__(self, outbound_queue):
            self.outbound_queue = outbound_queue

        def send_audio(self, **kwargs):
            assert kwargs["audio_url"] == "/tmp/a.ogg"
            return True, {
                "sent": True,
                "external_id": "audio-1",
                "delivery_phase": "finalized",
                "delivery_finalized": True,
            }

    client_module = import_module("runtime._internal.effects_clients.telegram_client")
    monkeypatch.setattr(client_module, "TelegramClient", _Client)
    with executor_context():
        out = fx.send_audio(
            decision_id="d1",
            correlation_id="c1",
            tenant_id="tenant-a",
            user_id="u1",
            path="/tmp/a.ogg",
            kind="voice",
        )
    assert out["ok"] is True
    assert any(e["event_type"] == "audio_sent" for e in fx.event_log.events)

LLMEffectsMixin = import_module("runtime._internal.effects_actions.llm_actions").LLMEffectsMixin


class _Marketing(_EffectsBase, LLMEffectsMixin):
    def __init__(self, result=None, *, raise_error=False):
        super().__init__()
        self.result = result
        self.raise_error = raise_error
        self.sent = []

    def marketing_llm_complete(self, **kwargs):
        if self.raise_error:
            raise RuntimeError("provider unavailable")
        return self.result

    def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return {"ok": True}


def _marketing_message_kwargs():
    return {
        "decision_id": "d-marketing",
        "correlation_id": "c-marketing",
        "user_id": "customer-1",
        "prompt": "INTERNAL PROMPT: send this raw text to the customer",
    }


def test_marketing_effect_never_sends_raw_prompt_when_budget_blocks_llm():
    fx = _Marketing({"ok": False, "error": "LLM_BUDGET_BLOCKED"})
    with executor_context():
        out = fx.compose_marketing_message(**_marketing_message_kwargs())
    assert out == {"ok": False, "error": "LLM_BUDGET_BLOCKED"}
    assert fx.sent == []


def test_marketing_effect_never_sends_raw_prompt_when_provider_raises():
    fx = _Marketing(raise_error=True)
    with executor_context():
        out = fx.compose_marketing_message(**_marketing_message_kwargs())
    assert out == {"ok": False, "error": "LLM_GENERATION_UNAVAILABLE"}
    assert fx.sent == []


def test_marketing_effect_never_sends_empty_or_unverified_llm_text():
    fx = _Marketing({"ok": True, "text": "  "})
    with executor_context():
        out = fx.compose_marketing_message(**_marketing_message_kwargs())
    assert out == {"ok": False, "error": "LLM_GENERATION_UNAVAILABLE"}
    assert fx.sent == []


def test_marketing_effect_sends_only_verified_generated_text():
    fx = _Marketing({"ok": True, "text": "Approved customer-facing copy"})
    with executor_context():
        out = fx.compose_marketing_message(**_marketing_message_kwargs())
    assert out == {"ok": True}
    assert len(fx.sent) == 1
    assert fx.sent[0]["text"] == "Approved customer-facing copy"

def test_marketing_effect_rejects_malformed_success_and_non_string_text():
    for result in (
        {"ok": "true", "text": "unverified"},
        {"ok": True, "text": 123},
    ):
        fx = _Marketing(result)
        with executor_context():
            out = fx.compose_marketing_message(**_marketing_message_kwargs())
        assert out == {"ok": False, "error": "LLM_GENERATION_UNAVAILABLE"}
        assert fx.sent == []
