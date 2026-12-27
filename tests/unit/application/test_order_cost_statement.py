from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from application.expense import ExpenseProjector, ExpenseRegistry, cost_digest
from application.organization.registry import OrganizationRegistry
from contracts.action_budget import ORDER_COST_CATEGORIES, valid_order_cost_request
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore


@pytest.mark.parametrize("backend",["memory","postgres"])
def test_cost_allocations_are_serialized_and_stale_costs_never_prove_margin(tmp_path,backend):
    if backend=="memory": return _assert_allocation(MemoryEventStore(),InMemoryIdempotencyStore())
    dsn=os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
    if not dsn: pytest.skip("isolated stage37 PostgreSQL DSN not supplied")
    parsed=urlparse(dsn);assert parsed.hostname=="127.0.0.1" and parsed.username=="bai_stage37" and parsed.path=="/bai_stage37_proof"
    with PostgresEventStore(dsn,enabled=True) as store:
        _assert_allocation(store,SQLiteIdempotencyStore(tmp_path/"claims.db"),dsn=dsn)


def _assert_allocation(store,claims,dsn=None):
    registry=ExpenseRegistry(event_store=store,idempotency_store=claims)
    scope=dict(tenant_id="tenant-"+uuid4().hex,business_id="business")
    prefix="api-command:"+scope["tenant_id"]+":"
    OrganizationRegistry(event_store=store,idempotency_store=claims).create(**scope,organization_id="business",idempotency_key="org")
    store.append_event({"tenant_id":scope["tenant_id"],"event_type":"admin_role_set","user_id":"admin","payload":{"business_id":"business","target_user_id":"owner","role":"owner","enabled":True}})
    registry.record(**scope,expense_id="marketing",idempotency_key="m",amount="10",currency="RUB",category="marketing",incurred_at_ms=1,recorded_at_ms=1)
    registry.record(**scope,expense_id="foreign-currency",idempotency_key="f",amount="10",currency="XTR",category="marketing",incurred_at_ms=1,recorded_at_ms=1)
    bind=lambda order:{**scope,"order_id":order,"invoice_id":"invoice-"+order,"program_id":"program","capture_id":"capture-"+order,"fulfilment_id":"fulfil-"+order,"amount_minor":40000,"currency":"RUB"}
    def request(order):
        return {"order_id":order,"anchor":cost_digest(bind(order)),"expected_statement_id":None,"confirmed":True,"costs":{**dict.fromkeys(ORDER_COST_CATEGORIES,[]),"acquisition":[{"expense_id":"marketing"}],"fulfilment":[{"receipt_ref":"doc-"+order,"amount_minor":5000}]}}
    def confirm(order):
        try:
            if dsn:
                with PostgresEventStore(dsn,enabled=True) as independent:
                    return ExpenseRegistry(event_store=independent,idempotency_store=claims).confirm_order_costs(binding=bind(order),request=request(order),actor="owner",decision_id=prefix+order,when=10)
            return registry.confirm_order_costs(binding=bind(order),request=request(order),actor="owner",decision_id=prefix+order,when=10)
        except ValueError as exc: return str(exc)
    with ThreadPoolExecutor(max_workers=2) as pool: outcomes=dict(zip(("a","b"),pool.map(confirm,("a","b")),strict=True))
    winner=next(k for k,v in outcomes.items() if v.startswith("expense:"));loser=next(k for k in outcomes if k!=winner)
    assert outcomes[loser]=="cost_expense_already_allocated" and len(registry.list_for_business(**scope))==3
    projector=ExpenseProjector(store)
    view=projector.cost_view(**scope,order_id=winner,anchor=bind(winner),eligible=True)
    assert view["owner_cost_minor"]==6000 and view["owner_attested_contribution_minor"]==34000 and not view["independent_profit_verified"]
    assert projector.cost_view(**scope,order_id=winner,anchor=bind(winner),eligible=False)["owner_attested_contribution_minor"] is None
    assert registry.confirm_order_costs(binding=bind(winner),request=request(winner),actor="owner",decision_id=prefix+winner,when=10)==outcomes[winner]
    assert projector.verify_cost_statement(bind(winner),request(winner),"owner",{"cost_statement_id":outcomes[winner],"decision_id":prefix+winner})
    assert not projector.verify_cost_statement(bind(winner),request(winner),"owner",{"cost_statement_id":outcomes[winner],"decision_id":prefix+loser})
    bad=request(loser);bad["costs"]["acquisition"]=[{"expense_id":"foreign-currency"}]
    with pytest.raises(ValueError,match="currency_mismatch"): registry.confirm_order_costs(binding=bind(loser),request=bad,actor="owner",decision_id=prefix+"foreign-currency",when=11)
    registry.void(**scope,expense_id="marketing",idempotency_key="void",occurred_at_ms=12)
    stale=projector.cost_view(**scope,order_id=winner,anchor=bind(winner),eligible=True)
    assert not stale["current"] and stale["owner_cost_minor"] is None and stale["owner_attested_contribution_minor"] is None
    assert not projector.verify_cost_statement(bind(winner),request(winner),"owner",{"cost_statement_id":outcomes[winner],"decision_id":prefix+winner})
    assert not valid_order_cost_request({**request(winner),"confirmed":False})
