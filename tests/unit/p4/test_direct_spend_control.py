"""Spend control over the sealed Direct transport: executor adapter -> transport -> DirectSpendControl. Fake HTTP only."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

import runtime.ads.connector_wiring as cw
from application.business_flows import ad_proposals as ap
from application.business_flows import ad_spend_guard as sg
from core.policies.telegram.routes.business_flow_routes import BUSINESS_FLOW_COMMANDS
from interfaces.ads.yandex_direct_spend_control import DirectSpendError, parse_daily_spend
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.admin_ops import _direct_ad_op
from runtime.handler_impl.domains.public_event_ops import _ExecutorAdProvider
from tests.unit.p4.test_p4_1b_direct_executor_chain import BODY, ENV, Effects, ListingTokens

DAY = "2026-12-24"


class Cabinet:
    """A tiny stateful Direct account: one managed campaign, its ads and a spend report."""

    def __init__(self):
        self.calls, self.writes, self.report = [], [], {"status": 200, "text": f"{DAY}\t7\t1500000\n"}
        self.campaigns = {7: self.campaign(7, "Весна")}
        self.groups, self.ads = {}, {109: self.ad(109, 7), 555: self.ad(555, 7, status="ACCEPTED", state="ON")}
        self.apply = True

    @staticmethod
    def campaign(ident, name, **over):
        return {"Id": ident, "Name": name, "Type": "UNIFIED_CAMPAIGN", "State": "OFF", "Status": "DRAFT", "StatusPayment": "ALLOWED",
                "Currency": "RUB", "Funds": {"Mode": "CAMPAIGN_FUNDS", "CampaignFunds": {"Balance": 5_000_000_000}},
                "UnifiedCampaign": {"BiddingStrategy": {"Search": {"BiddingStrategyType": "HIGHEST_POSITION"},
                                                        "Network": {"BiddingStrategyType": "SERVING_OFF"}}}, **over}

    @staticmethod
    def ad(ident, campaign, status="DRAFT", state="OFF"):
        return {"Id": ident, "CampaignId": campaign, "Status": status, "State": state}

    async def post(self, url, *, headers, data):
        service, method, p = url.rsplit("/", 1)[1], data.get("method"), data["params"]
        assert "/json/v501/" in url and headers["Client-Login"] == "acc"
        self.calls.append((service, method))
        if service == "reports":
            assert headers["returnMoneyInMicros"] == "true"
            return self.report
        if service == "dictionaries":
            return {"result": {"Currencies": [{"Currency": "RUB", "Properties": [{"Name": "MinimumWeeklySpendLimit", "Value": "300000000"}]}]}}
        if method == "get":
            table, key = {"campaigns": (self.campaigns, "Campaigns"), "ads": (self.ads, "Ads"), "adgroups": (self.groups, "AdGroups")}[service]
            ids = p["SelectionCriteria"].get("Ids")
            return {"result": {key: [r for i, r in table.items() if ids is None or i in ids]}}
        self.writes.append((service, method, p))
        if method == "add":
            row = next(iter(p.values()))[0]
            if service == "campaigns":
                self.campaigns[8] = self.campaign(8, row["Name"])
                return {"result": {"AddResults": [{"Id": 8}]}}
            self.groups[21] = {"Id": 21, "Name": row["Name"], "CampaignId": row["CampaignId"]}
            return {"result": {"AddResults": [{"Id": 21}]}}
        if method == "update":
            row = p["Campaigns"][0]
            if self.apply:
                self.campaigns[row["Id"]]["UnifiedCampaign"] = row["UnifiedCampaign"]
            return {"result": {"UpdateResults": [{"Id": row["Id"]}]}}
        ident = p["SelectionCriteria"]["Ids"][0]
        self.ads[ident].update({"Status": "MODERATION"} if method == "moderate" else {"State": "SUSPENDED"})
        return {"result": {f"{method.capitalize()}Results": [{"Id": ident}]}}


@pytest.fixture
def cabinet(monkeypatch, tmp_path):
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED", "1")
    tokens, http = ListingTokens(), Cabinet()
    tokens.rows[("t1", "yandex_direct", "b1::acc")] = {"access_token": "secret-token"}
    cw.register_ad_provider_transport("t1", cw.DirectAdProviderTransport(
        read_service=None, gateway=None, tokens=tokens, http=http, idempotency_store=InMemoryIdempotencyStore(), staging_dir=tmp_path))
    return http


def provider(ad_ids=("109",)):
    return _ExecutorAdProvider(Effects(), BODY, ENV, lambda campaign_id: list(ad_ids))


def test_budget_readout_is_exact_and_uses_the_owner_strategy_text(cabinet):
    out = provider().read_budget("x", campaign_id="7", report_date=DAY, now=None)
    assert (out.available_budget_minor, out.spent_today_minor, out.minimum_weekly_micros) == (500_000, 150, 300_000_000)
    assert (out.external_account_id, out.currency, out.strategy, out.launch_eligible) == ("acc", "RUB", "bai-managed:weekly=none", True)
    assert cabinet.writes == []


@pytest.mark.parametrize("report", [{"status": 201, "text": ""}, {"status": 500, "text": ""}, {"status": 200, "text": f"{DAY}\t8\t1\n"}])
def test_unfinished_failed_or_foreign_report_is_never_zero_spend(cabinet, report):
    cabinet.report = report
    with pytest.raises(sg.ProviderReadError):
        provider().read_budget("x", campaign_id="7", report_date=DAY, now=None)


def test_empty_report_is_a_real_zero_and_shared_balance_is_refused(cabinet):
    cabinet.report = {"status": 200, "text": ""}
    assert provider().read_budget("x", campaign_id="7", report_date=DAY, now=None).spent_today_minor == 0
    cabinet.campaigns[7]["Funds"] = {"Mode": "SHARED_ACCOUNT_FUNDS", "SharedAccountFunds": {"Spend": 1}}
    with pytest.raises(sg.SpendInvariantViolation, match="shared_account"):
        provider().read_budget("x", campaign_id="7", report_date=DAY, now=None)
    with pytest.raises(DirectSpendError):
        parse_daily_spend(f"{DAY}\t7\t-5", campaign_id=7, day=DAY)


def test_consented_cap_is_applied_once_and_matches_the_guard(cabinet):
    p = provider()
    first = p.configure_budget("x", campaign_id="7", hard_cap_minor=100_000, daily_cap_minor=10_000, idempotency_key="k")
    again = p.configure_budget("x", campaign_id="7", hard_cap_minor=100_000, daily_cap_minor=10_000, idempotency_key="k")
    assert first["weekly_spend_limit_micros"] == 700_000_000 and first["reconciled"] is False and again["reconciled"] is True
    assert [w[:2] for w in cabinet.writes] == [("campaigns", "update")]
    out = p.read_budget("x", campaign_id="7", report_date=DAY, now=None)
    assert out.strategy == sg.managed_strategy(100_000, 10_000)


def test_unconfirmed_cap_and_serving_campaign_are_failures(cabinet):
    cabinet.apply = False
    with pytest.raises(sg.ProviderReadError, match="not_reconciled"):
        provider().configure_budget("x", campaign_id="7", hard_cap_minor=100_000, daily_cap_minor=10_000, idempotency_key="k")
    cabinet.writes.clear()
    cabinet.campaigns[7].update(State="ON", Status="ACCEPTED")
    with pytest.raises(sg.SpendInvariantViolation, match="not_draft_off"):
        provider().configure_budget("x", campaign_id="7", hard_cap_minor=100_000, daily_cap_minor=10_000, idempotency_key="k")
    assert cabinet.writes == []


def test_moderation_and_suspension_touch_only_our_ads(cabinet):
    p = provider()
    assert p.moderate_ad("x", campaign_id="7", idempotency_key="m")["changed_ad_ids"] == ["109"]
    assert p.moderate_ad("x", campaign_id="7", idempotency_key="m")["changed_ad_ids"] == []
    assert p.suspend_ad("x", campaign_id="7", idempotency_key="s")["changed_ad_ids"] == ["109"]
    assert cabinet.ads[555] == Cabinet.ad(555, 7, status="ACCEPTED", state="ON")  # the owner's own ad is untouched
    cabinet.writes.clear()
    with pytest.raises(sg.SpendInvariantViolation, match="published_ads_missing"):
        provider(()).suspend_ad("x", campaign_id="7", idempotency_key="s")
    cabinet.ads[110] = Cabinet.ad(110, 99)
    with pytest.raises(sg.SpendInvariantViolation, match="ad_campaign_identity_mismatch"):
        provider(("109", "110")).suspend_ad("x", campaign_id="7", idempotency_key="s")
    assert cabinet.writes == []


def test_managed_campaign_is_a_disabled_draft_and_repeat_finds_it(cabinet):
    fx = Effects()
    text, fact = _direct_ad_op(BODY, fx, ENV, {}, {}, "ad_campaign", "acc | Йога | 213")
    assert (fact["step"], fact["campaign_id"], fact["ad_group_id"]) == ("ad_managed_campaign", "8", "21") and "Показы выключены" in text
    _, again = _direct_ad_op(BODY, fx, ENV, {}, {}, "ad_campaign", "acc | Йога | 213")
    assert again == fact and [w[:2] for w in cabinet.writes] == [("campaigns", "add"), ("adgroups", "add")]
    created = cabinet.writes[0][2]["Campaigns"][0]["UnifiedCampaign"]["BiddingStrategy"]
    assert created["Network"] == {"BiddingStrategyType": "SERVING_OFF"}
    text, fact = _direct_ad_op(BODY, fx, ENV, {}, {}, "ad_campaign", "acc | Йога | Москва")
    assert fact is None and "формат" in text
    assert BUSINESS_FLOW_COMMANDS["/ad_campaign"] == ("business_admin@v1", "ad_campaign", True)


def test_foreign_account_and_ambiguous_account_are_refused(cabinet):
    transport = cw.registered_ad_provider_transport("t1")

    def call(**p):
        return transport(action="read_budget", params={"campaign_id": "7", "report_date": DAY, **p}, idempotency_key="", tenant_id="t1")

    assert call(business_id="b1", account_id="other")["error"] == "direct_connection_missing"
    transport.tokens.rows[("t1", "yandex_direct", "b1::second")] = {"access_token": "y"}
    assert call(business_id="b1")["error"] == "direct_account_ambiguous"
    assert cabinet.calls == []


def test_published_ids_come_from_this_business_and_campaign_only():
    def ad(draft, business, campaign, ident):
        return [{"step": "ad_drafted", "draft_id": draft, "business_id": business, "title": "t", "text": "x", "url": "https://e.org"},
                {"step": "ad_target_selected", "draft_id": draft, "business_id": business, "account_id": "acc", "campaign_id": campaign, "ad_group_id": "1"},
                {"step": "ad_publication_checked", "draft_id": draft, "business_id": business, "publication": {"status": "pending", "provider_object_id": ident}}]
    facts = ad("d1", "b1", "7", "109") + ad("d2", "b2", "7", "200") + ad("d3", "b1", "9", "300")
    assert ap.published_ad_ids(facts, business_id="b1", campaign_id="7") == ["109"]


def test_whole_launch_and_stop_through_the_operation_queue(cabinet, monkeypatch):
    monkeypatch.setenv("BAI_AD_SPEND_MUTATIONS_ENABLED", "1")
    now, tz = datetime(2026, 12, 24, 12, tzinfo=UTC), sg.ZoneInfo("Europe/Moscow")
    env = {"BAI_AD_SPEND_CEILING_MINOR": "100000", "BAI_AD_SPEND_MUTATIONS_ENABLED": "1"}
    p, token = provider(), {"access_token": "executor"}
    auth, fact = sg.prepare_authorization(p, token, business_id="b1", connection_id="c", external_account_id="acc", external_campaign_id="7",
        hard_cap_minor=100_000, daily_cap_minor=10_000, expires_at=now + sg.timedelta(minutes=5), report_date=DAY, tz=tz, now=now, env=env)
    facts = [fact, sg.request_consent([fact], auth, now=now)]
    facts.append(sg.grant_consent(facts, auth, expected_terms_hash=sg.terms_hash(auth), expected_snapshot_hash=sg.snapshot_hash(auth.consent),
                                  receipt_id="d", now=now))
    facts.append(sg.queue_operation(facts, auth, "launch", env=env, now=now))
    facts += sg.process_one_operation(facts, p, token, tz=tz, env=env, now=now)
    assert facts[-1]["step"] == "ad_spend_launched" and cabinet.ads[109]["Status"] == "MODERATION"
    facts += sg.revoke_consent(facts, auth, actor_member_id="owner", now=now)
    facts += sg.process_one_operation(facts, p, token, tz=tz, env=env, now=now)
    assert facts[-1]["step"] == "ad_spend_stopped" and cabinet.ads[109]["State"] == "SUSPENDED"
