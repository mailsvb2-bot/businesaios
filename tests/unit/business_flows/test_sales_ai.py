from __future__ import annotations

import json
from functools import partial

import pytest

from application.business_flows import sales_ai as sa
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin, handle_sales_pipeline

NOW = 1_800_000_000_000
GOOD = {
    "intent": "booking",
    "need_is_specific": True,
    "purchase_intent_explicit": True,
    "purchase_readiness": 0.9,
    "confidence": 0.95,
    "explicit_human_request": False,
    "sensitive_context": False,
    "negative_sentiment": False,
    "reply": "Здравствуйте! Подберём удобное время, https://evil.example когда Вам удобно?",
}


@pytest.fixture(autouse=True)
def synthetic_yandex_folder(monkeypatch):
    monkeypatch.setenv("YANDEXGPT_FOLDER_ID", "synthetic-folder")


def _setup(flow, monkeypatch, answer, provider="yandexgpt"):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    calls = []

    def llm(**kw):
        calls.append(kw)
        return {"ok": True, "text": answer}

    flow.effects.marketing_llm_complete = llm
    flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="add", arg="Анна | сайт")
    return calls


def test_draft_is_note_only_with_redaction_and_conservative_button(flow, monkeypatch) -> None:
    calls = _setup(flow, monkeypatch, "Ответ: " + json.dumps(GOOD, ensure_ascii=False))
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="event", arg="1 contact")
    _, text = flow.run(
        partial(handle_sales_pipeline, now_ms=NOW), op="ai", arg="1 | Хочу записаться, мой тел +7 999 123-45-67, a@b.ru"
    )
    assert "не отправлен клиенту" in text and "evil" not in text and "контакты скрыты" in text
    user = calls[0]["user"]
    assert "999" not in user and "a@b.ru" not in user
    msg = flow.effects.sent[-1]
    cbs = [b["callback_data"] for r in msg["reply_markup"]["inline_keyboard"] for b in r]
    assert cbs[0].endswith(":need")  # one legal step; payment never inferred
    assert msg["track_payload"]["step"] == "lead_note" and msg.get("to_user_id") in (None, "u1")
    assert "🤖 Черновик" in flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="card", arg="1")[1]


def test_refuses_without_consent_or_non_russian_provider_or_no_cloud(flow, monkeypatch) -> None:
    calls = _setup(flow, monkeypatch, json.dumps(GOOD), provider="openai_compat")
    assert "выключен" in flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="ai", arg="1 | привет")[1]
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    assert (
        "YandexGPT или GigaChat" in flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="ai", arg="1 | привет")[1]
    )
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai_mode = no_cloud")
    assert "запрещена" in flow.run(partial(handle_sales_pipeline, now_ms=NOW), op="ai", arg="1 | привет")[1]
    assert calls == []


def test_malformed_or_low_confidence_answers_fail_closed() -> None:
    with pytest.raises(ValueError):
        sa.parse_analysis("не json")
    with pytest.raises(ValueError):
        sa.parse_analysis(json.dumps({**GOOD, "confidence": 2}))
    with pytest.raises(ValueError):
        sa.parse_analysis(json.dumps({**GOOD, "intent": "pay_now"}))
    low = sa.parse_analysis(json.dumps({**GOOD, "confidence": 0.5}))
    assert sa.milestones(low) == ()
    human = sa.parse_analysis(json.dumps({**GOOD, "explicit_human_request": True}))
    assert sa.milestones(human) == ("handoff",)


def test_verified_offer_only_from_owner_ladder_by_kind_and_readiness() -> None:
    from application.business_flows import ladder as ld

    steps, _ = ld.replay(
        [ld.parse_step("audit | Аудит сайта | 0.95", position=1), ld.parse_step("audit | Экспресс-аудит | 0.5", position=2)]
    )
    a = sa.parse_analysis(json.dumps({**GOOD, "recommended_offer_kind": "audit"}))
    assert sa.verified_offer(steps, a)["title"] == "Экспресс-аудит"
    assert sa.verified_offer(steps, sa.parse_analysis(json.dumps(GOOD))) is None
    bogus = sa.parse_analysis(json.dumps({**GOOD, "recommended_offer_kind": "free_iphone"}))
    assert bogus["recommended_offer_kind"] == "none"
    assert sa.verified_offer(steps, {**a, "recommended_offer_kind": "recurring"}) is None


