"""One event and one SQLite store from Telegram owner commands to public and owner HTTP."""
from __future__ import annotations

import secrets
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from adapters.api.fastapi.business_workspace_event_landing_routes import (
    register_business_workspace_event_landing_routes,
)
from adapters.api.fastapi.public_site_routes import register_public_site_routes
from application.business_flows import public_events
from application.business_flows.projection import flow_payloads
from application.lead.registry import LeadRegistry
from application.organization.registry import (
    OrganizationRegistry,
    active_businesses,
    business_timezone,
    set_business_timezone,
)
from application.public_site.event_landing_registry import EventLandingRegistry
from core.policies.telegram.router import handle
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.handler_impl.domains.business_flow_ops import handle_event_series
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from security.secret_vault import InMemorySecretVault
from tests.support.owner_access import owner_access
from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding


def owner_commands(store, claims, tenant, business, actor="owner-a", *, capture=None, archive=None):
    """Only Telegram's network receipt is simulated. Commands enter through the product router."""
    if business not in active_businesses(store, tenant_id=tenant):
        OrganizationRegistry(event_store=store, idempotency_store=claims).create(
            tenant_id=tenant, business_id=business, organization_id=business, name="Школа", idempotency_key="school")
    replies = []

    def track_event(**kw):
        store.append_event({"tenant_id": tenant, **kw})
        return {"ok": True}

    def send_message(**kw):
        replies.append(kw["text"])
        if capture is not None:
            capture.append(kw)
        if kw.get("track_event_type"):
            track_event(user_id=kw["user_id"], event_type=kw["track_event_type"], payload=kw["track_payload"],
                        decision_id=kw["decision_id"], correlation_id=kw["correlation_id"])
        return {"ok": True, "router_evidence": {"source": "telegram", "message_id": len(replies)}}

    def route(text):
        cmd, _, arg = text.partition(" ")
        update = dict(cmd=cmd, args=arg, text=text) if text.startswith("/") else dict(callback_data=text, callback_query_id="cb")
        ctx = make_ctx(user_id=actor, tenant=tenant, roles=["owner"], product={"product_id": "organization_platform"},
                       settings={"sales:business": {"business_id": business}}, **update)
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "event_series@v1" and payload["business_id"] == business
        decision = SimpleNamespace(action=action, decision_id=uuid4().hex, correlation_id=uuid4().hex, payload=payload)
        if archive is not None:
            archive[decision.decision_id] = SimpleNamespace(decision=decision)
        result = handle_event_series({**payload, "tenant_id": tenant}, SimpleNamespace(send_message=send_message, track_event=track_event),
                                     SimpleNamespace(decision=decision), event_store=store)
        assert result["ok"], result
        return replies[-1]

    return route


def create_webinar(route, store, tenant, business):
    result = route("/event_create Цвет и свет | 2090-02-01 19:00 | Europe/Moscow")
    assert "Опубликовано" in result, result
    events = public_events.replay(flow_payloads(store, tenant_id=tenant, event_type="event_series@v1")).events
    event, = [e for e in events.values() if e.business_id == business]
    assert "обновлена" in route(f"/event_room_set {event.slug} | https://example.org/room")
    assert "обновлена" in route(f"/event_offer_set {event.slug} | https://example.org/course")
    return event


