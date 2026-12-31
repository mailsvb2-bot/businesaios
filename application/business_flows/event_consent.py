"""Channel-scoped commercial consent for event follow-ups (port of donor event_commercial_consent).

Registration consent (``public_events.register``) stays separate and mandatory; commercial consent
is optional, versioned and revocable. Evidence lives in append-only ``event_commercial_consent_*``
facts; current channel state is a replay. Revocation emits ``event_dispatch_cancelled`` so the
executor drops not-started commercial dispatches. This module sends nothing.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from application.business_autonomy.provider_messaging_binding import PRIVATE_EVENT_RECIPIENTS, line_text_message
from application.business_flows import public_events as pe
from application.business_flows.event_channels import PLATFORMS
from application.business_flows.event_series import expand
from application.business_flows.projection import flow_payloads
from application.organization.projector import active_businesses
from contracts.messaging_channels import private_event_recipient
from core.admin import roles_read_model as rr
from core.users.roles import permissions_for
from crm.customer_registry import CustomerRegistry

VERSION = "2026-09-event-commercial-v1"
CHANNELS = ("email", "vk", "max", "telegram")
CAMPAIGN_CHANNELS = (*PLATFORMS, *PRIVATE_EVENT_RECIPIENTS)
META_CHANNELS = {"instagram", "messenger"}


def normalize_channels(values: Iterable[object]) -> tuple[str, ...]:
    out = tuple(dict.fromkeys(v for raw in values if (v := str(raw or "").strip().lower())))
    if set(out) - set(CHANNELS):
        raise ValueError("unsupported marketing channel")
    if not out:
        raise ValueError("at least one marketing channel is required")
    return out


def advertiser_label(brand_display_name: object, business_name: object) -> str | None:
    label = " ".join(str(brand_display_name or "").split()) or " ".join(str(business_name or "").split())
    return label[:240] or None


def consent_text(label: object) -> str:
    lb = " ".join(str(label or "").split())
    if not lb or len(lb) > 240:
        raise ValueError("advertiser label is unavailable")
    return (
        f"Я согласен получать от «{lb}» информационные и рекламные сообщения "
        "о продуктах, услугах и мероприятиях по выбранным каналам. "
        "Согласие можно отозвать в любой момент по ссылке в сообщении."
    )


def text_sha256(label: object) -> str:
    return hashlib.sha256(consent_text(label).encode("utf-8")).hexdigest()


def _permissions(payloads):
    state = {}
    for index, p in enumerate(expand(payloads)):
        if p.get("step") == "event_commercial_consent_granted":
            state.setdefault(p["registration_id"], {}).update(dict.fromkeys(p["channels"], (index, p)))
        elif p.get("step") == "event_commercial_consent_revoked":
            state.pop(p["registration_id"], None)
    return {rid: values for rid, values in state.items() if values}


def active_channels(payloads: list[dict[str, Any]], registration_id: str) -> tuple[str, ...]:
    return tuple(sorted(_permissions(payloads).get(registration_id, ())))


def is_authorized(payloads: list[dict[str, Any]], registration_id: str, platform: str) -> bool:
    return str(platform or "").strip().lower() in active_channels(payloads, registration_id)


def _native_window(channel, binding, now_ms):
    stamp = binding.get("interaction_at_ms")
    return channel not in META_CHANNELS or type(stamp) is int and type(now_ms) is int and 0 <= now_ms - stamp < 86_400_000


def _native_matches(reg, business, channel, binding):
    return (channel in PRIVATE_EVENT_RECIPIENTS and isinstance(binding, Mapping) and set(binding) == {"account", "recipient", "customer_id", "interaction_at_ms"}
            and reg.customer_id == binding["customer_id"] and all(isinstance(binding[k], str) and binding[k] for k in ("account", "recipient", "customer_id"))
            and private_event_recipient(channel, binding["recipient"], binding["account"])
            and reg.registered_by == pe.verified_registration_subject(channel, business, binding["account"], binding["recipient"]))


def grant(b: pe.Board, *, registration_id: str, channels: Iterable[object], label: str,
          expected_sha256: str | None = None, now: datetime, native_binding=None) -> dict[str, Any]:
    chans = tuple(channels) if native_binding is not None else normalize_channels(channels)
    r = b.registrations.get(registration_id)
    if r is None or r.status != "registered":
        raise ValueError("event registration is unavailable for commercial consent")
    if native_binding is not None and (len(chans) != 1 or not _native_matches(r, b.events[r.event_id].business_id, chans[0], native_binding) or not _native_window(chans[0], native_binding, int(now.timestamp()*1000))):
        raise ValueError("native consent recipient or service window unverified")
    sha = text_sha256(label)
    if expected_sha256 is not None and str(expected_sha256).strip().lower() != sha:
        raise ValueError("commercial consent text changed; reload the event page")
    return {"step": "event_commercial_consent_granted",
        "registration_id": r.registration_id, "event_id": r.event_id, "channels": list(chans),
        "advertiser_label": " ".join(label.split()), "consent_text_version": VERSION, "consent_text_sha256": sha,
        "occurred_at": pe._dt(now).isoformat(), **({"native_binding": dict(native_binding)} if native_binding is not None else {})}


def _commercial_cancel_fact(event_id: str, registration_id: str, reason: str) -> dict[str, Any]:
    return {"step": "event_dispatch_cancelled", "event_id": event_id,
            "registration_ids": [registration_id], "reason": reason, "scope": "commercial"}


def revoke_by_token(b: pe.Board, payloads: list[dict[str, Any]], token: str) -> list[dict[str, Any]]:
    """Revoke all commercial channels; the registration itself stays active."""
    th = pe._h(str(token or "").strip())
    if (r := next((x for x in b.registrations.values() if x.token_hash == th), None)) is None:
        raise ValueError("event registration token is invalid")
    return revoke(r, payloads)


def revoke(r: pe.Registration, payloads):
    chans = active_channels(payloads, r.registration_id)
    revoked = ([{"step": "event_commercial_consent_revoked",
                 "registration_id": r.registration_id, "channels": list(chans)}] if chans else [])
    return [*revoked, _commercial_cancel_fact(r.event_id, r.registration_id, "event_commercial_consent_revoked")]


def preference(board, history, reg, platform, op, stamp, now, native_binding=None):
    """The caller has matched this registration to the authenticated messenger subject."""
    from application.business_flows import brand_discovery, event_series

    ev, rid = board.events[reg.event_id], reg.registration_id
    history = event_series.expand(history)
    active = active_channels(history, rid)
    withdraw = [[("Отозвать по всем каналам", f"pev:revoke:{ev.slug}")]]
    if op == "pub_revoke":
        change = {"step": "batch", "facts": revoke(reg, history)} if active else None
        return "Согласие отозвано. Регистрация не изменена.", change, []
    rows = withdraw if active else []
    revoke_hint = f"\nОтозвать по всем каналам — /event_revoke {ev.slug}"
    label = brand_discovery.load_brand(history, ev.business_id).display_name if ev.business_id else ""
    native = _native_matches(reg, ev.business_id, platform, native_binding)
    old = _permissions(history).get(rid, {}).get(platform, (None, {}))[1]
    current = platform in active and (not native or label and old.get("consent_text_sha256") == text_sha256(label) and _native_matches(reg, ev.business_id, platform, binding := old.get("native_binding")) and _native_window(platform, binding, int(now.timestamp()*1000)))
    if current or not label or platform not in CHANNELS and not native or ev.status != "published":
        return "Согласие на предложения — " + (", ".join(active) or "нет") + "." + (revoke_hint if active else ""), None, rows
    version = sum(p.get("registration_id") == rid and p.get("step") in ({"event_commercial_consent_revoked", "event_commercial_consent_granted"} if native else {"event_commercial_consent_revoked"}) for p in history)
    key = pe._h(f"{rid}:{reg.registered_by}:{platform}:{version}:{VERSION}:{text_sha256(label)}")[:16]
    if op == "pub_allow" and stamp == key:
        if native and not _native_window(platform, native_binding, int(now.timestamp()*1000)):
            return "Не удалось подтвердить актуальное время сообщения. Повторите согласие в личном чате.", None, rows
        fact = grant(board, registration_id=rid, channels=[platform], label=label, now=now, native_binding=native_binding if native else None)
        return f"Согласие сохранено для {platform}." + revoke_hint, fact, withdraw
    text = consent_text(label) + f"\nКанал — {platform}. Согласен — /event_allow {ev.slug} | {key}" + revoke_hint
    return text, None, rows + [[("Согласен получать предложения", f"pev:allow:{ev.slug}:{key}")]]


MARKS = {"join_clicked": "pub_registration_join_clicked", "attendance_confirmed": "pub_registration_attended",
    "offer_clicked": "pub_registration_offer_clicked"}
GROUPS = {"1": ("Открыли предложение", "offer_clicked"), "2": ("Участвовали", "attendance_confirmed"),
          "3": ("Открыли вход", "join_clicked"), "4": ("Без отметок", None)}


def _rate(n: int, d: int) -> float:
    return 0.0 if d <= 0 else round(n / d, 4)


@dataclass(frozen=True)
class Funnel:
    registered: int
    join_clicked: int
    attendance_confirmed: int
    offer_clicked: int
    paid: int
    revenue: tuple[tuple[str, int], ...]
    audiences: tuple[tuple[str, int, int, int], ...] = ()

    @property
    def join_click_rate(self) -> float:
        return _rate(self.join_clicked, self.registered)

    @property
    def confirmed_attendance_rate(self) -> float:
        return _rate(self.attendance_confirmed, self.registered)

    @property
    def registration_to_paid_rate(self) -> float:
        return _rate(self.paid, self.registered)

    @property
    def offer_click_rate(self) -> float:
        return _rate(self.offer_clicked, self.registered)


def mark(registration_id: str, what: str) -> dict[str, Any]:
    if what not in MARKS:
        raise ValueError("unknown funnel mark")
    return {"step": MARKS[what], "registration_id": registration_id}


def funnel(payloads: list[dict[str, Any]], event_id: str, **native_scope) -> Funnel:
    return _audience(payloads, event_id, **native_scope)[0]


def _native_eligible(reg, business, channel, binding, *, store, tenant, now_ms, snapshot):
    if not _native_matches(reg, business, channel, binding) or not _native_window(channel, binding, now_ms):
        return False
    if snapshot is not None:
        return reg.registration_id in snapshot
    try:
        return store is not None and CustomerRegistry.active_identity_owner(store, tenant_id=tenant, business_id=business, channel=channel,
            external_subject=binding["recipient"], provider_account_id=binding["account"]) == reg.customer_id
    except (ValueError, RuntimeError, TypeError, OSError):
        return False


def _audience(payloads, event_id, *, store=None, tenant=None, now_ms=None, snapshot=None):
    from application.business_flows.event_channels import channels
    payloads = expand(payloads)
    board, verified = pe.replay(payloads), channels(payloads)
    regs = {r.registration_id for r in board.registrations.values()
            if r.event_id == event_id and r.status == "registered"}
    seen = {key: {p["registration_id"] for p in payloads if p.get("step") == step and p.get("registration_id") in regs} for key, step in MARKS.items()}
    # First-seen payment attribution stays within this event registration.
    links, rev = {}, {}
    for p in payloads:
        if p.get("step") == "event_payment_linked" and p.get("event_id") == event_id and p.get("registration_id") in regs:
            links.setdefault((p["registration_id"], p["payment_ref"]), p)
    paid = {rid for rid, _ in links}
    for p in links.values():
        if p.get("amount_minor") is not None:
            rev[p["currency"]] = rev.get(p["currency"], 0) + int(p["amount_minor"])
    # Each unpaid participant appears once, strongest observed signal first.
    eligible, permissions, groups = regs - paid, _permissions(payloads), []
    linked = {rid: (channel, subject) for (rid, cid, channel), subject in verified.items() if rid in eligible and channel in permissions.get(rid, ())
              and (reg := board.registrations[rid]).customer_id == cid and reg.registered_by == f"{channel}:{subject}"}
    for rid in eligible:
        reg = board.registrations[rid]
        for channel, (_, grant) in permissions.get(rid, {}).items():
            if _native_eligible(reg, board.events[event_id].business_id, channel, grant.get("native_binding"), store=store, tenant=tenant, now_ms=now_ms, snapshot=snapshot):
                linked[rid] = (channel, grant["native_binding"]["recipient"])
    targets = []
    for label, signal in GROUPS.values():
        members = eligible & seen[signal] if signal else eligible
        recipients = []
        for rid in sorted(members & linked.keys()):
            channel, subject = linked[rid]
            index, grant = permissions[rid][channel]
            recipients.append((rid, channel, subject, grant.get("consent_text_version"), grant.get("consent_text_sha256"), index, ((grant.get("native_binding") or {}).get("account") if channel in PRIVATE_EVENT_RECIPIENTS else None)))
        targets.append(tuple(recipients))
        groups.append((label, len(members), len(members & permissions.keys()), len(recipients)))
        eligible.difference_update(members)
    return Funnel(len(regs), len(seen["join_clicked"]), len(seen["attendance_confirmed"]),
                  len(seen["offer_clicked"]), len(paid), tuple(sorted(rev.items())), tuple(groups)), targets


def organizer_allowed(store, tenant_id, actor, business):
    """Same durable permissions at the owner screen, approval and provider write."""
    if not actor or not tenant_id or store is None:
        return False
    try:
        roles = rr.roles_for_user(store, tenant_id=tenant_id, user_id=actor, business_id=business)
        choices = active_businesses(store, tenant_id=tenant_id)
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return False
    if "business_manage" not in permissions_for(is_platform_admin=rr.platform_admin(actor), roles=roles):
        return False
    return business in choices if business else not choices


def _limits(history, business, *, targets=None):
    # Keep individual changes so pausing and reopening a channel cannot revive an old approval.
    changes = [p for p in history if p.get("step") == "event_campaign_limit" and p.get("business_id") == business
               and (targets is None or p["target"] in targets)]
    return {p["target"]: p["enabled"] for p in changes}, len(changes)


def campaign_controls(history, ev, command):
    if not ev.business_id:
        raise ValueError("Выберите бизнес для управления рассылками.")
    enabled, revision = _limits(history, ev.business_id)
    labels = {"all": "Все рассылки", **{k: v[0] for k, v in GROUPS.items()}, "telegram": "Telegram", "vk": "VK", "max": "MAX", **{c: c.title() for c in PRIVATE_EVENT_RECIPIENTS}}
    change, notice = None, ""
    if command:
        key, _, version = map(str.strip, command.partition("|"))
        if key not in labels or version != str(revision):
            notice = "Настройки изменились. Проверьте их ещё раз.\n"
        else:
            enabled[key] = not enabled.get(key, True)
            if enabled.get("all", True) and not all(any(enabled.get(k, True) for k in keys) for keys in (GROUPS, CAMPAIGN_CHANNELS)):
                raise ValueError("Оставьте хотя бы одну группу и канал или приостановите все рассылки.")
            change = {"step": "event_campaign_limit", "business_id": ev.business_id, "target": key, "enabled": enabled[key]}
            revision += 1
    buttons = {k: (("✓ " if enabled.get(k, True) else "✕ ") + label, f"pev:limits:{ev.slug}:{k}:{revision}") for k, label in labels.items()}
    rows = [[buttons["all"]], [buttons["1"], buttons["2"]], [buttons["3"], buttons["4"]],
            [buttons[k] for k in PLATFORMS], [buttons[k] for k in PRIVATE_EVENT_RECIPIENTS], [("К событию", f"pev:live:{ev.slug}")]]
    state = "\n".join(f"{key} — {button[0]}" for key, button in buttons.items())
    return (notice + "Рассылки всех вебинаров этого бизнеса. Каждая отправка требует подтверждения.\n"
            f"✓ разрешено · ✕ приостановлено\n{state}\nИзменить — /event_limits {ev.slug} | код | {revision}", change, rows)


def campaign(history, ev, group, message, *, native_audience=None, **native_scope):
    """Bind the preview to the advertiser, distinct verified peers and current consent evidence."""
    from application.business_flows.brand_discovery import load_brand
    history = expand(history)
    label = load_brand(history, ev.business_id).display_name if ev.business_id else ""
    if not label or not message or len(message) > 1200 or group not in GROUPS:
        raise ValueError("Проверьте бренд, номер группы и текст до 1200 символов.")
    _, targets = _audience(history, ev.event_id, **native_scope)
    candidates = targets[int(group) - 1]
    if native_audience is not None:
        native_audience.extend(row[0] for row in candidates if row[6])
    relevant = {"all", group} | {channel for _, channel, *_ in candidates}
    enabled, revision = _limits(history, ev.business_id, targets=relevant)
    if not enabled.get("all", True) or not enabled.get(group, True):
        raise ValueError("Рассылка приостановлена в настройках вебинаров.")
    selected, digest = {}, text_sha256(label)
    for rid, channel, peer, version, sha, index, account in candidates:
        if channel in CAMPAIGN_CHANNELS and enabled.get(channel, True) and version == VERSION and sha == digest and peer:
            selected[channel, peer] = (rid, index, account) if account else (rid, index)
    offer = f"\nОткрыть предложение — /event_offer {ev.slug} | {ev.offer_stamp}" if ev.offer_url else ""
    text = f"{label} · {ev.title}\n{message}{offer}\nНастройки — /event_offers {ev.slug}\nОтозвать согласие — /event_revoke {ev.slug}"
    key = pe._h(repr((ev, group, text, revision, sorted(selected.items()))))[:20]
    return key, text, selected


def campaign_markup(ev):
    from application.business_flows.cockpit import markup
    rows = [[("Открыть предложение", f"pev:offer:{ev.slug}:{ev.offer_stamp}")]] if ev.offer_url else []
    return markup(rows + [[("Отозвать согласие", f"pev:revoke:{ev.slug}")]])


def campaign_preview(history, ev, key):
    return next((p for p in reversed(history) if p.get("step") == "event_preview" and p["key"] == key
                 and p["event_id"] == ev.event_id and p["business_id"] == ev.business_id and p.get("user_id") == ev.creator), None)


def campaign_current(facts, authorized, ev, group, message, key, attempt, *, store=None, tenant=None):
    """Recheck the original confirmation, role and consent at the transport boundary."""
    fresh = facts("event_series@v1")
    first = next((p["attempt"] for p in fresh if p.get("step") == "event_send_started" and p["key"] == key), None)
    try:
        return (first == attempt and authorized(ev.creator, ev.business_id) and pe.replay(fresh).events.get(ev.event_id) == ev
                and campaign(fresh, ev, group, message, store=store, tenant=tenant, now_ms=int(time.time()*1000))[0] == key)
    except ValueError:
        return False


def campaign_transport_guard(msg, *, destination, text, current):
    return "" if (msg.channel, msg.user_id) == destination and msg.text == text and current() else "event_changed"


def validate_approved_campaign(store, tenant, business, provider, payload, context, *, decision=None):
    """Rebuild the approved audience from tenant history, including public registrations without a selected business."""
    try:
        history = flow_payloads(store, tenant_id=tenant, event_type="event_series@v1")
        ev = pe.replay(history).events[context["event_id"]]
        key, peer = context["key"], context["recipient"]
        pos, first = next((i, p) for i, p in enumerate(history) if p.get("step") == "event_send_started" and p["key"] == key)
        # Freeze who was confirmed at launch. A different participant leaving cannot invalidate this delivery.
        original = history[:pos]
        draft = campaign_preview(original, ev, key)
        group, message = draft["group"], draft["message"]
        approved, text, peers = campaign(original, ev, group, message, now_ms=draft["at"], snapshot=draft.get("native_audience", ()))
        _, current_text, eligible = campaign(history, ev, group, message, store=store, tenant=tenant, now_ms=int(time.time()*1000))
        channel = provider.removesuffix("_messaging")
        coordinate = {**PRIVATE_EVENT_RECIPIENTS, "vk": "peer_id", "max": "user_id"}[channel]
        native = channel in PRIVATE_EVENT_RECIPIENTS
        row = peers.get((channel, peer), ())
        account = row[2] if native and len(row) == 3 else None
        actual = line_text_message(payload) if channel == "line" else payload.get("message" if channel == "vk" else "text")
        _, changes = _limits(expand(history[pos + 1:]), business, targets={"all", group, channel})
        if (ev.status != "published" or not business or ev.business_id != business or key != approved or changes
                or text != current_text or peers.get((channel, peer)) != eligible.get((channel, peer))
                or first["attempt"] != context["attempt"] or first["event_id"] != ev.event_id or first["user_id"] != ev.creator
                or first["business_id"] != business or first["decision_id"] != payload["_approval"]["decision_id"]
                or not row or payload[coordinate] != private_event_recipient(channel, peer, account) or actual != text
                or native and (not account or payload.get("provider_account_id") != account or payload.get("reply_markup") or payload.get("keyboard"))
                or set(context) != {"key", "event_id", "attempt", "recipient"} or payload.get("chat_id") or payload.get("attachments") or not organizer_allowed(store, tenant, ev.creator, business)):
            raise RuntimeError("event_campaign_no_longer_eligible")
        if decision is not None:
            signed = decision.payload
            if (decision.action != "event_series@v1" or signed["op"] != "pub_send" or signed["user_id"] != ev.creator
                    or signed["business_id"] != business or [s.strip() for s in signed["arg"].split("|")] != [ev.slug, key]):
                raise RuntimeError("event_campaign_approval_decision_mismatch")
    except (AttributeError, KeyError, TypeError, ValueError, StopIteration, OSError) as exc:
        raise RuntimeError("event_campaign_no_longer_eligible") from exc


def link_verified_payment(payloads: list[dict[str, Any]], *, event_id: str, registration_id: str,
                          payment_ref: str, amount_minor: int | None, currency: str | None,
                          occurred_at: datetime) -> list[dict[str, Any]]:
    ref = str(payment_ref or "").strip()
    if not ref or len(ref) > 512:
        raise ValueError("payment_ref must be 1..512 characters")
    if amount_minor is not None and (isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor < 0):
        raise ValueError("amount_minor must be a non-negative integer")
    if (cur := None if currency is None else str(currency).strip().upper()) is not None and (len(cur) != 3 or not cur.isalpha()):
        raise ValueError("currency must be a three-letter code")
    if amount_minor is not None and cur is None:
        raise ValueError("currency is required when amount is present")
    r = pe.replay(payloads).registrations.get(registration_id)
    if r is None or r.event_id != event_id:
        raise ValueError("event registration does not belong to the supplied business/event")
    already_linked = any(p.get("step") == "event_payment_linked"
        and p.get("registration_id") == registration_id
        and p.get("payment_ref") == ref for p in payloads)
    facts = [] if already_linked else [{"step": "event_payment_linked", "event_id": event_id,
        "registration_id": registration_id, "payment_ref": ref, "amount_minor": amount_minor, "currency": cur,
        "occurred_at": pe._dt(occurred_at).isoformat()}]
    return [*facts, _commercial_cancel_fact(event_id, registration_id, "event_offer_paid")]


# --- acquisition attribution & ROAS (donor event_growth) ---
# Reuses registration dimensions (source, campaign_ref) on ``pub_registration``; no second ads brain.
DIRECT_SOURCE = "direct"


def registration_url(*, public_base_url: str, public_slug: str, source: object | None = None,
                     campaign_ref: object | None = None) -> str:
    """First-party landing URL an acquisition campaign points to."""
    from urllib.parse import quote_plus, urlsplit

    base = str(public_base_url or "").strip()
    parts = urlsplit(base)
    if (len(base) > 2048 or parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or any(ord(c) < 33 or ord(c) == 127 for c in base)):
        raise ValueError("public_base_url must be HTTPS")
    slug = str(public_slug or "").strip()
    if not 20 <= len(slug) <= 96 or not all(c.isascii() and (c.isalnum() or c in "_-") for c in slug):
        raise ValueError("invalid public_slug")
    params = [(k, v) for k, v in (("source", pe.clean_dimension(source, "source", 160)),
                                  ("campaign_ref", pe.clean_dimension(campaign_ref, "campaign_ref", 200))) if v]
    return f"{base.rstrip('/')}/e/{slug}" + ("?" + "&".join(f"{k}={quote_plus(v)}" for k, v in params) if params else "")


def yandex_registration_url(*, public_base_url: str, public_slug: str, external_campaign_id: object) -> str:
    cid = str(external_campaign_id or "").strip()
    if not (cid.isascii() and cid.isdigit() and 1 <= len(cid) <= 20 and cid[0] != "0"):
        raise ValueError("external campaign id is invalid")
    return registration_url(public_base_url=public_base_url, public_slug=public_slug,
                            source="yandex_direct", campaign_ref=cid)


@dataclass(frozen=True)
class AcquisitionSlice:
    source: str
    campaign_ref: str | None
    funnel: Funnel


def acquisition_breakdown(payloads: list[dict[str, Any]], event_id: str) -> tuple[AcquisitionSlice, ...]:
    """Event funnel grouped by exact (source, campaign_ref), biggest first (reuses ``funnel``)."""
    dims: dict[str, tuple[str, str | None]] = {}
    for p in payloads:
        if p.get("step") == "pub_registration" and p.get("event_id") == event_id:
            dims.setdefault(p["registration_id"], (p.get("source") or DIRECT_SOURCE, p.get("campaign_ref") or None))
    groups: dict[tuple[str, str | None], set[str]] = {}
    for rid, key in dims.items():
        groups.setdefault(key, set()).add(rid)
    out = [AcquisitionSlice(src, camp, f) for (src, camp), rids in groups.items()
           if (f := funnel([p for p in payloads if not p.get("registration_id") or p.get("registration_id") in rids], event_id)).registered]
    return tuple(sorted(out, key=lambda s: (-s.funnel.registered, s.source, s.campaign_ref or "")))


@dataclass(frozen=True)
class Roas:
    source: str
    campaign_ref: str | None
    currency: str
    spend_minor: int
    revenue_minor: int

    @property
    def roas(self) -> float | None:
        return None if self.spend_minor <= 0 else round(self.revenue_minor / self.spend_minor, 4)

    @property
    def profit_after_ad_spend_minor(self) -> int:
        return self.revenue_minor - self.spend_minor


def event_roas(acq: AcquisitionSlice, *, spend_minor: int, currency: str) -> Roas:
    """Combine already-trusted spend evidence (ad spend ledger) with first-party revenue; never invents spend."""
    if isinstance(spend_minor, bool) or not isinstance(spend_minor, int) or spend_minor < 0:
        raise ValueError("spend_minor must be a non-negative integer")
    cur = str(currency or "").strip().upper()
    if len(cur) != 3 or not cur.isalpha():
        raise ValueError("currency must be a three-letter code")
    revenue = sum(a for c, a in acq.funnel.revenue if c.upper() == cur)
    return Roas(acq.source, acq.campaign_ref, cur, spend_minor, revenue)
