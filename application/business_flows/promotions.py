"""Slot promotions with first-party attribution (port of donor ``promotions`` + ``promotion_creatives``).

Pure and deterministic: copy is built from owner facts only (business activity, offering, slot time),
filtered through the donor guardrails, and never published externally. A campaign is one
(slot, channel) pair with an unguessable source token; ``/start cpa_<token>`` records an ``opened``
touch for that customer and ``/promo_book <token>`` books the slot with the campaign attribution in
the same ``booked`` fact. Re-promoting the same slot+channel refreshes the creative, keeping the token.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from application.business_flows import catalog
from application.business_flows import messenger_switching as ms
from application.business_flows.promotion_attribution import matching_product, scoped_rows
from application.business_flows.promotion_attribution import touches as _touches
from contracts.product_contract import CommercialScope

CANON_PROMOTIONS = True
PREFIX = "cpa_"
PUBLIC_PATH = "/clientplatform/acquire"
CHANNELS = ("telegram", "vk", "max", "whatsapp", "website", "offline")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{12,32}")
_PUNCT = re.compile(r"([!?])\1\1+")
SHAMING = ("стыдно", "позор", "ты виноват", "ты плохой", "ленивый", "слабак")
MEDICAL = ("вылечим", "гарантированно вылечит", "исцеляет", "без побочных эффектов", "избавим навсегда")
DENY = ("100% гарантия", "лучший в мире", "гарантированный результат")
_CONSULT = ("психолог", "психотерап", "консультац", "коуч", "настав", "преподав", "заняти", "терап")
_LOCAL = ("сантех", "ремонт", "установ", "мастер", "автосервис", "автослес", "электрик", "окн", "уборк")


def normalize_token(value: object) -> str:
    v = str(value or "").strip()
    if not _TOKEN.fullmatch(v):
        raise ValueError("неверный код промо-ссылки")
    return v


def start_payload(token: str) -> str:
    return PREFIX + normalize_token(token)


def parse_start_payload(payload: str) -> str | None:
    raw = str(payload or "").strip()
    if not raw.startswith(PREFIX):
        return None
    try:
        return normalize_token(raw.removeprefix(PREFIX))
    except ValueError:
        return None


def public_url(base_url: str, token: str) -> str:
    """Channel-neutral HTTPS acquisition URL (donor ``build_public_promotion_url``)."""
    p = urlsplit(str(base_url or "").strip())
    if p.scheme != "https" or not p.hostname:
        raise ValueError("адрес лендинга должен быть HTTPS")
    if p.query or p.fragment:
        raise ValueError("адрес лендинга без query и fragment")
    q = "source=" + normalize_token(token)  # token charset [A-Za-z0-9_-] needs no escaping
    return urlunsplit(("https", p.netloc, p.path.rstrip("/") + PUBLIC_PATH, q, ""))


@dataclass(frozen=True)
class Creative:
    creative_id: str
    headline: str
    primary_text: str
    description: str
    cta: str = "Записаться"
    style: str = "direct"


@dataclass(frozen=True)
class Brief:
    business_name: str
    activity: str
    offering_title: str
    offering_description: str
    local_start: str
    duration_min: int


def _compact(v: object, n: int) -> str:
    return " ".join(str(v or "").split())[:n].rstrip()


def _caps(v: str) -> bool:
    letters = [c for c in v if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters)


def validate(c: Creative) -> tuple[bool, str]:
    if len(c.headline) > 60:
        return False, "headline_too_long"
    if len(c.primary_text) > 420:
        return False, "primary_text_too_long"
    if len(c.description) > 100:
        return False, "description_too_long"
    text = " ".join((c.headline, c.primary_text, c.description)).strip()
    low = text.lower()
    if _caps(c.headline) or _caps(c.primary_text):
        return False, "all_caps_disallowed"
    if _PUNCT.search(text):
        return False, "excessive_punctuation"
    if any(p in low for p in SHAMING):
        return False, "shaming_language"
    if any(p in low for p in MEDICAL):
        return False, "medical_claims"
    if any(p in low for p in DENY):
        return False, "deny_phrase"
    return True, "ok"


def _cand(b: Brief, style: str, headline: str, primary: str, desc: str) -> Creative:
    h, p, d = _compact(headline, 60), _compact(primary, 420), _compact(desc, 100)
    parts = (b.business_name, b.offering_title, b.local_start, b.duration_min, style, h, p)
    cid = "cr_" + hashlib.sha256("||".join(str(x or "").strip() for x in parts).encode()).hexdigest()[:16]
    return Creative(cid, h, p, d, "Записаться", style)


def _kind(b: Brief) -> str:
    ctx = " ".join((b.business_name, b.activity, b.offering_title, b.offering_description)).lower()
    if any(m in ctx for m in _CONSULT):
        return "consultation"
    return "local_service" if any(m in ctx for m in _LOCAL) else "general"


def candidates(b: Brief) -> list[Creative]:
    """Three domain-aware variants (donor ``generate_promotion_candidates``); unsafe ones dropped."""
    details = _compact(b.offering_description or b.activity, 190) or "Онлайн-запись на удобное время"
    biz, off, when, mins = (
        _compact(b.business_name, 80) or "нашей команды",
        _compact(b.offering_title, 100),
        _compact(b.local_start, 40),
        b.duration_min,
    )
    kind = _kind(b)
    if kind == "consultation":
        variants = [
            ("trust", off, f"{details}. Доступно время: {when}. Можно спокойно посмотреть формат встречи и записаться онлайн.", f"{mins} минут · {biz}"),
            ("expert", f"Встреча с {biz}", f"{off}. {details}. Ближайшее свободное время — {when}.", "Выберите удобное время без переписки"),
            ("concise", f"Свободное время: {off}", f"{when}, {mins} минут. Запись онлайн.", biz),
        ]
    elif kind == "local_service":
        variants = [
            ("availability", f"Свободное время: {off}", f"{biz}. {details}. Можно записаться на {when}. Откройте карточку и подтвердите время.", f"{mins} минут · запись онлайн"),
            ("service", off, f"{details}. Доступно время: {when}. Запишитесь напрямую без звонков и ожидания ответа.", biz),
            ("concise", f"{off} · {when}", f"Свободное время у {biz}. Нажмите, чтобы записаться.", f"Продолжительность: {mins} минут"),
        ]
    else:
        variants = [
            ("direct", off, f"{details}. Свободное время: {when}. Посмотрите подробности и запишитесь онлайн.", f"{mins} минут · {biz}"),
            ("business", f"Предложение от {biz}", f"{off}. {details}. Доступно: {when}.", "Прямая запись без лишней переписки"),
            ("concise", f"Свободно: {off}", f"{when}, {mins} минут. Записаться онлайн.", biz),
        ]
    vs = [_cand(b, *v) for v in variants]
    safe = [c for c in vs if validate(c)[0]]
    if safe:
        return safe
    fallback, fixed = (_cand(b, *v) for v in (
        ("fallback", _compact(b.offering_title, 60) or "Запись на услугу",
         f"Доступно время: {b.local_start}. Посмотрите подробности и запишитесь на удобное время.", f"{mins} минут · запись онлайн"),
        ("fixed_safe_fallback", "Запись на услугу", f"Доступно время: {when}. Посмотрите подробности и запишитесь онлайн.", f"Продолжительность: {mins} минут"),
    ))
    return [fallback if validate(fallback)[0] else fixed]


def _score(c: Creative) -> float:
    s = 0.1 + (0.05 if 10 <= len(c.headline) <= 45 else 0)
    low = (c.primary_text + " " + c.description).lower()
    s += 0.05 if any(m in low for m in ("запис", "консультац", "встреч", "услуг", "время")) else 0
    return s + (0.02 if "!" not in low else 0)


def best_creative(cands: list[Creative]) -> Creative:
    valid = [c for c in cands if validate(c)[0]]
    if not valid:
        raise ValueError("нет безопасного варианта текста")
    return max(valid, key=lambda c: (_score(c), c.creative_id))


@dataclass
class Campaign:
    campaign_id: str
    slot_id: str
    channel: str
    token: str
    creative: Creative
    opened: set[str] = field(default_factory=set)
    booked: set[str] = field(default_factory=set)
    commercial_scope: CommercialScope | None = None


def scope_for_slot(catalogue, tenant_id, business_id, offering_id):
    if business_id:
        scope, selected = catalog.resolve_commercial_scope(catalogue, CommercialScope(tenant_id, business_id, "OFFERING", offering_id=offering_id))
        return scope, selected[0]
    offering = catalogue.offerings.get(str(offering_id or ""))
    if offering_id and (not offering or offering.archived):
        raise ValueError("предложение неактивно или не принадлежит бизнесу")
    return None, offering


def validate_campaign_scope(catalogue, campaign, tenant_id, business_id):
    if campaign.commercial_scope:
        selected, _ = catalog.resolve_commercial_scope(catalogue, campaign.commercial_scope)
        if selected != campaign.commercial_scope or (tenant_id, business_id) != (selected.tenant_id, selected.business_id):
            raise ValueError("promotion_scope_changed")


def scope_fact(scope):
    return {"commercial_scope": asdict(scope), "scope_type": scope.scope_type} if scope else {}


def replay(payloads: list[dict[str, Any]]) -> dict[str, Campaign]:
    """Campaigns from bookings@v1 facts; ``booked`` facts carrying ``promotion_id`` attribute bookings."""
    out: dict[str, Campaign] = {}
    for p in payloads:
        step, cid = p.get("step"), str(p.get("promotion_id") or "")
        if step == "promotion_saved":
            cr = Creative(**p["creative"])
            scope = CommercialScope.from_mapping(p["commercial_scope"]) if "commercial_scope" in p else None
            if cid in out:
                if out[cid].commercial_scope != scope:
                    raise ValueError("promotion_scope_changed")
                out[cid].creative = cr
            else:
                out[cid] = Campaign(cid, p["slot_id"], p["channel"], p["source_token"], cr, commercial_scope=scope)
        elif cid in out and step == "promotion_opened":
            out[cid].opened.add(str(p.get("customer_id") or ""))
        elif cid in out and step == "booked":  # a promoted booking implies an opened touch (donor records both)
            out[cid].opened.add(str(p.get("customer_id") or ""))
            out[cid].booked.add(str(p.get("customer_id") or ""))
    return out


def by_token(camps: dict[str, Campaign], token: str) -> Campaign:
    t = normalize_token(token)
    for c in camps.values():
        if c.token == t:
            return c
    raise ValueError("промо-ссылка не найдена")


def save(camps: dict[str, Campaign], *, slot_id: str, channel: str, brief: Brief, new_token: str, commercial_scope: CommercialScope | None = None) -> dict[str, Any]:
    """Create or refresh the (slot, channel) campaign (donor ``create_or_refresh_campaign``)."""
    ch = str(channel or "telegram").strip().lower()
    if ch not in CHANNELS:
        raise ValueError("канал: " + ", ".join(CHANNELS))
    existing = next((c for c in camps.values() if c.slot_id == slot_id and c.channel == ch), None)
    if existing and existing.commercial_scope != commercial_scope:
        raise ValueError("promotion_scope_changed")
    token = existing.token if existing else normalize_token(new_token)
    cid = existing.campaign_id if existing else "pr_" + hashlib.sha256(f"{slot_id}:{ch}".encode()).hexdigest()[:12]
    cr = best_creative(candidates(brief))
    return {
        "step": "promotion_saved",
        "promotion_id": cid,
        "slot_id": slot_id,
        "channel": ch,
        "source_token": token,
        "creative": cr.__dict__,
        **scope_fact(commercial_scope),
    }


def opened_fact(c: Campaign, customer_id: str) -> dict[str, Any] | None:
    """One ``opened`` touch per customer per campaign (repeat opens add nothing)."""
    if customer_id in c.opened:
        return None
    return {
        "step": "promotion_opened",
        "promotion_id": c.campaign_id,
        "slot_id": c.slot_id,
        "customer_id": customer_id,
        "source_token": c.token,
        **scope_fact(c.commercial_scope),
    }


def card(c: Campaign, slot_line: str) -> str:
    cr = c.creative
    return f"📣 {cr.headline}\n\n{cr.primary_text}\n{cr.description}\n\n🗓 {slot_line}\n{cr.cta}: /promo_book {c.token}"


def stats_text(camps: dict[str, Campaign], slot_line) -> str:
    if not camps:
        return "📣 Промо-кампаний нет. Создать: /promote N [канал] (N из /slots)"
    lines = ["📣 Промо-кампании"]
    for i, c in enumerate(camps.values(), 1):
        o, b = len(c.opened), len(c.booked)
        conv = f"{round(100 * b / o)}%" if o else "—"
        lines.append(
            f"{i}. [{c.channel}] {c.creative.headline} · {slot_line(c.slot_id)}\n   открыли {o} · записались {b} · конверсия {conv}\n   ссылка: /start {PREFIX}{c.token}"
        )
    return "\n".join(lines)


def open_channel(
    camps: dict[str, Campaign], token: str, *, customer_id: str, active_customers: set[str]
) -> tuple[Campaign, dict[str, Any] | None]:
    """Verified touch for an existing channel customer (donor ``open_channel_promotion``)."""
    camp = by_token(camps, token)  # campaigns are replayed per tenant, so a foreign token never resolves
    if customer_id not in active_customers:
        raise ValueError("атрибуция промо требует активного клиента этого бизнеса")
    return camp, opened_fact(camp, customer_id)


def open_channel_for_identity(
    camps: dict[str, Campaign],
    token: str,
    *,
    platform: str,
    external_subject: str,
    identities: dict[tuple[str, str], str],
) -> tuple[Campaign, dict[str, Any] | None]:
    """Resolve an active channel identity first (donor ``open_channel_promotion_for_identity``)."""
    key = (str(platform or "").strip().lower(), str(external_subject or "").strip())
    customer_id = identities.get(key)
    if not key[1] or customer_id is None:
        raise ValueError("атрибуция промо требует активной идентичности клиента в канале")
    return open_channel(camps, token, customer_id=customer_id, active_customers={customer_id})


@dataclass(frozen=True)
class Destination:
    """Donor acquisition_destination: channel-neutral URL + native messenger deep links for one token."""

    campaign_id: str
    source_token: str
    public_url: str | None
    messengers: tuple[ms.PublicDestination, ...]

    @property
    def has_native_messenger(self) -> bool:
        return bool(self.messengers)


def acquisition_destination(campaign: Any, *, base_url: str = "", bots: Iterable[Any] = (),
          connections: Iterable[Mapping[str, Any]] = ()) -> Destination:  # fmt: skip
    token = normalize_token(campaign.token)
    try:
        url = public_url(base_url, token) if str(base_url or "").strip() else None
    except ValueError:
        url = None  # misconfigured base URL never blocks messenger links
    links = ms.public_destinations(start_payload(token), bots=list(bots), connections=list(connections))
    return Destination(str(campaign.campaign_id), token, url, links)


def resolve_destination(camps: Mapping[str, Any], token: str, **kw: Any) -> Destination:
    """Donor resolve_acquisition_destination: public source token -> the same destination."""
    return acquisition_destination(by_token(dict(camps), token), **kw)


def nearest_open_slot(slots: Iterable[Any], *, offering_ids: Mapping[str, str] | None = None,
                 offering_id: str = "") -> Any | None:  # fmt: skip
    """Donor prepare_nearest_acquisition_destination slot choice: earliest open slot (optionally of one offering)."""
    pool = [s for s in slots if not offering_id or (offering_ids or {}).get(s.slot_id) == offering_id]
    return min(pool, key=lambda s: s.starts_at_ms) if pool else None


_LABEL = {"telegram": "Telegram", "vk": "ВКонтакте", "max": "MAX"}


def destination_lines(d: Destination) -> list[str]:
    out = [f"🌐 {d.public_url}"] if d.public_url else []
    out += [f"💬 {_LABEL.get(m.platform, m.platform)}: {m.url}" for m in d.messengers]
    return out


# --- attribution spine & revenue attribution (donor attribution / revenue_attribution / outcomes) ---
Row = tuple[int, dict[str, Any]]  # (timestamp_ms, payload) as flow_rows yields


def customer_trace(booking_rows: Iterable[Row], customer_id: str, **scope) -> dict[str, Any] | None:
    """Donor get_customer_acquisition_trace: the customer's immutable first campaign touch, or None."""
    hits = [t for t in _touches(booking_rows, **scope) if t["customer_id"] == str(customer_id)]
    return min(hits, key=lambda t: t["at_ms"]) if hits else None


