from __future__ import annotations

from functools import partial
from types import SimpleNamespace

import pytest

from contracts.customer import CustomerIdentityConflict
from runtime._internal.effects_domains.crm_projection import CrmProjectionEffectsMixin
from runtime.handler_impl.domains.business_flow_ops import handle_event_series

NOW = 1_800_000_000_000  # 2027-01-15


def _run(flow, op, arg):
    return flow.run(partial(handle_event_series, now_ms=NOW), op=op, arg=arg)[1]


def _slug(flow):
    return next(e["payload"]["slug"] for e in flow.store.events if e["payload"].get("step") == "pub_event_created")


def test_register_bind_links_verify(flow) -> None:
    calls = []

    def crm(**kw):
        calls.append(kw)
        return {"ok": True, "customer_id": "cus_1"}

    flow.effects.ensure_customer_identity = crm
    assert "Опубликовано" in _run(flow, "pub_create", "Вебинар | 2027-02-01 19:00 | Europe/Moscow")
    slug = _slug(flow)
    assert "Клиент привязан" in _run(flow, "pub_register", f"{slug} | Анна | anna@example.com")
    assert calls[0]["channel"] == "email" and calls[0]["decision_id"] == "d"
    assert "уже зарегистрированы" in _run(flow, "pub_register", f"{slug} | Анна | anna@example.com")
    text = _run(flow, "pub_links", slug)
    token = text.split("/event_verify ")[1].split()[0]
    assert "напоминания" in _run(flow, "pub_verify", token)
    assert "Ошибка" in _run(flow, "pub_verify", token) or "⚠" in _run(flow, "pub_verify", token)


def test_crm_unavailable_keeps_registration_and_blocks_links(flow) -> None:
    flow.effects.ensure_customer_identity = lambda **kw: {"ok": False, "reason": "crm_unavailable"}
    _run(flow, "pub_create", "Вебинар | 2027-02-01 19:00 | Europe/Moscow")
    slug = _slug(flow)
    assert "crm_unavailable" in _run(flow, "pub_register", f"{slug} | Анна | anna@example.com")
    assert any(e["payload"].get("step") == "pub_registration" for e in flow.store.events)
    assert "привязанной" in _run(flow, "pub_links", slug)


class _Log:
    def __init__(self):
        self.ev = []

    def emit(self, **kw):
        self.ev.append(kw)


class _Fx(CrmProjectionEffectsMixin):
    def __init__(self, reg):
        self.event_log, self.customer_registry = _Log(), reg


def _call(fx, **kw):
    return fx.ensure_customer_identity(decision_id="d", correlation_id="c", tenant_id="t", business_id="b",
                                       channel=kw.pop("channel", "email"), external_subject="a@x.ru", **kw)


def test_effect_requires_executor_and_handles_registry(monkeypatch) -> None:
    import runtime._internal.effects_domains.crm_projection as m
    monkeypatch.setattr(m, "assert_called_from_executor", lambda: None)
    assert _call(_Fx(None)) == {"ok": False, "reason": "crm_unavailable"}
    reg = SimpleNamespace(ensure_customer_identity=lambda **kw: SimpleNamespace(customer=SimpleNamespace(customer_id="c9")))
    fx = _Fx(reg)
    assert _call(fx) == {"ok": True, "customer_id": "c9"} and fx.event_log.ev[0]["event_type"] == "crm_identity_projected"

    def conflict(**kw):
        raise CustomerIdentityConflict("x")
    assert _call(_Fx(SimpleNamespace(attach_identity=conflict)), customer_id="c9")["reason"] == "identity_conflict"
    with pytest.raises(ValueError):
        _call(fx, channel="telegram")


def test_effect_blocked_outside_executor() -> None:
    with pytest.raises(Exception):
        _call(_Fx(None))


def test_ad_creatives_advisory_text() -> None:
    from runtime.handler_impl.domains.business_catalog_ops import _creatives_text

    text = _creatives_text("bookings ; A:j1:5000:200:60:10 ; B:j2:5000:200:10:2")
    assert "ready" in text and "Лидер: A" in text and "A 50%→60%" in text and "бюджет не меняется" in text
    assert "insufficient_data" in _creatives_text("A:j1:5000:5:1:0 ; B:j2:5000:5:1:0")
    with pytest.raises(ValueError):
        _creatives_text("A:j1")


def test_event_live_snapshot_lists_session_rooms(flow) -> None:
    from application.business_flows import event_owner_flow as eo

    _run(flow, "pub_create", "Вебинар | 2027-02-01 19:00 | Europe/Moscow")
    slug = _slug(flow)
    text = _run(flow, "pub_live", slug)
    assert "Вебинар" in text and "01.02.2027 19:00" in text and "ссылка не задана" in text
    payloads = [e["payload"] for e in flow.store.events]
    ev_id = payloads[0]["event_id"]
    two = [{"starts_at": "2027-02-01T16:00:00+00:00", "join_url": "https://telemost.yandex.ru/j/1",
            "provider_key": "telemost"},
           {"starts_at": "2027-02-02T16:00:00+00:00", "join_url": None}]
    snap = eo.live_snapshot([*payloads, {"step": "pub_event_sessions", "event_id": ev_id, "sessions": two}], slug)
    assert [s["join_ready"] for s in snap["sessions"]] == [True, False]
    assert snap["sessions"][1]["local_start"] == "02.02.2027 19:00" and snap["sessions"][1]["provider_key"] == "pending"


# ---- photo / e-mail / visual-asset ops (media_op): facts only, sends are flagged executor effects ----
def _facts(flow, step):
    return [e["payload"] for e in flow.store.events if e["payload"].get("step") == step]


