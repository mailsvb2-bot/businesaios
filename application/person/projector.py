from __future__ import annotations

from dataclasses import replace
from typing import Any

from application.ontology import read_event_fact_rows
from contracts.person import Person, PersonNotFound, PersonStatus

PERSON_CREATED = "person.created"
PERSON_ARCHIVED = "person.archived"
PERSON_FACT_TYPES = frozenset({PERSON_CREATED, PERSON_ARCHIVED})

CANON_PERSON_PROJECTOR = True


class PersonProjector:
    """Read-only Person projection over canonical EventStore facts."""

    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, person_id: str | None = None) -> list[dict[str, object]]:
        return read_event_fact_rows(
            self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=PERSON_FACT_TYPES, entity_id=person_id,
            include_payload=False,
        )

    def get(self, *, tenant_id: str, business_id: str, person_id: str) -> Person:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, person_id=person_id)
        created = next((row for row in facts if row["fact_type"] == PERSON_CREATED), None)
        if created is None:
            raise PersonNotFound(f"person not found: {person_id}")
        person = Person(person_id=str(person_id), tenant_id=str(tenant_id), business_id=str(business_id), created_at_ms=int(created["event_time_ms"]), updated_at_ms=int(created["event_time_ms"]))
        for row in facts:
            if row["fact_type"] == PERSON_ARCHIVED:
                person = replace(person, status=PersonStatus.ARCHIVED, updated_at_ms=max(person.updated_at_ms, int(row["event_time_ms"])), archived_at_ms=int(row["event_time_ms"]))
        return person

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Person, ...]:
        ids = sorted({str(row["entity_id"]) for row in self._facts(tenant_id=tenant_id, business_id=business_id)})
        return tuple(self.get(tenant_id=tenant_id, business_id=business_id, person_id=value) for value in ids)


__all__ = ["CANON_PERSON_PROJECTOR", "PERSON_ARCHIVED", "PERSON_CREATED", "PERSON_FACT_TYPES", "PersonProjector"]
