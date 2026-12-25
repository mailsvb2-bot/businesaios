from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from application.ontology import EventFactLifecycleWriter
from application.organization.facts import ORGANIZATION_ARCHIVED, ORGANIZATION_CREATED, ORGANIZATION_UPDATED
from application.organization.projector import OrganizationProjector
from contracts.organization import Organization, OrganizationStatus
from reliability.idempotency_contract import IdempotencyStore

CANON_ORGANIZATION_LIFECYCLE_OWNER = True


class OrganizationRegistry:
    """Single Organization lifecycle writer backed by the canonical EventStore."""

    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = OrganizationProjector(event_store)
        self._writer = EventFactLifecycleWriter(
            event_store=event_store,
            idempotency_store=idempotency_store,
            namespace="organization_fact",
            source="organization_registry",
            id_prefix="organization",
        )

    @staticmethod
    def _time(value: int | None) -> int:
        return int(time.time() * 1000) if value is None else max(0, int(value))

    def _persist(
        self, *, tenant_id: str, business_id: str, organization_id: str,
        idempotency_key: str, operation: str, fact_type: str,
        payload: dict[str, object], event_metadata: dict[str, object] | None,
        when: int, unchanged: bool = False,
    ) -> Organization:
        """One canonical lifecycle write/repair contract for all mutations."""
        scope = dict(
            tenant_id=tenant_id, business_id=business_id,
            entity_id=organization_id, operation=operation,
            idempotency_key=idempotency_key, fact_type=fact_type,
            payload=payload, event_metadata=event_metadata,
        )
        if unchanged:
            self._writer.repair_existing(**scope)
        else:
            self._writer.append_once(**scope, occurred_at_ms=when)
        return self._projector.get(
            tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
        )

    def create(
        self, *, tenant_id: str, business_id: str, organization_id: str,
        idempotency_key: str, name: str | None = None,
        organization_type: str | None = None, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None, timezone_name: str | None = None,
    ) -> Organization:
        when = self._time(occurred_at_ms)
        candidate = Organization(
            organization_id=organization_id, tenant_id=tenant_id, business_id=business_id,
            name=name, organization_type=organization_type, timezone_name=timezone_name,
            created_at_ms=when, updated_at_ms=when,
        )
        try:
            current = self._projector.get(
                tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
            )
        except LookupError:
            current = None
        payload = {"name": candidate.name, "organization_type": candidate.organization_type,
                   **({"timezone_name": candidate.timezone_name} if candidate.timezone_name else {})}
        if current is not None and (
            current.name != candidate.name or current.organization_type != candidate.organization_type
            or (candidate.timezone_name is not None and current.timezone_name != candidate.timezone_name)
        ):
            raise ValueError("organization already exists with different identity metadata")
        return self._persist(
            tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
            idempotency_key=idempotency_key, operation="create", fact_type=ORGANIZATION_CREATED,
            payload=payload, event_metadata=event_metadata, when=when, unchanged=current is not None,
        )

    def update(
        self, *, tenant_id: str, business_id: str, organization_id: str,
        idempotency_key: str, name: str | None = None,
        organization_type: str | None = None, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None, timezone_name: str | None = None,
    ) -> Organization:
        current = self._projector.get(
            tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
        )
        if current.status is OrganizationStatus.ARCHIVED:
            raise ValueError("archived organization cannot be updated")
        candidate = replace(
            current, name=current.name if name is None else name,
            organization_type=current.organization_type if organization_type is None else organization_type,
            timezone_name=current.timezone_name if timezone_name is None else timezone_name,
            updated_at_ms=max(current.updated_at_ms + 1, self._time(occurred_at_ms)),
        )
        return self._persist(
            tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
            idempotency_key=idempotency_key, operation="update", fact_type=ORGANIZATION_UPDATED,
            payload={"name": candidate.name, "organization_type": candidate.organization_type,
                     **({"timezone_name": candidate.timezone_name} if candidate.timezone_name else {})},
            event_metadata=event_metadata, when=candidate.updated_at_ms,
            unchanged=candidate.name == current.name and candidate.organization_type == current.organization_type
            and candidate.timezone_name == current.timezone_name,
        )

    def archive(
        self, *, tenant_id: str, business_id: str, organization_id: str,
        idempotency_key: str, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Organization:
        current = self._projector.get(
            tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
        )
        return self._persist(
            tenant_id=tenant_id, business_id=business_id, organization_id=organization_id,
            idempotency_key=idempotency_key, operation="archive", fact_type=ORGANIZATION_ARCHIVED,
            payload={}, event_metadata=event_metadata,
            when=max(current.updated_at_ms, self._time(occurred_at_ms)),
            unchanged=current.status is OrganizationStatus.ARCHIVED,
        )

    def get(self, *, tenant_id: str, business_id: str, organization_id: str) -> Organization:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, organization_id=organization_id)

    def get_business_organization(self, *, tenant_id: str, business_id: str) -> Organization:
        """Resolve the business organization via the canonical registry owner."""
        return self.get(tenant_id=tenant_id, business_id=business_id, organization_id=business_id)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Organization, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


def business_organization(registry: OrganizationRegistry, *, tenant_id: str, business_id: str) -> Organization | None:
    """Read canonical business organization (business ID is its stable identity)."""
    try:
        return registry.get_business_organization(tenant_id=tenant_id, business_id=business_id)
    except LookupError:
        return None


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


