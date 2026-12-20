import pytest

from application.business_flows import brand_discovery as bd

HTML = """<html><head><meta property="og:site_name" content="Студия Лада">
<meta name="theme-color" content="#112233"><meta name="description" content="Современный премиум сервис">
<style>:root{--brand-accent:#aabbcc;--text-main:#010203}</style>
<script type="application/ld+json">{"@type":"Organization","name":"X","logo":{"url":"/l.png"}}</script>
</head><body><img class="logo" src="/a.png"></body></html>"""


def test_suggest_extracts_brand():
    f = bd.suggest(business_id="b1", source_url="https://Example.com", html=HTML)
    assert f["step"] == "brand_suggested" and f["source_url"] == "https://example.com/"
    b = f["brand"]
    assert b["display_name"] == "Студия Лада" and b["primary_color"] == "#112233"
    assert b["accent_color"] == "#AABBCC" and b["text_color"] == "#010203"
    assert b["visual_keywords"] == ["modern", "premium"]
    assert "logo_reference_detected" in f["evidence"] and f["has_changes"]


def test_no_change_and_mismatch():
    cur = bd.Brand("b1", display_name="A")
    assert not bd.suggest(business_id="b1", source_url="http://a.ru", html="<p>x</p>", current=cur)["has_changes"]
    with pytest.raises(bd.BrandDiscoveryError):
        bd.suggest(business_id="b2", source_url="http://a.ru", html="", current=cur)


@pytest.mark.parametrize("url,code", [("ftp://a.ru", "must_be_http"), ("https://u:p@a.ru", "credentials"),
                                      ("https://a.ru:8443", "nonstandard_port"), ("", "required")])
def test_url_rules(url, code):
    with pytest.raises(bd.BrandDiscoveryError, match=code):
        bd.normalize_url(url)


def test_ssrf_and_redirects():
    pub = lambda h: ["93.184.216.34"]  # noqa: E731
    with pytest.raises(bd.BrandDiscoveryError, match="private"):
        bd.validate_public("https://x.ru", lambda h: ["10.0.0.1"])
    hops = {"https://a.ru/": (302, {"Location": "/b"}, b""),
            "https://a.ru/b": (200, {"Content-Type": "text/html; charset=utf-8"}, HTML.encode())}
    f = bd.discover(business_id="b1", website_url="https://a.ru", fetch=lambda u: hops[u], resolve=pub)
    assert f["source_url"] == "https://a.ru/b"
    with pytest.raises(bd.BrandDiscoveryError, match="html_required"):
        bd.fetch_html("https://a.ru", fetch=lambda u: (200, {"content-type": "image/png"}, b""), resolve=pub)
    with pytest.raises(bd.BrandDiscoveryError, match="redirects"):
        bd.fetch_html("https://a.ru", fetch=lambda u: (301, {"location": u}, b""), resolve=pub)


def test_bd_save_load_brand_roundtrip():
    import pytest

    from application.business_flows.brand_discovery import (
        Brand,
        BrandDiscoveryError,
        load_brand,
        prompt_context,
        save_brand,
    )
    b = Brand(business_id="b1", display_name="Студия", visual_keywords=("свет",), primary_color="#112233")
    facts = [save_brand(Brand(business_id="b1", display_name="old")), save_brand(b), save_brand(Brand(business_id="b2"))]
    assert load_brand(facts, "b1") == b
    assert load_brand([], "b9") == Brand(business_id="b9")
    assert "Студия" in prompt_context(b) and "#112233" in prompt_context(b)
    assert prompt_context(Brand(business_id="x")) == "Brand: neutral."
    with pytest.raises(BrandDiscoveryError):
        save_brand(Brand(business_id="b1", primary_color="red; x"))


def _open_business(flow, business):
    from application.organization.facts import ORGANIZATION_CREATED
    from contracts.event_store import BUSINESS_FACT_EVENT_TYPE

    flow.store.events.append({"tenant_id": "t1", "user_id": "u1", "timestamp_ms": 1,
                              "event_type": BUSINESS_FACT_EVENT_TYPE,
                              "payload": {"business_id": business, "fact_type": ORGANIZATION_CREATED,
                                          "entity_id": business, "payload": {"name": business}}})


