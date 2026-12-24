"""Ad unit economics (port of clientplatform ``yandex_growth_analytics`` metric math).

With a connected cabinet ``/ad_report [7|30]`` reads real Direct reports through the executor and
projects them with ``application.analytics.yandex_direct_growth_projection``. Without one the owner enters
cumulative numbers via ``/ad_stats N | показы | клики | расход RUB``. Local attribution: leads whose source is ``adN`` (``/lead_add Имя | ad1``); bookings are leads that
reached checkout/won, customers are won. Undefined ratios are shown as «—», never as 0.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from application.business_flows import admin as ad
from application.business_flows.ad_proposals import AdDraft, by_ref
from application.business_flows.sales import Lead, Stage

BOOKED = frozenset({Stage.CHECKOUT, Stage.WON})


@dataclass(frozen=True)
class Stats:
    impressions: int
    clicks: int
    cost_minor: int
    currency: str


def replay(payloads: list[dict[str, Any]]) -> dict[str, Stats]:
    out: dict[str, Stats] = {}
    for p in payloads:
        if p.get("step") == "ad_stats_recorded":
            out[p["draft_id"]] = Stats(int(p["impressions"]), int(p["clicks"]), int(p["cost_minor"]), p["currency"])
    return out


def record(drafts: dict[str, AdDraft], arg: str) -> dict[str, Any]:
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) != 4 or not parts[1].isdigit() or not parts[2].isdigit():
        raise ValueError("формат: /ad_stats N | показы | клики | расход RUB")
    d = by_ref(drafts, parts[0])
    imp, clicks = int(parts[1]), int(parts[2])
    if clicks > imp:
        raise ValueError("кликов больше, чем показов")
    cost, cur = ad.parse_money(parts[3]) if parts[3] not in {"0", "0 RUB"} else (0, "RUB")
    return {
        "step": "ad_stats_recorded",
        "draft_id": d.draft_id,
        "impressions": imp,
        "clicks": clicks,
        "cost_minor": cost,
        "currency": cur,
    }


def percent(num: int, den: int) -> str:
    return f"{num * 100 / den:.2f}%" if den else "—"


def unit_cost(cost_minor: int, n: int, currency: str) -> str:
    return ad.money(round(cost_minor / n), currency) if n else "—"


def attribution(leads: list[Lead], ref: int | str) -> tuple[int, int, int]:
    source = f"ad{ref}" if isinstance(ref, int) else ref
    mine = [lead for lead in leads if lead.source.casefold() == source]
    return len(mine), sum(lead.stage in BOOKED for lead in mine), sum(lead.stage == Stage.WON for lead in mine)


def report(drafts: dict[str, AdDraft], stats: dict[str, Stats], leads: list[Lead], *, scoped: bool = False) -> str:
    rows = []
    for n, d in enumerate(drafts.values(), 1):
        s = stats.get(d.draft_id)
        if s is None:
            continue
        ref = d.draft_id if scoped else n
        nl, nb, nw = attribution(leads, ref)
        rows.append(
            f"{ref}. {d.title}: показы {s.impressions}, клики {s.clicks}, CTR {percent(s.clicks, s.impressions)}, "
            f"расход {ad.money(s.cost_minor, s.currency)}\n   CPC {unit_cost(s.cost_minor, s.clicks, s.currency)} · "
            f"лиды {nl}, CPL {unit_cost(s.cost_minor, nl, s.currency)} · записи {nb}, "
            f"стоимость записи {unit_cost(s.cost_minor, nb, s.currency)} · клиенты {nw}, CAC {unit_cost(s.cost_minor, nw, s.currency)}"
        )
    return "📈 Экономика рекламы (данные вводите из кабинета Директа)\n" + (
        "\n".join(rows) or "Нет данных. /ad_stats N | показы | клики | расход RUB"
    )


def report_plan(drafts: dict[str, AdDraft], managed: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What to ask the cabinet: {account: {"ads": {ad id: draft}, "campaigns": {campaign id: name}}} of this business."""
    plan: dict[str, dict[str, Any]] = {}
    for p in managed:
        plan.setdefault(str(p["account_id"]), {"ads": {}, "campaigns": {}})["campaigns"][str(p["campaign_id"])] = str(p.get("name") or "")
    for d in drafts.values():
        if d.target is None:
            continue
        slot = plan.setdefault(d.target["account_id"], {"ads": {}, "campaigns": {}})
        slot["campaigns"].setdefault(d.target["campaign_id"], d.title)
        ad_id = str((d.publication or {}).get("provider_object_id") or "")
        if ad_id.isdecimal():
            slot["ads"][ad_id] = d
    return plan


