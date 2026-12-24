"""Export by a one-time link and erasure of every stored copy, through the real webhook and DecisionCore."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SECRET = "s" * 40
WORDS = "сокровенное-слово"


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_person_takes_and_erases_their_data(tmp_path, backend):
    dsn = os.environ.get("BUSINESAIOS_TEST_POSTGRES_DSN", "")
    if backend == "postgres" and not dsn:
        pytest.skip("BUSINESAIOS_TEST_POSTGRES_DSN is not set")
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH"}}
    env = {**keep, "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "demo", "STORAGE_BACKEND": backend, "DATA_DIR": str(tmp_path),
           "BUSINESAIOS_DATA_DIR": str(tmp_path), "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"),
           "TENANT_ID": "tenant-a", "TELEGRAM_BOT_TOKEN": "100:test", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "TELEGRAM_WEBHOOK_SECRET": SECRET, "TG_RATE_BURST": "100", "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
           "ADMIN_USER_IDS": "100", "PUBLIC_BASE_URL": "https://app.example.test", "BAI_PUBLIC_WEB_ENABLED": "1", "POSTGRES_DSN": dsn, "BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE": "1"}
    code = "from tests.integration.test_personal_data_rights import _full_boot; _full_boot()"
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0 and "DATA_RIGHTS_THROUGH_DECISION_CORE" in result.stdout, result.stdout[-3000:] + result.stderr[-3000:]
    if backend == "sqlite":
        left = [str(p) for p in tmp_path.rglob("*") if p.is_file() and WORDS.encode() in p.read_bytes()]
        assert not left, left


def _full_boot():
    import asyncio
    import re

    import httpx

    from application.business_flows.event_series import consent
    from main import build_system
    from runtime._internal.effects_clients.telegram_client import TelegramClient
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
    from runtime.entrypoints.telegram_longpoll import build_web_app

    sent, me = [], 700_000_000 + os.getpid()  # a new person on every run: PostgreSQL keeps earlier ones
    TelegramClient._http_post = lambda self, **kw: sent.append(kw) or {"ok": True, "result": {"message_id": 7, "chat": {"id": me}}}
    store, store_stack = build_canonical_ontology_event_store(None)
    core, executor, event_log, outbox, job, stack, _ = build_system(event_store=store)
    app = build_web_app(core=core, executor=executor, event_store=store, event_log=event_log, background=asyncio.Event().wait,
                        secret_token=os.environ["TELEGRAM_WEBHOOK_SECRET"], webhook_path="/telegram/webhook")
    number = [0]

    def http(method, path, **kw):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://app.example.test") as client:
                return await client.request(method, path, **kw)
        return asyncio.run(run())

    def say(text, user=me):
        number[0] += 1
        sent.clear()
        update = {"update_id": number[0], "message": {"message_id": number[0], "date": 1, "chat": {"id": user, "type": "private"}, "from": {"id": user}, "text": text}}
        assert http("POST", "/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}).status_code == 200
        return str(sent)

    def fact(user, payload, kind="business_admin@v1"):
        number[0] += 1
        store.append_event({"event_id": f"seed-{os.getpid()}-{number[0]}", "tenant_id": "tenant-a", "user_id": user, "source": "test", "event_type": kind,
                            "timestamp_ms": 1000 + number[0], "decision_id": "-", "correlation_id": "-", "payload": payload})

    fact("100", {"step": "manual_payment", "customer_id": str(me), "note": "оплата клиента"})
    fact("100", {"step": "manual_payment", "customer_id": "556", "note": "чужая оплата"})
    fact(str(me), {"step": "partner_unsubscribed", "partner_id": "p1"}, "partners@v1")
    fact(str(me), consent(str(me), True), "event_series@v1")
    assert say(f"Здравствуйте, {WORDS}") != "[]"

    def link():
        answer = say("/export_data")
        return "/" + re.search(r"https://app\.example\.test/(clientplatform/my-data/[\w-]+)", answer)[1]

    page = link()
    for _ in range(2):  # a preview does not spend the link
        shown = http("GET", page)
        assert shown.status_code == 200 and "Скачать архив" in shown.text and shown.headers["cache-control"].startswith("no-store")
    got = http("POST", page)
    assert got.status_code == 200 and got.headers["content-type"] == "application/zip", got.text
    data = zipfile.ZipFile(io.BytesIO(got.content)).read("my-data.json").decode()
    assert "оплата клиента" in data and "чужая оплата" not in data and json.loads(data)["sources"]["events"]["items"]
    assert page.rsplit("/", 1)[1] not in data  # only a hash of the link is ever stored
    assert http("POST", page).status_code == http("GET", page).status_code == 410
    assert http("GET", "/clientplatform/my-data/unknown").status_code == 410

    unused = link()
    assert "роль" in say("/delete_my_data ПОДТВЕРЖДАЮ", user=100)
    assert "необратимо" in say("/delete_my_data")
    done = say("/delete_my_data ПОДТВЕРЖДАЮ")
    assert "Данные удалены" in done, done
    assert http("GET", unused).status_code == 410
    mine = list(store.iter_events(tenant_id="tenant-a", start_ms=0, user_id=str(me)))
    assert [e["payload"]["step"] for e in mine if e["event_type"] == "partners@v1"] == ["partner_unsubscribed"], mine
    assert not [e for e in mine if e["event_type"] == "event_series@v1"] and WORDS not in str(mine)
    copies = core._archive._db.fetchall("SELECT envelope_json FROM decision_archive")
    held = [row for row in copies if f'"{me}"' in str(tuple(row.values()) if hasattr(row, "values") else tuple(row))]
    assert len(held) == 1, held  # the erasure itself stays accountable
    assert "Записей" in say("/export_data") and say("/start") != "[]"  # the person can come back
    print("DATA_RIGHTS_THROUGH_DECISION_CORE")
    stack.close()
    store_stack.close()
