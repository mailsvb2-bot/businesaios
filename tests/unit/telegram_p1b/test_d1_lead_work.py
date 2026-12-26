"""D1: owner/assignee, notes, stage and next contact on the canonical LeadRegistry via the executor."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from application.lead.registry import LeadRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains import business_flow_ops as ops
from runtime.platform.event_store.memory_event_store import MemoryEventStore

T, B = "t1", "b1"


def _registry(events):
    return LeadRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())


def _seed(events):
    reg = _registry(events)
    reg.create(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="c1", source="telegram", status="new",
               customer_id="c-1", conversation_id="conv-1", channel="telegram")
    reg.create(tenant_id=T, business_id="b2", lead_id="L1", idempotency_key="c2", source="vk", status="new")
    return reg


def test_registry_records_work_and_projects_it():
    events = MemoryEventStore()
    reg = _seed(events)
    reg.record_work(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="w1", actor_id="100", assignee="100")
    reg.record_work(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="w2", actor_id="100", note="перезвонить  после 18")
    reg.record_work(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="w3", actor_id="100", status="qualified", next_contact_at_ms=5_000)
    lead = reg.get(tenant_id=T, business_id=B, lead_id="L1")
    assert (lead.assignee, lead.status, lead.next_contact_at_ms) == ("100", "qualified", 5_000)
    assert lead.customer_id == "c-1"  # binding untouched
    notes = reg.notes(tenant_id=T, business_id=B, lead_id="L1")
    assert [(n["text"], n["by"]) for n in notes] == [("перезвонить после 18", "100")]
    reg.record_work(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="w4", actor_id="100", clear_assignee=True, clear_next_contact=True)
    lead = reg.get(tenant_id=T, business_id=B, lead_id="L1")
    assert lead.assignee is None and lead.next_contact_at_ms is None
    other = reg.get(tenant_id=T, business_id="b2", lead_id="L1")
    assert other.assignee is None and other.status == "new"  # other business untouched
    with pytest.raises(ValueError):
        reg.record_work(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="w5", actor_id="100")


class Effects:
    def __init__(self):
        self.sent = []

    def send_message(self, **kw):
        self.sent.append(kw)
        return {"ok": True}


ENV = SimpleNamespace(decision=SimpleNamespace(decision_id="d-1", correlation_id="c-1"))


def _run(events, tmp_path, op, data, *, decision="d-1", user="100", business=B):
    env = SimpleNamespace(decision=SimpleNamespace(decision_id=decision, correlation_id="c"))
    body = {"tenant_id": T, "user_id": user, "business_id": business, "channel": "web", "op": op, "arg": json.dumps({"lead_id": "L1", **data})}
    return ops.handle_sales_pipeline(body, Effects(), env, event_store=events, lead_idempotency_path=str(tmp_path / "lead-idem.jsonl"))


def test_executor_ops_are_flagged_and_write_only_through_the_registry(tmp_path, monkeypatch):
    events = MemoryEventStore()
    _seed(events)
    monkeypatch.delenv("BAI_LEAD_WORK_ENABLED", raising=False)
    assert _run(events, tmp_path, "crm_take", {})["reason"] == "lead_work_disabled"
    monkeypatch.setenv("BAI_LEAD_WORK_ENABLED", "1")
    out = _run(events, tmp_path, "crm_take", {}, decision="d-1")
    assert out["ok"] and out["lead"]["assignee"] == "100"
    assert _run(events, tmp_path, "crm_assign", {"assignee": "999"}, decision="d-2")["reason"] == "assignee_not_member"
    assert _run(events, tmp_path, "crm_stage", {"stage": "bogus"}, decision="d-3")["reason"] == "lead_stage_unknown"
    assert _run(events, tmp_path, "crm_stage", {"stage": "offer_presented"}, decision="d-4")["lead"]["sales_stage"] == "offer_presented"
    assert _run(events, tmp_path, "crm_next", {"next_contact_at_ms": 7_000}, decision="d-5")["lead"]["next_contact_at_ms"] == 7_000
    assert _run(events, tmp_path, "crm_note", {"note": "ждёт счёт"}, decision="d-6")["ok"]
    assert _run(events, tmp_path, "crm_take", {}, business="")["reason"] == "business_scope_required"
    replay = _run(events, tmp_path, "crm_note", {"note": "ждёт счёт"}, decision="d-6")  # same decision -> idempotent
    assert replay["ok"]
    notes = _registry(events).notes(tenant_id=T, business_id=B, lead_id="L1")
    assert [n["text"] for n in notes] == ["ждёт счёт"]


def test_catalog_accepts_business_id_for_sales_pipeline():
    from core.actions.catalog_groups import governance_catalog

    entry = governance_catalog()["sales_pipeline@v1"]
    assert "business_id" in str(entry)


def test_leads_route_exposes_work_fields_only_when_enabled(monkeypatch):
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    import adapters.api.fastapi.business_workspace_commercial_routes as cr

    events = MemoryEventStore()
    reg = _seed(events)
    reg.record_work(tenant_id=T, business_id=B, lead_id="L1", idempotency_key="w1", actor_id="100", assignee="100", note="n1")
    from application.organization.registry import OrganizationRegistry
    OrganizationRegistry(event_store=events,idempotency_store=InMemoryIdempotencyStore()).create(tenant_id=T,business_id=B,organization_id=B,idempotency_key="org")
    events.append_event({"tenant_id":T,"event_type":"admin_role_set","user_id":"admin","payload":{"target_user_id":"100","business_id":B,"role":"owner","enabled":True}})
    monkeypatch.setattr(cr, "business_owner_scope", lambda **_: (SimpleNamespace(actor_id="100",subject="100",metadata={"principal_kind":"user"},scopes=()), T, B))
    router = APIRouter()
    cr.register_business_workspace_commercial_routes(router=router, auth_bundle=None, purchases=SimpleNamespace(leads=reg), event_store=events)
    app = FastAPI()
    app.include_router(router)
    http = TestClient(app)
    monkeypatch.delenv("BAI_LEAD_WORK_ENABLED", raising=False)
    off = http.get("/business-workspace/commercial/leads").json()
    assert "work" not in off and "assignee" not in off["leads"][0]
    monkeypatch.setenv("BAI_LEAD_WORK_ENABLED", "1")
    on = http.get("/business-workspace/commercial/leads").json()
    assert on["leads"][0]["assignee"] == "100" and on["leads"][0]["notes"][0]["text"] == "n1"
    assert on["work"]["action_type"] == "sales_pipeline@v1" and on["work"]["business_id"] == B and on["work"]["actor_id"] == "100"
    assert on["work"]["assignees"] == {"100":["owner"]}
    events.append_event({"tenant_id":T,"event_type":"admin_role_set","user_id":"admin","payload":{"target_user_id":"100","business_id":B,"role":"owner","enabled":False}})
    assert http.get("/business-workspace/commercial/leads").status_code==403


def test_assignable_team_is_current_business_not_tenant_aggregate():
    from application.lead.registry import crm_assignable_members, owner_note_text

    events = MemoryEventStore()
    for uid,scope,on in (("current",B,True),("other","b2",True),("global","",True),("revoked",B,True),("revoked",B,False)):
        events.append_event({"tenant_id":T,"event_type":"admin_role_set","user_id":"admin","payload":{
            "target_user_id":uid,"business_id":scope,"role":"operator","enabled":on}})
    assert crm_assignable_members(events,T,B)=={"current":["operator"],"global":["operator"]}
    assert crm_assignable_members(events,T,"b2")=={"other":["operator"],"global":["operator"]}
    assert owner_note_text("Проверить   заказ")=="Проверить заказ"
    assert owner_note_text("test@example.org") is None
    assert owner_note_text("token: fake_secret") is None