def booking_trace(booking_rows: Iterable[Row], slot_id: str, **scope) -> dict[str, Any] | None:
    """Donor get_booking_acquisition_trace: the campaign attribution carried by the slot's booked fact."""
    hits = [t for t in _touches(booking_rows, **scope) if t["kind"] == "booked" and t["slot_id"] == slot_id]
    return hits[-1] if hits else None


def outcomes(admin_rows: Iterable[Row], booking_rows: Iterable[Row], *, outcome_type: str = "", customer_id: str = "",
             occurred_from: int | None = None, occurred_to: int | None = None, limit: int = 100, **scope) -> list[dict[str, Any]]:
    """Donor list_business_outcomes: raw outcome facts (payment / refund / booking), filtered, newest first."""
    if not 1 <= int(limit) <= 500:
        raise ValueError("limit 1..500")
    return _all_outcomes(admin_rows, booking_rows, outcome_type=outcome_type, customer_id=customer_id, occurred_from=occurred_from, occurred_to=occurred_to, **scope)[:int(limit)]


def _all_outcomes(admin_rows: Iterable[Row], booking_rows: Iterable[Row], *, outcome_type: str = "", customer_id: str = "", occurred_from: int | None = None, occurred_to: int | None = None, **scope) -> list[dict[str, Any]]:
    """Unbounded canonical facts; display pagination is never a revenue calculation ceiling."""
    rows: list[dict[str, Any]] = []
    payments, refunds = {}, set()
    for ts, p in scoped_rows(admin_rows, **scope):
        step = p.get("step")
        if step == "payment_recorded":
            if p["payment_id"] in payments:
                continue
            row = dict(type="payment", id=p["payment_id"], customer_id=str(p.get("customer_id") or ""),
                       amount_minor=int(p["amount_minor"]), currency=p["currency"], at_ms=int(ts),
                       offering_id=p.get("offering_id"), direction_id=p.get("direction_id"), payment_evidence="owner_recorded")
            payments[row["id"]] = row
            rows.append(row)
        elif step == "payment_refunded" and p["payment_id"] in payments and p["refund_id"] not in refunds:
            refunds.add(p["refund_id"])
            rows.append({**payments[p["payment_id"]], "type": "refund", "id": p["refund_id"],
                         "amount_minor": -int(p["amount_minor"]), "at_ms": int(ts), "payment_id": p["payment_id"]})
    for ts, p in scoped_rows(booking_rows, **scope):
        if p.get("step") == "booked":
            rows.append({"type": "booking", "id": str(p.get("slot_id")), "customer_id": str(p.get("customer_id") or ""),
                         "amount_minor": 0, "currency": "", "at_ms": int(ts)})
    keep = [r for r in rows if (not outcome_type or r["type"] == outcome_type)
            and (not customer_id or r["customer_id"] == customer_id)
            and (occurred_from is None or r["at_ms"] >= occurred_from)
            and (occurred_to is None or r["at_ms"] < occurred_to)]
    return sorted(keep, key=lambda r: (-r["at_ms"], r["id"]))


