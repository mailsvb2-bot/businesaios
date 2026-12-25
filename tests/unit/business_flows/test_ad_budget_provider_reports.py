import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from application.business_flows import ad_spend_guard as sg
from contracts.ad_signal import DIRECT_COST_VERIFICATION_CONTRACT
from contracts.product_contract import CommercialScope
from interfaces.ads.effects_http_client import EffectsHTTPClient
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from tests.unit.p4.test_p4_1b_direct_executor_chain import direct  # noqa: F401


def today():
    return datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()


def request(transport, *, day=None, business="b1", account="acc", campaign=7):
    return transport(action="read_campaign_cost", tenant_id="t1", idempotency_key="",
        params={"business_id": business, "account_id": account, "campaign_id": campaign, "report_date": day or today()})


def wire_http(fixture, monkeypatch, *, text=None, status=200, client="acc", currency="RUB", client_status=200, client_text=None, rotate_on=None):
    calls = []
    def post(**kw):
        calls.append(kw)
        if rotate_on and kw["url"].endswith(rotate_on):
            fixture.tokens.rows[("t1","yandex_direct","b1::acc")] = {"access_token":"rotated"}
        if kw["url"].endswith("/clients"):
            raw=client_text if client_text is not None else json.dumps({"result":{"Clients":[{"Login":client,"ClientId":10,"Currency":currency}]}})
            return SimpleNamespace(status=client_status, json={"ignored":True}, text=raw)
        return SimpleNamespace(status=status, json=None, text=text if text is not None else "Date\tCampaignId\tCost\n"+today()+"\t7\t123456789\n")
    monkeypatch.setattr("interfaces.ads.effects_http_client.http_post", post)
    fixture.transport.http = EffectsHTTPClient()
    return calls


def test_sealed_official_read_and_exact_identity(direct, monkeypatch):  # noqa: F811
    calls = wire_http(direct, monkeypatch)
    out = request(direct.transport)
    assert out["verification_contract"]==DIRECT_COST_VERIFICATION_CONTRACT
    assert out["status"] == "verified" and out["cost_micros"] == 123456789 and out["client_id"] == 10
    assert (out["business_id"], out["tenant_id"], out["currency"]) == ("b1", "t1", "RUB")
    assert [c["url"] for c in calls] == ["https://api.direct.yandex.com/json/v5/clients","https://api.direct.yandex.com/json/v501/reports"]
    p = calls[1]["data"]["params"]
    assert p["SelectionCriteria"] == {"DateFrom": today(), "DateTo": today(),
        "Filter":[{"Field":"CampaignId","Operator":"IN","Values":["7"]}]}
    assert p["FieldNames"] == ["Date","CampaignId","Cost"] and p["IncludeVAT"] == "YES" and p["DateRangeType"] == "CUSTOM_DATE"
    assert calls[1]["headers"]["processingMode"] == "online" and calls[1]["headers"]["Authorization"] == "Bearer secret-token"
    assert all(c["exact_response"] is True and c["timeout_s"]==10 for c in calls)
    assert "secret-token" not in repr(out)
    calls.clear()
    assert not request(direct.transport, business="b2")["ok"] and not calls
    assert not request(direct.transport, day="2099-12-31")["ok"] and not calls
    direct.tokens.rows[("t1","yandex_direct","b2::acc")] = {"access_token":"other"}
    assert not request(direct.transport)["ok"] and not calls


@pytest.mark.parametrize("text,status,client,currency",[
    ("Date\tCampaignId\tCost\n",200,"acc","RUB"),
    ("Date\tCampaignId\tCost\n2026-01-01\t7\t0",200,"acc","RUB"),
    ("Date\tCampaignId\tCost\n"+"2026-01-01\t8\t0",200,"acc","RUB"),
    ("",202,"acc","RUB"), ("",201,"acc","RUB"), ("",200,"foreign","RUB"), ("",200,"acc","XXX"),
])
def test_incomplete_or_foreign_provider_report_fails_closed(direct,monkeypatch,text,status,client,currency):  # noqa: F811
    calls = wire_http(direct,monkeypatch,text=text,status=status,client=client,currency=currency)
    result = request(direct.transport)
    assert not result["ok"] and "cost_micros" not in result
    if client != "acc" or currency == "XXX":
        assert len(calls) == 1