def test_asset_set_show_replace_queues_cleanup(flow) -> None:
    assert "Визуал сохранён (ревизия 1)" in _run(flow, "asset_set", "e1 | warmup | k1 | image | https://cdn.example.org/a.png")
    assert "ревизия 1" in _run(flow, "asset_show", "e1 | warmup | k1")
    assert "ревизия 2" in _run(flow, "asset_set", "e1 | warmup | k1 | image | https://cdn.example.org/b.png")
    assert _facts(flow, "batch")[0]["facts"][1] == {"step": "media_cleanup_queued", "reference": "https://cdn.example.org/a.png",
                                                    "reason": "superseded_event_content_asset"}
    assert "ревизия 2" in _run(flow, "asset_show", "e1 | warmup | k1")  # batch facts replay
    assert "Не получилось" in _run(flow, "asset_set", "e1 | nope | k1 | image | https://cdn.example.org/a.png")
    assert "Не получилось" in _run(flow, "asset_set", "e1 | warmup | k1 | gif | https://cdn.example.org/a.png")


def test_asset_send_is_dry_run_without_flag_and_executor_call_with_flag(flow, monkeypatch) -> None:
    calls = []
    flow.effects.send_photo = lambda **kw: calls.append(kw) or {"ok": True, "status": "dry_run"}
    _run(flow, "asset_set", "e1 | warmup | k1 | image | https://cdn.example.org/a.png")
    assert "ничего не ушло" in _run(flow, "asset_send", "e1 | warmup | k1")
    assert calls[0]["path"] == "https://cdn.example.org/a.png" and calls[0]["user_id"] == "u1" and calls[0]["decision_id"] == "d"
    flow.effects.send_photo = lambda **kw: {"ok": True, "status": "sent"}
    assert "отправлено" in _run(flow, "asset_send", "e1 | warmup | k1")
    flow.effects.send_photo = lambda **kw: {"ok": False, "reason": "TELEGRAM_BOT_TOKEN_MISSING"}
    assert "не отправлено" in _run(flow, "asset_send", "e1 | warmup | k1")
    assert "Не получилось" in _run(flow, "asset_send", "e1 | warmup | nokey")
    _run(flow, "asset_set", "e1 | warmup | kv | video | file_id_of_a_clip")
    assert "Пришлите ролик" in _run(flow, "asset_send", "e1 | warmup | kv")


def test_asset_send_without_photo_effect_is_closed(flow) -> None:
    _run(flow, "asset_set", "e1 | warmup | k1 | image | https://cdn.example.org/a.png")
    assert "недоступна" in _run(flow, "asset_send", "e1 | warmup | k1")


def test_stage_visual_prepares_one_receipt_and_gen_lifecycle(flow) -> None:
    assert "только текст" in _run(flow, "stage_visual", "e1 | warmup | m1 | Вебинар | Приходите на вебинар")
    assert "видео выключено" in _run(flow, "content_mode", "e1 | warmup | text_with_video")
    assert "Не получилось" in _run(flow, "content_mode", "e1 | bad | text_with_image")
    assert "text_with_image" in _run(flow, "content_mode", "e1 | warmup | text_with_image")
    out = _run(flow, "stage_visual", "e1 | warmup | m1 | Вебинар | Приходите на вебинар")
    assert "НЕ запускалась" in out
    rid = out.split("Заявка ")[1].split()[0]
    assert rid in _run(flow, "gen", "show")
    _run(flow, "stage_visual", "e1 | warmup | m1 | Вебинар | Приходите на вебинар")  # identical request: idempotent
    assert len(_facts(flow, "gen_prepared")) == 1
    assert "Без изменений" in _run(flow, "gen", f"abandon {rid}")  # only a finished result can be discarded
    calls = []
    flow.effects.generate_visual_creative = lambda **kw: calls.append(kw) or {"ok": True, "job": {"id": "job_1", "status": "succeeded"}}
    assert "job_1" in _run(flow, "gen", f"submit {rid}")
    assert calls[0]["kind"] == "image" and calls[0]["decision_id"] == "d" and len(calls) == 1
    assert "повторная отправка не делается" in _run(flow, "gen", f"submit {rid}") and len(calls) == 1
    assert "succeeded" in _run(flow, "gen", "show")
    assert "Готово" in _run(flow, "gen", f"abandon {rid}")
    assert "Активной заявки на изображение нет" in _run(flow, "gen", "show")
    assert "Не получилось" in _run(flow, "gen", "frobnicate " + rid)


def test_email_connection_flag_gates_probe_and_send(flow, monkeypatch) -> None:
    out = _run(flow, "email_connect", "Owner@Example.ru | smtp.example.ru | 465 | env:SMTP_USER | env:SMTP_PASS | ssl")
    cid = out.split("Подключение ")[1].split()[0]
    assert "ожидает проверки" in out and "env:SMTP_PASS" in str(flow.store.events)  # only the reference is stored
    assert "Не получилось" in _run(flow, "email_connect", "a@b.ru | h | 465 | plain-user | plain-pass")  # raw secrets refused
    monkeypatch.delenv("BAI_EMAIL_EFFECTS_ENABLED", raising=False)
    probes = []
    flow.effects.email_smtp_probe = lambda **kw: probes.append(kw) or {"ok": True}
    assert "выключена" in _run(flow, "email_verify", cid) and probes == []
    monkeypatch.setenv("BAI_EMAIL_EFFECTS_ENABLED", "1")
    assert "активно" in _run(flow, "email_verify", cid) and probes[0]["connection_id"] == cid
    assert _facts(flow, "email_conn_active")
    # sending: flag off -> only a dry-run fact; flag on -> one letter through the business's own mailbox
    monkeypatch.delenv("BAI_EMAIL_EFFECTS_ENABLED")
    mail = []
    flow.effects.email_smtp_send = lambda **kw: mail.append(kw) or {"ok": True}
    assert "записано, но не отправлено" in _run(flow, "email_test", f"{cid} | a@x.ru | Тема | Текст")
    assert mail == []
    assert _facts(flow, "email_dry_run")[0]["to"] == "a@x.ru"
    monkeypatch.setenv("BAI_EMAIL_EFFECTS_ENABLED", "1")
    assert "передано исполнителю" in _run(flow, "email_test", f"{cid} | a@x.ru | Тема | Текст")
    assert (mail[0]["subject"], mail[0]["recipient"], mail[0]["sender_email"], mail[0]["host"]) == ("Тема", "a@x.ru", "owner@example.ru", "smtp.example.ru")
    assert _facts(flow, "email_sent")


