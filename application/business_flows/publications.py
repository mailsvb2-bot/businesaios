"""Calendar of drafts and owner-recorded publications, replayed from business_admin facts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows.projection import flow_rows, stable_id
from application.business_flows.sales import local_to_utc

CHANNELS = {"telegram": "Telegram", "vk": "ВКонтакте", "max": "MAX", "other": "Другой канал"}
STATUS = {
    "draft": ("📝", "Черновик"),
    "scheduled": ("🗓", "Запланирована"),
    "published": ("✅", "Отмечена владельцем"),
    "cancelled": ("⛔", "Отменена"),
    "failed": ("⚠️", "Ошибка"),
    "retired": ("🗄", "В архиве"),
}
MAX_TITLE, MAX_BODY = 180, 4000


@dataclass
class Publication:
    pub_id: str
    channel: str
    title: str
    body: str
    created_ms: int
    status: str = "draft"
    scheduled_ms: int | None = None
    published_ms: int | None = None
    status_ms: int | None = None
    failure_reason: str = ""
    revision: int = 1

    @property
    def effective_ms(self) -> int:
        return self.published_ms or self.scheduled_ms or self.status_ms or self.created_ms


def replay(payloads: list[dict[str, Any]]) -> dict[str, Publication]:
    out: dict[str, Publication] = {}
    for p in payloads:
        step, pid = p.get("step"), str(p.get("pub_id") or "")
        if step == "pub_draft" and pid not in out:
            out[pid] = Publication(pid, p["channel"], p["title"], p["body"], int(p["at_ms"]))
            continue
        pub = out.get(pid)
        if pub is None or pub.status == "retired" or p.get("expected_revision", pub.revision) != pub.revision:
            continue
        if step == "pub_scheduled" and pub.status in {"draft", "scheduled"}:
            if pub.status == "scheduled" and pub.scheduled_ms == int(p["at_ms"]):
                continue
            pub.status, pub.scheduled_ms = "scheduled", int(p["at_ms"])
        elif step == "pub_unscheduled" and pub.status == "scheduled" and p.get("expected_scheduled_ms", pub.scheduled_ms) == pub.scheduled_ms:
            pub.status, pub.scheduled_ms = "draft", None
        elif step == "pub_schedule_cancelled" and pub.status == "scheduled":
            pub.status, pub.status_ms = "cancelled", int(p["at_ms"])
        elif step == "pub_published" and pub.status in TRANSITIONS["publish"][0]:
            pub.status, pub.published_ms, pub.failure_reason = "published", int(p["at_ms"]), ""
        elif step in {"pub_cancelled", "pub_failed"} and pub.status == "draft" and p.get("import_ref"):
            pub.status, pub.status_ms, pub.failure_reason = step.removeprefix("pub_"), int(p["at_ms"]), str(p.get("failure_reason") or "")
        elif step == "pub_retired":
            pub.status = "retired"
        else:
            continue
        pub.revision += 1
    return out


def can_manage(store, *, tenant_id: str, business_id: str, actor: str) -> bool:
    """Exact scope even when legacy aggregate RBAC compatibility is enabled."""
    from core.admin.roles_read_model import platform_admin, role_bindings
    from core.users.roles import permissions_for

    grants = role_bindings(store, tenant_id=tenant_id, user_id=actor)
    roles = grants.get("", set()) | grants.get(business_id, set())
    return "business_manage" in permissions_for(is_platform_admin=platform_admin(actor), roles=roles)


def ordered(pubs: dict[str, Publication]) -> list[Publication]:
    return sorted(pubs.values(), key=lambda x: (x.status == "retired", x.effective_ms))


def draft(pubs: dict[str, Publication], arg: str, *, now_ms: int, business_id: str = "") -> dict[str, Any] | None:
    """``[канал] Заголовок | текст``; None when that exact draft already exists."""
    head, sep, body = str(arg or "").partition("|")
    words = head.split()
    channel = words[0].casefold() if words and words[0].casefold() in CHANNELS else "telegram"
    title = " ".join(words[1:] if words and words[0].casefold() in CHANNELS else words)
    body = body.strip()
    if not sep or not title or not body or len(title) > MAX_TITLE or len(body) > MAX_BODY:
        raise ValueError("post_format: /post_add [telegram|vk|max|other] Заголовок | текст")
    pid = stable_id("pub", *((business_id,) if business_id else ()), channel, title, body)
    if pid in pubs or any((row.channel, row.title, row.body) == (channel, title, body) for row in pubs.values()):
        return None
    return {"step": "pub_draft", "pub_id": pid, "channel": channel, "title": title, "body": body, "at_ms": now_ms}


def _pick(pubs: dict[str, Publication], n: str, allowed: set[str]) -> Publication:
    items = ordered(pubs)
    pub = pubs.get(n) or (items[int(n) - 1] if n.isdigit() and 0 < int(n) <= len(items) else None)
    if pub is None:
        raise ValueError("post_reference_invalid: код из /posts")
    if pub.status not in allowed:
        raise ValueError(f"post_status_{pub.status}")
    return pub


def _expect(pub: Publication, version: str) -> None:
    if version and version != f"v{pub.revision}":
        raise ValueError("Расписание изменилось. Откройте свежий календарь.")


def schedule(pubs: dict[str, Publication], arg: str, *, now_ms: int, tz: str = "Europe/Moscow") -> dict[str, Any] | None:
    """Business-local time, including the donor's dd.mm.yyyy input; old buttons are never authority."""
    parts = str(arg or "").split()
    if len(parts) not in {3, 4}:
        raise ValueError("post_schedule_format: /post_schedule КОД [vВЕРСИЯ] 2026-11-01 10:00")
    pub = _pick(pubs, parts[0], {"draft", "scheduled"})
    _expect(pub, parts[1] if len(parts) == 4 else "")
    try:
        local = datetime.strptime(" ".join(parts[-2:]), "%d.%m.%Y %H:%M" if "." in parts[-2] else "%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise ValueError("post_datetime_invalid") from exc
    at_ms = int(local_to_utc(local, ZoneInfo(tz)).timestamp() * 1000)
    if at_ms <= now_ms:
        raise ValueError("post_in_past")
    if pub.status == "scheduled" and pub.scheduled_ms == at_ms:
        return None
    return {"step": "pub_scheduled", "pub_id": pub.pub_id, "at_ms": at_ms, "expected_revision": pub.revision}


TRANSITIONS = {
    "cancel": ({"scheduled"}, "pub_schedule_cancelled", "⛔ Публикация отменена. Ничего не отправлено"),
    "unschedule": ({"scheduled"}, "pub_unscheduled", "↩️ Снято с расписания"),
    "publish": ({"draft", "scheduled", "failed"}, "pub_published", "✅ Отмечено владельцем, внешняя публикация не проверена"),
    "retire": (set(STATUS) | {"verified"}, "pub_retired", "🗄 В архиве"),
}


def transition(pubs: dict[str, Publication], verb: str, n: str, *, now_ms: int) -> dict[str, Any] | None:
    allowed, step, _ = TRANSITIONS[verb]
    ref, _, expected = n.strip().partition(" ")
    pub = _pick(pubs, ref, allowed)
    _expect(pub, expected)
    return None if pub.status == "retired" else {"step": step, "pub_id": pub.pub_id, "at_ms": now_ms,
            "expected_revision": pub.revision, **({"expected_scheduled_ms": pub.scheduled_ms} if verb == "unschedule" else {})}


def due(pubs: dict[str, Publication], *, now_ms: int) -> list[Publication]:
    """Scheduled posts whose time has come (the owner is reminded to publish them)."""
    return [p for p in ordered(pubs) if p.status == "scheduled" and (p.scheduled_ms or 0) <= now_ms]


def fmt_ts(ms: int, tz: str = "Europe/Moscow") -> str:
    return datetime.fromtimestamp(ms / 1000, ZoneInfo(tz)).strftime("%d.%m %H:%M")


def calendar_lines(pubs: dict[str, Publication], *, tz: str = "Europe/Moscow", max_entries: int = 20) -> list[str]:
    """Donor format_publication_calendar_lines."""
    items = ordered(pubs)[:max_entries]
    rows = []
    for p in items:
        icon, label = STATUS[p.status]
        title = p.title if len(p.title) <= 48 else p.title[:47].rstrip() + "…"
        rows.append(f"{p.pub_id} · {icon} {fmt_ts(p.effective_ms, tz)} · {CHANNELS[p.channel]} · {label} · {title}")
    return rows or ["• Публикаций пока нет."]


def handle(op, arg, facts, *, business_id, now_ms, tz):
    from application.business_flows import cockpit
    from application.business_flows.bookings import zone_label

    pubs = replay([fact for fact in facts if str(fact.get("business_id") or "").strip() == business_id])
    rows = [[("Календарь публикаций", "cp:section:posts")]]
    if op in {"post_schedule_help", "post_cancel_confirm"}:
        ref, _, version = arg.partition(" ")
        pub = _pick(pubs, ref, {"scheduled"} if op == "post_cancel_confirm" else {"draft", "scheduled"})
        _expect(pub, version)
        if op == "post_cancel_confirm":
            rows.insert(0, [("Подтвердить отмену", f"cpp:cancel:{pub.pub_id}:v{pub.revision}")])
            return "Отменить публикацию? Это меняет только календарь, отправка не запускается.", None, cockpit.markup(rows)
        return (f"Часовой пояс бизнеса: {tz}. Пришлите команду:\n/post_schedule {pub.pub_id} v{pub.revision} "
                "ДД.ММ.ГГГГ ЧЧ:ММ. Прошлое и неоднозначное время не принимаются."), None, cockpit.markup(rows)
    if op == "posts":
        if arg and not arg.startswith("page:"):
            pub = _pick(pubs, arg, set(STATUS))
            if pub.status in {"draft", "scheduled"}:
                rows.insert(0, [("Изменить время" if pub.status == "scheduled" else "Запланировать",
                                 f"cpp:schedule_help:{pub.pub_id}:v{pub.revision}")])
            if pub.status == "scheduled":
                rows.insert(0, [("Отменить расписание", f"cpp:unschedule:{pub.pub_id}:v{pub.revision}"),
                                ("Отменить публикацию", f"cpp:cancel_confirm:{pub.pub_id}:v{pub.revision}")])
            if pub.status in TRANSITIONS["publish"][0]:
                rows.insert(0, [("Отметить опубликованной", f"cpp:publish:{pub.pub_id}:v{pub.revision}")])
            detail = pub.body if pub.status not in {"failed", "cancelled"} else f"{pub.body}\n\n{STATUS[pub.status][1]}: {pub.failure_reason or 'причина не указана'}"
            return detail, None, cockpit.markup(rows)
        overdue = due(pubs, now_ms=now_ms)
        page = cockpit.page_number((arg[5:],) if arg else ())
        items = ordered(pubs)[page * cockpit.PAGE_SIZE:(page + 1) * cockpit.PAGE_SIZE]
        if page and not items:
            raise ValueError("Обновите календарь публикаций.")
        rows = [[(f"Открыть · {p.title[:28]}", f"cpp:view:{p.pub_id}")] for p in items]
        rows += [nav] if (nav := [(label, f"cpp:page:{index}") for label, index in (("Назад", page-1), ("Далее", page+1)) if 0 <= index < -(-len(pubs)//cockpit.PAGE_SIZE)]) else []
        return ("🗓 Календарь публикаций\n" + "\n".join(calendar_lines({p.pub_id: p for p in items}, tz=tz))
                + (f"\n⏰ Пора опубликовать: {len(overdue)}" if overdue else "")), None, cockpit.markup(rows)
    if op == "post_add":
        change = draft(pubs, arg, now_ms=now_ms, business_id=business_id)
        text = "📝 Черновик сохранён" if change else "📝 Такой черновик уже есть"
    elif op == "post_schedule":
        change = schedule(pubs, arg, now_ms=now_ms, tz=tz)
        text = (f"🗓 Запланировано на {fmt_ts(change['at_ms'], tz)} {zone_label(tz)} (опубликуете вы сами — напомню в /posts)"
                if change else "🗓 Это время уже сохранено.")
    elif (verb := op.removeprefix("post_")) in TRANSITIONS:
        change = transition(pubs, verb, arg, now_ms=now_ms)
        text = TRANSITIONS[verb][2] if change else "🗄 Уже в архиве"
    else:
        raise ValueError("publication_operation_unknown")
    return text, {**change, "business_id": business_id} if change and business_id else change, cockpit.markup(rows)


def facts(store,tenant,business):
    return [p for _,p in flow_rows(store,tenant_id=tenant,business_id=business or None,event_type="business_admin@v1",strict=True) if str(p.get("business_id") or "")==business]


def owner_web_change(store,body,now):
    from application.organization.registry import business_timezone
    from contracts.action_budget import owner_publication_coordinates, owner_request_timezone_matches
    tenant,business,op=body["tenant_id"],body["business_id"],body["op"]
    req=owner_publication_coordinates("business_admin@v1",body)
    tz=business_timezone(store,tenant_id=tenant,business_id=business)
    if not owner_request_timezone_matches(req,tz): raise ValueError("publication_timezone_changed")
    arg=f'{req["channel"]} {req["title"]} | {req["body"]}' if op=="post_add" else f'{req["pub_id"]} v{req["revision"]}' + (" "+req["local_start"] if op=="post_schedule" else "")
    _,change,_=handle(op,arg,facts(store,tenant,business),business_id=business,now_ms=now,tz=tz)
    if not change: raise ValueError("publication_unchanged")
    return {**change,"owner_request":req}


def owner_receipt(store,tenant,business,actor,body,decision,correlation):
    from application.business_flows.projection import exact_owner_transition
    from application.organization.registry import business_timezone
    from contracts.action_budget import owner_publication_coordinates, owner_request_timezone_matches
    request=owner_publication_coordinates("business_admin@v1",body)
    if not owner_request_timezone_matches(request,business_timezone(store,tenant_id=tenant,business_id=business)): raise ValueError("publication_timezone_changed")
    current,_,receipt=exact_owner_transition(store,tenant,business,actor,request,decision,correlation,event_type="business_admin@v1",source="owner.publication_web",key="pub_id",replay=replay)
    return {"publication":asdict(current),"receipt_id":receipt,"external_publication_verified":False}


def verify_owner_publication(store,tenant,business,actor,body,details,*,decision=None,correlation=None):
    from application.business_flows.projection import current_owner_transition_receipt
    return current_owner_transition_receipt(store,tenant,business,actor,body,details,event_type="business_admin@v1",result_key="publication_result",read_receipt=owner_receipt,decision=decision,correlation=correlation)


__all__ = ["Publication", "calendar_lines", "draft", "due", "ordered", "replay", "schedule", "transition"]
