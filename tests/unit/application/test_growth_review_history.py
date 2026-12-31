"""Mature follow-up projection only counts exact subsequent canonical evidence."""
from application.lead.facts import LEAD_CREATED, LEAD_UPDATED
from application.lead.projector import LeadProjector
from application.ontology import EventFactLifecycleWriter
from runtime.platform.event_store.memory_event_store import MemoryEventStore


def test_growth_review_outcome_requires_strict_order_time_and_bound_capture(monkeypatch):
    day = 86_400_000
    scope = dict(tenant_id="tenant",business_id="business")
    binding = {"growth_review":"a"*64,"hypothesis_id":"hypothesis","generation_event_id":"generation","plan_created_ms":50}
    monkeypatch.setattr("application.decisioning.authenticated_command.mature_work_binding",lambda *args:binding)
    store=MemoryEventStore()
    def fact(lid,tag,kind,payload,when,recorded=None,work=False):
        meta={"recorded_at_ms":recorded if recorded is not None else when,"actor_id":"owner"}
        if work:
            meta.update(decision_id="api-command:tenant:work-"+lid,provenance=binding,evidence_ids=["generation"])
        store.append_event(EventFactLifecycleWriter.plan_event(**scope,entity_id=lid,fact_id=lid+tag,fact_type=kind,
            source="lead_registry",payload=payload,occurred_at_ms=when,event_metadata=meta))
    for lid in ("early","late","valid"):
        fact(lid,"-birth",LEAD_CREATED,{"source":"telegram","status":"new","customer_id":lid,"conversation_id":"conv-"+lid,"channel":"telegram"},10)
        fact(lid,"-work",LEAD_UPDATED,{"next_contact_action":"clarify_need","next_contact_at_ms":1000},100,work=True)
    fact("early","-q",LEAD_UPDATED,{"status":"qualified"},90,110)
    fact("late","-q",LEAD_UPDATED,{"status":"qualified"},100+31*day)
    fact("valid","-q",LEAD_UPDATED,{"status":"qualified"},200)
    def order(name,when=250,observed=300,known=300,strict=True,customer="valid",invoice=None,eligible=True,paid=100):
        return {"order_id":name,"lead_id":"valid","customer_id":customer,"invoice_id":invoice or name,"order_created_at_ms":when,"payment_proof_observed_at_ms":observed,
            "payment_proof_known_at_ms":known,"strict_capture_verified":strict,"provider_verified":strict,"current_payment_eligible":eligible,"paid_minor":paid}
    orders=[order("capture"),order("reversal",eligible=False),order("prequalification",when=150),order("manual",strict=False),order("wrong-customer",customer="foreign"),
            order("late-payment",observed=100+31*day,known=100+31*day),order("ambiguous-a",invoice="ambiguous"),order("ambiguous-b",invoice="ambiguous"),
            order("late-known",known=100+31*day),order("missing-known",known=None),order("invalid-known",known=299),order("pending",strict=False,paid=0)]
    projector=LeadProjector(store)
    result=projector.growth_review_history(**scope,actor="owner",commercial_history=projector.commercial_history(**scope),orders=orders,now_ms=100+40*day)
    rows={r["lead_id"]:r for r in result["rows"]}
    assert rows["early"]["qualification_fact_id"] is None and rows["late"]["qualification_fact_id"] is None
    assert rows["valid"]["qualification_fact_id"]=="valid-q" and rows["valid"]["captured_orders"]==2 and rows["valid"]["currently_eligible_orders"]==1
    assert rows["valid"]["unconfirmed_capture_orders"]==7
    assert rows["valid"]["unconfirmed_capture_order_ids"]==["ambiguous-a","ambiguous-b","invalid-known","late-known","late-payment","manual","missing-known"]
    assert rows["early"]["unconfirmed_capture_orders"]==rows["late"]["unconfirmed_capture_orders"]==0
    assert result["causality_proven"] is False and result["outreach_sent"] is False
    assert projector.growth_review_history(**scope,actor="foreign",commercial_history=projector.commercial_history(**scope),orders=orders,now_ms=100+40*day)["rows"]==[]
    many=orders+[order(f"z-unconfirmed-{i:02d}",strict=False) for i in range(25)]
    bounded=projector.growth_review_history(**scope,actor="owner",commercial_history=projector.commercial_history(**scope),orders=many,now_ms=100+40*day)
    valid=next(r for r in bounded["rows"] if r["lead_id"]=="valid")
    assert valid["unconfirmed_capture_orders"]==32 and len(valid["unconfirmed_capture_order_ids"])==20
    assert valid["unconfirmed_capture_order_ids"]==sorted(valid["unconfirmed_capture_order_ids"])
    revision=bounded["history_page"]["revision"]
    detail=projector.growth_review_history(**scope,actor="owner",commercial_history=projector.commercial_history(**scope),orders=many,
        now_ms=100+40*day,capture_fact="valid-work",capture_page=1)
    last=next(r for r in detail["rows"] if r["lead_id"]=="valid")
    assert detail["history_page"]["revision"]==revision
    assert detail["capture_page"]=={"work_fact_id":"valid-work","page":1,"total":32}
    assert not set(valid["unconfirmed_capture_order_ids"]) & set(last["unconfirmed_capture_order_ids"])
    assert last["unconfirmed_capture_order_ids"]==[f"z-unconfirmed-{i:02d}" for i in range(13,25)]
    hidden_change=many[:-1]+[order("zz-replaced-hidden",strict=False)]
    changed=projector.growth_review_history(**scope,actor="owner",commercial_history=projector.commercial_history(**scope),orders=hidden_change,now_ms=100+40*day)
    changed_row=next(r for r in changed["rows"] if r["lead_id"]=="valid")
    assert changed_row==valid and changed["history_page"]["revision"]!=revision
    for target,page in [("valid-work",2),("unowned-work",1),("early-work",0)]:
        invalid=projector.growth_review_history(**scope,actor="owner",commercial_history=projector.commercial_history(**scope),orders=many,now_ms=100+40*day,capture_fact=target,capture_page=page)
        assert invalid["capture_page"] is None