def test_email_probe_rejection_keeps_connection_pending(flow, monkeypatch) -> None:
    out = _run(flow, "email_connect", "o@example.ru | smtp.example.ru | 587 | env:U | vault:P | starttls")
    cid = out.split("Подключение ")[1].split()[0]
    monkeypatch.setenv("BAI_EMAIL_EFFECTS_ENABLED", "1")
    flow.effects.email_smtp_probe = lambda **kw: {"ok": False}
    assert "Не получилось" in _run(flow, "email_verify", cid)
    assert not _facts(flow, "email_conn_active")
    assert "Не получилось" in _run(flow, "email_test", f"{cid} | a@x.ru | T | X")  # pending: no sending


def test_adproject_lifecycle_and_render_expiry(flow) -> None:
    from application.business_flows import ad_proposals as ap

    flow.effects.send_message(tenant_id="t1", user_id="u1", text="x", track_event_type="business_admin@v1",
                              track_payload=ap.draft("Заголовок | Текст | https://x.ru"))
    draft_id = _facts_any(flow, "ad_drafted")["draft_id"]
    out = _run(flow, "adproject", f"create {draft_id} | image | Скидка | Только сегодня")
    pid = out.split("Проект ")[1].split(":")[0]
    assert "r1" in out
    assert "r2" in _run(flow, "adproject", f"edit {pid} | Новая скидка")
    assert pid in _run(flow, "adproject", f"show {pid}")
    assert "Не получилось" in _run(flow, "adproject", "create nodraft | image | A | B")
    assert "Не получилось" in _run(flow, "adproject", f"render {pid}")  # no source bound yet
    _run(flow, "adproject", f"bind {pid} | job1")
    job = {"id": "job1", "scope_id": "t1", "status": "succeeded", "asset_ready": True, "kind": "image"}
    flow.effects.poll_visual_creative = lambda **kw: {"ok": True, "job": dict(job)}
    assert "Источник готов" in _run(flow, "adproject", f"render {pid}")
    job["asset_ready"] = False
    assert "устарел" in _run(flow, "adproject", f"render {pid}")
    assert any(f.get("step") == "eap_set" for f in _facts(flow, "batch") + _facts(flow, "eap_set"))
    assert "source_expired" in _run(flow, "adproject", f"show {pid}")
    job["asset_ready"] = True
    assert "Не получилось" in _run(flow, "adproject", f"render {pid}")  # expired source cannot render
    assert "r" in _run(flow, "adproject", f"new_source {pid}")


def _facts_any(flow, step):
    return next(e["payload"] for e in flow.store.events if e["payload"].get("step") == step)


def test_gen_submit_unconfirmed_gateway_blocks_blind_resubmit(flow) -> None:
    _run(flow, "content_mode", "e1 | warmup | text_with_image")
    rid = _run(flow, "stage_visual", "e1 | warmup | m1 | Вебинар | Текст").split("Заявка ")[1].split()[0]

    def boom(**kw):
        raise TimeoutError("gateway timeout")

    flow.effects.generate_visual_creative = boom
    assert "повтор запрещён" in _run(flow, "gen", f"submit {rid}")
    flow.effects.generate_visual_creative = lambda **kw: pytest.fail("must not resubmit after an unknown outcome")
    assert "повторная отправка не делается" in _run(flow, "gen", f"submit {rid}")


def test_visual_style_clear_via_command(flow) -> None:
    assert "не был задан" in _run(flow, "visual", "Вебинар | style | clear")
    _run(flow, "visual", "Вебинар | style | minimal")
    assert "сброшен" in _run(flow, "visual", "Вебинар | style | clear")
    assert "не был задан" in _run(flow, "visual", "Вебинар | style | clear")


# --- real ad spend / business retirement / video: all OFF by default, fakes only, never a real call ---
class _AdFx:
    """Fake of the executor effect ad_provider_action: dry run until `live`, records every call."""

    def __init__(self):
        self.live, self.calls = False, []

    def __call__(self, **kw):
        self.calls.append(kw)
        if not self.live:
            return {"ok": True, "status": "dry_run", "action": kw["action"]}
        if kw["action"] == "read_budget":
            return {"ok": True, "status": "done", "result": {
                "external_account_id": "acc1", "external_campaign_id": "camp1", "currency": "RUB",
                "available_budget_minor": 1_000_000, "spent_today_minor": 0, "strategy": "", "report_date": "2027-01-15",
                "minimum_weekly_micros": 1_000_000, "launch_eligible": True}}
        return {"ok": True, "status": "done", "result": {"applied": kw["action"]}}


def _spend_env(monkeypatch, *flags):
    monkeypatch.setenv("YANDEX_DIRECT_REPORT_TIMEZONE", "Europe/Moscow")
    monkeypatch.setenv("BAI_AD_SPEND_CEILING_MINOR", "500000")
    for f in flags:
        monkeypatch.setenv(f, "1")


def test_ad_spend_is_dry_run_and_never_mutates_when_flags_are_off(flow, monkeypatch) -> None:
    _spend_env(monkeypatch)
    fx = flow.effects.ad_provider_action = _AdFx()
    assert "Не получилось" in _run(flow, "spend_prepare", "c1 | acc1 | camp1 | 100000 | 20000 | 5")
    assert [c["action"] for c in fx.calls] == ["read_budget"]  # a read only, answered as a dry run
    assert not any(e["payload"].get("step", "").startswith("ad_spend") for e in flow.store.events)
    assert "Пока нет" in _run(flow, "spend_status", "")