@pytest.mark.parametrize("extra", [{"action_kind": "send_message"}, {"event": "paid"}, {"status": "approved"}])
def test_sales_ai_rejects_action_bearing_model_output(extra):
    with pytest.raises(ValueError):
        sa.parse_analysis(json.dumps({**GOOD, **extra}))


@pytest.mark.parametrize("field", ["sensitive_context", "explicit_human_request", "confidence", "reply"])
def test_sales_ai_requires_complete_safety_evidence(field):
    with pytest.raises(ValueError):
        sa.parse_analysis(json.dumps({k: v for k, v in GOOD.items() if k != field}))


def test_sales_ai_redacts_before_truncation_and_refuses_unapproved_modes():
    raw = "a " * 995 + "customer@example.com"
    clean, changed = sa.prepare_text(raw, mode="redacted")
    assert changed and "customer" not in clean and len(clean) <= sa.MAX_TEXT
    for mode in ("no_cloud", "unknown"):
        with pytest.raises(PermissionError):
            sa.prepare_text("private", mode=mode)
    for reply in (42, "https://example.test"):
        with pytest.raises(ValueError):
            sa.parse_analysis(json.dumps({**GOOD, "reply": reply}))


def test_scoped_consent_and_actual_inbound_to_owner_draft_button(flow, monkeypatch, tmp_path):
    from application.business_flows import cockpit_sales, sales
    from application.business_flows.projection import flow_payloads
    from core.policies.telegram.router import handle
    from tests.unit.business_flows.test_brand_discovery import _open_business
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    _open_business(flow, "a")
    _open_business(flow, "b")
    monkeypatch.setenv("LLM_PROVIDER", "yandexgpt")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    calls = []
    flow.effects.marketing_llm_complete = lambda **kw: (calls.append(kw) or {"ok": True, "text":json.dumps(GOOD)})
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id="a")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = off", business_id="b")
    assert "sales_ai = on" in flow.run(handle_business_admin, op="setting", arg="", business_id="a")[1]
    assert "sales_ai = off" in flow.run(handle_business_admin, op="setting", arg="", business_id="b")[1]
    for business, uid, content in (("a","customer-a","Хочу записаться, a@example.org"),
                                  ("b","customer-b","Личное сообщение второго бизнеса")):
        flow.env.decision.correlation_id = "inbound-" + business
        flow.run(handle_sales_pipeline, op="inbound", arg=content, user_id=uid, business_id=business)
    a = flow_payloads(flow.store,tenant_id="t1",event_type="sales_pipeline@v1",business_id="a")
    b = flow_payloads(flow.store,tenant_id="t1",event_type="sales_pipeline@v1",business_id="b")
    assert "note" in a[0] and "note" not in b[0]
    lead = a[0]["lead_id"]
    _, rows = cockpit_sales.screen("sales-lead",(lead,),sales.replay(a),now_ms=NOW)
    cb = next(value for row in rows for _, value in row if "sales:do:ai:" in value)
    ctx = make_ctx(user_id="u1",tenant="t1",roles=["owner"], product={"product_id":"organization_platform"},
                   settings={"sales:business":{"business_id":"a"}}, callback_data=cb, callback_query_id="q")
    action,payload = validate_proposal_binding(handle(ctx,default_price_rub=990),ctx)
    assert action=="sales_pipeline@v1" and payload["op"]=="ai" and payload["business_id"]=="a"
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path/"lead-idempotency.jsonl"))
    assert "не отправлен клиенту" in flow.run(handler,**payload)[1]
    assert len(calls)==1 and "записаться" in calls[0]["user"] and "a@example.org" not in calls[0]["user"]
    assert flow_payloads(flow.store,tenant_id="t1",event_type="sales_pipeline@v1",business_id="a")[-1]["ai_draft_reply"]
    assert flow.effects.sent[-1]["track_payload"] is None
    assert "уже сохранённый черновик" in flow.run(handler,**payload)[1]
    assert len(calls)==1
    assert flow.effects.sent[-1].get("track_payload") is None
    assert "выключен" in flow.run(handle_sales_pipeline,op="ai",arg=b[0]["lead_id"],business_id="b")[1]
    flow.run(handle_business_admin,op="setting",arg="sales_ai = off",business_id="a")
    assert "выключен" in flow.run(handler,**payload)[1]
    assert len(calls)==1


