"""The business mailbox effect: executor only, off by default, secrets stay out of events, unknown outcome is not success."""
from __future__ import annotations

import pytest

from runtime._internal.effects_clients import provider_outbound_sender as smtp
from runtime._internal.effects_domains import marketing as mod

TERMS = {"decision_id": "d", "correlation_id": "c", "tenant_id": "t", "user_id": "u", "connection_id": "ec_1", "host": "smtp.example.ru", "port": 465,
         "security": "ssl", "username_ref": "env:MAIL_U", "password_ref": "env:MAIL_P", "sender_email": "o@example.ru"}
LETTER = {"recipient": "a@x.ru", "subject": "Тема", "text": "Текст"}


class Fx(mod.MarketingEffectsMixin):
    def __init__(self):
        self.event_log, self.events = self, []

    def emit(self, **kw):
        self.events.append(kw)


@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setattr(mod, "assert_called_from_executor", lambda: None)
    monkeypatch.setenv("BAI_EMAIL_EFFECTS_ENABLED", "1")
    monkeypatch.setenv("MAIL_U", "login-x")
    monkeypatch.setenv("MAIL_P", "secret-x")
    return Fx()


def test_letter_uses_the_business_mailbox_and_events_hold_no_secret_or_text(fx, monkeypatch):
    calls = []
    monkeypatch.setattr(smtp, "smtp_send_explicit", lambda **kw: calls.append(kw) or {"ok": True, "message_id": "<m>"})
    assert fx.email_smtp_send(**TERMS, **LETTER)["ok"] is True
    assert (calls[0]["sender"], calls[0]["password"], calls[0]["body"], calls[0]["idempotency_key"]) == ("o@example.ru", "secret-x", "Текст", "t:d:ec_1")
    assert not any(x in repr(fx.events) for x in ("secret-x", "login-x", "Текст", "a@x.ru"))


def test_unknown_outcome_and_missing_secret_are_not_success(fx, monkeypatch):
    def lost(**kw):
        raise smtp.SmtpExplicitError("smtp_send_outcome_ambiguous", delivery_state="unknown")
    monkeypatch.setattr(smtp, "smtp_send_explicit", lost)
    out = fx.email_smtp_send(**TERMS, **LETTER)
    assert (out["ok"], out["status"]) == (False, "unknown")
    monkeypatch.delenv("MAIL_P")
    assert fx.email_smtp_probe(**TERMS)["error"] == "smtp_credentials_missing"


def test_off_by_default_and_executor_only(fx, monkeypatch):
    monkeypatch.delenv("BAI_EMAIL_EFFECTS_ENABLED")
    assert fx.email_smtp_probe(**TERMS)["status"] == "disabled" and fx.events == []
    monkeypatch.undo()
    with pytest.raises(Exception, match="(?i)executor"):
        Fx().email_smtp_probe(**TERMS)