def test_ad_spend_full_lifecycle_needs_consent_flags_and_is_idempotent(flow, monkeypatch) -> None:
    _spend_env(monkeypatch, "BAI_AD_SPEND_PROVIDER_ENABLED")
    fx = flow.effects.ad_provider_action = _AdFx()
    fx.live = True
    out = _run(flow, "spend_prepare", "c1 | acc1 | camp1 | 100000 | 20000 | 5")
    aid, prefix = out.split("/ad_spend_consent ")[1].split(" | ")
    assert "Деньги НЕ потрачены" in out and not [c for c in fx.calls if c["action"] != "read_budget"]
    assert "Не получилось" in _run(flow, "spend_launch", aid)  # no consent yet
    assert "не совпал" in _run(flow, "spend_consent", f"{aid} | {'0' * 16}")
    assert "Согласие записано" in _run(flow, "spend_consent", f"{aid} | {prefix.strip()}")
    assert "выключен" in _run(flow, "spend_launch", aid)  # mutations flag still off: dry-run fact only
    assert not [c for c in fx.calls if c["action"] != "read_budget"]
    monkeypatch.setenv("BAI_AD_SPEND_MUTATIONS_ENABLED", "1")
    out = _run(flow, "spend_launch", aid)
    assert "очередь" in out
    mut = [c for c in fx.calls if c["action"] != "read_budget"]
    assert [c["action"] for c in mut] == ["configure_budget", "moderate_ad"]
    assert len({c["idempotency_key"] for c in mut}) == 2 and all(c["idempotency_key"] for c in mut)
    assert mut[0]["params"]["hard_cap_minor"] == 100000 and mut[0]["params"]["daily_cap_minor"] == 20000
    assert "Не получилось" in _run(flow, "spend_launch", aid)  # a second launch never double-spends
    assert len([c for c in fx.calls if c["action"] == "configure_budget"]) == 1
    assert "active" in _run(flow, "spend_status", "")
    assert "отозвано" in _run(flow, "spend_stop", aid)
    assert "suspend_ad" in [c["action"] for c in fx.calls]
    assert "уже отозвано" in _run(flow, "spend_stop", aid)


def test_ad_spend_ceiling_refuses_oversized_caps_before_any_provider_call(flow, monkeypatch) -> None:
    _spend_env(monkeypatch, "BAI_AD_SPEND_PROVIDER_ENABLED")
    fx = flow.effects.ad_provider_action = _AdFx()
    assert "Не получилось" in _run(flow, "spend_prepare", "c1 | acc1 | camp1 | 900000 | 20000 | 5")
    monkeypatch.delenv("BAI_AD_SPEND_CEILING_MINOR")
    assert "Не получилось" in _run(flow, "spend_prepare", "c1 | acc1 | camp1 | 100000 | 20000 | 5")
    assert fx.calls == []


def test_business_retire_is_two_step_flagged_and_archives_without_data_loss(flow, monkeypatch) -> None:
    _spend_env(monkeypatch, "BAI_AD_SPEND_PROVIDER_ENABLED")
    fx = flow.effects.ad_provider_action = _AdFx()
    fx.live = True
    out = _run(flow, "spend_prepare", "c1 | acc1 | camp1 | 100000 | 20000 | 5")
    aid, prefix = out.split("/ad_spend_consent ")[1].split(" | ")
    _run(flow, "spend_consent", f"{aid} | {prefix.strip()}")
    monkeypatch.setenv("BAI_AD_SPEND_MUTATIONS_ENABLED", "1")
    _run(flow, "spend_launch", aid)
    out = _run(flow, "retire", "Студия йоги")
    code = out.split("/business_retire_confirm ")[1].split()[0]
    assert "Не получилось" in _run(flow, "retire_confirm", "WRONG000")
    assert "BAI_BUSINESS_RETIRE_ENABLED" in _run(flow, "retire_confirm", code)  # flag off: dry run only
    assert "Нечего" in _run(flow, "restore", "")  # flag off: still active
    monkeypatch.setenv("BAI_BUSINESS_RETIRE_ENABLED", "1")
    out = _run(flow, "retire_confirm", code)
    assert "удалён из активных" in out and "Рекламные разрешения отозваны" in out
    assert "suspend_ad" in [c["action"] for c in fx.calls]  # live spend was stopped through the executor
    assert "в архиве" in _run(flow, "spend_prepare", "c1 | acc1 | camp1 | 100000 | 20000 | 5")
    assert "уже в архиве" in _run(flow, "retire_confirm", code)
    from application.business_flows import event_series as es
    facts = es.expand([e["payload"] for e in flow.store.events])
    assert any(f.get("step") == "business_archived" and f.get("data_preserved") for f in facts)  # nothing deleted
    assert "возвращён" in _run(flow, "restore", "")
    assert "Не получилось" not in _run(flow, "spend_status", "")


def test_video_is_flagged_idempotent_and_russian_provider_only(flow, monkeypatch) -> None:
    calls = []

    def video(**kw):
        calls.append(kw)
        if "BAI_VIDEO_GENERATION_ENABLED" not in __import__("os").environ:
            return {"ok": True, "status": "dry_run", "kind": "video"}
        return {"ok": True, "job": {"id": "job1", "status": "queued", "kind": "video"}}

    flow.effects.generate_visual_creative = video
    assert "выключено" in _run(flow, "video", "e1 | Ролик про вебинар по йоге")
    assert calls[0]["kind"] == "video" and calls[0]["preferred_provider"] == "yandexart_motion"
    assert "выключено" in _run(flow, "video", "e1 | Ролик про вебинар по йоге")  # a dry run never blocks the real order
    monkeypatch.setenv("BAI_VIDEO_GENERATION_ENABLED", "1")
    assert "job1" in _run(flow, "video", "e1 | Ролик про вебинар по йоге")
    n = len(calls)
    assert "уже заказан" in _run(flow, "video", "e1 | Ролик про вебинар по йоге") and len(calls) == n
    assert "text_with_video" in _run(flow, "content_mode", "e1 | warmup | text_with_video")


