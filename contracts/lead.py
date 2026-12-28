from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_LEAD_CONTRACT = True
CRM_LEAD_STAGES = frozenset({"new", "contacted", "qualified", "offer_presented", "won", "lost", "do_not_contact"})


CRM_NEXT_ACTIONS = frozenset({"review", "clarify_need", "prepare_offer", "review_order", "manual_contact"})
CRM_TERMINAL_STAGES = frozenset({"won", "lost", "do_not_contact", "closed"})


class LeadLifecycleStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Lead:
    """PII-minimal canonical business lead identity.

    Names, email addresses and phone numbers stay in CRM/PII-owned surfaces.
    """

    lead_id: str
    tenant_id: str
    business_id: str
    source: str | None = None
    status: str | None = None
    customer_id: str | None = None
    conversation_id: str | None = None
    channel: str | None = None
    lifecycle_status: LeadLifecycleStatus = LeadLifecycleStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None
    # D1: who works the lead (team member id) and the planned next contact; no PII.
    assignee: str | None = None
    next_contact_at_ms: int | None = None
    origin_message_id: str | None = None  # immutable, exact canonical inbound message; never a guessed historical touch
    next_contact_action: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("lead_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "source", _optional(self.source, "source", 120))
        object.__setattr__(self, "status", _optional(self.status, "status", 120))
        for ref_name in ("customer_id", "conversation_id", "channel"):
            object.__setattr__(self, ref_name, _optional(getattr(self, ref_name), ref_name, 200))
        if any((self.customer_id, self.conversation_id, self.channel)) and not all(
            (self.customer_id, self.conversation_id, self.channel)
        ):
            raise ValueError("commercial lead must bind customer, conversation and channel together")
        object.__setattr__(self, "origin_message_id", _optional(self.origin_message_id, "origin_message_id", 200))
        if self.origin_message_id is not None:
            digest = self.origin_message_id.removeprefix("message:")
            if (not self.conversation_id or not self.origin_message_id.startswith("message:") or len(digest) != 32
                    or any(ch not in "0123456789abcdef" for ch in digest)):
                raise ValueError("lead origin requires a canonical commercial message binding")
        object.__setattr__(self, "assignee", _optional(self.assignee, "assignee", 120))
        if self.next_contact_at_ms is not None:
            if int(self.next_contact_at_ms) < 0:
                raise ValueError("invalid next_contact_at_ms")
            object.__setattr__(self, "next_contact_at_ms", int(self.next_contact_at_ms))
        if self.next_contact_action is not None and (not isinstance(self.next_contact_action, str) or self.next_contact_action not in CRM_NEXT_ACTIONS or self.next_contact_at_ms is None):
            raise ValueError("invalid next_contact_action")
        object.__setattr__(self, "lifecycle_status", LeadLifecycleStatus(self.lifecycle_status))
        _validate_archived_lifecycle(self, "lead", self.lifecycle_status)


class LeadNotFound(LookupError):
    pass


__all__ = ["CANON_LEAD_CONTRACT", "Lead", "LeadLifecycleStatus", "LeadNotFound"]