@pytest.mark.parametrize("finish", ["withdraw", "unpublish", "cancel_webinar"])
def test_bot_owner_to_landing_to_participant_and_back(tmp_path, monkeypatch, finish):
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", secrets.token_hex(24))
    monkeypatch.setenv("BAI_EVENT_REMINDER_CONSENT_ENABLED", "1")
    monkeypatch.setenv("BAI_EVENT_REGISTRATION_LINKS_ENABLED", "1")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test-pepper"))
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    tenant, business = "tenant-a", "business-a"
    def headers(scope):
        _, key = policy.issue_owner_session(tenant_id=tenant, business_id=scope, subject="owner-a")
        return {"X-API-Key": key}

    owner, other = headers(business), headers("business-b")
    vault, audit = InMemorySecretVault(), []
    claims = SQLiteIdempotencyStore(tmp_path / "claims.db")
    path = str(tmp_path / "events.db")
    with SqliteEventStore(path) as store:
        route = owner_commands(store, claims, tenant, business)
        owner_access(store, tenant, "business-b", True)
        assert "Недостаточно прав" in route("/event_create Цвет и свет | 2090-02-01 19:00 | Europe/Moscow")
        owner_access(store, tenant, business, True)
        event = create_webinar(route, store, tenant, business)
        monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", "1")
        set_business_timezone(OrganizationRegistry(event_store=store, idempotency_store=claims),
                              tenant_id=tenant, business_id=business, timezone_name="Asia/Yekaterinburg",
                              idempotency_key="change-business-zone", event_metadata={"actor_id": "owner-a"})
    with SqliteEventStore(path) as store:
        assert business_timezone(store, tenant_id=tenant, business_id=business) == "Asia/Yekaterinburg"
        route = owner_commands(store, claims, tenant, business)
        leads = LeadRegistry(event_store=store, idempotency_store=claims)
        registry = EventLandingRegistry(event_store=store, idempotency_store=claims, lead_registry=leads, pii_vault=vault)
        app, router = FastAPI(), APIRouter()
        register_business_workspace_event_landing_routes(router=router, auth_bundle=auth, event_landing_registry=registry)
        register_business_workspace_acquisition_routes(router=router, auth_bundle=auth, event_landing_registry=registry, event_store=store)
        register_public_site_routes(router=router, enforce_public_security=lambda **kw: audit.append(kw), event_landing_registry=registry)
        app.include_router(router)
        base = "/business-workspace/event-landings"
        edit = f"{base}/{event.event_id}"
        public = f"/public-site/events/{tenant}/{business}/{event.event_id}"
        with TestClient(app, base_url="https://testserver") as client:
            lookup = base + "?include_webinars=true"
            assert client.get(lookup, headers=other).json()["webinars"] == []
            result = client.get(lookup, headers=owner)
            template, = result.json()["webinars"]
            assert "example.org" not in result.text and template["event_id"] == event.event_id
            assert template["timezone"] == "Europe/Moscow" and template["when"] == "01.02.2090 19:00"
            data = {"action": "create", "webinar": True, "content": template["content"], "idempotency_key": "create"}
            assert client.post(edit, headers=other, json=data).status_code == 422
            assert client.post(edit, headers=owner, json=data).json()["webinar"]
            assert client.get(public).status_code == 404
            assert client.post(edit, headers=owner, json={"action": "publish", "expected_revision": 1,
                                                        "idempotency_key": "publish"}).is_success
            promotion_path = "/business-workspace/acquisition-plan"
            promotion_input = {"target_customers": 10, "total_budget": 300, "daily_budget": 20, "target_days": 30,
                               "cost_per_entry": 10, "gross_margin_ltv": 300, "expected_monthly_margin_per_customer": 50,
                               "stages": [{"name": "lead_to_customer", "conversion_rate": .5, "avg_stage_days": 3, "touchpoints": 1}],
                               "event_selection": {"event_id": event.event_id, "revision": client.get(edit, headers=owner).json()["revision"]}}
            promotion = client.post(promotion_path, headers=owner, json=promotion_input)
            assert promotion.status_code == 200 and promotion.json()["event_destination"]["event_id"] == event.event_id
            assert client.post(promotion_path, headers=other, json=promotion_input).status_code == 404
            landing = client.get(public)
            assert "example.org" not in landing.text and event.slug not in landing.text
            secret = secrets.token_hex(32)
            def signup(key, version=landing.json()["reminder_consent"]["version"]):
                return client.post(public + "/registrations", headers={"X-Idempotency-Key": uuid4().hex},
                    json={"email": "anna@example.test", "consent": True, "participant_key": key, "reminder_consent": True,
                          "reminder_consent_version": version})

            assert signup(secrets.token_hex(32), "expired-consent").status_code == 422
            assert client.get(edit + "/registrations/summary", headers=owner).json()["registrations"] == 0
            receipt = signup(secret).json()
            assert receipt["personal_page"] and receipt["reminder_contact_stored"] and not receipt["delivery_enabled"]
            assert signup(secret).json() == receipt
            assert not signup(secrets.token_hex(32)).json()["personal_page"]
            rid = receipt["registration_id"]
            ticket = rid.removeprefix("registration:") + "." + secret
            def use(action, **kw):
                return client.post(public + "/participant", json={"action": action, "ticket": ticket, **kw})

            assert use("view", ticket=rid).status_code == 404
            assert use("view", ticket=ticket[:65] + secrets.token_hex(32)).status_code == 404
            assert client.post(public.replace(business, "business-b") + "/participant",
                               json={"ticket": ticket, "action": "join", "position": 1}).status_code == 404
            personal = use("view")
            assert "example.org" not in personal.text and "no-store" in personal.headers["Cache-Control"]
            assert personal.json()["timezone"] == "Europe/Moscow"
            assert personal.json()["sessions"][0]["start"] == "01.02.2090 19:00"
            assert use("join", position=True).status_code == use("join", position=2).status_code == 404
            assert use("join", position=1).json()["url"] == "https://example.org/room"
            assert use("offer").json()["url"] == "https://example.org/course"
            route(f"/event_room_set {event.slug} | https://example.org/new-room")
            route(f"/event_offer_set {event.slug} | https://example.org/new-course")
            assert use("join", position=1).json()["url"] == "https://example.org/new-room"
            assert use("offer").json()["url"] == "https://example.org/new-course"
            before_schedule = use("view").json()["schedule_revision"]
            assert "сохранено" in route(f"/event_session_set {event.slug} | {before_schedule} | 1 | 2090-02-02 20:17 | 75 | https://example.org/room-new-date")
            assert "сохранено" in route(f"/event_session_set {event.slug} | {before_schedule+1} | 2 | 2090-02-03 18:45 | 45 | https://example.org/room-day-two")
            upcoming = use("view").json()
            assert [s["start"] for s in upcoming["sessions"]] == ["02.02.2090 20:17", "03.02.2090 18:45"]
            assert upcoming["sessions"][0]["end"] == "02.02.2090 21:32"
            assert use("join", position=1, schedule_revision=before_schedule).status_code == 404
            assert use("join", position=1, schedule_revision=upcoming["schedule_revision"]).json()["url"] == "https://example.org/room-new-date"
            assert use("join", position=2, schedule_revision=upcoming["schedule_revision"]).json()["url"] == "https://example.org/room-day-two"
            public_schedule = client.get(public).json()["schedule"]
            assert public_schedule == {k: upcoming[k] for k in ("timezone", "offer", "schedule_revision", "sessions")}
            assert "example.org" not in str(public_schedule)
            assert "сохранено" in route(f"/event_session_remove {event.slug} | {upcoming['schedule_revision']} | 2")
            assert len(use("view").json()["sessions"]) == 1
            summary = edit + "/registrations/summary?include_activity=true"
            current = client.get(summary, headers=owner).json()
            assert current["joins"] == current["offers"] == current["active"] == 1
            assert client.get(summary, headers=other).status_code == 404
            assert "Запросов входа — 1, предложения — 1" in route("/event_live " + event.slug)
            assert len(leads.list_for_business(tenant_id=tenant, business_id=business)) == 1
            assert use("revoke").json()["contact_deleted"] and not use("view").json()["reminders"]
            assert signup(secret).json()["reminder_contact_stored"]
            if finish == "withdraw":
                monkeypatch.setenv("BAI_EVENT_REMINDER_CONSENT_ENABLED", "0")
                assert use("cancel").json()["status"] == use("cancel").json()["status"] == "cancelled"
                assert not any(r.is_active() for r in vault.list_records())
                assert signup(secret).status_code == 422
                assert "с сайта — 0, отменено — 1" in route("/event_live " + event.slug)
                assert client.get(summary, headers=owner).json()["active"] == 0
            elif finish == "unpublish":
                assert client.post(edit, headers=owner, json={"action": "unpublish", "expected_revision": 1,
                                                              "idempotency_key": "hide"}).is_success
            else:
                assert "отменено" in route("pev:cancel_yes:" + event.slug)
                assert client.get(public).status_code == 404
                owner_page = client.get(edit, headers=owner).json()
                assert owner_page["webinar_available"] is False and owner_page["advertising_destination"] is None
                assert client.post(promotion_path, headers=owner, json=promotion_input).status_code == 409
            assert use("view").status_code == use("offer").status_code == use("join", position=1).status_code == 404
            if finish != "withdraw":
                assert use("settings").json() == {"status": "registered", "reminders": True}
                assert use("revoke").json()["contact_deleted"]
                assert use("cancel").json()["status"] == "cancelled"
            assert not any(r.is_active() for r in vault.list_records())
            assert use("settings").status_code == 404
            assert any(r["route_path"].endswith("/participant") for r in audit)
            owner_access(store, tenant, business, False)
            assert "Недостаточно прав" in route("/event_live " + event.slug)
            with pytest.raises(PermissionError):
                registry.reminder_plan(tenant_id=tenant, business_id=business, event_id=event.event_id, registration_id=rid)
            evidence = str(list(store.iter_events(tenant_id=tenant, start_ms=0))) + str(audit)
            assert secret not in evidence and "anna@example.test" not in evidence