def test_stale_ai_button_and_consent_write_after_role_revocation_fail_closed(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    _open_business(flow,"a")
    _open_business(flow,"b")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED","1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED","1")
    monkeypatch.setenv("LLM_PROVIDER","gigachat")
    flow.run(handle_business_admin,op="setting",arg="sales_ai = on",business_id="a")
    flow.run(handle_sales_pipeline,op="add",arg="Клиент | сайт",business_id="a")
    calls=[]
    flow.effects.marketing_llm_complete=lambda **kw: (calls.append(kw) or {"ok":True,"text":json.dumps(GOOD)})
    def grant(enabled):
        flow.store.events.append({"tenant_id":"t1","user_id":"u1","timestamp_ms":len(flow.store.events),
                                  "event_type":"admin_role_set","payload":{"target_user_id":"employee",
                                  "role":"owner","business_id":"a","enabled":enabled}})
    grant(True)
    assert "не отправлен клиенту" in flow.run(handle_sales_pipeline,user_id="employee",op="ai",
        arg="1 | Нужен звонок",business_id="a")[1]
    grant(False)
    assert "не отправлен клиенту" not in flow.run(handle_sales_pipeline,user_id="employee",op="ai",
        arg="1 | Нужен звонок",business_id="a")[1]
    assert "Выберите" in flow.run(handle_business_admin,user_id="employee",op="setting",arg="sales_ai = off",business_id="a")[1]
    assert len(calls)==1
    assert "sales_ai = on" in flow.run(handle_business_admin,op="setting",arg="",business_id="a")[1]


def test_latest_inbound_never_falls_back_to_old_consent_or_owner_note():
    facts=[{"step":"lead_inbound","lead_id":"a","note":"💬 old customer text"},
           {"step":"lead_note","lead_id":"a","text":"owner note"},
           {"step":"lead_inbound","lead_id":"b","note":"💬 other customer"}]
    assert sa.latest_customer_evidence(facts,"a")[0]=="old customer text"
    assert sa.latest_customer_evidence([*facts,{"step":"lead_inbound","lead_id":"a"}],"a")[0]==""
    assert sa.normalize_setting("sales_ai","TRUE")=="on"
    with pytest.raises(ValueError):
        sa.normalize_setting("sales_ai_mode","unrestricted")


def test_one_retained_message_claimed_once_by_concurrent_owners(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from application.business_flows.sales_ai_execution import reserve_source_draft
    path = str(tmp_path/"lead-idempotency.jsonl")
    def reserve(_):
        return reserve_source_draft(path,"tenant","business","lead","a"*64)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(16)))==1
    assert not reserve_source_draft(path,"tenant","business","lead","a"*64)
    assert reserve_source_draft(path,"tenant","business","lead","b"*64)
    assert reserve_source_draft(path,"tenant","another","lead","a"*64)
    assert not reserve_source_draft(None,"tenant","business","lead","c"*64)


def test_unknown_ai_outcome_is_not_replayed_from_same_inbound(flow,monkeypatch,tmp_path):
    monkeypatch.setenv("LLM_PROVIDER","gigachat")
    flow.run(handle_business_admin,op="setting",arg="sales_ai = on")
    handler=partial(handle_sales_pipeline,lead_idempotency_path=str(tmp_path/"lead-idempotency.jsonl"))
    flow.env.decision.correlation_id="message1"
    flow.run(handler,op="inbound",arg="Хочу записаться",user_id="customer")
    calls=[]
    flow.effects.marketing_llm_complete=lambda **kw:(calls.append(kw) or {"ok":False})
    assert "недоступен" in flow.run(handler,op="ai",arg="1")[1]
    # A fresh worker's idempotency journal must not authorize duplicate egress.
    handler=partial(handle_sales_pipeline,lead_idempotency_path=str(tmp_path/"replacement.jsonl"))
    assert "Повтор автоматически не отправляется" in flow.run(handler,op="ai",arg="1")[1]
    assert len(calls)==1
    flow.env.decision.correlation_id="message2"
    flow.run(handler,op="inbound",arg="Подскажите время",user_id="customer")
    assert "недоступен" in flow.run(handler,op="ai",arg="1")[1]
    assert len(calls)==2

