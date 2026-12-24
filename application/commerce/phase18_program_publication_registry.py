"""ClientPlatform multi-lesson publication on BusinessAIOS' canonical Event Spine.

One whole-program fact is atomic: readers can never observe a half-published
course. This is an owner-managed catalog projection, NOT a parallel scheduler,
payments engine or lesson-delivery system. Delivery remains blocked until its
existing canonical execution pipeline is integrated and proven.
"""
from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from application.business_autonomy.provider_catalog import MESSAGING_CHANNEL_PROVIDER_KEYS
from application.business_autonomy.provider_messaging_binding import PRIVATE_PROGRAM_RECIPIENTS
from application.business_flows import media_library
from application.ontology import EventFactLifecycleWriter
from contracts.customer import CustomerIdentityStatus, CustomerNotFound, CustomerStatus
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from reliability.idempotency_scope import hash_scope_seed

CANON_PHASE18_PROGRAM_PUBLICATION_OWNER = True
_SOURCE = "phase18_program_publication_registry"
_PUBLISHED = "program.published"
_DRAFT_CREATED = "program.draft_created"
_DRAFT_SAVED = "program.draft_saved"
_DRAFT_PUBLISHED = "program.draft_published"
_DRAFT_ARCHIVED = "program.draft_archived"
_PROGRAM_FACTS = frozenset({_PUBLISHED, _DRAFT_CREATED, _DRAFT_SAVED, _DRAFT_PUBLISHED, _DRAFT_ARCHIVED})
_ENROLL_SOURCE = "phase18_program_enrollment_registry"
_DELIVERY_SOURCE = "phase18_program_lesson_provider_observation"
_PROVIDER_ACCEPTED = "program.lesson_provider_accepted"
_ENROLLED = "program.enrollment_created"
_COMPLETION_SOURCE = "phase18_program_lesson_completion"
_COMPLETED = "program.lesson_completed"  # P3-44: the one canonical "lesson completed" fact
_LESSON_MESSAGE_CHANNELS = {channel: MESSAGING_CHANNEL_PROVIDER_KEYS[channel] for channel in ("telegram", "vk", "max", "email", "whatsapp", "line", "viber", "instagram", "messenger")}
_KEY = re.compile(r"^[A-Za-z0-9:_-]{1,128}$")
_CONTENT_KINDS = frozenset({
    "audio", "video", "text", "document", "image", "link", "task", "mixed",
})


def _required(value: object, field: str, *, maximum: int = 200) -> str:
    if not isinstance(value, str):
        raise ValueError(f"program_{field}_invalid")
    result = " ".join(value.split())
    if not result or len(result) > maximum or any(ord(c) < 32 for c in result):
        raise ValueError(f"program_{field}_invalid")
    return result


def _materials_enabled() -> bool:
    from config.env_flags import env_bool

    return env_bool("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", False)  # P2-42, default OFF


def _content(kind_value: object, ref_value: object, *, allow_audio: bool = True) -> tuple[str, str]:
    kind = _required(kind_value, "content_kind", maximum=16).lower()
    if kind not in _CONTENT_KINDS or (kind == "audio" and not allow_audio):
        raise ValueError("program_content_kind_invalid")
    ref = ref_value.strip() if isinstance(ref_value, str) else ""
    if not ref or len(ref) > 2048 or any(ord(char) < 32 for char in ref):
        raise ValueError("program_content_ref_invalid")
    if kind == "link":
        parsed = urlsplit(ref)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("program_link_https_required")
    if ref.startswith("media:") and (kind in {"link", "text", "task"} or not media_library.is_reference(ref)):
        raise ValueError("program_content_ref_invalid")
    return kind, ref


def _lessons(value: object, *, allow_empty: bool = False, allow_materials: bool = True, nested=False) -> list[dict[str, object]]:
    """One validation path for lessons and their ordered, non-recursive materials."""
    field = "lesson_material" if nested else "lesson"
    if not isinstance(value, list) or not (0 if allow_empty else 1) <= len(value) <= (10 if nested else 100):
        raise ValueError(f"program_{field}s_count_invalid")
    rows = []
    for index, row in enumerate(value, 1):
        keys = set(row) if isinstance(row, dict) else set()
        if allow_materials and not nested:
            keys.discard("materials")
        if keys - {"position"} != {"title", "content_kind", "content_ref"}:
            raise ValueError(f"program_{field}_fields_invalid")
        if "position" in row and (type(row["position"]) is not int or row["position"] != index):
            raise ValueError(f"program_{field}_position_invalid")
        title = _required(row["title"], "material_title" if nested else "lesson_title")
        kind, ref = _content(row["content_kind"], row["content_ref"], allow_audio=not nested)
        lesson = dict(position=index, title=title, content_kind=kind, content_ref=ref)
        if "materials" in row:
            lesson["materials"] = _lessons(row["materials"], nested=True)
        rows.append(lesson)
    return rows


def lesson_continuation(positions, accepted, completed):
    """The next customer step is derived from existing durable evidence only."""
    known = set(positions)
    if not completed <= accepted <= known:
        return {"state": "evidence_refresh_required", "lesson_position": None}
    for position in sorted(known):
        if position not in completed:
            return {"state": "awaiting_completion" if position in accepted else "requires_owner_review",
                    "lesson_position": position}
    return {"state": "completed", "lesson_position": None}