@pytest.mark.parametrize('channel', ['telegram', 'vk', 'max'])
def test_messenger_webinar_signup_recovers_crm_and_projection_after_restart(tmp_path, monkeypatch, channel):
    from crm.customer_registry import CustomerRegistry
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state

    monkeypatch.setenv('ADMIN_USER_IDS', '')
    monkeypatch.setenv('ADMIN_IDS', '')
    monkeypatch.setenv('BAI_BUSINESS_ROLE_BINDINGS_ENABLED', '1')
    tenant, business = 'tenant-a', 'business-a'
    claims = SQLiteIdempotencyStore(tmp_path / 'retry-claims.db')
    vault = InMemorySecretVault()
    db_path = str(tmp_path / 'retry-events.db')
    with SqliteEventStore(db_path) as store:
        owner = owner_commands(store, claims, tenant, business)
        owner_access(store, tenant, business, True)
        event = create_webinar(owner, store, tenant, business)

    calls, replies = [], []
    mail = 'recovery@example.test'
    def run(store, user, text, *, fail_crm=False, fail_projection=False):
        inbound = map_inbound_to_world_state(InboundMessage(tenant_id=tenant, channel=channel, user_id=user,
            text=text, verified_business_id=business, transport_message_id=uuid4().hex))
        session = inbound.session
        ctx = make_ctx(user_id=user, tenant=tenant, roles=[], product=inbound.product, session=session,
                       cmd=session['command'], args=session['args'], text=text, callback_data=session['callback_data'])
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == 'event_series@v1' and payload['business_id'] == business
        reg = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        def crm(**kw):
            calls.append(kw)
            if fail_crm:
                return {'ok': False, 'reason': 'crm_unavailable'}
            kwargs = {k: kw[k] for k in ('tenant_id', 'business_id', 'channel', 'external_subject', 'display_name', 'correlation_id')}
            customer = reg.ensure_customer_identity(**kwargs).customer
            return {'ok': True, 'customer_id': customer.customer_id}
        def track_event(**kw):
            if fail_projection and kw['payload']['step'] == 'pub_registration_customer':
                return {'ok': False}
            store.append_event({'tenant_id': tenant, **kw})
            return {'ok': True}
        def send(**kw):
            replies.append(kw)
            if kw.get('track_event_type'):
                track_event(user_id=kw['user_id'], event_type=kw['track_event_type'], payload=kw['track_payload'],
                            decision_id=kw['decision_id'], correlation_id=kw['correlation_id'])
            return {'ok': True, 'router_evidence': {'source': channel, 'message_id': len(replies)}}
        decision = SimpleNamespace(action=action, decision_id=uuid4().hex, correlation_id=uuid4().hex, payload=payload)
        result = handle_event_series(payload, SimpleNamespace(send_message=send, track_event=track_event, ensure_customer_identity=crm),
                                     SimpleNamespace(decision=decision), event_store=store)
        return result, replies[-1]['text']

    register = f'/event_register {event.slug} | Анна | {mail}'
    with SqliteEventStore(db_path) as store:
        assert 'crm_unavailable' in run(store, '77', register, fail_crm=True)[1]
        run(store, '88', register)
        run(store, '77', register.replace(mail, 'other@example.test'))
        assert len(calls) == 1
    with SqliteEventStore(db_path) as store:
        assert 'Привязка клиента не сохранена' in run(store, '77', register, fail_projection=True)[1]
        assert len(calls) == 2
        customer = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        rows = customer.list_customers(tenant_id=tenant, business_id=business)
        assert len(rows) == 1
        cid = rows[0].customer_id
    with SqliteEventStore(db_path) as store:
        assert 'Клиент привязан' in run(store, '77', register)[1]
        assert 'уже зарегистрированы' in run(store, '77', register)[1]
        assert len(calls) == 3
        board = public_events.replay(flow_payloads(store, tenant_id=tenant, event_type='event_series@v1'))
        reg, = board.registrations.values()
        assert reg.customer_id == cid and reg.registered_by == f'{channel}:77'
        links = run(store, '77', f'/event_links {event.slug}')[1]
        assert '/event_verify ecv_' in links
        token = links.split(channel + ': /event_verify ')[1].split()[0]
        assert 'придут сюда' in run(store, '77', '/event_verify ' + token)[1]
        history = flow_payloads(store, tenant_id=tenant, event_type='event_series@v1')
        assert sum(p['step'] == 'pub_registration' for p in history) == 1
        assert sum(p['step'] == 'pub_registration_customer' for p in history) == 1
        assert mail not in str(history) and token not in str(history)