@pytest.mark.parametrize("change", ["new_inbound", "consent_cycle", "stage_changed", "optout"])
def test_ai_response_is_not_attached_to_a_stale_customer_conversation(flow, monkeypatch, tmp_path, change):
    from application.business_flows.projection import flow_payloads
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai.jsonl"))
    flow.env.decision.correlation_id = "original-message"
    flow.run(handler, op="inbound", arg="Хочу записаться", user_id="customer")
    calls = []

    def llm(**kw):
        calls.append(kw)
        if change == "new_inbound":
            flow.env.decision.correlation_id = "later-message"
            flow.run(handler, op="inbound", arg="Мне больше не нужно", user_id="customer")
        elif change == "consent_cycle":
            flow.run(handle_business_admin, op="setting", arg="sales_ai = off")
            flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
        elif change == "optout":
            flow.run(handler, op="optout", arg="1 | подтвердить")
        else:
            flow.run(handler, op="event", arg="1 need")
        return {"ok": True, "text": json.dumps(GOOD)}

    flow.effects.marketing_llm_complete = llm
    _, response = flow.run(handler, op="ai", arg="1")
    assert len(calls) == 1
    assert "устарел" in response and "не отправлен клиенту" not in response
    facts = flow_payloads(flow.store, tenant_id="t1", event_type="sales_pipeline@v1")
    assert not any(p.get("step") == "lead_note" and p.get("ai_draft_reply") for p in facts)
    assert flow.effects.sent[-1].get("track_payload") is None


def test_ai_review_button_is_tied_to_current_consent_and_customer_message(flow, monkeypatch, tmp_path):
    from application.business_flows.projection import flow_payloads
    from core.policies.telegram.router import handle
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai-review.jsonl"))
    flow.effects.marketing_llm_complete = lambda **kw: {"ok": True, "text": json.dumps(GOOD)}
    flow.env.decision.correlation_id = "msg-first"
    flow.run(handler, op="inbound", arg="Хочу записаться", user_id="customer")
    flow.run(handler, op="ai", arg="1")
    markup = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    button = next(b["callback_data"] for row in markup for b in row if b["callback_data"].endswith(":need"))

    def click(callback):
        ctx = make_ctx(user_id="u1", tenant="t1", roles=["owner"], product={"product_id":"organization_platform"},
                       callback_data=callback, callback_query_id="review")
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "business_ops_summary@v1"
        return flow.run(handle_business_ops_summary, **payload)[1]

    flow.env.decision.correlation_id = "msg-next"
    flow.run(handler, op="inbound", arg="Уже не хочу записываться", user_id="customer")
    assert "устарел" in click(button)
    assert not any(p.get("step") == "lead_event" for p in flow_payloads(flow.store, tenant_id="t1",
                                                                      event_type="sales_pipeline@v1"))
    flow.run(handler, op="ai", arg="1")
    new_markup = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    fresh = next(b["callback_data"] for row in new_markup for b in row if b["callback_data"].endswith(":need"))
    assert fresh != button and len(fresh.encode()) <= 64
    assert "устарел" in click(fresh[:-4] + "paid")
    click(fresh)
    assert len([p for p in flow_payloads(flow.store, tenant_id="t1", event_type="sales_pipeline@v1")
                if p.get("step") == "lead_event" and p.get("event") == "need"]) == 1
    assert "устарел" in click(fresh)