def test_current_review_completion_is_not_truncated_with_history(monkeypatch):
    fp="a"*64
    scope=dict(tenant_id="tenant",business_id="business")
    binding={"growth_review":fp,"hypothesis_id":"hypothesis","generation_event_id":"generation","plan_created_ms":50}
    monkeypatch.setattr("application.decisioning.authenticated_command.mature_work_binding",lambda *args:binding)
    store=MemoryEventStore()
    def fact(lid,tag,kind,payload,when,actor="owner",work=False,verified=True):
        meta={"recorded_at_ms":when,"actor_id":actor}
        if work:
            meta.update(decision_id="api-command:tenant:work-"+lid,provenance=binding,evidence_ids=["generation"] if verified else ["wrong-evidence"])
        store.append_event(EventFactLifecycleWriter.plan_event(**scope,entity_id=lid,fact_id=lid+tag,fact_type=kind,
            source="lead_registry",payload=payload,occurred_at_ms=when,event_metadata=meta))
    for n in range(54):
        lid=f"lead-{n:02d}"
        fact(lid,"-birth",LEAD_CREATED,{"source":"telegram","status":"new","customer_id":lid,"conversation_id":"conv-"+lid,"channel":"telegram"},10)
        if n!=53:
            fact(lid,"-work",LEAD_UPDATED,{"next_contact_action":"clarify_need","next_contact_at_ms":1000},100+n,
                 actor="previous-owner" if n==51 else "owner",work=True,verified=n!=52)
    projector=LeadProjector(store)
    selected=["lead-00","lead-51","lead-52","lead-53"]
    result=projector.growth_review_history(**scope,actor="owner",commercial_history=projector.commercial_history(**scope),orders=[],now_ms=1000,review_scope=(fp,selected))
    assert result["limited"] and len(result["rows"])==50
    assert "lead-00" not in {row["lead_id"] for row in result["rows"]}
    assert result["review_completion"]=={"growth_review":fp,"completed_lead_ids":["lead-00"],"blocked_lead_ids":["lead-51","lead-52"]}
    assert result["causality_proven"] is False and result["outreach_sent"] is False
