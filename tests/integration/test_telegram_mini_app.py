"""Cockpit inside Telegram: signature check, forms, and the same DecisionCore path as in the chat."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from application.business_flows import cockpit as cp
from core.policies.telegram.routes.business_flow_routes import BUSINESS_FLOW_COMMANDS
from runtime.integration import telegram_mini_app as mini

TOKEN = "100:test"
ENV = {"BAI_TELEGRAM_MINI_APP_ENABLED": "1", "BAI_SALES_BUSINESS_SCOPE_REQUIRED": "1", "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED": "1",
       "ADMIN_USER_IDS": "100", "PUBLIC_BASE_URL": "https://app.example.test", "BAI_PUBLIC_WEB_ENABLED": "1"}


def signed(user_id=100, *, at=None, token=TOKEN, **extra):
    values = {"auth_date": str(int(at or time.time())), "user": json.dumps({"id": user_id}), **extra}
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(key, "\n".join(f"{k}={values[k]}" for k in sorted(values)).encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


def test_only_a_fresh_telegram_signature_opens_the_app():
    now = time.time()
    assert mini.verify_init_data(signed(7), bot_token=TOKEN, now=now) == 7
    for bad in ("", signed(7, token="200:other"), signed(7) + "&user=%7B%22id%22%3A1%7D", signed(7).replace("7", "8"),
                signed(7, at=now - 301), signed(7, at=now + 60), signed(-7), signed("7"), "hash=zz&auth_date=1"):
        with pytest.raises(mini.MiniAppAccessError):
            mini.verify_init_data(bad, bot_token=TOKEN, now=now)
    with pytest.raises(mini.MiniAppAccessError, match="bot_token_missing"):
        mini.verify_init_data(signed(7), bot_token="", now=now)


def test_session_is_bound_to_the_person_and_expires():
    clock, seen = [time.time()], []
    app = mini.TelegramMiniApp(process_update=seen.append, bot_token=TOKEN, clock=lambda: clock[0])
    session = app.open(signed(7))["session"]
    press = {"press": "cpm:menu", "request_id": "r" * 16}
    app.act(session, press)
    app.act(session, press)
    assert seen[0]["callback_query"]["from"]["id"] == 7 and seen[0]["update_id"] == seen[1]["update_id"]
    for bad in ("", "8" + session[1:], session[:-1] + ("0" if session[-1] != "0" else "1")):
        with pytest.raises(mini.MiniAppAccessError, match="session_invalid"):
            app.act(bad, press)
    for wrong in ({"press": "cpm:menu"}, {**press, "text": "/slots"}, {"request_id": "r" * 16}, {**press, "press": "x" * 65}):
        with pytest.raises(ValueError):
            app.act(session, wrong)
    clock[0] += mini.SESSION_TTL_S + 1
    with pytest.raises(mini.MiniAppAccessError, match="session_expired"):
        app.act(session, press)


def test_forms_lead_to_real_commands_and_real_screens():
    screens = set(cp.PARENTS) | set(cp._menus()) | {"menu"}
    for name, form in mini.forms().items():
        assert form["command"].split()[0] in BUSINESS_FLOW_COMMANDS, name
        assert set(form["screens"]) <= screens, name
        assert {m[1] for m in mini._PLACEHOLDER.finditer(form["command"])} == {f["name"] for f in form["fields"]}, name
    assert mini.build_command("price", {"offer": "Урок | 1 RUB", "amount": "1500", "currency": "RUB"}) == "/price Урок / 1 RUB | 1500 RUB"
    assert mini.build_command("slot", {"when": "2027-01-20T10:00", "minutes": "60", "title": "Йога"}) == "/add_slot 2027-01-20 10:00 60 Йога"
    for form, values in (("price", {"offer": "x", "currency": "RUB"}), ("price", {"offer": "x", "amount": "1", "currency": "BTC"}), ("nope", {})):
        with pytest.raises(ValueError):
            mini.build_command(form, values)


def test_button_appears_only_when_switched_on_with_https(monkeypatch):
    keyboard = {"inline_keyboard": [[{"text": "a", "callback_data": "b"}]]}
    monkeypatch.delenv("BAI_TELEGRAM_MINI_APP_ENABLED", raising=False)
    assert cp.with_mini_app(keyboard, "https://app.example.test") == keyboard
    monkeypatch.setenv("BAI_TELEGRAM_MINI_APP_ENABLED", "1")
    assert cp.with_mini_app(keyboard, "http://app.example.test") == keyboard
    assert cp.with_mini_app(keyboard, "https://app.example.test/")["inline_keyboard"][-1][0]["web_app"] == {
        "url": "https://app.example.test/clientplatform/cockpit"}


def test_app_passes_the_real_decision_core_and_executor(tmp_path):
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH"}}
    env = {**keep, **ENV, "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "demo", "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(tmp_path),
           "BUSINESAIOS_DATA_DIR": str(tmp_path), "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"),
           "TENANT_ID": "tenant-a", "TELEGRAM_BOT_TOKEN": TOKEN, "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "TELEGRAM_WEBHOOK_SECRET": "s" * 40, "TG_RATE_BURST": "100", "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    code = "from tests.integration.test_telegram_mini_app import _full_boot; _full_boot()"
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0 and "MINI_APP_THROUGH_DECISION_CORE" in result.stdout, result.stdout[-3000:] + result.stderr[-3000:]


def _full_boot():
    import asyncio

    import httpx

    from application.business_flows.projection import flow_payloads
    from application.organization.registry import OrganizationRegistry
    from main import build_system
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime._internal.effects_clients.telegram_client import TelegramClient
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
    from runtime.entrypoints.telegram_longpoll import build_web_app

    sent = []
    TelegramClient._http_post = lambda self, **kw: sent.append(kw) or {"ok": True, "result": {"message_id": 7, "chat": {"id": 100}}}
    store, store_stack = build_canonical_ontology_event_store(None)
    core, executor, event_log, outbox, job, stack, _ = build_system(event_store=store)
    registry = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
    for bid, name in (("b", "Студия"), ("c", "Кофейня")):
        registry.create(tenant_id="tenant-a", business_id=bid, organization_id=bid, name=name, idempotency_key=f"org-{bid}")
    app = build_web_app(core=core, executor=executor, event_store=store, event_log=event_log, background=asyncio.Event().wait,
                        secret_token=os.environ["TELEGRAM_WEBHOOK_SECRET"], webhook_path="/telegram/webhook")
    number = [0]

    class Client:
        """In-process requests on the thread that built the stores, as the server does."""

        def request(self, method, path, **kw):
            async def run():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://app.example.test") as http:
                    return await http.request(method, path, **kw)
            return asyncio.run(run())

        def get(self, path):
            return self.request("GET", path)

        def post(self, path, **kw):
            return self.request("POST", path, **kw)

    client = Client()
    sent.clear()

    def act(session, **request):
        number[0] += 1
        body = {"session": session, "request_id": f"request-{number[0]:010d}", **request}
        answer = client.post("/clientplatform/cockpit/api/act", json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()["replies"]

    page = client.get("/clientplatform/cockpit")
    assert page.status_code == 200 and "frame-ancestors https://web.telegram.org" in page.headers["content-security-policy"]
    assert client.get("/clientplatform/cockpit/app.js").status_code == client.get("/clientplatform/cockpit/app.css").status_code == 200
    assert client.post("/clientplatform/cockpit/api/open", json={"init_data": signed(token="1:x")}).status_code == 401
    assert client.post("/clientplatform/cockpit/api/act", json={"session": "100.99999999999.00", "press": "cpm:menu"}).status_code == 401
    session = client.post("/clientplatform/cockpit/api/open", json={"init_data": signed()}).json()["session"]

    choice = act(session, press="cpm:menu")
    assert "sales:biz:c" in str(choice), choice
    chosen = act(session, press="sales:biz:c")
    assert "Кофейня" in str(chosen), chosen
    menu = act(session, press="cpm:menu")
    assert "Выберите раздел" in str(menu) and "/clientplatform/cockpit" in str(menu), menu
    saved = act(session, form="price", values={"offer": "Капучино", "amount": "300", "currency": "RUB"})
    assert "Капучино" in str(saved), saved
    assert "Капучино" in str(act(session, press="cpm:prices"))
    facts = [p for p in flow_payloads(store, tenant_id="tenant-a", event_type="business_admin@v1") if "Капучино" in str(p)]
    assert len(facts) == 1 and facts[0]["business_id"] == "c", facts
    bad = client.post("/clientplatform/cockpit/api/act", json={"session": session, "request_id": "x" * 16, "form": "price", "values": {}})
    assert bad.status_code == 400 and "Заполните" in bad.text
    assert not sent, sent  # every answer was shown in the app, none was sent to the chat

    stranger = client.post("/clientplatform/cockpit/api/open", json={"init_data": signed(555)}).json()["session"]
    assert "Капучино" not in str(act(stranger, press="cpm:prices")) and "Студия" not in str(act(stranger, press="cpm:menu"))
    act(stranger, form="price", values={"offer": "Капучино", "amount": "1", "currency": "RUB"})
    assert len([p for p in flow_payloads(store, tenant_id="tenant-a", event_type="business_admin@v1") if "Капучино" in str(p)]) == 1

    # An ordinary chat message takes the same path and is answered in the chat.
    update = {"update_id": 5, "message": {"message_id": 1, "date": 1, "chat": {"id": 100, "type": "private"}, "from": {"id": 100}, "text": "/price Чай | 90 RUB"}}
    webhook = "/telegram/webhook"
    assert client.post(webhook, json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"}).status_code == 401
    assert client.post(webhook, json=update, headers={"X-Telegram-Bot-Api-Secret-Token": os.environ["TELEGRAM_WEBHOOK_SECRET"]}).status_code == 200
    assert len(sent) == 1 and "Чай" in str(sent), sent
    for form, values, screen, needle in (
        ("lead", {"name": "Анна", "source": "сайт"}, "cpm:sales", "Анна"),
        ("pay", {"offer": "Чай", "amount": "90", "currency": "RUB", "ref": "n1"}, "cpm:payments:0", "Чай"),
        ("slot", {"when": "2027-06-20T10:00", "minutes": "60", "title": "Йога"}, "cpm:bookings:0", "Йога"),
        ("ladder", {"kind": "audit", "title": "Разбор", "price": "0.3"}, "cpm:ladder", "Разбор"),
        ("partner", {"name": "Борис", "tags": "йога", "followers": "100", "basis": "existing", "contact": "@b"}, "cpm:partners:0", "Борис"),
        ("autopilot", {"state": "on"}, "cpm:automation", "Автопилот: включён"),
        ("offering", {"format": "group", "title": "Дегустация", "about": "Зёрна"}, "cpm:services", "Дегустация"),
    ):
        done = act(session, form=form, values=values)
        shown = act(session, press=screen)
        assert needle in str(shown), (form, done, shown)
    assert len(sent) == 1
    act(session, press="sales:biz:b")  # the other business sees none of it
    other = [act(session, press=screen) for screen in ("cpm:prices", "cpm:sales", "cpm:payments:0", "cpm:bookings:0", "cpm:services", "cpm:partners:0", "cpm:automation")]
    assert all(other) and not any(word in str(other) for word in ("Чай", "Анна", "Йога", "Дегустация", "Борис", "включён")), other
    print("MINI_APP_THROUGH_DECISION_CORE")
    stack.close()
    store_stack.close()
