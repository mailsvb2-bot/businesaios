"""Mature nested funnel uses only exact canonical transitions and strict capture evidence."""
from types import SimpleNamespace

from advisory.funnel_intelligence.advisory import FUNNEL_STAGES, mature_funnel_loss

DAY = 86_400_000
NOW = 1000 * DAY
SCOPE = {"tenant_id": "tenant", "business_id": "business"}


def history(lid, *, age=60, qualified=55, birth=True, tenant="tenant", business="business", customer=None):
    lead = SimpleNamespace(lead_id=lid, tenant_id=tenant, business_id=business, customer_id=customer or "customer-"+lid,
                           conversation_id="conversation-"+lid, channel="telegram", created_at_ms=NOW-age*DAY)
    return lead, None, (("created-"+lid, lead.created_at_ms) if birth else None,
                       (("qualified-"+lid, NOW-qualified*DAY),) if qualified is not None else ())


def order(lid, *, age=50, captured=45, strict=True, paid=100, customer=None, oid=None, invoice=None, reason=""):
    return {"lead_id": lid, "customer_id": customer or "customer-"+lid, "order_id": oid or "order-"+lid,
            "invoice_id": invoice or "invoice-"+lid, "order_created_at_ms": NOW-age*DAY,
            "payment_proof_observed_at_ms": NOW-captured*DAY if captured is not None else None,
            "payment_proof_known_at_ms": NOW-captured*DAY if captured is not None else None,
            "strict_capture_verified": strict, "paid_minor": paid, "payment_readiness_reason": reason}


def project(rows, orders, *, proof=True):
    report = mature_funnel_loss(rows, orders, now_ms=NOW, proof_available=proof, scope=SCOPE)
    assert report["scope"]["scope_type"] == "BUSINESS"
    assert report["causality_proven"] is report["outreach_authorized"] is False
    assert report["cohort_start_ms"] == NOW-90*DAY and report["cohort_end_ms"] == NOW-30*DAY
    assert tuple(row["stage_id"] for row in report["stages"]) == FUNNEL_STAGES
    for row in report["stages"][:3]:
        assert row["previous_stage_count"] is row["current_stage_count"] is row["observed_loss_rate"] is None
        assert row["evidence_refs"] == [] and row["potential_causes"] == ["exact_stage_binding_unavailable"]
    return report, report["stages"][3:6]


def test_exact_nested_mature_cohort_counts_distinct_leads_and_selects_review():
    rows = [history("a"), history("b"), history("c", qualified=None), history("d", qualified=45),
            history("e", qualified=None), history("f", qualified=10), history("immature", age=10, qualified=5),
            history("old", age=100), history("foreign", business="other"), history("other-tenant", tenant="other"),
            history("missing", birth=False)]
    orders = [order("a"), order("a", oid="second", invoice="second"), order("b", captured=20),
              order("d"), order("c"), order("foreign"), order("f"), order("a", customer="foreign", oid="foreign", invoice="foreign")]
    result, (q,o,p) = project(rows,orders)
    assert [r["previous_stage_count"] for r in (q,o,p)] == [6,3,2]
    assert [r["current_stage_count"] for r in (q,o,p)] == [3,2,1]
    assert q["observed_loss_rate"] == .5 and o["observed_loss_rate"] == .3333 and p["observed_loss_rate"] == .5
    assert result["primary_review_stage"] == "lead_to_qualification"
    assert result["diagnostic_counts"] == {"creation_evidence_unavailable":1,"order_without_prior_qualification":3}
    assert q["review_lead_ids"] == ["c","e","f"] and o["review_lead_ids"] == ["d"] and p["review_lead_ids"] == ["b"]
    assert "lead_fact:qualified-a" in q["evidence_refs"] and "order:second" in o["evidence_refs"]
    assert "invoice:invoice-a" in p["evidence_refs"] and "invoice:second" in p["evidence_refs"]
    assert all("foreign" not in ref for row in (q,o,p) for ref in row["evidence_refs"])


