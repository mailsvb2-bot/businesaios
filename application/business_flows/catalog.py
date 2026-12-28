"""Business catalog: directions, offerings and formats (port of clientplatform native
direction/offering/format screens over ``business_admin@v1`` facts).

Archive never deletes: archived directions/offerings keep history and can be restored
(directions) — mirrors donor ``archive_activity_direction`` / ``archive_business_offering``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from application.business_flows.projection import stable_id
from contracts.product_contract import CommercialScope

FORMATS = {
    "individual": "индивидуально",
    "group": "группа",
    "event": "мероприятие",
    "online": "онлайн",
    "course": "курс",
}
DEFAULT_ON = frozenset({"individual", "group", "event"})


@dataclass
class Direction:
    direction_id: str
    title: str
    description: str
    goal: str = ""
    archived: bool = False


@dataclass
class Offering:
    offering_id: str
    fmt: str
    title: str
    description: str
    direction_id: str | None
    archived: bool = False
    archived_at_ms: int | None = None
    process_purged: bool = False


@dataclass
class Catalog:
    directions: dict[str, Direction] = field(default_factory=dict)
    offerings: dict[str, Offering] = field(default_factory=dict)
    formats: set[str] = field(default_factory=lambda: set(DEFAULT_ON))
    activity: str = ""
    timezone: str = "Europe/Moscow"
    details: dict[str, Any] = field(default_factory=dict)
    details_confirmed: bool = False


def replay(payloads: list[dict[str, Any]]) -> Catalog:
    c = Catalog()
    for p in payloads:
        s = p.get("step")
        if s == "direction_created" and p["direction_id"] not in c.directions:
            c.directions[p["direction_id"]] = Direction(p["direction_id"], p["title"], p["description"])
        elif s == "direction_edited" and p["direction_id"] in c.directions:
            d = c.directions[p["direction_id"]]
            d.title, d.description = p["title"], p["description"]
        elif s == "direction_goal_set" and p["direction_id"] in c.directions:
            c.directions[p["direction_id"]].goal = p["goal"]
        elif s in {"direction_archived", "direction_restored"} and p["direction_id"] in c.directions:
            c.directions[p["direction_id"]].archived = s == "direction_archived"
        elif s == "offering_created" and p["offering_id"] not in c.offerings:
            c.offerings[p["offering_id"]] = Offering(
                p["offering_id"], p["format"], p["title"], p["description"], p.get("direction_id")
            )
        elif s == "offering_archived" and p["offering_id"] in c.offerings:
            o = c.offerings[p["offering_id"]]
            o.archived, o.archived_at_ms = True, (int(p["at_ms"]) if p.get("at_ms") is not None else None)
        elif s == "offering_restored" and p["offering_id"] in c.offerings:
            o = c.offerings[p["offering_id"]]
            o.archived, o.archived_at_ms, o.process_purged = False, None, False  # purged process is rebuilt
        elif s == "offering_process_purged" and p["offering_id"] in c.offerings:
            c.offerings[p["offering_id"]].process_purged = True
        elif s == "offering_direction_set" and p["offering_id"] in c.offerings:
            c.offerings[p["offering_id"]].direction_id = p.get("direction_id")
        elif s == "offering_renamed" and p["offering_id"] in c.offerings:
            c.offerings[p["offering_id"]].title = p["title"]
        elif s == "profile_saved":
            c.activity, c.timezone = p["activity"], p["timezone"]
        elif s == "profile_details_saved":
            c.details, c.details_confirmed = dict(p["details"]), False
        elif s == "profile_details_confirmed" and c.details:
            c.details_confirmed = True
        elif s == "format_toggled":
            (c.formats.add if p["enabled"] else c.formats.discard)(p["format"])
    return c


def _split(arg: str, n_min: int, usage: str) -> list[str]:
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) < n_min or not all(parts[:n_min]):
        raise ValueError(f"формат: {usage}")
    return parts


def _title(t: str) -> str:
    if len(t) > 80:
        raise ValueError("название длиннее 80 символов")
    return t


def active_directions(c: Catalog, *, archived: bool = False) -> list[Direction]:
    return [d for d in c.directions.values() if d.archived == archived]


def _exact_ref(items, ref, predicate):
    ref = str(ref or "").strip()
    if ref.isdigit() and 0 < int(ref) <= len(items):
        return items[int(ref) - 1]
    matches = [item for item in items if predicate(item, ref)]
    return matches[0] if len(matches) == 1 else None


def direction_ref(c: Catalog, ref: str, *, archived: bool = False) -> Direction:
    found = _exact_ref(active_directions(c, archived=archived), ref, lambda d, key: d.direction_id == key or d.title.casefold() == key.casefold())
    if found is None:
        raise ValueError("направление не найдено, см. /directions" + (" archived" if archived else ""))
    return found


def create_direction(c: Catalog, arg: str) -> dict[str, Any] | None:
    parts = _split(arg, 1, "/direction_add Название | описание")
    title = _title(parts[0])
    did = stable_id("dir", title.casefold())
    if did in c.directions:
        return None
    return {"step": "direction_created", "direction_id": did, "title": title, "description": " | ".join(parts[1:])}


def edit_direction(c: Catalog, arg: str) -> dict[str, Any]:
    parts = _split(arg, 2, "/direction_edit N | Название | описание")
    d = direction_ref(c, parts[0])
    return {
        "step": "direction_edited",
        "direction_id": d.direction_id,
        "title": _title(parts[1]),
        "description": " | ".join(parts[2:]) or d.description,
    }


def set_goal(c: Catalog, arg: str) -> dict[str, Any]:
    parts = _split(arg, 2, "/direction_goal N | цель")
    return {"step": "direction_goal_set", "direction_id": direction_ref(c, parts[0]).direction_id, "goal": parts[1]}


def archive(c: Catalog, ref: str, *, restore: bool = False) -> dict[str, Any]:
    d = direction_ref(c, ref, archived=restore)
    return {"step": "direction_restored" if restore else "direction_archived", "direction_id": d.direction_id}


def create_offering(c: Catalog, arg: str) -> dict[str, Any] | None:
    parts = _split(arg, 2, "/offering_add формат | Название | описание [| N направления]")
    fmt = parts[0].casefold()
    fmt = next((k for k, v in FORMATS.items() if fmt in {k, v}), fmt)
    if fmt not in FORMATS:
        raise ValueError("формат: " + ", ".join(FORMATS))
    if fmt not in c.formats:
        raise ValueError(f"формат «{FORMATS[fmt]}» выключен: /format_on {fmt}")
    did = direction_ref(c, parts[3]).direction_id if len(parts) > 3 and parts[3] else None
    oid = stable_id("off", fmt, parts[1].casefold(), did or "")
    if oid in c.offerings and not c.offerings[oid].archived:
        return None
    return {
        "step": "offering_created",
        "offering_id": oid,
        "format": fmt,
        "title": _title(parts[1]),
        "description": parts[2] if len(parts) > 2 else "",
        "direction_id": did,
    }


def bind_offering(c: Catalog, arg: str) -> dict[str, Any] | None:
    """Donor bind/unbind_activity_direction_subject for offerings: ``N | M`` binds, ``N | -`` unbinds."""
    parts = _split(arg, 2, "/offering_direction N предложения | N направления (или -)")
    o = offering_ref(c, parts[0])
    did = None if parts[1].strip() == "-" else direction_ref(c, parts[1]).direction_id
    if o.direction_id == did:
        return None
    return {"step": "offering_direction_set", "offering_id": o.offering_id, "direction_id": did}


def active_offerings(c: Catalog) -> list[Offering]:
    return [o for o in c.offerings.values() if not o.archived]


def offering_ref(c: Catalog, ref: str, *, archived: bool = False, booking: bool = False) -> Offering:
    items = booking_offerings(c) if booking else archived_offerings(c) if archived else active_offerings(c)
    found = _exact_ref(items, ref, lambda o, key: o.offering_id == key)
    if found is None:
        raise ValueError("архивное предложение не найдено" if archived else "предложение не найдено, см. /offerings")
    return found


def resolve_commercial_scope(c: Catalog, scope: CommercialScope) -> tuple[CommercialScope, tuple[Offering, ...]]:
    """Resolve exact active catalog IDs; caller must load only its authorized business facts."""
    directions = {d.direction_id for d in active_directions(c)}
    if scope.direction_id and scope.direction_id not in directions:
        raise ValueError("commercial_scope_direction_unavailable")
    if scope.scope_type == "BUSINESS":
        return scope, ()  # explicit business-level work, not an implicit all-products grant
    available = {o.offering_id: o for o in active_offerings(c) if not o.direction_id or o.direction_id in directions}
    ids = (scope.offering_id,) if scope.offering_id else scope.offering_ids
    if scope.scope_type == "DIRECTION":
        ids = tuple(sorted(k for k, o in available.items() if o.direction_id == scope.direction_id))
    if not ids or len(ids) > 12 or any(k not in available for k in ids):
        raise ValueError("commercial_scope_offering_unavailable")
    selected = tuple(available[k] for k in ids)
    if scope.direction_id and any(o.direction_id != scope.direction_id for o in selected):
        raise ValueError("commercial_scope_direction_mismatch")
    if scope.scope_type == "OFFERING":
        scope = replace(scope, direction_id=selected[0].direction_id)
    return scope, selected


def offering_identity(c: Catalog, ref: str) -> dict[str, str | None]:
    """Only a canonical active ID or unique exact title can attribute a manual record."""
    matches = [o for o in active_offerings(c) if o.offering_id == ref or o.title.casefold() == ref.casefold()]
    if len(matches) != 1 or (matches[0].direction_id and not any(d.direction_id == matches[0].direction_id for d in active_directions(c))):
        return {}
    return {"offering_id": matches[0].offering_id, "direction_id": matches[0].direction_id}


def retire_offering(c: Catalog, ref: str, *, now_ms: int | None = None) -> dict[str, Any]:
    fact: dict[str, Any] = {"step": "offering_archived", "offering_id": offering_ref(c, ref).offering_id}
    if now_ms is not None:
        fact["at_ms"] = int(now_ms)  # starts the offering-process retention window
    return fact


def archived_offerings(c: Catalog) -> list[Offering]:
    return [o for o in c.offerings.values() if o.archived]


def rename_offering(c: Catalog, arg: str) -> dict[str, Any] | None:
    """``N | Новое название`` (donor ``rename_business_offering``); no-op rename emits nothing."""
    parts = _split(arg, 2, "/offering_rename N | Новое название")
    o, title = offering_ref(c, parts[0]), _title(parts[1])
    if title == o.title:
        return None
    return {"step": "offering_renamed", "offering_id": o.offering_id, "title": title, "detail": f"{o.title} -> {title}"}


def restore_offering(c: Catalog, ref: str) -> dict[str, Any]:
    """Restore N-th archived offering (donor ``restore_business_offering``); its format must be on."""
    o = offering_ref(c, ref, archived=True)
    if o.fmt not in c.formats:
        raise ValueError(f"формат «{FORMATS[o.fmt]}» выключен: /format_on {o.fmt}")
    return {"step": "offering_restored", "offering_id": o.offering_id}


def toggle_format(c: Catalog, key: str, *, enabled: bool) -> dict[str, Any] | None:
    key = str(key or "").strip().casefold()
    if key not in FORMATS:
        raise ValueError("формат: " + ", ".join(FORMATS))
    if (key in c.formats) == enabled:
        return None
    if not enabled and any(o.fmt == key for o in active_offerings(c)):
        raise ValueError("есть активные предложения в этом формате — сначала /offering_retire")
    return {"step": "format_toggled", "format": key, "enabled": enabled}


def directions_text(c: Catalog, *, archived: bool = False) -> str:
    rows = [
        f"{i}. {d.title}" + (f" — {d.description}" if d.description else "")
        for i, d in enumerate(active_directions(c, archived=archived), 1)
    ]
    head = "📦 Архив направлений" if archived else "🧭 Направления"
    tail = "/direction_restore N" if archived else "/direction N · /direction_add Название | описание"
    return f"{head}\n" + ("\n".join(rows) or "Пока пусто.") + f"\n\n{tail}"


def direction_text(c: Catalog, ref: str) -> str:
    d = direction_ref(c, ref)
    offs = [o for o in active_offerings(c) if o.direction_id == d.direction_id]
    lines = [
        f"🧭 {d.title}",
        d.description or "Без описания.",
        f"🎯 Цель: {d.goal or 'не задана (/direction_goal N | цель)'}",
    ]
    lines.append("Предложения:\n" + ("\n".join(f"• {o.title} ({FORMATS[o.fmt]})" for o in offs) or "• пока нет"))
    lines.append("/direction_edit · /direction_archive (данные сохраняются, можно восстановить)")
    return "\n".join(lines)


def offerings_text(c: Catalog) -> str:
    names = {d.direction_id: d.title for d in c.directions.values()}
    rows = [
        f"{i}. {o.title} — {FORMATS[o.fmt]}" + (f" · {names[o.direction_id]}" if o.direction_id in names else "")
        for i, o in enumerate(active_offerings(c), 1)
    ]
    return (
        "🧪 Предложения\n" + ("\n".join(rows) or "Пока пусто.") + "\n\n/offering_add формат | Название | описание [| N]"
    )


def formats_text(c: Catalog) -> str:
    return (
        "🧩 Форматы\n"
        + "\n".join(f"{'✅' if k in c.formats else '▫️'} {k} — {v}" for k, v in FORMATS.items())
        + ("\n\n/format_on key · /format_off key")
    )


def save_profile(c: Catalog, arg: str) -> dict[str, Any]:
    """``описание деятельности [| часовой пояс]`` (donor ``save_business_profile``)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    parts = _split(arg, 1, "/profile_set описание | Europe/Moscow")
    tz = parts[1] if len(parts) > 1 and parts[1] else c.timezone
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"неизвестный часовой пояс: {tz}") from None
    if len(parts[0]) > 500:
        raise ValueError("описание длиннее 500 символов")
    return {"step": "profile_saved", "activity": parts[0], "timezone": tz}