def test_event_ads_link_carries_ads_source(flow, monkeypatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://bot.example.ru")
    _run(flow, "pub_create", "Вебинар | 2027-02-01 19:00 | Europe/Moscow")
    out = _run(flow, "event_ads", _slug(flow))
    assert "source=ads" in out and "campaign_ref=" in out and "BAI_AD_SPEND_PROVIDER_ENABLED" in out


def test_public_event_management_to_attendee_room_withdrawal_and_closure(flow, monkeypatch):
    from application.business_flows import event_series, public_events
    from core.policies.telegram.router import handle
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    flow.effects.ensure_customer_identity = lambda **kw: {"ok": True, "customer_id": "cus1"}
    monkeypatch.setenv("ADMIN_USER_IDS", "u1,u9")

    def send(value, uid="u1"):
        cmd, _, arg = value.partition(" ")
        update = ({"cmd": cmd, "args": arg, "text": value} if value.startswith("/") else
                  {"callback_data": value, "callback_query_id": "q"})
        ctx = make_ctx(user_id=uid, tenant="t1", roles=["owner"] if uid in {"u1", "u9"} else [],
                       product={"product_id": "organization_platform"}, **update)
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "event_series@v1", (value, payload)
        start = len(flow.effects.sent)
        _, text = flow.run(partial(handle_event_series, now_ms=NOW), **payload)
        if "callback_data" in update:
            assert [x.get("callback_query_id") for x in flow.effects.sent[start:]].count("q") == 1
        return text

    def button(verb):
        return next(b["callback_data"] for m in reversed(flow.effects.sent)
                    for row in (m.get("reply_markup") or {}).get("inline_keyboard", []) for b in row
                    if b["callback_data"].startswith(f"pev:{verb}:"))

    assert "часовой пояс" in send("/event_create Встреча | 2027-02-01 19:00 | Invalid/Zone")
    create = "/event_create Встреча | 2027-02-01 19:00 | Europe/Moscow"
    assert "Опубликовано" in send(create)
    assert "уже существует" in send(create)
    slug = _slug(flow)
    assert "Публичные события" in send("cp:section:events")
    assert "ссылка не задана" in send(button("live"))
    target = f"/event_room_set {slug} | https://telemost.yandex.ru/j/123"
    assert "создателю" in send(target, "u9")
    assert "Клиент привязан" in send(f"/event_register {slug} | Участник | user@example.org", "u2")
    room = button("room")
    assert "недоступна" in send(room, "u2")
    assert "обновлена" in send(target)
    assert "telemost" not in send(room, "u3")
    assert "telemost" in send(room, "u2")
    assert "Переходов — 1" in send(button("live"))
    token = send(button("links"), "u2").split("/event_verify ")[1].split()[0]
    assert "Отменить свою" in send(button("leave"), "u2")
    assert "отменена" not in send(button("leave_yes"), "u3")
    assert "отменена" in send(button("leave_yes"), "u2")
    assert "telemost" not in send(room, "u2")
    assert "напоминания о событии придут" not in send("/event_verify " + token, "u2")
    assert "Регистраций — 0" in send(button("live"))
    assert "Клиент привязан" in send(f"/event_register {slug} | Гость | guest@example.org", "u3")
    token = send(button("links"), "u3").split("/event_verify ")[1].split()[0]
    assert "для всех" in send(button("cancel"))
    assert "создателю" in send(button("cancel_yes"), "u9")
    assert "отменено" in send(button("cancel_yes"))
    assert "отменено" in send(room, "u3")
    assert "напоминания о событии придут" not in send("/event_verify " + token, "u3")
    facts = [e["payload"] for e in flow.store.events]
    assert public_events.by_slug(public_events.replay(facts), slug).status == "cancelled"
    assert sum(x["step"] == "event_dispatch_cancelled" for x in event_series.expand(facts)) == 2


def test_resume_interrupted_publication_preserves_slug(flow) -> None:
    arg = "Вебинар | 2027-02-01 19:00 | Europe/Moscow"
    assert "Опубликовано" in _run(flow, "pub_create", arg)
    slug = _slug(flow)
    flow.store.events[:] = [e for e in flow.store.events if e["payload"]["step"] != "pub_event_status"]
    assert f"/event_register {slug}" in _run(flow, "pub_create", arg)
    assert sum(e["payload"]["step"] == "pub_event_created" for e in flow.store.events) == 1


def test_public_registration_projects_only_to_active_organizer_business(flow, monkeypatch):
    from application.organization.facts import ORGANIZATION_CREATED
    from contracts.event_store import BUSINESS_FACT_EVENT_TYPE

    for business in ("a", "b"):
        flow.store.events.append({"tenant_id": "t1", "user_id": "u1", "timestamp_ms": 1,
                                  "event_type": BUSINESS_FACT_EVENT_TYPE,
                                  "payload": {"business_id": business, "fact_type": ORGANIZATION_CREATED,
                                              "entity_id": business, "payload": {"name": business}}})
    calls = []
    flow.effects.ensure_customer_identity = lambda **kw: calls.append(kw) or {"ok": True, "customer_id": "c1"}

    def send(op, arg, business="", uid="u1"):
        return flow.run(partial(handle_event_series, now_ms=NOW), op=op, arg=arg, business_id=business, user_id=uid)[1]

    meeting = "Вебинар | 2027-02-01 19:00 | Europe/Moscow"
    assert "Выберите бизнес" in send("pub_create", meeting)
    assert "Выберите бизнес" in send("pub_create", meeting, "other")
    assert "Опубликовано" in send("pub_create", meeting, "a")
    slug = _slug(flow)
    assert "Опубликовано" in send("pub_create", meeting, "b")
    assert "недоступно" in send("pub_cancel_yes", slug, "b")
    arg = f"{slug} | Клиент | customer@example.org"
    assert "недоступно" in send("pub_register", arg, "b", "u2")
    assert "Клиент привязан" in send("pub_register", arg, uid="u2")
    assert [call["business_id"] for call in calls] == ["a"]
    token = send("pub_links", slug, uid="u2").split("/event_verify ")[1].split()[0]
    assert "придут сюда" not in send("pub_verify", token, "b", "u2")
    assert "придут сюда" in send("pub_verify", token, "a", "u2")
    monkeypatch.setenv("ADMIN_USER_IDS", "u9")
    assert "нет активного сотрудника" in send("pub_register", f"{slug} | Гость | guest@example.org", uid="u3")
    assert len(calls) == 1


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
def test_scoped_consent_callbacks_replay_and_withdrawal(flow, channel):
    from application.business_flows import brand_discovery as bd
    from application.business_flows import event_consent as ec
    from application.business_flows import event_series as es
    from core.policies.telegram.router import handle
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
    from tests.unit.business_flows.test_brand_discovery import _open_business
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    _open_business(flow, "a")
    flow.effects.ensure_customer_identity = lambda **kw: {"ok": True, "customer_id": "c1"}
    run = partial(flow.run, partial(handle_event_series, now_ms=NOW))

    def send(value, uid="77", scope="a"):
        inbound = map_inbound_to_world_state(InboundMessage(tenant_id="t1", channel=channel, user_id=uid,
            text=value, verified_business_id=scope, transport_message_id="m1"))
        session = inbound.session
        ctx = make_ctx(user_id=uid, tenant="t1", roles=[], is_admin=uid == "u1", product=inbound.product, session=session,
                       cmd=session["command"], args=session["args"], text=value, callback_data=session["callback_data"])
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "event_series@v1" and payload["business_id"] == scope
        return run(**payload)[1]

    def button(verb):
        value = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                     for b in row if b["callback_data"].startswith(f"pev:{verb}:"))
        assert len(value.encode()) <= 64
        return value

    def brand(label):
        flow.store.events.append(dict(tenant_id="t1", user_id="u1", timestamp_ms=len(flow.store.events),
            event_type="event_series@v1", payload=bd.save_brand(bd.Brand("a", display_name=label))))

    def history():
        return [e["payload"] for e in flow.store.events if e["event_type"] == "event_series@v1"]

    brand("Школа")
    assert "Опубликовано" in run(op="pub_create", arg="Урок | 2027-02-01 19:00 | UTC", business_id="a")[1]
    slug = _slug(flow)
    assert "Клиент привязан" in send(f"/event_register {slug} | Ольга | o@example.org")
    rid = _facts(flow, "pub_registration")[0]["registration_id"]
    assert not ec.active_channels(history(), rid)
    assert "Школа" in send(button("offers"))
    stale = button("allow")
    assert "нет вашей" in send(stale, "78")
    assert "недоступно" in send(stale, scope="b")
    brand("Академия")
    assert "Академия" in send(stale)
    assert not ec.active_channels(history(), rid)
    allow = button("allow")
    assert "Согласие сохранено" in send(allow)
    assert ec.active_channels(history(), rid) == (channel,)
    assert channel in send(allow)
    assert len(_facts(flow, "event_commercial_consent_granted")) == 1
    assert "с согласием — 1, канал подтверждён — 0" in run(op="pub_live", business_id="a", arg=slug)[1]
    links = send("/event_links " + slug)
    token = links.split(channel + ": /event_verify ")[1].split()[0]
    assert "придут сюда" in send("/event_verify " + token)
    assert "с согласием — 1, канал подтверждён — 1" in run(op="pub_live", business_id="a", arg=slug)[1]
    command = f"/event_message {slug} | 4 | Начало занятий"
    assert "получателей 1" in send(command, "u1")
    stale_send = button("send")
    assert "нет вашей" not in send("/event_offers " + slug)
    assert channel in send("/event_offers " + slug)
    revoke = button("revoke")
    assert "отозвано" in send(revoke)
    assert "отозвано" in send(revoke)
    assert "изменился" in send(stale_send, "u1")
    assert "Академия" in send(allow)
    assert not ec.active_channels(history(), rid)
    assert "Без отметок — 1, с согласием — 0" in run(op="pub_live", business_id="a", arg=slug)[1]
    cancelled = [p for p in es.expand(history()) if p["step"] == "event_dispatch_cancelled"]
    assert len(cancelled) == 1 and cancelled[0]["scope"] == "commercial" and cancelled[0]["registration_ids"] == [rid]
    assert "Академия" in send("/event_offers " + slug)
    fresh = button("allow")
    assert fresh != allow and "Согласие сохранено" in send(fresh)
    assert "изменился" in send(stale_send, "u1")
    assert "получателей 1" in send(command, "u1")
    confirm = button("send")
    original = flow.effects.send_message
    delivered = []

    def guarded(**kw):
        if guard := kw.get("transport_guard"):
            assert kw["user_id"] == "77" and kw["channel"] == channel and kw["business_id"] == "a"
            assert guard(SimpleNamespace(**kw)) == ""
            assert guard(SimpleNamespace(**{**kw, "user_id": "unverified"}))
            delivered.append(kw["text"])
            return {**original(**kw), "meta": {"delivery_finalized": True}}
        return original(**kw)

    flow.effects.send_message = guarded
    assert "1 из 1" in send(confirm, "u1")
    assert "заблокирован" in send(confirm, "u1")
    assert len(delivered) == 1 and "Начало занятий" in delivered[0] and "/event_offers" in delivered[0]
    assert "отменено" in run(op="pub_cancel_yes", business_id="a", arg=slug)[1]
    assert "отменено" in send(fresh)
    assert "отозвано" in send(revoke)
    assert not ec.active_channels(history(), rid)


