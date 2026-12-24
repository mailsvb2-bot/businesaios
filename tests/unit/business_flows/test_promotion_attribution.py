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
    r = pa.attribute(bk, sales, campaign_ids={"p1", "p2"}, start=s, until=u)
    assert r.leads == {"p1": {"a", "b"}, "p2": {"c"}}
    assert r.bookings == {"p1": {"b"}, "p2": {"c"}}
    assert r.won == {"p1": {"b"}} and r.source_won == {"tok1": {"b"}}
    assert r.source_bookings == {"tok1": {"b"}, "tok2": {"c"}}
    assert pa.attribute(bk, sales, campaign_ids={"p2"}, start=s, until=u).won == {}
    assert pa.attribute(bk, sales, campaign_ids=set(), start=s, until=u).leads == {}


def _trial(arms):
    return {"trial_id": "t1", "revision": 3, "running": True, "date_from": "2026-10-01", "date_to": "2026-10-31", "arms": arms}


def test_shared_campaign_is_reported_once_and_never_split_between_variants():
    T = "2026-10-10T10:00:00+00:00"
    rows = [(T, {"step": "promotion_opened", "promotion_id": p, "customer_id": c, "source_token": s})
            for p, c, s in (("p1", "x", "ta"), ("p2", "y", ""), ("p3", "z", ""))]
    rows += [(T, {"step": "booked", "promotion_id": "p1", "customer_id": "x", "source_token": "ta"}),
             ("2026-12-01T10:00:00+00:00", {"step": "promotion_opened", "promotion_id": "p3", "customer_id": "late"})]
    arms = [{"variant_id": "a", "promotion_campaign_id": "p1", "promotion_source_token": "ta"}, {"variant_id": "b", "promotion_campaign_id": "p2"},
            {"variant_id": "c", "promotion_campaign_id": "p2"}, {"variant_id": "d", "promotion_campaign_id": "p3"}, {"variant_id": "e"}]
    got = pa.measured_trial(_trial(arms), rows, [], zone=MSK)
    v = {x["variant_id"]: x for x in got["arms"]}
    assert (v["a"]["leads"], v["a"]["bookings"], v["a"]["scope"]) == (1, 1, "variant")
    assert v["b"]["leads"] == v["c"]["leads"] == 0 and v["b"]["scope"] == pa.SHARED
    assert v["d"]["leads"] == 1 and v["e"]["scope"] == pa.UNAVAILABLE
    assert got["shared_campaigns"] == ({"promotion_campaign_id": "p2", "variant_ids": ("b", "c"), "leads": 1, "bookings": 0, "won": 0},)


def test_trial_command_counts_our_facts_and_applies_only_the_reviewed_winner():
    from datetime import UTC, datetime
    from types import SimpleNamespace as NS

    from application.business_flows import creative_trials as ct
    from runtime.handler_impl.domains.business_catalog_ops import _trials

    creative = {"title": "t", "body": "b", "button": "c"}
    today = datetime.now(UTC).date().isoformat()
    at = datetime.now(UTC).isoformat()
    campaigns = {p: NS(campaign_id=p, token=f"tok{p}") for p in ("pa", "pb")}
    fact = ct.record(f"{today}|{today}|a:ja:5000:tokpa;b:jb:5000:pb", now_ms=1, campaigns=campaigns)
    assert creative and [x["promotion_campaign_id"] for x in fact["trial"]["arms"]] == ["pa", "pb"]
    with pytest.raises(ValueError, match="не найдено"):
        ct.record(f"{today}|{today}|a:ja:5000:нет;b:jb:5000:pb", now_ms=1, campaigns=campaigns)
    rows = [(at, {"step": "promotion_opened", "promotion_id": p, "source_token": f"tok{p}", "customer_id": f"{p}{i}"}) for i in range(100) for p in ("pa", "pb")]
    rows += [(at, {"step": "booked", "promotion_id": "pa", "source_token": "tokpa", "customer_id": f"pa{i}"}) for i in range(40)]
    rows += [(at, {"step": "booked", "promotion_id": "pb", "source_token": "tokpb", "customer_id": f"pb{i}"}) for i in range(5)]
    text, _ = _trials("ad_trial_view", fact["trial_id"][:8], [fact], lambda: (rows, [], ZoneInfo("UTC")))
    assert "ready a" in text and "• a: лиды 100, записи 40" in text
    apply_args = text.split("Применить: /ad_trial_apply ")[1]
    stale, none = _trials("ad_trial_apply", apply_args, [fact], lambda: (rows[:-3], [], ZoneInfo("UTC")))
    assert none is None and "Не получилось" in stale
    done, change = _trials("ad_trial_apply", apply_args, [fact], lambda: (rows, [], ZoneInfo("UTC")))
    assert "a применён" in done and change["changes"]["winner_variant_id"] == "a"
