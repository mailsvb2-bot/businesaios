from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from typing import Any

from application.ontology import (
    EventFactLifecycleWriter,
    clamp_event_fact_time_ms,
    read_event_fact_rows,
    unique_initial_creation,
)
from application.ontology import nonnegative_event_fact_time_ms as _nonnegative_ms
from contracts.action_budget import ORDER_COST_CATEGORIES, valid_order_cost_request
from core.finance.enums import ExpenseCategory, ExpenseLifecycleStatus
from core.finance.money import fact_currency, positive_fact_decimal
from core.finance.types import Expense
from reliability.idempotency_contract import IdempotencyStore

EXPENSE_SCHEMA_VERSION = 1
EXPENSE_RECORDED = "expense.recorded"
EXPENSE_VOIDED = "expense.voided"
EXPENSE_FACT_TYPES = frozenset({EXPENSE_RECORDED, EXPENSE_VOIDED})
CANON_EXPENSE_PROJECTOR = True
CANON_EXPENSE_LIFECYCLE_OWNER = True


class ExpenseNotFound(LookupError):
    pass


class ExpenseHistoryInvariantViolation(RuntimeError):
    pass


def _category(value: ExpenseCategory | str) -> ExpenseCategory:
    try:
        return value if isinstance(value, ExpenseCategory) else ExpenseCategory(str(value))
    except ValueError as exc:
        raise ValueError("expense category is invalid") from exc


def _schema(payload: dict[str, object]) -> None:
    if payload.get("schema_version") != EXPENSE_SCHEMA_VERSION:
        raise ExpenseHistoryInvariantViolation("expense schema version is unsupported")


ORDER_COST_STATEMENT = "expense.order_cost_statement"
_COST_EXPENSE_CATEGORY = dict(acquisition=("marketing",), fulfilment=("operations","payroll"), psp_fee=("operations",), tax=("tax",), overhead=("operations","payroll","tools"), other=("other",))
def cost_digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def _receipt_expense_id(scope,ref):
    return "order-cost-"+cost_digest([scope["tenant_id"],scope["business_id"],ref])

def _cost_lock(store, tenant_id, business_id, *, shared=False):
    return store.serialized_effect("expense-order-cost:"+cost_digest([tenant_id,business_id]),shared=shared)

def _cost_minor(expense, currency, kind, cutoff=None):
    minor = expense.amount*(100 if currency!="XTR" else 1)
    return int(minor) if (expense.lifecycle_status is ExpenseLifecycleStatus.RECORDED and expense.currency==currency and expense.category.value in _COST_EXPENSE_CATEGORY[kind]
        and minor==minor.to_integral_value() and 0<minor<10**12 and (cutoff is None or expense.incurred_at_ms<=cutoff)) else None

def _expense_option(expense):
    return {"expense_id":expense.expense_id,"category":expense.category.value,"amount":format(expense.amount,"f"),"currency":expense.currency}


class ExpenseProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, expense_id: str | None = None) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=EXPENSE_FACT_TYPES, entity_id=expense_id,
            source_contract=("expense_registry", ExpenseHistoryInvariantViolation, "expense fact has a non-canonical source"),
        )

    def _statements(self, **scope):
        return read_event_fact_rows(self._events, **scope, fact_types=frozenset({ORDER_COST_STATEMENT}), source_contract=("expense_registry",ExpenseHistoryInvariantViolation,"cost statement source invalid"), include_command=True, order_by_append=True)

    def _cost_inventory(self, scope, order_id):
        statements = self._statements(**scope)
        current = next((r for r in reversed(statements) if r["entity_id"]==order_id),None)
        return current, {eid for r in statements if r["entity_id"]!=order_id for ids in r["payload"]["costs"].values() for eid in ids or ()}

    def _cost_inputs(self, anchor, costs, *, cutoff=None):
        if set(costs)!=set(ORDER_COST_CATEGORIES) or anchor["currency"] not in {"RUB","XTR"}: raise ValueError("cost_scope_invalid")
        scope = {k:anchor[k] for k in ("tenant_id","business_id")}
        rows = {}
        for kind, ids in costs.items():
            if ids is None: rows[kind]=None; continue
            values=[]
            for expense_id in ids:
                expense=self.get(**scope,expense_id=expense_id)
                minor=_cost_minor(expense,anchor["currency"],kind,cutoff)
                provenance=read_event_fact_rows(self._events,**scope,entity_id=expense_id,fact_types=frozenset({EXPENSE_RECORDED}),include_provenance=True)[0]["provenance"]
                if expense_id.startswith("order-cost-") and (provenance.get("binding")!=anchor or provenance.get("kind")!=kind): raise ValueError("cost_receipt_scope_mismatch")
                if minor is None:
                    raise ValueError("cost_expense_not_current_or_currency_mismatch")
                values.append({"expense_id":expense_id,"amount_minor":minor,"updated_at_ms":expense.updated_at_ms})
            rows[kind]=values
        return rows

    def verify_cost_statement(self, binding, req, actor, details):
        scope={k:binding[k] for k in ("tenant_id","business_id")}
        with _cost_lock(self._events,**scope,shared=True):
            rows=self._statements(**scope,entity_id=binding["order_id"])
            if not rows: return False
            current=rows[-1];payload=current["payload"]
            expected={k:None if entries is None else [x.get("expense_id") or _receipt_expense_id(scope,x["receipt_ref"]) for x in entries] for k,entries in req["costs"].items()}
            if current["fact_id"]!=details.get("cost_statement_id") or current["decision_id"]!=details.get("decision_id") or current["actor_id"]!=actor or payload["binding"]!=binding or payload["request_hash"]!=cost_digest(req) or payload["costs"]!=expected: return False
            try: inputs=self._cost_inputs(binding,expected)
            except (LookupError,ValueError): return False
            return inputs==payload["inputs"] and all("amount_minor" not in x or actual["amount_minor"]==x["amount_minor"] for k,entries in req["costs"].items() for x,actual in zip(entries or (),inputs[k] or (),strict=True))

    def cost_view(self, *, tenant_id, business_id, order_id, anchor, eligible, expense_kind=None, expense_page=0, expense_ids=(), now_ms=None):
        scope=dict(tenant_id=tenant_id,business_id=business_id)
        with _cost_lock(self._events,**scope,shared=True):
            current, allocated=self._cost_inventory(scope,order_id)
            available=[e for e in self.list_for_business(**scope) if not e.expense_id.startswith("order-cost-") and e.expense_id not in allocated]
            matched=[_expense_option(e) for e in available if expense_kind is None or anchor and _cost_minor(e,anchor["currency"],expense_kind,now_ms) is not None]
            selected=[_expense_option(e) for e in available if e.expense_id in expense_ids and anchor and any(_cost_minor(e,anchor["currency"],kind,now_ms) is not None for kind in ORDER_COST_CATEGORIES)]
            inputs=None
            if current and anchor and current["payload"]["binding"]==anchor:
                try:
                    candidate=self._cost_inputs(anchor,current["payload"]["costs"])
                    if candidate==current["payload"]["inputs"]: inputs=candidate
                except (LookupError,ValueError): pass
            total=sum(x["amount_minor"] for rows in inputs.values() for x in rows) if inputs is not None and all(rows is not None for rows in inputs.values()) else None
            return {"anchor":cost_digest(anchor) if anchor else None,"statement_id":current["fact_id"] if current else None,"statement_decision_id":current["decision_id"] if current else None,
                "inputs":current["payload"]["inputs"] if current else None,"current":inputs is not None,"owner_cost_minor":total,
                "owner_attested_contribution_minor":anchor["amount_minor"]-total if eligible and total is not None else None,
                "available_expenses":matched[expense_page*100:(expense_page+1)*100],"independent_profit_verified":False,
                **({"expense_catalog":{"kind":expense_kind,"page":expense_page,"total":len(matched),"revision":cost_digest([scope,order_id,anchor,current["fact_id"] if current else None,expense_kind,matched])}} if expense_kind is not None else {}),
                **({"expense_selection":selected} if expense_ids else {})}

    def get(self, *, tenant_id: str, business_id: str, expense_id: str) -> Expense:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, expense_id=expense_id)
        return self._project(facts,tenant_id,business_id,expense_id)

    def _project(self, facts, tenant_id, business_id, expense_id):
        if not facts:
            raise ExpenseNotFound(f"expense not found: {expense_id}")
        recorded = unique_initial_creation(facts, EXPENSE_RECORDED, violation=ExpenseHistoryInvariantViolation("expense history must begin with exactly one recorded fact"))
        payload = dict(recorded["payload"])
        _schema(payload)
        try:
            amount = positive_fact_decimal(payload.get("amount", ""), fact="expense")
            currency = fact_currency(str(payload.get("currency") or ""), fact="expense")
            category = _category(str(payload.get("category") or ""))
            incurred_at_ms = _nonnegative_ms(payload.get("incurred_at_ms"), "incurred_at_ms")
        except (TypeError, ValueError) as exc:
            raise ExpenseHistoryInvariantViolation("expense recorded payload is invalid") from exc
        expense = Expense(
            expense_id=str(expense_id), tenant_id=str(tenant_id), business_id=str(business_id),
            amount=amount, currency=currency, category=category, incurred_at_ms=incurred_at_ms,
            created_at_ms=int(recorded["event_time_ms"]), updated_at_ms=int(recorded["event_time_ms"]),
        )
        for row in facts[1:]:
            payload = dict(row["payload"])
            _schema(payload)
            if expense.lifecycle_status is ExpenseLifecycleStatus.VOIDED:
                raise ExpenseHistoryInvariantViolation("expense history continues after void")
            if row["fact_type"] != EXPENSE_VOIDED:
                raise ExpenseHistoryInvariantViolation("expense history contains an unknown transition")
            when = int(row["event_time_ms"])
            expense = replace(
                expense,
                lifecycle_status=ExpenseLifecycleStatus.VOIDED,
                updated_at_ms=max(expense.updated_at_ms, when),
                voided_at_ms=when,
            )
        return expense

    def list_for_business(self, *, tenant_id: str, business_id: str, include_voided: bool = False) -> tuple[Expense, ...]:
        grouped = {}
        for row in self._facts(tenant_id=tenant_id,business_id=business_id):
            grouped.setdefault(str(row["entity_id"]),[]).append(row)
        expenses = (self._project(grouped[eid],tenant_id,business_id,eid) for eid in sorted(grouped))
        return tuple(e for e in expenses if include_voided or e.lifecycle_status is ExpenseLifecycleStatus.RECORDED)


class ExpenseRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._events = event_store
        self._projector = ExpenseProjector(event_store)
        self._writer = EventFactLifecycleWriter(
            event_store=event_store,
            idempotency_store=idempotency_store,
            namespace="expense_fact",
            source="expense_registry",
            id_prefix="expense",
        )

    _time = staticmethod(clamp_event_fact_time_ms)

    @staticmethod
    def _payload(expense: Expense) -> dict[str, object]:
        return {
            "schema_version": EXPENSE_SCHEMA_VERSION,
            "amount": format(expense.amount, "f"),
            "currency": expense.currency,
            "category": expense.category.value,
            "incurred_at_ms": int(expense.incurred_at_ms),
        }

    @staticmethod
    def _state_token(expense: Expense) -> str:
        return "|".join((
            expense.lifecycle_status.value,
            str(expense.updated_at_ms),
            format(expense.amount, "f"),
            expense.currency,
            expense.category.value,
            str(expense.incurred_at_ms),
        ))

    def record(
        self,
        *,
        tenant_id: str,
        business_id: str,
        expense_id: str,
        idempotency_key: str,
        amount: Decimal | str | int | float,
        currency: str,
        category: ExpenseCategory | str,
        incurred_at_ms: int,
        recorded_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Expense:
        tenant_id = str(tenant_id or "").strip()
        business_id = str(business_id or "").strip()
        expense_id = str(expense_id or "").strip()
        if not all((tenant_id, business_id, expense_id)):
            raise ValueError("expense tenant/business/id are required")
        when = self._time(recorded_at_ms)
        candidate = Expense(
            expense_id=expense_id,
            tenant_id=tenant_id,
            business_id=business_id,
            amount=positive_fact_decimal(amount, fact="expense"),
            currency=fact_currency(currency, fact="expense"),
            category=_category(category),
            incurred_at_ms=_nonnegative_ms(incurred_at_ms, "incurred_at_ms"),
            created_at_ms=when,
            updated_at_ms=when,
        )
        return self._writer.record_initial_entity(read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, expense_id=expense_id), missing=ExpenseNotFound,
            immutable_payload=self._payload, mismatch="expense already exists with different immutable financial data", payload=self._payload(candidate), occurred_at_ms=when,
            tenant_id=tenant_id, business_id=business_id, entity_id=expense_id, operation="record", idempotency_key=idempotency_key,
            fact_type=EXPENSE_RECORDED, event_metadata=event_metadata)

    def void(
        self,
        *,
        tenant_id: str,
        business_id: str,
        expense_id: str,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Expense:
        with _cost_lock(self._events,tenant_id,business_id):
            current = self._projector.get(tenant_id=tenant_id, business_id=business_id, expense_id=expense_id)
            return self._writer.transition_entity(current=current, read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, expense_id=expense_id),
                replay=current.lifecycle_status is ExpenseLifecycleStatus.VOIDED, transition=lambda: (self._state_token(current), max(current.updated_at_ms, self._time(occurred_at_ms))),
                tenant_id=tenant_id, business_id=business_id, entity_id=expense_id, operation="void", idempotency_key=idempotency_key,
                fact_type=EXPENSE_VOIDED, payload={"schema_version": EXPENSE_SCHEMA_VERSION}, event_metadata=event_metadata)

    def confirm_order_costs(self, *, binding, request, actor, decision_id, when):
        scope={k:binding[k] for k in ("tenant_id","business_id")}
        order_id=binding["order_id"]
        from application.business_flows.sales_ai import authorization_serialization
        from application.decisioning.authenticated_command import durable_experiment_owner
        if not valid_order_cost_request(request) or request["anchor"]!=cost_digest(binding) or request["order_id"]!=order_id or not decision_id.startswith("api-command:"+scope["tenant_id"]+":"): raise ValueError("cost_order_evidence_changed")
        with authorization_serialization(self._events,scope["tenant_id"],shared=True), _cost_lock(self._events,**scope):
            if not durable_experiment_owner(self._events,scope["tenant_id"],scope["business_id"],actor): raise ValueError("cost_owner_required")
            current, allocated=self._projector._cost_inventory(scope,order_id)
            if current and current["decision_id"]==decision_id and current["payload"]["request_hash"]==cost_digest(request): return current["fact_id"]
            if request["expected_statement_id"]!=(current["fact_id"] if current else None): raise ValueError("cost_statement_stale")
            costs, pending, used = {}, [], set()
            for kind, entries in request["costs"].items():
                costs[kind]=None if entries is None else []
                for row in entries or ():
                    if "expense_id" in row: eid=row["expense_id"]
                    else:
                        eid=_receipt_expense_id(scope,row["receipt_ref"])
                        provenance={"binding":binding,"kind":kind,"receipt_hash":cost_digest(row["receipt_ref"])}
                        amount=Decimal(row["amount_minor"])/(1 if binding["currency"]=="XTR" else 100)
                        facts=self._projector._facts(**scope,expense_id=eid)
                        if facts:
                            expense=self.get(**scope,expense_id=eid)
                            source=read_event_fact_rows(self._events,**scope,entity_id=eid,fact_types=frozenset({EXPENSE_RECORDED}),include_provenance=True)
                            if expense.amount!=amount or len(source)!=1 or source[0]["provenance"]!=provenance: raise ValueError("cost_receipt_conflict")
                        else: pending.append((kind,eid,amount,provenance))
                    if eid in used or eid in allocated: raise ValueError("cost_expense_already_allocated")
                    used.add(eid);costs[kind].append(eid)
            pending_ids={row[1] for row in pending}
            self._projector._cost_inputs(binding,{k:None if ids is None else [x for x in ids if x not in pending_ids] for k,ids in costs.items()},cutoff=when)
            for kind,eid,amount,provenance in pending:
                self.record(**scope,expense_id=eid,idempotency_key=eid,amount=amount,currency=binding["currency"],category=_COST_EXPENSE_CATEGORY[kind][0],incurred_at_ms=when,recorded_at_ms=when,
                    event_metadata={"actor_id":actor,"decision_id":decision_id,"provenance":provenance})
            inputs=self._projector._cost_inputs(binding,costs,cutoff=when)
            return self._writer.append_once(**scope,entity_id=order_id,operation="confirm_order_cost",idempotency_key=decision_id,fact_type=ORDER_COST_STATEMENT,
                payload={"binding":binding,"costs":costs,"inputs":inputs,"request_hash":cost_digest(request)},occurred_at_ms=when,event_metadata={"actor_id":actor,"decision_id":decision_id})

    def get(self, *, tenant_id: str, business_id: str, expense_id: str) -> Expense:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, expense_id=expense_id)

    def list_for_business(self, *, tenant_id: str, business_id: str, include_voided: bool = False) -> tuple[Expense, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id,business_id=business_id,include_voided=include_voided)


__all__ = [
    "CANON_EXPENSE_LIFECYCLE_OWNER",
    "CANON_EXPENSE_PROJECTOR",
    "EXPENSE_FACT_TYPES",
    "EXPENSE_RECORDED",
    "EXPENSE_SCHEMA_VERSION",
    "EXPENSE_VOIDED",
    "ExpenseHistoryInvariantViolation",
    "ExpenseNotFound",
    "ExpenseProjector",
    "ExpenseRegistry",
]