def _attributed_money(money, touches):
    """Owner-recorded payment source, not a PSP-verified conversion. Refund follows original payment."""
    payments = {o["id"]: o for o in money if o["type"] == "payment"}
    out = {}
    for hit in money:
        original = payments.get(hit.get("payment_id", hit["id"]))
        if original is None or hit["type"] not in ("payment", "refund"):
            continue
        candidates = [t for t in touches if t.get("business_id") and t["customer_id"] == original["customer_id"]
                      and 0 <= original["at_ms"] - t["at_ms"] <= 30 * 86_400_000]
        earliest = min((t["at_ms"] for t in candidates), default=None)
        first = [t for t in candidates if t["at_ms"] == earliest]
        touch = first[0] if first and len({t["campaign_id"] for t in first}) == 1 else None
        direct = bool(touch and matching_product(touch, original))
        status = ("attributed" if direct else "ambiguous" if first and not touch else "cross_sell"
                  if touch and touch["offering_id"] and original["offering_id"] and touch["offering_id"] != original["offering_id"]
                  else "unattributed")
        out[hit["id"]] = {**hit, "outcome_id": hit["id"], "model": "first_touch", "reason": status, "attribution_status": status,
            "campaign_id": touch["campaign_id"] if direct else None, "channel": touch["channel"] if direct else "unattributed",
            "source_campaign_id": touch["campaign_id"] if touch else None, "advertised_offering_id": touch["offering_id"] if touch else None,
            "advertised_scope": touch["commercial_scope"] if touch else None, "source_channel": touch["channel"] if touch else None,
            "touch_at_ms": touch["at_ms"] if touch else None}
    return out