# donor domain.business_profile.extract_explicit_business_profile_details: explicit facts only, never guessed
_LISTS = (
    ("services", "Услуги", ("услуги", "услуга", "services")),
    ("products", "Продукты", ("продукты", "продукт", "products")),
    ("audiences", "Для кого", ("аудитория", "клиенты", "для кого", "audience")),
    ("geo", "География", ("география", "город", "регион", "geo")),
)
_TEXTS = (
    ("working_hours", "Часы работы", ("часы работы", "график", "working hours")),
    ("booking_rules", "Правила записи", ("правила записи", "запись", "booking rules")),
    ("tone_of_voice", "Стиль общения", ("тон", "стиль общения", "tone of voice")),
    ("sales_terms", "Условия продажи", ("условия продажи", "возврат", "условия возврата")),
)
_PRICE = re.compile(r"(?<!\w)\d[\d\s]{0,8}(?:[.,]\d{1,2})?\s*(?:₽|руб(?:\.|лей|ля)?|RUB|€|\$)", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-zА-Яа-я]{2,}(?![\w.-])")
_PHONE = re.compile(r"(?<!\d)(?:\+\d[\d ()-]{8,}\d)(?!\d)")
_HANDLE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,32}\b")


def _norm(items: list[str]) -> list[str]:
    out: list[str] = []
    for x in items:
        v = " ".join(str(x).split())[:120]
        if v and v.casefold() not in {o.casefold() for o in out}:
            out.append(v)
    return out[:12]


