from __future__ import annotations

from dataclasses import replace
from typing import Any

from application.ontology import read_event_fact_rows
from application.organization.facts import (
    ORGANIZATION_ARCHIVED,
    ORGANIZATION_CREATED,
    ORGANIZATION_FACT_TYPES,
    ORGANIZATION_UPDATED,
)
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from contracts.organization import Organization, OrganizationNotFound, OrganizationStatus

CANON_ORGANIZATION_PROJECTOR = True


class OrganizationProjector:
    """Read-only Organization projection over the canonical EventStore chronology."""

    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, organization_id: str | None = None) -> list[dict[str, Any]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=ORGANIZATION_FACT_TYPES, entity_id=organization_id,
        )

    def get(self, *, tenant_id: str, business_id: str, organization_id: str) -> Organization:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, organization_id=organization_id)
        created = next((row for row in facts if row["fact_type"] == ORGANIZATION_CREATED), None)
        if created is None:
            raise OrganizationNotFound(f"organization not found: {organization_id}")
        payload = created["payload"]
        organization = Organization(
            organization_id=str(organization_id),
            tenant_id=str(tenant_id),
            business_id=str(business_id),
            name=payload.get("name"),
            organization_type=payload.get("organization_type"),
            timezone_name=payload.get("timezone_name"),
            created_at_ms=created["event_time_ms"],
            updated_at_ms=created["event_time_ms"],
        )
        for row in facts:
            if row is created:
                continue
            if row["fact_type"] == ORGANIZATION_UPDATED:
                update = row["payload"]
                organization = replace(
                    organization,
                    name=update.get("name", organization.name),
                    organization_type=update.get("organization_type", organization.organization_type),
                    timezone_name=update.get("timezone_name", organization.timezone_name),
                    updated_at_ms=max(organization.updated_at_ms, row["event_time_ms"]),
                )
            elif row["fact_type"] == ORGANIZATION_ARCHIVED:
                organization = replace(
                    organization,
                    status=OrganizationStatus.ARCHIVED,
                    updated_at_ms=max(organization.updated_at_ms, row["event_time_ms"]),
                    archived_at_ms=row["event_time_ms"],
                )
        return organization

    def business_ids(self, *, tenant_id: str) -> tuple[str, ...]:
        """Read-only list from canonical Organization facts, never request input."""
        found = {str(dict(ev.get("payload") or {}).get("business_id") or "")
                 for ev in self._events.iter_events(tenant_id=str(tenant_id), start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE)
                 if str(dict(ev.get("payload") or {}).get("fact_type") or "") in ORGANIZATION_FACT_TYPES}
        return tuple(sorted(found - {""}))

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Organization, ...]:
        ids = sorted({row["entity_id"] for row in self._facts(tenant_id=tenant_id, business_id=business_id)})
        return tuple(self.get(tenant_id=tenant_id, business_id=business_id, organization_id=value) for value in ids)


def active_businesses(event_store: Any, *, tenant_id: str) -> dict[str, str]:
    """Canonical active Organizations provide the allowed business-picker options."""
    projector = OrganizationProjector(event_store)
    found: dict[str, str] = {}
    for business_id in projector.business_ids(tenant_id=tenant_id):
        active = [item for item in projector.list_for_business(tenant_id=tenant_id, business_id=business_id)
                  if item.status is OrganizationStatus.ACTIVE]
        if active:
            own = next((item for item in active if item.organization_id == business_id), active[0])
            found[business_id] = str(own.name or business_id)
    return found


def durable_experiment_owner(store, tenant, business, actor):
    from core.admin.roles_read_model import role_bindings

    if not (store and tenant and business and actor and business in active_businesses(store, tenant_id=tenant)):
        return False
    grants = role_bindings(store, tenant_id=tenant, user_id=actor)
    return "owner" in grants.get(business, set()) | grants.get("", set())


__all__ = [
    "CANON_ORGANIZATION_PROJECTOR",
    "ORGANIZATION_ARCHIVED",
    "ORGANIZATION_CREATED",
    "ORGANIZATION_FACT_TYPES",
    "ORGANIZATION_UPDATED",
    "OrganizationProjector", "active_businesses", "durable_experiment_owner",
]