def attribution_by_outcome(admin_rows: list[Row], booking_rows: list[Row], **scope) -> dict[str, dict[str, Any]]:
    return _attributed_money(_all_outcomes(admin_rows, booking_rows, **scope), _touches(booking_rows, **scope))


def attribute_outcome(admin_rows: list[Row], booking_rows: list[Row], outcome_id: str, **scope) -> dict[str, Any] | None:
    return attribution_by_outcome(admin_rows, booking_rows, **scope).get(outcome_id)


def first_party_sales_report(admin_rows, booking_rows, **scope):
    """First-party cohort only; owner-recorded money is not PSP proof or profit."""
    touches = _touches(booking_rows, **scope)
    money = _attributed_money(_all_outcomes(admin_rows, booking_rows, **scope), touches)
    groups, cohort = {}, {}
    for hit in money.values():
        key = (hit["direction_id"], hit["offering_id"], hit["currency"], hit["attribution_status"],
               hit["source_campaign_id"], hit["advertised_offering_id"], hit["source_channel"])
        row = groups.setdefault(key, dict(zip(("direction_id", "offering_id", "currency", "status",
            "source_campaign_id", "advertised_offering_id", "source_channel"), key, strict=False), captured_minor=0, refunded_minor=0))
        row["captured_minor" if hit["type"] == "payment" else "refunded_minor"] += abs(hit["amount_minor"])
    for t in touches:
        row = cohort.setdefault(t["campaign_id"], {"opened": set(), "booked": set(), "paid": set()})
        row["opened"].add(t["customer_id"])
        if t["kind"] == "booked":
            row["booked"].add(t["customer_id"])
    for hit in money.values():
        campaign = hit["campaign_id"]
        if campaign in cohort and hit["type"] == "payment":
            cohort[campaign]["paid"].add(hit["customer_id"])
    return {"owner_recorded_only": True, "scope": "all_observed_history",
            "money": [{**row, "net_recorded_minor": row["captured_minor"] - row["refunded_minor"]} for row in groups.values()],
            "funnels": [{"promotion_id": pid, **{k: len(v) for k, v in row.items()},
                         "opened_not_booked": len(row["opened"] - row["booked"]),
                         "booked_without_recorded_payment": len(row["booked"] - row["paid"])} for pid, row in cohort.items()],
            "external_conversion_sent": False, "profit_minor": None, "roas": None}