def _labeled(text: str, labels: tuple[str, ...]) -> list[str]:
    pat = "|".join(re.escape(x) for x in labels)
    m = re.search(rf"(?im)(?:^|[;.\n])\s*(?:{pat})\s*:\s*([^;\n]+)", text)
    return _norm([x for x in re.split(r",|\|", m.group(1)) if x.strip()]) if m else []


def extract_profile_details(description: str) -> dict[str, Any]:
    """Donor suggest_business_profile_details: deterministic, prefers missing over invented."""
    text = str(description or "").replace("\x00", " ").strip()[:2000]
    out: dict[str, Any] = {k: _labeled(text, labels) for k, _, labels in _LISTS}
    out["prices"] = _norm(_PRICE.findall(text))
    out["contacts"] = _norm([*_EMAIL.findall(text), *_PHONE.findall(text), *_HANDLE.findall(text)])
    for k, _, labels in _TEXTS:
        vals = _labeled(text, labels)
        out[k] = vals[0] if vals else ""
    return {k: v for k, v in out.items() if v}


def save_profile_details(c: Catalog, text: str) -> dict[str, Any] | None:
    """Donor save_business_profile_details (reset_confirmation): None when nothing explicit or unchanged."""
    details = extract_profile_details(text)
    if not details:
        raise ValueError("ничего не распознано: укажите «Услуги: …; Город: …; Цены: 1500 ₽; Контакты: …»")
    return None if details == c.details else {"step": "profile_details_saved", "details": details}


