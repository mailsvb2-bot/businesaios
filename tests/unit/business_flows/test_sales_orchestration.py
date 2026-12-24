import pytest

from application.business_flows import ladder as ld
from application.business_flows import sales as sl
from application.business_flows import sales_orchestration as so

STEPS = [ld.Step("s1", 1, "diagnostic", "Диагностика", 0.3), ld.Step("s2", 2, "audit", "Аудит", 0.8)]
CALM = {"confidence": 0.9, "purchase_readiness": 0.5, "explicit_human_request": False, "sensitive_context": False, "negative_sentiment": False}


def lead(**kw):
    return sl.Lead("L", "Ann", **{"customer_id": "c1", **kw})


def test_calm_question_gets_one_step_and_an_owner_ladder_offer():
    out = so.advise(lead(stage=sl.Stage.ENGAGED), CALM, STEPS)
    assert (out["action"], out["handoff"], out["offer"]["step_id"]) == ("ask_qualification", "", "s1")
    assert so.advise(lead(), CALM, [])["offer"] is None


@pytest.mark.parametrize(("change", "reason"), [
    ({"confidence": 0.5}, "low_confidence"), ({"negative_sentiment": True}, "negative_sentiment"), ({"pricing_exception": True}, "pricing_exception"),
    ({"explicit_human_request": True}, "explicit_request"), ({"explicit_human_request": True, "sensitive_context": True}, "sensitive_context")])
def test_every_donor_signal_hands_off_without_an_offer(change, reason):
    out = so.advise(lead(), {**CALM, **change}, STEPS)
    assert (out["action"], out["handoff"], out["offer"]) == ("human_handoff", reason, None)


def test_repeated_failed_deliveries_hand_off_and_bad_numbers_are_refused():
    assert so.advise(lead(followup_attempts=2), CALM, STEPS)["handoff"] == "repeated_failure"
    assert so.evaluate_handoff(model_confidence=0.9, sensitive_context=True).severity == "urgent"
    with pytest.raises(ValueError):
        so.evaluate_handoff(model_confidence=float("nan"))


def test_closed_lead_and_opt_out_get_no_action():
    assert so.advise(lead(stage=sl.Stage.WON), {**CALM, "confidence": 0.1}, STEPS)["action"] == "noop"
    assert so.advise(lead(followup_suppressed=True), CALM, STEPS)["rationale"] == "no_contact_basis"
    assert so.plan_action(sl.Lead("L", "a"), model_confidence=1.0)[0] == "ask_qualification"
