from zoneinfo import ZoneInfo

import pytest

from application.business_flows import promotion_attribution as pa

MSK = ZoneInfo("Europe/Moscow")


def test_window_is_local_days_in_utc():
    s, u = pa.event_window("2026-10-01", "2026-10-01", zone=MSK)
    assert s.isoformat() == "2026-09-30T21:00:00+00:00" and u.isoformat() == "2026-10-01T21:00:00+00:00"
    with pytest.raises(ValueError):
        pa.event_window("2026-10-02", "2026-10-01", zone=MSK)
    with pytest.raises(ValueError):
        pa.event_window("x", "2026-10-01", zone=MSK)


def test_exact_attribution_without_cross_credit():
    s, u = pa.event_window("2026-10-01", "2026-10-31", zone=MSK)
    T = "2026-10-10T10:00:00+00:00"
    bk = [
        (T, {"step": "promotion_saved", "promotion_id": "p1", "source_token": "tok1", "offering_id": "o1"}),
        (T, {"step": "promotion_saved", "promotion_id": "p2", "source_token": "tok2"}),
        (T, {"step": "promotion_opened", "promotion_id": "p1", "customer_id": "a"}),
        ("2026-10-11T10:00:00+00:00", {"step": "booked", "promotion_id": "p1", "customer_id": "b"}),
        ("2026-10-11T10:00:00+00:00", {"step": "booked", "promotion_id": "p2", "customer_id": "c"}),
        ("2026-11-05T10:00:00+00:00", {"step": "promotion_opened", "promotion_id": "p1", "customer_id": "z"}),
    ]
    sales = [
        (T, {"step": "lead_inbound", "lead_id": "L1", "customer_id": "b", "offering_id": "o1"}),
        (T, {"step": "lead_inbound", "lead_id": "L2", "customer_id": "c"}),
        ("2026-10-12T10:00:00+00:00", {"step": "lead_event", "lead_id": "L1", "stage": "won"}),
        ("2026-10-10T09:00:00+00:00", {"step": "lead_event", "lead_id": "L2", "stage": "won"}),  # before booking
    ]
    bk = [(t, {**p, "business_id": "b", "slot_id": p["promotion_id"] + "-slot"}) for t, p in bk]
    sales = [(t, {**p, "business_id": "b"}) for t, p in sales]
    r = pa.attribute(bk, sales, business_id="b", campaign_ids={"p1", "p2"}, start=s, until=u)
    assert r.leads == {"p1": {"a", "b"}, "p2": {"c"}}
    assert r.bookings == {"p1": {"b"}, "p2": {"c"}}
    assert r.won == {"p1": {"b"}} and r.source_won == {"tok1": {"b"}}
    assert r.source_bookings == {"tok1": {"b"}, "tok2": {"c"}}
    assert pa.attribute(bk, sales, business_id="b", campaign_ids={"p2"}, start=s, until=u).won == {}
    assert pa.attribute(bk, sales, business_id="b", campaign_ids=set(), start=s, until=u).leads == {}


def test_exact_scope_offering_unknown_direction_ambiguity_and_source_token():
    start, until = pa.event_window("2026-10-01", "2026-10-31", zone=MSK)
    T = "2026-10-10T10:00:00+00:00"
    scope = dict(business_id="b", tenant_id="t")
    def fact(step, **values):
        return T, {"step": step, **scope, **values}
    def campaign(pid, slot, offering=None, direction=None):
        return fact("promotion_saved", promotion_id=pid, slot_id=slot, source_token=pid+"-src",
                    channel="vk", offering_id=offering, direction_id=direction)
    def booking(pid, slot, customer, **kw):
        return fact("booked", promotion_id=pid, slot_id=slot, customer_id=customer, **kw)
    bookings = [
        campaign("exact", "s1", "o1", "d1"), booking("exact", "s1", "yes"),
        booking("exact", "s1", "missing"), booking("exact", "s1", "foreign"),
        booking("exact", "s1", "cross"), booking("exact", "s1", "direction"),
        booking("exact", "s1", "ambig"), booking("exact", "s1", "forged", source_token="bad"),
        campaign("other", "s2", "o1", "d1"), booking("other", "s2", "ambig"),
        campaign("unknown", "s3"), booking("unknown", "s3", "unknown"),
        fact("slot_opened", slot_id="s4", offering_id="o2", direction_id="d2"),
        campaign("derived", "s4"), booking("derived", "s4", "derived"),
        campaign("foreign_c", "s5", "o1", "d1"), booking("foreign_c", "s5", "foreign_c", business_id="other"),
        campaign("dup1", "s6", "o1", "d1"), campaign("dup2", "s7", "o1", "d1"),
        booking("dup1", "s6", "dup"), booking("dup2", "s7", "dup"),
    ]
    # Duplicate campaign source tokens cannot be used to distinguish attribution arms.
    bookings = [(t, {**p, "source_token": "same-token"}) if p.get("promotion_id") in {"dup1", "dup2"}
                and p["step"] == "promotion_saved" else (t,p) for t,p in bookings]
    rows = []
    for customer, off, direction, business in (
        ("yes","o1","d1","b"), ("missing",None,"d1","b"), ("foreign","o1","d1","other"),
        ("cross","o2","d1","b"), ("direction","o1","d2","b"), ("ambig","o1","d1","b"),
        ("unknown",None,None,"b"), ("derived","o2","d2","b"), ("forged","o1","d1","b"),
        ("foreign_c","o1","d1","b"), ("dup","o1","d1","b")):
        rows.extend([fact("lead_inbound", lead_id=customer, customer_id=customer, offering_id=off,
                          direction_id=direction, business_id=business),
                     fact("lead_event", lead_id=customer, stage="won", business_id=business)])
    result = pa.attribute(bookings, rows, campaign_ids={"exact","unknown","derived","foreign_c","dup1","dup2"},
                          start=start, until=until, **scope)
    assert result.won == {"exact": {"yes"}, "derived": {"derived"}}
    # Even though 'other' is outside requested report campaigns, its competing touch remains ambiguity.
    assert "ambig" not in result.won["exact"]
    assert "dup1" not in result.bookings