def confirm_profile_details(c: Catalog) -> dict[str, Any] | None:
    if not c.details:
        raise ValueError("сначала /profile_details текст")
    return None if c.details_confirmed else {"step": "profile_details_confirmed"}


def profile_review_lines(details: dict[str, Any]) -> list[str]:
    titles = {k: t for k, t, _ in (*_LISTS, *_TEXTS)} | {"prices": "Цены", "contacts": "Контакты"}
    order = ("services", "products", "prices", "audiences", "geo", "contacts", *(k for k, _, _ in _TEXTS))
    return [
        f"{titles[k]}: {', '.join(v) if isinstance(v, list) else v}" for k in order if (v := details.get(k))
    ]


def profile_review_text(c: Catalog) -> str:
    """Donor profile_review_text: confirm-or-edit boundary before details are used."""
    facts = "\n".join(f"• {x}" for x in profile_review_lines(c.details))
    return (
        "Я правильно понял?\n\n"
        + (c.activity or "Деятельность не описана.")
        + (f"\n\nЯ также выделил из Вашего текста:\n{facts}" if facts else "")
        + "\n\nЕсли что-то неверно — /profile_details заново. Иначе подтвердите: /profile_confirm"
    )


def profile_text(c: Catalog, tz: str) -> str:
    return (
        f"🏢 Профиль бизнеса\nДеятельность: {c.activity or 'не описана'}\nЧасовой пояс: {tz}\n"
        f"Направлений: {len(active_directions(c))} · предложений: {len(active_offerings(c))}\n"
        + "".join(f"{x}\n" for x in profile_review_lines(c.details))
        + ("✅ Детали подтверждены\n" if c.details_confirmed else "⏳ Детали не подтверждены\n" if c.details else "")
        + "\n/profile_set описание | часовой пояс · /profile_details текст"
    )


