"""Owner cockpit over business-flow projections (port of ClientPlatform native_member_interactions core).

Pure: parse a ``cpm:<screen>[:<page>]`` button, render ``(text, rows)`` from projection
snapshots, normalise navigation (parent Back + Home). Delivery is the executor's job.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from application.business_flows import cockpit_booking as _cb
from application.business_flows import cockpit_events as _ce
from application.business_flows import cockpit_money as _cm
from application.business_flows import cockpit_sales as _cs
from application.business_flows import customer_timeline as ct

PREFIX = "cpm:"
PAGE_SIZE = 6
_ACTION = re.compile(r"[a-z][a-z0-9-]{0,40}")
HOME = ("🏠 Главное меню", "cpm:menu")
_ADD_TIME = ("🕒 Добавить свободное время", "cpm:bk-open")

# screen -> parent screen (donor _NATIVE_PARENT_COMMANDS, limited to screens this port renders)
PARENTS = {
    **dict.fromkeys(("work", "growth", "manage"), "cpm:menu"),
    **dict.fromkeys(("content", "reports", "today", "bookings", "money", "calendar", "customers", "events"), "cpm:work"),
    **dict.fromkeys(("distribution", "advertising", "growth-now", "partners", "ladder", "growth-an"), "cpm:growth"),
    **dict.fromkeys(("catalog", "access", "control", "messengers", "connections", "services", "automation", "settings", "team"), "cpm:manage"),
    "switch": "cpm:messengers", "customer": "cpm:customers:0", "cust-time": "cpm:customers:0", "member": "cpm:team:0",
    **_cs.PARENTS, **_cb.PARENTS, **_cm.PARENTS, **_ce.PARENTS,
}


@dataclass(frozen=True)
class Parsed:
    action: str
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    business: str = "Ваш бизнес"
    slots: list[Any] = field(default_factory=list)  # upcoming bookings.Slot
    partners: list[Any] = field(default_factory=list)  # partners.Partner (ranked or insertion order)
    steps: list[Any] = field(default_factory=list)  # ladder.Step
    bots: list[Any] = field(default_factory=list)  # bot_provisioning.Provisioning
    fmt_slot: Any = str
    admin: Any = None  # admin.State
    series: Any = None  # event_series.State
    all_slots: list[Any] = field(default_factory=list)  # every bookings.Slot, past included
    now_ms: int = 0
    money_text: Any = None  # admin.render_summary
    sales: Any = None  # sales.State
    sales_rows: list[Any] = field(default_factory=list)  # [(timestamp_ms, sales_pipeline payload)]
    booking_rows: list[Any] = field(default_factory=list)  # accepted lifecycle is replayed by bookings
    catalog: Any = None  # catalog.Catalog (offerings)
    timezone_name: str = "Europe/Moscow"  # P5-3: business_timezone() of this business (set by the handler)
    external_product_facts: list[dict[str, Any]] = field(default_factory=list)
    business_id: str = ""
    viewer_id: int = 0  # Telegram user id of the staff member viewing the cockpit
    native_ready: bool = False  # VK/MAX webhooks need a public HTTPS address
    page_url: str = ""  # public page of this business with a lead form
    connections: list[Any] = field(default_factory=list)  # messenger_switching connection rows
    team: dict = field(
        default_factory=dict
    )  # {"roles": {uid: [..]}, "perms": {uid: [..]}} (core.admin.roles_read_model)


def recognizes(data: object) -> bool:
    return isinstance(data, str) and data.startswith(PREFIX)


def parse(data: object) -> Parsed:
    """``cpm:action[:arg...]``; anything malformed becomes the stale screen (never raises)."""
    if not recognizes(data):
        return Parsed("stale")
    parts = str(data)[len(PREFIX) :].split(":")
    if not _ACTION.fullmatch(parts[0]) or len(parts) > 3 or any(len(p) > 40 for p in parts):
        return Parsed("stale")
    return Parsed(parts[0], tuple(parts[1:]))


def page_number(args: tuple[str, ...], *, default: int = 0) -> int:
    if not args:
        return default
    if not args[0].isdigit() or int(args[0]) > 10000:
        raise ValueError("invalid page")
    return int(args[0])


def _rows(*buttons: tuple[str, str]) -> list[list[tuple[str, str]]]:
    return [[(label[:40], cmd)] for label, cmd in buttons]


def _paged(items: list[Any], page: int, screen: str, label) -> tuple[list[str], list[list[tuple[str, str]]], str]:
    count = max(1, -(-len(items) // PAGE_SIZE))
    if page >= count:
        raise ValueError("page outside result set")
    lines = [f"• {label(x)}" for x in items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]]
    nav = []
    if page > 0:
        nav.append(("◀️ Назад", f"cpm:{screen}:{page - 1}"))
    if page + 1 < count:
        nav.append(("Вперёд ➡️", f"cpm:{screen}:{page + 1}"))
    return lines, ([nav] if nav else []), f"\n\nСтраница {page + 1}/{count}"


def render(parsed: Parsed, snap: Snapshot, *, is_owner: bool) -> tuple[str, list[list[tuple[str, str]]]]:
    if not is_owner:
        return "Для Вашей роли этот раздел недоступен.", []
    try:
        text, rows = _screen(parsed, snap)
    except ValueError:
        text, rows = "Эта кнопка уже неактуальна. Откройте нужный раздел заново.", []
    return text, with_navigation(rows, parsed)


def with_navigation(rows: list[list[tuple[str, str]]], parsed: Parsed) -> list[list[tuple[str, str]]]:
    """Every non-home screen gets a parent-level Back and, when different, Home."""
    if parsed.action == "menu":
        return rows
    parent = PARENTS.get(parsed.action, "cpm:menu")
    nav = [("⬅️ Назад", parent)] + ([HOME] if parent != HOME[1] else [])
    return [r for r in rows if r] + [nav]


MAX_METRICS = 10


def business_window(timezone_name: str, now_ms: int) -> tuple[str, int, int]:
    """Business-local calendar day as UTC ms bounds (donor cockpit_home._business_window)."""
    from datetime import UTC, datetime, time, timedelta
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("business timezone is invalid") from exc
    day = datetime.fromtimestamp(now_ms / 1000, tz=UTC).astimezone(zone).date()
    start, end = (datetime.combine(d, time.min, tzinfo=zone) for d in (day, day + timedelta(days=1)))
    return zone.key, int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def metric(metrics: list[tuple[str, str, int]], key: str, title: str, value: int) -> None:
    """Append a non-negative metric unless the cap is reached (donor cockpit_home._metric)."""
    if len(metrics) < MAX_METRICS:
        metrics.append((key, title, max(0, int(value))))


def today_metrics(s: Snapshot) -> list[tuple[str, str, int]]:
    _, lo, hi = business_window(s.timezone_name, s.now_ms)
    today = [x for x in (s.all_slots or s.slots) if lo <= getattr(x, "starts_at_ms", -1) < hi]
    out: list[tuple[str, str, int]] = []
    metric(out, "open_slots_today", "Свободных окон сегодня", sum(x.status == "open" for x in today))
    metric(out, "booked_slots_today", "Предстоящих записей сегодня",
           sum(x.status == "booked" and x.starts_at_ms >= s.now_ms for x in today))
    return out


@cache
def _menus() -> dict:
    return json.loads((Path(__file__).resolve().parents[2] / "config" / "cockpit_menus.json").read_text(encoding="utf-8"))


def _screen(parsed: Parsed, s: Snapshot) -> tuple[str, list[list[tuple[str, str]]]]:
    a = parsed.action
    if a in _menus():
        title, buttons = _menus()[a]
        return title, _rows(*buttons)
    if a == "menu":
        return f"🏠 {s.business}\n\nВыберите раздел.", _rows(
            ("📋 Работа", "cpm:work"), ("📈 Рост", "cpm:growth"), ("⚙️ Управление", "cpm:manage")
        )
    if a == "today":
        booked = [x for x in s.slots if x.status == "booked"]
        nearest = f"\nБлижайшая встреча: {s.fmt_slot(booked[0])}" if booked else ""
        metrics = "".join(f"{t}: {v}\n" for _, t, v in today_metrics(s))
        return (
            "📊 Что сегодня происходит\n\n" + metrics +
            f"Слоты впереди: {len(s.slots)} (занято {len(booked)}){nearest}\n"
            f"Партнёров: {len(s.partners)}\nСтупеней лестницы: {len(s.steps)}"
        ), _rows(("📅 Запись", "cpm:bookings:0"))
    if a == "bookings":
        if not s.slots:
            return "📅 Запись\n\nОткрытого времени нет. Добавьте слот: /add_slot", _rows(_ADD_TIME)
        lines, nav, foot = _paged(s.slots, page_number(parsed.args), "bookings", s.fmt_slot)
        return "📅 Запись\n\n" + "\n".join(lines) + foot, [*_rows(_ADD_TIME), *nav]
    if a == "partners":
        if not s.partners:
            return "🤝 Партнёры\n\nБаза пуста. Добавьте: /partner_add", []
        lines, nav, foot = _paged(s.partners, page_number(parsed.args), "partners", lambda p: p.name)
        return "🤝 Партнёры\n\n" + "\n".join(lines) + foot, nav
    if a == "ladder":
        body = "\n".join(f"{i}. {x.title}" for i, x in enumerate(s.steps, 1)) or "Ступеней нет. Добавьте: /ladder_add"
        return "🪜 Лестница предложений\n\n" + body, []
    if a in _cs.PARENTS:
        text, rows = _cs.screen(a, parsed.args, s.sales, now_ms=s.now_ms)
        if a in ("sales", "sales-lead") and s.sales:
            from application.business_flows.sales import ordered
            from application.business_flows.sales_ai import triage_status
            from shared.env_access import env_str
            provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
            leads = [s.sales.leads[parsed.args[0]]] if a == "sales-lead" else ordered(s.sales)
            facts = [fact for _, fact in s.sales_rows]
            waiting = []
            for lead in leads:
                if status := triage_status(lead, facts, s.external_product_facts, s.business_id or "", provider):
                    waiting.append((lead, status))
                    if len(waiting) == PAGE_SIZE:
                        break
            if waiting:
                text += "\n\n🤖 Входящие сообщения для ИИ:\n" + "\n".join(f"• {lead.name}: {status}" for lead, status in waiting)
                if a == "sales":
                    shown = {callback for row in rows for _, callback in row}
                    rows += [[(lead.name[:32], f"cpm:sales-lead:{lead.lead_id}")] for lead, _ in waiting
                             if f"cpm:sales-lead:{lead.lead_id}" not in shown]
        return text, rows
    if a in _cb.PARENTS:
        return _cb.screen(a, parsed.args, s.admin, now_ms=s.now_ms, tz=s.timezone_name)
    if a == "growth-now":
        from application.business_flows import growth_cockpit as gc

        return gc.screen(s)
    if a in _ce.PARENTS:
        return _ce.screen(a, parsed.args, s)
    if a in _cm.PARENTS:
        return _cm.screen(a, parsed.args, s)
    extra = _extra_screen(a, parsed, s)
    if extra is not None:
        return extra
    if a in ("messengers", "connections"):
        return messengers_screen(s)
    if a == "growth-an":
        from application.business_flows import cockpit_growth_analytics as ga

        days = int(parsed.args[0]) if parsed.args and parsed.args[0] in ("7", "30") else 7
        other = "30" if days == 7 else "7"
        return ga.screen(s, period_days=days), _rows((f"📊 За {other} дн.", f"cpm:growth-an:{other}"))
    if a == "switch":
        return switch_screen(parsed, s)
    raise ValueError(a)


_PLATFORM_LABEL = {"telegram": "Telegram", "vk": "VK", "max": "MAX"}


def messengers_screen(s: Snapshot) -> tuple[str, list[list[tuple[str, str]]]]:
    """Connected bots/channels + staff switch buttons (donor messenger_switching, unambiguous targets only)."""
    from application.business_flows import messenger_switching as ms

    body = "\n".join(f"• @{b.username} — {b.status}" for b in s.bots) or "Бот не подключён. Подключить: /connect_bot"
    body += "".join(f"\n• {_PLATFORM_LABEL.get(c['platform'], c['platform'])} — {c['status']}" for c in s.connections)
    states = {"telegram": [b.status for b in s.bots], **{p: [c["status"] for c in s.connections if c["platform"] == p] for p in ("vk", "max")}}
    body += "\n\nСостояние каналов\n" + "\n".join(
        f"• {_PLATFORM_LABEL[p]}: " + ms.AVAILABILITY[ms.availability(x, enabled=p == "telegram" or s.native_ready, ready=p == "telegram" or s.native_ready)]
        for p, x in states.items())
    body += f"\n\nСтраница бизнеса с формой заявки: {s.page_url}" if s.page_url else ""
    platforms = ms.available_switches(bots=s.bots, connections=s.connections) if s.viewer_id > 0 else ()
    rows = [[(f"↪️ Перейти в {_PLATFORM_LABEL[p]}", ms.switch_command(s.viewer_id, p))] for p in platforms]
    return "💬 Мессенджеры\n\n" + body, rows


def switch_screen(parsed: Parsed, s: Snapshot) -> tuple[str, list[list[tuple[str, str]]]]:
    from application.business_flows import messenger_switching as ms

    try:
        dest = ms.switch_destination(":".join(("cpm:switch", *parsed.args)), bots=s.bots, connections=s.connections)
    except ms.MessengerSwitchRejected:
        return "Этот мессенджер сейчас недоступен или подключён неоднозначно.", []
    if dest is None or dest.user_id != s.viewer_id:
        raise ValueError("switch")
    url = ms.public_destination(dest.platform, f"staff{dest.user_id}", bots=s.bots, connections=s.connections)
    return f"↪️ {_PLATFORM_LABEL[dest.platform]}: {url.url if url else dest.public_target}", []


_CONTACT_LABEL = {
    "telegram": "Telegram",
    "vk": "ВКонтакте",
    "max": "MAX",
    "email": "Email",
    "phone": "Телефон",
    "web": "Сайт",
}


def safe_contact(platform: str, *, username: str = "", subject: str = "", display_name: str = "") -> str | None:
    """Donor _safe_contact: a masked contact line; internal profiles and raw phone/email never shown."""
    label = _CONTACT_LABEL.get(str(platform or "").casefold())
    if label is None:
        return None
    if username:
        return f"{label}: " + ("@" + username.lstrip("@") if platform in ("telegram", "vk") else username)
    if platform == "phone" and subject:
        return f"{label}: •••• {subject[-4:]}"
    if platform == "email":
        _, at, dom = subject.partition("@")
        return f"{label}: •••@{dom}" if at and dom else "Email подключён"
    return f"{label}: {display_name}" if display_name else f"{label} подключён"


def customers(slots: list[Any], archived: set[str] = frozenset(), query: str = "", sales: Any = None, historical: Any = ()) -> list[tuple[str, int]]:
    """Distinct participants with booking counts, most active first (no contact data shown).

    Donor list/search_customers: archived customers are hidden; ``query`` matches the id fragment.
    Customers who only wrote in (sales leads bound to a customer) are listed too.
    """
    counts: dict[str, int] = {}
    q = str(query or "").strip()
    for x in slots:
        if x.customer_id and x.customer_id not in archived and q in x.customer_id:
            counts[x.customer_id] = counts.get(x.customer_id, 0) + 1
    for cid in historical:
        if cid and cid not in archived and q in cid:
            counts.setdefault(cid, 0)
    for lead in (getattr(sales, "leads", None) or {}).values():
        cid = getattr(lead, "customer_id", "")
        if cid and cid not in archived and q in cid:
            counts.setdefault(cid, 0)
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


_ROLE_RU = {"admin": "администратор", "marketing": "маркетинг"}


def team_screen(a: str, args: tuple[str, ...], team: dict) -> tuple[str, list[list[tuple[str, str]]]]:
    """Read-only team view over admin_role_set/admin_perm_set (donor _team/_members/_member/_permissions)."""
    roles, perms = dict(team.get("roles") or {}), dict(team.get("perms") or {})
    members = sorted(set(roles) | set(perms))
    if a == "member":
        if not args or args[0] not in members:
            raise ValueError("unknown member")
        uid = args[0]
        r = ", ".join(_ROLE_RU.get(x, x) for x in roles.get(uid, [])) or "нет"
        pm = ", ".join(perms.get(uid, [])) or "нет"
        return (
            f"👤 Участник {uid}\n\nРоли: {r}\nПрава: {pm}\n\nИзменить: /role_add {uid} admin|marketing · /role_del {uid} роль · /perm_add · /perm_del",
            [],
        )
    if not members:
        return "👥 Команда\n\nКроме Вас, в команде никого нет. Добавить: /role_add <id> admin|marketing", []
    lines, nav, foot = _paged(
        members,
        page_number(args),
        "team",
        lambda u: f"{u} — " + (", ".join(_ROLE_RU.get(x, x) for x in roles.get(u, [])) or "без ролей"),
    )
    page = page_number(args)
    buttons = [[(f"👤 {u}"[:40], f"cpm:member:{u}")] for u in members[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]]
    return "👥 Команда\n\n" + "\n".join(lines) + foot, [*buttons, *nav]


def calendar_management(cat: Any, tz: str = "Europe/Moscow") -> str:
    """Donor build_cockpit_calendar_management: business timezone + bookable offerings (sorted)."""
    if cat is None:
        return ""
    from application.business_flows import catalog as _cat

    offers = _cat.booking_offerings(cat)
    lines = [f"Часовой пояс: {tz}"]
    lines += [f"#{i} {o.title}" for i, o in enumerate(offers, 1)] or ["Услуг для записи нет: /offering_add"]
    return "\n".join(lines) + "\nОкно: /add_slot #N ...\n\n"


def _extra_screen(a: str, parsed: Parsed, s: Snapshot) -> tuple[str, list[list[tuple[str, str]]]] | None:
    adm, ser = s.admin, s.series
    if a in ("team", "member"):
        return team_screen(a, parsed.args, s.team)
    if a == "money":
        body = s.money_text(adm) if adm is not None and s.money_text else "Платежей нет."
        return body + "\n\nЗаписать: /pay Услуга | 1500 RUB | номер · Возврат: /refund", _rows(
            ("💳 Все платежи", "cpm:payments:0"), ("💳 Тарифы ClientPlatform", "sub:menu")
        )
    if a == "services":
        from application.business_flows.admin import money
        from application.business_flows.catalog import active_offerings

        prices = getattr(adm, "prices", {}) or {}
        titles = dict.fromkeys([*(o.title for o in (active_offerings(s.catalog) if s.catalog else ())), *sorted(prices)])
        body = "\n".join(f"• {x} — {money(*prices[x]) if x in prices else 'цена не задана'}" for x in titles) or (
            "Услуг нет. Добавить: /offering_add группа | Название | описание\nЦена: /price Услуга | 1500 RUB")
        return "🧾 Услуги и цены\n\n" + body, _rows(("🧾 Цены", "cpm:prices"))
    if a == "settings":
        settings = getattr(adm, "settings", {}) or {}
        body = "\n".join(f"• {k} = {v}" for k, v in sorted(settings.items())) or "Настроек нет."
        return "🔧 Настройки\n\n" + body + "\n\nИзменить: /setting ключ = значение", []
    if a == "automation":
        pending = [x for x in getattr(adm, "approvals", {}).values() if x.status == "pending"]
        auto = "включён" if getattr(adm, "autopilot", False) else "выключен"
        return (
            f"🤖 Автоматизация\n\nАвтопилот: {auto} (/autopilot on|off)\n"
            f"Ждут Вашего решения: {len(pending)} (/approvals)"
        ), []
    if a == "calendar":
        head = "🗓 Календарь\n\n" + calendar_management(s.catalog, s.timezone_name)
        if not s.slots:
            return head + "Впереди ничего нет. Новая встреча: /new_event Название", []
        days: dict[str, list[str]] = {}
        for x in s.slots:
            label = s.fmt_slot(x)
            days.setdefault(label.split(" ")[0], []).append(label + (" — занято" if x.status == "booked" else ""))
        body = "\n".join(f"{d}\n" + "\n".join(f"  • {v}" for v in vs) for d, vs in days.items())
        return head + body, []
    if a == "customers":
        arch = getattr(adm, "archived_customers", set()) or set()
        query = next((x for x in parsed.args if not x.isdigit() or len(x) > 4), "")
        histories = ct.lifecycle_entries(s.booking_rows)
        people = customers(s.all_slots, arch, query, s.sales, histories)
        if not people:
            return "👥 Клиенты\n\n" + ("Никого не найдено." if query else "Пока никто не записывался."), []
        page = page_number(tuple(x for x in parsed.args if x != query))
        lines, nav, foot = _paged(people, page, "customers", lambda kv: f"Клиент {kv[0][-6:]} — записей: {kv[1]}" + (" (есть история)" if kv[1] == 0 and histories.get(kv[0]) else ""))
        start = page * PAGE_SIZE
        open_rows = [
            [(f"Карточка {cid[-6:]}", f"cpm:customer:{ct.customer_ref(cid)}")] for cid, _ in people[start : start + PAGE_SIZE]
        ]
        return "👥 Клиенты\n\n" + "\n".join(lines) + foot, open_rows + nav
    if a == "customer":
        if not parsed.args:
            raise ValueError("customer id")
        histories = ct.lifecycle_entries(s.booking_rows)
        cid = ct.resolve_customer_ref(parsed.args[0], [key for key, _ in customers(s.all_slots, sales=s.sales, historical=histories)])
        mine = [x for x in s.all_slots if x.customer_id == cid]
        deals = _cs.customer_leads(s.sales, cid)
        historical = histories.get(cid, [])
        if not mine and not deals and not historical:
            raise ValueError("unknown customer")
        consent = getattr(ser, "consent", {}).get(cid)
        att = getattr(ser, "attendance", {}) or {}
        rows = [
            f"• {s.fmt_slot(x)} — {att.get((x.slot_id, cid), 'закрыта' if x.status == 'closed' else 'впереди' if x.starts_at_ms > s.now_ms else 'не отмечено')}"
            for x in mine
        ]
        flag = {True: "согласен", False: "отписался"}.get(consent, "не давал")
        from application.business_flows import growth_cockpit as gc

        act = gc.customer_action(s, cid)
        contact = safe_contact("telegram" if cid.isdigit() else "internal")
        head = f"👤 Клиент {cid[-6:]}\n\n" + (f"Контакт: {contact}\n" if contact else "")
        nxt = f"\n\n▶️ Сейчас: {act.title} — {act.reason}" if act else ""
        buttons = [("🕓 История", f"cpm:cust-time:{ct.customer_ref(cid)}")] + ([(f"▶️ {act.title}"[:60], act.cmd)] if act else [])
        buttons += [(f"💬 {x.name}"[:40], f"cpm:sales-lead:{x.lead_id}") for x in deals[:4]]
        sales_block = _cs.customer_sales_lines(deals, now_ms=s.now_ms)
        return (head + f"Согласие на предложения: {flag}\n" + "\n".join(rows or ["Нет действующих записей. История сохранена." if historical else "Записей нет."]) + sales_block + nxt,
                _rows(*buttons))
    if a == "cust-time":
        histories = ct.lifecycle_entries(s.booking_rows)
        cid = ct.resolve_customer_ref(parsed.args[0] if parsed.args else "",
            [key for key, _ in customers(s.all_slots, sales=s.sales, historical=histories)])
        from datetime import UTC, datetime

        from application.business_flows import customer_timeline_sources as cts
        from application.business_flows import external_products as xp

        external = xp.replay(s.external_product_facts, business_id=s.business_id)
        observations = [
            cts.external_observation_entry(row, now=datetime.fromtimestamp(s.now_ms / 1000, UTC))
            for row in xp.timeline_rows(external, customer_id=cid)
        ]

        entries = sorted(
            [
                *ct.build(cid, s.all_slots, ser, now_ms=s.now_ms),
                *histories.get(cid, []),
                *cts.customer_sales_entries(cid, s.sales_rows, s.sales),
                *(entry for entry in observations if entry is not None),
            ],
            key=lambda e: (e.at_ms, e.kind),
        )
        if not entries:
            raise ValueError("unknown customer")
        return f"🕓 История клиента {cid[-6:]}\n\n" + "\n".join(ct.format_lines(entries)), []
    if a == "events":
        days = ", ".join(map(str, getattr(ser, "warmup_days", ()))) or "выключен"
        opted = sum(1 for v in getattr(ser, "consent", {}).values() if v)
        att = getattr(ser, "attendance", {}) or {}
        unmarked = sum(
            1
            for x in s.all_slots
            if x.status == "booked" and x.starts_at_ms <= s.now_ms and (x.slot_id, x.customer_id) not in att
        )
        return (
            f"🎤 Встречи и серии\n\nПрогрев: за {days} дн.\nСогласны на предложения: {opted}\n"
            f"Прошедшие без отметки посещения: {unmarked} (/attendance)\n"
            "Новая встреча: /new_event Название · Тексты: /series"
        ), _rows(("📢 Публичные события", "cp:section:events"), ("🎤 Отметить посещение", "cpm:ev-conduct"), ("✉️ Тексты прогрева", "cpm:ev-texts"))
    return None


def markup(rows: list[list[tuple[str, str]]]) -> dict[str, Any] | None:
    if not rows:
        return None
    return {"inline_keyboard": [[{"text": t, "callback_data": c} for t, c in row] for row in rows]}


def mini_app_url(public_base_url: str) -> str:
    """HTTPS address of the cockpit inside Telegram, or "" while it is switched off."""
    from config.env_flags import env_bool

    base = urlsplit(str(public_base_url or "").strip().rstrip("/"))
    if not env_bool("BAI_TELEGRAM_MINI_APP_ENABLED", False) or base.scheme != "https" or not base.hostname or base.username or base.query or base.fragment:
        return ""
    return f"{base.geturl()}/clientplatform/cockpit"


def with_mini_app(keyboard: dict[str, Any] | None, public_base_url: str) -> dict[str, Any] | None:
    url = mini_app_url(public_base_url)
    if not url or not keyboard:
        return keyboard
    return {"inline_keyboard": [*keyboard["inline_keyboard"], [{"text": "📱 Открыть кабинет", "web_app": {"url": url}}]]}
