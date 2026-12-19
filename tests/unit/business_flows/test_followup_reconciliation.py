from application.business_flows.followup_execution import receipt_outcome


def test_scope_and_phase():
    receipt = {"message_id": "key", "delivery_phase": "finalized", "external_id": "42",
               "metadata": {"tenant_id": "t", "business_id": "b", "user_id": "u"}}
    args = dict(tenant_id="t", business_id="b", recipient="u", delivery_key="key")
    assert receipt_outcome(receipt, **args)["delivery_ref"] == "42"
    for field in ("tenant_id", "business_id", "recipient", "delivery_key"):
        assert receipt_outcome(receipt, **{**args, field: "other"}) is None
    for change in ({"delivery_phase": "accepted_for_delivery"}, {"external_id": "key"},
                   {"external_id": None}, {"metadata": {}}):
        assert receipt_outcome({**receipt, **change}, **args) is None