def booking_offerings(c: Catalog) -> list[Offering]:
    """Active offerings bookable via slots, sorted like donor ``_active_booking_offerings``."""
    return sorted(active_offerings(c), key=lambda o: (o.title.casefold(), o.offering_id))


def resolve_slot_title(c: Catalog, title: str) -> tuple[str, str | None]:
    """``#N`` -> (offering title, offering_id); stale N fails closed; free text passes through."""
    t = str(title or "").strip()
    if not t.startswith("#"):
        matches = [o for o in booking_offerings(c) if o.title.casefold() == t.casefold()]
        if len(matches) > 1:
            raise ValueError("несколько предложений с этим названием, укажите код предложения")
        return (matches[0].title, matches[0].offering_id) if matches else (t, None)
    o = offering_ref(c, t[1:], booking=True)
    return o.title, o.offering_id


# --- Offering process (port of donor BusinessOfferingProcess / OfferingProcessRepository) -------------
# The process is derived from offering facts (no duplicate title/customer/payment data): active while the
# offering is active, frozen when archived, purged by the retention batch after PROCESS_RETENTION_DAYS,
# rebuilt with defaults on restore.
PROCESS_RETENTION_DAYS = 7
_DAY_MS = 86_400_000
DEFAULT_MECHANICS = {"customer_intake": True, "delivery_or_booking": True, "promotion": True, "sales_followup": True}
DEFAULT_AI_PROFILE = {"ad_copy": True, "followup_copy": True, "image_generation": True}


def offering_process(c: Catalog, ref: str) -> dict[str, Any]:
    """Donor get_business_offering_process: ``N`` = active offering N, ``a N`` = archived offering N."""
    word, _, num = str(ref or "").strip().partition(" ")
    archived = word.casefold() == "a"
    num = num.strip() if archived else word
    items = archived_offerings(c) if archived else active_offerings(c)
    if not (num.isdigit() and 0 < int(num) <= len(items)):
        raise ValueError("формат: /offering_process N или /offering_process a N (архив)")
    o = items[int(num) - 1]
    state = "purged" if o.process_purged else ("frozen" if o.archived else "active")
    purge_after = o.archived_at_ms + PROCESS_RETENTION_DAYS * _DAY_MS if o.archived and o.archived_at_ms else None
    live = state != "purged"
    return {
        "offering_id": o.offering_id,
        "title": o.title,
        "state": state,
        "mechanics": dict(DEFAULT_MECHANICS) if live else {},
        "ai_profile": dict(DEFAULT_AI_PROFILE) if live else {},
        "purge_after_ms": purge_after if state == "frozen" else None,
    }


def process_purge_due(c: Catalog, *, now_ms: int, limit: int = 100) -> list[dict[str, Any]]:
    """Donor run_offering_process_retention_batch/purge_due: frozen + still archived + deadline passed."""
    if not 1 <= int(limit) <= 1000:
        raise ValueError("offering process purge limit must be between 1 and 1000")
    due = sorted(
        (o for o in archived_offerings(c) if not o.process_purged and o.archived_at_ms is not None),
        key=lambda o: (o.archived_at_ms, o.offering_id),
    )
    cut = int(now_ms) - PROCESS_RETENTION_DAYS * _DAY_MS
    return [
        {"step": "offering_process_purged", "offering_id": o.offering_id, "at_ms": int(now_ms)}
        for o in due
        if o.archived_at_ms <= cut
    ][: int(limit)]


def process_text(view: dict[str, Any]) -> str:
    label = {"active": "активен", "frozen": "заморожен", "purged": "очищен (восстановление пересоберёт)"}
    on = ", ".join(k for k, v in {**view["mechanics"], **view["ai_profile"]}.items() if v) or "—"
    tail = f"\nОчистка после: {view['purge_after_ms']} ms" if view["purge_after_ms"] else ""
    return f"⚙️ Процесс «{view['title']}»: {label[view['state']]}\nМеханики: {on}{tail}"