def cabinet_report(plan: dict[str, dict[str, Any]], leads: list[Lead], read: Any, *, days: int, today: Any) -> str:
    """Cabinet truth per campaign plus our own leads, bookings and clients of the ads that have an id.

    ``read(account, by, ids, date_from, date_to, currency_campaign_id)`` is the executor's ad provider effect."""
    from application.analytics.yandex_direct_growth_projection import (
        CanonicalAdOutcomes,
        ProviderAdMetrics,
        TrackedAd,
        period_window,
        project_yandex_growth,
    )

    start, end = period_window(days, today=today)
    ads, rows, outcomes, lines = [], [], {}, []
    for account, slot in sorted(plan.items()):
        campaigns = slot["campaigns"]
        out = read(account, "campaign", sorted(campaigns), start, end, min(campaigns))
        currency = str(out["currency"])
        for r in out["rows"]:
            name = r["name"] or campaigns[r["id"]] or r["id"]
            lines.append(f"• {name} [{r['id']}]: показы {r['impressions']}, клики {r['clicks']}, CTR {percent(r['clicks'], r['impressions'])}, "
                         f"расход {_micros(r['cost_micros'], currency)}, CPC {_micros(r['cost_micros'], currency, r['clicks'])}")
        if not slot["ads"]:
            continue
        found = {r["id"]: r for r in read(account, "ad", sorted(slot["ads"]), start, end, min(campaigns))["rows"]}
        for ad_id, d in slot["ads"].items():
            campaign = d.target["campaign_id"]
            if found[ad_id]["campaign_id"] not in ("", campaign):
                raise ValueError("объявление в кабинете относится к другой кампании")
            ads.append(TrackedAd(account, campaign, ad_id, currency, d.title))
            rows.append(ProviderAdMetrics(account, campaign, ad_id, *(found[ad_id][k] for k in ("impressions", "clicks", "cost_micros"))))
            mine = [x for x in leads if x.source.casefold() == d.draft_id.casefold()]
            for bucket, ids in zip(outcomes.setdefault(campaign, (set(), set(), set())), (
                    {x.lead_id for x in mine}, {x.lead_id for x in mine if x.stage in BOOKED}, {x.lead_id for x in mine if x.stage == Stage.WON}), strict=True):
                bucket |= ids
    growth = project_yandex_growth(ads=ads, provider_rows=rows, date_from=start, date_to=end, canonical_outcomes=[
        CanonicalAdOutcomes(c, *(frozenset(x) for x in sets)) for c, sets in outcomes.items()])
    own = [f"• {c.name}: объявлений {c.tracked_ads}, лиды {c.leads}, CPL {_micros(c.cost_micros, c.currency, c.leads)}, записи {c.bookings}, "
           f"клиенты {c.won}, CAC {_micros(c.cost_micros, c.currency, c.won)}" for c in growth.campaigns]
    total = _micros(growth.cost_micros, growth.currency) if growth.currency else "валюты разные, не суммируется"
    return (f"📈 Яндекс Директ {start} — {end} (данные кабинета, без НДС)\n" + "\n".join(lines)
            + ("\n\n🎯 Результат наших объявлений\n" + "\n".join(own) + f"\nРасход на них: {total}" if own else ""))[:3900]


def _micros(cost: int | None, currency: str | None, n: int = 1) -> str:
    return ad.money(round(cost / n / 10_000), str(currency)) if cost is not None and n else "—"
