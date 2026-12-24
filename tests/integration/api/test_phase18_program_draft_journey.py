"""Owner create -> durable draft -> revise -> publish/archive with real HTTP and scope.

An event-sourced draft must remain accessible after a fresh registry instance
and may never be edited after publication or observed from another business.
"""
from __future__ import annotations

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore


def _workspace(tmp_path, idempotency=None, *, with_customer=False, events=None):
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="draft-pepper")
    auth_policy = ApiKeyPolicy(store=keys)
    _, owner_key = auth_policy.issue_owner_session(
        tenant_id="tenant-a", business_id="business-a", subject="owner-a",
    )
    _, other_key = auth_policy.issue_owner_session(
        tenant_id="tenant-a", business_id="business-b", subject="owner-b",
    )
    _, support_key = keys.issue(
        tenant_id="tenant-a", subject="support", roles=(RoleId.SUPPORT,),
        scopes=("support_case_manage",), ttl_seconds=3600,
        metadata={"business_id": "business-a", "principal_kind": "user"},
    )
    events = MemoryEventStore() if events is None else events
    idempotency = idempotency or InMemoryIdempotencyStore()
    from crm.customer_registry import CustomerRegistry
    from security.secret_vault import InMemorySecretVault

    customers = CustomerRegistry(event_store=events, idempotency_store=idempotency, pii_vault=InMemorySecretVault())
    registry = ProgramPublicationRegistry(event_store=events, idempotency_store=idempotency, customer_registry=customers)
    auth = AuthDependencyBundle(
        auth_policy=CompositeAuthPolicy(api_key_policy=auth_policy),
        security_guard=ApiSecurityOwnerBundle.default(
            audit_path=tmp_path / "security-audit.jsonl",
        ).api_surface_guard,
    )
    router = APIRouter()
    register_business_workspace_program_routes(router=router, auth_bundle=auth, programs=registry)
    app = FastAPI()
    app.include_router(router)
    if with_customer:
        identity = customers.ensure_customer_identity(tenant_id="tenant-a", business_id="business-a",
                                                      channel="telegram", external_subject="123456789")
        return app, events, owner_key, other_key, support_key, identity.customer.customer_id
    return app, events, owner_key, other_key, support_key, idempotency