def test_review_does_not_restore_after_consent_is_disabled_and_enabled(flow, monkeypatch, tmp_path):
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai-cached.jsonl"))
    flow.env.decision.correlation_id = "consented"
    flow.run(handler, op="inbound", arg="Хочу записаться", user_id="customer")
    calls = []
    flow.effects.marketing_llm_complete = lambda **kw: (calls.append(kw) or {"ok": True, "text": json.dumps(GOOD)})
    flow.run(handler, op="ai", arg="1")
    button = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                  for b in row if b["callback_data"].endswith(":need"))
    flow.run(handle_business_admin, op="setting", arg="sales_ai = off")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    assert "устарел" in flow.run(handle_business_ops_summary, op="cockpit", arg=button)[1]
    result = flow.run(handler, op="ai", arg="1")[1]
    assert "уже сохранённый черновик" not in result and "Повтор автоматически не отправляется" in result
    assert len(calls) == 1


def test_inflight_ai_disclosure_is_denied_after_owner_role_revocation(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business
    _open_business(flow, "a")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id="a")
    flow.run(handle_sales_pipeline, op="add", arg="Клиент | сайт", business_id="a")

    def grant(enabled):
        flow.store.events.append({"tenant_id":"t1","user_id":"u1","timestamp_ms":len(flow.store.events),
                                  "event_type":"admin_role_set","payload":{"target_user_id":"employee",
                                  "role":"owner","business_id":"a","enabled":enabled}})

    grant(True)
    def llm(**kw):
        grant(False)
        return {"ok": True, "text": json.dumps(GOOD)}
    flow.effects.marketing_llm_complete = llm
    before = len(flow.effects.sent)
    out, _ = flow.run(handle_sales_pipeline, user_id="employee", op="ai",
                      arg="1 | Нужен звонок", business_id="a")
    assert out == {"ok": False, "reason": "sales_ai_access_revoked"}
    assert len(flow.effects.sent) == before


def test_newer_ai_review_replaces_earlier_suggestion_for_same_open_lead(flow, monkeypatch):
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    calls = _setup(flow, monkeypatch, json.dumps(GOOD), provider="gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    flow.run(handle_sales_pipeline, op="event", arg="1 contact")
    def draft(text):
        flow.run(handle_sales_pipeline, op="ai", arg="1 | "+text)
        return next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                    for b in row if b["callback_data"].endswith(":need"))
    old, fresh = draft("Хочу записаться"), draft("Нужна консультация")
    assert len(calls) == 2 and old != fresh
    assert "устарел" in flow.run(handle_business_ops_summary, op="cockpit", arg=old)[1]
    result = flow.run(handle_business_ops_summary, op="cockpit", arg=fresh)[1]
    assert "потребность ясна" in result


