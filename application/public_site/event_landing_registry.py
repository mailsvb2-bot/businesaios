from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from application.business_flows import event_consent, event_owner_flow
from application.business_flows import public_events as pe
from application.business_flows.projection import flow_payloads
from application.ontology import EventFactLifecycleWriter
from application.public_site.landing_content import (
    EventLandingContent,
    EventLandingState,
    participant_schedule,
    webinar_landing_template,
)
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE

_CREATED="event_landing.created"
_DRAFT="event_landing.draft_saved"
_PUBLISHED="event_landing.published"
_UNPUBLISHED="event_landing.unpublished"
_FACTS=frozenset({_CREATED,_DRAFT,_PUBLISHED,_UNPUBLISHED})
_SOURCE="event_landing_registry"
REMINDER_CONSENT_GRANTED="event_landing.reminder_consent_granted"
REMINDER_CONSENT_REVOKED="event_landing.reminder_consent_revoked"
REMINDER_CONSENT_VERSION="2026-11-event-reminder-v1"
REMINDER_CONSENT_TEXT=("Сохраните мой e-mail, чтобы присылать напоминания об этом мероприятии. "
                       "Согласие можно отозвать в любой момент; после отзыва или окончания срока хранения адрес удаляется.")


def _facts(store, tenant_id, business_id):
    for event in store.iter_events(tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE, after_append_seq=0):
        fact = event.get("payload") or {}
        if event.get("source") == _SOURCE and fact.get("business_id") == business_id:
            yield fact, event.get("append_seq")


def _participants(store, tenant_id, business_id, event_id, *, webinar_only=False):
    """Project landing receipts into the same registration and funnel model as messenger commands."""
    for fact, _ in _facts(store, tenant_id, business_id):
        row, kind = fact.get("payload") or {}, fact.get("fact_type")
        if webinar_only and kind == _CREATED and fact.get("entity_id") == event_id:
            if row.get("webinar") is not True:
                return
            webinar_only = False
        if webinar_only or row.get("event_id") != event_id:
            continue
        if kind == "event_landing.registration":
            yield {**row, "step": "pub_registration", "email_hash": row["email_fingerprint"], "name": "", "token_hash": row.get("token_hash", ""),
                   "registered_at_ms": int(fact["event_time_ms"])}
        elif kind == "event_landing.participant":
            yield row
        elif kind == "event_landing.attendance" and row.get("outcome") == "attended":
            yield event_consent.mark(row["registration_id"], "attendance_confirmed")


def web_funnel(store, tenant_id, business_id, event_id, *, webinar_only=False):
    history = list(_participants(store, tenant_id, business_id, event_id, webinar_only=webinar_only))
    summary = event_consent.funnel(history, event_id)
    return {"active": summary.registered, "joins": summary.join_clicked, "offers": summary.offer_clicked,
            "cancelled": len(pe.replay(history).registrations) - summary.registered}


