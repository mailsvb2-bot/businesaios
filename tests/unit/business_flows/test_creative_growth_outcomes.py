from datetime import UTC, datetime

import pytest

from application.business_flows import creative_growth_outcomes as cg
from application.business_flows import promotions

SCOPE = {"tenant_id": "t", "business_id": "b"}
SELECTION = {**SCOPE, "scope_type": "BUSINESS"}
BASE = "https://fixture.example"
A, B = "token-A-123456", "token-B-123456"
AT = int(datetime(2026, 10, 20, 12, tzinfo=UTC).timestamp() * 1000)
ZONE = cg.analytics_zone({"BAI_ANALYTICS_TIMEZONE": "Europe/Moscow"})
TRIAL = {"date_from": "2026-10-18", "date_to": "2026-10-24", "arms": [
    {"variant_id": "a", "publication_job_id": "ja", "leads": 1000, "bookings": 900},
    {"variant_id": "b", "publication_job_id": "jb", "leads": 1, "bookings": 0}]}


def fact(at, step, **kw):
    return at, {**SCOPE, "step": step, **kw}


def promotion(pid, token):
    return fact(AT - 10, "promotion_saved", promotion_id=pid, slot_id=pid+"-slot",
                source_token=token, channel="website", scope_type="BUSINESS", commercial_scope=SELECTION)


def contact(pid, token, customer, at=AT+10, step="promotion_opened", **kw):
    return fact(at, step, promotion_id=pid, slot_id=pid+"-slot",
                source_token=token, customer_id=customer, commercial_scope=SELECTION, **kw)


def publication(job, token, object_id, *, authorized_at=AT+2):
    return [
        fact(AT, "ad_drafted", draft_id=job, url=promotions.public_url(BASE, token), title="Draft", text="Text"),
        fact(AT+1, "ad_target_selected", draft_id=job, account_id="account", campaign_id="1", ad_group_id="2"),
        fact(authorized_at, "ad_publish_authorized", draft_id=job, provider="yandex_direct",
             gateway="bootstrap.ads_write_gateway.submit_reviewed_ad_publication",
             publication={"status": "pending", "provider_object_id": object_id}),
        fact(AT+3, "ad_publication_checked", draft_id=job, publication={"status": "verified", "provider_object_id": object_id}),
    ]


def observe(admin, bookings, trial=TRIAL):
    rows = cg.publication_observations(admin, bookings, scope=SCOPE, base_url=BASE, now_ms=AT+10000)
    result = cg.outcomes(trial, rows, zone=ZONE, now_ms=AT+10000)
    assert result["causality_proven"] is False
    assert result["paid_conversions_verified"] is False and result["recommendation_authorized"] is False
    assert "winner_variant_id" not in result
    return result, {v["variant_id"]: v for v in result["variants"]}


def valid_bookings():
    return [promotion("p1", A), promotion("p2", B), contact("p1", A, "x"), contact("p1", A, "x", step="booked"),
            contact("p2", B, "y"), contact("p1", A, "a-cross"), contact("p2", B, "a-cross")]


def test_exact_canonical_observation_deduplicates_and_never_uses_manual_counts():
    bookings = valid_bookings() + [
        contact("p1", A, "before", at=AT+2), contact("p1", A, "same-ms", at=AT+3),
        contact("p1", A, "future", at=AT+10001), contact("p1", A, "past", at=0),
        contact("p1", B, "wrong-token"), contact("p2", B, "foreign", business_id="foreign"),
        contact("p1", A, "duplicate-id")]
    result, variants = observe(publication("ja", A, "1")+publication("jb", B, "2"), bookings)
    assert result["ambiguous_contacts"] == 1
    assert (variants["a"]["contacts"], variants["a"]["bookings"]) == (2, 1)
    assert (variants["b"]["contacts"], variants["b"]["bookings"]) == (1, 0)
    assert not any(secret in str(result) for secret in (A, B, "a-cross", "wrong-token", "duplicate-id"))


def test_shared_destination_duplicate_object_job_and_source_token_abstain():
    admin = publication("ja", A, "1")+publication("jb", B, "2")
    for extra in (publication("jc", A, "3"), publication("jc", B, "1")):
        _, arms = observe(admin+extra, valid_bookings())
        assert arms["a"]["status"] == "ambiguous_publication"
        assert arms["a"]["contacts"] is None
    shared = {**TRIAL, "arms": [{**TRIAL["arms"][0]}, {**TRIAL["arms"][1], "publication_job_id": "ja"}]}
    _, arms = observe(admin, valid_bookings(), shared)
    assert all(v["status"] == "ambiguous_publication" and v["contacts"] is None for v in arms.values())
    _, arms = observe(admin, valid_bookings()+[promotion("p3", A)])
    assert arms["a"]["status"] == "unavailable" and arms["a"]["contacts"] is None


def test_missing_or_conflicting_publication_and_time_remain_unavailable():
    for bad in (publication("ja", A, "1")[:-1], publication("ja", A, "1", authorized_at=0),
                [publication("ja", A, "1")[i] for i in (0, 2, 1, 3)]):
        _, arms = observe(bad+publication("jb", B, "2"), valid_bookings())
        assert arms["a"]["status"] == "unavailable" and arms["a"]["contacts"] is None
    late_source = [(AT+4, payload) if payload.get("step") == "promotion_saved" and payload.get("promotion_id") == "p1" else (at, payload) for at,payload in valid_bookings()]
    _, arms = observe(publication("ja", A, "1")+publication("jb", B, "2"), late_source)
    assert arms["a"]["status"] == "unavailable"
    untimed = [(0, payload) if payload.get("step") == "promotion_saved" and payload.get("promotion_id") == "p1" else (at, payload) for at,payload in valid_bookings()]
    _, arms = observe(publication("ja", A, "1")+publication("jb", B, "2"), untimed+[promotion("p1", A)])
    assert arms["a"]["status"] == "unavailable"
    for dates in ({"date_from":"bad"}, {"date_to":"2026-01-01"}, {"date_from":"2026-01-01"}):
        result = cg.outcomes({**TRIAL, **dates}, ({}, {}), zone=ZONE, now_ms=AT+10000)
        assert result["status"] == "unavailable"
    with pytest.raises(RuntimeError):
        cg.analytics_zone({"BAI_ANALYTICS_TIMEZONE": "No/Zone"})