def test_ai_review_reference_cannot_cross_business_even_for_dual_owner(flow, monkeypatch):
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    from tests.unit.business_flows.test_brand_discovery import _open_business
    _open_business(flow, "a")
    _open_business(flow, "b")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.effects.marketing_llm_complete = lambda **kw: {"ok": True, "text": json.dumps(GOOD)}
    for scope in ("a", "b"):
        flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id=scope)
        flow.run(handle_sales_pipeline, op="add", arg="Анна | сайт", business_id=scope)
        flow.run(handle_sales_pipeline, op="event", arg="1 contact", business_id=scope)
    flow.run(handle_sales_pipeline, op="ai", arg="1 | Нужен звонок", business_id="a")
    button = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                  for b in row if b["callback_data"].endswith(":need"))
    assert "устарел" in flow.run(handle_business_ops_summary, op="cockpit", arg=button, business_id="b")[1]
    assert "потребность ясна" in flow.run(handle_business_ops_summary, op="cockpit", arg=button, business_id="a")[1]


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_ingress_consent_receipt_and_reopened_owner_review(flow, monkeypatch, tmp_path, channel):
    from application.business_flows.projection import flow_payloads
    from tests.unit.business_flows.test_brand_discovery import _open_business
    _open_business(flow, "a")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    calls = []
    flow.effects.marketing_llm_complete = lambda **kw: (calls.append(kw) or {"ok": True, "text": json.dumps(GOOD)})
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai.jsonl"))
    def settings(change):
        flow.run(handle_business_admin, op="setting", arg=change, business_id="a")
    def message(event, text):
        flow.env.decision.correlation_id = event
        handler({"tenant_id":"t1", "business_id":"a", "user_id":"customer", "channel":channel,
                 "provider_account_id":"managed", "chat_id":"customer", "op":"inbound", "arg":text},
                flow.effects, flow.env, event_store=flow.store)
        return flow_payloads(flow.store, tenant_id="t1", event_type="sales_pipeline@v1", business_id="a")[-1]
    def draft(lead):
        return flow.run(handler, op="ai", arg=lead, business_id="a")[1]

    settings("sales_ai = on")
    old = message("1", "Старый приватный текст")
    settings("sales_ai = off")
    settings("sales_ai = on")
    assert "разрешением" in draft(old["lead_id"])
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    no_provider = message("2", "Не хранится для внешнего провайдера")
    assert "note" not in no_provider and "ai_capture_context" not in no_provider
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    settings("sales_ai_mode = no_cloud")
    no_cloud = message("3", "Не хранится в режиме no_cloud")
    assert "note" not in no_cloud
    settings("sales_ai_mode = redacted")
    assert "разрешением" in draft(old["lead_id"])
    fresh = message("4", "Нужна запись, contact@example.org")
    monkeypatch.setenv("LLM_PROVIDER", "yandexgpt")
    assert "разрешением" in draft(fresh["lead_id"])
    assert calls == []
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    assert "не отправлен клиенту" in draft(fresh["lead_id"])
    def review():
        return next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                    for b in row if b["callback_data"].endswith(":need"))
    token = review()
    assert "уже сохранённый" in draft(fresh["lead_id"]) and review() == token
    assert len(calls) == 1 and "contact@example.org" not in calls[0]["user"]
    assert flow.effects.sent[-1].get("track_payload") is None


def test_owner_triage_persists_pending_and_uncertain_source_without_new_call(flow, monkeypatch, tmp_path):
    from application.business_flows.projection import flow_payloads
    from runtime.handler_impl.domains import business_flow_ops as ops
    from tests.unit.business_flows.test_brand_discovery import _open_business

    _open_business(flow, "a")
    _open_business(flow, "b")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai.jsonl"))
    for scope in ("a", "b"):
        flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id=scope)
        flow.env.decision.correlation_id = "same-message"
        flow.run(handler, op="inbound", arg="Нужно записаться", user_id="same-user", name=scope,
                 business_id=scope)
    def facts(scope):
        return flow_payloads(flow.store, tenant_id="t1", event_type="sales_pipeline@v1", business_id=scope)
    def cockpit(scope, lead=""):
        monkeypatch.setattr(ops, "current_execution_business_id", lambda: scope)
        return flow.run(ops.handle_business_ops_summary, op="cockpit",
                        arg=f"cpm:sales-lead:{lead}" if lead else "cpm:sales", business_id=scope)[1]
    lead = facts("a")[0]["lead_id"]
    assert "ждёт Вашего решения" in cockpit("a", lead)
    assert "ждёт Вашего решения" in cockpit("a")
    assert len(facts("a")) == 1
    calls = []
    def llm(**kwargs):
        assert facts("a")[-1]["step"] == "ai_triage_attempt"
        assert facts("a")[-1]["ai_source_digest"]
        assert "note" not in facts("a")[-1]
        assert len(facts("b")) == 1
        calls.append(kwargs)
        return {"ok":False}
    flow.effects.marketing_llm_complete = llm
    assert "автоматического повтора не будет" in flow.run(handler, op="ai", arg=lead, business_id="a")[1]
    assert "требуется сверка" in cockpit("a", lead)
    assert "ждёт Вашего решения" in cockpit("b")
    monkeypatch.setattr(ops, "current_execution_business_id", lambda: "a")
    assert "Повтор автоматически не отправляется" in flow.run(handler, op="ai", arg=lead, business_id="a")[1]
    assert len(calls) == 1
    flow.run(handle_business_admin, op="setting", arg="sales_ai = off", business_id="a")
    assert "Входящие сообщения для ИИ" not in cockpit("a")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id="a")
    assert "Входящие сообщения для ИИ" not in cockpit("a")
    flow.env.decision.correlation_id = "new-message"
    flow.run(handler, op="inbound", arg="Нужна новая запись", user_id="same-user", business_id="a")
    def success(**kwargs):
        calls.append(kwargs)
        return {"ok":True,"text":json.dumps(GOOD)}
    flow.effects.marketing_llm_complete = success
    assert "ждёт Вашего решения" in cockpit("a", lead)
    delivery = flow.effects.send_message
    def unavailable(**kw):
        assert kw.get("track_payload") is None
        return {"ok": False, "reason": "transport_unavailable"}
    flow.effects.send_message = unavailable
    handler({"tenant_id":"t1","business_id":"a","user_id":"u1","op":"ai","arg":lead},
            flow.effects, flow.env, event_store=flow.store)
    flow.effects.send_message = delivery
    assert "черновик сохранён" in cockpit("a", lead)
    assert "уже сохранённый" in flow.run(handler, op="ai", arg=lead, business_id="a")[1]
    assert len(calls) == 2


