"""Read-only, PII-free commercial context projected from canonical owners.

This is NOT a second sales state machine or persistent AI memory. Every read
projects current Lead/Customer/Conversation/Message/Order/Billing facts, and
returns a fingerprint that detects stale model plans before any execution.
An invoice marked PAID is never mistaken for an externally verified payment.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from application.commerce.phase18_commercial_access import commercial_payment_projection
from application.commerce.phase18_commercial_order import (
    COMMERCIAL_ORDER_KINDS,
    bound_fulfilment_receipt,
    commercial_invoice_snapshot,
)
from contracts.customer import CustomerStatus
from contracts.lead import LeadLifecycleStatus
from contracts.messaging_event_identity import MessageDirection
from runtime.messaging.conversation_registry import ConversationLifecycleStatus

CANON_PHASE18_COMMERCIAL_CONTEXT_PROJECTION = True


@dataclass(frozen=True)
class CommercialOrderSummary:
    order_id: str
    invoice_id: str
    program_id: str | None
    offer_id: str
    amount_minor: int
    paid_minor: int
    currency: str
    billing_status: str
    order_status: str
    external_payment_verified: bool = False
    delivery_verified: bool = False
    checkout_created: bool = False
    current_payment_eligible: bool = False
    payment_readiness_reason: str = "payment_authority_unconfigured"
    order_created_at_ms: int = 0
    offering_id: str | None = None
    offering_title: str | None = None


@dataclass(frozen=True)
class CommercialJourneyContext:
    tenant_id: str
    business_id: str
    lead_id: str
    customer_id: str
    conversation_id: str
    channel: str
    sales_stage: str
    lead_active: bool
    customer_active: bool
    conversation_open: bool
    inbound_message_count: int
    latest_message_id: str | None
    active_program_ids: tuple[str, ...]
    orders: tuple[CommercialOrderSummary, ...]
    context_fingerprint: str

    @property
    def can_prepare_offer(self) -> bool:
        return self.lead_active and self.customer_active and self.conversation_open


def _web_lesson(item):
    from application.commerce.phase18_commercial_checkout import _secure_url
    ref = item["content_ref"]
    public = item["content_kind"] in {"text", "task"} or _secure_url(ref)
    return {**item, "content_ref": ref if public else None,
            "materials": [_web_lesson(m) for m in item.get("materials", ())]}


class CommercialJourneyContextReader:
    """No writes, no plaintext PII, no invented payments or inferred revenue."""

    def __init__(self, *, leads: Any, customers: Any, conversations: Any,
                 messages: Any, programs: Any, orders: Any, invoices: Any,
                 checkouts: Any = None, paid_access: Any = None) -> None:
        self._leads, self._customers = leads, customers
        self._conversations, self._messages = conversations, messages
        self._programs, self._orders, self._invoices = programs, orders, invoices
        self._checkouts = checkouts
        self._paid_access = paid_access

    def participant_orders(self, *, tenant_id, business_id, lead_id):
        scope = dict(tenant_id=tenant_id, business_id=business_id)
        ctx = self.read(**scope, lead_id=lead_id)
        if ctx.channel != "event_registration" or not ctx.customer_active:
            return
        for order in ctx.orders:
            if order.offering_id:
                yield dict(title=order.offering_title, amount_minor=order.amount_minor, currency=order.currency, status="unavailable")
                continue
            parent = dict(**scope, program_id=order.program_id)
            program = self._programs.get(**parent)
            row = dict(title=program["title"], amount_minor=order.amount_minor, currency=order.currency, status="pending")
            if order.current_payment_eligible and order.external_payment_verified:
                row["status"] = "paid"
                for enrolled in self._programs.list_enrollments(**parent):
                    if (enrolled["customer_id"] == ctx.customer_id and enrolled.get("commercial_order_id") == order.order_id
                            and program["status"] == "active" and program.get("access_mode") == "paid"):
                        self._programs._require_program_access(**parent, customer_id=ctx.customer_id,
                                                               program=program, enrollment=enrolled)
                        row.update(status="available", lessons=[_web_lesson(item) for item in program["lessons"]])
            elif order.order_status != "active" or order.billing_status != "issued" or order.paid_minor:
                row["status"] = "unavailable"
            elif order.checkout_created and program["status"] == "active" and ctx.lead_active:
                row["checkout_url"] = self._checkouts._saved(**scope, order_id=order.order_id).checkout_url
            yield row

    def inquiry_origin(self, *, tenant_id, business_id, lead_id, customer_id, order_created_at_ms):
        """Review the exact immutable ingress message, never infer from a later shared conversation."""
        scope = dict(tenant_id=tenant_id, business_id=business_id)
        empty = dict(lead_id=lead_id, channel=None, interaction_id=None, observed_at_ms=None)
        try:
            lead = self._leads.get(**scope, lead_id=lead_id)
        except LookupError:
            return dict(empty, status="lead_unavailable")
        if ((lead.tenant_id, lead.business_id, lead.lead_id) != (tenant_id, business_id, lead_id)
                or lead.customer_id != customer_id or not lead.conversation_id or not lead.channel
                or lead.source != lead.channel or lead.created_at_ms > order_created_at_ms):
            return dict(empty, status="identity_conflict")
        empty["channel"] = lead.channel
        if not lead.origin_message_id:
            return dict(empty, status="legacy_origin_unbound")
        from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
        if lead.lead_id != CommercialIngressCoordinator.lead_identity(**scope, customer_id=customer_id,
                                                                     conversation_id=lead.conversation_id):
            return dict(empty, status="identity_conflict")
        try:
            conversation = self._conversations.get(**scope, conversation_id=lead.conversation_id)
            message = self._messages.get(**scope, message_id=lead.origin_message_id)
        except LookupError:
            return dict(empty, status="message_unavailable")
        if (conversation.conversation_id != lead.conversation_id or conversation.customer_id != customer_id or conversation.channel != lead.channel
                or message.message_id != lead.origin_message_id or message.customer_id != customer_id or message.conversation_id != lead.conversation_id
                or (message.tenant_id, message.business_id, conversation.tenant_id, conversation.business_id) != (tenant_id, business_id, tenant_id, business_id)
                or message.channel != lead.channel or message.direction is not MessageDirection.INBOUND
                or message.created_at_ms > lead.created_at_ms):
            return dict(empty, status="identity_conflict")
        if message.lifecycle_status.value != "recorded":
            return dict(empty, status="message_unavailable")
        return dict(empty, status="verified_first_party", interaction_id=message.message_id, observed_at_ms=message.created_at_ms)

    def read(self, *, tenant_id: str, business_id: str,
             lead_id: str) -> CommercialJourneyContext:
        lead = self._leads.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if (lead.tenant_id != tenant_id or lead.business_id != business_id
                or not lead.customer_id or not lead.conversation_id or not lead.channel):
            raise ValueError("commercial_context_lead_unbound")
        record = self._customers.get_customer(
            tenant_id=tenant_id, business_id=business_id, customer_id=lead.customer_id,
        )
        customer = record.customer
        conversation = self._conversations.get(
            tenant_id=tenant_id, business_id=business_id,
            conversation_id=lead.conversation_id,
        )
        if (customer.customer_id != lead.customer_id
                or conversation.customer_id != lead.customer_id
                or conversation.channel != lead.channel):
            raise RuntimeError("commercial_context_canonical_identity_mismatch")
        rows = [
            item for item in self._messages.list_for_business(
                tenant_id=tenant_id, business_id=business_id,
            )
            if item.customer_id == lead.customer_id
            and item.conversation_id == lead.conversation_id
            and item.channel == lead.channel
        ]
        rows.sort(key=lambda item: (item.created_at_ms, item.message_id))
        active_programs = tuple(sorted(
            str(program["id"])
            for program in self._programs.list_for_business(
                tenant_id=tenant_id, business_id=business_id, limit=50,
            )
            if program.get("status") == "active"
        ))
        linked_orders: list[CommercialOrderSummary] = []
        for order in self._orders.list_for_business(
            tenant_id=tenant_id, business_id=business_id,
        ):
            if order.order_kind not in COMMERCIAL_ORDER_KINDS:
                continue
            ref = self._orders.get_order_specialization(
                order_id=order.order_id, tenant_id=tenant_id, business_id=business_id,
            )
            if ref.get("lead_id") != lead_id:
                continue
            if ref.get("customer_id") != lead.customer_id:
                raise RuntimeError("commercial_context_order_customer_mismatch")
            invoice, summary = commercial_invoice_snapshot(self._invoices, order, ref)
            opened, verified, eligible, readiness_reason, _ = commercial_payment_projection(
                invoices=self._invoices, checkouts=self._checkouts, paid_access=self._paid_access, order=order, invoice=invoice)
            delivery_verified = bool(ref.get("program_id")) and order.lifecycle_status.value == "fulfilled" and bound_fulfilment_receipt(
                self._programs, ref.get("fulfilment_evidence"), tenant_id=tenant_id, business_id=business_id,
                order_id=order.order_id, invoice_id=invoice.invoice_id, customer_id=lead.customer_id,
                program_id=ref["program_id"],
            ) is not None
            linked_orders.append(CommercialOrderSummary(
                order_id=order.order_id,
                invoice_id=summary["invoice_id"],
                program_id=ref.get("program_id"), offering_id=ref.get("offering_id"), offering_title=ref.get("offering_title"),
                offer_id=str(ref["offer_id"]),
                amount_minor=summary["amount_minor"], paid_minor=summary["paid_minor"], currency=summary["currency"],
                billing_status=summary["invoice_status"],
                order_status=order.lifecycle_status.value,
                external_payment_verified=verified,
                delivery_verified=delivery_verified,
                checkout_created=opened,
                current_payment_eligible=eligible,
                payment_readiness_reason=readiness_reason, order_created_at_ms=order.created_at_ms,
            ))
        linked_orders.sort(key=lambda item: item.order_id)
        canonical = {
            "tenant_id": tenant_id, "business_id": business_id, "lead_id": lead_id,
            "customer_id": lead.customer_id, "conversation_id": lead.conversation_id,
            "channel": lead.channel, "stage": lead.status or "new",
            "lead_updated_at_ms": lead.updated_at_ms,
            "lead_status": lead.lifecycle_status.value,
            "customer_status": customer.status.value,
            "customer_updated_at_ms": customer.updated_at_ms,
            "conversation_status": conversation.lifecycle_status.value,
            "conversation_updated_at_ms": conversation.updated_at_ms,
            "messages": [(item.message_id, item.created_at_ms, item.direction.value, item.lifecycle_status.value)
                         for item in rows],
            "active_program_ids": active_programs,
            "orders": [item.__dict__ for item in linked_orders],
        }
        digest = hashlib.sha256(json.dumps(
            canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        return CommercialJourneyContext(
            tenant_id=tenant_id, business_id=business_id, lead_id=lead_id,
            customer_id=lead.customer_id, conversation_id=lead.conversation_id,
            channel=lead.channel, sales_stage=lead.status or "new",
            lead_active=lead.lifecycle_status is LeadLifecycleStatus.ACTIVE,
            customer_active=customer.status is CustomerStatus.ACTIVE,
            conversation_open=conversation.lifecycle_status is ConversationLifecycleStatus.OPEN,
            inbound_message_count=sum(1 for item in rows if item.direction is MessageDirection.INBOUND),
            latest_message_id=rows[-1].message_id if rows else None,
            active_program_ids=active_programs,
            orders=tuple(linked_orders),
            context_fingerprint=digest,
        )

    def read_funnel_advisory(self, *, tenant_id: str, business_id: str,
                             lead_id: str) -> dict[str, Any]:
        """Evidence-only stage projection; never makes sales or PSP decisions."""
        from advisory.funnel_intelligence import (
            CommercialEvidence,
            derive_conversation_stage,
        )

        snapshot = self.read(
            tenant_id=tenant_id, business_id=business_id, lead_id=lead_id,
        )
        # Historical capture is not proof of current non-reversal or fulfilment.
        current_payment = any(order.current_payment_eligible for order in snapshot.orders)
        checkout_found = bool(snapshot.orders)
        evidence = CommercialEvidence(
            inbound_seen=snapshot.inbound_message_count > 0,
            contact_seen=snapshot.customer_active,
            need_captured=snapshot.sales_stage in {
                "need_known", "qualified", "offer_presented",
            },
            qualified=snapshot.sales_stage in {"qualified", "offer_presented"},
            offer_presented=snapshot.sales_stage == "offer_presented",
            checkout_requested=checkout_found,
            checkout_created=any(order.checkout_created for order in snapshot.orders),
            payment_confirmed=current_payment,
            declined=snapshot.sales_stage == "lost",
        )
        stage = derive_conversation_stage(evidence)
        return {
            "tenant_id": snapshot.tenant_id,
            "business_id": snapshot.business_id,
            "lead_id": snapshot.lead_id,
            "context_fingerprint": snapshot.context_fingerprint,
            "derived_stage": stage.value,
            "has_order": checkout_found,
            "externally_verified_payment": any(order.external_payment_verified for order in snapshot.orders),
            "payment_evidence_scope": "historical_capture_not_net_revenue",
            "current_non_reversal_verified": current_payment,
            "advisory_only": True,
            "can_prepare_offer": snapshot.can_prepare_offer,
        }

    def evaluate_sales_engagement(
        self, *, tenant_id: str, business_id: str, lead_id: str,
        expected_fingerprint: str, model_confidence: float,
        human_requested: bool = False, sensitive_context: bool = False,
        pricing_exception: bool = False, negative_sentiment: bool = False,
        failed_attempts: int = 0, customer_opted_out: bool = False,
    ) -> dict[str, Any]:
        """Donor sales-handoff and follow-up policy over canonical facts only.

        Advisory only: no provider sends, queue writes, or duplicate scheduler.
        The canonical send owner must recheck context and consent separately.
        """
        import math

        from execution.canonical_operator_handoff import canonical_operator_handoff

        snapshot = self.require_current(
            tenant_id=tenant_id, business_id=business_id, lead_id=lead_id,
            expected_fingerprint=expected_fingerprint,
        )
        flags = (human_requested, sensitive_context, pricing_exception,
                 negative_sentiment, customer_opted_out)
        if any(type(flag) is not bool for flag in flags):
            raise ValueError("sales_engagement_invalid_flags")
        if (type(model_confidence) not in (float, int)
                or not math.isfinite(model_confidence)
                or not 0 <= model_confidence <= 1):
            raise ValueError("sales_engagement_invalid_confidence")
        if type(failed_attempts) is not int or not 0 <= failed_attempts <= 100:
            raise ValueError("sales_engagement_invalid_attempts")
        reason, priority = None, None
        if sensitive_context:
            reason, priority = "sensitive_context", "urgent"
        elif human_requested:
            reason, priority = "explicit_human_request", "high"
        elif pricing_exception:
            reason, priority = "pricing_exception", "high"
        elif failed_attempts >= 2:
            reason, priority = "repeated_failure", "high"
        elif negative_sentiment:
            reason, priority = "negative_sentiment", "normal"
        elif model_confidence < 0.72:
            reason, priority = "low_confidence", "normal"
        blocked = (customer_opted_out or not snapshot.can_prepare_offer
                   or snapshot.sales_stage in {"lost", "closed", "do_not_contact"})
        has_order = bool(snapshot.orders)
        followup = (not blocked and reason is None and not has_order
                    and snapshot.inbound_message_count > 0)
        handoff = None
        if reason and not customer_opted_out:
            handoff = canonical_operator_handoff({
                "run_id": f"sales:{tenant_id}:{business_id}:{lead_id}",
                "decision_id": snapshot.context_fingerprint,
                "action": "commercial_sales_review",
                "handoff_reason": reason, "reason": reason,
                "handoff_state": "awaiting_operator",
                "approval_required": True,
                "blocked_by_policy": blocked or sensitive_context,
                "autonomy_tier": "supervised",
            })
        return {
            "tenant_id": tenant_id, "business_id": business_id,
            "lead_id": lead_id, "context_fingerprint": snapshot.context_fingerprint,
            "handoff": handoff, "handoff_priority": priority,
            "handoff_reason": reason,
            "outreach_suppressed": blocked or reason is not None or has_order,
            "suppression_reason": (
                "customer_opt_out" if customer_opted_out else
                "party_or_conversation_inactive" if blocked else
                "operator_review_required" if reason else
                "existing_order_requires_billing_truth" if has_order else None
            ),
            "followup_candidate": followup,
            "followup_queued": False, "message_sent": False,
            "operator_handoff_persisted": False,
            "manual_approval_required": True,
        }

    def require_current(self, *, tenant_id: str, business_id: str,
                        lead_id: str, expected_fingerprint: str) -> CommercialJourneyContext:
        snapshot = self.read(
            tenant_id=tenant_id, business_id=business_id, lead_id=lead_id,
        )
        if (not isinstance(expected_fingerprint, str)
                or expected_fingerprint != snapshot.context_fingerprint):
            raise RuntimeError("commercial_context_stale_decision")
        if not snapshot.can_prepare_offer:
            raise RuntimeError("commercial_context_customer_or_conversation_closed")
        return snapshot


__all__ = ["CANON_PHASE18_COMMERCIAL_CONTEXT_PROJECTION",
           "CommercialOrderSummary", "CommercialJourneyContext",
           "CommercialJourneyContextReader"]