def _route(flow, value, business="a", member="u1", *, admin=False):
    from core.policies.telegram.router import handle
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin, handle_event_series
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    cmd, _, arg = value.partition(" ")
    update = ({"cmd": cmd, "args": arg, "text": value} if value.startswith("/") else
              {"callback_data": value, "callback_query_id": "q"})
    ctx = make_ctx(user_id=member, tenant="t1", roles=["owner"], product={"product_id": "organization_platform"},
                   settings={"sales:business": {"business_id": business}}, **update)
    action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
    assert action == ("business_admin@v1" if admin else "event_series@v1") and payload["business_id"] == business
    start = len(flow.effects.sent)
    text = flow.run(handle_business_admin if admin else handle_event_series, **payload)[1]
    if "callback_data" in update:
        assert [m.get("callback_query_id") for m in flow.effects.sent[start:]].count("q") == 1
    return text


def _buttons(flow):
    return [b["callback_data"] for b in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"][0]]


def test_brand_from_cockpit_to_frozen_generation(flow, monkeypatch):
    from application.business_flows import cockpit

    for business in ("a", "b"):
        _open_business(flow, business)
    _, rows = cockpit.render(cockpit.parse("cpm:manage"), cockpit.Snapshot(), is_owner=True)
    button = next(cb for row in rows for label, cb in row if "Фирменный стиль" in label)
    assert "/brand" in _route(flow, button)
    assert "Предпросмотр" in _route(flow, "/brand Название: Север | Основной: #aabbcc | Шрифт: строгий")
    apply, cancel = _buttons(flow)
    assert "Север" not in _route(flow, button)
    assert "устарел" in _route(flow, apply, "b")
    assert "Недостаточно прав" in _route(flow, apply, member="u2")
    monkeypatch.setenv("ADMIN_USER_IDS", "u1,u2")
    assert "устарел" in _route(flow, apply, member="u2")
    assert "сохранён" in _route(flow, apply)
    assert "устарел" in _route(flow, cancel)
    assert "Север" in _route(flow, button)
    assert "Север" not in _route(flow, button, "b")
    calls = []
    flow.effects.generate_visual_creative = lambda **kw: calls.append(kw) or {"job": {"id": "j1", "status": "succeeded"}}
    ids = []
    for business in ("a", "b"):
        assert "text_with_image" in _route(flow, "/event_content e | warmup | text_with_image", business)
        text = _route(flow, "/event_visual_prep e | warmup | k | Курс | Встреча", business)
        ids.append(text.split("Заявка ")[1].split()[0])
    assert ids[0] != ids[1]
    submit = "/gen submit " + ids[0]
    _route(flow, submit, "b")
    _route(flow, "/brand Название: Новое")
    _route(flow, _buttons(flow)[0])
    assert not calls
    assert "j1" in _route(flow, submit)
    _route(flow, submit)
    assert len(calls) == 1
    assert all(v in calls[0]["brand_context"] for v in ("Север", "#AABBCC", "strict"))
    assert "Новое" not in calls[0]["prompt"]


def test_brand_cancel_supersession_and_invalid_input(flow):
    _open_business(flow, "a")
    assert "Выберите" in _route(flow, "cpb:open", "missing")
    assert "⚠" in _route(flow, "/brand Основной: красный")
    _route(flow, "/brand Стиль: свет")
    old = _buttons(flow)[0]
    _route(flow, "/brand Стиль: тень")
    apply, cancel = _buttons(flow)
    assert "устарел" in _route(flow, old)
    assert "отменены" in _route(flow, cancel)
    assert "устарел" in _route(flow, apply)
    assert "тень" not in _route(flow, "cpb:open")


def test_failed_submission_ack_does_not_call_paid_effect(flow):
    _open_business(flow, "a")
    _route(flow, "/event_content e | warmup | text_with_image")
    text = _route(flow, "/event_visual_prep e | warmup | k | Курс | Встреча")
    calls = []
    flow.effects.generate_visual_creative = lambda **kw: calls.append(kw)

    def rejected(**kw):
        flow.effects.sent.append(kw)
        return {"ok": False}

    flow.effects.send_message = rejected
    _route(flow, text.splitlines()[-1])
    assert not calls


def test_async_image_refresh_and_ambiguous_close(flow):
    _open_business(flow, "a")
    calls = []
    job = dict(id="real_job", kind="image", scope_id="t1", status="queued", asset_ready=False)
    flow.effects.generate_visual_creative = lambda **kw: calls.append(kw) or {"job": dict(job)}
    flow.effects.poll_visual_creative = lambda **kw: {"job": dict(job)}
    _route(flow, "/event_content e | warmup | text_with_image")
    prepare = "/event_visual_prep e | warmup | k | Курс | Встреча"
    submit = _route(flow, prepare).splitlines()[-1]
    refresh = _route(flow, submit).splitlines()[-1]
    assert refresh.startswith("/gen refresh")
    job.update(scope_id="elsewhere", status="succeeded", asset_ready=True)
    assert "не подтвердил" in _route(flow, refresh)
    job.update(scope_id="t1", id="wrong")
    assert "не подтвердил" in _route(flow, refresh)
    job.update(id="real_job", status="failed", asset_ready=False, error_code="visual_gateway_submit_ambiguous")
    close = _route(flow, refresh).splitlines()[-1].split(" — ")[-1]
    assert close.startswith("/gen abandon_ambiguous")
    job.update(status="running")
    assert "сохранена" in _route(flow, close)
    job.update(status="failed")
    assert "закрыта" in _route(flow, close)
    assert len(calls) == 1
    job.update(status="queued", error_code="", id="next_job")
    refresh = _route(flow, _route(flow, prepare).splitlines()[-1]).splitlines()[-1]
    job.update(status="succeeded", asset_ready=True)
    assert "succeeded" in _route(flow, refresh)
    assert "succeeded" in _route(flow, "/gen show")
    assert len(calls) == 2


def test_generated_image_receipt_to_verified_telegram_photo(flow, monkeypatch):
    from io import BytesIO
    from pathlib import Path
    from types import SimpleNamespace

    from PIL import Image

    from runtime._internal.effects_actions.telegram import media

    _open_business(flow, "a")
    monkeypatch.setenv("VISUAL_GATEWAY_URL", "https://gateway.invalid")
    monkeypatch.setenv("VISUAL_GATEWAY_TOKEN", "test-token")
    monkeypatch.setattr(media, "assert_called_from_executor", lambda: None)
    monkeypatch.setattr(media, "assert_event_log_tenant", lambda log, tenant_id, operation: tenant_id)
    seen, events = [], []
    flow.effects.event_log = SimpleNamespace(emit=lambda **kw: events.append(kw))
    flow.effects.send_photo = lambda **kw: media.send_photo_effect(flow.effects, **kw)
    flow.effects.generate_visual_creative = lambda **kw: {"job": {"id": "job1", "status": "succeeded"}}

    def download(*, url, headers, limit):
        assert url == "https://gateway.invalid/v1/creative/generations/job1/content?scope_id=t1"
        assert headers["Authorization"] == "Bearer test-token"
        buf = BytesIO()
        Image.new("RGB", (192, 128), "red").save(buf, "PNG")
        return buf.getvalue()

    def upload(fx, *, chat_id, photo_url, caption):
        assert chat_id == "u1"
        seen.append(Path(photo_url))
        with Image.open(photo_url) as image:
            assert image.format == "JPEG" and image.size == (192, 128)
        return True, {"external_id": "123", "delivery_finalized": True}

    flow.effects.http_transport = SimpleNamespace(get_bytes=download)
    monkeypatch.setattr(media, "telegram_send_photo_transport", upload)
    _route(flow, "/event_content e | warmup | text_with_image")
    submit = _route(flow, "/event_visual_prep e | warmup | k | Курс | Встреча").splitlines()[-1]
    receive = _route(flow, submit).split(" — ")[-1]
    assert receive.startswith("/gen receive")
    monkeypatch.delenv(media.PHOTO_DELIVERY_ENV, raising=False)
    assert "выключена" in _route(flow, receive) and not seen
    monkeypatch.setenv(media.PHOTO_DELIVERY_ENV, "1")
    assert "доставлено" in _route(flow, receive)
    assert "уже запрошена" in _route(flow, receive)
    assert len(seen) == 1 and not seen[0].exists()
    assert [e["event_type"] for e in events] == ["photo_dry_run", "photo_sent"]


def _button(flow, key):
    rows = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    callbacks = [b["callback_data"] for row in rows for b in row]
    assert all(len(cb.encode()) <= 64 for cb in callbacks)
    return next(cb for cb in callbacks if cb.startswith(key + ":"))


@pytest.mark.parametrize("idea", ["Бариста у окна", "Бариста превращает молоко из жидкости в пену"])
def test_studio_from_management_to_gateway_and_new_draft(flow, monkeypatch, idea):
    from unittest.mock import Mock

    from application.business_flows import cockpit
    from runtime._internal.effects_domains import marketing

    for business in ("a", "b"):
        _open_business(flow, business)
    requests = []

    def gateway(method, path, payload, **kw):
        requests.append((method, path, payload))
        return {"id": "job1", "provider": "yandexart", "scope_id": "t1", "kind": "image",
                "status": "queued" if method == "POST" else "succeeded", "asset_ready": method == "GET"}

    monkeypatch.setattr(marketing, "visual_gateway_json", gateway)
    monkeypatch.setattr(marketing, "assert_called_from_executor", lambda: None)
    fx = marketing.MarketingEffectsMixin()
    fx.http_transport, fx.event_log = None, Mock()
    fx._visual_tenant = lambda tenant_id, op: tenant_id
    flow.effects.generate_visual_creative = fx.generate_visual_creative
    flow.effects.poll_visual_creative = fx.poll_visual_creative
    flow.effects.send_photo = Mock(return_value={"ok": True, "status": "verified", "meta": {"delivery_finalized": True}})
    _, rows = cockpit.render(cockpit.parse("cpm:manage"), cockpit.Snapshot(), is_owner=True)
    entry = next(cb for row in rows for label, cb in row if "Студия изображений" in label)
    assert "/studio" in _route(flow, entry)
    _route(flow, "/studio " + idea)
    old = _button(flow, "cpg:submit")
    _route(flow, _button(flow, "cps:styles"))
    assert "премиально" in _route(flow, _button(flow, "cps:premium"))
    _route(flow, _button(flow, "cps:details"))
    assert "тёплая" in _route(flow, _button(flow, "cps:color_temperature"))
    assert "запомнен" in _route(flow, _button(flow, "cps:save"))
    _route(flow, _button(flow, "cps:scenes"))
    assert len({_button(flow, f"cps:v{i}") for i in range(1, 6)}) == 5
    title = _route(flow, _button(flow, "cps:v2")).splitlines()[1]
    rid = _button(flow, "cpg:submit").split(":")[-1]
    preview = _route(flow, f"/studio_note {rid} синяя чашка")
    assert title in preview and "синяя чашка" in preview
    submit = _button(flow, "cpg:submit")
    _route(flow, old)
    _route(flow, submit, "b")
    assert "Недостаточно прав" in _route(flow, submit, member="u2")
    assert not requests
    assert "queued" in _route(flow, submit)
    refresh = _button(flow, "cpg:refresh")
    assert "повторная" in _route(flow, submit)
    assert "succeeded" in _route(flow, refresh)
    assert [r[0] for r in requests] == ["POST", "GET"]
    prompt = requests[0][2]["prompt"]
    assert all(word in prompt for word in (idea, "cinematically", "синяя чашка", "премиально", "тёплая"))
    receive = _button(flow, "cpg:receive")
    assert "доставлено" in _route(flow, receive)
    again = _button(flow, "cps:again")
    assert "уже запрошена" in _route(flow, receive)
    flow.effects.send_photo.assert_called_once()
    assert flow.effects.send_photo.call_args.kwargs["visual_job_id"] == "job1"
    assert title not in _route(flow, again)
    assert "отменён" in _route(flow, _button(flow, "cps:cancel"))
    assert "премиально" not in _route(flow, "/studio Чай", "b")
    assert "премиально" in _route(flow, "/studio Чай")
    assert "премиально" not in _route(flow, _button(flow, "cps:reset"))
    assert "удалены" in _route(flow, _button(flow, "cps:forget"))
    assert "премиально" not in _route(flow, "/studio Кофе")
    assert len(requests) == 2


def test_font_buttons_bound_to_business_and_current_brand(flow):
    for business in ("a", "b"):
        _open_business(flow, business)
    _route(flow, "/brand Название: Лес")
    _route(flow, _buttons(flow)[0])
    _route(flow, "/brand")
    choose = _button(flow, "cpb:font:bold_ad")
    assert "устарел" in _route(flow, choose, "b")
    assert "bold_ad" in _route(flow, choose)
    apply = _button(flow, "cpb:apply")
    assert "bold_ad" not in _route(flow, "/brand")
    assert "сохранён" in _route(flow, apply)
    assert "устарел" in _route(flow, choose)
    saved = _route(flow, "/brand")
    assert "Лес" in saved and "bold_ad" in saved
    assert "/studio" in _route(flow, "cps:open")


def test_website_from_owner_input_to_brand_and_studio(flow, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, Mock

    from runtime._internal import http_transport
    from runtime._internal.effects_domains import marketing

    _open_business(flow, "a")
    fx = marketing.MarketingEffectsMixin()
    monkeypatch.setattr(marketing, "assert_called_from_executor", lambda: None)
    fx._visual_tenant = lambda tenant, op: tenant
    flow.effects.discover_visual_brand = fx.discover_visual_brand
    dns = {"site.example": "93.184.216.34", "cdn.example": "93.184.216.35", "private.example": "10.0.0.1"}
    sockets = SimpleNamespace(SOCK_STREAM=1, create_connection=Mock(),
                              getaddrinfo=Mock(side_effect=lambda host, port, type: [(0, 0, 0, "", (dns[host], port))]))
    client = SimpleNamespace(HTTPSConnection=Mock(), HTTPException=OSError)
    monkeypatch.setattr(http_transport, "_socket_module", lambda: sockets)
    monkeypatch.setattr(http_transport, "_http_client", lambda: client)
    seen = []

    def connection(host, port, timeout):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 302 if host == "site.example" else 200
        response.getheaders.return_value = [("Location", location), ("Content-Type", "text/html")]
        response.read.return_value = HTML.encode()
        conn = Mock()
        conn.getresponse.return_value = response

        def request(method, path, headers):
            seen.append((host, method, path))
            conn._create_connection((host, port), timeout, None)
            sockets.create_connection.assert_called_with((dns[host], 443), timeout, None)

        conn.request.side_effect = request
        return conn

    client.HTTPSConnection.side_effect = connection
    cmd = "/brand https://site.example"
    monkeypatch.setenv("BUSINESAIOS_ALLOW_NETWORK", "0")
    assert "Не удалось" in _route(flow, cmd)
    monkeypatch.setenv("BUSINESAIOS_ALLOW_NETWORK", "1")
    assert "Недостаточно прав" in _route(flow, cmd, member="u2")
    sockets.getaddrinfo.assert_not_called()
    location = "https://private.example/"
    assert "Не удалось" in _route(flow, cmd)
    assert seen == [("site.example", "GET", "/")]
    location = "https://cdn.example/about"
    preview = _route(flow, cmd)
    assert "Предпросмотр" in preview and "Студия Лада" in preview and "#AABBCC" in preview
    assert seen[-1] == ("cdn.example", "GET", "/about")
    apply = _button(flow, "cpb:apply")
    assert "Студия Лада" not in _route(flow, "/brand")
    assert "сохранён" in _route(flow, apply)
    assert "устарел" in _route(flow, apply)
    _route(flow, "/studio Зелёная чашка")
    submitted = Mock(return_value={"job": {"id": "job1", "status": "queued"}})
    flow.effects.generate_visual_creative = submitted
    _route(flow, _button(flow, "cpg:submit"))
    assert "#AABBCC" in submitted.call_args.kwargs["brand_context"]
    assert HTML not in str(flow.store.events)


def test_ad_project_from_menu_uses_confirmed_business_brand_and_frozen_copy(flow):
    for business in ("a", "b"):
        _open_business(flow, business)
    _route(flow, "/brand Основной: #aabbcc | Шрифт: строгий")
    _route(flow, _button(flow, "cpb:apply"))
    _route(flow, "/brand Основной: #ff0000")
    copy = "/ad_draft Курс | Новая группа | https://example.org"
    for business in ("a", "b"):
        assert "Черновик" in _route(flow, copy, business, admin=True)
    entry = "cp:section:adproject"
    assert "Макеты" in _route(flow, entry)
    create = _button(flow, "eap:create")
    assert "Не получилось" in _route(flow, create, "b")
    assert "Курс" in _route(flow, create)
    show = _button(flow, "eap:show")
    pid = show.split(":")[-1]
    assert pid in _route(flow, create)
    assert "Не получилось" in _route(flow, show, "b")
    preview = _route(flow, show)
    assert all(x in preview for x in ("Курс", "Новая группа", "#AABBCC", "strict"))
    assert "#FF0000" not in preview
    _route(flow, "/brand Основной: #00cc00")
    _route(flow, _button(flow, "cpb:apply"))
    _route(flow, entry)
    assert _button(flow, "eap:show") == show and "#AABBCC" in _route(flow, show)
    assert "r2" in _route(flow, f"/adproject edit {pid} | Интенсив | Текст | Войти | lower_card | premium")
    assert "premium" in _route(flow, show)
    _route(flow, entry, "b")
    _route(flow, _button(flow, "eap:create"), "b")
    other = _route(flow, _button(flow, "eap:show"), "b")
    assert "#AABBCC" not in other and "strict" not in other and "Интенсив" not in other
    steps = [e["payload"].get("step") for e in flow.store.events]
    assert steps.count("eap_created") == 2 and "approval_requested" not in steps


@pytest.mark.parametrize(("fmt", "size"), [("square", (1080, 1080)), ("feed", (1080, 1350)),
                                         ("story", (1080, 1920)), ("landscape", (1200, 628))])
def test_scoped_ad_preview_uses_existing_job_and_checks_render_before_photo(flow, monkeypatch, fmt, size):
    import hashlib
    from io import BytesIO
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PIL import Image

    from runtime._internal.effects_actions.telegram import media

    _open_business(flow, "a")
    _open_business(flow, "b")
    monkeypatch.setenv("VISUAL_GATEWAY_URL", "https://gateway.invalid")
    monkeypatch.setenv("VISUAL_GATEWAY_TOKEN", "test-token")
    monkeypatch.setattr(media, "assert_called_from_executor", lambda: None)
    monkeypatch.setattr(media, "assert_event_log_tenant", lambda log, tenant_id, operation: tenant_id)
    flow.effects.event_log = Mock()
    flow.effects.send_photo = lambda **kw: media.send_photo_effect(flow.effects, **kw)
    flow.effects.generate_visual_creative = Mock(return_value={"job": {"id": "job1", "status": "succeeded"}})
    _route(flow, "/event_content e | warmup | text_with_image")
    submit = _route(flow, "/event_visual_prep e | warmup | k | Курс | Встреча").splitlines()[-1]
    assert "job1" in _route(flow, submit)
    _route(flow, "/ad_draft Курс | Новая группа | https://example.org", admin=True)
    _route(flow, "cp:section:adproject")
    _route(flow, _button(flow, "eap:create"))
    show = _button(flow, "eap:show")
    pid = show.split(":")[-1]
    assert "готовая задача" in _route(flow, f"/adproject bind {pid} | stranger")
    _route(flow, f"/adproject bind {pid} | job1")
    _route(flow, show)
    def select():
        return next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                    for b in row if b["callback_data"].endswith(":" + fmt))

    preview = select()
    assert "Не получилось" in _route(flow, preview, "b")
    monkeypatch.delenv(media.PHOTO_DELIVERY_ENV, raising=False)
    assert "выключена" in _route(flow, preview)
    monkeypatch.setenv(media.PHOTO_DELIVERY_ENV, "1")
    rendered, uploaded, requests = BytesIO(), [], []
    Image.new("RGB", size, "blue").save(rendered, "PNG")
    content = rendered.getvalue()
    asset = dict(format_id=fmt, kind="image", asset_ready=True, width=size[0], height=size[1], mime_type="image/png",
                 sha256=hashlib.sha256(content).hexdigest())
    pack = dict(id="pack1", scope_id="other", source_job_id="job1", status="succeeded", assets=[asset])

    async def render(*, url, headers, data, timeout_s):
        assert url == "https://gateway.invalid/v1/creative/render-packs"
        assert data["source_job_id"] == "job1" and data["scope_id"] == "t1" and data["formats"] == [fmt]
        requests.append(data)
        return SimpleNamespace(status=200, json=pack)

    def download(*, url, headers, limit):
        assert url == f"https://gateway.invalid/v1/creative/render-packs/pack1/content/{fmt}?scope_id=t1"
        return content

    def send(fx, *, chat_id, photo_url, caption):
        assert chat_id == "u1"
        with Image.open(photo_url) as image:
            assert image.format == "JPEG" and image.size == size
        uploaded.append(Path(photo_url))
        return True, {"external_id": "123", "delivery_finalized": True}

    flow.effects.http_transport = SimpleNamespace(post_json=render, get_bytes=download)
    monkeypatch.setattr(media, "telegram_send_photo_transport", send)
    assert "не подтверждён" in _route(flow, preview)
    pack.update(scope_id="t1", source_job_id="another")
    assert "не подтверждён" in _route(flow, preview)
    pack.update(source_job_id="job1")
    asset["sha256"] = "0"*64
    assert "не подтверждён" in _route(flow, preview) and not uploaded
    asset["sha256"] = hashlib.sha256(content).hexdigest()
    assert "Макет доставлен" in _route(flow, preview)
    assert len({r["idempotency_key"] for r in requests}) == 1
    assert requests[-1]["composition"]["headline"] == "Курс"
    assert len(uploaded) == 1 and not uploaded[0].exists()
    _route(flow, f"/adproject edit {pid} | Другой курс")
    assert "актуальную" in _route(flow, preview)
    _route(flow, show)
    assert "Макет доставлен" in _route(flow, select())
    assert requests[-1]["idempotency_key"] != requests[0]["idempotency_key"]
    _route(flow, show)
    flow.effects.send_photo = Mock(return_value={"ok": True, "status": "verified", "meta": {"delivery_finalized": False}})
    assert "Доставка макета не подтверждена" in _route(flow, select())
    flow.effects.generate_visual_creative.assert_called_once()
    flow.effects.poll_visual_creative = lambda **kw: {"job": {"scope_id": "t1", "id": "job1", "status": "succeeded",
                                                                "asset_ready": False, "kind": "image"}}
    assert "устарел" in _route(flow, f"/adproject render {pid}")
    assert "устарел" in _route(flow, preview)
    flow.effects.send_photo.assert_called_once()


@pytest.mark.parametrize("channel", ["vk", "max"])
def test_native_studio_receive_keeps_the_approved_photo_for_the_worker(flow, tmp_path, monkeypatch, channel):
    from io import BytesIO
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PIL import Image

    from application.business_autonomy.provider_catalog import provider_map
    from core.policies.telegram.router import handle
    from runtime._internal.effects_actions.telegram import media
    from runtime._internal.effects_actions.telegram.messaging_parts import transport
    from runtime.business_autonomy.provider_media import provider_media_file_digest, public_provider_media_payload
    from runtime.business_autonomy.provider_queue_execution import _bind_native_media_digest
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin, handle_event_series
    from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
    from runtime.messaging.bridge import MultiChannelEffectsBridge
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_USER_IDS", "77")
    monkeypatch.setenv("VISUAL_GATEWAY_URL", "https://gateway.invalid")
    monkeypatch.setenv("VISUAL_GATEWAY_TOKEN", "test-token")
    monkeypatch.setenv(media.PHOTO_DELIVERY_ENV, "1")
    monkeypatch.setattr(media, "assert_called_from_executor", lambda: None)
    monkeypatch.setattr(media, "assert_event_log_tenant", lambda log, tenant_id, operation: tenant_id)
    _open_business(flow, "a")
    calls = []

    def queue(**kw):
        calls.append(kw)
        return {"dispatch": {"queued": False, "metadata": {"provider_write_guard": {"metadata": {
            "approval": {"approval_id": "approval-1", "reason": "approval_required"}}}}}}

    service = SimpleNamespace(provider_registry=provider_map(), execute_queued_provider_sync=queue)
    bridge = MultiChannelEffectsBridge()
    bridge._dispatcher.adapters[channel] = _NativeProviderQueueAdapter(channel, service_factory=lambda: service)
    monkeypatch.setattr(transport, "get_multichannel_effects_bridge", lambda: bridge)
    monkeypatch.setattr(media, "telegram_send_photo_transport", lambda *_a, **_kw: pytest.fail("wrong channel"))
    buf = BytesIO()
    Image.new("RGB", (192, 128), "red").save(buf, "PNG")
    flow.effects.event_log = Mock()
    flow.effects.http_transport = SimpleNamespace(get_bytes=lambda **kw: buf.getvalue())
    flow.effects.send_photo = lambda **kw: media.send_photo_effect(flow.effects, **kw)
    flow.effects.track_event = lambda **kw: flow.effects.send_message(tenant_id="t1", user_id="77",
        track_event_type=kw["event_type"], track_payload=kw["payload"])
    flow.effects.generate_visual_creative = lambda **kw: {"job": {"id": "job1", "status": "succeeded"}}

    def run(value, admin=False):
        inbound = map_inbound_to_world_state(InboundMessage(tenant_id="t1", channel=channel, user_id="77",
            text=value, verified_business_id="a", transport_message_id="m1"))
        session = inbound.session
        ctx = make_ctx(user_id="77", tenant="t1", roles=["owner"], product=inbound.product, session=session,
                       cmd=session["command"], args=session["args"], text=value, callback_data=session["callback_data"])
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == ("business_admin@v1" if admin else "event_series@v1") and payload["channel"] == channel and payload["business_id"] == "a"
        return flow.run(handle_business_admin if admin else handle_event_series, **payload)[1]

    run("/studio Чашка кофе")
    run(_button(flow, "cpg:submit"))
    receive = _button(flow, "cpg:receive")
    assert "подтверждение отправки" in run(receive)
    assert "уже запрошена" in run(receive)
    request, = calls
    assert request["provider_key"] == channel + "_messaging" and request["business_id"] == "a"
    payload = request["payload"]
    if channel == "vk":
        assert payload["peer_id"] == "77" and payload["random_id"] > 0
    else:
        assert payload["user_id"] == "77" and not payload["chat_id"]
    scope = dict(provider_key=request["provider_key"], tenant="t1", business="a")
    approved = _bind_native_media_digest(payload, **scope)
    item, = approved["attachments"]
    path = Path(item["source"])
    assert item["source_digest"] == provider_media_file_digest(path)
    assert str(path) not in str(public_provider_media_payload(approved))
    with Image.open(path) as image:
        assert image.format == "JPEG"
    with pytest.raises(ValueError):
        _bind_native_media_digest(approved, **{**scope, "business": "b"})
    import hashlib

    run("/ad_draft Курс | Материал | https://example.org", admin=True)
    run("cp:section:adproject")
    run(_button(flow, "eap:create"))
    show = _button(flow, "eap:show")
    run(f"/adproject bind {show.split(':')[-1]} | job1")
    run(show)
    preview = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                   for b in row if b["callback_data"].endswith(":square"))
    rendered = BytesIO()
    Image.new("RGB", (1080, 1080), "blue").save(rendered, "PNG")
    content = rendered.getvalue()

    async def render(**kw):
        assert kw["data"]["source_job_id"] == "job1"
        asset = dict(format_id="square", kind="image", asset_ready=True, width=1080, height=1080,
                     mime_type="image/png", sha256=hashlib.sha256(content).hexdigest())
        return SimpleNamespace(status=200, json=dict(id="pack1", scope_id="t1", source_job_id="job1",
                                                     status="succeeded", assets=[asset]))

    flow.effects.http_transport.post_json = render
    flow.effects.http_transport.get_bytes = lambda **kw: content
    service.execute_queued_provider_sync = Mock(return_value={"dispatch": {"queued": True, "job_id": "job"},
        "result": {"accepted": True, "status": "live_executed", "parsed_response": {"resource_id": "mid"}}})
    assert "Доставка изображения пока не подтверждена" in run(preview)
    sent = service.execute_queued_provider_sync.call_args.kwargs
    assert sent["provider_key"] == request["provider_key"] and sent["business_id"] == "a"
    with Image.open(sent["payload"]["attachments"][0]["source"]) as image:
        assert image.size == (1080, 1080) and image.format == "JPEG"

    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        _bind_native_media_digest(approved, **scope)
