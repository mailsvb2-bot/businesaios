from application.business_flows import cockpit as cp
from runtime.handler_impl.domains import business_flow_ops as ops


def test_parse_and_navigation() -> None:
    assert cp.parse("cpm:bookings:2") == cp.Parsed("bookings", ("2",))
    assert cp.parse("cpm:BAD").action == "stale" and cp.parse("x").action == "stale"
    text, rows = cp.render(cp.parse("cpm:today"), cp.Snapshot(), is_owner=True)
    assert "сегодня" in text and rows[-1] == [("⬅️ Назад", "cpm:work"), cp.HOME]
    assert cp.render(cp.parse("cpm:menu"), cp.Snapshot(), is_owner=False)[0].startswith("Для Вашей роли")
    assert "неактуальна" in cp.render(cp.parse("cpm:bookings:9"), cp.Snapshot(slots=[1]), is_owner=True)[0]


def test_paging() -> None:
    class P:
        def __init__(self, n):
            self.name = f"P{n}"

    snap = cp.Snapshot(partners=[P(i) for i in range(8)])
    text, rows = cp.render(cp.parse("cpm:partners:0"), snap, is_owner=True)
    assert "P5" in text and "P6" not in text and rows[0] == [("Вперёд ➡️", "cpm:partners:1")]


def test_cockpit_handler_sends_keyboard(flow) -> None:
    flow.run(ops.handle_partners, op="add", arg="Кофейня Зерно | кофе | 9000 | existing | @zerno")
    _, text = flow.run(ops.handle_business_ops_summary, op="cockpit", arg="cpm:partners:0")
    assert "Кофейня Зерно" in text
    kb = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    assert kb[-1][0]["callback_data"] == "cpm:growth"


def test_cockpit_route() -> None:
    from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes

    class Ctx:
        cmd, args, callback_data, is_admin = "", "", "cpm:today", True

    out = handle_business_flow_routes(Ctx(), user_id="u1")
    assert out.action == "business_ops_summary@v1" and out.payload["arg"] == "cpm:today"
    Ctx.is_admin = False
    assert handle_business_flow_routes(Ctx(), user_id="u1") is None


def _proposal(value, *, owner=True):
    from core.policies.telegram.router import handle
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    cmd, _, arg = value.partition(" ")
    update = ({"cmd": cmd, "args": arg, "text": value} if value.startswith("/") else
              {"callback_data": value, "callback_query_id": "qid"})
    ctx = make_ctx(user_id="u1", tenant="t1", roles=["owner"] if owner else [],
                   product={"product_id": "organization_platform"}, **update)
    return validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)


def _execute(flow, value):
    action, payload = _proposal(value)
    handlers = {"event_series@v1": ops.handle_event_series, "business_admin@v1": ops.handle_business_admin, "bookings@v1": ops.handle_bookings,
                "business_ops_summary@v1": ops.handle_business_ops_summary, "partners@v1": ops.handle_partners,
                "sales_pipeline@v1": ops.handle_sales_pipeline}
    start = len(flow.effects.sent)
    _, body = flow.run(handlers[action], **payload)
    sent = flow.effects.sent[start:]
    assert sent and body and "неактуальна" not in body and "Не получилось" not in body, (value, body)
    if not value.startswith("/"):
        assert [x.get("callback_query_id") for x in sent].count("qid") == 1, value
    return body


def test_management_journeys_reach_domain_handlers(flow):
    for parent in ("work", "manage", "growth"):
        _execute(flow, "cpm:" + parent)
        links = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
        for button in (b["callback_data"] for row in links for b in row):
            if button.split(":")[-1] not in {"catalog", "control", "access", "reports", "advertising", "content", "distribution"}:
                continue
            _execute(flow, button)
            children = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
            for cb in (b["callback_data"] for row in children for b in row if b["callback_data"].startswith("cp:")):
                assert _proposal(cb, owner=False)[0] == "send_message@v1", cb
                before = len(flow.store.events)
                _execute(flow, cb)
                assert len(flow.store.events) == before, cb


