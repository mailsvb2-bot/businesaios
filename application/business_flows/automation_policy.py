"""Owner automation policy: versioned draft -> approve -> effective -> revoke, plus a fail-closed check.

Port of clientplatform ``automation_policy`` (+ domain ``evaluate_automation_policy``), reduced to
what the Telegram owner flow uses. Facts live in ``business_admin@v1`` next to approvals; a
check that needs approval produces the existing ``approval_requested`` fact. Nothing executes here.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows import admin as ad
from application.business_flows.projection import stable_id

DAY_MS = 86_400_000
MONEY_ACTIONS = frozenset({"ads", "discount", "refund", "payment"})


@dataclass(frozen=True)
class Spec:
    allowed: tuple[str, ...]
    forbidden: tuple[str, ...] = ()
    channels: tuple[str, ...] = ()
    max_minor: dict[str, int] = field(default_factory=dict)
    approval_required: tuple[str, ...] = ()
    days: int = 30


@dataclass
class Policy:
    version: int
    spec: Spec
    created_ms: int
    status: str = "draft"
    approved_ms: int = 0

    def effective(self, now_ms: int) -> bool:
        return self.status == "approved" and now_ms <= self.approved_ms + self.spec.days * DAY_MS


def _csv(v: str) -> tuple[str, ...]:
    return tuple(sorted({x.strip().casefold() for x in v.split(",") if x.strip()}))


def parse_spec(arg: str) -> Spec:
    """``allow=post,remind | deny=ads | channels=telegram | max=ads:5000 | approve=ads | days=30``."""
    kv: dict[str, str] = {}
    for part in str(arg or "").split("|"):
        k, sep, v = part.partition("=")
        if sep:
            kv[k.strip().casefold()] = v.strip()
    allowed = _csv(kv.get("allow", ""))
    if not allowed:
        raise ValueError("нужно allow=действия")
    max_minor: dict[str, int] = {}
    for item in _csv(kv.get("max", "")):
        act, _, rub = item.partition(":")
        max_minor[act] = ad.parse_money(rub)[0]
    days = int(kv.get("days", "30"))
    if not 1 <= days <= 365:
        raise ValueError("days 1..365")
    deny = _csv(kv.get("deny", ""))
    if set(allowed) & set(deny):
        raise ValueError("действие одновременно разрешено и запрещено")
    return Spec(allowed, deny, _csv(kv.get("channels", "")), max_minor, _csv(kv.get("approve", "")), days)


def replay(payloads: list[dict[str, Any]]) -> list[Policy]:
    out: list[Policy] = []
    for p in payloads:
        step = p.get("step")
        if step == "policy_drafted" and int(p["version"]) == len(out) + 1:
            s = p["spec"]
            spec = Spec(
                tuple(s["allowed"]),
                tuple(s["forbidden"]),
                tuple(s["channels"]),
                dict(s["max_minor"]),
                tuple(s["approval_required"]),
                int(s["days"]),
            )
            out.append(Policy(int(p["version"]), spec, int(p["at_ms"])))
        elif step == "policy_approved" and 0 < int(p["version"]) <= len(out):
            for o in out:
                if o.status == "approved":
                    o.status = "superseded"
            pol = out[int(p["version"]) - 1]
            pol.status, pol.approved_ms = "approved", int(p["at_ms"])
        elif step == "policy_revoked" and 0 < int(p["version"]) <= len(out):
            out[int(p["version"]) - 1].status = "revoked"
    return out


def draft(policies: list[Policy], arg: str, *, now_ms: int) -> dict[str, Any]:
    s = parse_spec(arg)
    spec = {
        "allowed": list(s.allowed),
        "forbidden": list(s.forbidden),
        "channels": list(s.channels),
        "max_minor": s.max_minor,
        "approval_required": list(s.approval_required),
        "days": s.days,
    }
    return {"step": "policy_drafted", "version": len(policies) + 1, "spec": spec, "at_ms": now_ms}


def latest(policies: list[Policy]) -> Policy | None:
    return policies[-1] if policies else None


def effective(policies: list[Policy], *, now_ms: int) -> Policy | None:
    return next((p for p in reversed(policies) if p.effective(now_ms)), None)


def approve(policies: list[Policy], *, now_ms: int) -> dict[str, Any]:
    p = latest(policies)
    if p is None or p.status != "draft":
        raise ValueError("нет черновика политики")
    return {"step": "policy_approved", "version": p.version, "at_ms": now_ms}


def revoke(policies: list[Policy], *, now_ms: int) -> dict[str, Any]:
    p = effective(policies, now_ms=now_ms)
    if p is None:
        raise ValueError("нет действующей политики")
    return {"step": "policy_revoked", "version": p.version, "at_ms": now_ms}


def check(
    policies: list[Policy],
    action: str,
    *,
    channel: str = "",
    amount_minor: int = 0,
    now_ms: int,
    timezone_name: str = "Europe/Moscow",
) -> tuple[str, list[str]]:
    """-> ("allow" | "needs_approval" | "deny", reasons). Fail-closed: no policy => deny."""
    p = effective(policies, now_ms=now_ms)
    action, channel = action.casefold(), channel.casefold()
    if p is None:
        return "deny", ["нет действующей политики"]
    s, deny, need = p.spec, [], []
    if action in s.forbidden:
        deny.append("действие запрещено")
    if action not in s.allowed:
        deny.append("действие не разрешено")
    if s.channels and channel not in s.channels:
        deny.append(f"канал {channel or '—'} не разрешён")
    if action in MONEY_ACTIONS or amount_minor:
        cap = s.max_minor.get(action)
        if cap is None:
            deny.append("для денежного действия нет лимита")
        elif amount_minor > cap:
            deny.append(f"сумма выше лимита {ad.money(cap, 'RUB')}")
        need.append("денежное действие")
    scope = SCOPES.get(action)
    if scope is not None:
        if channel and channel not in scope["channels"]:
            deny.append(f"канал {channel} вне области действия {action}")
        if scope.get("quiet") and in_quiet_hours(now_ms, timezone_name):
            deny.append("тихие часы 22:00–08:00 по времени бизнеса")
    if action in s.approval_required:
        need.append("требует подтверждения по политике")
    if deny:
        return "deny", deny
    return ("needs_approval", need) if need else ("allow", ["в рамках политики"])


# Action scopes (donor _event_action_scope / _growth_action_scope): followups to opted-in
# prospects only in owner-approved channels and never in quiet hours; growth is read-only.
SCOPES: dict[str, dict[str, Any]] = {
    "followup": {"channels": ("telegram", "max", "vk", "email"), "audience": "prospect_opted_in", "quiet": True},
    "growth": {"channels": ("internal",), "audience": "business_owner", "quiet": False},
}


def in_quiet_hours(now_ms: int, timezone_name: str) -> bool:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    hour = datetime.fromtimestamp(now_ms / 1000, UTC).astimezone(ZoneInfo(timezone_name or "UTC")).hour
    return hour >= 22 or hour < 8


def authorize(approvals: dict[str, Any], approval_id: str, *, title: str, amount_minor: int) -> None:
    """Executor-side binding check (donor get_automation_action_authorization): the approval must be
    approved and bound to exactly this action title and amount, otherwise raise."""
    ap_ = approvals.get(approval_id)
    if ap_ is None or ap_.status != "approved":
        raise PermissionError("нет одобрения")
    if ap_.title != title or int(ap_.amount_minor) != int(amount_minor):
        raise PermissionError("одобрение выдано на другое действие или сумму")


def approval_for(action: str, channel: str, amount_minor: int, *, version: int, now_ms: int) -> dict[str, Any]:
    ref = stable_id("polchk", str(version), action, channel, str(amount_minor), str(now_ms // DAY_MS))
    return ad.request_approval(f"Автоматизация: {action} ({channel or '—'})", amount_minor, "RUB", source_ref=ref)


def render(policies: list[Policy], *, now_ms: int) -> str:
    p, eff = latest(policies), effective(policies, now_ms=now_ms)
    if p is None:
        return "📜 Политики автоматизации нет. /policy_draft allow=post,remind | max=ads:5000 | approve=ads | days=30"

    def fmt(x: Policy) -> str:
        s = x.spec
        lim = ", ".join(f"{k}≤{ad.money(v, 'RUB')}" for k, v in sorted(s.max_minor.items())) or "—"
        return (
            f"v{x.version} ({x.status}): разрешено {', '.join(s.allowed)}; запрещено {', '.join(s.forbidden) or '—'}; "
            f"каналы {', '.join(s.channels) or 'любые'}; лимиты {lim}; подтверждение {', '.join(s.approval_required) or '—'}; {s.days} дн."
        )

    head = "📜 Политика автоматизации\n" + (
        f"Действует: {fmt(eff)}" if eff else "Действующей политики нет — всё запрещено."
    )
    return head + (f"\nПоследняя версия: {fmt(p)}" if p is not eff else "")


class SpendInvariantViolation(RuntimeError):
    pass


def ts(value: datetime | str | None = None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return parsed.astimezone(UTC)


def _sha(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


# A single CAS record per tenant/business; these are authorization limits, never bank balances.
_BUDGET_LIMITS = ("daily", "weekly", "monthly", "total")


def _budget_keys(scope):
    return ("BUSINESS:", *((f"DIRECTION:{scope.direction_id}",) if scope.direction_id else ()),
            *((f"OFFERING:{scope.offering_id}",) if scope.offering_id else ()))


def budget_scope(event_store, tenant_id, business_id, selection):
    from application.business_flows import catalog, projection
    from contracts.product_contract import CommercialScope

    kind, _, identity = str(selection).partition(":")
    if kind not in {"BUSINESS", "DIRECTION", "OFFERING"} or (kind == "BUSINESS") != (not identity):
        raise ValueError("advertising_budget_scope_required")
    scope = CommercialScope(tenant_id, business_id, kind, direction_id=identity if kind == "DIRECTION" else None,
                            offering_id=identity if kind == "OFFERING" else None)
    return catalog.resolve_commercial_scope(catalog.replay(projection.flow_payloads(event_store, tenant_id=tenant_id,
        event_type="business_admin@v1", business_id=business_id)), scope)[0]


def budget_state(event_store, tenant_id, business_id):
    from core.llm.budget import has_durable_budget_store

    if not business_id or not has_durable_budget_store(event_store):
        raise SpendInvariantViolation("advertising_budget_durable_store_required")
    key = "advertising_budget:v1:" + _sha([business_id])
    raw = event_store.get_setting(tenant_id=tenant_id, key=key)
    state = json.loads(json.dumps(raw)) if raw is not None else {"revision": 0, "policies": {}, "reservations": {}}
    if not isinstance(state, dict) or type(state.get("revision")) is not int or any(
            not isinstance(state.get(k), dict) for k in ("policies", "reservations")):
        raise SpendInvariantViolation("advertising_budget_state_invalid")
    return key, raw, state


def update_budget(event_store, scope, revision, change):
    key, raw, state = budget_state(event_store, scope.tenant_id, scope.business_id)
    if type(revision) is not int or revision != state["revision"]:
        raise SpendInvariantViolation("advertising_budget_revision_changed")
    result = change(state)
    state["revision"] += 1
    if not event_store.compare_and_set_setting(tenant_id=scope.tenant_id, key=key, expected=raw, value=state):
        raise SpendInvariantViolation("advertising_budget_revision_changed")
    return {"revision": state["revision"], **result}


def set_budget_policy(event_store, scope, *, revision, currency, limits, timezone, emergency_stop):
    from core.finance.money import minor_unit_exponent

    minor_unit_exponent(currency)
    ZoneInfo(timezone)
    if currency != currency.upper() or set(limits) != set(_BUDGET_LIMITS) or not any(v is not None for v in limits.values()) or any(
            v is not None and (type(v) is not int or not 0 <= v <= 10**12) for v in limits.values()) or type(emergency_stop) is not bool:
        raise ValueError("advertising_budget_limits_invalid")
    def change(state):
        policies, key = state["policies"], _budget_keys(scope)[-1]
        if key != "BUSINESS:" and "BUSINESS:" not in policies:
            raise SpendInvariantViolation("advertising_business_budget_required")
        if any((p["currency"], p["timezone"]) != (currency, timezone) for p in policies.values()):
            raise SpendInvariantViolation("advertising_budget_currency_or_timezone_mismatch")
        old = policies.get(key)
        new = policies[key] = {"currency": currency, "limits": limits, "timezone": timezone, "emergency_stop": emergency_stop,
                               "version": (old or {}).get("version", 0) + 1}
        return {"old": old, "new": new}
    return update_budget(event_store, scope, revision, change)


def _held(state, key):
    return sum(r["amount_minor"] for r in state["reservations"].values() if key in r["keys"] and r["status"] != "released")


def _check_budget(state, keys, currency, additional):
    if "BUSINESS:" not in state["policies"]:
        raise SpendInvariantViolation("advertising_business_budget_required")
    for key in keys:
        if key in state["policies"]:
            p = state["policies"][key]
            if p["emergency_stop"] or p["currency"] != currency or any(
                    cap is not None and _held(state, key) + additional > cap for cap in p["limits"].values()):
                raise SpendInvariantViolation("advertising_budget_exceeded_or_stopped")


def budget_view(event_store, tenant_id, business_id):
    _, _, state = budget_state(event_store, tenant_id, business_id)
    return {**state, "policies": {k: {**v, "held_minor": _held(state, k)} for k, v in state["policies"].items()},
            "confirmed_expenses_minor": None, "available_minor": None, "provider_spending_enabled": False}


def hold_budget(event_store, scope, *, revision, reservation_id, amount_minor, currency, now):
    """Atomic internal admission on every ancestor; unresolved holds carry across period boundaries."""
    if type(amount_minor) is not int or amount_minor <= 0 or not isinstance(reservation_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", reservation_id):
        raise ValueError("advertising_budget_reservation_invalid")
    def change(state):
        reservations, keys = state["reservations"], _budget_keys(scope)
        if len(reservations) >= 5000 or reservation_id in reservations:
            raise SpendInvariantViolation("advertising_budget_reservation_exists")
        _check_budget(state, keys, currency, amount_minor)
        receipt = reservations[reservation_id] = {"keys": list(keys), "currency": currency, "amount_minor": amount_minor,
                                                  "at": ts(now).isoformat(), "status": "held"}
        return {"reservation": receipt}
    return update_budget(event_store, scope, revision, change)


def transition_budget_hold(event_store, scope, *, revision, reservation_id, status):
    """Only unattempted holds may release; marking unknown is the pre-effect one-shot claim."""
    if status not in {"unknown", "released"}:
        raise ValueError("advertising_budget_transition_invalid")
    def change(state):
        receipt = state["reservations"].get(reservation_id)
        if not receipt or receipt["status"] != "held" or (receipt["keys"] != list(_budget_keys(scope)) and not (status == "released" and scope.scope_type == "BUSINESS")):
            raise SpendInvariantViolation("advertising_budget_reservation_not_releasable")
        if status == "unknown":
            _check_budget(state, receipt["keys"], receipt["currency"], 0)
        receipt["status"] = status
        return {"reservation": receipt}
    return update_budget(event_store, scope, revision, change)
