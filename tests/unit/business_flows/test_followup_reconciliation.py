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


def test_terminal_non_delivery_requires_one_exact_approval_binding():
    from dataclasses import replace

    from application.business_flows.followup_execution import declined_approval
    from application.business_flows.sales import Lead
    from governance.approval_contract import ApprovalRecord, ApprovalRequest, ApprovalStatus

    lead = Lead("lead", "Fixture", followup_pending_id="plan", followup_pending_key="key",
                followup_pending_recipient="123", followup_pending_route=("vk", "456", "123"))
    binding = {"lead_id": "lead", "followup_id": "plan", "delivery_key": "key", "recipient": "123"}
    resume = {"provider_key": "vk_messaging", "business_id": "b", "operation": "message_send",
              "payload": {"provider_account_id": "456", "peer_id": "123"}}
    metadata = {"action_name": "provider.vk_messaging.message_send", "approval_resume_context": resume,
                "approval_completion_context": {"sales_followup": binding}}
    request = ApprovalRequest("approval", "t", "execution", "decision", "owner", "review", metadata=metadata)
    rejected = ApprovalRecord(request, ApprovalStatus.REJECTED)
    assert declined_approval(lead, "t", "b", [rejected]) == {
        "step": "followup_declined", "delivery_key": "key", "approval_id": "approval", "reason": "rejected"}
    for status in (ApprovalStatus.CANCELLED, ApprovalStatus.EXPIRED):
        assert declined_approval(lead, "t", "b", [replace(rejected, status=status)])["reason"] == status.value
    for status in (ApprovalStatus.REQUESTED, ApprovalStatus.APPROVED):
        assert declined_approval(lead, "t", "b", [replace(rejected, status=status)]) is None
        assert declined_approval(lead, "t", "b", [rejected, replace(rejected, status=status)]) is None
    assert declined_approval(lead, "other-tenant", "b", [rejected]) is None
    assert declined_approval(lead, "t", "other-business", [rejected]) is None
    assert declined_approval(lead, "t", "b", []) is None
    for key in binding:
        other = {**metadata, "approval_completion_context": {"sales_followup": {**binding, key: "foreign"}}}
        assert declined_approval(lead, "t", "b", [replace(rejected, request=replace(request, metadata=other))]) is None
    for key in ("provider_key", "operation"):
        altered = {**metadata, "approval_resume_context": {**resume, key: "foreign"}}
        assert declined_approval(lead, "t", "b", [replace(rejected, request=replace(request, metadata=altered))]) is None
    altered = {**metadata, "action_name": "provider.vk_messaging.read_sync"}
    assert declined_approval(lead, "t", "b", [replace(rejected, request=replace(request, metadata=altered))]) is None

    # A legitimate provider rejection from the wrong provider/account/chat cannot
    # settle this exact reserved route, including after an inbound route change.
    wrong_channel = {**metadata, "action_name": "provider.max_messaging.message_send",
                     "approval_resume_context": {**resume, "provider_key": "max_messaging"}}
    assert declined_approval(lead, "t", "b", [replace(rejected, request=replace(request, metadata=wrong_channel))]) is None
    for field in ("provider_account_id", "peer_id"):
        altered = {**metadata, "approval_resume_context": {**resume, "payload": {**resume["payload"], field: "foreign"}}}
        assert declined_approval(lead, "t", "b", [replace(rejected, request=replace(request, metadata=altered))]) is None
    moved = replace(lead, source="max", provider_account_id="other", conversation_ref="changed")
    assert declined_approval(moved, "t", "b", [rejected])["approval_id"] == "approval"