def program_editor(programs, arg, *, tenant_id, business_id, actor, decision_id):
    """Owner catalogue UI. Revisions and all mutations belong to ProgramPublicationRegistry."""
    from hashlib import sha256

    scope = dict(tenant_id=tenant_id, business_id=business_id)
    key = sha256(f"{decision_id}|{arg}".encode()).hexdigest()
    write = dict(**scope, actor_id=actor, idempotency_key=key)
    verb, _, tail = (arg or "list").partition(" ")
    nav = [[("📚 Программы", "prg:list"), ("Управление", "cpm:manage")]]
    if verb == "list":
        page = int(tail or 0)
        if not 0 <= page <= 999999:
            raise ValueError
        items = programs.list_drafts(**scope) + programs.list_for_business(**scope, limit=100)
        rows = [[(("✏️ " if x["status"] == "draft" else "📗 ") + x["title"][:45],
                  f"prg:open:{x['id']}:{x.get('revision', 1)}")] for x in items[page * 8:page * 8 + 8]]
        if page:
            rows.append([("Назад", f"prg:list:{page-1}")])
        if len(items) > page * 8 + 8:
            rows.append([("Далее", f"prg:list:{page+1}")])
        return f"📚 Программы · {business_id}\n✏️ Черновики и 📗 опубликованные\nСоздать — /programs new Название\nПлатная — /programs paid Название", rows + [nav[0][1:]]
    if verb in {"new", "paid"}:
        row = programs.create_draft(**write, title=tail, lessons=[], access_mode="paid" if verb == "paid" else "free")
    else:
        header, *fields = (x.strip() for x in tail.split("|", {"edit": 4, "attach": 4, "replace": 5}.get(verb, 3)))
        pid, version = header.split()
        row = programs.get(**scope, program_id=pid)
        change = dict(**write, program_id=pid, expected_revision=int(version))
        if verb in {"publish", "archive"} and not fields:
            row = programs.change_draft(**change, action=verb)
        elif verb in {"add", "edit", "remove", "rename", "delete", "view", "up", "down", "attach", "detach", "replace", "move"}:
            lessons, title = list(row["lessons"]), row["title"]
            if verb == "rename":
                title, = fields
            else:
                index = len(lessons) if verb == "add" else int(fields.pop(0) if fields else "0") - 1
                if verb != "add" and not 0 <= index < len(lessons):
                    raise ValueError
                if row.get("revision", 1) != int(version) or row["status"] == "archived":
                    raise ValueError
                if verb in {"view", "remove"} and not fields:
                    item, ref = lessons[index], f"{pid}:{version}"
                    back = [("К программе", f"prg:open:{ref}")]
                    if verb == "remove":
                        return f"Удалить урок «{item['title']}»?", [[("Удалить", f"prg:delete:{ref}:{index+1}"), ("Отмена", f"prg:view:{ref}:{index+1}")]]
                    text = f"{index+1}. {item['title']}\n{item['content_kind']}\n{item['content_ref']}"
                    for material in item.get("materials", []):
                        text += f"\n+ {material['position']}. {material['title'][:45]} ({material['content_kind']})"
                    moves = [("Назад", "view", index), ("Далее", "view", index+2)]
                    rows = [[(label, f"prg:{op}:{ref}:{n}") for label, op, n in moves if 1 <= n <= len(lessons)]]
                    if row["status"] == "draft":
                        text += f"\n/programs edit {header} | {index+1} | Название | text | Содержание"
                        if programs.materials_enabled():
                            text += f"\n/programs attach {header} | {index+1} | Название | link | https://…"
                            if item.get("materials"):
                                text += (f"\n/programs detach {header} | {index+1} | номер материала"
                                         f"\n/programs replace {header} | {index+1} | 1 | Название | video | https://…"
                                         f"\n/programs move {header} | {index+1} | откуда | куда")
                        rows.append([(label, f"prg:{op}:{ref}:{index+1}") for label, op, ok in
                                     (("↑", "up", index > 0), ("↓", "down", index+1 < len(lessons)), ("Удалить", "remove", True)) if ok])
                    return text, [r for r in rows if r] + [back]
                if verb == "delete" and not fields:
                    lessons.pop(index)
                elif verb in {"up", "down"} and not fields:
                    target = index + (1 if verb == "down" else -1)
                    if not 0 <= target < len(lessons):
                        raise ValueError
                    lessons[index], lessons[target] = lessons[target], lessons[index]
                elif verb in {"attach", "detach", "replace", "move"} and programs.materials_enabled():
                    lesson = dict(lessons[index])
                    materials = list(lesson.pop("materials", []))
                    if verb == "attach":
                        materials.append(dict(zip(("title", "content_kind", "content_ref"), fields, strict=True)))
                    else:
                        pos = int(fields.pop(0) if fields else "0") - 1
                        if not 0 <= pos < len(materials):
                            raise ValueError
                        if verb == "replace":
                            materials[pos] = dict(zip(("title", "content_kind", "content_ref"), fields, strict=True))
                        elif verb == "move" and len(fields) == 1 and 1 <= int(fields[0]) <= len(materials):
                            materials.insert(int(fields[0])-1, materials.pop(pos))
                        elif verb == "detach" and not fields:
                            materials.pop(pos)
                        else:
                            raise ValueError
                    if materials:
                        lesson["materials"] = [dict(m, position=i) for i, m in enumerate(materials, 1)]
                    lessons[index] = lesson
                elif verb in {"add", "edit"}:
                    item = dict(zip(("title", "content_kind", "content_ref"), fields, strict=True))
                    lessons[index:index+1] = [{**(lessons[index] if verb == "edit" else {}), **item}]
                else:
                    raise ValueError
                lessons = [dict(x, position=i) for i, x in enumerate(lessons, 1)]
            row = programs.change_draft(**change, action="save", lessons=lessons, title=title)
        elif verb != "open":
            raise ValueError
    lessons = row["lessons"]
    text = f"📚 {row['title']} · уроков {len(lessons)}\n" + "\n".join(f"{x['position']}. {x['title']}" for x in lessons)[:2700]
    if row.get("access_mode") == "paid":
        text += "\n🔒 Платная программа. Для зачисления требуется подтверждённый доступ."
    blocked = [str(x["position"]) for x in lessons if not programs.supports_lesson_message(x)]
    if blocked:
        text += "\n⚠️ Для отправки нужен текст или HTTPS-ссылка на каждый материал. Не поддерживается доставка уроков " + ", ".join(blocked)
    if lessons and row["status"] != "archived":
        nav.insert(0, [("Открыть уроки", f"prg:view:{row['id']}:{row.get('revision', 1)}:1")])
    if row["status"] != "draft":
        return text + ("\nВ архиве" if row["status"] == "archived" else "\nОпубликовано в каталоге. Рассылка не запускалась."), nav
    ref = f"{row['id']} {row['revision']}"
    text += (f"\nЧерновик · /programs add {ref} | Урок | text | Содержание"
             f"\n/programs rename {ref} | Название\nВиды материалов — text, link, video, image, document, task, mixed, audio.")
    if lessons:
        text += f"\n/programs edit {ref} | 1 | Урок | link | https://example.org\n/programs remove {ref} | 1"
    actions = ([("Опубликовать", "publish")] if lessons else []) + [("В архив", "archive")]
    return text, [[(label, f"prg:{op}:{row['id']}:{row['revision']}") for label, op in actions], *nav]