def recorded_money_by_currency(admin_rows: list[Row], *, occurred_from: int, occurred_to: int, **scope) -> dict[str, int]:
    """Net owner-recorded movements by currency in a half-open reporting window.

    Refunds resolve against the entire earlier history before period filtering.
    No attribution, PSP verification, or financial action is implied.
    """
    totals: dict[str, int] = {}
    for row in _all_outcomes(admin_rows, [], occurred_from=occurred_from, occurred_to=occurred_to, **scope):
        currency = row["currency"]
        totals[currency] = totals.get(currency, 0) + row["amount_minor"]
    return dict(sorted(totals.items()))


def unit_economics(admin_rows: list[Row], booking_rows: list[Row], *, occurred_from: int, occurred_to: int,
                   verified_spend: tuple[int, str] | None = None, **scope) -> dict[str, Any]:
    """Manual owner-recorded economics; never label it verified provider ROAS/CAC."""
    money = [o for o in _all_outcomes(admin_rows, booking_rows, occurred_from=occurred_from, occurred_to=occurred_to, **scope) if o["type"] in ("payment", "refund")]
    currencies = {o["currency"] for o in money if o["currency"]}
    if len(currencies) > 1:
        raise ValueError("mixed_currency_outcomes")
    cur = next(iter(currencies), verified_spend[1] if verified_spend else "RUB")
    net = sum(o["amount_minor"] for o in money)
    by_channel: dict[str, int] = {}
    attribution = attribution_by_outcome(admin_rows, booking_rows, **scope)
    for o in money:
        a = attribution[o["id"]]
        by_channel[a["channel"]] = by_channel.get(a["channel"], 0) + o["amount_minor"]
    payers = {o["customer_id"] for o in money if o["type"] == "payment" and o["customer_id"]}
    out: dict[str, Any] = {"currency": cur, "net_minor": net, "paying_customers": len(payers),
                           "revenue_by_channel_minor": dict(sorted(by_channel.items())), "roas": None, "cac_minor": None,
                           "limitations": ["manual_payment_evidence_only"]}
    if verified_spend is None:
        out["limitations"].append("spend_not_verified")
    elif verified_spend[1] != cur:
        out["limitations"].append("spend_currency_mismatch")
    return out


