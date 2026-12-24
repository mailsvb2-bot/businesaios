"""P5-3 arch + behaviour: the business timezone has ONE owner (Organization, canonical EventStore) and every
block reads it through ``application.organization.registry.business_timezone``.

* No direct reads of the legacy writers (business_admin profile ``Catalog.timezone``, onboarding
  ``timezone_name`` settings) outside the owner/migration module.
* Every production call of a business-time function passes the timezone explicitly (no silent
  Europe/Moscow default), so a block cannot drift to a second source.
* Idempotent versioned migration, no dual write, tenant default fallback."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCAN = ("application", "runtime", "core", "interfaces", "adapters", "advisory", "bootstrap", "connectors", "crm")
# module stem -> {function: positional index of the tz parameter (None = keyword only)}
TZ_FUNCS = {
    "automation_policy": {"check": None, "in_quiet_hours": 1},
    "bookings": {"parse_slot": None, "parse_sessions": None, "reschedule": None, "fmt": 1},
    "cockpit": {"business_window": 0},
    "event_notifications": {"local_label": 1, "render": None, "reminder_text": None, "rescheduled_text": 2},
    "event_schedule_edit": {"parse_window": None, "_window": 1, "edit_message": None, "edit_result": None},
    "event_wizard": {"step": None},
    "growth_cockpit": {"business_zone": 0},
    "owner_booking_journey": {"replace_slot": None},
    "owner_panels": {"schedule_lines": 2},
    "publications": {"schedule": None, "fmt_ts": 1, "calendar_lines": None},
    "sales": {"set_next": None},
    "sales_followups": {"shift_out_of_night": 1, "plan": None},
}
CONVENTIONAL_ALIASES = {"bk": "bookings"}  # the bookings module is passed around as ``bk``
TZ_KW = {"tz", "timezone_name"}
OWNER = "application/organization/registry.py"


def _py_files():
    for top in SCAN:
        for path in sorted((ROOT / top).rglob("*.py")):
            yield path, path.relative_to(ROOT).as_posix()


def _aliases(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    modules, names = dict(CONVENTIONAL_ALIASES), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "application.business_flows":
            for a in node.names:
                if a.name in TZ_FUNCS:
                    modules[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("application.business_flows."):
            stem = node.module.rsplit(".", 1)[1]
            for a in node.names:
                if a.name in TZ_FUNCS.get(stem, {}):
                    names[a.asname or a.name] = f"{stem}.{a.name}"
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("application.business_flows.") and a.asname:
                    stem = a.name.rsplit(".", 1)[1]
                    if stem in TZ_FUNCS:
                        modules[a.asname] = stem
    return modules, names


def _passes_tz(call: ast.Call, index: int | None) -> bool:
    if any(k.arg in TZ_KW or k.arg is None for k in call.keywords):
        return True
    return index is not None and (len(call.args) > index or any(isinstance(a, ast.Starred) for a in call.args))


def test_every_business_time_call_passes_the_timezone_explicitly():
    offenders = []
    for path, rel in _py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules, names = _aliases(tree)
        own = TZ_FUNCS.get(path.stem, {}) if rel.startswith("application/business_flows/") else {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f, target = node.func, None
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in modules:
                stem = modules[f.value.id]
                target = (stem, f.attr) if f.attr in TZ_FUNCS[stem] else None
            elif isinstance(f, ast.Name) and f.id in own:
                target = (path.stem, f.id)
            elif isinstance(f, ast.Name) and f.id in names:
                target = tuple(names[f.id].split("."))
            if target and not _passes_tz(node, TZ_FUNCS[target[0]][target[1]]):
                offenders.append(f"{rel}:{node.lineno} {target[0]}.{target[1]}")
    assert not offenders, "business time without explicit tz (use business_timezone()):\n" + "\n".join(offenders)


# Files allowed to touch the legacy timezone writers or other (non-business) timezones, with the reason.
SOURCE_ALLOW = {
    OWNER: "the owner + accessor + one-time migration",
    "core/users/read_model.py": "canonical personal setting owner, not a business timezone source",
    "contracts/organization.py": "the Organization field itself",
    "application/organization/projector.py": "projects the owner's facts",
    "application/business_flows/catalog.py": "legacy business_admin profile writer (migration input, frozen when canonical)",
    "application/public_site/cta_intake.py": "legacy onboarding settings writer (history + migration input)",
    "adapters/api/fastapi/public_site_routes.py": "settings request field, redirected to the owner when canonical",
    "application/business_flows/public_events.py": "an event's OWN timezone (event data, not the business timezone)",
    "application/business_flows/donor_import.py": "an imported event's OWN timezone (event data)",
    "application/business_flows/event_notifications.py": "an event's OWN timezone (event data)",
    "application/business_flows/event_owner_flow.py": "an event's OWN timezone (event data)",
    "application/public_site/landing_content.py": "an event's OWN timezone (event data)",
    "runtime/messaging_ingress.py": "the inbound message's own timezone field (sender, not business)",
    "runtime/jobs/daily_revenue_report.py": "tenant revenue-sprint profile (tenant KV report job, not a business block)",
    "core/contracts/tenant_profile.py": "tenant revenue-sprint profile contract",
    "core/growth/ads/creative/events.py": "UTC creative event stamp",
    "main.py": "system/operator worldstate timezone (SYSTEM_TZ), not a business",
    "application/business_flows/bot_gateway.py": "publishes business_timezone() into the customer-bot context (write, key name)",
    "runtime/_internal/effects_clients/weather_client.py": "weather API query parameter",
    "interfaces/telegram/pipeline/worldstate_step.py": "the PERSON's timezone from user settings (AI worldstate), not a business",
    "interfaces/telegram/runtime/telegram_runtime_worldstate_builder.py": "the PERSON's timezone (AI worldstate), not a business",
}


def test_no_direct_reads_of_legacy_timezone_sources():
    offenders = []
    for path, rel in _py_files():
        if rel in SOURCE_ALLOW:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "timezone" and isinstance(node.ctx, ast.Load):
                offenders.append(f"{rel}:{node.lineno} .timezone")
            elif isinstance(node, ast.Constant) and node.value in {"timezone", "timezone_name"}:
                offenders.append(f"{rel}:{node.lineno} {node.value!r}")
    assert not offenders, "read the business timezone through business_timezone():\n" + "\n".join(offenders)


def test_business_time_functions_are_not_passed_uncalled():
    """``fmt_slot=bk.fmt`` would format with the silent default; bind the tz (``partial(bk.fmt, tz=tz)``)."""
    offenders = []
    for path, rel in _py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules, _ = _aliases(tree)
        ok = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        ok |= {id(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "partial" and n.args and any(k.arg in TZ_KW for k in n.keywords)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules
                    and node.attr in TZ_FUNCS[modules[node.value.id]] and id(node) not in ok):
                offenders.append(f"{rel}:{node.lineno} {modules[node.value.id]}.{node.attr}")
    assert not offenders, "\n".join(offenders)


# ---------------------------------------------------------------- behaviour
from types import SimpleNamespace  # noqa: E402

from fastapi import APIRouter, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import adapters.api.fastapi.public_site_routes as routes  # noqa: E402
from application.organization import OrganizationRegistry  # noqa: E402
from application.organization import registry as orgr  # noqa: E402
from application.public_site.cta_intake import CTALandingIntakeService  # noqa: E402
from reliability.idempotency_store import InMemoryIdempotencyStore  # noqa: E402
from runtime.handler_impl.domains.admin_ops import _tz_scope  # noqa: E402
from runtime.handler_impl.domains.business_catalog_ops import _catalog  # noqa: E402
from tests.unit.telegram_p1b.test_p1_25_26_unified_settings import Events  # noqa: E402


def _profile(events, tenant, tz, at, business_id=None):
    payload = {"step": "profile_saved", "activity": "йога", "timezone": tz, **({"business_id": business_id} if business_id else {})}
    events.append_event({"tenant_id": tenant, "event_type": "business_admin@v1", "timestamp_ms": at, "payload": payload})


@pytest.fixture
def world(monkeypatch, tmp_path):
    intake = CTALandingIntakeService(storage_path=str(tmp_path / "intake.jsonl"))
    lead = intake.submit(payload={"business_name": "Студия", "industry": "services"}, owner_account_id="owner-one")
    events = Events()
    registry = OrganizationRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())
    monkeypatch.setattr(routes, "CTALandingIntakeService", lambda *a, **k: intake)
    monkeypatch.setattr(routes, "business_owner_scope", lambda **_: (SimpleNamespace(actor_id="owner-1"), lead.tenant_id, lead.business_id))
    router = APIRouter()
    routes.register_public_site_routes(router=router, enforce_public_security=lambda **_: None,
                                       organization_registry=registry, workspace_event_store=events)
    app = FastAPI()
    app.include_router(router)
    return SimpleNamespace(http=TestClient(app), intake=intake, registry=registry, events=events, tenant=lead.tenant_id, business=lead.business_id)


def _tz(w):
    return orgr.business_timezone(w.events, tenant_id=w.tenant, business_id=w.business)


def test_flag_off_keeps_the_legacy_profile_timezone(world, monkeypatch):
    monkeypatch.delenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", raising=False)
    assert _tz(world) == "Europe/Moscow"
    _profile(world.events, world.tenant, "Asia/Yekaterinburg", 10)
    assert _tz(world) == "Asia/Yekaterinburg"
    assert orgr.business_timezone(world.events, tenant_id=world.tenant, business_id=world.business, legacy="Europe/Samara") == "Europe/Samara"


def test_canonical_owner_with_read_through_and_tenant_default(world, monkeypatch):
    monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", "1")
    monkeypatch.setenv("BAI_TENANT_DEFAULT_TIMEZONE", "Asia/Novosibirsk")
    assert _tz(world) == "Asia/Novosibirsk"  # nothing anywhere -> tenant default
    monkeypatch.setenv("BAI_TENANT_DEFAULT_TIMEZONE", "Not/AZone")
    assert orgr.tenant_default_timezone() == "Europe/Moscow"
    _profile(world.events, world.tenant, "Asia/Yekaterinburg", 10)
    assert _tz(world) == "Asia/Yekaterinburg"  # read-through until the one-time migration
    _profile(world.events, world.tenant, "Asia/Omsk", 11, business_id="another-business")
    assert _tz(world) == "Asia/Yekaterinburg"  # another business's profile is never read
    orgr.set_business_timezone(world.registry, tenant_id=world.tenant, business_id=world.business, timezone_name="Europe/Kaliningrad",
                               idempotency_key="k1", event_metadata={"actor_id": "owner"})
    assert _tz(world) == "Europe/Kaliningrad"  # the owner wins over every legacy source


def test_migration_is_one_time_idempotent_versioned_and_latest_legacy_wins(world, monkeypatch):
    monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", "1")
    _profile(world.events, world.tenant, "Asia/Yekaterinburg", 10)
    intake = {"business_settings": {"timezone_name": "Europe/Samara"}, "settings_updated_at": "2026-01-01T00:00:00+00:00"}
    tz = orgr.migrate_business_timezone(world.registry, world.events, tenant_id=world.tenant, business_id=world.business, intake=intake)
    assert tz == "Europe/Samara"  # onboarding saved later than the 1970 profile fact
    facts = len(world.events.events)
    migrated = [e for e in world.events.events if orgr.TIMEZONE_MIGRATION_VERSION in str(e)]
    assert migrated and "system:migration" in str(migrated[0])
    _profile(world.events, world.tenant, "Asia/Omsk", 2_000_000_000_000)
    assert orgr.migrate_business_timezone(world.registry, world.events, tenant_id=world.tenant, business_id=world.business) == "Europe/Samara"
    assert len(world.events.events) == facts + 1  # only the new legacy fact; the migration wrote nothing again
    assert _tz(world) == "Europe/Samara"  # legacy writes after migration are ignored


def test_telegram_profile_set_writes_only_the_owner(world, monkeypatch, tmp_path):
    monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", "1")
    env = SimpleNamespace(decision=SimpleNamespace(decision_id="dec-1"))
    body = {"tenant_id": world.tenant, "business_id": world.business, "user_id": "owner"}
    scope = _tz_scope(body, world.events, str(tmp_path / "org-idem.jsonl"), env)
    sent = []
    _catalog(lambda text, ch=None: sent.append((text, ch)), "profile_set", "йога и пилатес | Asia/Tomsk", [], 0, **scope)
    text, fact = sent[-1]
    assert "Asia/Tomsk" in text and fact["step"] == "profile_saved" and fact["timezone"] == "Europe/Moscow"  # profile fact keeps the legacy value
    assert _tz(world) == "Asia/Tomsk"
    with pytest.raises(ValueError):
        _catalog(lambda *a, **k: None, "profile_set", "x | Not/AZone", [], 0, **scope)
    unscoped = _tz_scope({"tenant_id": world.tenant, "user_id": "owner"}, world.events, str(tmp_path / "i.jsonl"), env)
    with pytest.raises(ValueError, match="выберите бизнес"):
        _catalog(lambda *a, **k: None, "profile_set", "x | Asia/Omsk", [], 0, **unscoped)
    out = []
    _catalog(lambda text, ch=None: out.append(text), "profile", "", [], 0, **_tz_scope(body, world.events, "", env))
    assert "Asia/Tomsk" in out[-1]


def test_web_settings_read_and_write_the_owner_without_dual_write(world, monkeypatch):
    monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", "1")
    view = world.http.get("/business-workspace/settings").json()
    assert view["timezone_source"] == routes.TIMEZONE_SOURCE
    before = world.intake.read_business_settings(tenant_id=world.tenant, business_id=world.business)["timezone_name"]
    body = {"business_name": "Студия", "activity_description": "йога", "timezone_name": "Asia/Irkutsk", "expected_revision": view["revision"]}
    saved = world.http.post("/business-workspace/settings", json=body, headers={"x-idempotency-key": "w1"})
    assert saved.status_code == 200 and saved.json()["timezone_name"] == "Asia/Irkutsk"
    assert world.intake.read_business_settings(tenant_id=world.tenant, business_id=world.business)["timezone_name"] == before
    assert _tz(world) == "Asia/Irkutsk" and world.http.get("/business-workspace/settings").json()["timezone_name"] == "Asia/Irkutsk"
    bad = world.http.post("/business-workspace/settings", json={**body, "timezone_name": "Mars/Base", "expected_revision": saved.json()["revision"]},
                          headers={"x-idempotency-key": "w2"})
    assert bad.status_code == 422 and _tz(world) == "Asia/Irkutsk"
