"""A lesson file: the approved message carries a personal link, and every opening is checked against live access."""
from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from application.business_flows import media_library as lib
from tests.integration.api.test_phase18_paid_program_access_journey import _environment

VIDEO = b"\x00\x00\x00\x18ftypmp42" + bytes(range(200))


@pytest.fixture
def course(monkeypatch, tmp_path):
    for name in ("BUSINESAIOS_DATA_DIR", "DATA_DIR"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", "1")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://app.example.org")
    monkeypatch.setenv("BAI_MEDIA_LINK_SECRET", "k" * 32)
    ctx = _environment()
    ctx["grant"].enabled = True
    scope = ctx["scope"]
    video, page = lib.store(VIDEO, "mp4", **scope)["reference"], lib.store(b"%PDF-1", "pdf", **scope)["reference"]
    program = ctx["paid"].publish(**scope, actor_id="owner", title="Курс", idempotency_key="files", access_mode="paid", lessons=[
        {"title": "Урок/1", "content_kind": "video", "content_ref": video,
         "materials": [{"title": "Конспект", "content_kind": "document", "content_ref": page}]}])
    enrollment = ctx["paid"].enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=ctx["customer"].customer_id)
    router, app = APIRouter(), FastAPI()
    register_business_workspace_program_routes(router=router, auth_bundle=None, programs=ctx["paid"])
    app.include_router(router)

    def plan():
        return ctx["paid"].lesson_send_plan(**scope, program_id=program["id"], enrollment_id=enrollment["id"], lesson_position=1, channel="telegram")["text"]

    return ctx, plan, TestClient(app), lambda url: urlsplit(url)._replace(scheme="", netloc="").geturl()


def test_message_has_stable_links_and_the_files_open(course):
    ctx, plan, client, local = course
    text = plan()
    assert text == plan() and "media:" not in text  # what the owner approves is exactly what is sent
    video, page = [local(part) for part in text.split() if part.startswith("https://app.example.org/program-files/")]
    whole, part, document = client.get(video), client.get(video, headers={"Range": "bytes=4-7"}), client.get(page)
    assert whole.content == VIDEO and whole.headers["content-type"] == "video/mp4" and "no-store" in whole.headers["cache-control"]
    assert part.status_code == 206 and part.content == b"ftyp"  # a player can seek
    assert document.headers["content-disposition"].startswith("attachment") and document.content == b"%PDF-1"
    assert client.get(video.replace("/1/0?", "/1/1?")).status_code == 404  # the signature is for one file
    assert client.get(video[:-1] + ("0" if video[-1] != "0" else "1")).status_code == 404
    assert client.get(video.split("?")[0]).status_code == 404


def test_link_stops_working_with_the_access(course, monkeypatch):
    ctx, plan, client, local = course
    link = local(next(part for part in plan().split() if "/program-files/" in part))
    ctx["grant"].enabled = False
    assert client.get(link).status_code == 403
    ctx["grant"].enabled = True
    assert client.get(link).status_code == 200
    ctx["customers"].archive_customer(**ctx["scope"], customer_id=ctx["customer"].customer_id)
    assert client.get(link).status_code in {403, 404}
    monkeypatch.setenv("BAI_MEDIA_LINK_SECRET", "short")
    assert client.get(link).status_code == 404


def test_lesson_is_not_sent_while_links_are_off(course, monkeypatch):
    _, plan, _, _ = course
    monkeypatch.delenv("BAI_MEDIA_LINK_SECRET")
    with pytest.raises(RuntimeError, match="program_lesson_media_delivery_not_connected"):
        plan()