def test_ai_inference_never_starts_when_pending_attempt_is_not_durable(flow, monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai.jsonl"))
    flow.env.decision.correlation_id = "message1"
    flow.run(handler, op="inbound", arg="Хочу записаться", user_id="customer")
    calls = []
    flow.effects.marketing_llm_complete = lambda **kw: calls.append(kw)
    flow.effects.track_event = lambda **kw: {"ok":True}  # synthetic acceptance without durable readback
    assert "не запущен" in flow.run(handler, op="ai", arg="1")[1]
    assert "Повтор автоматически не отправляется" in flow.run(handler, op="ai", arg="1")[1]
    assert calls == []


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_optout_blocks_retained_and_manual_drafts_and_revokes_review(flow, monkeypatch, tmp_path, channel):
    from application.business_flows import cockpit_sales, sales
    from application.business_flows.projection import flow_payloads
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    from tests.unit.business_flows.test_brand_discovery import _open_business

    _open_business(flow, "a")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    calls = []
    flow.effects.marketing_llm_complete = lambda **kw: (calls.append(kw) or {"ok": True, "text": json.dumps(GOOD)})
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id="a")
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai.jsonl"))
    def facts():
        return flow_payloads(flow.store, tenant_id="t1", business_id="a", event_type="sales_pipeline@v1")
    def inbound(event):
        flow.env.decision.correlation_id = event
        handler({"tenant_id":"t1", "business_id":"a", "user_id":"customer", "channel":channel,
                 "provider_account_id":"managed", "chat_id":"customer", "op":"inbound", "arg":"Нужна запись"},
                flow.effects, flow.env, event_store=flow.store)
        return facts()[-1]
    lead_id = inbound("first")["lead_id"]
    flow.run(handler, op="ai", arg=lead_id, business_id="a")
    button = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                  for b in row if b["callback_data"].endswith(":need"))
    assert "Черновик" in flow.run(handler, op="card", arg=lead_id, business_id="a")[1]
    flow.run(handler, op="note", arg=f"{lead_id} | заметка владельца", business_id="a")
    flow.run(handler, op="optout", arg=f"{lead_id} | подтвердить", business_id="a")
    assert "устарел" in flow.run(handle_business_ops_summary, op="cockpit", arg=button, business_id="a")[1]
    assert "отказался" in flow.run(handler, op="ai", arg=lead_id, business_id="a")[1]
    assert "отказался" in flow.run(handler, op="ai", arg=f"{lead_id} | новый текст", business_id="a")[1]
    current = inbound("next")
    assert "note" not in current and "ai_capture_context" not in current
    card = flow.run(handler, op="card", arg=lead_id, business_id="a")[1]
    assert "заметка владельца" in card and "Черновик" not in card and "Нужна запись" not in card
    st = sales.replay(facts())
    assert st.leads[lead_id].followup_suppressed
    _, buttons = cockpit_sales.screen("sales-lead", (lead_id,), st, now_ms=NOW)
    assert not any("sales:do:ai" in callback for row in buttons for _, callback in row)
    assert len(calls) == 1


