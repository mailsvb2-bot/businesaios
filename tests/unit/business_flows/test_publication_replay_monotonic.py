from application.business_flows.publications import draft, replay, verified_fact, content_digest


def test_verified_publication_cannot_be_rescheduled_by_stale_events():
    d = draft({}, "telegram Title | Body", now_ms=1)
    pid = d["pub_id"]
    p = replay([d])[pid]
    r = dict(tenant_id="t", business_id="b", channel="telegram", provider_account_id="a",
             provider_post_id="1", content_digest=content_digest(p), verified=True)
    v = verified_fact(p, tenant_id="t", business_id="b", account_id="a", receipt=r, now_ms=2)
    stale = [{"step": step, "pub_id": pid, "at_ms": 3} for step in ("pub_scheduled", "pub_unscheduled", "pub_published")]
    result = replay([d, v, *stale, {**v, "at_ms": 4}])[pid]
    assert (result.status, result.published_ms, result.provider_post_id) == ("verified", 2, "1")
