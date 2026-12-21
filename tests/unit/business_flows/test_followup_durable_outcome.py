from application.business_flows.followup_execution import outcome


def test_ledger_key_is_not_provider_receipt():
    assert outcome({"ok": True, "meta": {"delivery_key": "k", "external_id": "k", "delivery_finalized": True}})["step"] == "followup_pending"


def test_final_provider_receipt_settles():
    assert outcome({"ok": True, "meta": {"external_id": "123", "delivery_finalized": True}})["step"] == "followup_settled"


def test_queue_acceptance_does_not_settle():
    assert outcome({"ok": True, "meta": {"delivery_key": "k", "mode": "queued"}})["step"] == "followup_pending"