def revenue_journey(admin_rows: list[Row], booking_rows: list[Row], *, occurred_from: int, occurred_to: int, **scope) -> dict[str, Any]:
    """Donor get_business_revenue_journey: touched -> booked -> paid funnel (read-only)."""
    touches = _touches(booking_rows, **scope)
    win = [t for t in touches if occurred_from <= t["at_ms"] < occurred_to]
    outs = _all_outcomes(admin_rows, booking_rows, occurred_from=occurred_from, occurred_to=occurred_to, **scope)
    attribution = _attributed_money(_all_outcomes(admin_rows, booking_rows, **scope), touches)
    touched = {t["customer_id"] for t in win}
    booked = {o["customer_id"] for o in outs if o["type"] == "booking" and o["customer_id"]}
    paid = {o["customer_id"] for o in outs if o["type"] == "payment" and o["customer_id"]}
    return {"touched": len(touched), "booked": len(booked), "paid": len(paid),
            "touched_then_paid": len({o["customer_id"] for o in outs if o["type"] == "payment"
                and attribution[o["id"]].get("campaign_id") and occurred_from <= attribution[o["id"]]["touch_at_ms"] < occurred_to}),
            "net_minor": sum(o["amount_minor"] for o in outs if o["type"] in ("payment", "refund"))}


def money_minor(v: int, cur: str) -> str:
    return f"{v / 100:.2f} {cur}".replace(".00 ", " ")