class EventLandingRegistry:
    def __init__(self, *, event_store: Any, idempotency_store, lead_registry: Any = None, pii_vault: Any = None) -> None:
        self.commercial_context = self.commercial_ingress = None
        self._events=event_store
        self._vault=pii_vault  # P3-45: encrypted PII vault (the one CustomerRegistry uses); contact only with consent
        self._leads=lead_registry  # P2-45: canonical inquiry owner (LeadRegistry), optional
        self._writer=EventFactLifecycleWriter(event_store=event_store,idempotency_store=idempotency_store,namespace="event_landing",source=_SOURCE,id_prefix="event-landing")
    def _history(self, *, tenant_id: str, business_id: str, event_id: str) -> list[dict[str, object]]:
        # The canonical stores expose durable append_seq when this cursor is
        # requested. Ordinary iter_events reads may sort tied timestamps by
        # event_id, which is NOT lifecycle chronology.
        facts = ((fact, sequence) for fact, sequence in _facts(self._events, tenant_id, business_id)
                 if fact.get("entity_id") == event_id)
        return self._lifecycle_rows(facts)

    @staticmethod
    def _lifecycle_rows(facts) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for envelope, append_seq in facts:
            if envelope.get("fact_type") not in _FACTS:
                continue
            if type(append_seq) is not int or append_seq < 1:
                raise RuntimeError("event_landing_durable_append_sequence_required")
            rows.append({"type": envelope["fact_type"], "payload": dict(envelope.get("payload") or {}), "sequence": append_seq})
        rows.sort(key=lambda row: row["sequence"])
        if len({row["sequence"] for row in rows}) != len(rows):
            raise RuntimeError("event_landing_duplicate_append_sequence")
        return rows
    def _snapshot(self, *, tenant_id: str, business_id: str, event_id: str) -> tuple[EventLandingState, int]:
        rows = self._history(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        return self._replay(event_id, rows)

    def _replay(self, event_id: str, rows: list[dict[str, object]]) -> tuple[EventLandingState, int]:
        if not rows or rows[0]["type"] != _CREATED:
            raise KeyError("event_landing_not_found")
        initial = dict(rows[0]["payload"])
        state = EventLandingState(event_id=event_id, draft=EventLandingContent.from_payload(initial["content"]),
                                  draft_source=str(initial["source"]), webinar=initial.get("webinar") is True)
        for row in rows[1:]:
            state = self._apply(state, row["type"], row["payload"])
        return state, len(rows)

    @staticmethod
    def _apply(state, kind, payload):
        if kind == _CREATED:
            raise RuntimeError("event_landing_duplicate_create_fact")
        expected = payload["expected_revision"]
        if kind == _DRAFT:
            return state.save_draft(content=EventLandingContent.from_payload(payload["content"]),
                                    source=str(payload["source"]), expected_revision=expected)
        return (state.publish if kind == _PUBLISHED else state.unpublish)(expected_revision=expected)

    def get(self, *, tenant_id: str, business_id: str, event_id: str) -> EventLandingState:
        return self._snapshot(tenant_id=tenant_id, business_id=business_id, event_id=event_id)[0]
    def list_pages(self, *, tenant_id: str, business_id: str, limit: int = 100) -> list[dict[str, object]]:
        """List only current business pages using the existing canonical event store."""
        if not tenant_id or not business_id or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("event_landing_list_scope_invalid")
        histories, event_ids = defaultdict(list), set()
        for fact, sequence in _facts(self._events, tenant_id, business_id):
            event_id = fact.get("entity_id")
            if isinstance(event_id, str) and event_id and fact.get("fact_type") in _FACTS:
                histories[event_id].append((fact, sequence))
                if fact.get("fact_type") == _CREATED:
                    event_ids.add(event_id)
        pages = []
        for event_id in sorted(event_ids)[:limit]:
            state, _ = self._replay(event_id, self._lifecycle_rows(histories[event_id]))
            pages.append({"event_id": event_id, "title": state.draft.hero_title, "status": state.status.value, "revision": state.revision})
        return pages
    @staticmethod
    def _now() -> int:
        return int(time.time() * 1000)

    def _webinars(self, tenant_id, business_id):
        history = flow_payloads(self._events, tenant_id=tenant_id, business_id=business_id, event_type="event_series@v1")
        return history, {e.event_id: e for e in pe.replay(history).events.values()
                         if e.business_id == business_id and e.status == "published" and e.kind == "webinar"}

    def webinar_templates(self, tenant_id, business_id):
        history, events = self._webinars(tenant_id, business_id)
        for event in events.values():
            if event.accepts_registrations(datetime.now(UTC)):
                sessions = event_owner_flow.sessions_of(history, event.event_id)
                starts = tuple(pe._dt(s["starts_at"]) for s in sessions) or (pe._dt(event.starts_at),)
                yield webinar_landing_template(event, starts)

    def webinar_schedule(self, tenant_id, business_id, event_id):
        history, events = self._webinars(tenant_id, business_id)
        event = events[event_id]
        return participant_schedule(event, event_owner_flow.live_snapshot(history, event.slug)["sessions"])

    def webinar_available(self, tenant_id, business_id, event_id):
        return event_id in self._webinars(tenant_id, business_id)[1]

    def registration_open(self, tenant_id, business_id, state):
        return state.is_published and (not state.webinar or
            self._webinars(tenant_id, business_id)[1][state.event_id].accepts_registrations(datetime.now(UTC)))

    def create(self, *, tenant_id: str, business_id: str, event_id: str, content: EventLandingContent,
               source: str, idempotency_key: str, actor_id: str, webinar: bool = False) -> EventLandingState:
        scope = dict(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        try:
            current = self.get(**scope)
        except KeyError:
            current = None
        # Validate before appending immutable facts. A retry must preserve the original binding.
        EventLandingState(event_id=event_id, draft=content, draft_source=source)
        payload = {"content": content.to_payload(), "source": source}
        if webinar:
            if current is None and not self.webinar_available(**scope):
                raise ValueError("webinar_not_published")
            payload["webinar"] = True
        write = dict(tenant_id=tenant_id, business_id=business_id, entity_id=event_id, operation="create",
                     idempotency_key=idempotency_key, fact_type=_CREATED, payload=payload, event_metadata={"actor_id": actor_id})
        if current is not None:
            if not self._writer.repair_existing(**write):
                raise RuntimeError("event_landing_already_exists")
            return current
        try:
            self._writer.append_transition_once(**write, expected_state_token="absent", occurred_at_ms=self._now())
        except RuntimeError as exc:
            if str(exc).startswith("ontology transition rejected:"):
                raise RuntimeError("event_landing_already_exists") from exc
            raise
        return self.get(**scope)

    def transition(self, *, tenant_id: str, business_id: str, event_id: str, action: str, expected_revision: int,
                   idempotency_key: str, actor_id: str, content: EventLandingContent | None = None,
                   source: str = "manual") -> EventLandingState:
        scope = dict(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        kind = {"save": _DRAFT, "publish": _PUBLISHED, "unpublish": _UNPUBLISHED}.get(action)
        if not kind:
            raise ValueError("unsupported_event_landing_action")
        payload = {"expected_revision": expected_revision}
        if kind == _DRAFT:
            if content is None:
                raise ValueError("content_required")
            payload.update(content=content.to_payload(), source=source)
        write = dict(tenant_id=tenant_id, business_id=business_id, entity_id=event_id, operation=action,
                     idempotency_key=idempotency_key, fact_type=kind, event_metadata={"actor_id": actor_id})
        existing = self._writer.find_existing_for_key(**write)
        if existing is not None:
            if (existing.get("payload") or {}).get("payload") != payload:
                raise ValueError("event_landing_idempotency_payload_conflict")
            return self.get(**scope)
        state, lifecycle_version = self._snapshot(**scope)
        if expected_revision != state.revision:
            raise RuntimeError("event_landing_revision_conflict")
        if kind == _PUBLISHED and state.webinar and not self.webinar_available(**scope):
            raise ValueError("webinar_not_published")
        self._apply(state, kind, payload)  # Exercise the same domain transition as replay before writing.
        # Publish cycles advance the append count even if the draft revision is unchanged.
        token = f"{lifecycle_version}:{state.revision}:{state.status.value}:{state.published_revision or 0}"
        self._writer.append_transition_once(**write, expected_state_token=token, payload=payload, occurred_at_ms=self._now())
        return self.get(**scope)

    def _registration_evidence(self, **scope):
        history = list(_participants(self._events, **scope))
        return pe.replay(history).registrations, [fact for fact in history if fact["step"] == "pub_registration"]

    def _registration_facts(self, **scope):
        registrations, facts = self._registration_evidence(**scope)
        return {r["registration_id"]: r for r in facts if registrations[r["registration_id"]].status == "registered"}.values()

    def list_registration_receipts(self, **scope):
        self.get(**scope)
        return sorted(({"registration_id": r["registration_id"], "consent_version": r["consent_version"]}
                       for r in self._registration_facts(**scope)), key=lambda row: row["registration_id"])

    def registration_count(self, **scope) -> int:
        return len(self.list_registration_receipts(**scope))

    def participation(self, **scope):
        self.get(**scope)
        return web_funnel(self._events, **scope)

    def participant(self, *, tenant_id, business_id, event_id, ticket, action, position=None, schedule_revision=None):
        """Personal page, private room, offer and cancellation from ClientPlatform public_events."""
        scope = dict(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        if not isinstance(ticket, str) or not re.fullmatch(r"[a-f0-9]{64}\.[a-f0-9]{64}", ticket):
            raise KeyError("registration_not_found")
        rid = "registration:" + ticket[:64]
        reg = pe.replay(list(_participants(self._events, **scope))).registrations.get(rid)
        if not reg or not reg.token_hash or not hmac.compare_digest(reg.token_hash, pe._h(ticket)):
            raise KeyError("registration_not_found")

        def record(change):
            self._writer.append_transition_once(tenant_id=tenant_id, business_id=business_id, entity_id=rid,
                expected_state_token=f"participant:{action}", operation=action, idempotency_key=f"{action}:{rid}",
                fact_type="event_landing.participant", payload={"event_id": event_id, **change}, occurred_at_ms=self._now())

        if action == "cancel":
            if reg.status == "registered":
                record({"step": "batch", "facts": pe.cancel_registration(reg)})
            if self._vault is not None:
                self.revoke_reminder_consent(**scope, registration_id=rid, by="participant")
            return {"status": "cancelled"}
        if reg.status != "registered":
            raise KeyError("registration_not_found")
        if action == "revoke" and self._vault is not None:
            return self.revoke_reminder_consent(**scope, registration_id=rid, by="participant")
        if action == "purchases":
            lead = next((r.get("lead_id") for r in self._registration_facts(**scope)
                         if r["registration_id"] == rid and r.get("commercial")), None)
            if not lead or not self.commercial_context:
                return {"orders": []}
            return {"orders": list(self.commercial_context.participant_orders(
                tenant_id=tenant_id, business_id=business_id, lead_id=lead))}
        if action in ("view", "settings"):
            reminders = self.reminder_consent(tenant_id=tenant_id, business_id=business_id, registration_id=rid)["allowed"]
            if action == "settings":
                return {"status": "registered", "reminders": reminders}
        state = self.get(**scope)
        if not state.is_published:
            raise KeyError("event_not_published")
        ev, sessions = None, []
        if state.webinar:
            history, events = self._webinars(tenant_id, business_id)
            ev = events[event_id]
            sessions = event_owner_flow.live_snapshot(history, ev.slug)["sessions"]
        if action == "view":
            return {"status": "registered", "reminders": reminders, **participant_schedule(ev, sessions)}
        if action == "offer" and ev and ev.offer_url:
            url, mark = ev.offer_url, "offer_clicked"
        elif action == "join" and type(position) is int and 1 <= position <= len(sessions):
            if schedule_revision is not None and (type(schedule_revision) is not int or schedule_revision != ev.schedule_revision):
                raise KeyError("event_schedule_changed")
            session = sessions[position - 1]
            if session["provider_key"] == pe.UCR_PROVIDER_KEY or not session["join_ready"]:
                raise KeyError("room_unavailable")
            url, mark = session["join_url"], "join_clicked"
        else:
            raise KeyError("destination_unavailable")
        url = pe.event_destination(url)
        record(event_consent.mark(rid, mark))
        return {"url": url}

    def register(self, *, tenant_id: str, business_id: str, event_id: str,
                 email: str, consent: bool, idempotency_key: str, participant_key: str = "",
                 reminder_consent: bool = False, reminder_consent_version: str = "") -> dict[str, object]:
        """Scoped consent receipt; no plaintext contact is stored or outbound sent."""
        scope = dict(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        state = self.get(**scope)
        if not self.registration_open(tenant_id, business_id, state):
            raise ValueError("event_registration_closed")
        if consent is not True:
            raise ValueError("registration_consent_required")
        normalized = str(email or "").strip().casefold()
        if len(normalized) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("registration_email_invalid")
        pepper = os.getenv("API_CONTROL_PLANE_API_KEY_PEPPER", "").strip()
        if len(pepper) < 20:
            raise RuntimeError("registration_privacy_secret_not_configured")
        material = "\0".join((tenant_id, business_id, event_id, normalized)).encode()
        identifier = hmac.new(pepper.encode(), material, hashlib.sha256).hexdigest()
        entity_id = f"registration:{identifier}"
        if not idempotency_key or len(idempotency_key) > 200:
            raise ValueError("registration_idempotency_key_required")
        if participant_key != "" and (not isinstance(participant_key, str) or not re.fullmatch("[a-f0-9]{64}", participant_key)):
            raise ValueError("participant_key_invalid")
        token_hash = pe._h(f"{identifier}.{participant_key}") if participant_key else ""
        if (reminder_consent is True and self.reminder_consent_enabled() and self._vault is not None
                and reminder_consent_version != REMINDER_CONSENT_VERSION):
            raise ValueError("reminder_consent_version_outdated")
        def existing():
            return pe.replay(list(_participants(self._events, **scope))).registrations.get(entity_id)
        reg = existing()
        if reg is None:
            payload = {"event_id": event_id, "email_fingerprint": identifier, "consent_version": pe.CONSENT_VERSION,
                       "registration_id": entity_id, **({"token_hash": token_hash} if token_hash else {})}
            if state.webinar and token_hash and self.commercial_ingress and self._links_enabled():
                lead_id = self.commercial_ingress.register_web_inquiry(
                    tenant_id=tenant_id, business_id=business_id, reference=self._inquiry_reference(entity_id))
                payload["commercial"] = True
            else:
                lead_id = self._link_inquiry(**scope, registration_id=entity_id, idempotency_key=idempotency_key)
            if lead_id:
                payload["lead_id"] = lead_id
            try:
                self._writer.append_transition_once(
                    tenant_id=tenant_id, business_id=business_id, entity_id=entity_id,
                    expected_state_token="absent", operation="register", idempotency_key=idempotency_key,
                    fact_type="event_landing.registration", payload=payload, occurred_at_ms=self._now(),
                )
            except RuntimeError as exc:
                if not str(exc).startswith("ontology transition rejected:") or not existing():
                    raise
            reg = existing()
        if not reg or reg.status != "registered":
            raise ValueError("event_registration_closed")
        owns = hmac.compare_digest(reg.token_hash, token_hash)
        reminders = False
        if reminder_consent is True and owns:
            reminders = self._grant_reminder_consent(tenant_id=tenant_id, business_id=business_id, event_id=event_id,
                                                     registration_id=entity_id, email=normalized, version=reminder_consent_version)
        return {"ok": True, "status": "received", "registration_id": entity_id, "delivery_enabled": False,
                "payment_status": "not_requested", "reminder_contact_stored": reminders,
                **({"personal_page": owns} if participant_key else {})}

    # P2-45: registrations linked to canonical inquiries, payments, allowed reminders and attendance.
    @staticmethod
    def _links_enabled() -> bool:
        from config.env_flags import env_bool
        return env_bool("BAI_EVENT_REGISTRATION_LINKS_ENABLED", False)  # default OFF

    @staticmethod
    def _inquiry_reference(registration_id):
        return "web-" + pe._h(registration_id)

    def _link_inquiry(self, *, tenant_id: str, business_id: str, event_id: str, registration_id: str, idempotency_key: str) -> str:
        """A registration opens one canonical inquiry (lead) without any plaintext contact."""
        if self._leads is None or not self._links_enabled():
            return ""
        lead_id = "lead-" + hashlib.sha256(f"{tenant_id}\0{business_id}\0{registration_id}".encode()).hexdigest()[:24]
        self._leads.create(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id,
                           idempotency_key=f"event-registration-lead:{registration_id}", source="event_registration")
        return lead_id

    def record_attendance(self, *, tenant_id: str, business_id: str, event_id: str, registration_id: str,
                          outcome: str, idempotency_key: str, actor_id: str) -> dict[str, object]:
        """Owner-asserted attendance outcome; one per registration (first outcome wins)."""
        if not self._links_enabled():
            raise PermissionError("event_registration_links_disabled")
        if outcome not in {"attended", "no_show"}:
            raise ValueError("event_attendance_outcome_invalid")
        if not idempotency_key or len(idempotency_key) > 200:
            raise ValueError("attendance_idempotency_key_required")
        known = {row.get("registration_id") for row in self._registration_facts(tenant_id=tenant_id, business_id=business_id, event_id=event_id)}
        if registration_id not in known:
            raise KeyError("event_registration_not_found")
        prior = self._attendance(tenant_id=tenant_id, business_id=business_id, event_id=event_id).get(registration_id)
        if prior is not None:
            if prior["outcome"] != outcome:
                raise RuntimeError("event_attendance_already_recorded")
            return prior
        row = {"event_id": event_id, "registration_id": registration_id, "outcome": outcome, "source": "owner_asserted", "actor_id": actor_id}
        self._writer.append_transition_once(tenant_id=tenant_id, business_id=business_id, entity_id=registration_id,
                                            expected_state_token="attendance:unmarked", operation="attendance", idempotency_key=idempotency_key,
                                            fact_type="event_landing.attendance", payload=row, occurred_at_ms=self._now())
        return row

    # P3-45: explicit, versioned, revocable consent to keep the contact for reminders, with retention.
    @staticmethod
    def reminder_consent_enabled() -> bool:
        from config.env_flags import env_bool
        return env_bool("BAI_EVENT_REMINDER_CONSENT_ENABLED", False)  # default OFF

    def _contact_ref(self, *, tenant_id: str, business_id: str, registration_id: str):
        from security.secret_contract import SecretRef
        return SecretRef(tenant_id=tenant_id, connector_id="event_reminder_contact", scope=business_id, secret_name=registration_id)

    def _consent_history(self, *, tenant_id: str, business_id: str, registration_id: str) -> list[dict[str, object]]:
        return [{**fact["payload"], "fact_type": fact["fact_type"]}
                for fact, _ in _facts(self._events, tenant_id, business_id)
                if fact.get("fact_type") in {REMINDER_CONSENT_GRANTED, REMINDER_CONSENT_REVOKED}
                and (fact.get("payload") or {}).get("registration_id") == registration_id]

    def reminder_consent(self, *, tenant_id: str, business_id: str, registration_id: str, now_ms: int | None = None) -> dict[str, object]:
        history = self._consent_history(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)
        last = history[-1] if history else None
        if last is None or last["fact_type"] != REMINDER_CONSENT_GRANTED:
            return {"status": "revoked" if last else "not_given", "allowed": False}
        if int(now_ms if now_ms is not None else self._now()) >= int(last["retention_until_ms"]):
            return {"status": "expired", "allowed": False, "retention_until_ms": last["retention_until_ms"]}
        return {"status": "granted", "allowed": True, "consent_version": last["consent_version"],
                "granted_at_ms": last["granted_at_ms"], "retention_until_ms": last["retention_until_ms"]}

    def _append_consent(self, *, tenant_id, business_id, registration_id, fact_type, payload) -> None:
        seq = len(self._consent_history(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id))
        self._writer.append_transition_once(tenant_id=tenant_id, business_id=business_id, entity_id=registration_id,
                                            expected_state_token=f"reminder_consent:{seq}", operation=fact_type.rsplit(".", 1)[-1],
                                            idempotency_key=f"{fact_type}:{registration_id}:{seq}", fact_type=fact_type,
                                            payload=payload, occurred_at_ms=self._now())

    def _grant_reminder_consent(self, *, tenant_id, business_id, event_id, registration_id, email, version) -> bool:
        if not self.reminder_consent_enabled() or self._vault is None:
            return False  # without the feature the contact is never stored: fingerprint only
        if self.reminder_consent(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)["allowed"]:
            return True

        from config.env_flags import env_str
        from security.secret_contract import SecretRecord, SecretSource
        days = max(1, min(365, int(env_str("BAI_EVENT_REMINDER_RETENTION_DAYS", "90") or 90)))
        now = self._now()
        until = now + days * 86_400_000
        self._vault.put(SecretRecord(ref=self._contact_ref(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id),
                                     ciphertext=b"pending", source=SecretSource.VAULT,
                                     expires_at=datetime.fromtimestamp(until / 1000, UTC),
                                     metadata={"kind": "event_reminder_contact", "business_id": business_id, "consent_version": version}),
                        plaintext=email.encode("utf-8"))
        self._append_consent(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id,
                             fact_type=REMINDER_CONSENT_GRANTED,
                             payload={"event_id": event_id, "registration_id": registration_id, "consent_version": version,
                                      "text_sha256": hashlib.sha256(REMINDER_CONSENT_TEXT.encode()).hexdigest(),
                                      "granted_at_ms": now, "retention_until_ms": until, "channel": "email"})
        return True

    def _drop_contact(self, *, tenant_id, business_id, registration_id) -> None:
        from security.secret_contract import SecretRecord, SecretSource
        ref = self._contact_ref(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)
        try:
            self._vault.get_record(ref)
        except KeyError:
            return
        # Overwrite the ciphertext with a tombstone first, then deactivate (same delete path as CustomerRegistry).
        self._vault.put(SecretRecord(ref=ref, ciphertext=b"pending", source=SecretSource.VAULT, metadata={"kind": "event_reminder_contact", "state": "erased"}),
                        plaintext=b"erased")
        self._vault.delete(ref)

    def revoke_reminder_consent(self, *, tenant_id: str, business_id: str, event_id: str, registration_id: str, by: str) -> dict[str, object]:
        """Participant or owner withdraws consent: the stored contact is deleted at once."""
        if self._vault is None or (by != "participant" and not self.reminder_consent_enabled()):
            raise PermissionError("event_reminder_consent_disabled")
        state = self.reminder_consent(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)
        self._drop_contact(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)
        if state["status"] in {"granted", "expired"}:
            self._append_consent(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id,
                                 fact_type=REMINDER_CONSENT_REVOKED,
                                 payload={"event_id": event_id, "registration_id": registration_id, "revoked_by": by,
                                          "reason": "retention_expired" if state["status"] == "expired" else "withdrawn"})
        return {"registration_id": registration_id, "status": "revoked", "contact_deleted": True}

    def registration_for_email(self, *, tenant_id: str, business_id: str, event_id: str, email: str) -> str:
        pepper = os.getenv("API_CONTROL_PLANE_API_KEY_PEPPER", "").strip()
        material = "\0".join((tenant_id, business_id, event_id, str(email or "").strip().casefold())).encode()
        fingerprint = hmac.new(pepper.encode(), material, hashlib.sha256).hexdigest()
        if not any(r.get("email_fingerprint") == fingerprint for r in self._registration_facts(tenant_id=tenant_id, business_id=business_id, event_id=event_id)):
            raise KeyError("event_registration_not_found")
        return f"registration:{fingerprint}"

    def reminder_plan(self, *, tenant_id: str, business_id: str, event_id: str, registration_id: str) -> dict[str, object]:
        """A reminder for owner review; sending goes through /actions/execute -> approval -> executor."""
        if not self.reminder_consent_enabled() or self._vault is None:
            raise PermissionError("event_reminder_consent_disabled")
        state = self.get(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        if not state.is_published or (state.webinar and not self.webinar_available(tenant_id, business_id, event_id)):
            raise PermissionError("event_closed")
        if not any(r["registration_id"] == registration_id for r in self._registration_facts(tenant_id=tenant_id, business_id=business_id, event_id=event_id)):
            raise PermissionError("registration_unavailable")
        consent = self.reminder_consent(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)
        if consent["status"] == "expired":
            self.revoke_reminder_consent(tenant_id=tenant_id, business_id=business_id, event_id=event_id,
                                         registration_id=registration_id, by="retention")
        if not consent["allowed"]:
            raise PermissionError(f"reminder_not_allowed:{consent['status']}")
        recipient = self._vault.get(self._contact_ref(tenant_id=tenant_id, business_id=business_id, registration_id=registration_id)).decode("utf-8")
        content = state.public_content() or state.draft
        title = str(getattr(content, "hero_title", "") or "мероприятие")
        return {"event_id": event_id, "registration_id": registration_id, "recipient": recipient, "channel": "email",
                "provider_key": "email_connector", "subject": f"Напоминание: {title}",
                "text": f"Напоминаем о мероприятии «{title}». Вы получили это письмо, потому что согласились на напоминания. "
                        "Отказаться можно на странице мероприятия.",
                "action_type": "send_message@v1", "execution_allowed": False,
                "status": "requires_owner_review_and_approval", "next_boundary": "/actions/execute"}

    def _attendance(self, *, tenant_id: str, business_id: str, event_id: str) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for fact, _ in _facts(self._events, tenant_id, business_id):
            row = fact.get("payload") or {}
            if fact.get("fact_type") == "event_landing.attendance" and row.get("event_id") == event_id:
                out.setdefault(str(row.get("registration_id")), row)
        return out

    def _verified_registration_context(self, scope, fact):
        """One exact website registration receipt -> original canonical ingress; never query-string/campaign claims."""
        from contracts.messaging_event_identity import MessageDirection, MessageIdentity
        from runtime.messaging.message_registry import message_entity_id_for

        if not (self.commercial_context and fact.get("commercial") is True and fact.get("lead_id")
                and fact.get("consent_version") == pe.CONSENT_VERSION):
            return None
        ctx = self.commercial_context.read(**scope, lead_id=fact["lead_id"])
        origin = self.commercial_context.inquiry_origin(**scope, lead_id=ctx.lead_id, customer_id=ctx.customer_id,
                                                        order_created_at_ms=fact["registered_at_ms"])
        identity = MessageIdentity(**scope, channel="event_registration", direction=MessageDirection.INBOUND,
                                   message_id=self._inquiry_reference(fact["registration_id"]))
        expected = message_entity_id_for(identity=identity, business_id=scope["business_id"])
        return ctx if origin["status"] == "verified_first_party" and origin["interaction_id"] == expected else None

    def commercial_results(self, *, tenant_id: str, business_id: str, event_id: str) -> dict[str, object]:
        """Read-only verified first-party registration/order amounts, including cancelled registrations; no ad credit or profit."""
        scope = dict(tenant_id=tenant_id, business_id=business_id)
        self.get(**scope, event_id=event_id)
        registrations, facts = self._registration_evidence(**scope, event_id=event_id)
        rows, seen, gross, eligible = [], set(), {}, {}
        if len({fact["registration_id"] for fact in facts}) != len(facts):
            raise RuntimeError("event_registration_evidence_ambiguous")
        for fact in facts:
            rid = fact["registration_id"]
            row = dict(registration_id=rid, registration_status=registrations[rid].status,
                       consent_version=fact["consent_version"], lead_id=fact.get("lead_id"),
                       origin_status="not_confirmed", orders=[])
            rows.append(row)
            try:
                ctx = self._verified_registration_context(scope, fact)
            except (LookupError, ValueError):
                continue
            if ctx is None or any(o.order_created_at_ms < fact["registered_at_ms"] or o.order_id in seen for o in ctx.orders):
                continue
            row["origin_status"] = "verified_event_registration"
            for order in ctx.orders:
                seen.add(order.order_id)
                captured = order.paid_minor if order.external_payment_verified and order.paid_minor == order.amount_minor else None
                current = captured if order.current_payment_eligible else None
                row["orders"].append(dict(order_id=order.order_id, currency=order.currency, verified_capture_minor=captured,
                                          current_eligible_minor=current, readiness_reason=order.payment_readiness_reason))
                for totals, amount in ((gross, captured), (eligible, current)):
                    if amount is not None:
                        totals[order.currency] = totals.get(order.currency, 0) + amount
        return {**scope, "event_id": event_id, "registrations": rows, "verified_capture_minor_by_currency": gross,
                "current_eligible_minor_by_currency": eligible, "costs_verified": False, "profit_minor": None,
                "consent_scope": "registration_only", "external_conversion_sent": False}

    def registration_links(self, *, tenant_id: str, business_id: str, event_id: str) -> list[dict[str, object]]:
        """Owner view; never exposes the contact fingerprint."""
        self.get(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        attendance = self._attendance(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        rows: dict[str, dict[str, object]] = {}
        for fact in self._registration_facts(tenant_id=tenant_id, business_id=business_id, event_id=event_id):
            rid = str(fact.get("registration_id") or "")
            if not rid or rid in rows:
                continue
            outcome = attendance.get(rid)
            payment = "not_requested"
            if fact.get("commercial") and self.commercial_context:
                ctx = self.commercial_context.read(tenant_id=tenant_id, business_id=business_id, lead_id=fact["lead_id"])
                if ctx.orders:
                    payment = "paid" if any(o.current_payment_eligible and o.external_payment_verified for o in ctx.orders) else "unconfirmed"
            rows[rid] = {"registration_id": rid, "consent_version": str(fact.get("consent_version") or ""),
                         "inquiry": {"lead_id": fact["lead_id"], "status": "linked"} if fact.get("lead_id") else {"lead_id": None, "status": "not_linked"},
                         "payment": {"status": payment},
                         # P3-45: reminders only with explicit reminder consent within retention; else fingerprint only.
                         "reminders": self._reminder_row(tenant_id, business_id, rid, str(fact.get("consent_version") or "")),
                         "attendance": {"outcome": outcome["outcome"] if outcome else "unknown", "source": outcome.get("source") if outcome else None}}
        return sorted(rows.values(), key=lambda r: str(r["registration_id"]))

    def _reminder_row(self, tenant_id: str, business_id: str, rid: str, version: str) -> dict[str, object]:
        if not self.reminder_consent_enabled() or self._vault is None:
            return {"allowed": False, "reason": "contact_not_stored", "consent_version": version}
        c = self.reminder_consent(tenant_id=tenant_id, business_id=business_id, registration_id=rid)
        return {"allowed": c["allowed"], "reason": {"granted": "consent_given", "not_given": "contact_not_stored",
                                                    "revoked": "consent_revoked", "expired": "retention_expired"}[c["status"]],
                "consent_version": c.get("consent_version") or version, "retention_until_ms": c.get("retention_until_ms")}

def event_landing_payload(state: EventLandingState) -> dict[str,object]:
    return {"webinar": state.webinar, "event_id":state.event_id,"revision":state.revision,"status":state.status.value,"draft_source":state.draft_source,"has_unpublished_changes":state.has_unpublished_changes,"draft":state.draft.to_payload(),"published":None if state.public_content() is None else state.public_content().to_payload(),"published_revision":state.published_revision}
