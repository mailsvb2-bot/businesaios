"""Partner search in VK: executor effect -> scoring -> prepared offers. Nobody is contacted."""
from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from application.business_flows.projection import flow_payloads
from runtime._internal import http_transport
from runtime._internal.effects_domains import marketing
from runtime.handler_impl.domains.business_flow_ops import handle_partners


def _answer(*items):
    return SimpleNamespace(status=200, text=json.dumps({"response": {"items": list(items)}}))


@pytest.fixture
def vk(flow, monkeypatch):
    class Fx(marketing.MarketingEffectsMixin):
        event_log = SimpleNamespace(tenant_id="t1", emit=lambda **kw: log.append(kw))

    log, asked, answers = [], [], []
    monkeypatch.setattr(marketing, "assert_called_from_executor", lambda: None)
    monkeypatch.setattr(marketing, "assert_event_log_tenant", lambda *_a, tenant_id, **_k: tenant_id)

    def request(**kw):
        asked.append({k: v[0] for k, v in parse_qs(kw["body"].decode()).items()} | {"url": kw["url"]})
        return answers.pop(0)

    monkeypatch.setattr(http_transport, "sync_request", request)
    monkeypatch.setenv("BAI_PARTNER_DISCOVERY_ENABLED", "1")
    monkeypatch.setenv("BAI_VK_SEARCH_ACCESS_TOKEN", "secret-key")
    flow.effects.discover_partners = Fx().discover_partners

    def campaign(arg):
        return flow.run(handle_partners, op="campaign", arg=arg)[1]

    return SimpleNamespace(campaign=campaign, asked=asked, answers=answers, log=log, flow=flow, env=monkeypatch,
                           facts=lambda: flow_payloads(flow.store, tenant_id="t1", event_type="partners@v1"))


def test_search_saves_scored_candidates_with_a_prepared_offer(vk):
    both, one = {"id": 1, "name": "Йога | клуб", "screen_name": "yoga"}, {"id": 2, "name": "Бег"}
    vk.answers += [_answer(both, {"name": ""}), _answer(both, one)]
    text = vk.campaign("Весна | 10 | йога, бег")
    assert "новых кандидатов — 2" in text and "https://vk.com/yoga" in text and "https://vk.com/club2" in text and "Никому ничего не отправлено" in text
    assert [a["q"] for a in vk.asked] == ["йога", "бег"] and vk.asked[0]["url"] == "https://api.vk.com/method/groups.search"
    steps = [f["step"] for f in vk.facts()]
    assert steps.count("partner_added") == steps.count("partner_pack_prepared") == 2
    assert "secret-key" not in repr(vk.log) + repr(vk.facts()) + text
    partner = next(f["partner_id"] for f in vk.facts() if f["step"] == "partner_pack_prepared")
    assert "Йога клуб" in vk.flow.run(handle_partners, op="pitch", arg=partner)[1]
    vk.answers += [_answer(both), _answer(one)]
    assert "новых кандидатов — 0" in vk.campaign("Весна | 10 | йога, бег")
    assert [f["step"] for f in vk.facts()].count("partner_added") == 2


@pytest.mark.parametrize(("setup", "expected"), [
    (("BAI_PARTNER_DISCOVERY_ENABLED", "0", None), "выключен"),
    (("X", "1", SimpleNamespace(status=200, text='{"error":{"error_code":27}}')), "нужен ключ пользователя"),
    (("X", "1", SimpleNamespace(status=503, text="oops")), "не отвечает"),
    (("X", "1", SimpleNamespace(status=200, text="[]")), "не отвечает"),
])
def test_refusal_is_said_plainly_and_saves_no_candidates(vk, setup, expected):
    key, value, answer = setup
    vk.env.setenv(key, value)
    vk.answers += [answer] if answer else []
    assert expected in vk.campaign("Весна | 10 | йога")
    assert [f["step"] for f in vk.facts()] == ["partner_campaign_started"]