def test_campaign_rechecks_payment_at_transport_and_counts_only_final_receipts(flow):
    from application.business_flows import brand_discovery as bd
    from tests.unit.business_flows.test_brand_discovery import _open_business

    _open_business(flow, "a")
    run = partial(flow.run, partial(handle_event_series, now_ms=NOW), business_id="a")
    def append(change):
        flow.store.events.append(dict(tenant_id="t1", user_id="u1", timestamp_ms=len(flow.store.events),
                                      event_type="event_series@v1", payload=change))

    append(bd.save_brand(bd.Brand("a", display_name="Курсы")))
    run(op="pub_create", arg="Семинар | 2027-02-01 19:00 | UTC")
    slug = _slug(flow)
    for channel, uid in (("telegram", "11"), ("vk", "22"), ("max", "33")):
        flow.effects.ensure_customer_identity = lambda **kw: {"ok": True, "customer_id": "c" + uid}
        client = partial(run, user_id=uid, channel=channel)
        client(op="pub_register", arg=f"{slug} | Клиент | u{uid}@example.org")
        client(op="pub_offers", arg=slug)
        key = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[-1]
        client(op="pub_allow", arg=slug + "|" + key)
        token = client(op="pub_links", arg=slug)[1].split(channel + ": /event_verify ")[1].split()[0]
        client(op="pub_verify", arg=token)
    assert "получателей 3" in run(op="pub_message", arg=slug + "|4|Занятия")[1]
    key = _facts(flow, "event_preview")[-1]["key"]
    arg = slug + "|" + key
    assert "недоступен" in flow.run(partial(handle_event_series, now_ms=NOW + 900_000),
                                     op="pub_send", business_id="a", arg=arg)[1]
    original, attempted = flow.effects.send_message, []

    def transport(**kw):
        if not (guard := kw.get("transport_guard")):
            return original(**kw)
        msg = SimpleNamespace(**kw)
        assert not guard(msg)
        attempted.append((msg.channel, msg.user_id))
        if len(attempted) == 2:
            reg = next(p for p in _facts(flow, "pub_registration") if p["registered_by"] == f"{msg.channel}:{msg.user_id}")
            append({"step": "event_payment_linked", "registration_id": reg["registration_id"],
                    "event_id": reg["event_id"], "payment_ref": "test"})
            assert guard(msg) == "event_changed"
            return {"ok": False}
        return {"ok": True, "meta": {"delivery_finalized": False}, "evidence": {"source": "ledger"}}

    flow.effects.send_message = transport
    assert "0 из 3" in run(op="pub_send", arg=arg)[1]
    assert len(set(attempted)) == 2
    assert "получателей 2" in run(op="pub_message", arg=slug + "|4|Занятия")[1]