def test_program_draft_can_be_resumed_revised_published_and_never_leaks_across_businesses(tmp_path):
    app, events, owner_key, other_key, support_key, idempotency = _workspace(tmp_path)
    base = "/business-workspace/program-drafts"
    owner, other, support = ({"X-API-Key": key} for key in (owner_key, other_key, support_key))
    content = {
        "title": "A course to finish next week",
        "lessons": [{"title": "First", "content_kind": "link",
                     "content_ref": "https://example.org/first"}],
        "idempotency_key": "create-1",
    }
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get(base).status_code == 401
        assert client.post(base, json=content, headers=support).status_code == 403
        assert client.get(base, headers=other).json() == {"drafts": []}
        result = client.post(base, json=content, headers=owner)
        assert result.status_code == 200, result.text
        draft = result.json()
        draft_url = base + "/" + draft["id"]
        assert draft["status"] == "draft" and draft["revision"] == 1
        assert len(draft["lessons"]) == 1 and len(events) == 1
        assert client.get(base, headers=owner).json()["drafts"] == [draft]
        assert client.get("/business-workspace/programs", headers=owner).json()["programs"] == []
        assert client.get("/business-workspace/programs/" + draft["id"], headers=other).status_code == 404
        assert client.post(draft_url, headers=other, json={
            "action": "publish", "expected_revision": 1, "idempotency_key": "stolen"
        }).status_code == 404

        # A crash after the server wrote the create fact must not duplicate it,
        # even after a save has changed the draft.
        assert client.post(base, json=content, headers=owner).json() == draft
        assert len(events) == 1
        saved_lessons = [
            *content["lessons"],
            {"title": "Second", "content_kind": "task", "content_ref": "asset:lesson-2"},
        ]
        save = {
            "action": "save", "expected_revision": 1, "idempotency_key": "save-2",
            "title": "Revised title", "lessons": saved_lessons,
        }
        updated = client.post(draft_url, headers=owner, json=save)
        assert updated.status_code == 200, updated.text
        revised = updated.json()
        assert revised["status"] == "draft" and revised["revision"] == 2
        assert revised["title"] == "Revised title" and len(revised["lessons"]) == 2
        assert len(events) == 2
        assert client.post(draft_url, headers=owner, json=save).json() == revised
        assert len(events) == 2

        # Retried creation refers to the original draft even after content was
        # edited. Different payload with the same create key must be rejected.
        assert client.post(base, json=content, headers=owner).json() == revised
        assert client.post(base, json=dict(content, title="Different"), headers=owner).status_code == 409
        assert len(events) == 2

        # No stale publisher or update can overwrite a later revision.
        stale = client.post(draft_url, headers=owner, json={
            "action": "publish", "expected_revision": 1, "idempotency_key": "stale"
        })
        assert stale.status_code == 409
        assert len(events) == 2
        publish = {"action": "publish", "expected_revision": 2, "idempotency_key": "publish-3"}
        outcome = client.post(draft_url, headers=owner, json=publish)
        assert outcome.status_code == 200, outcome.text
        published = outcome.json()
        assert published["status"] == "active" and published["revision"] == 3
        assert [lesson["title"] for lesson in published["lessons"]] == ["First", "Second"]
        assert client.post(draft_url, headers=owner, json=publish).json() == published
        assert len(events) == 3
        assert client.get(base, headers=owner).json()["drafts"] == []
        assert client.get("/business-workspace/programs", headers=owner).json()["programs"] == [published]
        assert client.post(draft_url, headers=owner, json=dict(save, expected_revision=3, idempotency_key="edit-after-publish")).status_code == 409
        assert client.get("/business-workspace/programs", headers=other).json()["programs"] == []

        restored = ProgramPublicationRegistry(event_store=events, idempotency_store=idempotency)
        assert restored.get(tenant_id="tenant-a", business_id="business-a", program_id=draft["id"]) == published
        assert restored.list_for_business(tenant_id="tenant-a", business_id="business-a") == [published]
        assert len(events) == 3

        # A second draft may be intentionally removed before it is public.
        second = client.post(base, headers=owner, json={
            "title": "Abandoned", "lessons": [], "idempotency_key": "second"
        })
        assert second.status_code == 200, second.text
        second_id = second.json()["id"]
        assert client.post(base + "/" + second_id, headers=owner, json={
            "action": "publish", "expected_revision": 1, "idempotency_key": "empty"
        }).status_code == 422
        archive = client.post(base + "/" + second_id, headers=owner, json={
            "action": "archive", "expected_revision": 1, "idempotency_key": "archive"
        })
        assert archive.status_code == 200 and archive.json()["status"] == "archived"
        assert client.get(base, headers=owner).json()["drafts"] == []
        assert client.get("/business-workspace/programs", headers=owner).json()["programs"] == [published]