def customer_order_view(commerce, arg, *, tenant_id, business_id, customer_id, size):
    from datetime import UTC, datetime

    from application.commerce.phase18_commercial_access import customer_order_page
    home = [("🧾 Мои заказы", "bk:orders:0"), ("📚 Мои программы", "bk:programs:0"), ("🏠 Кабинет", "bk:home")]
    scope = dict(tenant_id=tenant_id, business_id=business_id)
    try:
        page = arg or "0"
        if not page.isascii() or not page.isdecimal() or len(page) > 6:
            raise ValueError("customer_order_page_invalid")
        page = int(page)
        purchases, checkout, paid_access = commerce()
        items, pages = customer_order_page(purchases, checkout, paid_access, **scope, customer_id=customer_id, page=page, size=size)
    except (ValueError, KeyError, RuntimeError):
        return "Не удалось проверить заказы. Откройте актуальный список или попробуйте позже.", [home]
    labels = {"not_created": "счёт ещё не подготовлен", "draft": "черновик", "issued": "ожидает оплаты", "partially_paid": "частичная оплата требует сверки",
              "paid": "оплата требует проверки", "void": "счёт аннулирован", "credited": "сумма скорректирована; возврат требует сверки", "uncollectible": "оплата недоступна"}
    lines = ["🧾 Мои заказы", "Проверено: " + datetime.now(UTC).strftime("%d.%m.%Y %H:%M UTC")]
    for row in items:
        status = "оплата подтверждена" if row["eligible"] and row["verified"] else labels.get(row["invoice_status"], "статус требует проверки")
        if row.get("checkout_supported") is False and row["invoice_status"] == "issued":
            status = "счёт подготовлен; оплата недоступна"
        if row["order_status"] == "cancelled":
            status = "заказ отменён; " + status
        amount = row["amount_minor"]
        price = f"{amount} Stars" if row["currency"] == "XTR" else f"{amount//100},{amount%100:02d} ₽"
        lines.append(f"• {row['title'][:45]} — {price}; {status}")
    lines.append(f"Страница {page+1}/{pages}" if items else "Заказов пока нет.")
    nav = [(label, f"bk:orders:{p}") for label, p in (("⬅️ Назад", page-1), ("Вперёд ➡️", page+1)) if 0 <= p < pages]
    return "\n".join(lines), ([nav] if nav else []) + [home]