def test_event_video_owner_preview_replacement_and_scope(flow):
    from tests.unit.business_flows.test_brand_discovery import _open_business, _route

    for business in ("a", "b"):
        _open_business(flow, business)
        assert "ревизия 1" in _route(flow, "/event_asset e1 | warmup | k1 | video | https://example.org/" + business, business)
    preview = "/event_asset_send e1 | warmup | k1"
    assert "https://example.org/a" in _route(flow, preview, "a")
    assert "https://example.org/b" in _route(flow, preview, "b")
    assert "Недостаточно прав" in _route(flow, preview, "a", member="guest")
    assert "Выберите доступный" in _route(flow, preview, "missing")
    replacement = "https://example.org/" + "v" * 250
    assert "ревизия 2" in _route(flow, "/event_asset e1 | warmup | k1 | video | " + replacement)
    assert replacement in _route(flow, preview)
    assert "https://example.org/b" in _route(flow, preview, "b")
    for value in ("/internal/video", "https://user:pass@example.org/v", "http://example.org", "https://example.org/ bad"):
        _route(flow, "/event_asset e1 | warmup | k1 | video | " + value)
        assert value not in _route(flow, preview)


@pytest.mark.parametrize('channel', ['telegram', 'vk', 'max'])
def test_registration_recovers_crm_after_transient_failure_without_claiming_another_email(flow, channel):
    calls = []
    def crm(**kw):
        calls.append(kw)
        return {'ok': False, 'reason': 'crm_unavailable'} if len(calls) == 1 else {'ok': True, 'customer_id': 'cus_recovered'}
    flow.effects.ensure_customer_identity = crm
    _run(flow, 'pub_create', 'Вебинар | 2027-02-01 19:00 | Europe/Moscow')
    slug = _slug(flow)
    def command(uid, email):
        return flow.run(partial(handle_event_series, now_ms=NOW), user_id=uid, channel=channel,
                        op='pub_register', arg=f'{slug} | Анна | {email}')[1]
    assert 'crm_unavailable' in command('guest', 'anna@example.com')
    assert len(calls) == 1
    command('guest', 'other@example.com')
    command('stranger', 'anna@example.com')
    assert len(calls) == 1
    assert 'Клиент привязан' in command('guest', 'ANNA@example.com')
    assert len(_facts(flow, 'pub_registration')) == len(_facts(flow, 'pub_registration_customer')) == 1
    assert calls[-1]['external_subject'] == 'anna@example.com'
    assert 'уже зарегистрированы' in command('guest', 'anna@example.com')
    assert len(calls) == 2
    text = flow.run(partial(handle_event_series, now_ms=NOW), user_id='guest', channel=channel,
                    op='pub_links', arg=slug)[1]
    assert '/event_verify ecv_' in text


