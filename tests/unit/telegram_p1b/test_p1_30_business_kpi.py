"""P1-30: ClientPlatform admin shows business KPIs; audio-course metrics only in that product scope."""

from __future__ import annotations

from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from core.admin.read_models.traffic import business_kpi_summary
from core.policies.telegram.handlers.admin.analytics import handle_analytics
from core.policies.telegram.handlers.admin.commands import handle_admin_commands
from core.policies.telegram.helpers import ProposedAction
from core.policies.telegram.tariffs_text import build_plan_confirmation_text
from core.safety.controls.action_budget.models import is_budget_free_read_projection
from core.ux.keyboards.admin import kb_staff_menu
from runtime.handler_impl.domains.admin_ops import render_admin_analytics
from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding as decide

AUDIO = {"operator_flags": {"audio_course_admin": True}}


def pm(**kw):
    return ProposedAction(action="send_message@v1", payload=kw)


def _callbacks(markup):
    return {b["callback_data"] for row in markup["inline_keyboard"] for b in row}


class Store:
    def __init__(self, events):
        self.events = events

    def iter_events(self, *, tenant_id, event_type=None, start_ms=0, end_ms=None, **_):
        return [e for e in self.events if e["tenant_id"] == tenant_id and (event_type is None or e["event_type"] == event_type)
                and start_ms <= e["timestamp_ms"] <= (end_ms or 10**15)]


def _fact(fact, business="b1", ts=1_000, **payload):
    return {"tenant_id": "t1", "event_type": BUSINESS_FACT_EVENT_TYPE, "timestamp_ms": ts,
            "payload": {"business_id": business, "fact_type": fact, "payload": payload}}


def test_kpis_count_business_facts_payments_and_ai():
    store = Store([_fact("lead.created"), _fact("lead.created"), _fact("lead.created", business="b2"),
                   _fact("deal.created"), _fact("expense.recorded"), _fact("message.recorded", direction="inbound"),
                   _fact("message.recorded", direction="outbound"),
                   {"tenant_id": "t1", "event_type": "payment_captured", "timestamp_ms": 2_000, "payload": {}},
                   {"tenant_id": "t1", "event_type": "llm_completed", "timestamp_ms": 2_000, "payload": {"total_tokens": 5}},
                   {"tenant_id": "t1", "event_type": "audio_sent", "timestamp_ms": 2_000, "payload": {}}])
    k = business_kpi_summary(store, tenant_id="t1", business_id="b1", now_ms=10_000)
    assert k == {"leads": 2, "payments": 1, "orders": 1, "expenses": 1, "inquiries": 1, "ai_actions": 1}
    text = render_admin_analytics(event_store=store, tenant_id="t1", route="admin:kpi", business_id="b1", now_ms=10_000)
    assert "Лиды: 2" in text and "Утро" not in text and "Вечер" not in text


def test_clientplatform_panel_has_no_audio_course_screens():
    assert {"admin:demo:brief", "admin:demo:full", "admin:state:last"}.isdisjoint(_callbacks(kb_staff_menu()))
    assert "admin:kpi" in _callbacks(kb_staff_menu())
    assert {"admin:demo:brief", "admin:state:last"} <= _callbacks(kb_staff_menu(audio_course=True))
    for data in ("admin:demo:brief", "admin:demo:full", "admin:state:last"):
        text = handle_analytics(make_ctx(callback_data=data, is_admin=True), user_id="1", pm=pm).payload["text"]
        assert "аудио-курсу" in text and "Утро" not in text
    assert "Утро" not in handle_admin_commands(make_ctx(cmd="/demo_stats", is_admin=True), pm=pm).payload["text"]
    assert "/demo_stats" not in handle_admin_commands(make_ctx(cmd="/admin", is_admin=True), pm=pm).payload["text"]
    funnel = handle_analytics(make_ctx(callback_data="admin:funnel", is_admin=True), user_id="1", pm=pm).payload["text"]
    assert "Отправок контента" not in funnel


def test_audio_course_scope_keeps_its_metrics():
    ctx = make_ctx(callback_data="admin:demo:brief", is_admin=True, meta=AUDIO,
                   admin_metrics={"demo": {"sent_work": 3, "sent_home": 4, "users": 5}})
    text = handle_analytics(ctx, user_id="1", pm=pm).payload["text"]
    assert "Утро: 3" in text and "Вечер: 4" in text  # read model key "demo" is honoured now


def test_kpi_button_is_a_governed_budget_free_read():
    ctx = make_ctx(callback_data="admin:kpi", is_admin=True)
    action, payload = decide(handle_analytics(ctx, user_id="1001", pm=pm), ctx)
    assert action == "business_ops_summary@v1" and payload["arg"] == "admin:kpi"
    assert is_budget_free_read_projection(action, payload)


def test_tariff_card_has_no_audio_course_rhythm():
    text = build_plan_confirmation_text({"title": "Business Workspace", "scope": "monthly", "days": 30, "price": 2490})
    assert "утро" not in text.lower() and "вечер" not in text.lower() and "Ежемесячно" in text
    legacy = build_plan_confirmation_text({"title": "X", "scope": "both", "days": 30, "price": 1})
    assert "Утро" not in legacy
