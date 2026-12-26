from __future__ import annotations

from functools import partial

import pytest

from application.business_flows import publications as pb
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin

NOW = 1_800_000_000_000  # 2027-01-15 11:00 МСК


def test_calendar_lifecycle(flow) -> None:
    run = partial(flow.run, partial(handle_business_admin, now_ms=NOW))
    assert "Черновик сохранён" in run(op="post_add", arg="vk Анонс | Встреча в пятницу")[1]
    assert "уже есть" in run(op="post_add", arg="vk Анонс | Встреча в пятницу")[1]
    assert "Не получилось" in run(op="post_schedule", arg="1 2020-01-01 10:00")[1]
    assert "16.01 10:00" in run(op="post_schedule", arg="1 2027-01-16 10:00")[1]
    text = run(op="posts", arg="")[1]
    assert "ВКонтакте · Запланирована · Анонс" in text and "Пора" not in text
    run(op="post_publish", arg="1")
    assert "Отмечена владельцем" in run(op="posts", arg="")[1]
    assert "Не получилось" in run(op="post_unschedule", arg="1")[1]
    run(op="post_retire", arg="1")
    assert "Уже в архиве" in run(op="post_retire", arg="1")[1]


def test_due_and_validation() -> None:
    pubs = pb.replay(
        [
            {"step": "pub_draft", "pub_id": "p", "channel": "telegram", "title": "T", "body": "B", "at_ms": 0},
            {"step": "pub_scheduled", "pub_id": "p", "at_ms": NOW - 1},
        ]
    )
    assert [p.pub_id for p in pb.due(pubs, now_ms=NOW)] == ["p"]
    with pytest.raises(ValueError):
        pb.draft({}, "Без текста", now_ms=NOW)
    with pytest.raises(ValueError):
        pb.transition(pubs, "publish", "9", now_ms=NOW)
    assert pb.calendar_lines({}) == ["• Публикаций пока нет."]


def test_cockpit_callback_carries_ack_once(flow) -> None:
    from types import SimpleNamespace

    from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes

    ctx = SimpleNamespace(callback_data="cpm:menu", callback_query_id="q1", is_admin=True, cmd="", args="")
    assert handle_business_flow_routes(ctx, user_id="u").payload["callback_query_id"] == "q1"


def test_audit_newest_first(flow) -> None:
    run = partial(flow.run, partial(handle_business_admin, now_ms=NOW))
    run(op="setting", arg="a = 1")
    run(op="price", arg="Йога | 1500 RUB")
    text = run(op="audit", arg="")[1]
    assert text.index("price_set") < text.index("setting_set")


def test_publication_calendar_is_scoped_and_transitions_use_stable_id(flow, monkeypatch):
    from runtime.handler_impl.domains import business_flow_ops

    monkeypatch.setattr(business_flow_ops.admin_ops, "member_businesses", lambda *_, **__: {"a": "A", "b": "B"})
    run = partial(flow.run, partial(handle_business_admin, now_ms=NOW))
    run(op="post_add", arg="telegram До выбора | старый черновик")
    run(business_id="a", op="post_add", arg="vk Анонс А | текст")
    run(business_id="b", op="post_add", arg="vk Анонс А | текст")
    key_a = next(e["payload"]["pub_id"] for e in flow.store.events if e["payload"].get("business_id") == "a")
    key_b = next(e["payload"]["pub_id"] for e in flow.store.events if e["payload"].get("business_id") == "b")
    assert key_a != key_b
    assert key_a in run(business_id="a", op="posts")[1]
    assert key_b not in run(business_id="a", op="posts")[1]
    assert "До выбора" not in run(business_id="a", op="posts")[1]
    assert key_a not in run(op="posts")[1]
    assert "не порядковый номер" in run(business_id="a", op="post_publish", arg="1")[1]
    assert "Не получилось" in run(business_id="a", op="post_publish", arg=key_b)[1]
    run(business_id="a", op="post_publish", arg=key_a)
    assert "Отмечена владельцем" in run(business_id="a", op="posts")[1]
    assert "Отмечена владельцем" not in run(business_id="b", op="posts")[1]
    outcome, _ = run(business_id="other", op="post_add", arg="vk Закрыто | текст")
    assert outcome == {"ok": False, "status": "rejected", "reason": "publication_business_access_denied"}


