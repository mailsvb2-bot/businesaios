"""Owner cockpit "add free time" picker (donor native_member_interactions booking-open flow).

Pure: offering -> month -> date -> start time -> duration -> confirm. The final button turns
into exactly the ``slot_opened`` fact ``/add_slot`` writes (one parser: bookings.parse_slot).
Callbacks stay within ``cpm:action:arg:arg`` (<=40 chars per part).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows import bookings as bk
from application.business_flows import catalog as cg

CANON_COCKPIT_BOOKING = True
MAX_MONTHS = 6  # donor MAX_CALENDAR_MONTHS
MONTH_PAGE = 4
TIME_PAGE = 8
START_TIMES = tuple(f"{h:02d}:{m:02d}" for h in range(8, 22) for m in (0, 30))  # donor BOOKING_START_TIMES
DURATIONS = {30: "30 минут", 60: "1 час", 90: "1,5 часа", 120: "2 часа", 180: "3 часа"}
MONTHS_RU = ("Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь").split()
PARENTS = {
    "bk-open": "cpm:bookings:0",
    "bk-months": "cpm:bk-open",
    "bk-dates": "cpm:bk-open",
    "bk-times": "cpm:bk-open",
    "bk-dur": "cpm:bk-open",
}
MUTATIONS = frozenset({"bk-new"})

Rows = list[list[tuple[str, str]]]


def offerings(s: Any) -> dict[str, tuple[str, str | None]]:
    items = ([(o.title, o.offering_id) for o in cg.booking_offerings(s.catalog)] if s.catalog and s.catalog.offerings
             else [(title, None) for title in sorted(getattr(s.admin, "prices", None) or {"Встреча": 0})])
    return {bk.stable_id("bo", (s.tenant_id, s.business_id, s.timezone_name, oid, title)): (title, oid) for title, oid in items}


def _offering(s: Any, raw: str) -> tuple[str, str | None]:
    selected = offerings(s).get(raw)
    if selected is None:
        raise ValueError("unknown offering")
    return selected


def _today(now_ms: int, tz: str) -> date:
    return datetime.fromtimestamp(now_ms / 1000, ZoneInfo(tz)).date()


def _months(now_ms: int, tz: str) -> list[tuple[int, int]]:
    d = _today(now_ms, tz)
    y, m, out = d.year, d.month, []
    for _ in range(MAX_MONTHS + 1):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _date(raw: str, now_ms: int, tz: str) -> date:
    """Donor parse_calendar_date: today .. +MAX_MONTHS, otherwise stale."""
    try:
        d = datetime.strptime(raw, "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("bad date") from exc
    last_y, last_m = _months(now_ms, tz)[-1]
    if d < _today(now_ms, tz) or (d.year, d.month) > (last_y, last_m):
        raise ValueError("date outside window")
    return d


def _stamp(raw: str, now_ms: int, tz: str) -> tuple[date, str]:
    if len(raw) != 12 or not raw.isdigit() or f"{raw[8:10]}:{raw[10:]}" not in START_TIMES:
        raise ValueError("bad time")
    return _date(raw[:8], now_ms, tz), f"{raw[8:10]}:{raw[10:]}"


def _nav(prev: str | None, nxt: str | None) -> Rows:
    row = ([("⬅️ Раньше", prev)] if prev else []) + ([("Позже ➡️", nxt)] if nxt else [])
    return [row] if row else []


def screen(action: str, args: tuple[str, ...], s: Any) -> tuple[str, Rows]:
    from application.business_flows.cockpit import _paged, page_number
    now_ms, tz = s.now_ms, s.timezone_name
    if action == "bk-open":
        items, page = list(offerings(s).items()), page_number(args)
        lines, nav, foot = _paged(items, page, action, lambda x: f'{x[1][0]} ({cg.FORMATS[s.catalog.offerings[x[1][1]].fmt]} · {x[1][1]})' if x[1][1] else f'{x[1][0]} (без каталога)', page_size=8)
        return "🕒 Добавить свободное время\n\n" + ("Выберите услугу.\n" + "\n".join(lines) + foot if items else "Нет активных предложений."), [[(f"🕒 {t[:13]} · {oid}" if oid and sum(title == t for _, (title, _) in items) > 1 else f"🕒 {t[:30]}", f"cpm:bk-months:{ref}")] for ref, (t, oid) in items[page*8:(page+1)*8]] + nav
    oi, raw = args[0] if args else "", args[1] if len(args) > 1 else ""
    title, _ = _offering(s, oi)
    if action == "bk-months":
        months, page = _months(now_ms, tz), page_number(args[1:])
        start = page * MONTH_PAGE
        if start >= len(months):
            raise ValueError("month page")
        rows = [
            [(f"{MONTHS_RU[m - 1]} {y}", f"cpm:bk-dates:{oi}:{y}{m:02d}")]
            for y, m in months[start : start + MONTH_PAGE]
        ]
        rows += _nav(
            f"cpm:bk-months:{oi}:{page - 1}" if page else None,
            f"cpm:bk-months:{oi}:{page + 1}" if start + MONTH_PAGE < len(months) else None,
        )
        return f"📅 {title}\n\nВыберите месяц.", rows
    if action == "bk-dates":
        if len(raw) != 6 or not raw.isdigit() or (int(raw[:4]), int(raw[4:])) not in _months(now_ms, tz):
            raise ValueError("bad month")
        y, m = int(raw[:4]), int(raw[4:])
        d, days = date(y, m, 1), []
        while d.month == m:
            if d >= _today(now_ms, tz):
                days.append(d)
            d += timedelta(days=1)
        rows: Rows = [
            [(x.strftime("%d.%m"), f"cpm:bk-times:{oi}:{x:%Y%m%d}") for x in days[i : i + 4]]
            for i in range(0, len(days), 4)
        ]
        return f"📅 {title} · {MONTHS_RU[m - 1]} {y}\n\nВыберите дату.", rows
    if action == "bk-times":
        d = _date(raw[:8], now_ms, tz)
        page = int(raw[9:]) if raw[8:9] == "p" and raw[9:].isdigit() else 0
        start = page * TIME_PAGE
        if start >= len(START_TIMES):
            raise ValueError("time page")
        rows = [
            [(t, f"cpm:bk-dur:{oi}:{d:%Y%m%d}{t.replace(':', '')}") for t in START_TIMES[start + i : start + i + 4]]
            for i in range(0, TIME_PAGE, 4)
        ]
        rows += _nav(
            f"cpm:bk-times:{oi}:{d:%Y%m%d}p{page - 1}" if page else None,
            f"cpm:bk-times:{oi}:{d:%Y%m%d}p{page + 1}" if start + TIME_PAGE < len(START_TIMES) else None,
        )
        return f"🕒 {title} · {d:%d.%m.%Y}\n\nВыберите время начала ({bk.zone_label(tz)}).", [r for r in rows if r]
    if action == "bk-dur":
        d, t = _stamp(raw, now_ms, tz)
        return f"⏱ {d:%d.%m.%Y} {t} · {title}\n\nВыберите длительность.", [
            [(label, f"cpm:bk-new:{oi}-{raw}:{minutes}")] for minutes, label in DURATIONS.items()
        ]
    raise ValueError(action)


def mutation(args: tuple[str, ...], s: Any) -> dict[str, Any]:
    if len(args) != 2 or "-" not in args[0] or not args[1].isdigit() or int(args[1]) not in DURATIONS:
        raise ValueError("booking selection")
    raw_oi, raw = args[0].split("-", 1)
    title, oid = _offering(s, raw_oi)
    d, t = _stamp(raw, s.now_ms, s.timezone_name)
    change = bk.parse_slot(f"{d:%Y-%m-%d} {t} {args[1]} {title}", now_ms=s.now_ms, tz=s.timezone_name)
    return bk.bind_catalog_slot(change, title, oid, [p for _, p in s.booking_rows]) if oid else change


def result_text(change: dict[str, Any], tz: str = "Europe/Moscow") -> str:
    return f"✅ Свободное время добавлено: {bk.fmt(bk.replay([change])[change['slot_id']], tz)}"


__all__ = ["CANON_COCKPIT_BOOKING", "MUTATIONS", "PARENTS", "mutation", "offerings", "result_text", "screen"]
