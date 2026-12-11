"""External product connectors (port of clientplatform ``external_products``).

Pure: signed-webhook verification (HMAC-SHA256 over ``"<ts>." + body``, 300 s skew, 64 KB),
strict v1 event parsing, and connector lifecycle as ``business_admin@v1`` facts (``xp_*`` steps).
Connectors hold only a secret *reference*; the runtime resolves it (never stored in facts).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from application.business_flows.projection import stable_id

SIGNATURE_RE = re.compile(r"sha256=([0-9a-fA-F]{64})")
MAX_BODY_BYTES = 64 * 1024
MAX_CLOCK_SKEW_SECONDS = 300
MIN_SECRET_BYTES = 32
EVENT_TYPES = frozenset({"evidence", "lead_created", "lead_qualified", "order_paid", "refund_recorded"})
OBS_STATES = frozenset({"active", "retracted"})
OBS_QUALITY = frozenset({"source_asserted", "source_verified", "derived"})
FEEDBACK = frozenset({"useful", "incorrect", "wrong_customer", "revoked"})
SOURCES = frozenset(
    {"organic", "referral", "telegram", "vk", "max", "website", "yandex_direct", "partner", "manual_import", "unknown"}
)
_EVENT_KEYS = frozenset(
    {
        "version", "event_id", "type", "occurred_at", "customer_ref", "subject_ref", "related_event_id",
        "amount_minor", "currency", "acquisition", "observation", "metadata",
    }
)  # fmt: skip
_OBS_KEYS = frozenset(
    {
        "observation_key", "kind", "label", "observed_at", "provenance_ref", "revision", "state",
        "supersedes_external_event_id", "fresh_until", "quality", "limitations",
    }
)  # fmt: skip
_REF = re.compile(r"^(env|vault):[A-Za-z0-9_.\-]{1,120}$")


class SignatureError(ValueError):
    """Webhook authentication failed (stable reason code, never secret material)."""


@dataclass
class Connector:
    connector_id: str
    product_key: str
    display_name: str
    secret_ref: str
    status: str = "pending"  # pending | active | disabled
    bindings: dict[str, str] = field(default_factory=dict)  # customer_ref -> customer_id
    business_id: str = ""
    uiii_grant: dict[str, Any] | None = None
    uiii_revoked_keys: set[str] = field(default_factory=set)


@dataclass
class State:
    connectors: dict[str, Connector] = field(default_factory=dict)
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)  # receipt_id -> fact
    feedback: dict[str, str] = field(default_factory=dict)
    revoked_observations: set[tuple[str, str, str]] = field(default_factory=set)


def observation_scope(row: dict[str, Any]) -> tuple[str, str, str]:
    return (row["connector_id"], str(row.get("customer_ref") or ""), row["observation"]["observation_key"])


def observation_revoked(st: State, row: dict[str, Any]) -> bool:
    return observation_scope(row) in st.revoked_observations


def _observation_visible(st: State, row: dict[str, Any]) -> bool:
    return not observation_revoked(st, row) and st.feedback.get(row["receipt_id"]) not in {"incorrect", "wrong_customer"}


def replay(payloads: list[dict[str, Any]], *, business_id: str = "", discover: bool = False) -> State:
    st = State()
    for p in payloads:
        if not discover and str(p.get("business_id") or "") != business_id:
            continue
        step, cid = p.get("step"), str(p.get("connector_id") or "")
        c = st.connectors.get(cid)
        if step == "xp_provisioned":
            if c is not None and c.uiii_grant is not None:
                continue
            st.connectors[cid] = Connector(
                cid, p["product_key"], p["display_name"], p["secret_ref"],
                business_id=str(p.get("business_id") or ""),
            )
        elif step in ("xp_activated", "xp_disabled") and c:
            c.status = "active" if step == "xp_activated" else "disabled"
        elif step == "xp_bound" and c:
            c.bindings[p["customer_ref"]] = p["customer_id"]
        elif c and step == "xp_uiii_configured" and c.uiii_grant is None:
            c.uiii_grant = {**p["configuration"], "keys": {}, "customers": {}}
        elif c and c.uiii_grant is not None and step == "xp_uiii_key_added":
            if p["kid"] not in c.uiii_revoked_keys:
                c.uiii_grant["keys"].setdefault(p["kid"], p["public_key"])
        elif c and c.uiii_grant is not None and step == "xp_uiii_key_revoked":
            c.uiii_revoked_keys.add(p["kid"])
            c.uiii_grant["keys"].pop(p["kid"], None)
        elif c and c.uiii_grant is not None and step == "xp_uiii_rights":
            c.uiii_grant["customers"][p["customer_ref"]] = {
                "allowed": p["allowed"], "kinds": list(p["kinds"]), "revoked": [],
            }
        elif step == "xp_event":
            old = st.receipts.get(p["receipt_id"])
            if old is not None:
                if old.get("payload_fingerprint") != p.get("payload_fingerprint"):
                    raise ValueError("durable XP receipt fingerprint conflict")
                if any(old.get(key) != p.get(key) for key in (
                    "business_id", "connector_id", "customer_ref", "customer_id",
                    "external_event_id", "observation",
                )):
                    raise ValueError("durable XP receipt scope conflict")
                continue
            st.receipts[p["receipt_id"]] = p
        elif step == "xp_feedback" and p.get("receipt_id") in st.receipts:
            rid = p["receipt_id"]
            row = st.receipts[rid]
            if p["feedback"] == "revoked" and row.get("observation"):
                st.revoked_observations.add(observation_scope(row))
            if st.feedback.get(rid) != "revoked":
                st.feedback[rid] = p["feedback"]
    return st


def _get(st: State, connector_id: str) -> Connector:
    c = st.connectors.get(str(connector_id or "").strip())
    if c is None:
        raise ValueError("коннектор не найден")
    return c


def provision(
    st: State, *, product_key: str, display_name: str, secret_ref: str, business_id: str = ""
) -> dict[str, Any]:
    """Donor ``provision_external_product_connector``: pending connector with a secret reference only."""
    key = str(product_key or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", key):
        raise ValueError("product_key: латиница/цифры/_, 2..64")
    if not _REF.fullmatch(str(secret_ref or "")):
        raise ValueError("нужна ссылка на секрет env:NAME или vault:NAME — сам секрет в чат не передавайте")
    cid = stable_id("xp", business_id, key) if business_id else stable_id("xp", key)
    if cid in st.connectors and (st.connectors[cid].status != "disabled" or st.connectors[cid].uiii_grant is not None):
        raise ValueError("коннектор уже есть")
    name = " ".join(str(display_name or key).split())[:120]
    return {
        **({"business_id": business_id} if business_id else {}),
        "step": "xp_provisioned",
        "connector_id": cid,
        "product_key": key,
        "display_name": name,
        "secret_ref": secret_ref,
    }


def activate(st: State, connector_id: str, *, secret: str | None) -> dict[str, Any]:
    """Donor ``verify_and_activate_external_product_connector``: only with a resolvable ≥32-byte secret."""
    c = _get(st, connector_id)
    if secret is None:
        raise ValueError("секрет вебхука недоступен")
    if len(secret.encode("utf-8")) < MIN_SECRET_BYTES:
        raise ValueError("секрет вебхука должен быть не короче 32 байт")
    return {"step": "xp_activated", "connector_id": c.connector_id}


def bind(st: State, connector_id: str, *, customer_id: str, customer_ref: str) -> dict[str, Any]:
    """Donor ``bind_external_product_customer``: explicit server-side binding (webhook cannot set identity)."""
    c = _get(st, connector_id)
    ref, cust = str(customer_ref or "").strip()[:200], str(customer_id or "").strip()[:200]
    if not ref or not cust:
        raise ValueError("нужны customer_ref и customer_id")
    if c.bindings.get(ref) not in (None, cust):
        raise ValueError("customer_ref уже привязан к другому клиенту")
    return {"step": "xp_bound", "connector_id": c.connector_id, "customer_ref": ref, "customer_id": cust}


def disable(st: State, connector_id: str) -> dict[str, Any]:
    return {"step": "xp_disabled", "connector_id": _get(st, connector_id).connector_id}


def manage_uiii(st: State, *, tenant_id: str, op: str, parts: list[str]) -> tuple[str, dict[str, Any] | None]:
    """Canonical XP fact transitions; only public verification keys are accepted."""
    if not parts:
        raise ValueError("Укажите ID коннектора")
    c = _get(st, parts[0])
    if c.product_key != "uiii" or not c.business_id:
        raise ValueError("Требуется UIII-коннектор выбранного бизнеса")
    fact = {"connector_id": c.connector_id, "business_id": c.business_id}
    grant = c.uiii_grant
    if op == "xp_uiii_status":
        if grant is None:
            return "UIII: конфигурация сервера; /xp_uiii_config ID issuer audience controller purpose переключает на управление владельцем (без переноса прежних разрешений).", None
        keys = ", ".join(sorted(grant["keys"])[:20]) or "нет"
        allowed = sum(item["allowed"] for item in grant["customers"].values())
        return f"UIII: {c.status}; ключи: {keys}; разрешено клиентов: {allowed}; отозвано ключей: {len(c.uiii_revoked_keys)}", None
    if op == "xp_uiii_config":
        if grant is not None or len(parts) != 5 or any(not re.fullmatch(r"[A-Za-z0-9_.:/@-]{1,120}", v) for v in parts[1:]):
            raise ValueError("Нужна новая конфигурация: ID issuer audience controller purpose")
        configuration = dict(zip(("issuer", "audience", "controller_id", "purpose"), parts[1:], strict=True))
        configuration.update(tenant_id=tenant_id, business_id=c.business_id, connection_id=c.connector_id)
        return "UIII: управляемая конфигурация создана; доступ закрыт до добавления ключей и прав", {**fact, "step": "xp_uiii_configured", "configuration": configuration}
    if grant is None:
        raise ValueError("Сначала настройте /xp_uiii_config")
    if op in {"xp_uiii_key_add", "xp_uiii_key_revoke"}:
        if len(parts) != (3 if op.endswith("add") else 2) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", parts[1]):
            raise ValueError("ID kid [открытый Ed25519-ключ base64]")
        kid = parts[1]
        if op.endswith("revoke"):
            return "Ключ отозван", {**fact, "step": "xp_uiii_key_revoked", "kid": kid}
        try:
            key = base64.b64decode(parts[2], validate=True)
        except ValueError:
            raise ValueError("Неверный формат открытого ключа") from None
        if len(key) != 32 or kid in c.uiii_revoked_keys or grant["keys"].get(kid) not in (None, parts[2]):
            raise ValueError("Нужен новый kid и 32-байтный открытый ключ")
        return "Открытый ключ зарегистрирован", {**fact, "step": "xp_uiii_key_added", "kid": kid, "public_key": parts[2]}
    if op not in {"xp_uiii_allow", "xp_uiii_deny"} or len(parts) < 2 or not c.bindings.get(parts[1]):
        raise ValueError("Нужна привязка клиента: /xp_bind")
    allowed = op == "xp_uiii_allow"
    kinds = sorted(set(parts[2:]))
    if (allowed and (not kinds or len(kinds) > 32 or any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", k) for k in kinds))) or (not allowed and kinds):
        raise ValueError("Укажите разрешённые типы наблюдений либо только ID клиента для запрета")
    return "Права обновлены", {**fact, "step": "xp_uiii_rights", "customer_ref": parts[1],
                              "customer_id": c.bindings[parts[1]], "allowed": allowed, "kinds": kinds}


def record_feedback(st: State, receipt_id: str, feedback: str) -> dict[str, Any]:
    """Donor ``record_external_observation_feedback``: value-proof signal, never an identity mutation."""
    if receipt_id not in st.receipts:
        raise ValueError("квитанция не найдена")
    fb = str(feedback or "").strip().lower()
    if fb not in FEEDBACK:
        raise ValueError("оценка: useful | incorrect | wrong_customer | revoked")
    row = st.receipts[receipt_id]
    if fb == "revoked" and not row.get("observation"):
        raise ValueError("отзыв доступен только для аналитического сигнала")
    if row.get("observation") and observation_revoked(st, row) and fb != "revoked":
        raise ValueError("отозванный сигнал нельзя восстановить оценкой")
    return {"step": "xp_feedback", "receipt_id": receipt_id, "feedback": fb}


def value_snapshot(st: State, connector_id: str | None = None) -> dict[str, int]:
    """Donor ``get_external_observation_value_snapshot`` (accepted observations + feedback counts)."""
    rec = [r for r in st.receipts.values() if connector_id in (None, r["connector_id"])]
    obs = latest_observations(st, connector_id=connector_id)
    fb = [st.feedback[r["receipt_id"]] for r in rec if r["receipt_id"] in st.feedback]
    revoked = [r for r in obs if observation_revoked(st, r)
               or r["observation"]["state"] == "retracted"]
    return {
        "events": len(rec),
        "observations": len(obs),
        "active_observations": sum(_observation_visible(st, r) and r["observation"]["state"] != "retracted" for r in obs),
        "revoked_observations": len(revoked),
        "feedback_total": len(fb),
        "useful_feedback": fb.count("useful"),
        "incorrect_feedback": fb.count("incorrect"),
        "wrong_customer_feedback": fb.count("wrong_customer"),
    }


def verify_signature(*, secret: str, timestamp_header: str, signature_header: str, body: bytes, now: datetime) -> None:
    """Donor ``verify_external_product_signature`` (same order of checks and reason codes)."""
    key = str(secret or "").encode("utf-8")
    if len(key) < MIN_SECRET_BYTES:
        raise SignatureError("external_product_secret_invalid")
    raw_ts = str(timestamp_header or "").strip()
    try:
        ts = int(raw_ts.encode("ascii"))
    except (TypeError, ValueError):
        raise SignatureError("external_product_timestamp_invalid") from None
    if now.tzinfo is None:
        raise ValueError("signature verification clock must be timezone-aware")
    if abs(int(now.timestamp()) - ts) > MAX_CLOCK_SKEW_SECONDS:
        raise SignatureError("external_product_timestamp_expired")
    m = SIGNATURE_RE.fullmatch(str(signature_header or "").strip())
    if m is None:
        raise SignatureError("external_product_signature_invalid")
    if len(body) > MAX_BODY_BYTES:
        raise SignatureError("external_product_body_too_large")
    expected = hmac.new(key, raw_ts.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(m.group(1).lower(), expected):
        raise SignatureError("external_product_signature_invalid")


def _parse_occurred_at(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw or len(raw) > 80:
        raise ValueError("external product occurred_at is invalid")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("external product occurred_at is invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError("external product occurred_at must include a timezone")
    return parsed.astimezone(UTC).isoformat()


def _opt(v: Any) -> str | None:
    return None if v is None else str(v)


def _parse_observation(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("external product observation must be an object")
    if set(value) - _OBS_KEYS:
        raise ValueError("external product observation contains unsupported fields")
    lim = value.get("limitations", [])
    if not isinstance(lim, list) or any(not isinstance(x, str) for x in lim):
        raise ValueError("external product observation limitations must be strings")
    rev = value.get("revision", 1)
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
        raise ValueError("external product observation revision must be an integer")
    raw_state = value.get("state", "active")
    raw_quality = value.get("quality", "source_asserted")
    if not isinstance(raw_state, str) or not isinstance(raw_quality, str):
        raise ValueError("external product observation state/quality is invalid")
    state = raw_state.strip().lower()
    quality = raw_quality.strip().lower()
    if state not in OBS_STATES or quality not in OBS_QUALITY:
        raise ValueError("external product observation state/quality is invalid")
    for key, maximum in (("observation_key", 200), ("kind", 80), ("label", 160), ("provenance_ref", 300)):
        text = value.get(key)
        if not isinstance(text, str) or not text.strip() or len(text) > maximum or any(ord(c) < 32 for c in text):
            raise ValueError(f"external observation {key} is invalid")
    if len(lim) > 8 or any(len(x) > 200 for x in lim):
        raise ValueError("external observation limitations exceed bounds")
    observed = _parse_occurred_at(value.get("observed_at"))
    fresh = None if value.get("fresh_until") is None else _parse_occurred_at(value["fresh_until"])
    if fresh is not None and fresh < observed:
        raise ValueError("fresh_until precedes observation")
    return {
        "observation_key": str(value.get("observation_key") or ""),
        "kind": str(value.get("kind") or ""),
        "label": str(value.get("label") or ""),
        "observed_at": observed,
        "provenance_ref": str(value.get("provenance_ref") or ""),
        "revision": rev,
        "state": state,
        "supersedes_external_event_id": _opt(value.get("supersedes_external_event_id")),
        "fresh_until": fresh,
        "quality": quality,
        "limitations": list(lim),
    }


def _parse_money(payload: dict[str, Any], *, event_type: str) -> dict[str, Any] | None:
    has_a, has_c = "amount_minor" in payload, "currency" in payload
    if has_a != has_c:
        raise ValueError("external product money requires amount_minor and currency")
    if not has_a:
        return None
    amount = payload.get("amount_minor")
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError("external product amount_minor must be an integer")
    if event_type in ("order_paid", "refund_recorded") and amount < 0:
        raise ValueError(f"external product {event_type} amount must not be negative")
    return {"amount_minor": amount, "currency": str(payload.get("currency") or "")}


def _parse_acquisition(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"source", "source_key"}:
        raise ValueError("external product acquisition is invalid")
    src = str(value.get("source") or "").strip().lower()
    if src not in SOURCES:
        raise ValueError("external product acquisition is invalid")
    return {"source": src, "source_key": str(value.get("source_key") or "")}


def parse_event(body: bytes) -> dict[str, Any]:
    """Donor ``parse_external_product_event``: strict schema v1, unknown keys rejected."""
    if not body or len(body) > MAX_BODY_BYTES:
        raise ValueError("external product body must be 1..65536 bytes")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("external product body must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("external product body must be a JSON object")
    if set(payload) - _EVENT_KEYS:
        raise ValueError("external product body contains unsupported fields")
    if type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("external product event version must be 1")
    occurred = _parse_occurred_at(payload.get("occurred_at"))
    etype = str(payload.get("type") or "").strip()
    if etype not in EVENT_TYPES:
        raise ValueError("external product event type is invalid")
    meta = payload.get("metadata") or {}
    if not isinstance(meta, dict):
        raise ValueError("external product metadata must be an object")
    eid = str(payload.get("event_id") or "").strip()
    if not eid or len(eid) > 200:
        raise ValueError("external product event_id is invalid")
    return {
        "external_event_id": eid,
        "event_type": etype,
        "occurred_at": occurred,
        "customer_ref": _opt(payload.get("customer_ref")),
        "subject_ref": _opt(payload.get("subject_ref")),
        "related_event_id": _opt(payload.get("related_event_id")),
        "money": _parse_money(payload, event_type=etype),
        "acquisition": _parse_acquisition(payload.get("acquisition")),
        "observation": _parse_observation(payload.get("observation")),
        "metadata": meta,
    }


def authenticate(
    st: State, connector_id: str, *, secret: str | None, timestamp_header: str, signature_header: str, body: bytes,
    now: datetime,
) -> tuple[Connector, str]:  # fmt: skip
    """Donor ``authenticate_external_product_webhook``: active connector + verified bytes -> fingerprint."""
    c = st.connectors.get(str(connector_id or ""))
    if c is None or c.status != "active":
        raise SignatureError("external_product_connector_inactive")
    if secret is None:
        raise SignatureError("external_product_secret_unavailable")
    verify_signature(
        secret=secret, timestamp_header=timestamp_header, signature_header=signature_header, body=body, now=now
    )
    return c, hashlib.sha256(body).hexdigest()


def ingest_authenticated(st: State, c: Connector, event: dict[str, Any], *, fingerprint: str, received_at: str):
    """Donor ``ingest_authenticated_external_product_event``: idempotent per (connector, event_id).

    Returns (fact | None, receipt_id); a replay with a different payload is rejected.
    """
    rid = stable_id("xpr", f"{c.connector_id}:{event['external_event_id']}")
    old = st.receipts.get(rid)
    if old is not None:
        if old["payload_fingerprint"] != fingerprint:
            raise ValueError("external product event_id reused with a different payload")
        return None, rid
    customer = c.bindings.get(event["customer_ref"] or "", "")
    observation = event.get("observation")
    if observation:
        if (c.connector_id, str(event.get("customer_ref") or ""), observation["observation_key"]) in st.revoked_observations:
            raise ValueError("external observation revoked by owner")
        heads = latest_observations(st, customer_ref=event.get("customer_ref"), connector_id=c.connector_id)
        prior = next((r for r in heads if r["observation"]["observation_key"] == observation["observation_key"]), None)
        if prior:
            if observation["revision"] <= prior["observation"]["revision"]:
                raise ValueError("external observation revision must advance")
            if observation.get("supersedes_external_event_id") != prior["external_event_id"]:
                raise ValueError("external observation supersession mismatch")
        elif observation["revision"] != 1 or observation.get("supersedes_external_event_id"):
            raise ValueError("external observation initial revision must be 1")
    fact = {
        **({"business_id": c.business_id} if c.business_id else {}),
        "step": "xp_event", "receipt_id": rid, "connector_id": c.connector_id, "payload_fingerprint": fingerprint,
        "received_at": received_at, "customer_id": customer, **event,
    }  # fmt: skip
    return fact, rid


def ingest_webhook(
    st: State, connector_id: str, *, secret: str | None, timestamp_header: str, signature_header: str, body: bytes,
    now: datetime,
):  # fmt: skip
    """Donor ``ingest_external_product_webhook``: authenticate, parse, then ingest."""
    c, fp = authenticate(
        st, connector_id, secret=secret, timestamp_header=timestamp_header, signature_header=signature_header,
        body=body, now=now,
    )  # fmt: skip
    return ingest_authenticated(st, c, parse_event(body), fingerprint=fp, received_at=now.astimezone(UTC).isoformat())

def latest_observations(st: State, *, customer_id: str | None = None, customer_ref: str | None = None,
                        connector_id: str | None = None) -> list[dict[str, Any]]:
    """Newest revision per connector/customer/observation; tombstones remain visible."""
    heads: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in st.receipts.values():
        obs = row.get("observation")
        if not obs or (customer_id is not None and row.get("customer_id") != customer_id):
            continue
        if customer_ref is not None and row.get("customer_ref") != customer_ref:
            continue
        if connector_id is not None and row.get("connector_id") != connector_id:
            continue
        key = observation_scope(row)
        previous = heads.get(key)
        if previous and obs["revision"] == previous["observation"]["revision"] and row != previous:
            raise ValueError("conflicting observation revision")
        if previous is None or obs["revision"] > previous["observation"]["revision"]:
            heads[key] = row
    return sorted(heads.values(), key=lambda r: (r["observation"]["observed_at"], r["receipt_id"]))


def timeline_rows(st: State, *, customer_id: str) -> list[dict[str, Any]]:
    """Convert verified XP facts into the existing customer-timeline read model."""
    out = []
    for row in latest_observations(st, customer_id=customer_id):
        if not _observation_visible(st, row):
            continue
        obs = row["observation"]
        connector = st.connectors.get(row["connector_id"])
        if (connector is None or connector.status != "active"
                or connector.bindings.get(row.get("customer_ref") or "") != customer_id):
            continue
        out.append({
            "connector_name": connector.display_name,
            "observation_revision": obs["revision"],
            "observation_state": obs["state"],
            "observation_fresh_until": obs["fresh_until"],
            "metadata": {
                "external_observation_schema": "2026-09-20.v2",
                **{f"external_observation_{k}": obs[k] for k in (
                    "kind", "label", "observed_at", "provenance_ref", "quality", "limitations"
                )},
            },
        })
    return out


@dataclass(frozen=True)
class PriceObservation:
    product_variant: str
    region: str
    unit: str
    currency: str
    terms: str
    amount: Decimal
    observed_at: datetime
    evidence_ref: str
    provider: str
    stock: int | None = None

    def __post_init__(self):
        if not all((self.product_variant, self.region, self.unit, self.currency,
                    self.terms, self.evidence_ref, self.provider)):
            raise ValueError("comparison context and evidence required")
        if not isinstance(self.amount, Decimal) or not self.amount.is_finite() or self.amount < 0:
            raise ValueError("finite exact nonnegative amount required")
        if self.observed_at.tzinfo is None:
            raise ValueError("observation timezone required")
        if self.stock is not None and (type(self.stock) is not int or self.stock < 0):
            raise ValueError("unknown stock must be None, never a synthetic zero")

    def comparable_key(self):
        return (self.product_variant, self.region, self.unit, self.currency, self.terms)


def price_change(before: PriceObservation, after: PriceObservation, *, now: datetime, max_age_seconds: int):
    if now.tzinfo is None or max_age_seconds < 0:
        raise ValueError("invalid clock/freshness limit")
    if before.comparable_key() != after.comparable_key() or before.provider != after.provider:
        return {"status": "NOT_COMPARABLE", "delta": None}
    if after.observed_at <= before.observed_at or after.observed_at > now:
        return {"status": "INVALID_ORDER", "delta": None}
    if (now - after.observed_at).total_seconds() > max_age_seconds:
        return {"status": "STALE", "delta": None}
    from runtime.platform import amount_delta

    # Preserve the Decimal contract and use native integer arithmetic only for
    # exactly representable coefficients under the current decimal context.
    delta = after.amount - before.amount
    scale = min(before.amount.as_tuple().exponent, after.amount.as_tuple().exponent)
    if -18 <= scale <= 18:
        coefficients = [value.scaleb(-scale) for value in (before.amount, after.amount)]
        if all(value == value.to_integral_value() and 0 <= value <= 2**63 - 1 for value in coefficients):
            native = amount_delta(*(int(value) for value in coefficients))
            if native is not None:
                exact = Decimal(native).scaleb(scale)
                if exact != delta:
                    raise RuntimeError("UIII_PRICE_DELTA_PARITY_FAILURE")
                delta = exact
    return {
        "status": "OBSERVED_CHANGE",
        "delta": str(delta),
        "relative_change": None if before.amount == 0 else str(delta / before.amount),
        "evidence_refs": [before.evidence_ref, after.evidence_ref],
        "causal_claim": False,
    }
