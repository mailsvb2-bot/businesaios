"""Booking-scoped messenger verification links (donor ``application/event_registration_channels``).

A participant who booked a slot can prove control of one exact Telegram/VK/MAX account for that
booking via ``/start ecv_<token>``. Tokens are random, stored only as sha256 digests in
``bookings@v1`` facts, single-use, platform-bound and expire in 60..3600 s. Pure: the handler
writes the returned facts; nothing here sends or schedules.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable
from typing import Any

PREFIX = "ecv_"
PLATFORMS = ("telegram", "vk", "max")


class LinkRejected(ValueError):
    """An event-scoped messenger verification token cannot be consumed safely."""


def extract_token(value: object) -> str | None:
    raw = " ".join(str(value or "").split())
    payload = raw.split(maxsplit=1)[1] if raw.casefold().startswith(("/start ", "start ")) else raw
    return (payload[len(PREFIX):].strip() or None) if payload.casefold().startswith(PREFIX) else None


def marketing_platforms(values: Iterable[object]) -> frozenset[str]:
    norm = {str(v or "").strip().lower() for v in values if str(v or "").strip()}
    if norm - set(PLATFORMS):
        raise ValueError("unsupported event messenger marketing channel")
    return frozenset(norm)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _link_fact(*, scope: dict[str, str], customer_id: str, platforms: Iterable[str],
               marketing: frozenset[str], now_ms: int, ttl_seconds: int) -> tuple[dict[str, str], dict[str, Any]]:
    tokens = {p: secrets.token_urlsafe(32) for p in platforms}
    return tokens, {"step": "channel_links_issued", **scope, "customer_id": customer_id,
        "expires_at_ms": now_ms + min(max(int(ttl_seconds), 60), 3600) * 1000,
        "links": [{"platform": p, "digest": _digest(t), "marketing": p in marketing} for p, t in tokens.items()]}


def issue(slot: Any, *, customer_id: str, marketing: Iterable[object] = (), now_ms: int, ttl_seconds: int = 3600
) -> tuple[dict[str, str], dict[str, Any]]:
    """Return ({platform: token}, fact). Only an active booking of this customer can issue links."""
    wanted = marketing_platforms(marketing)
    if slot is None or slot.status != "booked" or slot.customer_id != customer_id or slot.starts_at_ms <= now_ms:
        raise LinkRejected("booking is not available for messenger verification")
    return _link_fact(scope={"slot_id": slot.slot_id}, customer_id=customer_id,
                      platforms=PLATFORMS, marketing=wanted, now_ms=now_ms, ttl_seconds=ttl_seconds)


def issue_for_registration(
    b: Any, registration_id: str, *, now_ms: int, ttl_seconds: int = 3600, skip_platforms: Iterable[object] = (),
    marketing: Iterable[object] = ()) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Donor ``event_reminder_channels``: reminder link tokens after a public registration.

    Only a registered, CRM-projected registration of a published event gets links; the participant must
    consume the token inside the messenger (``consume``). Nothing is sent here.
    """
    reg = b.registrations.get(registration_id)
    ev = b.events.get(reg.event_id) if reg is not None else None
    if reg is None or reg.status != "registered" or not reg.customer_id or ev is None or ev.status != "published":
        return {}, None
    skip = {str(x).strip().lower() for x in skip_platforms}
    wanted = marketing_platforms(marketing)
    plats = [p for p in PLATFORMS if p not in skip]
    return _link_fact(scope={"registration_id": registration_id}, customer_id=reg.customer_id,
                      platforms=plats, marketing=wanted, now_ms=now_ms, ttl_seconds=ttl_seconds) if plats else ({}, None)


def _booking_ends(payloads):
    from application.business_flows.bookings import replay
    ended = {i for i, p in enumerate(payloads) if p.get("step") == "slot_closed" or
             p.get("step") == "booking_cancelled" and p.get("revision") is None}
    replay(payloads, ended=ended)
    return ended


def channels(payloads: list[dict[str, Any]]) -> dict[tuple[str, str, str], str]:
    """(slot, customer, platform) -> verified external subject."""
    state: dict[tuple[str, str, str], str] = {}
    ended = _booking_ends(payloads)
    for i, p in enumerate(payloads):
        if i in ended:
            state = {key: value for key, value in state.items() if key[0] != p.get("slot_id")}
        if p.get("step") not in {"channel_verified", "channel_revoked"}:
            continue
        scope = p.get("slot_id") or p.get("registration_id")
        if not scope or not p.get("customer_id") or p.get("platform") not in PLATFORMS:
            continue
        key = (str(scope), str(p["customer_id"]), str(p["platform"]))
        if p["step"] == "channel_revoked":
            state.pop(key, None)
        elif p.get("external_subject"):
            state[key] = str(p["external_subject"])
    return state


def consume(
    payloads: list[dict[str, Any]], slots: dict[str, Any], *, token: str, platform: str, external_subject: str, now_ms: int,
    registrations: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = str(token or "").strip()
    if not 20 <= len(raw) <= 160:
        raise LinkRejected("event messenger verification token is invalid")
    plat, subject = str(platform or "").strip().lower(), str(external_subject or "").strip()
    if plat not in PLATFORMS or not subject:
        raise LinkRejected("event messenger verification requires Telegram, VK or MAX")
    digest = _digest(raw)
    consumed = {str(p.get("digest")) for p in payloads if p.get("step") == "channel_verified"}
    hit = next(((index, p, link) for index, p in enumerate(payloads) if p.get("step") == "channel_links_issued"
                for link in p.get("links") or [] if link.get("digest") == digest), None)
    if hit is None:
        raise LinkRejected("event messenger verification token was not found")
    index, issued, link = hit
    if "registration_id" in issued:
        reg = (registrations or {}).get(str(issued["registration_id"]))
        if reg is None or reg.status != "registered" or reg.customer_id != issued["customer_id"]:
            raise LinkRejected("event messenger verification token was not found")
        scope_key, scope_id = "registration_id", reg.registration_id
    else:
        slot = slots.get(str(issued["slot_id"]))
        ended = _booking_ends(payloads)
        if (slot is None or slot.status != "booked" or slot.customer_id != issued["customer_id"] or slot.starts_at_ms <= now_ms
                or any(i > index and payloads[i].get("slot_id") == issued["slot_id"] for i in ended)):
            raise LinkRejected("event messenger verification token was not found")
        scope_key, scope_id = "slot_id", slot.slot_id
    if link["platform"] != plat:
        raise LinkRejected("event messenger verification token belongs to another platform")
    if digest in consumed:
        raise LinkRejected("event messenger verification token was already consumed")
    if int(issued["expires_at_ms"]) <= now_ms:
        raise LinkRejected("event messenger verification token expired")
    key = (scope_id, str(issued["customer_id"]), plat)
    existing = channels(payloads).get(key)
    if existing is not None and existing != subject:
        raise LinkRejected("this booking is already verified to another messenger account")
    return {"step": "channel_verified", scope_key: scope_id, "customer_id": issued["customer_id"], "platform": plat,
        "external_subject": subject, "digest": digest, "marketing_consent": bool(link.get("marketing"))}


__all__ = ["PLATFORMS", "PREFIX", "LinkRejected", "channels", "consume", "extract_token", "issue", "issue_for_registration", "marketing_platforms"]
