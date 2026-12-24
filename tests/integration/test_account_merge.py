"""Two confirmations and one operator: rights and open leads move, through the real webhook and DecisionCore."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SECRET = "s" * 40


def test_operator_merges_two_confirmed_accounts(tmp_path):
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH"}}
    env = {**keep, "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "demo", "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(tmp_path),
           "BUSINESAIOS_DATA_DIR": str(tmp_path), "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"),
           "TENANT_ID": "tenant-a", "TELEGRAM_BOT_TOKEN": "100:test", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "TELEGRAM_WEBHOOK_SECRET": SECRET, "TG_RATE_BURST": "100", "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
           "ADMIN_USER_IDS": "100", "BAI_WEB_TEAM_ROLES_ENABLED": "1", "BAI_BUSINESS_ROLE_BINDINGS_ENABLED": "1", "BAI_SALES_BUSINESS_SCOPE_REQUIRED": "1"}
    code = "from tests.integration.test_account_merge import _full_boot; _full_boot()"
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0 and "ACCOUNTS_MERGED_THROUGH_DECISION_CORE" in result.stdout, result.stdout[-3000:] + result.stderr[-3000:]


def _full_boot():
    import asyncio

    import httpx

    from application.business_flows import sales as sl
    from application.business_flows.projection import flow_payloads
    from application.organization.account_review import review_account_consolidation
    from application.organization.registry import OrganizationRegistry
    from core.admin.roles_read_model import account_consolidation_preview, role_bindings
    from main import build_system
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime._internal.effects_clients.telegram_client import TelegramClient
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
    from runtime.entrypoints.telegram_longpoll import build_web_app

    sent = []
    TelegramClient._http_post = lambda self, **kw: sent.append(kw) or {"ok": True, "result": {"message_id": 7, "chat": {"id": 1}}}
    store, store_stack = build_canonical_ontology_event_store(None)
    core, executor, event_log, outbox, job, stack, _ = build_system(event_store=store)
    OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
        tenant_id="tenant-a", business_id="b", organization_id="b", name="Студия", idempotency_key="org-b")
    app = build_web_app(core=core, executor=executor, event_store=store, event_log=event_log, background=asyncio.Event().wait,
                        secret_token=os.environ["TELEGRAM_WEBHOOK_SECRET"], webhook_path="/telegram/webhook")
    number = [0]

    def say(user, text, status=200):
        number[0] += 1
        sent.clear()
        update = {"update_id": number[0], "message": {"message_id": number[0], "date": 1, "chat": {"id": user, "type": "private"}, "from": {"id": user}, "text": text}}

        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="https://app.example.test") as client:
                return await client.post("/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET})
        assert asyncio.run(run()).status_code == status
        return "\n".join(str(call) for call in sent)

    def fact(event_type, **payload):
        number[0] += 1
        store.append_event({"event_id": f"seed-{number[0]}", "tenant_id": "tenant-a", "user_id": "100", "source": "admin_state", "event_type": event_type,
                            "timestamp_ms": 1000 + number[0], "decision_id": "-", "correlation_id": "-", "payload": payload})

    fact("admin_role_set", target_user_id="42", role="manager", enabled=True, business_id="b")
    fact("admin_role_set", target_user_id="43", role="operator", enabled=True, business_id="b")
    for name in ("Анна", "Борис"):
        lead = sl.add_lead(name)
        fact("sales_pipeline@v1", **lead, business_id="b")
        fact("sales_pipeline@v1", step="lead_assigned", lead_id=lead["lead_id"], assignee="42" if name == "Анна" else "100", business_id="b")

    scope = {"tenant_id": "tenant-a", "business_id": "b"}
    pair = {"source_user_id": "42", "target_user_id": "43"}
    mark, review = account_consolidation_preview(store, **scope, **pair)["preview_fingerprint"], "0123456789abcdef" * 2
    review_account_consolidation(store, **scope, actor_id="100", action="request", body={"review_id": review, **pair, "preview_fingerprint": mark})
    apply = f"/accountreview {review} merge {mark} сменил номер телефона"

    shown = say(100, f"/accountreview {review}")
    assert "Новые права получателя: manager" in shown, shown
    assert "подтверждён" in say(42, f"/accountreview {review} confirm {mark}")
    assert "Нужны подтверждения обоих" in say(100, apply)
    assert "подтверждён" in say(43, f"/accountreview {review} confirm {mark}")
    say(43, apply, status=500)  # a participant is not the operator
    assert role_bindings(store, tenant_id="tenant-a", user_id="42") == {"b": {"manager"}}
    assert "истёк" in say(100, apply.replace(mark, "0" * 64))
    assert "Укажите причину" in say(100, f"/accountreview {review} merge {mark}")
    assert "Аккаунты объединены: 42 → 43" in say(100, apply)
    assert role_bindings(store, tenant_id="tenant-a", user_id="42") == {}
    assert role_bindings(store, tenant_id="tenant-a", user_id="43") == {"b": {"manager", "operator"}}
    leads = {x.name: x.assignee for x in sl.replay(flow_payloads(store, tenant_id="tenant-a", event_type="sales_pipeline@v1", business_id="b")).leads.values()}
    assert leads == {"Анна": "43", "Борис": "100"}, leads
    before = len(list(store.iter_events(tenant_id="tenant-a", start_ms=0, event_type="admin_role_set")))
    assert "Аккаунты объединены" in say(100, apply) and "выполнено" in say(100, f"/accountreview {review}")
    assert len(list(store.iter_events(tenant_id="tenant-a", start_ms=0, event_type="admin_role_set"))) == before
    print("ACCOUNTS_MERGED_THROUGH_DECISION_CORE")
    stack.close()
    store_stack.close()
