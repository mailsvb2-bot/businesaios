"""Chronological group readiness, no individual or causal prediction."""
from dataclasses import replace

import pytest

from advisory.funnel_intelligence.advisory import buyer_qualification_history
from contracts.lead import Lead
from core.experiments.evaluators.live_canary_statistics import wilson_interval

DAY, NOW = 86_400_000, 1_800_000_000_000
SCOPE = {"tenant_id": "t", "business_id": "b"}

def fixtures(train=100, holdout=100, a=25, b=25):
    history, orders = [], []
    for group, count, successes, age in (("train", train, a, 105), ("holdout", holdout, b, 45), ("embargo", 20, 20, 75)):
        for i in range(count):
            lid = f"{group}-{i}"
            at = NOW-age*DAY
            lead = Lead(lead_id=lid, **SCOPE, customer_id=f"customer-{lid}", conversation_id=f"conversation-{lid}", channel="telegram",
                        created_at_ms=at, updated_at_ms=at, status="new")
            birth = ("birth-"+lid, at)
            history.append((lead, None, (birth, ())))
            if i < successes:
                orders.append({"lead_id":lid, "customer_id":lead.customer_id, "invoice_id":"invoice-"+lid,
                    "order_created_at_ms":at+DAY, "payment_proof_observed_at_ms":at+10*DAY,
                    "payment_proof_known_at_ms":at+11*DAY, "provider_verified":True, "paid_minor":100,
                    "current_payment_eligible":False})
    return history, orders, {birth[0] for _, _, (birth, _) in history}

def report(history, orders, known, *, proof=True):
    return buyer_qualification_history([lead for lead, _, _ in history], iter(orders), now_ms=NOW,
        proof_available=proof, scope=SCOPE, calibration_history=(history,known))["calibration_readiness"]

def test_purged_group_backtest_and_history_share_evidence_requirements():
    history, orders, known = fixtures()
    data=report(history, orders, known)
    assert data["windows_ms"]==[[NOW-120*DAY,NOW-90*DAY],[NOW-60*DAY,NOW-30*DAY]]
    assert not data["individual_prediction"] and not data["outreach_authorized"] and not data["causality_proven"] and not data["prospective_validation"]
    [row]=data["channels"]
    assert row["status"]=="ready_for_group_validation" and row["reasons"]==[]
    assert (row["train_leads"],row["train_captures"],row["holdout_leads"],row["holdout_captures"])==(100,25,100,25)
    assert row["training_rate"]==row["holdout_rate"]==row["group_reference_rate"]==0.25
    assert row["brier"]==pytest.approx(.1875) and row["calibration_gap"]==0
    assert row["holdout_wilson_95"]==[round(value,4) for value in wilson_interval(25,100)]
    # Embargo cohort is excluded from new training even if every lead captures.
    baseline=buyer_qualification_history([lead for lead,_,_ in history],orders,now_ms=NOW,proof_available=True,scope=SCOPE)
    full=buyer_qualification_history([lead for lead,_,_ in history],orders,now_ms=NOW,proof_available=True,scope=SCOPE,calibration_history=(history,known))
    assert baseline["channels"][0]["unverified_money_leads"] == 120 and not baseline["experiment_proposals"]
    assert full["channels"][0]["older_captures"] == 20 and full["channels"][0]["recent_captures"] == 25
    assert full["channels"][0]["unverified_money_leads"] == 0 and not full["experiment_proposals"]
    assert "customer-" not in str(data) and "conversation-" not in str(data)