# P5-3: ONE owner of the business timezone = the Organization (canonical EventStore, tenant+business scoped,
# single writer). Every block reads it through business_timezone(); onboarding settings and business_admin
# profile facts are only one-time migration inputs (business_timezone_v1), never written again for timezone.
TIMEZONE_MIGRATION_VERSION = "business_timezone_v1"
DEFAULT_TENANT_TIMEZONE = "Europe/Moscow"


def business_timezone_canonical() -> bool:
    from config.env_flags import env_bool

    return env_bool("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", False)  # default OFF: legacy profile timezone


def tenant_default_timezone() -> str:
    """Fallback when the business has no timezone yet (BAI_TENANT_DEFAULT_TIMEZONE, else Europe/Moscow)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from config.env_flags import env_str

    raw = env_str("BAI_TENANT_DEFAULT_TIMEZONE", "").strip()
    try:
        return raw if raw and ZoneInfo(raw) else DEFAULT_TENANT_TIMEZONE
    except (ZoneInfoNotFoundError, ValueError):
        return DEFAULT_TENANT_TIMEZONE


def _own_organization(event_store: Any, *, tenant_id: str, business_id: str) -> Organization | None:
    projector = OrganizationProjector(event_store)
    active = [o for o in projector.list_for_business(tenant_id=tenant_id, business_id=business_id) if o.status is OrganizationStatus.ACTIVE]
    # same identity rule as business_organization(): the Organization whose id is the business id
    return next((o for o in active if o.organization_id == business_id), None)


def legacy_timezone_sources(event_store: Any, *, tenant_id: str, business_id: str,
                            intake: dict[str, Any] | None = None) -> list[tuple[int, str, str]]:
    """(at_ms, timezone, source) of the pre-P5 timezone writers for this business (migration input only)."""
    from datetime import datetime

    from application.business_flows.projection import flow_rows

    out = [(ts, str(p["timezone"]), "business_admin.profile_saved")
           for ts, p in flow_rows(event_store, tenant_id=tenant_id, event_type="business_admin@v1", business_id=business_id if OrganizationProjector(event_store).business_ids(tenant_id=tenant_id) else None)
           if p.get("step") == "profile_saved" and p.get("timezone") and str(p.get("business_id") or business_id) == business_id]
    settings = dict((intake or {}).get("business_settings") or {})
    if settings.get("timezone_name"):
        try:
            at = int(datetime.fromisoformat(str(intake.get("settings_updated_at") or intake.get("created_at"))).timestamp() * 1000)
        except (TypeError, ValueError):
            at = 0
        out.append((at, str(settings["timezone_name"]), "cta_intake.business_settings"))
    return sorted(out)


def business_timezone(event_store: Any, *, tenant_id: str, business_id: str, legacy: str | None = None) -> str:
    """THE accessor of the business timezone for every block (scheduling, reminders, reports, quiet hours,
    Telegram, web). Flag off: the legacy business profile timezone (unchanged behaviour)."""
    if event_store is None:
        return str(legacy or tenant_default_timezone())
    if not business_timezone_canonical():
        if legacy:
            return str(legacy)
        from application.business_flows import catalog as cg
        from application.business_flows.projection import flow_payloads

        return cg.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1", business_id=business_id if OrganizationProjector(event_store).business_ids(tenant_id=tenant_id) else None)).timezone
    org = _own_organization(event_store, tenant_id=tenant_id, business_id=str(business_id or tenant_id))
    if org is not None and org.timezone_name:
        return org.timezone_name
    sources = legacy_timezone_sources(event_store, tenant_id=tenant_id, business_id=str(business_id or tenant_id))
    return sources[-1][1] if sources else tenant_default_timezone()  # read-through until migrated


def set_business_timezone(registry: OrganizationRegistry, *, tenant_id: str, business_id: str, timezone_name: str,
                          idempotency_key: str, event_metadata: dict[str, object]) -> Organization:
    """The single timezone write (Telegram /profile_set, web settings, migration)."""
    current = business_organization(registry, tenant_id=tenant_id, business_id=business_id)
    scope = {"tenant_id": tenant_id, "business_id": business_id, "idempotency_key": idempotency_key, "event_metadata": event_metadata}
    if current is None:
        return registry.create(organization_id=business_id, timezone_name=timezone_name, **scope)
    if current.timezone_name == timezone_name:
        return current
    return registry.update(organization_id=current.organization_id, timezone_name=timezone_name, **scope)


def migrate_business_timezone(registry: OrganizationRegistry, event_store: Any, *, tenant_id: str, business_id: str,
                              intake: dict[str, Any] | None = None) -> str | None:
    """One-time, idempotent, versioned: the latest legacy timezone seeds the Organization; an Organization
    timezone already set always wins (never overwritten)."""
    current = business_organization(registry, tenant_id=tenant_id, business_id=business_id)
    if current is not None and current.timezone_name:
        return current.timezone_name
    sources = legacy_timezone_sources(event_store, tenant_id=tenant_id, business_id=business_id, intake=intake)
    if not sources:
        return None
    _, tz, source = sources[-1]
    set_business_timezone(registry, tenant_id=tenant_id, business_id=business_id, timezone_name=tz,
                          idempotency_key=f"org-migration:{TIMEZONE_MIGRATION_VERSION}:{business_id}",
                          event_metadata={"actor_id": "system:migration", "provenance": {"migration": TIMEZONE_MIGRATION_VERSION, "source": source}})
    return tz


__all__ = ["CANON_ORGANIZATION_LIFECYCLE_OWNER", "OrganizationRegistry", "active_businesses", "business_organization",
           "business_timezone", "migrate_business_timezone", "set_business_timezone", "tenant_default_timezone"]
