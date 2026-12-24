"""Owner files: from a Telegram caption to a lesson, an ad and an event visual; and the personal link of a participant."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from application.business_flows import media_library as lib
from tests.unit.p4.test_p4_1b_direct_executor_chain import PNG, Effects, _state, direct  # noqa: F401 - fixture

PDF, MP4 = b"%PDF-1.7 lesson", b"\x00\x00\x00\x18ftypmp42" + b"0" * 64
FILE_ID = "BQACAgIAAxkBAAIB"
SCOPE = {"tenant_id": "t1", "business_id": "b1"}


@pytest.fixture(autouse=True)
def storage(monkeypatch, tmp_path):
    monkeypatch.setenv("BUSINESAIOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


class Transport:
    """Telegram file API and the visual gateway."""

    def __init__(self, data=PDF, path="documents/file_1.pdf"):
        self.data, self.path, self.urls = data, path, []

    def get_bytes(self, *, url, headers, limit):
        self.urls.append(url)
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


@pytest.fixture
def receive(monkeypatch):
    from runtime._internal.effects_clients import telegram_client
    from runtime._internal.effects_domains import marketing

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "100:secret")
    monkeypatch.setattr(marketing, "assert_called_from_executor", lambda: None)
    events, transport = [], Transport()
    monkeypatch.setattr(telegram_client, "http_json", lambda *a, **k: {"ok": True, "result": {"file_path": transport.path, "file_size": 10}})
    fx = SimpleNamespace(http_transport=transport, event_log=SimpleNamespace(emit=lambda **kw: events.append(kw)), _visual_tenant=lambda t, op: t)

    def call(**kw):
        return marketing.MarketingEffectsMixin.receive_media(fx, **{**SCOPE, "user_id": "u1", "decision_id": "d", "correlation_id": "c", **kw})

    return SimpleNamespace(call=call, transport=transport, events=events)


def test_message_file_is_described_without_download():
    photo = {"photo": [{"file_id": "small_photo_1"}, {"file_id": "original_photo", "file_size": 9}]}
    assert lib.telegram_attachment(photo) == {"file_id": "original_photo", "sent_as": "photo", "name": "", "mime": "", "size": 9}
    assert lib.telegram_attachment({"document": {"file_id": FILE_ID, "file_name": "a.pdf", "mime_type": "application/pdf"}})["name"] == "a.pdf"
    assert lib.telegram_attachment({"text": "x"}) is None
    assert lib.telegram_attachment({"document": {"file_id": "../../etc/passwd"}}) is None


def test_type_comes_from_the_bytes():
    assert lib.extension(PDF, name="x.pdf") == "pdf" and lib.extension(PNG, sent_as="photo") == "png"
    assert lib.extension(MP4, sent_as="video_note") == "mp4" and lib.extension(b"OggS..", sent_as="voice") == "ogg"
    assert lib.extension("Привет".encode(), name="a.txt") == "txt"
    for data, name in ((b"<html><script>", "a.pdf"), (b"MZ\x90", "a.exe"), (b"<svg/>", "a.svg"), (b"\xff\x00", "a.txt")):
        with pytest.raises(ValueError, match="media_type_unsupported"):
            lib.extension(data, name=name)


def test_file_belongs_to_one_business_and_unused_files_disappear():
    kept, orphan = (lib.store(data, "pdf", **SCOPE)["reference"] for data in (PDF, PDF + b"2"))
    assert lib.path_of(kept, **SCOPE).read_bytes() == PDF
    with pytest.raises(FileNotFoundError):
        lib.path_of(kept, tenant_id="t1", business_id="b2")
    for bad in ("media:../x.pdf", "/etc/passwd", "media:" + "a" * 64 + ".exe"):
        with pytest.raises(ValueError):
            lib.path_of(bad, **SCOPE)
    assert lib.prune({kept}, **SCOPE) == 0  # a fresh file may still be on its way into a fact
    assert lib.prune({kept}, **SCOPE, now_s=time.time() + lib.ORPHAN_AGE_S + 60) == 1
    assert lib.path_of(kept, **SCOPE).exists()
    with pytest.raises(FileNotFoundError):
        lib.path_of(orphan, **SCOPE)


def test_executor_downloads_checks_and_keeps_the_file(receive):
    out = receive.call(attachment={"file_id": FILE_ID, "name": "Урок.pdf", "size": 10})
    assert out["kind"] == "document" and lib.path_of(out["reference"], **SCOPE).read_bytes() == PDF
    assert receive.transport.urls == ["https://api.telegram.org/file/bot100:secret/documents/file_1.pdf"]
    assert "secret" not in repr(receive.events) and receive.events[0]["event_type"] == "media_received"
    with pytest.raises(ValueError, match="media_too_large"):
        receive.call(attachment={"file_id": FILE_ID, "size": lib.MAX_BYTES + 1})
    receive.transport.path = "../../x"
    with pytest.raises(RuntimeError, match="telegram_file_unavailable"):
        receive.call(attachment={"file_id": FILE_ID})
    receive.transport.path, receive.transport.data = "a/b.pdf", OSError("https://api.telegram.org/file/bot100:secret/a/b.pdf")
    with pytest.raises(RuntimeError, match="^telegram_file_unavailable$"):
        receive.call(attachment={"file_id": FILE_ID})
    with pytest.raises(ValueError, match="media_request_invalid"):
        receive.call()


def test_effect_is_closed_outside_the_executor():
    from runtime._internal.effects_domains.marketing import MarketingEffectsMixin

    with pytest.raises(RuntimeError):
        MarketingEffectsMixin.receive_media(SimpleNamespace(), **SCOPE, user_id="u", decision_id="d", correlation_id="c", attachment={"file_id": FILE_ID})


@pytest.fixture
def studio(flow, receive, monkeypatch, tmp_path):
    """Program editor over real stores, with the real effect behind it."""
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.handler_impl.domains import business_catalog_ops as ops
    from runtime.platform.event_store.memory_event_store import MemoryEventStore

    monkeypatch.setattr("reliability.idempotency_sqlite_backend.SQLiteIdempotencyStore", lambda path: claims)
    claims, store = InMemoryIdempotencyStore(), MemoryEventStore()
    step = iter(range(1000))

    def run(arg, attachment=None):
        env = SimpleNamespace(decision=SimpleNamespace(decision_id=f"d{next(step)}", correlation_id="c"))
        body = {"tenant_id": "t1", "user_id": "u1", "business_id": "b1", **({"attachment": attachment} if attachment else {})}
        return ops.program_screen(body, arg, event_store=store, actor="u1", scope="b1", env=env,
                                  effects=SimpleNamespace(receive_media=lambda **kw: receive.call(**kw)))[0]

    return SimpleNamespace(run=run, store=store, claims=claims, receive=receive)


def _reference(text):
    import re

    pid, version = re.search(r"/programs add ([0-9a-f-]{36}) (\d+)", text).groups()
    return f"{pid} {version}"


def test_file_with_a_caption_becomes_a_lesson(studio, monkeypatch):
    monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", "1")
    ref = _reference(studio.run("new Йога"))
    document = {"file_id": FILE_ID, "name": "Конспект.pdf", "size": 10}
    text = studio.run(f"add {ref}", document)
    assert "1. Конспект" in text and "BAI_MEDIA_LINK_SECRET" in text  # links are off until the operator sets them up
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://app.example.org")
    monkeypatch.setenv("BAI_MEDIA_LINK_SECRET", "k" * 32)
    ref = _reference(studio.run("open " + _reference(text)))
    studio.receive.transport.data = MP4
    text = studio.run(f"attach {ref} | 1 | Ролик", {"file_id": FILE_ID, "sent_as": "video"})
    assert "Не поддерживается" not in text
    shown = studio.run(f"view {_reference(text)} | 1")
    assert "📎 загруженный файл" in shown and "Ролик (video)" in shown and "media:" not in shown
    calls = len(studio.receive.transport.urls)
    assert "Подпись к файлу" in studio.run(f"add {ref} | a | b | c", document)
    assert "командами" in studio.run("list", document) and len(studio.receive.transport.urls) == calls  # refused before any download
    studio.receive.transport.data = b"MZ"
    assert "тип файла не принимается" in studio.run(f"add {_reference(text)} | X", {"file_id": FILE_ID, "name": "a.exe"})


def test_replaced_file_is_removed_later(studio):
    from runtime.handler_impl.domains.user_ops import sweep_media

    text = studio.run(f"add {_reference(studio.run('new Йога'))} | Урок", {"file_id": FILE_ID, "name": "a.pdf"})
    studio.receive.transport.data = PDF + b"new"
    studio.run(f"edit {_reference(text)} | 1 | Урок", {"file_id": FILE_ID, "name": "b.pdf"})
    files = list(lib.folder("t1", "b1").iterdir())
    assert len(files) == 2
    for path in files:
        os.utime(path, (1, 1))
    assert sweep_media(studio.store, tenant_id="t1", business_id="b1") == 1
    assert [p.read_bytes() for p in lib.folder("t1", "b1").iterdir()] == [PDF + b"new"]


def test_picture_goes_to_the_ad_cabinet(direct, receive):  # noqa: F811
    from application.business_flows import ad_proposals as ap
    from runtime.handler_impl.domains.ad_spend_ops import _direct_ad_op

    facts, approvals = _state()
    fx, env = Effects(), SimpleNamespace(decision=SimpleNamespace(decision_id="d-1", correlation_id="c-1"))
    fx.receive_media = lambda **kw: receive.call(**kw)
    fx.poll_visual_creative = lambda **kw: {"job": {"scope_id": "t1", "id": kw["job_id"], "kind": "image", "status": "succeeded", "asset_ready": True}}

    def op(name, arg, attachment=None, visuals=list):
        body = {"tenant_id": "t1", "user_id": "u1", "business_id": "b1", **({"attachment": attachment} if attachment else {})}
        text, fact = _direct_ad_op(body, fx, env, ap.replay(facts), approvals, name, arg, visuals=visuals)
        facts.extend([fact] if fact else [])
        return text, fact

    op("ad_target", "1 | acc | 7 | 11")
    receive.transport.data = PNG
    text, fact = op("ad_creative", "1", {"file_id": FILE_ID, "sent_as": "photo"})
    assert fact["step"] == "ad_creative_verified" and fact["content_type"] == "image/jpeg" and "подтверждено" in text
    assert not lib.folder("t1", "b1").exists()  # the cabinet copy has its own staging place
    assert "пришлите картинку" in op("ad_creative", "1")[0]
    receive.transport.data = PDF
    assert "Кабинет принимает" in op("ad_creative", "1", {"file_id": FILE_ID, "name": "a.pdf"})[0]
    video = [{"step": "video_generation_requested", "job_id": "job_v", "dry_run": False}]
    fx.poll_visual_creative = lambda **kw: {"job": {"scope_id": "t1", "id": "job_v", "kind": "video", "status": "running", "asset_ready": False}}
    assert "ещё не готов" in op("ad_video", "1 | video:job_v", visuals=lambda: video)[0]
    assert "не привязан" in op("ad_video", "1 | video:someone_elses", visuals=lambda: video)[0]


def test_finished_studio_image_goes_to_the_ad(direct, receive, monkeypatch):  # noqa: F811
    from application.business_flows import ad_proposals as ap
    from application.business_flows import visual_creatives as vc
    from runtime.handler_impl.domains import ad_spend_ops as ops

    monkeypatch.setenv("VISUAL_CREATIVE_GATEWAY_URL", "https://visual.example.org")
    facts, approvals = _state()
    fx, env = Effects(), SimpleNamespace(decision=SimpleNamespace(decision_id="d-1", correlation_id="c-1"))
    fx.receive_media = lambda **kw: receive.call(**kw)
    fx.poll_visual_creative = lambda **kw: {"job": {"scope_id": "t1", "id": kw["job_id"], "kind": "image", "status": "succeeded", "asset_ready": True}}
    monkeypatch.setattr(vc, "gen_get", lambda ledger, member, rid: SimpleNamespace(source_job_id="job_1"))
    monkeypatch.setattr("runtime._internal.effects_clients.visual_gateway_client.visual_image_bytes", lambda job, tenant, transport, preview, kind: PNG)
    body = {"tenant_id": "t1", "user_id": "u1", "business_id": "b1"}
    facts.append(ops._direct_ad_op(body, fx, env, ap.replay(facts), approvals, "ad_target", "1 | acc | 7 | 11")[1])
    text, fact = ops._direct_ad_op(body, fx, env, ap.replay(facts), approvals, "ad_creative", "1 | gen:r1")
    assert fact and fact["step"] == "ad_creative_verified", text


def _event(flow, op, arg, **payload):
    from runtime.handler_impl.domains.business_flow_ops import handle_event_series

    return flow.run(handle_event_series, op=op, arg=arg, **payload)[1]


def test_event_visual_accepts_a_file_and_refuses_a_server_path(flow, receive):
    from runtime.handler_impl.domains.public_event_ops import _owner_reference

    receive.transport.data = PNG
    flow.effects.receive_media = lambda **kw: receive.call(**kw)
    sent = []
    flow.effects.send_photo = lambda **kw: sent.append(kw) or {"ok": True, "status": "sent"}
    assert "нужен файл" in _event(flow, "asset_set", "e1 | warmup | k1 | image | /etc/passwd")
    assert "Визуал сохранён" in _event(flow, "asset_set", "e1 | warmup | k1", attachment={"file_id": FILE_ID, "sent_as": "photo"})
    assert "отправлено" in _event(flow, "asset_send", "e1 | warmup | k1")
    assert lib.is_reference(sent[0]["path"]) and lib.path_of(sent[0]["path"], tenant_id="t1", business_id="t1").read_bytes() == PNG
    for bad in ("C:\\secret", "file:///etc/passwd", "../x", "master.key", "http://x.org/a.png", "https://u@x.org/a", ""):
        assert not _owner_reference(bad), bad
    assert _owner_reference("AgACAgIAAxkBAAIB_x-1") and _owner_reference("https://x.org/a.png")


def test_series_message_goes_with_its_picture(flow, receive, monkeypatch):
    from tests.unit.business_flows.test_event_series import D, _book, _series

    receive.transport.data = PNG
    flow.effects.receive_media = lambda **kw: receive.call(**kw)
    shown = []
    flow.effects.send_photo = lambda **kw: shown.append((kw["user_id"], kw["path"], len(flow.effects.sent))) or {"ok": True}
    start = _book(flow)["starts_at_ms"]
    for event in flow.store.events:  # a real Telegram peer is a number
        if event["payload"].get("customer_id") == "u2":
            event["payload"]["customer_id"] = "4242"
    assert "Визуал сохранён" in _event(flow, "asset_set", "all | warmup | warmup-1", attachment={"file_id": FILE_ID, "sent_as": "photo"})
    _series(flow, start - 3 * D + 1, op="dispatch")
    assert shown == []  # stored, but the owner has not switched pictures on
    assert "text_with_image" in _event(flow, "content_mode", "all | warmup | text_with_image")
    monkeypatch.setattr("application.business_flows.event_series.stable_id", lambda *a: "again:" + ":".join(map(str, a)))
    before = len(flow.effects.sent)
    _series(flow, start - 3 * D + 2, op="dispatch")
    assert [(peer, at) for peer, _, at in shown] == [("4242", before)] and lib.is_reference(shown[0][1])
    assert flow.effects.sent[before]["user_id"] == "4242" and "осталось" in flow.effects.sent[before]["text"]


def test_failed_picture_does_not_hold_the_text():
    from runtime.handler_impl.domains.public_event_ops import participant_visual

    env = SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c"))

    def broken(**kw):
        raise OSError("down")

    participant_visual({"tenant_id": "t1"}, SimpleNamespace(send_photo=broken), env, {"key": "k", "to": "42", "visual": "https://x.org/a.png"})
    participant_visual({"tenant_id": "t1"}, SimpleNamespace(send_photo=broken), env, {"key": "k", "to": "vk:42", "visual": "https://x.org/a.png"})


def _update(**message):
    return {"update_id": 7, "message": {"message_id": 1, "date": 1, "chat": {"id": 100, "type": "private"}, "from": {"id": 100}, **message}}


def test_caption_command_reaches_the_decision_with_its_file(monkeypatch):
    from core.policies.telegram.routes import business_flow_routes as routes
    from runtime.entrypoints.telegram_longpoll import _world_state_from_update

    monkeypatch.setenv("TENANT_ID", "tenant-a")
    document = {"file_id": FILE_ID, "file_name": "a.pdf", "mime_type": "application/pdf", "file_size": 10}
    session = _world_state_from_update(_update(document=document, caption="/programs add p 1 | Урок")).session
    assert (session["command"], session["args"]) == ("/programs", "add p 1 | Урок") and session["attachment"]["file_id"] == FILE_ID
    route_ = SimpleNamespace(tenant_id="tenant-a", external_bot_id="1", username="b", request_id="r", business={})
    assert "attachment" not in _world_state_from_update(_update(document=document), customer_route=route_).session  # a customer's file
    assert "attachment" not in _world_state_from_update(_update(text="/programs")).session
    allowed = True
    monkeypatch.setattr(routes, "has_permission", lambda ctx, permission: allowed)
    monkeypatch.setattr(routes, "trusted_sales_business_scope", lambda ctx, **kw: {"business_id": "b1"})

    def route(session):
        ctx = SimpleNamespace(state=SimpleNamespace(session=session), cmd=session["command"] or None, args=session["args"])
        return routes.handle_business_flow_routes(ctx, user_id="100")

    action = route(session)
    assert action.payload["op"] == "programs" and action.payload["attachment"]["name"] == "a.pdf"
    silent = _world_state_from_update(_update(document=document)).session
    assert "/programs add" in route(silent).payload["text"]
    allowed = False
    assert route(session) is None and route(silent) is None


def test_stored_clip_is_sent_as_a_video(monkeypatch):
    from runtime._internal.effects_clients import telegram_client as tc

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "100:secret")
    calls = []
    monkeypatch.setattr(tc, "http_multipart_file", lambda url, **kw: calls.append((url.rsplit("/", 1)[1], kw["field_name"])) or {"ok": True, "result": {"message_id": 1}})
    for data, ext in ((MP4, "mp4"), (PNG, "png")):
        path = lib.path_of(lib.store(data, ext, **SCOPE)["reference"], **SCOPE)
        assert tc.TelegramClient(transport=SimpleNamespace()).send_photo(chat_id="1", photo_url=str(path))[0]
    assert calls == [("sendVideo", "video"), ("sendPhoto", "photo")]
