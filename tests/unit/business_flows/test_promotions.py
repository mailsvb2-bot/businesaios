from __future__ import annotations

from functools import partial

import pytest

from application.business_flows import promotions as pm
from runtime.handler_impl.domains.business_flow_ops import handle_bookings

NOW = 1_800_000_000_000


def _brief(**kw) -> pm.Brief:
    base = dict(
        business_name="Анна",
        activity="психолог",
        offering_title="Консультация",
        offering_description="Разбор запроса",
        local_start="20.01 15:00",
        duration_min=60,
    )
    return pm.Brief(**{**base, **kw})


def test_candidates_are_domain_aware_and_guardrailed() -> None:
    cs = pm.candidates(_brief())
    assert [c.style for c in cs] == ["trust", "expert", "concise"]
    assert pm.best_creative(cs).creative_id.startswith("cr_")
    assert [c.style for c in pm.candidates(_brief(activity="сантехник", offering_title="Ремонт крана"))][
        0
    ] == "availability"
    bad = _brief(offering_title="ЛУЧШИЙ В МИРЕ", offering_description="100% гарантия", activity="x")
    assert all(pm.validate(c)[0] for c in pm.candidates(bad))
    assert pm.validate(pm.Creative("cr_0", "Ок", "вылечим всё", "d"))[1] == "medical_claims"
    assert pm.validate(pm.Creative("cr_0", "Ок", "Срочно!!!", "d"))[1] == "excessive_punctuation"


def test_tokens_payloads_and_public_url() -> None:
    assert pm.parse_start_payload("cpa_abcdefghijkl") == "abcdefghijkl"
    assert pm.parse_start_payload("cpa_bad") is None and pm.parse_start_payload("inv_x") is None
    assert (
        pm.public_url("https://ex.ru/b/", "abcdefghijkl")
        == "https://ex.ru/b/clientplatform/acquire?source=abcdefghijkl"
    )
    with pytest.raises(ValueError):
        pm.public_url("http://ex.ru", "abcdefghijkl")


def test_promote_open_once_and_book_with_attribution(flow) -> None:
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-20 15:00 60 Разбор")
    _, text = run(op="promote", arg="1 vk")
    saved = flow.store.events[-1]["payload"]
    token = saved["source_token"]
    assert "[vk]" in text and f"/start cpa_{token}" in text
    run(op="promote", arg="1 vk")  # refresh keeps token and id
    assert flow.store.events[-1]["payload"]["source_token"] == token
    _, text = run(op="promo_open", arg=f"cpa_{token}", user_id="c1")
    assert f"/promo_book {token}" in text
    n = len(flow.store.events)
    run(op="promo_open", arg=f"cpa_{token}", user_id="c1")
    assert len(flow.store.events) == n  # repeat open records nothing
    _, text = run(op="promo_book", arg=token, user_id="c2")
    booked = flow.store.events[-1]["payload"]
    assert "Вы записаны" in text and booked["step"] == "booked" and booked["promotion_id"] == saved["promotion_id"]
    _, text = run(op="promotions")
    assert "открыли 2 · записались 1 · конверсия 50%" in text
    _, text = run(op="promo_book", arg=token, user_id="c3")
    assert "недоступно" in text
    assert "Не получилось" in run(op="promo_open", arg="cpa_zzzzzzzzzzzz")[1]


def test_start_deep_link_routes_to_promo_open() -> None:
    from types import SimpleNamespace

    from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes

    ctx = SimpleNamespace(callback_data="", callback_query_id="", cmd="/start", args="cpa_abcdefghijkl", is_admin=False)
    act = handle_business_flow_routes(ctx, user_id="u")
    assert act is not None


def test_candidates_fallback_when_profile_empty():
    import dataclasses

    from application.business_flows import promotions as pm
    fields = [f.name for f in dataclasses.fields(pm.Brief)]
    vals = {f: "" for f in fields}
    vals.update(offering_title="Промо", local_start="21.11 16:00", duration_min=60)
    cs = pm.candidates(pm.Brief(**vals))
    assert cs
    for c in cs:
        txt = " ".join(str(v) for v in dataclasses.asdict(c).values())
        assert "от\n" not in txt and ". ." not in txt and not txt.rstrip().endswith("от")


def test_acquisition_destination_url_and_native_links() -> None:
    from types import SimpleNamespace

    from application.business_flows import promotions as pm

    camp = SimpleNamespace(campaign_id="p1", token="Tok_1234567890ab")
    bots = [SimpleNamespace(username="my_shop_bot", status="completed")]
    conns = [{"platform": "vk", "status": "active", "connection_type": "vk_community", "external_account_id": "42"}]
    d = pm.acquisition_destination(camp, base_url="https://ex.ru/l", bots=bots, connections=conns)
    assert d.public_url == "https://ex.ru/l" + pm.PUBLIC_PATH + "?source=Tok_1234567890ab" and d.has_native_messenger
    assert {m.url for m in d.messengers} == {"https://t.me/my_shop_bot?start=cpa_Tok_1234567890ab", "https://vk.com/write-42?ref=cpa_Tok_1234567890ab"}
    assert pm.acquisition_destination(camp, base_url="http://bad").public_url is None  # never blocks links
    assert not pm.acquisition_destination(camp).has_native_messenger
    assert pm.resolve_destination({"p1": camp}, "Tok_1234567890ab").campaign_id == "p1"
    slots = [SimpleNamespace(slot_id="a", starts_at_ms=5), SimpleNamespace(slot_id="b", starts_at_ms=3)]
    assert pm.nearest_open_slot(slots).slot_id == "b"
    assert pm.nearest_open_slot(slots, offering_ids={"a": "o1"}, offering_id="o1").slot_id == "a"
    assert pm.nearest_open_slot([]) is None