def test_telegram_program_builder_to_workspace_api(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from application.business_flows import cockpit
    from application.organization.facts import ORGANIZATION_CREATED
    from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
    from core.policies.telegram.router import handle
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
    from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

    path = tmp_path / "api.sqlite3"
    monkeypatch.setenv("APP_API_IDEMPOTENCY_PATH", str(path))
    app, events, owner, other, _, customer = _workspace(tmp_path, SQLiteIdempotencyStore(path), with_customer=True)
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-a")
    for bid in ("business-a", "business-b"):
        events.append({"tenant_id": "tenant-a", "user_id": "owner-a", "timestamp_ms": 1,
                       "event_type": BUSINESS_FACT_EVENT_TYPE,
                       "payload": {"business_id": bid, "fact_type": ORGANIZATION_CREATED,
                                   "entity_id": bid, "payload": {"name": bid}}})
    fx = Mock()
    fx.send_message.return_value = {"ok": True, "router_evidence": {"source": "telegram", "message_id": 1}}

    def route(value, business="business-a", actor="owner-a"):
        cmd, _, arg = value.partition(" ")
        update = ({"cmd": cmd, "args": arg, "text": value} if value.startswith("/") else
                  {"callback_data": value, "callback_query_id": "query"})
        ctx = make_ctx(user_id=actor, tenant="tenant-a", roles=["owner"], product={"product_id": "organization_platform"},
                       settings={"sales:business": {"business_id": business}}, **update)
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "business_admin@v1" and payload["business_id"] == business
        env = SimpleNamespace(decision=SimpleNamespace(decision_id=str(fx.send_message.call_count), correlation_id="trace"))
        handle_business_admin({**payload, "tenant_id": "tenant-a"}, fx, env, event_store=events)
        msg = fx.send_message.call_args.kwargs
        if "callback_data" in update:
            assert msg["callback_query_id"] == "query"
        return msg["text"]

    def button(verb):
        keys = fx.send_message.call_args.kwargs["reply_markup"]["inline_keyboard"]
        assert all(len(b["callback_data"].encode()) <= 64 for row in keys for b in row)
        return next(b["callback_data"] for row in keys for b in row if b["callback_data"].startswith(f"prg:{verb}:"))

    _, rows = cockpit.render(cockpit.parse("cpm:manage"), cockpit.Snapshot(), is_owner=True)
    entry = next(cb for row in rows for label, cb in row if "Программы" in label)
    assert "/programs new" in route(entry)
    assert "Выберите" in route("/programs new Скрытый", actor="staff")
    assert "Черновик" in route("/programs new Работа с цветом")
    pid = button("archive").split(":")[2]
    base = "/business-workspace/programs"
    with TestClient(app, base_url="https://testserver") as client:
        headers = {"X-API-Key": owner}
        assert client.get(base, headers=headers).json()["programs"] == []
        assert client.get("/business-workspace/program-drafts", headers=headers).json()["drafts"][0]["id"] == pid
        route(entry)
        opened = button("open")
        assert "Проверьте" in route(opened, "business-b")
        assert "Работа с цветом" in route(opened)
        assert "Проверьте" in route(f"/programs add {pid} 1 | Палитра | link | http://invalid.local")
        assert "Палитра" in route(f"/programs add {pid} 1 | Палитра | text | Синий")
        stale = button("publish")
        assert "Тона" in route(f"/programs edit {pid} 2 | 1 | Тона | text | Синий и зелёный")
        assert "Проверьте" in route(stale)
        assert "доставка уроков 2" in route(f"/programs add {pid} 3 | Практика | task | Нарисуйте круг")
        assert "Синий и зелёный" in route(button("view"))
        assert "Нарисуйте круг" in route(button("view"))
        assert "1. Практика" in route(button("up"))
        route(button("view"))
        assert "1. Тона" in route(button("down"))
        route(button("view"))
        assert "Удалить урок" in route(button("remove"))
        cancel, remove = button("view"), button("delete")
        assert "Синий и зелёный" in route(cancel)
        route(button("remove"))
        assert "1. Практика" in route(button("delete"))
        assert "Проверьте" in route(remove)
        route(f"/programs add {pid} 7 | Обзор | link | https://example.org")
        assert "Цвета" in route(f"/programs rename {pid} 8 | Цвета")
        old_publish = button("publish")
        drafts = "/business-workspace/program-drafts"
        lessons = client.get(drafts, headers=headers).json()["drafts"][0]["lessons"]
        save = {"action": "save", "expected_revision": 9, "idempotency_key": "web-revision",
                "title": "Цвета онлайн", "lessons": lessons}
        assert client.post(f"{drafts}/{pid}", headers=headers, json=save).status_code == 200
        assert "Проверьте" in route(old_publish)
        flag = "BAI_PROGRAM_LESSON_MATERIALS_ENABLED"
        monkeypatch.setenv(flag, "0")
        attach = f"/programs attach {pid} 10 | 2 | Заметка | text | Освещение"
        assert "Проверьте" in route(attach)
        monkeypatch.setenv(flag, "1")
        assert "Проверьте" in route(attach.replace("text", "audio"))
        assert "Цвета онлайн" in route(attach)
        assert "Проверьте" in route(attach)
        assert "Цвета онлайн" in route(f"/programs attach {pid} 11 | 2 | Справочник | link | https://example.org/colors")
        assert "Проверьте" in route(f"/programs detach {pid} 12 | 2 | 0")
        assert "Цвета онлайн" in route(f"/programs detach {pid} 12 | 2 | 1")
        preview = route(f"/programs view {pid} 13 | 2")
        assert "1. Справочник" in preview and "Заметка" not in preview and "/programs detach" in preview
        assert "Цвета онлайн" in route(f"/programs attach {pid} 13 | 2 | Файл | document | asset-123")
        assert "Проверьте" in route(f"/programs move {pid} 14 | 2 | 2 | 0")
        assert "Цвета онлайн" in route(f"/programs replace {pid} 14 | 2 | 2 | Видео | video | https://example.org/v")
        assert "Проверьте" in route(f"/programs replace {pid} 14 | 2 | 2 | Видео | video | https://example.org/stale")
        assert "Цвета онлайн" in route(f"/programs move {pid} 15 | 2 | 2 | 1")
        assert "1. Видео" in route(f"/programs view {pid} 16 | 2")
        assert "Цвета онлайн" in route(opened)
        publish = button("publish")
        assert "Опубликовано" in route(publish)
        assert "Проверьте" in route(publish)
        assert "Проверьте" in route(f"/programs remove {pid} 7 | 1")
        active, = client.get(base, headers=headers).json()["programs"]
        assert active["id"] == pid and active["title"] == "Цвета онлайн"
        assert [x["title"] for x in active["lessons"]] == ["Практика", "Обзор"]
        assert client.get(base, headers={"X-API-Key": other}).json()["programs"] == []
        enrollments = f"{base}/{pid}/enrollments"
        enrolled = client.post(enrollments, headers=headers, json={"customer_id": customer})
        assert enrolled.status_code == 200, enrolled.text
        lessons_url = f"{enrollments}/{enrolled.json()['id']}/lessons"
        unsupported = client.get(lessons_url + "/1/send-plan?channel=telegram", headers=headers)
        assert unsupported.status_code == 409 and unsupported.json()["detail"] == "program_lesson_media_delivery_not_connected"
        plan = client.get(lessons_url + "/2/send-plan?channel=telegram", headers=headers).json()
        assert "https://example.org" in plan["text"] and "Цвета онлайн" in plan["text"]
        assert "Справочник: https://example.org/colors" in plan["text"] and "Освещение" not in plan["text"]
        assert plan["text"].index("Видео: https://example.org/v") < plan["text"].index("Справочник:")
        assert plan["recipient"] == "123456789" and plan["execution_allowed"] is False
        assert "Платная программа" in route("/programs paid Другой")
        draft, = client.get(drafts, headers=headers).json()["drafts"]
        assert draft["access_mode"] == "paid"
        assert "В архиве" in route(button("archive"))
        assert client.get("/business-workspace/program-drafts", headers=headers).json()["drafts"] == []


def test_paid_draft_mode_survives_reopen_and_publication_without_grant(tmp_path):
    app, _, owner, _, _, customer = _workspace(tmp_path, with_customer=True)
    base = "/business-workspace/program-drafts"
    headers = {"X-API-Key": owner}
    body = {"title": "Платный курс", "lessons": [], "access_mode": "paid", "idempotency_key": "new"}
    with TestClient(app, base_url="https://testserver", headers=headers) as client:
        assert client.post(base, json=dict(body, access_mode="unknown")).status_code == 422
        draft = client.post(base, json=body).json()
        assert draft["access_mode"] == "paid"
        assert client.post(base, json=dict(body, access_mode="free")).status_code == 409
        item = base + "/" + draft["id"]
        save = dict(action="save", expected_revision=1, title=body["title"], idempotency_key="save",
                    lessons=[dict(title="Обзор", content_kind="video", content_ref="https://example.org/v")])
        assert client.post(item, json=dict(save, access_mode="free")).status_code == 422
        assert client.post(item, json=save).json()["access_mode"] == "paid"
        assert client.get(base).json()["drafts"][0]["access_mode"] == "paid"
        publish = dict(action="publish", expected_revision=2, idempotency_key="publish")
        assert client.post(item, json=publish).json()["access_mode"] == "paid"
        assert client.post(base, json=body).json()["access_mode"] == "paid"
        enroll = "/business-workspace/programs/" + draft["id"] + "/enrollments"
        denied = client.post(enroll, json={"customer_id": customer})
        assert denied.status_code == 503 and denied.json()["detail"] == "program_paid_access_authority_unavailable"
        assert client.get(enroll).json() == {"enrollments": []}


def test_existing_materials_survive_disabled_editor_and_native_scope(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from application.organization.registry import OrganizationRegistry
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    claims = SQLiteIdempotencyStore(tmp_path / "claims.db")
    monkeypatch.setenv("APP_API_IDEMPOTENCY_PATH", str(tmp_path / "claims.db"))
    db = tmp_path / "programs.db"
    with SqliteEventStore(str(db)) as events:
        app, _, owner, other, _, _ = _workspace(tmp_path, claims, events=events)
        orgs = OrganizationRegistry(event_store=events, idempotency_store=claims)
        for bid in ("business-a", "business-b"):
            orgs.create(tenant_id="tenant-a", business_id=bid, organization_id=bid, name=bid, idempotency_key=bid)
        def grant(actor, role, business, enabled=True):
            events.append_event({"tenant_id": "tenant-a", "event_type": "admin_role_set", "user_id": "operator",
                "payload": {"target_user_id": actor, "role": role, "business_id": business, "enabled": enabled}})
        grant("author", "owner", "business-a")
        grant("author", "marketer", "business-b")
        fx = Mock()
        fx.send_message.return_value = {"ok": True}
        def native(arg, business, actor="author"):
            env = SimpleNamespace(decision=SimpleNamespace(decision_id=str(fx.send_message.call_count), correlation_id="trace"))
            handle_business_admin({"tenant_id":"tenant-a","business_id":business,"user_id":actor,
                "op":"programs","arg":arg}, fx, env, event_store=events)
            return fx.send_message.call_args.kwargs["text"]
        drafts = "/business-workspace/program-drafts"
        headers = {"X-API-Key": owner}
        lesson = {"title":"Practice","content_kind":"text","content_ref":"слово   слово",
                  "materials":[{"title":"Видеоурок","content_kind":"video","content_ref":"https://example.org/media"}]}
        with TestClient(app, base_url="https://testserver") as client:
            response = client.post(drafts, headers=headers, json={"title":"Private author draft","lessons":[lesson],"idempotency_key":"lesson"})
            assert response.status_code == 200, response.text
            row = response.json()
            assert row["lessons"][0]["content_ref"] == lesson["content_ref"]
            path = drafts + "/" + row["id"]
            foreign = client.post(drafts, headers={"X-API-Key":other}, json={"title":"SECRET-B","lessons":[lesson],"idempotency_key":"foreign"}).json()
            for flag in ("0", "1"):
                monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", flag)
                assert "Private author draft" in native("open "+row["id"]+" 1", "business-a")
                assert "SECRET-B" not in native("open "+foreign["id"]+" 1", "business-b")
                assert "Выберите" in native("new forged", "business-b")
            monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED","0")
            before = events.latest_append_seq(tenant_id="tenant-a")
            stripped = {k:v for k,v in lesson.items() if k != "materials"}
            save = {"action":"save","expected_revision":1,"idempotency_key":"rollback-save",
                    "title":"New version","lessons":[stripped]}
            blocked = client.post(path, headers=headers,json=save)
            assert blocked.status_code == 409 and blocked.json()["detail"] == "program_materials_editor_disabled"
            assert events.latest_append_seq(tenant_id="tenant-a") == before
            assert client.get(drafts, headers=headers).json()["drafts"] == [row]
            assert "Проверьте" in native("delete "+row["id"]+" 1 | 1", "business-a")
            # Feature enabled again: actual owner can edit and publish unchanged material.
            monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED","1")
            save.update(lessons=[lesson],idempotency_key="enabled-save")
            saved = client.post(path,headers=headers,json=save)
            assert saved.status_code == 200 and saved.json()["revision"] == 2, saved.text
            published = client.post(path,headers=headers,json={"action":"publish","expected_revision":2,"idempotency_key":"published"}).json()
            assert published["status"] == "active" and published["lessons"][0]["materials"] == row["lessons"][0]["materials"]
            grant("author","owner","business-a",False)
            assert "New version" not in native("open "+row["id"]+" 3","business-a")
    with SqliteEventStore(str(db)) as events:
        registry = ProgramPublicationRegistry(event_store=events,idempotency_store=claims)
        assert registry.get(tenant_id="tenant-a",business_id="business-a",program_id=row["id"]) == published
