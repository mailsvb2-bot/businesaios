"""First letter to a partner: only a public business address, only by the owner's command, only once."""
from __future__ import annotations

import pytest

from application.business_flows import partners as pt
from runtime.handler_impl.domains.business_flow_ops import handle_event_series, handle_partners

PUBLIC = "Кафе | еда | 100 | public | hi@cafe.ru"


def _mailbox(flow, monkeypatch, answer):
    monkeypatch.setenv("BAI_EMAIL_EFFECTS_ENABLED", "1")
    mail = []
    flow.effects.email_smtp_probe = lambda **kw: {"ok": True}
    flow.effects.email_smtp_send = lambda **kw: mail.append(kw) or answer
    _, out = flow.run(handle_event_series, op="email_connect", arg="owner@example.ru | smtp.example.ru | 465 | env:U | env:P | ssl")
    flow.run(handle_event_series, op="email_verify", arg=out.split("Подключение ")[1].split()[0])
    return mail


def test_owner_command_sends_one_letter_and_counts_it(flow, monkeypatch):
    mail = _mailbox(flow, monkeypatch, {"ok": True})
    flow.run(handle_partners, op="add", arg=PUBLIC)
    pid = pt.parse_partner(PUBLIC)["partner_id"]
    _, out = flow.run(handle_partners, op="email", arg=f"{pid} | Привет | Давайте дружить")
    assert "отправлено партнёру" in out and mail[0]["recipient"] == "hi@cafe.ru" and mail[0]["text"] == "Давайте дружить"
    _, again = flow.run(handle_partners, op="email", arg=f"{pid} | Привет | Ещё раз")
    assert "уже отправлено" in again and len(mail) == 1
    _, stats = flow.run(handle_partners, op="stats")
    assert "Кандидатов: 1 · писем отправлено: 1" in stats


def test_failed_or_disabled_mail_is_not_recorded_as_sent(flow, monkeypatch):
    mail = _mailbox(flow, monkeypatch, {"ok": False})
    flow.run(handle_partners, op="add", arg=PUBLIC)
    pid = pt.parse_partner(PUBLIC)["partner_id"]
    assert "не отправлено" in flow.run(handle_partners, op="email", arg=f"{pid} | Т | Текст")[1]
    monkeypatch.delenv("BAI_EMAIL_EFFECTS_ENABLED")
    assert "выключена" in flow.run(handle_partners, op="email", arg=f"{pid} | Т | Текст")[1] and len(mail) == 1
    assert "писем отправлено: 0" in flow.run(handle_partners, op="stats")[1]


@pytest.mark.parametrize(("line", "status"), [("Йога | йога | 500 | opted_in | @yoga", ""), (PUBLIC, "declined"), (PUBLIC, "do_not_contact")])
def test_private_contact_and_refusal_are_never_written_to(line, status):
    partner = pt.replay([pt.parse_partner(line)])[pt.parse_partner(line)["partner_id"]]
    with pytest.raises(PermissionError):
        pt.outreach_email(partner, status, "x | Т | Текст", [])