def customer_program_view(programs, op, arg, *, tenant_id, business_id, channel, external_subject,
                          completion_enabled, decision_id, recorded_at_ms, page_size=4, title_limit=200, provider_account_id=None):
    """Render the scoped customer program view using the canonical registry."""
    from uuid import UUID

    from contracts.customer import CustomerIdentityConflict

    home = [("📚 Мои программы", "bk:programs:0"), ("🏠 Кабинет", "bk:home")]
    scope = dict(tenant_id=tenant_id, business_id=business_id, channel=channel, external_subject=external_subject,
                 **({"provider_account_id": provider_account_id} if provider_account_id is not None else {}))
    confirmed = False
    try:
        if op == "programs_list":
            raw_page = arg or "0"
            if not raw_page.isascii() or not raw_page.isdigit() or len(raw_page) > 6:
                raise ValueError("program_customer_page_invalid")
            enrollment_id = None
            page = int(raw_page)
        else:
            if op == "program_complete":
                identifier, position_raw, page_raw = arg.split(":")
                if not completion_enabled:
                    return "Самостоятельное подтверждение пока недоступно.", [home]
                if not position_raw.isascii() or not position_raw.isdigit() or not 1 <= int(position_raw) <= 100:
                    raise ValueError("program_lesson_position_invalid")
            else:
                identifier, page_raw = arg.split(":")
            enrollment_id = str(UUID(identifier))
            if not page_raw.isascii() or not page_raw.isdigit() or len(page_raw) > 6:
                raise ValueError("program_customer_page_invalid")
            page = int(page_raw)
            if op == "program_complete":
                current = programs.customer_program_progress(**scope, page=page, enrollment_id=enrollment_id, page_size=page_size)
                candidates = [lesson for lesson in current["lessons"] if lesson["position"] == int(position_raw)]
                if len(candidates) != 1 or not (candidates[0]["can_complete"] or candidates[0]["status"] == "completed"):
                    raise ValueError("program_customer_selection_stale")
                programs.complete_customer_lesson(**scope, enrollment_id=enrollment_id, lesson_position=int(position_raw),
                                                  decision_id=decision_id, recorded_at_ms=recorded_at_ms)
                confirmed = True
        view = programs.customer_program_progress(**scope, page=page, enrollment_id=enrollment_id, page_size=page_size)
    except (ValueError, KeyError, RuntimeError, CustomerIdentityConflict):
        return "Программа или кнопка недоступна. Откройте актуальный список своих программ.", [home]
    rows = []
    if enrollment_id is None:
        items = view["items"]
        if not items:
            message = "Вам пока не выдали ни одной программы." if view["identity_verified"] else "Не удалось подтвердить Ваш аккаунт в этом бизнесе. Обратитесь к владельцу."
            return message, [home]
        lines = ["📚 Мои программы"]
        for item in items:
            lines.append(f"• {item['title'][:title_limit]} — {item['completed']}/{item['total']}")
            rows.append([(item["title"][:45], f"bk:program:{item['id']}:0")])
        prefix = "bk:programs:"
    else:
        item = view["item"]
        lines = (["✅ Подтверждение учтено."] if confirmed else []) + [f"📖 {item['title'][:title_limit]}", f"Пройдено: {item['completed']}/{item['total']}"]
        if not item["free"]:
            lines.append("Платная программа: подтверждение прохождения и доступ проверяет владелец. Здесь показан только прогресс.")
        elif confirmed:
            continuation = item["continuation"]
            if continuation["state"] == "completed":
                lines.append("Программа завершена.")
            elif continuation["state"] == "requires_owner_review":
                lines.append(f"Следующий материал (урок {continuation['lesson_position']}) ожидает подготовки владельцем. Отправка пока не подтверждена.")
            elif continuation["state"] == "awaiting_completion":
                lines.append(f"Урок {continuation['lesson_position']} принят площадкой; прохождение ещё не подтверждено.")
        labels = {"pending": "⏳ ожидает отправки", "delivered": "📬 площадка приняла отправку", "completed": "✅ подтверждён"}
        for lesson in view["lessons"]:
            lines.append(f"{lesson['position']}. {lesson['title'][:title_limit]} — {labels[lesson['status']]}")
            if completion_enabled and lesson["can_complete"]:
                rows.append([(f"✅ Готово · урок {lesson['position']}", f"bk:done:{enrollment_id}:{lesson['position']}:{page}")])
        prefix = f"bk:program:{enrollment_id}:"
    navigation = []
    if page:
        navigation.append(("⬅️ Назад", prefix + str(page-1)))
    if page+1 < view["pages"]:
        navigation.append(("Далее ➡️", prefix + str(page+1)))
    if navigation:
        rows.append(navigation)
    lines.append(f"Страница {page+1}/{view['pages']}")
    rows.append(home)
    return "\n".join(lines), rows