def test_partial_proof_and_ambiguous_binding_fail_closed_without_false_negative():
    rows=[history(lid) for lid in ("manual","offering","time","ambiguous","captured")]
    orders=[order("manual",strict=False), order("offering",strict=False,paid=0,reason="offering_payment_and_fulfilment_authority_unconfigured"),
            order("time",captured=70), order("ambiguous",invoice="dup"), order("ambiguous",oid="dup2",invoice="dup"),
            order("captured"), order("captured",strict=False,oid="partial",invoice="partial")]
    result, (_,o,p) = project(rows,orders)
    assert (o["previous_stage_count"],o["current_stage_count"],o["unknown_count"],o["observed_loss_rate"]) == (5,4,1,None)
    assert (p["previous_stage_count"],p["current_stage_count"],p["unknown_count"],p["observed_loss_rate"]) == (4,1,3,None)
    assert p["potential_causes"] == ["capture_proof_unavailable"] and o["potential_causes"] == ["ambiguous_invoice_binding"]
    assert result["primary_review_stage"] is None
    _, (_,_,unavailable) = project([history("a")],[order("a")],proof=False)
    assert unavailable["current_stage_count"] == 0 and unavailable["unknown_count"] == 1 and unavailable["observed_loss_rate"] is None


def test_qualification_requires_strict_prior_recorded_time_and_bounded_review_refs():
    rows=[history(str(i),qualified=50) for i in range(50)]
    result, (_,o,p)=project(rows,[order(str(i),age=50) for i in range(50)])
    assert o["current_stage_count"] == 0 and o["observed_loss_rate"] == 1
    assert o["evidence_ref_count"] == 50 and len(o["evidence_refs"]) == 40 and len(o["review_lead_ids"]) == 20
    assert result["diagnostic_counts"] == {"order_without_prior_qualification":50}
    assert p["observed_loss_rate"] is None


def test_repeat_is_distinct_later_canonical_capture_in_original_window():
    rows=[history(lid) for lid in ("repeat","simultaneous","late","uncertain","no-repeat")]
    orders=[order(lid) for lid in ("repeat","simultaneous","late","uncertain","no-repeat")]
    orders += [order("repeat", age=40, captured=35, oid="later",invoice="later"),
               order("repeat", age=39, captured=34,oid="third",invoice="third"),
               order("simultaneous", age=45, captured=40,oid="parallel",invoice="parallel"),
               order("late", age=40,captured=20,oid="late",invoice="late"),
               order("uncertain",age=40,strict=False,oid="manual",invoice="manual"),
               order("no-repeat",age=40,captured=35,customer="foreign",oid="foreign",invoice="foreign")]
    report,_=project(rows,orders)
    repeat=report["stages"][6]
    assert (repeat["previous_stage_count"],repeat["current_stage_count"],repeat["unknown_count"],repeat["observed_loss_rate"]) == (5,1,1,None)
    assert repeat["review_lead_ids"]==["late","no-repeat","simultaneous","uncertain"]
    assert repeat["potential_causes"]==["capture_proof_unavailable"]
    assert "invoice:later" in repeat["evidence_refs"] and "invoice:third" in repeat["evidence_refs"]
    assert "invoice:foreign" not in repeat["evidence_refs"]
    confirmed,_=project(rows,[o for o in orders if o["order_id"]!="manual"])
    assert confirmed["stages"][6]["observed_loss_rate"] == .8
    assert confirmed["stages"][6]["potential_causes"] == ["repeat_capture_not_recorded_in_window"]
    assert confirmed["primary_review_stage"] == "payment_to_repeat"


def test_repeat_admission_requires_durable_payment_known_time_not_backdated_observation():
    first=order("a")
    later=order("a",age=40,captured=35,oid="later",invoice="later")
    later["payment_proof_known_at_ms"]=NOW-25*DAY
    report,_=project([history("a")],[first,later])
    repeat=report["stages"][6]
    assert (repeat["previous_stage_count"],repeat["current_stage_count"],repeat["unknown_count"],repeat["observed_loss_rate"])==(1,0,1,None)
    later["payment_proof_known_at_ms"]=None
    assert project([history("a")],[first,later])[0]["stages"][6]==repeat
    later["payment_proof_known_at_ms"]=NOW-35*DAY
    first["payment_proof_known_at_ms"]=NOW-39*DAY
    repeat=project([history("a")],[first,later])[0]["stages"][6]
    assert (repeat["current_stage_count"],repeat["unknown_count"],repeat["observed_loss_rate"])==(0,0,1)