def test_publication_command_uses_existing_owner_business_selection():
    from types import SimpleNamespace

    from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes

    ctx = SimpleNamespace(cmd="/posts", args="", is_admin=True, callback_data="", callback_query_id="",
                          settings={"sales:business": {"business_id": "biz-b"}})
    action = handle_business_flow_routes(ctx, user_id="u1")
    assert action.action == "business_admin@v1" and action.payload["business_id"] == "biz-b"


@pytest.mark.parametrize(("wall_time", "reason"), [
    ("2027-03-28 02:30", "next_time_missing_by_tz_transition"),
    ("2027-10-31 02:30", "next_time_ambiguous_by_tz_transition"),
])
def test_publication_schedule_rejects_non_unique_business_wall_time(wall_time, reason):
    draft = pb.draft({}, "max Анонс | Текст", now_ms=NOW)
    pubs = pb.replay([draft])
    with pytest.raises(ValueError, match=reason):
        pb.schedule(pubs, f"{draft['pub_id']} {wall_time}", now_ms=NOW, tz="Europe/Berlin")
    assert pubs[draft["pub_id"]].status == "draft"


def test_old_cancellation_fact_cannot_discard_newer_schedule():
    fact = pb.draft({}, "vk Анонс | Текст", now_ms=NOW)
    key = fact["pub_id"]
    initial = pb.schedule(pb.replay([fact]), f"{key} 2027-01-16 10:00", now_ms=NOW)
    old_cancel = pb.transition(pb.replay([fact, initial]), "unschedule", key, now_ms=NOW)
    next_schedule = pb.schedule(pb.replay([fact, initial]), f"{key} 2027-01-17 10:00", now_ms=NOW)
    result = pb.replay([fact, initial, next_schedule, old_cancel])[key]
    assert result.status == "scheduled" and result.scheduled_ms == next_schedule["at_ms"]


def test_publication_preview_button_cannot_cross_business_scope(flow, monkeypatch):
    from types import SimpleNamespace

    from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes
    from runtime.handler_impl.domains import business_flow_ops

    monkeypatch.setattr(business_flow_ops.admin_ops, "member_businesses", lambda *_, **__: {"a": "A", "b": "B"})
    run = partial(flow.run, partial(handle_business_admin, now_ms=NOW))
    run(business_id="a", op="post_add", arg="vk Секрет А | текст только А")
    key = next(e["payload"]["pub_id"] for e in flow.store.events)
    ctx = SimpleNamespace(cmd="", args="", is_admin=True, callback_data=f"cpp:view:{key}", callback_query_id="qid",
                          settings={"sales:business": {"business_id": "b"}})
    action = handle_business_flow_routes(ctx, user_id="u1")
    assert action.payload["business_id"] == "b"
    _, text = run(**action.payload)
    assert "Не получилось" in text and "только А" not in text


def test_calendar_append_order_resolves_same_timestamp_revision_race(tmp_path):
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    ts=1_790_000_000_000
    with SqliteEventStore(str(tmp_path/"calendar.sqlite")) as store:
        def append(change):
            store.append_event({"tenant_id":"t","event_type":"business_admin@v1","user_id":"owner","timestamp_ms":ts,"payload":{"business_id":"b",**change}})
        made=pb.draft({},"vk Service | Text",now_ms=ts,business_id="b");append(made)
        pub=made["pub_id"]
        append({"step":"pub_scheduled","pub_id":pub,"expected_revision":1,"at_ms":ts+86400000})
        append({"step":"pub_schedule_cancelled","pub_id":pub,"expected_revision":1,"at_ms":ts})
        current=pb.replay(pb.facts(store,"t","b"))[pub]
        assert current.status=="scheduled" and current.revision==2 and current.scheduled_ms==ts+86400000