def test_durable_periods_corrections_currency_and_precision(tmp_path):
    scope = CommercialScope("t1","b1","BUSINESS")
    path = str(tmp_path/"cost.sqlite")
    day = datetime(2026,12,25,11,tzinfo=UTC)
    def report(now, date="2026-12-25", campaign=7, client=10, amount=123456789, currency="RUB"):
        return dict(status="verified",provider="yandex_direct",timezone="Europe/Moscow",account_id="acc",
            campaign_id=campaign,report_date=date,tenant_id="t1",business_id="b1",cost_micros=amount,client_id=client,
            currency=currency,observed_at=now.isoformat(),verification_contract=DIRECT_COST_VERIFICATION_CONTRACT)
    def save(store, rev, data, now):
        return sg.record_provider_cost(store,scope,revision=rev,report=data,account_id=data["account_id"],
            campaign_id=data["campaign_id"],report_date=data["report_date"],now=now)
    with SqliteEventStore(path) as store:
        sg.set_budget_policy(store,scope,revision=0,currency="RUB",timezone="Europe/Moscow",
            limits={"daily":10000,"weekly":20000,"monthly":30000,"total":50000},emergency_stop=False)
        with pytest.raises(sg.SpendInvariantViolation):
            save(store,1,{k:v for k,v in report(day).items() if k!="verification_contract"},day)
        save(store,1,report(day),day)
        save(store,2,report(day,date="2026-12-24",client=11,amount=10**17),day)
        with pytest.raises(sg.SpendInvariantViolation):
            save(store,3,report(day),day)
        with pytest.raises(sg.SpendInvariantViolation):
            save(store,3,{**report(day),"business_id":"b2"},day)
        with pytest.raises(sg.SpendInvariantViolation):
            save(store,3,report(day+timedelta(seconds=1),currency="USD"),day+timedelta(seconds=1))
        later=day+timedelta(seconds=1)
        save(store,3,report(later,amount=1),later)
    with SqliteEventStore(path) as store:
        view=sg.budget_view(store,"t1","b1",now=day)
        assert view["observed_cost_micros"]["RUB"] == {"daily":"1","weekly":str(10**17+1),"monthly":str(10**17+1),"total":str(10**17+1)}
        assert set(view["observed_cost_exceeds_business_limits"]) == {"weekly","monthly","total"}
        assert view["available_minor"] is None and not view["cost_coverage_complete"] and not view["provider_spending_enabled"]
        assert sg.budget_view(store,"t1","b2",now=day)["observed_cost_micros"] == {}
        assert sg.budget_view(store,"t1","b1",now=day+timedelta(days=8))["observed_cost_micros"]["RUB"] == {"total":str(10**17+1)}
        assert len(view["provider_costs"]) == 2 and view["revision"] == 4


@pytest.mark.parametrize("status,body",[
    (500,'{"result":{"Clients":[{"Login":"acc","ClientId":10,"Currency":"RUB"}]}}'),
    (302,'{"result":{"Clients":[{"Login":"acc","ClientId":10,"Currency":"RUB"}]}}'),
    (200,'{"result":{"Clients":[{"Login":"acc","ClientId":10,"Currency":"USD","Currency":"RUB"}]}}'),
    (200,'{"result":{"Clients":[{"Login":"acc","ClientId":10,"Currency":"RUB"}],"LimitedBy":1}}'),
    (200,'{"result":{"Clients":[{"Login":"acc","ClientId":10,"Currency":"RUB"},{"Login":"acc","ClientId":11,"Currency":"RUB"}]}}'),
    (200,'{"result":{"Clients":[{"Login":"acc","ClientId":10,"Currency":"RUB"}]},"error_code":5}'),
])
def test_exact_client_response_fails_before_cost_read(direct,monkeypatch,status,body):  # noqa: F811
    calls=wire_http(direct,monkeypatch,client_status=status,client_text=body)
    assert not request(direct.transport)["ok"] and len(calls)==1


@pytest.mark.parametrize("endpoint",["/clients","/reports"])
def test_rotation_during_either_source_read_fails_closed(direct,monkeypatch,endpoint):  # noqa: F811
    calls=wire_http(direct,monkeypatch,rotate_on=endpoint)
    assert not request(direct.transport)["ok"] and len(calls)==(1 if endpoint=="/clients" else 2)


@pytest.mark.parametrize("status,text",[(302,None),(500,None),(200,"Date\tCampaignId\tCost\n"+today()+"\t7\t1\n"+today()+"\t7\t2\n")])
def test_non_success_or_ambiguous_exact_tsv_rejected(direct,monkeypatch,status,text):  # noqa: F811
    calls=wire_http(direct,monkeypatch,status=status,text=text)
    assert not request(direct.transport)["ok"] and len(calls)==2