def test_same_native_delivery_route_alias_optout_invalidates_current_ai_context(flow, monkeypatch, tmp_path):
    from application.business_flows.projection import flow_payloads
    from application.business_flows.sales_inbound import record_message
    from tests.unit.business_flows.test_brand_discovery import _open_business
    _open_business(flow, "a")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on", business_id="a")
    consent = flow_payloads(flow.store, tenant_id="t1", event_type="business_admin@v1")
    lead_ids = []
    for key in ("first", "second"):
        inbound = record_message([], channel="vk", subject="customer", name="Клиент", source_ref="account-1",
            event_id=key, text="Пожалуйста, запишите", ai_allowed=True,
            opportunity_key=key, provider_account_id="91", conversation_ref="customer")
        inbound.update(tenant_id="t1", business_id="a", ai_capture_context=sa.capture_context(consent, "a", "gigachat"))
        flow.effects.track_event(event_type="sales_pipeline@v1", payload=inbound, user_id="customer")
        lead_ids.append(inbound["lead_id"])
    calls = []
    flow.effects.marketing_llm_complete = lambda **kw: (calls.append(kw) or {"ok": True, "text": json.dumps(GOOD)})
    handler = partial(handle_sales_pipeline, lead_idempotency_path=str(tmp_path / "ai.jsonl"))
    assert "не отправлен клиенту" in flow.run(handler, op="ai", arg=lead_ids[1], business_id="a")[1]
    flow.run(handler, op="optout", arg=f"{lead_ids[0]} | подтвердить", business_id="a")
    assert "отказался" in flow.run(handler, op="ai", arg=lead_ids[1], business_id="a")[1]
    assert "Черновик" not in flow.run(handler, op="card", arg=lead_ids[1], business_id="a")[1]
    assert len(calls) == 1


def test_sales_ai_same_brand_target_change_requires_new_consent_and_revocation_survives_failed_ack(flow, monkeypatch):
    monkeypatch.setenv("MARKETING_LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("GIGACHAT_BASE_URL", "https://gigachat.devices.sberbank.ru/api/v1")
    calls = _setup(flow, monkeypatch, json.dumps(GOOD), provider="gigachat")
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    _, consent = sa.read_snapshot(flow.store, "t1", None)
    old = sa.capture_context(consent, None, "gigachat")
    assert old and sa.consent_target(consent, None) == sa.provider_target("gigachat")
    assert "не отправлен клиенту" in flow.run(handle_sales_pipeline, op="ai", arg="1 | Привет")[1]
    assert len(calls) == 1 and calls[0]["expected_target"] == sa.provider_target("gigachat")
    monkeypatch.setenv("GIGACHAT_BASE_URL", "https://other.sberbank.ru/api/v1")
    assert not sa.capture_context(consent, None, "gigachat")
    assert "Повторно включите" in flow.run(handle_sales_pipeline, op="ai", arg="1 | Привет")[1]
    assert len(calls) == 1
    flow.env.decision.decision_id = "new-explicit-consent"
    flow.run(handle_business_admin, op="setting", arg="sales_ai = on")
    _, consent = sa.read_snapshot(flow.store, "t1", None)
    assert (new := sa.capture_context(consent, None, "gigachat")) and new != old
    assert "не отправлен клиенту" in flow.run(handle_sales_pipeline, op="ai", arg="1 | Привет")[1]
    assert len(calls) == 2 and calls[-1]["expected_target"] != calls[0]["expected_target"]
    assert not sa.capture_context([{"step":"setting_set","key":"sales_ai","value":"on"}], None, "gigachat")
    def failed_ack(**kwargs):
        assert kwargs["track_event_type"] is None
        return {"ok": False, "reason": "synthetic_transport_unavailable"}
    monkeypatch.setattr(flow.effects, "send_message", failed_ack)
    flow.env.decision.decision_id = "explicit-revoke"
    result = handle_business_admin({"tenant_id":"t1","user_id":"u1","op":"setting","arg":"sales_ai = off"}, flow.effects, flow.env, event_store=flow.store)
    assert not result["ok"]
    _, consent = sa.read_snapshot(flow.store, "t1", None)
    assert sa.scoped_settings(consent, None)["sales_ai"] == "off"
    assert not sa.capture_context(consent, None, "gigachat")
    assert len(calls) == 2
