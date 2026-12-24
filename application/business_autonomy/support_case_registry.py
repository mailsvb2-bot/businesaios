"""Phase-18 support cases on the canonical Business Event Spine.

This is a product read/write projection, not a second support database or a
new decision core. All mutations use the shared ontology/idempotency writer.
The queue is deliberately tenant+business scoped; platform-wide delegation
requires a separately audited access capability before it can be enabled.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from application.business_autonomy.support_case_contract import (
    SupportCase,
    SupportCaseCategory,
    SupportCaseStatus,
    normalize_support_case_id,
    normalize_support_category,
    normalize_support_summary,
)
from application.ontology import EventFactLifecycleWriter
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from reliability.idempotency_scope import hash_scope_seed

_CREATED = "support_case.created"
_CLAIMED = "support_case.claimed"
_RELEASED = "support_case.released"
_RESOLVED = "support_case.resolved"
_REQUEUED = "support_case.migration_requeued"
_TYPES = frozenset({_CREATED, _CLAIMED, _RELEASED, _RESOLVED, _REQUEUED})
_KEY = re.compile(r"^[a-zA-Z0-9:_-]{1,128}$")


def _required(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 256:
        raise ValueError(f"{label}_required")
    return value.strip()


def _key(value: object) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError("support_case_idempotency_key_invalid")
    return value


def _scoped_key(*, tenant_id: str, business_id: str, case_id: str,
                actor_id: str, raw_key: str) -> str:
    """Bind the client operation key to its own case/actor/business.

    The canonical idempotency store indexes a tenant + namespace + operation +
    *key* independently of semantic scope, rejecting accidental key reuse.
    Two distinct businesses must therefore have distinct effective keys even
    when clients both submit "new-case" or "claim-1". The shared canonical
    idempotency owner still performs the actual reservation and validation.
    """
    return hash_scope_seed(
        "support_case", tenant_id, business_id, case_id, actor_id, raw_key,
    )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def support_case_payload(case: SupportCase, *, revision: int) -> dict[str, object]:
    data = asdict(case)
    data["category"] = case.category.value
    data["status"] = case.status.value
    data["revision"] = revision
    return data


class SupportCaseRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: Any) -> None:
        self._events = event_store
        self._writer = EventFactLifecycleWriter(
            event_store=event_store, idempotency_store=idempotency_store,
            namespace="support_case", source="support_case_registry",
            id_prefix="support-case",
        )

    def _history(self, *, tenant_id: str, business_id: str, case_id: str | None = None):
        tenant_id = _required(tenant_id, "tenant_id")
        business_id = _required(business_id, "business_id")
        rows = []
        for raw in self._events.iter_events(
            tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE,
            after_append_seq=0,
        ):
            if raw.get("source") != "support_case_registry":
                continue
            fact = raw.get("payload") or {}
            if not isinstance(fact, dict) or fact.get("business_id") != business_id or fact.get("fact_type") not in _TYPES:
                continue
            if case_id is not None and fact.get("entity_id") != case_id:
                continue
            payload = fact.get("payload")
            if not isinstance(payload, dict):
                raise RuntimeError("support_case_durable_payload_invalid")
            rows.append((str(fact.get("entity_id") or ""), str(fact["fact_type"]), payload, int(fact.get("event_time_ms") or 0), int(raw.get("append_seq") or 0)))
        if any(row[4] <= 0 for row in rows) or len({row[4] for row in rows}) != len(rows):
            raise RuntimeError("support_case_durable_append_sequence_invalid")
        rows.sort(key=lambda row: row[4])
        return rows

    @staticmethod
    def _replay(case_id: str, rows):
        if not rows or rows[0][1] != _CREATED:
            raise KeyError("support_case_not_found")
        first = rows[0][2]
        case = SupportCase(
            id=case_id, tenant_id=_required(first["tenant_id"], "tenant_id"),
            business_id=_required(first["business_id"], "business_id"),
            category=SupportCaseCategory(first["category"]),
            summary=normalize_support_summary(first["summary"]),
            status=SupportCaseStatus.OPEN,
            created_by_member_id=_required(first["created_by_member_id"], "created_by_member_id"),
            claimed_by_operator_user_id=None,
            created_at=str(first["created_at"]), updated_at=str(first["created_at"]),
            claimed_at=None, resolved_at=None,
        )
        for _, kind, data, _, _ in rows[1:]:
            from dataclasses import replace
            if kind == _CLAIMED and case.status is SupportCaseStatus.OPEN:
                case = replace(case, status=SupportCaseStatus.CLAIMED,
                    claimed_by_operator_user_id=str(data["operator_id"]),
                    claimed_at=str(data["occurred_at"]), updated_at=str(data["occurred_at"]))
            elif kind in {_RELEASED, _REQUEUED} and case.status is SupportCaseStatus.CLAIMED and case.claimed_by_operator_user_id == data.get("operator_id"):
                case = replace(case, status=SupportCaseStatus.OPEN,
                    claimed_by_operator_user_id=None, claimed_at=None, updated_at=str(data["occurred_at"]))
            elif kind == _RESOLVED and case.status is SupportCaseStatus.CLAIMED and case.claimed_by_operator_user_id == data.get("operator_id"):
                case = replace(case, status=SupportCaseStatus.RESOLVED,
                    resolved_at=str(data["occurred_at"]), updated_at=str(data["occurred_at"]))
            else:
                raise RuntimeError("support_case_durable_transition_invalid")
        return case, len(rows)

    @classmethod
    def plan_clientplatform_import(cls, *, rows, tenant_id, business_id, source_business_id, event_store=None):
        """Map attributable historical queue events, not legacy credentials or diagnostic grants.

        The existing offline donor importer appends the preflighted facts. A
        claimed donor case is explicitly requeued because the former operator
        identity does not authorize anything in the receiving product.
        """
        imported, pending, skipped = [], [], {}
        if "clientplatform_support_cases" not in rows:
            return [], [], {}
        cases = rows["clientplatform_support_cases"]
        if cases and not business_id:
            return [], [], {"clientplatform_support_cases:verified_target_required": len(cases)}
        member_ids = {str(r["id"]) for r in rows.get("business_members", ())
                      if r.get("business_id") == source_business_id}
        audit_by_case = {}
        for row in rows.get("clientplatform_support_case_audit_events", ()):
            audit_by_case.setdefault(row["case_id"], []).append(row)
        live = {}
        if event_store is not None:
            for event in event_store.iter_events(tenant_id=tenant_id, start_ms=0,
                    event_type=BUSINESS_FACT_EVENT_TYPE, after_append_seq=0):
                envelope = event.get("payload") or {}
                if event.get("source") == "support_case_registry" and envelope.get("fact_type") in _TYPES:
                    live.setdefault(envelope["entity_id"], []).append(event)
        expected_ids = set()
        for row in cases:
            try:
                case_id = normalize_support_case_id(row["id"])
                history = audit_by_case[row["id"]]
                if len({r["id"] for r in history}) != len(history) or not history:
                    raise ValueError("duplicate or empty legacy audit")
                member = str(row["created_by_member_id"])
                if row["business_id"] != source_business_id or member not in member_ids:
                    raise ValueError("unverified source owner")
                drafts = []
                state = claims = claim_stamp = resolved_stamp = None
                last_ms = 0

                def emit(kind, audit_id, actor, stamp, body, *, case_id):
                    assert_ts = datetime.fromisoformat(stamp)
                    if assert_ts.tzinfo is None:
                        raise ValueError("missing timezone")
                    ms = int(assert_ts.timestamp() * 1000)
                    fact_id = "support-case-import:" + str(uuid5(NAMESPACE_URL,
                        f"{tenant_id}:{source_business_id}:{case_id}:{audit_id}"))
                    body.update(import_source="clientplatform" if kind != _REQUEUED else "migration")
                    return EventFactLifecycleWriter.plan_event(fact_id=fact_id, tenant_id=tenant_id, business_id=business_id,
                        entity_id=case_id, occurred_at_ms=ms, observed_at_ms=ms,
                        fact_type=kind, source="support_case_registry", payload=body,
                        event_metadata={"actor_id": actor, "provenance": {"source_business_id": source_business_id,
                            "source_case_id": case_id, "source_audit_id": audit_id if kind != _REQUEUED else None}})

                for index, audit in enumerate(history):
                    action, stamp = audit["event_type"], audit["created_at"]
                    donor_actor = str(audit["actor_ref"])
                    if audit["business_id"] != source_business_id:
                        raise ValueError("cross-business audit")
                    actor = "clientplatform:" + audit["actor_kind"] + ":" + donor_actor
                    if action == "created" and index == 0 and donor_actor == member and audit["actor_kind"] == "tenant_member":
                        if stamp != row["created_at"]:
                            raise ValueError("create timestamp differs")
                        kind, state = _CREATED, "open"
                        body = dict(tenant_id=tenant_id, business_id=business_id, category=normalize_support_category(row["category"]).value,
                                    summary=normalize_support_summary(row["summary"]), created_by_member_id=actor, created_at=stamp)
                    elif audit["actor_kind"] == "platform_operator" and donor_actor.isdecimal() and int(donor_actor) > 0:
                        if action == "claimed" and state == "open":
                            kind, state, claims, claim_stamp = _CLAIMED, "claimed", donor_actor, stamp
                        elif action == "released" and state == "claimed" and claims == donor_actor:
                            kind, state, claims, claim_stamp = _RELEASED, "open", None, None
                        elif action == "resolved" and state == "claimed" and claims == donor_actor:
                            kind, state, resolved_stamp = _RESOLVED, "resolved", stamp
                        else:
                            raise ValueError("invalid legacy transition")
                        body = dict(operator_id=actor, expected_revision=index, occurred_at=stamp)
                    else:
                        raise ValueError("invalid legacy audit actor")
                    if json.loads(audit["detail"]) != {"category": row["category"], "status": state}:
                        raise ValueError("legacy audit detail differs")
                    draft = emit(kind, normalize_support_case_id(audit["id"]), actor, stamp, body, case_id=case_id)
                    if draft["timestamp_ms"] < last_ms:
                        raise ValueError("invalid legacy audit chronology")
                    last_ms = draft["timestamp_ms"]
                    drafts.append(draft)
                claim_id = None if row["claimed_by_operator_user_id"] is None else str(row["claimed_by_operator_user_id"])
                if last_ms > int(datetime.now(UTC).timestamp() * 1000):
                    raise ValueError("legacy case timestamp is in the future")
                if (state, claims, claim_stamp, resolved_stamp, stamp) != (
                    row["status"], claim_id, row["claimed_at"], row["resolved_at"], row["updated_at"]):
                    raise ValueError("legacy case snapshot differs")
            except (KeyError, ValueError, TypeError, AttributeError):
                skipped["clientplatform_support_cases:unverified_history"] = skipped.get("clientplatform_support_cases:unverified_history", 0) + 1
                continue
            existing = live.get(case_id, [])
            if state == "claimed":
                previous = next((e for e in existing if (e.get("payload") or {}).get("fact_type") == _REQUEUED), None)
                requeued_at = previous["payload"]["payload"]["occurred_at"] if previous else _now()
                actor = "clientplatform:platform_operator:" + claims
                drafts.append(emit(_REQUEUED, "handoff", "clientplatform:migration", requeued_at,
                                   dict(operator_id=actor, expected_revision=len(drafts), occurred_at=requeued_at), case_id=case_id))
            # The entire previously imported prefix must still match. Never
            # rebind imported data or overwrite native cases/changes.
            for index, event in enumerate(existing[:len(drafts)]):
                if any(event.get(k) != v for k, v in drafts[index].items()):
                    raise ValueError("support_case_donor_import_conflict")
            if len(existing) > len(drafts) and any((e["payload"]["payload"]).get("import_source") for e in existing[len(drafts):]):
                raise ValueError("support_case_donor_import_conflict")
            ids = {d["event_id"] for d in drafts}
            if expected_ids & ids:
                raise ValueError("support_case_donor_import_duplicate")
            expected_ids.update(ids)
            imported.extend(drafts)
            pending.extend(drafts[len(existing):])
        for events in live.values():
            for event in events:
                provenance = event["payload"].get("provenance") or {}
                if provenance.get("source_business_id") == source_business_id and event["event_id"] not in expected_ids:
                    raise ValueError("support_case_donor_import_conflict")
        return imported, pending, skipped

    def get(self, *, tenant_id: str, business_id: str, case_id: str):
        case_id = normalize_support_case_id(case_id)
        rows = self._history(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
        case, revision = self._replay(case_id, rows)
        if case.tenant_id != tenant_id or case.business_id != business_id:
            raise KeyError("support_case_not_found")
        return support_case_payload(case, revision=revision)

    def list(self, *, tenant_id: str, business_id: str, limit: int = 50,
             active_only: bool = False) -> list[dict[str, object]]:
        """Owner history is newest-first; operator work queue is oldest-first.

        Filter closed cases before applying limit so resolved history cannot
        exhaust the operator's page of pending work.
        """
        if type(active_only) is not bool:
            raise ValueError("support_case_active_only_invalid")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("support_case_limit_invalid")
        grouped: dict[str, list] = {}
        for row in self._history(tenant_id=tenant_id, business_id=business_id):
            grouped.setdefault(row[0], []).append(row)
        cases = []
        for case_id, rows in grouped.items():
            case, revision = self._replay(case_id, rows)
            if case.tenant_id != tenant_id or case.business_id != business_id:
                raise RuntimeError("support_case_durable_scope_invalid")
            cases.append(support_case_payload(case, revision=revision))
        if active_only:
            cases = [case for case in cases if case["status"] in {
                SupportCaseStatus.OPEN.value, SupportCaseStatus.CLAIMED.value,
            }]
        cases.sort(
            key=lambda case: (str(case["created_at"]), str(case["id"])),
            reverse=not active_only,
        )
        return cases[:limit]

    def history(self, *, tenant_id: str, business_id: str, case_id: str,
                limit: int = 50) -> dict[str, object]:
        """Owner-visible, immutable case journey from the canonical Event Spine.

        Do not project idempotency keys, raw event envelopes, operator identity,
        or future privileged support-access evidence into the owner interface.
        Read the case first to fail closed if scope or replay is invalid.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("support_case_limit_invalid")
        case_id = normalize_support_case_id(case_id)
        current = self.get(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
        rows = self._history(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
        actions = {
            _CREATED: ("created", "open"),
            _CLAIMED: ("claimed", "claimed"),
            _RELEASED: ("released", "open"),
            _REQUEUED: ("migration_requeued", "open"),
            _RESOLVED: ("resolved", "resolved"),
        }
        entries = []
        for revision, (_, kind, data, _, _) in enumerate(rows, start=1):
            action, status = actions[kind]
            when = data.get("created_at") if kind == _CREATED else data.get("occurred_at")
            if not isinstance(when, str) or not when:
                raise RuntimeError("support_case_durable_timestamp_invalid")
            entries.append({
                "revision": revision,
                "action": action,
                "status": status,
                "occurred_at": when,
                **({"source": data["import_source"]} if "import_source" in data else {}),
            })
        if len(entries) != current["revision"]:
            raise RuntimeError("support_case_durable_revision_invalid")
        return {
            "case_id": case_id,
            "revision": current["revision"],
            "total": len(entries),
            "truncated": len(entries) > limit,
            "entries": entries[-limit:],
        }

    def create(self, *, tenant_id: str, business_id: str, actor_id: str,
               category: SupportCaseCategory | str, summary: str, idempotency_key: str):
        tenant_id, business_id, actor_id = (
            _required(tenant_id, "tenant_id"),
            _required(business_id, "business_id"),
            _required(actor_id, "actor_id"),
        )
        key = _key(idempotency_key)
        category = normalize_support_category(category)
        summary = normalize_support_summary(summary)
        case_id = str(uuid5(NAMESPACE_URL, f"businessaios:support-case:{tenant_id}:{business_id}:{actor_id}:{key}"))
        scoped_key = _scoped_key(
            tenant_id=tenant_id, business_id=business_id, case_id=case_id,
            actor_id=actor_id, raw_key=key,
        )
        try:
            existing = self.get(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
        except KeyError:
            existing = None
        if existing is not None:
            if (existing["category"], existing["summary"], existing["created_by_member_id"]) != (
                category.value, summary, actor_id,
            ):
                raise RuntimeError("support_case_idempotency_conflict")
            durable = self._writer.find_existing_for_key(
                tenant_id=tenant_id, business_id=business_id, entity_id=case_id,
                operation="create", idempotency_key=scoped_key, fact_type=_CREATED,
                event_metadata={"actor_id": actor_id},
            )
            if durable is None:
                raise RuntimeError("support_case_idempotency_conflict")
            return existing
        timestamp = _now()
        payload = {
            "tenant_id": tenant_id, "business_id": business_id,
            "category": category.value, "summary": summary,
            "created_by_member_id": actor_id, "created_at": timestamp,
        }
        self._writer.append_once(
            tenant_id=tenant_id, business_id=business_id, entity_id=case_id,
            operation="create", idempotency_key=scoped_key,
            fact_type=_CREATED, payload=payload,
            occurred_at_ms=int(datetime.fromisoformat(timestamp).timestamp() * 1000),
            event_metadata={"actor_id": actor_id},
        )
        return self.get(tenant_id=tenant_id, business_id=business_id, case_id=case_id)

    def transition(self, *, tenant_id: str, business_id: str, case_id: str,
                   operator_id: str, action: str, expected_revision: int,
                   idempotency_key: str):
        tenant_id, business_id = _required(tenant_id, "tenant_id"), _required(business_id, "business_id")
        operator_id, key = _required(operator_id, "operator_id"), _key(idempotency_key)
        case_id = normalize_support_case_id(case_id)
        if action not in {"claim", "release", "resolve"}:
            raise ValueError("support_case_action_invalid")
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("support_case_revision_invalid")
        fact_type = {"claim": _CLAIMED, "release": _RELEASED, "resolve": _RESOLVED}[action]
        scoped_key = _scoped_key(
            tenant_id=tenant_id, business_id=business_id, case_id=case_id,
            actor_id=operator_id, raw_key=key,
        )
        replay = self._writer.find_existing_for_key(
            tenant_id=tenant_id, business_id=business_id, entity_id=case_id,
            operation=action, idempotency_key=scoped_key, fact_type=fact_type,
            event_metadata={"actor_id": operator_id},
        )
        if replay is not None:
            prior = dict((replay.get("payload") or {}).get("payload") or {})
            if prior.get("expected_revision") != expected_revision or prior.get("operator_id") != operator_id:
                raise RuntimeError("support_case_idempotency_conflict")
            # A replay acknowledges precisely the original transition, never
            # a subsequent case state after release, reassignment, or resolution.
            current = self.get(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
            expected_status = {
                "claim": SupportCaseStatus.CLAIMED.value,
                "release": SupportCaseStatus.OPEN.value,
                "resolve": SupportCaseStatus.RESOLVED.value,
            }[action]
            if (
                current["revision"] != expected_revision + 1
                or current["status"] != expected_status
                or (action == "claim" and current["claimed_by_operator_user_id"] != operator_id)
            ):
                raise RuntimeError("support_case_replay_stale")
            return current
        current = self.get(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
        if current["revision"] != expected_revision:
            raise RuntimeError("support_case_revision_conflict")
        if action == "claim" and current["status"] != SupportCaseStatus.OPEN.value:
            raise RuntimeError("support_case_not_open")
        if action in {"release", "resolve"} and (
            current["status"] != SupportCaseStatus.CLAIMED.value or current["claimed_by_operator_user_id"] != operator_id
        ):
            raise RuntimeError("support_case_not_claimed_by_operator")
        stamp = _now()
        try:
            self._writer.append_transition_once(
                tenant_id=tenant_id, business_id=business_id, entity_id=case_id,
                expected_state_token=f"{current['revision']}:{current['status']}:{current['claimed_by_operator_user_id'] or '-'}",
                operation=action, idempotency_key=scoped_key, fact_type=fact_type,
                payload={"operator_id": operator_id, "expected_revision": expected_revision, "occurred_at": stamp},
                occurred_at_ms=int(datetime.fromisoformat(stamp).timestamp() * 1000),
                event_metadata={"actor_id": operator_id},
            )
        except RuntimeError as exc:
            # A competing operator reserved the canonical transition after
            # our read. This is optimistic-lock contention, not an API 500.
            # Unrelated durability and ontology errors must still surface.
            if str(exc).startswith("ontology transition rejected: "):
                raise RuntimeError("support_case_revision_conflict") from exc
            raise
        return self.get(tenant_id=tenant_id, business_id=business_id, case_id=case_id)