def test_owner_catalog_publication_and_ad_copy_are_not_cut(flow):
    from application.business_flows import publications

    _execute(flow, "/direction_add Встречи | Для новичков")
    _execute(flow, "/offering_add individual | Урок | Знакомство | 1")
    assert "Урок" in _execute(flow, "cp:section:offerings")
    _execute(flow, "/offering_rename 1 | Новый урок")
    assert "Новый урок" in _execute(flow, "cp:section:offerings")
    assert "Новый урок" in _execute(flow, "/direction 1")
    content = "Открыта запись. " * 120 + "До пятницы"
    _execute(flow, "/post_add vk Анонс | " + content)
    _execute(flow, "/post_add vk Анонс | " + content)
    assert "Анонс" in _execute(flow, "cp:section:posts")
    posts = publications.replay([e["payload"] for e in flow.store.events])
    post, = posts.values()
    assert post.body == content and post.channel == "vk"
    assert _proposal("/post_add " + "x" * 4100)[0] == "send_message@v1"
    url = "https://example.org/" + "a" * 210
    _execute(flow, "/ad_draft Курс | Запишитесь | " + url)
    assert flow.store.events[-1]["payload"]["url"] == url
    assert "Курс" in _execute(flow, "cp:section:ads")


def test_publication_copy_schedule_and_stale_cancel_use_visible_buttons(flow):
    from application.business_flows import publications

    content = "Текст для ручной публикации. " * 100
    _execute(flow, "/post_add vk Анонс | " + content)
    post = next(iter(publications.replay([e["payload"] for e in flow.store.events]).values()))
    _execute(flow, "/post_schedule " + post.pub_id + " 2099-01-16 10:00")
    _execute(flow, "cp:section:posts")
    view = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert _execute(flow, view) == content.strip()
    stale = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"] for b in row
                 if b["text"] == "Отменить расписание")
    _execute(flow, "/post_schedule " + post.pub_id + " 2099-01-17 10:00")
    action, payload = _proposal(stale)
    assert action == "business_admin@v1"
    before = len(flow.store.events)
    _, text = flow.run(ops.handle_business_admin, **payload)
    assert "Расписание изменилось" in text and len(flow.store.events) == before
    _execute(flow, view)
    rows = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    current = next(b["callback_data"] for row in rows for b in row if b["text"] == "Отменить расписание")
    assert current != stale
    _execute(flow, current)
    _execute(flow, view)
    rows = flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
    mark = next(b["callback_data"] for row in rows for b in row if b["text"] == "Отметить опубликованной")
    assert _proposal(mark, owner=False)[0] == "send_message@v1"
    assert "внешняя публикация не проверена" in _execute(flow, mark)
    assert "Отмечена владельцем" in _execute(flow, "cp:section:posts")


def test_calendar_page_has_native_inline_capacity_and_no_empty_rows(flow):
    import json

    from runtime.business_autonomy.provider_payload_normalizers import (
        _vk_keyboard_from_reply_markup,
        max_keyboard_from_reply_markup,
    )

    _execute(flow, "cp:section:posts")
    assert flow.effects.sent[-1]["reply_markup"] is None
    for i in range(13):
        _execute(flow, f"/post_add vk Анонс {i} | Текст {i}")
    _execute(flow, "cp:section:posts")
    ids = set()
    for _ in range(3):
        markup = flow.effects.sent[-1]["reply_markup"]
        vk = json.loads(_vk_keyboard_from_reply_markup(markup))
        assert vk["inline"] and all(vk["buttons"])
        assert all(max_keyboard_from_reply_markup(markup))
        for row in markup["inline_keyboard"]:
            for button in row:
                if button["callback_data"].startswith("cpp:view:"):
                    assert button["callback_data"] not in ids
                    ids.add(button["callback_data"])
        next_button = next((b["callback_data"] for row in markup["inline_keyboard"] for b in row if b["text"] == "Далее"), None)
        if next_button:
            _execute(flow, next_button)
    assert len(ids) == 13
