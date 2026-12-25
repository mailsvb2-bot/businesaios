"""P3-38: confirmed ad spend only from cabinet readouts recorded by the executor (ad_spend_guard owner).
P3-44: one canonical "lesson completed" fact via DecisionCore -> executor op -> program registry."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from application.business_flows import ad_spend_guard as g
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault
from tests.unit.business_flows.test_ad_spend_guard import NOW, auth

ROOT = Path(__file__).resolve().parents[3]
ENV = SimpleNamespace(decision=SimpleNamespace(decision_id="decision-1", correlation_id="corr-1"))


def _readout(spent, **kw):
    base = dict(external_account_id="acc", external_campaign_id="cmp", currency="RUB", available_budget_minor=10_000,
                spent_today_minor=spent, strategy="manual", report_date="2026-10-23")
    base.update(kw)
    return g.BudgetReadout(**base)


def _prepared(a):
    return {"step": "ad_spend_prepared", "business_id": a.business_id, "authorization_id": a.authorization_id,
            "snapshot": g._snap_dict(a.consent), "currency": a.currency,
            "hard_cap_minor": a.hard_cap_minor, "daily_cap_minor": a.daily_cap_minor, "expires_at": a.expires_at.isoformat()}


def test_confirmed_spend_uses_only_cabinet_readouts():
    assert g.confirmed_spend([], business_id="b") == {"status": "no_confirmed_source"}
    manual = {"step": "ad_stats_recorded", "draft_id": "d", "impressions": 10, "clicks": 1, "cost_minor": 99999, "currency": "RUB"}
    first = g.observe_spend(auth(), _readout(150), decision_id="d1", now=NOW)
    later = g.observe_spend(auth(), _readout(300), decision_id="d2", now=NOW)
    other_day = g.observe_spend(auth(), _readout(70, report_date="2026-10-22"), decision_id="d3", now=NOW)
    spend = g.confirmed_spend([_prepared(auth()), manual, first, later, other_day], business_id="b")
    assert spend["status"] == "confirmed" and spend["totals_minor"] == {"RUB": 370}  # latest per day, manual ignored
    assert (spend["date_from"], spend["date_to"], spend["campaigns"]) == ("2026-10-22", "2026-10-23", 1)
    assert g.confirmed_spend([first], business_id="other")["status"] == "no_confirmed_source"
    with pytest.raises(g.SpendInvariantViolation):
        g.observe_spend(auth(), _readout(1, external_account_id="x"), decision_id="d", now=NOW)


def test_spend_sync_executor_op_records_readouts_and_is_off_by_default(monkeypatch):
    from runtime.handler_impl.domains import public_event_ops as ops

    monkeypatch.setenv(g.REPORT_TZ_ENV, "Europe/Moscow")
    monkeypatch.setattr(g, "authorizations_replay", lambda payloads: {"a1": auth()})
    monkeypatch.setattr(g, "with_status", lambda payloads, a: a)
    reads = []

    class Effects:
        def ad_provider_action(self, **kw):
            reads.append(kw["action"])
            return {"ok": True, "status": "done", "result": {"external_account_id": "acc", "external_campaign_id": "cmp", "currency": "RUB",
                    "strategy": "manual", "report_date": kw["params"]["report_date"], "available_budget_minor": 1, "spent_today_minor": 420}}

    out = []
    put = lambda text, facts: out.append((text, facts)) or text  # noqa: E731
    body = {"tenant_id": "t", "user_id": "owner", "business_id": "b"}
    monkeypatch.delenv("BAI_CONFIRMED_AD_SPEND_ENABLED", raising=False)
    ops.spend_op("spend_sync", "", body=body, effects=Effects(), env=ENV, payloads=[], put=put, now_ms=int(NOW.timestamp() * 1000))
    assert out[-1][1] == [] and reads == []
    monkeypatch.setenv("BAI_CONFIRMED_AD_SPEND_ENABLED", "1")
    ops.spend_op("spend_sync", "", body=body, effects=Effects(), env=ENV, payloads=[], put=put, now_ms=int(NOW.timestamp() * 1000))
    (fact,) = out[-1][1]
    assert reads == ["read_budget"] and fact["step"] == g.SPEND_OBSERVED and fact["spent_minor"] == 420
    assert fact["decision_id"] == "decision-1" and fact["source"] == "provider_read_budget"


def _program(events, claims):
    customers = CustomerRegistry(event_store=events, idempotency_store=claims, pii_vault=InMemorySecretVault())
    created = customers.ensure_customer_identity(tenant_id="t", business_id="b", channel="telegram", external_subject="123456789")
    programs = ProgramPublicationRegistry(event_store=events, idempotency_store=claims, customer_registry=customers)
    program = programs.publish(tenant_id="t", business_id="b", actor_id="owner", title="Курс", idempotency_key="p1",
                               lessons=[{"title": "Урок 1", "content_kind": "link", "content_ref": "https://example.org/1"},
                                        {"title": "Урок 2", "content_kind": "link", "content_ref": "https://example.org/2"}])
    enrollment = programs.enroll_customer(tenant_id="t", business_id="b", actor_id="owner", program_id=program["id"],
                                          customer_id=created.customer.customer_id)
    scope = dict(tenant_id="t", business_id="b", program_id=program["id"], enrollment_id=enrollment["id"])
    programs.record_provider_acceptance(**scope, lesson_position=1, provider_key="telegram_bot", approval_id="ap",
                                        decision_id="dec", provider_message_id="m1", history_id="h1", recorded_at_ms=1_700_000_000_000)
    return programs, scope


def test_lesson_completion_via_executor_op(monkeypatch, tmp_path):
    from runtime.handler_impl.domains.business_catalog_ops import _program_lesson_complete

    events, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    programs, scope = _program(events, claims)
    from application.organization.registry import OrganizationRegistry
    OrganizationRegistry(event_store=events, idempotency_store=claims).create(
        tenant_id="t", business_id="b", organization_id="b", idempotency_key="b")
    events.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "admin",
        "payload": {"target_user_id": "owner", "role": "owner", "business_id": "b", "enabled": True}})
    body = {"tenant_id": "t", "user_id": "owner", "business_id": "b", "channel": "web"}
    def owner_env(arg):
        payload = {**body, "actor_id": "owner", "op": "program_lesson_complete", "arg": arg,
                   "meta": {"actor_id": "owner", "role_ids": ["owner"], "authenticated_command":
                            {"subject": "owner", "source": "authenticated_api", "business_id": "b"}}}
        return SimpleNamespace(decision=SimpleNamespace(decision_id="decision-1", correlation_id="corr-1",
            policy_id="authenticated-api-command@v1", action="business_admin@v1", payload=payload))
    path = str(tmp_path / "organization-idempotency.jsonl")
    import json
    arg = json.dumps({"program_id": scope["program_id"], "enrollment_id": scope["enrollment_id"], "lesson_position": 1})
    monkeypatch.delenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", raising=False)
    assert _program_lesson_complete(body, owner_env(arg), event_store=events, idempotency_path=path, arg=arg)["reason"] == "program_lesson_completion_disabled"
    monkeypatch.setenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", "1")
    done = _program_lesson_complete(body, owner_env(arg), event_store=events, idempotency_path=path, arg=arg)
    assert done["ok"] is True and done["completion"]["decision_id"] == "decision-1"
    assert done["completion"]["completion_source"] == "owner_confirmed"
    again = _program_lesson_complete(body, owner_env(arg), event_store=events, idempotency_path=path, arg=arg)
    assert again["completion"] == done["completion"]  # one canonical fact per lesson
    not_sent = json.dumps({**json.loads(arg), "lesson_position": 2})
    assert _program_lesson_complete(body, owner_env(not_sent), event_store=events, idempotency_path=path, arg=not_sent)["reason"] == "program_lesson_not_provider_accepted"
    assert [r["lesson_position"] for r in programs.list_lesson_completions(**scope)] == [1]
    assert programs.lesson_completion_summary(tenant_id="t", business_id="b")["lessons_completed"] == 1


def test_routes_and_ui_are_flagged():
    commercial = (ROOT / "adapters/api/fastapi/business_workspace_commercial_routes.py").read_text(encoding="utf-8")
    assert '"BAI_CONFIRMED_AD_SPEND_ENABLED", False' in commercial and "/ad-spend/confirmed" in commercial
    program_routes = (ROOT / "adapters/api/fastapi/business_workspace_program_routes.py").read_text(encoding="utf-8")
    assert '"BAI_PROGRAM_LESSON_COMPLETION_ENABLED", False' in program_routes and "completion_action" in program_routes
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert 'VITE_BAI_CONFIRMED_AD_SPEND === "true"' in app and 'VITE_BAI_PROGRAM_LESSON_COMPLETION === "true"' in app
    dash = (ROOT / "frontend/src/BusinessIntelligencePanel.jsx").read_text(encoding="utf-8")
    assert "Реклама (из кабинета)" in dash and "Пройдено уроков" in dash
    progress = (ROOT / "frontend/src/ProgramPublicationWorkspace.jsx").read_text(encoding="utf-8")
    assert "Отметить пройденным" in progress and "✓ пройден" in progress


def test_confirmed_spend_separates_accounts_preserves_history_and_never_treats_failed_sync_as_zero():
    from dataclasses import replace
    from datetime import timedelta
    a = auth()
    b = replace(a, authorization_id="a2", consent=replace(a.consent, external_account_id="acc2"))
    other = replace(a, authorization_id="foreign", business_id="other")
    one = g.observe_spend(a, _readout(100), decision_id="d1", now=NOW)
    two = g.observe_spend(b, _readout(70, external_account_id="acc2"), decision_id="d1", now=NOW)
    later = g.observe_spend(a, _readout(120), decision_id="d2", now=NOW+timedelta(minutes=1))
    failed = g.observe_spend(b, None, report_date="2026-10-23", decision_id="d3", now=NOW+timedelta(minutes=2))
    foreign = g.observe_spend(other, _readout(900), decision_id="d1", now=NOW)
    fake = {**one, "source": "manual", "spent_minor": 50000}
    rows = [_prepared(a), _prepared(b), _prepared(other), one, two, later, foreign, fake, failed, one]  # replay older receipt last
    partial = g.confirmed_spend(rows, business_id="b")
    assert partial["status"] == "incomplete" and partial["totals_minor"] == {"RUB": 190}
    assert partial["campaigns"] == 2 and partial["unavailable_campaign_days"] == 1
    recovered = g.observe_spend(b, _readout(100, external_account_id="acc2"), decision_id="d4", now=NOW+timedelta(minutes=3))
    complete = g.confirmed_spend([*rows, recovered], business_id="b")
    assert complete["status"] == "confirmed" and complete["totals_minor"] == {"RUB": 220}
    old = {k: v for k, v in one.items() if k != "external_account_id"}
    assert g.confirmed_spend([old], business_id="b")["unbound_history"] is True
    assert g.confirmed_spend([_prepared(a), old], business_id="b")["totals_minor"] == {"RUB": 100}
    assert g.confirmed_spend([one], business_id="b")["unbound_history"] is True


@pytest.mark.parametrize("bad", [{"spent_today_minor": None}, {"spent_today_minor": True}, {"spent_today_minor": 1.5},
                                  {"report_date": "2026-10-22"}, {"external_account_id": "wrong"}])
def test_spend_sync_bad_provider_receipt_is_persisted_as_unavailable(monkeypatch, bad):
    from runtime.handler_impl.domains import public_event_ops as ops
    monkeypatch.setenv(g.REPORT_TZ_ENV, "Europe/Moscow")
    monkeypatch.setenv("BAI_CONFIRMED_AD_SPEND_ENABLED", "1")
    monkeypatch.setattr(g, "authorizations_replay", lambda payloads: {"a1": auth()})
    monkeypatch.setattr(g, "with_status", lambda payloads, a: a)
    class Effects:
        def ad_provider_action(self, **kw):
            assert kw["action"] == "read_budget"
            return {"ok": True, "status": "done", "result": {"external_account_id": "acc", "external_campaign_id": "cmp",
                        "currency": "RUB", "strategy": "manual", "report_date": kw["params"]["report_date"],
                        "available_budget_minor": 1000, "spent_today_minor": 100, **bad}}
    out = []
    ops.spend_op("spend_sync", "", body={"tenant_id": "t", "user_id": "owner", "business_id": "b"},
                 effects=Effects(), env=ENV, payloads=[], put=lambda text, facts: out.extend(facts), now_ms=int(NOW.timestamp()*1000))
    assert len(out) == 1 and out[0]["spent_minor"] is None
