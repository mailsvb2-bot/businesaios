from __future__ import annotations

from dataclasses import replace
from typing import Any
from urllib.parse import quote, urlencode

from application.campaign.projector import CAMPAIGN_ARCHIVED, CAMPAIGN_CREATED, CAMPAIGN_UPDATED, CampaignProjector
from application.ontology import EventFactLifecycleWriter, clamp_event_fact_time_ms
from contracts.campaign import Campaign, CampaignLifecycleStatus
from reliability.idempotency_contract import IdempotencyStore

CANON_CAMPAIGN_LIFECYCLE_OWNER = True

def event_advertising_destination(tenant_id: str, business_id: str, state: Any, *, webinar_available: bool = True) -> str | None:
    """Canonical read-only, scope-derived public destination; never publication authority."""
    if not state.is_published or not webinar_available:
        return None
    path = "/public-site/events/" + "/".join(quote(part, safe="") for part in (tenant_id, business_id, state.event_id))
    return path + "?" + urlencode({"source": "ads", "campaign_ref": f"event:{state.event_id}"})


class CampaignRegistry:
    """Single PII-free Campaign lifecycle writer over the canonical EventStore."""

    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = CampaignProjector(event_store)
        self._writer = EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store, registry_entity="campaign")

    _time = staticmethod(clamp_event_fact_time_ms)

    @staticmethod
    def _payload(campaign: Campaign) -> dict[str, object]:
        return {key: getattr(campaign, key) for key in ("channel_key", "objective_key", "budget_minor", "currency")}

    @staticmethod
    def _state_token(campaign: Campaign) -> str:
        fields = ("" if value is None else str(value) for value in CampaignRegistry._payload(campaign).values())
        return "|".join((campaign.lifecycle_status.value, str(campaign.updated_at_ms), *fields))

    def create(
        self,
        *,
        tenant_id: str,
        business_id: str,
        campaign_id: str,
        idempotency_key: str,
        channel_key: str | None = None,
        objective_key: str | None = None,
        budget_minor: int | None = None,
        currency: str | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Campaign:
        when = self._time(occurred_at_ms)
        candidate = Campaign(
            campaign_id=campaign_id,
            tenant_id=tenant_id,
            business_id=business_id,
            channel_key=channel_key,
            objective_key=objective_key,
            budget_minor=budget_minor,
            currency=currency,
            created_at_ms=when,
            updated_at_ms=when,
        )
        return self._writer.record_initial_entity(read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, campaign_id=campaign_id), missing=LookupError,
            immutable_payload=self._payload, mismatch="campaign already exists with different identity metadata", payload=self._payload(candidate), occurred_at_ms=when,
            tenant_id=tenant_id, business_id=business_id, entity_id=campaign_id, operation="create", idempotency_key=idempotency_key,
            fact_type=CAMPAIGN_CREATED, event_metadata=event_metadata)

    def update(
        self,
        *,
        tenant_id: str,
        business_id: str,
        campaign_id: str,
        idempotency_key: str,
        channel_key: str | None = None,
        objective_key: str | None = None,
        budget_minor: int | None = None,
        currency: str | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Campaign:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, campaign_id=campaign_id)
        if current.lifecycle_status is CampaignLifecycleStatus.ARCHIVED:
            raise ValueError("archived campaign cannot be updated")
        when = max(current.updated_at_ms, self._time(occurred_at_ms))
        candidate = replace(current, updated_at_ms=when,
            **{key: value for key, value in (("channel_key", channel_key), ("objective_key", objective_key),
                ("budget_minor", budget_minor), ("currency", currency)) if value is not None})
        if current.channel_key is not None and candidate.channel_key != current.channel_key:
            raise ValueError("campaign channel cannot be rewritten")
        if current.currency is not None and candidate.currency != current.currency:
            raise ValueError("campaign currency cannot be rewritten")
        payload = self._payload(candidate)
        return self._writer.transition_entity(current=current, read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, campaign_id=campaign_id),
            replay=payload == self._payload(current), transition=lambda: (self._state_token(current), when),
            tenant_id=tenant_id, business_id=business_id, entity_id=campaign_id, operation="update", idempotency_key=idempotency_key,
            fact_type=CAMPAIGN_UPDATED, payload=payload, event_metadata=event_metadata)

    def archive(
        self,
        *,
        tenant_id: str,
        business_id: str,
        campaign_id: str,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Campaign:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, campaign_id=campaign_id)
        return self._writer.transition_entity(current=current, read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, campaign_id=campaign_id),
            replay=current.lifecycle_status is CampaignLifecycleStatus.ARCHIVED, transition=lambda: (self._state_token(current), max(current.updated_at_ms, self._time(occurred_at_ms))),
            tenant_id=tenant_id, business_id=business_id, entity_id=campaign_id, operation="archive", idempotency_key=idempotency_key,
            fact_type=CAMPAIGN_ARCHIVED, payload={}, event_metadata=event_metadata)

    def get(self, *, tenant_id: str, business_id: str, campaign_id: str) -> Campaign:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, campaign_id=campaign_id)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Campaign, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


__all__ = ["CANON_CAMPAIGN_LIFECYCLE_OWNER", "CampaignRegistry"]