def test_registration_persists_before_ack_and_recovers_unrecorded_customer_projection(flow):
    calls = []
    flow.effects.ensure_customer_identity = lambda **kw: calls.append(kw) or {'ok': True, 'customer_id': 'same_cus'}
    _run(flow, 'pub_create', 'Вебинар | 2027-02-01 19:00 | Europe/Moscow')
    slug = _slug(flow)
    orig_send, orig_record = flow.effects.send_message, flow.effects.track_event
    def no_ack(**kw):
        flow.effects.sent.append(kw)
        return {'ok': False, 'reason': 'transport_unknown'}
    def fail_projection(**kw):
        return {'ok': False} if kw['payload']['step'] == 'pub_registration_customer' else orig_record(**kw)
    flow.effects.send_message, flow.effects.track_event = no_ack, fail_projection
    result, _ = flow.run(partial(handle_event_series, now_ms=NOW), user_id='guest', op='pub_register',
                         arg=f'{slug} | Анна | anna@example.org')
    assert len(_facts(flow, 'pub_registration')) == 1 and not _facts(flow, 'pub_registration_customer')
    assert not result['ok'] and len(calls) == 1
    flow.effects.send_message, flow.effects.track_event = orig_send, orig_record
    assert 'Клиент привязан' in flow.run(partial(handle_event_series, now_ms=NOW), user_id='guest', op='pub_register',
                                         arg=f'{slug} | Анна | anna@example.org')[1]
    assert len(_facts(flow, 'pub_registration')) == len(_facts(flow, 'pub_registration_customer')) == 1
    assert len(calls) == 2 and calls[0]['external_subject'] == calls[1]['external_subject']


def test_registration_does_not_confirm_when_store_returns_ok_without_readback(flow):
    calls = []
    flow.effects.ensure_customer_identity = lambda **kw: calls.append(kw) or {'ok': True, 'customer_id': 'cus'}
    _run(flow, 'pub_create', 'Вебинар | 2027-02-01 19:00 | Europe/Moscow')
    slug = _slug(flow)
    flow.effects.track_event = lambda **kw: {'ok': True}
    result, text = flow.run(partial(handle_event_series, now_ms=NOW), user_id='guest', op='pub_register',
                            arg=f'{slug} | Анна | anna@example.org')
    assert not result['ok'] and 'не сохранена' in text and not calls
    assert not _facts(flow, 'pub_registration')


def test_recorded_payment_counts_for_the_event_once_and_sources_are_shown(flow) -> None:
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin

    flow.effects.ensure_customer_identity = lambda **kw: {"ok": True, "customer_id": "cus_1"}
    _run(flow, "pub_create", "Вебинар | 2027-02-01 19:00 | Europe/Moscow")
    slug = _slug(flow)
    _run(flow, "pub_register", f"{slug} | Анна | anna@example.com")
    assert "Сначала запишите оплату" in _run(flow, "pub_paid", f"{slug} | P-1")
    flow.run(handle_business_admin, op="pay", arg="Курс | 1500 RUB | P-1 | cus_1")
    flow.run(handle_business_admin, op="pay", arg="Курс | 900 RUB | P-2 | cus_other")
    assert "нет активной регистрации" in _run(flow, "pub_paid", f"{slug} | P-2")
    assert "Оплата учтена" in _run(flow, "pub_paid", f"{slug} | P-1")
    assert "уже учтена" in _run(flow, "pub_paid", f"{slug} | P-1")
    screen = _run(flow, "pub_live", slug)
    assert "Оплат — 1." in screen and "Откуда пришли" in screen and "регистраций 1, оплат 1" in screen


class _Llm:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, **kw):
        self.calls.append(kw)
        return {"ok": True, "text": self.answer}


def _studio(flow, monkeypatch):
    monkeypatch.setattr("runtime.handler_impl.domains.admin_ops.member_businesses", lambda *a, **kw: {"b1": "Студия"})
    monkeypatch.setattr("application.business_flows.event_consent.organizer_allowed", lambda *a: True)

    def run(op, arg):
        text = flow.run(partial(handle_event_series, now_ms=NOW), op=op, arg=arg, business_id="b1")[1]
        return text, [b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"] for b in row]
    return run


def test_studio_ideas_ask_the_model_once_and_stay_with_the_draft(flow, monkeypatch) -> None:
    import json

    from application.business_flows import visual_creatives as vc
    from application.business_flows.event_series import expand
    from application.business_flows.visual_scene import COMPOSITION_ORDER

    run = _studio(flow, monkeypatch)
    llm = flow.effects.marketing_llm_complete = _Llm(json.dumps({"variants": [
        {"title": f"Идея {i}", "description": f"Описание {i}", "direction": f"Warm window light number {i}", "composition": c}
        for i, c in enumerate(COMPOSITION_ORDER, 1)]}))

    def press(key, buttons):
        action, _, rid = next(b for b in buttons if b.startswith(f"cps:{key}:"))[4:].partition(":")
        return run("studio", f"@{action} {rid}")

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    _, buttons = run("studio", "Бариста наливает кофе у окна")
    text, buttons = press("ideas", buttons)
    assert "ИИ сейчас недоступен" in text and llm.calls == []  # owner texts go to Russian providers only
    monkeypatch.setenv("LLM_PROVIDER", "yandexgpt")
    _, buttons = press("edit", buttons)
    text, buttons = press("ideas", buttons)
    assert "Идеи предложил ИИ" in text and len(llm.calls) == 1
    text, buttons = press("v3", buttons)
    assert "Идея 3" in text
    _, buttons = press("ideas", buttons)
    assert len(llm.calls) == 1  # kept with the draft
    ledger = vc.gen_replay(expand([e["payload"] for e in flow.store.events if e["event_type"] == "event_series@v1"]))
    prompt = json.loads(vc.gen_active(ledger, "u1").provider_payload_json)["brief"]["prompt"]
    assert "Warm window light number 3" in prompt and prompt.startswith("Бариста наливает кофе у окна")
