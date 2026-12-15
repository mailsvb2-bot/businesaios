from application.business_flows import retention as rt, sales as sl, sales_followups as sf


def test_reactivation_preserves_customer_reference_without_implying_contact_permission():
    candidate = rt.Candidate("customer-1", "repeat", 2, 1, 50)
    fact, _ = rt.prepare(sl.State(), [candidate], "1")
    assert fact is not None
    lead = sl.replay([fact]).leads[fact["lead_id"]]
    assert lead.customer_id == "customer-1"
    assert not sf.allowed(lead)