class ProgramPublicationRegistry:
    """Business-scoped immutable publication using the shared ontology writer."""

    def __init__(
        self, *, event_store: Any, idempotency_store: Any,
        customer_registry: Any = None, paid_access_authority: Any = None,
    ) -> None:
        self._events = event_store
        self._customers = customer_registry
        self._paid_access_authority = paid_access_authority

        def writer(namespace, source, prefix):
            return EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store,
                                            namespace=namespace, source=source, id_prefix=prefix)

        self._writer = writer("phase18_program_publication", _SOURCE, "program-publication")
        self._enrollment_writer = writer("phase18_program_enrollment", _ENROLL_SOURCE, "program-enrollment")
        self._completion_writer = writer("phase18_program_lesson_completion", _COMPLETION_SOURCE, "program-lesson-completion")
        self._delivery_writer = writer("phase18_program_lesson_provider_observation", _DELIVERY_SOURCE, "program-lesson-provider-outcome")

    materials_enabled = staticmethod(_materials_enabled)

    def bind_paid_access_authority(self, authority: Any) -> None:
        """One-time server boot binding, before API routes become reachable.

        The paid entitlement is a read of existing Order/Invoice facts, not a
        mutable second grant registry or user-supplied flag.
        """
        if self._paid_access_authority is not None:
            raise RuntimeError("program_paid_access_authority_already_bound")
        if not callable(getattr(authority, "require_access", None)):
            raise TypeError("program_paid_access_authority_invalid")
        self._paid_access_authority = authority

    def _records(self, *, tenant_id: str, business_id: str, program_id: str | None = None) -> list[dict[str, object]]:
        tenant_id = _required(tenant_id, "tenant_id")
        business_id = _required(business_id, "business_id")
        grouped: dict[str, list[tuple[int, int, str, dict[str, object]]]] = {}
        observed_sequences: set[int] = set()
        # Canonical Event Stores expose append_seq only when the cursor
        # is requested. The default iterator contract intentionally returns
        # timestamp-ordered events without that field (Memory and PostgreSQL).
        # Request durable append order explicitly, as in EventLandingRegistry.
        for event in self._events.iter_events(
            tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE,
            after_append_seq=0,
        ):
            if event.get("source") != _SOURCE:
                continue
            fact = event.get("payload") or {}
            if not isinstance(fact, dict) or fact.get("business_id") != business_id:
                continue
            kind, entity_id = fact.get("fact_type"), fact.get("entity_id")
            if kind not in _PROGRAM_FACTS or not isinstance(entity_id, str):
                raise RuntimeError("program_unknown_durable_fact")
            if program_id is not None and entity_id != program_id:
                continue
            payload = fact.get("payload")
            if not isinstance(payload, dict):
                raise RuntimeError("program_durable_payload_invalid")
            # event_time_ms is supplied by independent workers and may be
            # identical or move backwards. Only the Event Spine durable append
            # cursor proves mutation order across worker/restart boundaries.
            sequence = int(event.get("append_seq") or 0)
            if sequence <= 0 or sequence in observed_sequences:
                raise RuntimeError("program_durable_append_sequence_invalid")
            observed_sequences.add(sequence)
            grouped.setdefault(entity_id, []).append((
                sequence, int(fact.get("event_time_ms") or 0), kind, dict(payload),
            ))
        result: list[dict[str, object]] = []
        for entity_id, facts in grouped.items():
            facts.sort(key=lambda item: item[0])
            first_kind, first_payload = facts[0][2], facts[0][3]
            if first_kind not in {_PUBLISHED, _DRAFT_CREATED}:
                raise RuntimeError("program_durable_creation_missing")
            row = dict(first_payload)
            if row.get("id") != entity_id or row.get("tenant_id") != tenant_id or row.get("business_id") != business_id:
                raise RuntimeError("program_durable_scope_invalid")
            if _required(row.get("title"), "title") != row["title"] or (
                _lessons(row.get("lessons"), allow_empty=first_kind == _DRAFT_CREATED) != row["lessons"]
            ):
                raise RuntimeError("program_durable_content_invalid")
            if row.get("status") != ("active" if first_kind == _PUBLISHED else "draft"):
                raise RuntimeError("program_durable_status_invalid")
            if row.get("access_mode", "free") not in {"free", "paid"}:
                raise RuntimeError("program_durable_access_mode_invalid")
            if first_kind == _PUBLISHED and len(facts) != 1:
                raise RuntimeError("program_duplicate_publication")
            revision = 1
            for _, when, kind, payload in facts[1:]:
                if row["status"] != "draft" or payload.get("expected_revision") != revision:
                    raise RuntimeError("program_durable_transition_invalid")
                if kind == _DRAFT_SAVED:
                    if set(payload) != {"expected_revision", "title", "lessons"}:
                        raise RuntimeError("program_durable_payload_invalid")
                    title = _required(payload["title"], "title")
                    lessons = _lessons(payload["lessons"], allow_empty=True)
                    if title != payload["title"] or lessons != payload["lessons"]:
                        raise RuntimeError("program_durable_content_invalid")
                    row.update(title=title, lessons=lessons)
                elif kind == _DRAFT_PUBLISHED:
                    if set(payload) != {"expected_revision"} or not row["lessons"]:
                        raise RuntimeError("program_durable_transition_invalid")
                    row.update(status="active", published_at_ms=when)
                elif kind == _DRAFT_ARCHIVED:
                    if set(payload) != {"expected_revision"}:
                        raise RuntimeError("program_durable_transition_invalid")
                    row.update(status="archived", archived_at_ms=when)
                else:
                    raise RuntimeError("program_durable_transition_invalid")
                revision += 1
                row["revision"] = revision
                row["updated_at_ms"] = when
            result.append(row)
        return result

    def get(self, *, tenant_id: str, business_id: str, program_id: str) -> dict[str, object]:
        program_id = _required(program_id, "id")
        rows = self._records(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        if not rows:
            raise KeyError("program_not_found")
        if len(rows) != 1:
            raise RuntimeError("program_duplicate_publication")
        return rows[0]

    def list_for_business(self, *, tenant_id: str, business_id: str, limit: int = 50) -> list[dict[str, object]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("program_limit_invalid")
        rows = [row for row in self._records(tenant_id=tenant_id, business_id=business_id) if row["status"] == "active"]
        if len({row["id"] for row in rows}) != len(rows):
            raise RuntimeError("program_duplicate_publication")
        rows.sort(key=lambda row: (int(row["published_at_ms"]), str(row["id"])), reverse=True)
        return rows[:limit]

    def list_drafts(self, *, tenant_id: str, business_id: str) -> list[dict[str, object]]:
        rows = [row for row in self._records(tenant_id=tenant_id, business_id=business_id) if row["status"] == "draft"]
        rows.sort(key=lambda row: (int(row["created_at_ms"]), str(row["id"])), reverse=True)
        return rows

    def create_draft(self, *, tenant_id: str, business_id: str, actor_id: str,
                     title: str, lessons: object, idempotency_key: str, access_mode: str = "free") -> dict[str, object]:
        if access_mode not in ("free", "paid"):
            raise ValueError("program_access_mode_invalid")
        tenant_id, business_id, actor_id = (_required(tenant_id, "tenant_id"),
                                             _required(business_id, "business_id"),
                                             _required(actor_id, "actor_id"))
        title = _required(title, "title")
        lessons = _lessons(lessons, allow_empty=True, allow_materials=_materials_enabled())
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("program_idempotency_key_invalid")
        draft_id = str(uuid5(NAMESPACE_URL,
            f"businessaios:phase18:program-draft:{tenant_id}:{business_id}:{actor_id}:{idempotency_key}"))
        key = hash_scope_seed("phase18_program_draft", tenant_id, business_id, actor_id, idempotency_key)
        try:
            old = self.get(tenant_id=tenant_id, business_id=business_id, program_id=draft_id)
        except KeyError:
            old = None
        if old is not None:
            initial_facts = [
                dict((event.get("payload") or {}).get("payload") or {})
                for event in self._events.iter_events(
                    tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE,
                )
                if event.get("source") == _SOURCE
                and (event.get("payload") or {}).get("business_id") == business_id
                and (event.get("payload") or {}).get("entity_id") == draft_id
                and (event.get("payload") or {}).get("fact_type") == _DRAFT_CREATED
            ]
            if len(initial_facts) != 1:
                raise RuntimeError("program_durable_creation_invalid")
            initial = initial_facts[0]
            if (initial.get("title") != title or initial.get("lessons") != lessons or initial.get("access_mode", "free") != access_mode
                    or initial.get("created_by_actor_id") != actor_id):
                raise RuntimeError("program_idempotency_conflict")
            if not self._writer.repair_existing(
                tenant_id=tenant_id, business_id=business_id, entity_id=draft_id,
                operation="draft_create", idempotency_key=key,
                fact_type=_DRAFT_CREATED, payload=initial,
                event_metadata={"actor_id": actor_id},
            ):
                raise RuntimeError("program_idempotency_conflict")
            return old
        when = int(time.time() * 1000)
        row = {
            "id": draft_id, "tenant_id": tenant_id, "business_id": business_id,
            "title": title, "status": "draft", "lessons": lessons, "access_mode": access_mode,
            "created_by_actor_id": actor_id, "created_at_ms": when,
            "updated_at_ms": when, "revision": 1, "published_at_ms": None,
        }
        try:
            # Reserve absent -> created before emitting the timestamped fact.
            # A stale parallel creator cannot mint a second immutable origin.
            self._writer.append_transition_once(
                tenant_id=tenant_id, business_id=business_id, entity_id=draft_id,
                expected_state_token="absent", operation="draft_create",
                idempotency_key=key, fact_type=_DRAFT_CREATED, payload=row,
                occurred_at_ms=when, event_metadata={"actor_id": actor_id},
            )
        except RuntimeError as exc:
            if str(exc).startswith("ontology transition rejected: "):
                raise RuntimeError("program_creation_in_progress") from exc
            raise
        return self.get(tenant_id=tenant_id, business_id=business_id, program_id=draft_id)

    def change_draft(self, *, tenant_id: str, business_id: str, actor_id: str,
                     program_id: str, action: str, expected_revision: int,
                     idempotency_key: str, title: str | None = None,
                     lessons: object = None) -> dict[str, object]:
        tenant_id, business_id, actor_id = (_required(tenant_id, "tenant_id"),
                                             _required(business_id, "business_id"),
                                             _required(actor_id, "actor_id"))
        if action not in {"save", "publish", "archive"}:
            raise ValueError("program_draft_action_invalid")
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("program_expected_revision_invalid")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("program_idempotency_key_invalid")
        program_id = _required(program_id, "id")
        if action == "save":
            payload = {"expected_revision": expected_revision,
                       "title": _required(title, "title"),
                       "lessons": _lessons(lessons, allow_empty=True, allow_materials=_materials_enabled())}
        else:
            if title is not None or lessons is not None:
                raise ValueError("program_draft_action_fields_invalid")
            payload = {"expected_revision": expected_revision}
        key = hash_scope_seed("phase18_program_draft_change", tenant_id, business_id, actor_id,
                              program_id, idempotency_key)
        kinds = {"save": _DRAFT_SAVED, "publish": _DRAFT_PUBLISHED, "archive": _DRAFT_ARCHIVED}
        metadata = {"actor_id": actor_id}
        existing = self._writer.find_existing_for_key(
            tenant_id=tenant_id, business_id=business_id, entity_id=program_id,
            operation="draft_" + action, idempotency_key=key,
            fact_type=kinds[action], event_metadata=metadata,
        )
        if existing is not None:
            historical_payload = dict((existing.get("payload") or {}).get("payload") or {})
            if historical_payload != payload:
                raise RuntimeError("program_idempotency_conflict")
            return self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        row = self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        if row["status"] != "draft":
            raise RuntimeError("program_draft_not_editable")
        if row["revision"] != expected_revision:
            raise RuntimeError("program_revision_conflict")
        if action == "save" and not _materials_enabled() and any(item.get("materials") for item in row["lessons"]):
            raise RuntimeError("program_materials_editor_disabled")
        if action == "publish" and not row["lessons"]:
            raise ValueError("program_lessons_count_invalid")
        self._writer.append_transition_once(
            tenant_id=tenant_id, business_id=business_id, entity_id=program_id,
            expected_state_token=f"{expected_revision}:draft",
            operation="draft_" + action, idempotency_key=key,
            fact_type=kinds[action], payload=payload, occurred_at_ms=int(time.time() * 1000),
            event_metadata=metadata,
        )
        return self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)

    def publish(
        self, *, tenant_id: str, business_id: str, actor_id: str,
        title: str, lessons: object, idempotency_key: str,
        access_mode: str = "free",
    ) -> dict[str, object]:
        if access_mode not in {"free", "paid"}:
            raise ValueError("program_access_mode_invalid")
        tenant_id = _required(tenant_id, "tenant_id")
        business_id = _required(business_id, "business_id")
        actor_id = _required(actor_id, "actor_id")
        title = _required(title, "title")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("program_idempotency_key_invalid")
        items = _lessons(lessons, allow_materials=_materials_enabled())
        program_id = str(uuid5(
            NAMESPACE_URL,
            f"businessaios:phase18:program:{tenant_id}:{business_id}:{actor_id}:{idempotency_key}",
        ))
        key = hash_scope_seed(
            "phase18_program_publication", tenant_id, business_id,
            actor_id, idempotency_key,
        )
        try:
            old = self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        except KeyError:
            old = None
        if old is not None:
            if (old["title"] != title or old["lessons"] != items
                    or old["created_by_actor_id"] != actor_id
                    or old.get("access_mode", "free") != access_mode):
                raise RuntimeError("program_idempotency_conflict")
            if not self._writer.repair_existing(
                tenant_id=tenant_id, business_id=business_id, entity_id=program_id,
                operation="publish", idempotency_key=key, fact_type=_PUBLISHED,
                payload=old, event_metadata={"actor_id": actor_id},
            ):
                raise RuntimeError("program_idempotency_conflict")
            return old
        when = int(time.time() * 1000)
        row: dict[str, object] = {
            "id": program_id, "tenant_id": tenant_id, "business_id": business_id,
            "title": title, "status": "active", "lessons": items,
            "access_mode": access_mode,
            "created_by_actor_id": actor_id, "published_at_ms": when,
        }
        try:
            # The shared, payload-independent absent-state guard owns creation.
            # Two same-key requests may generate different timestamps, but
            # only one program origin can reach the canonical Event Spine.
            self._writer.append_transition_once(
                tenant_id=tenant_id, business_id=business_id, entity_id=program_id,
                expected_state_token="absent", operation="publish",
                idempotency_key=key, fact_type=_PUBLISHED, payload=row,
                occurred_at_ms=when, event_metadata={"actor_id": actor_id},
            )
        except RuntimeError as exc:
            if str(exc).startswith("ontology transition rejected: "):
                raise RuntimeError("program_creation_in_progress") from exc
            raise
        return self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)


    def _enrollments(self, *, tenant_id: str, business_id: str,
                     program_id: str | None = None, customer_id: str | None = None) -> list[dict[str, object]]:
        tenant_id = _required(tenant_id, "tenant_id")
        business_id = _required(business_id, "business_id")
        rows = []
        ids = set()
        for event in self._events.iter_events(
            tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE,
        ):
            if event.get("source") != _ENROLL_SOURCE:
                continue
            fact = event.get("payload") or {}
            if not isinstance(fact, dict) or fact.get("business_id") != business_id:
                continue
            if fact.get("fact_type") != _ENROLLED:
                raise RuntimeError("enrollment_unknown_durable_fact")
            data = fact.get("payload")
            if not isinstance(data, dict):
                raise RuntimeError("enrollment_durable_payload_invalid")
            if data.get("tenant_id") != tenant_id or data.get("business_id") != business_id or (
                data.get("id") != fact.get("entity_id")
            ):
                raise RuntimeError("enrollment_durable_scope_invalid")
            if program_id is not None and data.get("program_id") != program_id:
                continue
            if customer_id is not None and data.get("customer_id") != customer_id:
                continue
            if data["id"] in ids:
                raise RuntimeError("enrollment_duplicate_durable_fact")
            ids.add(data["id"])
            if data.get("status") != "awaiting_delivery" or not isinstance(data.get("progress"), list):
                raise RuntimeError("enrollment_durable_status_invalid")
            program = self.get(
                tenant_id=tenant_id, business_id=business_id,
                program_id=_required(data.get("program_id"), "program_id"),
            )
            expected = [{"position": lesson["position"], "status": "pending"}
                        for lesson in program["lessons"]]
            if data["progress"] != expected or program["status"] != "active":
                raise RuntimeError("enrollment_durable_progress_invalid")
            rows.append(dict(data))
        rows.sort(key=lambda item: (int(item["enrolled_at_ms"]), str(item["id"])), reverse=True)
        return rows

    def _require_program_access(
        self, *, tenant_id: str, business_id: str,
        program_id: str, customer_id: str,
        program: dict[str, object] | None = None,
        enrollment: dict[str, object] | None = None,
    ) -> None:
        published = program or self.get(
            tenant_id=tenant_id, business_id=business_id, program_id=program_id,
        )
        if published.get("access_mode", "free") != "paid":
            return
        scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=program_id, customer_id=customer_id)
        authority = getattr(self._paid_access_authority, "require_access", None)
        if enrollment is not None and enrollment.get("commercial_order_id"):
            authority = getattr(self._paid_access_authority, "require_bound_access", None)
            scope["order_id"] = enrollment["commercial_order_id"]
        # Only the server-injected authority can grant access; truthy values are insufficient.
        if not callable(authority):
            raise RuntimeError("program_paid_access_authority_unavailable")
        if authority(**scope) is not True:
            raise RuntimeError("program_paid_entitlement_not_verified")

    def _active_customer(self, tenant_id, business_id, customer_id):
        if self._customers is None:
            raise RuntimeError("enrollment_canonical_customer_owner_unavailable")
        try:
            customer = self._customers.get_customer(
                tenant_id=tenant_id, business_id=business_id, customer_id=customer_id,
            )
        except CustomerNotFound as exc:
            raise KeyError("enrollment_customer_not_found") from exc
        if customer.customer.status is not CustomerStatus.ACTIVE:
            raise RuntimeError("enrollment_customer_not_active")
        return customer

    def enroll_customer(
        self, *, tenant_id: str, business_id: str, actor_id: str,
        program_id: str, customer_id: str, expected_order_id: str | None = None,
    ) -> dict[str, object]:
        # No phantom customers or fabricated message delivery. Resolve the
        # customer through the existing canonical customer lifecycle owner.
        tenant_id = _required(tenant_id, "tenant_id")
        business_id = _required(business_id, "business_id")
        actor_id = _required(actor_id, "actor_id")
        try:
            program_id = str(UUID(_required(program_id, "program_id")))
            customer_id = str(UUID(_required(customer_id, "customer_id")))
        except ValueError as exc:
            raise ValueError("enrollment_identifier_invalid") from exc
        scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        access_scope = dict(scope, customer_id=customer_id)
        program = self.get(**scope)
        if program["status"] != "active":
            raise RuntimeError("enrollment_program_not_active")
        self._active_customer(tenant_id, business_id, customer_id)
        identity = str(uuid5(NAMESPACE_URL,
            f"businessaios:phase18:enrollment:{tenant_id}:{business_id}:{program_id}:{customer_id}",
        ))
        for row in self._enrollments(**scope):
            if row["id"] == identity:
                if expected_order_id is not None and row.get("commercial_order_id") != expected_order_id:
                    raise RuntimeError("enrollment_order_mismatch")
                self._require_program_access(**access_scope, program=program, enrollment=row)
                return row
        self._require_program_access(**access_scope, program=program)
        now = int(time.time() * 1000)
        row = {
            "id": identity, "tenant_id": tenant_id, "business_id": business_id,
            "program_id": program_id, "customer_id": customer_id,
            "status": "awaiting_delivery",
            "progress": [{"position": lesson["position"], "status": "pending"}
                         for lesson in program["lessons"]],
            "enrolled_at_ms": now,
        }
        bind_order = getattr(self._paid_access_authority, "enrollment_order", None)
        if program.get("access_mode") == "paid" and callable(bind_order):
            row["commercial_order_id"] = bind_order(**access_scope)
        if expected_order_id is not None and row.get("commercial_order_id") != expected_order_id:
            raise RuntimeError("enrollment_order_mismatch")
        key = hash_scope_seed(
            "phase18_program_enrollment", tenant_id, business_id, program_id, customer_id,
        )
        try:
            # Same customer/program may race across workers. The canonical
            # absent-state guard excludes a second timestamped enrollment.
            self._enrollment_writer.append_transition_once(
                tenant_id=tenant_id, business_id=business_id, entity_id=identity,
                expected_state_token="absent", operation="enroll",
                idempotency_key=key, fact_type=_ENROLLED,
                payload=row, occurred_at_ms=now,
                event_metadata={"actor_id": actor_id},
            )
        except RuntimeError as exc:
            if str(exc).startswith("ontology transition rejected: "):
                raise RuntimeError("enrollment_creation_in_progress") from exc
            raise
        return self.get_enrollment(**scope, enrollment_id=identity)

    def list_lesson_provider_outcomes(
        self, *, tenant_id: str, business_id: str, program_id: str,
        enrollment_id: str,
    ) -> list[dict[str, object]]:
        enrollment = self.get_enrollment(
            tenant_id=tenant_id, business_id=business_id,
            program_id=program_id, enrollment_id=enrollment_id,
        )
        outcomes = []
        for event in self._events.iter_events(
            tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE,
        ):
            if event.get("source") != _DELIVERY_SOURCE:
                continue
            fact = event.get("payload") or {}
            if fact.get("business_id") != business_id or fact.get("entity_id") != enrollment_id:
                continue
            if fact.get("fact_type") != _PROVIDER_ACCEPTED:
                raise RuntimeError("program_delivery_durable_fact_invalid")
            payload = fact.get("payload")
            if not isinstance(payload, dict) or (
                payload.get("tenant_id") != tenant_id
                or payload.get("business_id") != business_id
                or payload.get("program_id") != program_id
                or payload.get("enrollment_id") != enrollment_id
                or payload.get("customer_id") != enrollment["customer_id"]
                or payload.get("status") != "provider_accepted"
            ):
                raise RuntimeError("program_delivery_durable_payload_invalid")
            outcomes.append(dict(payload))
        outcomes.sort(key=lambda item: (int(item["recorded_at_ms"]), str(item["approval_id"])))
        return outcomes

    def _authorized_enrollment(self, *, tenant_id, business_id, program_id, enrollment_id):
        scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        enrollment = self.get_enrollment(**scope, enrollment_id=enrollment_id)
        self._require_program_access(**scope, customer_id=enrollment["customer_id"], enrollment=enrollment)
        return enrollment

    def record_provider_acceptance(
        self, *, tenant_id: str, business_id: str, program_id: str,
        enrollment_id: str, lesson_position: int, provider_key: str,
        approval_id: str, decision_id: str, provider_message_id: str,
        history_id: str, recorded_at_ms: int,
    ) -> dict[str, object]:
        """Only a verifier supplied with server-held provider proof calls this."""
        enrollment = self._authorized_enrollment(tenant_id=tenant_id, business_id=business_id,
                                                 program_id=program_id, enrollment_id=enrollment_id)
        if type(lesson_position) is not int or not 1 <= lesson_position <= len(enrollment["progress"]):
            raise ValueError("program_lesson_position_invalid")
        provider_key = _required(provider_key, "provider_key")
        approval_id = _required(approval_id, "approval_id")
        decision_id = _required(decision_id, "decision_id")
        provider_message_id = _required(provider_message_id, "provider_message_id", maximum=512)
        history_id = _required(history_id, "history_id", maximum=512)
        if type(recorded_at_ms) is not int or recorded_at_ms < 1:
            raise ValueError("program_delivery_provider_timestamp_invalid")
        prior = self.list_lesson_provider_outcomes(
            tenant_id=tenant_id, business_id=business_id,
            program_id=program_id, enrollment_id=enrollment_id,
        )
        for row in prior:
            if row["lesson_position"] != lesson_position:
                continue
            if row["approval_id"] == approval_id and row["provider_message_id"] == provider_message_id:
                if (row["provider_key"] != provider_key or row["decision_id"] != decision_id
                        or row["history_id"] != history_id):
                    raise RuntimeError("program_lesson_provider_acceptance_provenance_conflict")
                return row
            raise RuntimeError("program_lesson_already_provider_accepted")
        when = recorded_at_ms
        row = {
            "tenant_id": tenant_id, "business_id": business_id,
            "program_id": program_id, "enrollment_id": enrollment_id,
            "customer_id": enrollment["customer_id"],
            "lesson_position": lesson_position,
            "provider_key": provider_key, "approval_id": approval_id,
            "decision_id": decision_id, "provider_message_id": provider_message_id,
            "history_id": history_id,
            "status": "provider_accepted",
            "recipient_delivery_confirmed": False,
            "lesson_completion_confirmed": False,
            "recorded_at_ms": when,
        }
        key = hash_scope_seed(
            "phase18_program_lesson_provider_acceptance", tenant_id,
            business_id, enrollment_id, str(lesson_position), approval_id,
        )
        try:
            # Only one provider acceptance may win per enrollment and lesson,
            # even if competing approvals both read an empty outcome projection.
            # Reuse the canonical transition claim, not a second delivery store.
            self._delivery_writer.append_transition_once(
                tenant_id=tenant_id, business_id=business_id,
                entity_id=enrollment_id,
                expected_state_token=f"lesson:{lesson_position}:provider_unconfirmed",
                operation="provider_accepted", idempotency_key=key,
                fact_type=_PROVIDER_ACCEPTED, payload=row, occurred_at_ms=when,
                event_metadata={"decision_id": decision_id, "evidence_ids": [history_id]},
            )
        except RuntimeError as exc:
            if str(exc).startswith("ontology transition rejected: "):
                raise RuntimeError("program_lesson_already_provider_accepted") from exc
            raise
        return row

    def list_lesson_completions(self, *, tenant_id: str, business_id: str, program_id: str, enrollment_id: str) -> list[dict[str, object]]:
        self.get_enrollment(tenant_id=tenant_id, business_id=business_id, program_id=program_id, enrollment_id=enrollment_id)
        rows = []
        for event in self._events.iter_events(tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE):
            fact = event.get("payload") or {}
            if (event.get("source") == _COMPLETION_SOURCE and fact.get("fact_type") == _COMPLETED
                    and fact.get("business_id") == business_id and fact.get("entity_id") == enrollment_id
                    and (fact.get("payload") or {}).get("program_id") == program_id):
                rows.append(dict(fact["payload"]))
        return sorted(rows, key=lambda row: int(row["lesson_position"]))

    def commercial_completion_evidence(
        self, *, tenant_id: str, business_id: str, program_id: str, enrollment_id: str,
    ) -> dict[str, Any] | None:
        """Read complete, owner-attested lesson lineage; never infer delivery from payment."""
        scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=program_id, enrollment_id=enrollment_id)
        enrollment = self.get_enrollment(**scope)
        if not enrollment.get("commercial_order_id"):
            return None
        expected = {item["position"] for item in enrollment["progress"]}
        accepted = self.list_lesson_provider_outcomes(**scope)
        completed = self.list_lesson_completions(**scope)
        if ({row["lesson_position"] for row in accepted} != expected
                or {row["lesson_position"] for row in completed} != expected):
            return None
        if len(accepted) != len(expected) or len(completed) != len(expected):
            raise RuntimeError("commercial_completion_duplicate_lesson_evidence")
        by_position = {row["lesson_position"]: row for row in accepted}
        for row in completed:
            sent = by_position[row["lesson_position"]]
            if (row.get("tenant_id") != tenant_id or row.get("business_id") != business_id
                    or row.get("customer_id") != enrollment["customer_id"]
                    or row.get("enrollment_id") != enrollment_id
                    or row.get("status") != "completed"
                    or row.get("completion_source") != "owner_confirmed"
                    or not row.get("decision_id") or not sent.get("history_id")
                    or int(row["recorded_at_ms"]) < int(sent["recorded_at_ms"])):
                raise RuntimeError("commercial_completion_lesson_provenance_invalid")
        return {"receipt_id": enrollment_id,
                "recorded_at_ms": max(int(row["recorded_at_ms"]) for row in completed)}

    def _reconcile_paid_completion(self, *, tenant_id: str, business_id: str,
                                   program_id: str, enrollment_id: str) -> None:
        reconcile = getattr(self._paid_access_authority, "reconcile_program_completion", None)
        if callable(reconcile):
            reconcile(tenant_id=tenant_id, business_id=business_id,
                      program_id=program_id, enrollment_id=enrollment_id)

    def lesson_completion_summary(self, *, tenant_id: str, business_id: str) -> dict[str, object]:
        rows = [dict(fact["payload"]) for event in self._events.iter_events(
                    tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE)
                if event.get("source") == _COMPLETION_SOURCE and (fact := event.get("payload") or {}).get("fact_type") == _COMPLETED
                and fact.get("business_id") == business_id]
        return {"lessons_completed": len(rows), "learners": len({row["enrollment_id"] for row in rows}),
                "last_completed_at_ms": max((int(row["recorded_at_ms"]) for row in rows), default=None)}

    def record_lesson_completion(
        self, *, tenant_id: str, business_id: str, program_id: str, enrollment_id: str,
        lesson_position: int, attested_by: str, decision_id: str, recorded_at_ms: int,
        completion_source: str = "owner_confirmed",
    ) -> dict[str, object]:
        """P3-44: canonical completion. Called only by the executor op after DecisionCore; requires
        a provider-accepted send of that lesson first. One completion per enrollment and lesson."""
        scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=program_id, enrollment_id=enrollment_id)
        enrollment = self.get_enrollment(**scope)
        if completion_source == "customer_confirmed":
            from crm.customer_registry import CustomerRegistry

            if (not CustomerRegistry.is_active_customer(self._events, tenant_id=tenant_id, business_id=business_id, customer_id=attested_by)
                    or attested_by != enrollment["customer_id"] or enrollment.get("commercial_order_id")
                    or self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id).get("access_mode", "free") != "free"):
                raise RuntimeError("program_customer_completion_requires_free_enrollment")
        elif completion_source != "owner_confirmed":
            raise ValueError("program_completion_source_invalid")
        if type(lesson_position) is not int or not 1 <= lesson_position <= len(enrollment["progress"]):
            raise ValueError("program_lesson_position_invalid")
        decision_id = _required(decision_id, "decision_id")
        attested_by = _required(attested_by, "attested_by")
        accepted = [row for row in self.list_lesson_provider_outcomes(**scope) if row["lesson_position"] == lesson_position]
        if len(accepted) != 1:
            raise RuntimeError("program_lesson_not_provider_accepted")
        if type(recorded_at_ms) is not int or recorded_at_ms < int(accepted[0]["recorded_at_ms"]):
            raise ValueError("program_lesson_completion_timestamp_invalid")
        for row in self.list_lesson_completions(**scope):
            if row["lesson_position"] == lesson_position:
                self._reconcile_paid_completion(**scope)
                return row
        row = {"tenant_id": tenant_id, "business_id": business_id, "program_id": program_id,
               "enrollment_id": enrollment_id, "customer_id": enrollment["customer_id"],
               "lesson_position": lesson_position, "status": "completed",
               "completion_source": completion_source, "attested_by": attested_by,
               "decision_id": decision_id, "recorded_at_ms": int(recorded_at_ms)}
        try:
            self._completion_writer.append_transition_once(
                tenant_id=tenant_id, business_id=business_id, entity_id=enrollment_id,
                expected_state_token=f"lesson:{lesson_position}:completion_unconfirmed",
                operation="lesson_completed",
                idempotency_key=hash_scope_seed("phase18_program_lesson_completion", tenant_id, business_id,
                                                enrollment_id, str(lesson_position)),
                fact_type=_COMPLETED, payload=row, occurred_at_ms=int(recorded_at_ms),
                event_metadata={"decision_id": decision_id, "evidence_ids": [accepted[0]["history_id"]]})
        except RuntimeError as exc:
            if not str(exc).startswith("ontology transition rejected: "):
                raise
        result = next(r for r in self.list_lesson_completions(**scope) if r["lesson_position"] == lesson_position)
        self._reconcile_paid_completion(**scope)
        return result

    @staticmethod
    def supports_lesson_message(lesson):
        # Only pass on owner-provided links. Never dereference a URL or expose an internal asset ID.
        for item in (lesson, *(lesson.get("materials") or [])):
            if item["content_kind"] == "text":
                continue
            ref = item["content_ref"]
            if media_library.is_reference(ref):
                if media_library.links_ready():
                    continue
                return False
            try:
                url = urlsplit(ref)
                if (url.scheme != "https" or not url.hostname or "@" in url.netloc or url.port == 0
                        or "\\" in ref or any(c.isspace() for c in ref)):
                    return False
            except ValueError:
                return False
        return True

    def lesson_send_plan(
        self, *, tenant_id: str, business_id: str, program_id: str,
        enrollment_id: str, lesson_position: int, channel: str, pending_only: bool = False,
    ) -> dict[str, object]:
        """Prepare an owner-reviewable draft; never execute or attest delivery.

        The recipient is read from the existing customer identity owner, not
        from a caller-controlled destination. The existing /actions/execute
        and approval path remains the sole external-write authority.
        """
        if type(lesson_position) is not int or lesson_position < 1:
            raise ValueError("program_lesson_position_invalid")
        channel = _required(channel, "delivery_channel", maximum=40).lower()
        provider_key = _LESSON_MESSAGE_CHANNELS.get(channel)
        if provider_key is None:
            raise ValueError("program_delivery_channel_unsupported")
        enrollment = self._authorized_enrollment(tenant_id=tenant_id, business_id=business_id,
                                                 program_id=program_id, enrollment_id=enrollment_id)
        if pending_only and any(row["lesson_position"] == lesson_position for row in self.list_lesson_provider_outcomes(
                tenant_id=tenant_id, business_id=business_id, program_id=program_id, enrollment_id=enrollment_id)):
            raise RuntimeError("program_lesson_already_provider_accepted")
        customer = self._active_customer(tenant_id, business_id, enrollment["customer_id"])
        identities = [
            identity for identity in customer.identities
            if identity.channel == channel
            and identity.status is CustomerIdentityStatus.ACTIVE
        ]
        if len(identities) != 1:
            raise RuntimeError(
                "program_delivery_identity_missing" if not identities
                else "program_delivery_identity_ambiguous"
            )
        program = self.get(
            tenant_id=tenant_id, business_id=business_id, program_id=program_id,
        )
        matches = [item for item in program["lessons"] if item["position"] == lesson_position]
        if len(matches) != 1:
            raise KeyError("program_lesson_not_found")
        lesson = matches[0]
        materials = list(lesson.get("materials") or [])
        if not self.supports_lesson_message(lesson):
            raise RuntimeError("program_lesson_media_delivery_not_connected")
        # The exact approved message is the immutable correlation carrier.
        # Even two identical lessons for one recipient must never share an
        # approval/provider receipt. This is source-owned, not user-supplied.
        lesson_marker = uuid5(
            NAMESPACE_URL,
            f"businessaios:lesson-message:{tenant_id}:{business_id}:"
            f"{program['id']}:{enrollment['id']}:{lesson_position}",
        ).hex

        def content(index: int, item: dict[str, object]) -> object:
            if not media_library.is_reference(item["content_ref"]):
                return item["content_ref"]
            return media_library.lesson_link(tenant_id=tenant_id, business_id=business_id, enrollment_id=enrollment["id"],
                                             position=lesson_position, index=index)

        message = (
            f'Программа: {program["title"]}\n'
            f'Урок {lesson_position}: {lesson["title"]}\n'
            f'{content(0, lesson)}\n'
            + "".join(f'{item["title"]}: {content(index, item)}\n' for index, item in enumerate(materials, 1))
            + f'Код материала: {lesson_marker}'
        )
        if channel in PRIVATE_PROGRAM_RECIPIENTS:
            message += "\nЧтобы открыть свои программы, отправьте /my_programs."
        if len(message) > 3072 or channel in {"instagram", "messenger"} and len(message.encode("utf-16-le")) // 2 > 1000:
            raise ValueError("program_lesson_message_too_long")
        return {
            "program_id": program["id"], "enrollment_id": enrollment["id"],
            "customer_id": enrollment["customer_id"], "lesson_position": lesson_position,
            "channel": channel, "provider_key": provider_key,
            "recipient": identities[0].external_subject, "text": message,
            "action_type": "send_message@v1", "execution_allowed": False,
            "status": "requires_owner_review_and_approval",
            "next_boundary": "/actions/execute",
        }

    def lesson_file(self, *, tenant_id: str, business_id: str, enrollment_id: str, position: int, index: int, signature: str) -> tuple[str, str]:
        """(reference, title) behind a personal link. The customer and the paid access are checked again on every request."""
        if not media_library.lesson_link_valid(signature, tenant_id=tenant_id, business_id=business_id, enrollment_id=enrollment_id,
                                               position=position, index=index):
            raise PermissionError("program_file_link_invalid")
        rows = [row for row in self._enrollments(tenant_id=tenant_id, business_id=business_id) if row["id"] == enrollment_id]
        if len(rows) != 1:
            raise KeyError("program_enrollment_not_found")
        scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=rows[0]["program_id"])
        self._active_customer(tenant_id, business_id, rows[0]["customer_id"])
        self._require_program_access(**scope, customer_id=rows[0]["customer_id"], enrollment=rows[0])
        lesson = next((item for item in self.get(**scope)["lessons"] if item["position"] == position), None)
        items = [] if lesson is None else [lesson, *(lesson.get("materials") or [])]
        if not 0 <= index < len(items) or not media_library.is_reference(items[index]["content_ref"]):
            raise KeyError("program_lesson_not_found")
        return items[index]["content_ref"], items[index]["title"]

    def media_references(self, *, tenant_id: str, business_id: str) -> set[str]:
        """Stored files still used by any program of the business, archived ones included."""
        return {item["content_ref"] for row in self._records(tenant_id=tenant_id, business_id=business_id) for lesson in row["lessons"]
                for item in (lesson, *(lesson.get("materials") or [])) if media_library.is_reference(item["content_ref"])}

    def get_enrollment(
        self, *, tenant_id: str, business_id: str, program_id: str,
        enrollment_id: str,
    ) -> dict[str, object]:
        # Authorize the parent first, including on the read-only lesson and
        # outcome routes; an enrollment ID must never bypass program scope.
        self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        rows = [row for row in self._enrollments(
            tenant_id=tenant_id, business_id=business_id, program_id=program_id,
        ) if row["id"] == enrollment_id]
        if not rows:
            raise KeyError("program_enrollment_not_found")
        if len(rows) != 1:
            raise RuntimeError("enrollment_duplicate_durable_fact")
        return rows[0]

    def list_enrollments(
        self, *, tenant_id: str, business_id: str, program_id: str,
    ) -> list[dict[str, object]]:
        # Check the parent first, so no other-business program can be probed.
        self.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
        return self._enrollments(
            tenant_id=tenant_id, business_id=business_id, program_id=program_id,
        )


    def _customer_enrollment_scope(self, *, tenant_id: str, business_id: str, channel: str, external_subject: str, provider_account_id=None):
        """Use the CRM's active verified binding, never a caller-provided customer ID."""
        from crm.customer_registry import CustomerRegistry

        customer = CustomerRegistry.active_identity_owner(self._events, tenant_id=tenant_id, business_id=business_id,
                                                          channel=channel, external_subject=external_subject, provider_account_id=provider_account_id)
        if not customer:
            return None, []
        return customer, self._enrollments(tenant_id=tenant_id, business_id=business_id, customer_id=customer)

    def customer_program_progress(self, *, tenant_id: str, business_id: str, channel: str, external_subject: str,
                                  page: int = 0, enrollment_id: str | None = None, page_size: int = 5, provider_account_id=None):
        """Only an enrollee's own progress metadata; never expose protected materials, receipts or PII."""
        if type(page) is not int or not 0 <= page <= 999999 or not 1 <= page_size <= 6:
            raise ValueError("program_customer_page_invalid")
        customer, rows = self._customer_enrollment_scope(tenant_id=tenant_id, business_id=business_id,
                                                         channel=channel, external_subject=external_subject, provider_account_id=provider_account_id)
        selected = rows if enrollment_id is None else [row for row in rows if row["id"] == enrollment_id]
        if enrollment_id is not None and len(selected) != 1:
            raise KeyError("program_customer_enrollment_unavailable")

        def progress(row):
            parent = self.get(tenant_id=tenant_id, business_id=business_id, program_id=row["program_id"])
            scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=row["program_id"], enrollment_id=row["id"])
            accepted = {item["lesson_position"] for item in self.list_lesson_provider_outcomes(**scope)}
            completed = {item["lesson_position"] for item in self.list_lesson_completions(**scope)}
            free = parent.get("access_mode", "free") == "free" and not row.get("commercial_order_id")
            lessons = [{"position": lesson["position"], "title": lesson["title"],
                        "status": "completed" if lesson["position"] in completed else "delivered" if lesson["position"] in accepted else "pending",
                        "can_complete": free and lesson["position"] in accepted and lesson["position"] not in completed}
                       for lesson in parent["lessons"]]
            return {"id": row["id"], "title": parent["title"], "completed": len(completed), "total": len(lessons),
                    "free": free, "lessons": lessons,
                    **({"continuation": lesson_continuation((lesson["position"] for lesson in lessons), accepted, completed)} if free else {})}

        if enrollment_id is not None:
            summary = progress(selected[0])
            lessons = summary.pop("lessons")
            # Paid progress stays historical metadata. The messenger doesn't
            # receive protected lesson titles/content or grant access from it.
            if not summary["free"]:
                if page:
                    raise ValueError("program_customer_page_invalid")
                return {"item": summary, "lessons": [], "page": 0, "pages": 1}
            count = max(1, (len(lessons) + page_size - 1) // page_size)
            if page >= count:
                raise ValueError("program_customer_page_invalid")
            return {"item": summary, "lessons": lessons[page*page_size:(page+1)*page_size], "page": page, "pages": count}
        count = max(1, (len(rows) + page_size - 1) // page_size)
        if page >= count:
            raise ValueError("program_customer_page_invalid")
        items = []
        for row in rows[page*page_size:(page+1)*page_size]:
            summary = progress(row)
            summary.pop("lessons")
            items.append(summary)
        return {"items": items, "page": page, "pages": count, "identity_verified": customer is not None}

    def complete_customer_lesson(self, *, tenant_id: str, business_id: str, channel: str, external_subject: str,
                                 enrollment_id: str, lesson_position: int, decision_id: str, recorded_at_ms: int, provider_account_id=None):
        """Free-program self-attestation on the same canonical completion owner.

        Paid fulfillment retains its owner-confirmed commercial evidence rule;
        customer clicks can never mark a paid order fulfilled.
        """
        customer, rows = self._customer_enrollment_scope(tenant_id=tenant_id, business_id=business_id,
                                                         channel=channel, external_subject=external_subject, provider_account_id=provider_account_id)
        selected = [row for row in rows if row["id"] == enrollment_id]
        if not customer or len(selected) != 1:
            raise KeyError("program_customer_enrollment_unavailable")
        row = selected[0]
        return self.record_lesson_completion(tenant_id=tenant_id, business_id=business_id, program_id=row["program_id"],
                                             enrollment_id=enrollment_id, lesson_position=lesson_position, attested_by=customer,
                                             decision_id=decision_id, recorded_at_ms=recorded_at_ms, completion_source="customer_confirmed")


__all__ = ["CANON_PHASE18_PROGRAM_PUBLICATION_OWNER", "ProgramPublicationRegistry"]
