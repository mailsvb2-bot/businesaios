"""Existing scoped promotion touch plus canonical whole-business CRM cohort."""
from application.business_flows.promotion_attribution import touches, verified_promotion_funnel
from contracts.lead import Lead
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault

DAY = 86_400_000
NOW = 1_800_000_000_000
AT = NOW - 45*DAY
SCOPE = {"tenant_id":"t","business_id":"b"}
SELECTION = {**SCOPE,"scope_type":"BUSINESS"}
OFFERING = {**SCOPE,"scope_type":"OFFERING","offering_id":"promoted","direction_id":"direction"}


def fixture():
    store=MemoryEventStore()
    customers=CustomerRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore(),pii_vault=InMemorySecretVault())
    customer=customers.ensure_customer_identity(**SCOPE,channel="vk",external_subject="778",provider_account_id="901").customer
    other=customers.ensure_customer_identity(**SCOPE,channel="vk",external_subject="777",provider_account_id="901").customer
    assert customer.customer_id!=other.customer_id
    lead=Lead(lead_id="lead-a",**SCOPE,customer_id=customer.customer_id,conversation_id="conversation-a",channel="vk",
              source="vk",origin_message_id="message:"+"a"*32,created_at_ms=AT,updated_at_ms=AT+DAY,status="qualified")
    origin={"lead_id":lead.lead_id,"customer_id":lead.customer_id,"message_id":lead.origin_message_id,"channel":"vk"}
    history=[(lead,None,(("birth",AT),[("qualification",AT+DAY)]))]
    order={"lead_id":lead.lead_id,"customer_id":lead.customer_id,"order_id":"order-a","invoice_id":"invoice-a",
           "order_created_at_ms":AT+2*DAY,"payment_proof_observed_at_ms":AT+3*DAY,"strict_capture_verified":True,
           "paid_minor":100,"payment_readiness_reason":None,"offering_id":"different-offering"}
    def verified(**kwargs):
        assert kwargs["tenant_id"]=="t" and kwargs["business_id"]=="b" and kwargs["lead_id"]==lead.lead_id
        return {"status":"verified_first_party","interaction_id":lead.origin_message_id}
    def report(rows, reader=verified, orders=(order,)):
        return verified_promotion_funnel(rows,history,list(orders),now_ms=NOW,origin_reader=reader,event_store=store,proof_available=True,scope=SCOPE)
    return origin,report,verified


def promotion(campaign, customer, origin=None, *, at=AT+1, selection=SELECTION):
    token="token-"+campaign
    return [(AT-DAY,{**SCOPE,"step":"promotion_saved","promotion_id":campaign,"slot_id":"slot-"+campaign,"source_token":token,"channel":"vk",
                     "scope_type":selection["scope_type"],"commercial_scope":selection,
                     "offering_id":selection.get("offering_id"),"direction_id":selection.get("direction_id")}),
            (at,{**SCOPE,"step":"promotion_opened","promotion_id":campaign,"slot_id":"slot-"+campaign,"source_token":token,"customer_id":customer,
                 "commercial_scope":selection,**({"crm_origin":origin} if origin else {})})]


def test_registered_first_inquiry_nested_whole_business_outcome_and_legacy_unallocated():
    origin,report,_=fixture()
    # An order for a different offering is a subsequent CRM outcome of this
    # whole-business cohort, never attributable campaign revenue.
    rows=promotion("a","vk:901:778",origin,selection=OFFERING)+promotion("b","vk:901:777")
    result=report([*rows,rows[1]])
    assert result["verified_first_inquiries"]==1 and result["unallocated_opens"]==1
    assert result["group_count"]==1 and not result["limited"] and not result["causality_proven"] and not result["outreach_authorized"]
    [row]=result["rows"]
    assert row["campaign_id"]=="a" and row["channel"]=="vk"
    assert row["review"]["scope"]["scope_type"]=="BUSINESS"
    stages={stage["stage_id"]:stage for stage in row["review"]["stages"]}
    assert [(stages[k]["previous_stage_count"],stages[k]["current_stage_count"]) for k in ("lead_to_qualification","qualification_to_order","order_to_payment")]==[(1,1),(1,1),(1,1)]
    assert stages["impression_to_click"]["observed_loss_rate"] is None
    assert stages["click_to_bot_start"]["observed_loss_rate"] is None
    assert "origin_message_id" not in str(result) and "token-a" not in str(result)
    assert all("crm_origin" not in t for t in touches(rows,**SCOPE))
    loss=report(rows,orders=())["rows"][0]["review"]
    assert loss["primary_review_stage"]=="qualification_to_order"
    assert next(s for s in loss["stages"] if s["stage_id"]=="qualification_to_order")["review_lead_ids"]==["lead-a"]


def test_late_missing_conflicting_or_mismatched_first_inquiry_remains_unallocated():
    origin,report,verified=fixture()
    for rows,reader in [
        (promotion("late","vk:901:778",origin,at=AT+2*DAY),verified),
        (promotion("unbound","vk:901:778",{**origin,"message_id":"message:"+"b"*32}),verified),
        (promotion("foreign","vk:901:778",{**origin,"customer_id":"foreign"}),verified),
        (promotion("other-customer","vk:901:777",origin),verified),
        (promotion("wrong-account","vk:902:778",origin),verified),
        (promotion("malformed-key","legacy-key",origin),verified),
        (promotion("missing","vk:901:778",origin),lambda **_: {"status":"message_unavailable"}),
        (promotion("ambiguous","vk:901:778",origin)+promotion("other","vk:901:778",origin),verified),
    ]:
        result=report(rows,reader)
        assert not result["rows"] and result["verified_first_inquiries"]==0 and result["unallocated_opens"]>0
