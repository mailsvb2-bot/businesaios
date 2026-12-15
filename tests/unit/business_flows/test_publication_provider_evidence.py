import pytest
from application.business_flows.publications import draft, replay, content_digest, verified_fact


def test_manual_marker_is_not_provider_evidence():
    d = draft({}, "telegram Title | Body", now_ms=1)
    p = replay([d])[d["pub_id"]]
    receipt = dict(tenant_id="t", business_id="b", channel="telegram", provider_account_id="a",
                   content_digest=content_digest(p), provider_post_id="17", verified=True)
    args = dict(tenant_id="t", business_id="b", account_id="a", now_ms=2)
    for key in ("tenant_id", "business_id", "channel", "provider_account_id", "content_digest"):
        with pytest.raises(ValueError):
            verified_fact(p, receipt={**receipt, key: "other"}, **args)
    fact = verified_fact(p, receipt=receipt, **args)
    assert replay([d, fact])[p.pub_id].status == "verified"
    assert replay([d, {**fact, "provider_post_id":""}])[p.pub_id].status == "draft"