def test_promote_without_n_uses_nearest_slot_and_shows_url(flow, monkeypatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://ex.ru")
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-22 15:00 60 Поздний")
    run(op="add_slot", arg="2027-01-20 15:00 60 Ранний")
    _, text = run(op="promote", arg="vk")
    saved = flow.store.events[-1]["payload"]
    assert "[vk]" in text and "Ранний" in text and "🌐 https://ex.ru" in text and saved["source_token"] in text


def test_scoped_promotion_and_customer_token_cannot_cross_business(flow, monkeypatch):
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.test")
    owner = partial(flow.run, handle_business_admin)
    book = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for business, title in (("b1", "Alpha"), ("b2", "Zebra")):
        _open_business(flow, business)
        owner(op="direction_add", arg=title, business_id=business)
        owner(op="offering_add", arg=f"individual | {title} | private {title} | 1", business_id=business)
        book(op="add_slot", arg="2027-01-20 15:00 60 #1", business_id=business)
    _, text = book(op="promote", arg="1 vk", business_id="b2")
    saved = flow.store.events[-1]["payload"]
    assert saved["step"] == "promotion_saved" and saved["business_id"] == "b2"
    assert saved["offering_id"] and saved["direction_id"] and "Zebra" in text and "Alpha" not in text
    assert saved["commercial_scope"] == {"tenant_id": "t1", "business_id": "b2", "scope_type": "OFFERING", "direction_id": saved["direction_id"], "offering_id": saved["offering_id"], "offering_ids": ()}
    token = saved["source_token"]
    before = len(flow.store.events)
    assert "не найдена" in book(op="promo_open", arg=token, business_id="b1", user_id="customer")[1]
    assert not book(op="promo_open", arg=token, user_id="customer")[0]["ok"]
    assert len(flow.store.events) == before
    assert "Zebra" in book(op="promo_open", arg=token, business_id="b2", user_id="customer")[1]
    book(op="promo_book", arg=token, business_id="b2", user_id="customer")
    assert flow.store.events[-1]["payload"]["promotion_id"] == saved["promotion_id"]
    assert flow.store.events[-1]["payload"]["business_id"] == "b2"
    assert flow.store.events[-1]["payload"]["commercial_scope"] == saved["commercial_scope"]


def test_scoped_promotion_manual_payment_reporting_is_not_provider_conversion(flow):
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin, handle_business_ops_summary
    from tests.unit.business_flows.test_brand_discovery import _open_business

    owner = partial(flow.run, handle_business_admin)
    book = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for business, title in (("b1", "Alpha"), ("b2", "Zebra")):
        _open_business(flow, business)
        owner(op="direction_add", arg=title, business_id=business)
        owner(op="offering_add", arg=f"individual | {title} | description | 1", business_id=business)
        book(op="add_slot", arg="2027-01-20 15:00 60 #1", business_id=business)
    book(op="promote", arg="1 vk", business_id="b2")
    promotion = flow.store.events[-1]["payload"]
    book(op="promo_book", arg=promotion["source_token"], business_id="b2", user_id="client")
    owner(op="pay", arg="Zebra | 1500 RUB | ref | client", business_id="b2")
    pay = flow.store.events[-1]["payload"]
    assert pay["offering_id"] == promotion["offering_id"] and pay["direction_id"] == promotion["direction_id"]
    assert pay["business_id"] == "b2"
    owner(op="pay", arg="Alpha | 500 RUB | ref | client", business_id="b1")
    assert flow.store.events[-1]["payload"]["business_id"] == "b1"
    summary = partial(flow.run, partial(handle_business_ops_summary, now_ms=NOW))
    # Synthetic event fixture timestamp steps are small: use explicit source rows to check the actual scope and identity.
    from application.business_flows import projection
    from application.business_flows import promotions as pm

    scope = {"tenant_id": "t1", "business_id": "b2"}
    money = pm.attribution_by_outcome(projection.flow_rows(flow.store, event_type="business_admin@v1", **scope),
                                     projection.flow_rows(flow.store, event_type="bookings@v1", **scope), **scope)
    assert money[pay["payment_id"]]["campaign_id"] == promotion["promotion_id"]
    assert money[pay["payment_id"]]["payment_evidence"] == "owner_recorded"
    assert "1500" in summary(op="outcomes", arg="payment", business_id="b2")[1]
    assert "1500" not in summary(op="outcomes", arg="payment", business_id="b1")[1]