@pytest.mark.parametrize("reason,mutate",[
    ("ambiguous_capture_evidence",lambda o:o.update(payment_proof_known_at_ms=NOW-50*DAY)),
    ("ambiguous_capture_evidence",lambda o:o.update(payment_proof_observed_at_ms=NOW-70*DAY,payment_proof_known_at_ms=NOW-69*DAY)),
    ("ambiguous_capture_evidence",lambda o:o.update(payment_proof_known_at_ms=None)),
    ("ambiguous_capture_evidence",lambda o:o.update(payment_proof_observed_at_ms=o["order_created_at_ms"]-1)),
    ("ambiguous_capture_evidence",lambda o:o.update(customer_id="foreign")),
    ("ambiguous_capture_evidence",lambda o:o.update(provider_verified=False)),
    ("ambiguous_capture_evidence",lambda o:o.update(payment_proof_known_at_ms=NOW+DAY)),
])
def test_unknown_or_late_train_payment_never_becomes_a_label(reason,mutate):
    history, orders, known=fixtures()
    mutate(orders[0])
    [row]=report(history,orders,known)["channels"]
    assert row["status"]=="abstain" and reason in row["reasons"]
    assert row["group_reference_rate"] is None and row["brier"] is None

def test_missing_explicit_creation_backdated_and_repeat_customer_refuse_group():
    history,orders,known=fixtures()
    known.remove(history[0][2][0][0])
    assert "creation_evidence_unavailable" in report(history,orders,known)["channels"][0]["reasons"]
    history,orders,known=fixtures()
    lead,_,(birth,qualified)=history[0]
    history[0]=(lead,None,((birth[0],birth[1]+2*DAY),qualified))
    assert "creation_evidence_unavailable" in report(history,orders,known)["channels"][0]["reasons"]
    history,orders,known=fixtures()
    lead,loss,evidence=history[100]
    history[100]=(replace(lead,customer_id=history[0][0].customer_id),loss,evidence)
    assert "duplicate_customer_or_lead" in report(history,orders,known)["channels"][0]["reasons"]

def test_scope_unavailable_sample_balance_and_uncalibrated_holdout_abstain():
    history,orders,known=fixtures()
    lead,loss,evidence=history[0]
    foreign=[(replace(lead,tenant_id="other"),loss,evidence),*history[1:]]
    assert report(foreign,orders,known)["unavailable_reason"]=="scope_unverified"
    assert report(foreign,orders,known)["channels"]==[]
    assert report(history,orders,known,proof=False)["channels"][0]["reasons"]==["payment_proof_unavailable"]
    small=report(*fixtures(train=99,holdout=50,a=25,b=15))["channels"][0]
    assert "sample_too_small" in small["reasons"] and small["group_reference_rate"] is None
    one_class=report(*fixtures(a=0,b=0))["channels"][0]
    assert "class_balance_insufficient" in one_class["reasons"]
    drift=report(*fixtures(a=25,b=60))["channels"][0]
    assert drift["reasons"]==["calibration_unstable"] and drift["brier"]==pytest.approx(.3625) and drift["group_reference_rate"] is None
    wide=report(*fixtures(a=25,holdout=50,b=12))["channels"][0]
    assert wide["reasons"]==["calibration_unstable"] and wide["group_reference_rate"] is None


def test_historical_preview_and_draft_abstain_on_late_or_conflicting_proof():
    history, orders, known = fixtures(train=20, holdout=10, a=1, b=1)
    history = [row for row in history if not row[0].lead_id.startswith("train-")]
    orders = [row for row in orders if row["lead_id"] in {"embargo-0", "holdout-0"}]
    def preview():
        return buyer_qualification_history([lead for lead, _, _ in history], orders, now_ms=NOW,
            proof_available=True, scope=SCOPE, calibration_history=(history, known))
    baseline = preview()
    assert baseline["channels"][0]["historical_capture_rate"] == .1
    assert len(baseline["experiment_proposals"]) == 1
    orders[0]["payment_proof_known_at_ms"] = NOW-1  # valid capture, but learned after its cohort's 30-day horizon
    blocked = preview()
    assert blocked["channels"][0]["historical_capture_rate"] is None
    assert not blocked["experiment_proposals"]
    orders[0]["payment_proof_known_at_ms"] = orders[0]["payment_proof_observed_at_ms"]
    assert preview()["experiment_proposals"][0]["payload"]["experiment_id"] != baseline["experiment_proposals"][0]["payload"]["experiment_id"]
    orders.append({**orders[0], "customer_id": "foreign"})
    assert not preview()["experiment_proposals"]
    orders.pop()
    known.remove(history[0][2][0][0])
    assert not preview()["experiment_proposals"]
