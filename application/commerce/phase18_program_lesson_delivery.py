"""Phase-18 program delivery verification against *existing* approved outbound truth.

This service neither issues decisions nor queues a provider send. It uses the
same approval archive, provider execution history and customer identity owners
as the canonical outbound runtime. Provider acceptance != recipient delivery.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from application.business_autonomy.provider_messaging_binding import (
    PRIVATE_CUSTOMER_REPLY_RECIPIENTS,
    PRIVATE_PROGRAM_RECIPIENTS,
    line_text_message,
)
from billing.commercial_cycle_contract import InvoiceLifecycleStatus
from billing.invoice_lifecycle import CommercialInvoiceEnvelope
from execution.approval_gate_support import build_approval_request_fingerprint

CANON_PHASE18_LESSON_DELIVERY_VERIFIER = True

_RECIPIENT_FIELD = {
    "telegram_bot": "chat_id", "vk_messaging": "peer_id", "max_messaging": "user_id",
    "email_connector": "recipient", "whatsapp_cloud": "to",
    **{f"{channel}_messaging": recipient for channel, recipient in PRIVATE_PROGRAM_RECIPIENTS.items()},
}


def _recipient_and_text(*, provider_key: str, payload: Mapping[str, Any]) -> tuple[str, str]:
    if provider_key == "max_messaging" and payload.get("chat_id"):
        raise ValueError("program_delivery_max_requires_user_id")
    coordinate = payload.get(_RECIPIENT_FIELD.get(provider_key, ""))
    recipient = str(coordinate).strip() if type(coordinate) in (str, int) else ""
    if provider_key == "line_messaging":
        message = line_text_message(payload)
    elif isinstance(raw := payload.get("text"), Mapping):
        message = str(raw.get("body") or "")
    else:
        message = str(raw or payload.get("message") or payload.get("body") or "")
    return recipient, message


def program_lesson_decision_id(tenant_id, enrollment_id, position):
    return f"api-command:{tenant_id}:program-{enrollment_id}-{position}"


def is_program_lesson_decision(tenant_id, decision_id):
    return str(decision_id).startswith(f"api-command:{tenant_id}:program-")


def validate_program_lesson_binding(programs, tenant_id, business_id, provider_key, payload, binding, decision_id):
    """Re-read the existing enrolment owner at every external-write boundary."""
    if not isinstance(binding, Mapping) or set(binding) != {"program_id", "enrollment_id", "lesson_position", "channel", "recipient"}:
        raise RuntimeError("program_delivery_binding_invalid")
    if decision_id != program_lesson_decision_id(tenant_id, binding["enrollment_id"], binding["lesson_position"]):
        raise RuntimeError("program_delivery_decision_binding_mismatch")
    try:
        programs = programs() if callable(programs) else programs
        if programs is None:
            raise RuntimeError("program_delivery_authority_unavailable")
        plan = programs.lesson_send_plan(tenant_id=tenant_id, business_id=business_id, **{key: value for key, value in binding.items() if key != "recipient"}, pending_only=True)
        if binding["recipient"] != plan["recipient"] or provider_key != plan["provider_key"] or _recipient_and_text(provider_key=provider_key, payload=payload) != (plan["recipient"], plan["text"]):
            raise ValueError("program_delivery_binding_content_mismatch")
    except (ValueError, KeyError) as exc:
        raise RuntimeError("program_delivery_binding_invalid") from exc
    return plan


def _approval_status(record) -> str:
    return str(getattr(record.status, "value", record.status)).lower()


def _validate_lesson_approval(*, record, plan, tenant_id, business_id, decision_loader):
    """Bind the existing durable approval to the enrolled recipient and exact lesson.

    The canonical gate persists both fingerprints in ApprovalRequest.metadata,
    not as attributes on the dataclass. Only the subject digest identifies the
    guarded provider queue job. Check authority even for non-approved records.
    """
    if record is None or str(record.request.tenant_id) != tenant_id:
        raise KeyError("program_delivery_approval_not_found")
    meta = dict(record.request.metadata or {})
    action = f'provider.{plan["provider_key"]}.message_send'
    if str(meta.get("action_name") or "") != action:
        raise ValueError("program_delivery_approval_action_mismatch")
    context = meta.get("approval_resume_context")
    if not isinstance(context, Mapping) or (
        str(context.get("business_id") or "") != business_id
        or str(context.get("provider_key") or "") != plan["provider_key"]
        or str(context.get("operation") or "") != "message_send"
        or not isinstance(context.get("payload"), Mapping)
    ):
        raise ValueError("program_delivery_approval_scope_or_payload_mismatch")
    approved_recipient, approved_text = _recipient_and_text(
        provider_key=str(plan["provider_key"]), payload=context["payload"],
    )
    if (approved_recipient, approved_text) != (plan["recipient"], plan["text"]):
        raise ValueError("program_delivery_approval_content_mismatch")
    decision_id = str(meta.get("decision_id") or "").strip()
    request_fingerprint = str(meta.get("approval_request_fingerprint") or "").strip()
    subject_fingerprint = str(meta.get("subject_fingerprint") or "").strip()
    if not decision_id or not re.fullmatch(r"[a-f0-9]{64}", subject_fingerprint):
        raise RuntimeError("program_delivery_approval_provenance_missing")
    expected = build_approval_request_fingerprint(
        tenant_id=tenant_id, subject_fingerprint=subject_fingerprint,
        required_role_groups=record.request.required_role_groups,
        min_distinct_approvers=record.request.min_distinct_approvers,
    )
    if request_fingerprint != expected:
        raise RuntimeError("program_delivery_approval_provenance_invalid")
    envelope = decision_loader(tenant_id=tenant_id, decision_id=decision_id)
    decision = getattr(envelope, "decision", None)
    if decision is None or str(getattr(decision, "decision_id", "")) != decision_id or (
        str(getattr(decision, "action", "")) != "send_message@v1"
    ):
        raise RuntimeError("program_delivery_canonical_decision_missing")
    archived = dict(getattr(decision, "payload", {}) or {})
    if (
        str(archived.get("business_id") or "") != business_id
        or str(archived.get("provider_key") or "") != plan["provider_key"]
        or str(archived.get("user_id") or "") != plan["recipient"]
        or str(archived.get("text") or "") != plan["text"]
    ):
        raise ValueError("program_delivery_decision_content_mismatch")
    return decision_id, subject_fingerprint


def _lookup_lesson_approval(store, *, plan, tenant_id, business_id, decision_loader):
    """Recover the stable workspace action after losing browser state.

    A bounded archive lookup cannot prove an action never happened. No match
    or ambiguity never authorizes resending and never creates another approval.
    """
    lookup = getattr(store, "list_for_tenant", None)
    if not callable(lookup):
        return None, "approval_lookup_unconfirmed"
    decision_id = program_lesson_decision_id(tenant_id, plan["enrollment_id"], plan["lesson_position"])
    matches = []
    for record in lookup(tenant_id=tenant_id, include_terminal=True):
        if str(record.request.tenant_id) != tenant_id:
            continue
        if str((record.request.metadata or {}).get("decision_id") or "") != decision_id:
            continue
        try:
            _validate_lesson_approval(record=record, plan=plan, tenant_id=tenant_id,
                                      business_id=business_id, decision_loader=decision_loader)
        except (ValueError, KeyError):
            continue
        matches.append(record)
    if len(matches) != 1:
        return None, "approval_lookup_ambiguous" if matches else "approval_lookup_unconfirmed"
    return matches[0], ""


def reconcile_program_lesson_provider_acceptance(
    *, programs, provider_admin_handlers, tenant_id: str, business_id: str,
    program_id: str, enrollment_id: str, lesson_position: int,
    channel: str, approval_id: str = "",
) -> dict[str, object]:
    """Resolve approved canonical send; never trust user-supplied delivery flags."""
    plan = programs.lesson_send_plan(
        tenant_id=tenant_id, business_id=business_id,
        program_id=program_id, enrollment_id=enrollment_id,
        lesson_position=lesson_position, channel=channel,
    )
    if provider_admin_handlers is None:
        raise RuntimeError("program_delivery_verifier_unavailable")
    approval_id = str(approval_id or "").strip()
    store = provider_admin_handlers.approval_store_factory()
    if approval_id:
        record = store.get(approval_id)
    else:
        record, reason = _lookup_lesson_approval(
            store, plan=plan, tenant_id=tenant_id, business_id=business_id,
            decision_loader=provider_admin_handlers.decision_loader,
        )
        if record is None:
            return {"status": reason, "provider_accepted": False, "recipient_delivery_confirmed": False}
        approval_id = str(record.request.approval_id)
    decision_id, subject_fingerprint = _validate_lesson_approval(
        record=record, plan=plan, tenant_id=tenant_id, business_id=business_id,
        decision_loader=provider_admin_handlers.decision_loader,
    )
    approval_status = _approval_status(record)
    if approval_status != "approved":
        pending = approval_status in {"pending", "requested", "awaiting_approval"}
        return {"status": "awaiting_owner_approval" if pending else "approval_not_granted",
                "provider_accepted": False, "recipient_delivery_confirmed": False}
    queue_job_id = f'provider-sync-{plan["provider_key"]}-{subject_fingerprint[:32]}'
    history = provider_admin_handlers._service(business_id).find_provider_sync_history_jobs(
        tenant_id=tenant_id, business_id=business_id,
        provider_key=plan["provider_key"], queue_job_ids=(queue_job_id,),
    )
    row = history.get(queue_job_id)
    if not row:
        return {"status": "awaiting_provider_evidence", "provider_accepted": False,
                "recipient_delivery_confirmed": False}
    if (
        str(row.get("tenant_id") or "") != tenant_id
        or str(row.get("business_id") or "") != business_id
        or str(row.get("provider_key") or "") != plan["provider_key"]
        or str(row.get("queue_job_id") or "") != queue_job_id
        or str(row.get("operation") or "") != "message_send"
        or str(row.get("mode") or "") != "live"
    ):
        raise RuntimeError("program_delivery_provider_history_scope_invalid")
    parsed = dict(row.get("parsed_response") or {})
    accepted = row.get("accepted") is True and row.get("status") == "live_executed"
    resource_id = str(parsed.get("resource_id") or "").strip()
    if not accepted or not resource_id:
        return {"status": "provider_not_confirmed", "provider_accepted": False,
                "recipient_delivery_confirmed": False}
    history_id = str(row.get("history_id") or "").strip()
    raw_time = str(row.get("recorded_at_utc") or "").strip()
    try:
        recorded_at = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        if recorded_at.tzinfo is None:
            raise ValueError("timezone required")
        recorded_at_ms = int(recorded_at.timestamp() * 1000)
    except (ValueError, OverflowError) as exc:
        raise RuntimeError("program_delivery_provider_timestamp_missing") from exc
    if not history_id or recorded_at_ms < 1:
        raise RuntimeError("program_delivery_provider_evidence_incomplete")
    observed = programs.record_provider_acceptance(
        tenant_id=tenant_id, business_id=business_id,
        program_id=program_id, enrollment_id=enrollment_id,
        lesson_position=lesson_position, provider_key=plan["provider_key"],
        approval_id=approval_id, decision_id=decision_id,
        provider_message_id=resource_id, history_id=history_id,
        recorded_at_ms=recorded_at_ms,
    )
    return {
        "status": "provider_accepted", "provider_accepted": True,
        "recipient_delivery_confirmed": False,
        "lesson_completion_confirmed": False,
        "outcome": observed,
    }

@dataclass(frozen=True)
class SaleEvidence:
    tenant_id: str
    business_id: str
    lead_id: str
    program_id: str
    invoice_id: str
    payment_confirmed: bool
    product_published: bool
    lead_active: bool
    can_request_fulfilment: bool
    reason: str


def evaluate_sale_evidence(
    *, tenant_id: str, business_id: str, lead_id: str, program_id: str,
    invoice_id: str, leads, programs, invoice_reader, reversal_reader,
) -> SaleEvidence:
    """Compose canonical projections, fail closed on missing/stale/alien facts.

    A positive result is only *eligibility to request* the canonical Policy/
    ActionIntent execution path; this function never enqueues or delivers.
    """
    for key, value in (("tenant_id", tenant_id), ("business_id", business_id),
                       ("lead_id", lead_id), ("program_id", program_id),
                       ("invoice_id", invoice_id)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"sale_{key}_required")
    lead = leads.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
    program = programs.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
    invoice = invoice_reader(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
    if not isinstance(invoice, CommercialInvoiceEnvelope):
        raise RuntimeError("sale_billing_authority_invalid")
    invoice.validate()
    if (invoice.tenant_id != tenant_id or invoice.business_id != business_id
            or invoice.invoice_id != invoice_id):
        raise RuntimeError("sale_billing_scope_mismatch")
    if (lead.tenant_id != tenant_id or lead.business_id != business_id or lead.lead_id != lead_id
            or program.get("tenant_id") != tenant_id
            or program.get("business_id") != business_id
            or program.get("id") != program_id):
        raise RuntimeError("sale_owner_scope_mismatch")
    # Missing a durable binding must never allow an unrelated paid invoice
    # to unlock this lead or program.
    meta = invoice.metadata
    if meta.get("lead_id") != lead_id or meta.get("program_id") != program_id:
        raise RuntimeError("sale_invoice_product_binding_missing")
    from contracts.lead import LeadLifecycleStatus
    lead_active = lead.lifecycle_status is LeadLifecycleStatus.ACTIVE
    published = program.get("status") == "active"
    paid = (invoice.status is InvoiceLifecycleStatus.PAID
            and type(invoice.total_minor) is int and invoice.total_minor > 0
            and type(invoice.paid_minor) is int
            and invoice.paid_minor == invoice.total_minor)
    # A PAID invoice projection alone is insufficient: refunds and chargebacks
    # can be held by separate canonical finance owners. An absent authoritative
    # reversal reader fails closed rather than silently granting fulfilment.
    if not callable(reversal_reader):
        raise RuntimeError("sale_reversal_authority_required")
    reversal = reversal_reader(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
    if type(reversal) is not bool:
        raise RuntimeError("sale_reversal_evidence_invalid")
    allowed = lead_active and published and paid and not reversal
    reason = ("ready_for_governed_fulfilment" if allowed else
              "lead_inactive" if not lead_active else
              "product_not_published" if not published else
              "payment_not_confirmed" if not paid else "payment_reversed")
    return SaleEvidence(
        tenant_id=tenant_id, business_id=business_id, lead_id=lead_id,
        program_id=program_id, invoice_id=invoice_id,
        payment_confirmed=paid, product_published=published,
        lead_active=lead_active, can_request_fulfilment=allowed, reason=reason,
    )

__all__ = ["CANON_PHASE18_LESSON_DELIVERY_VERIFIER", "reconcile_program_lesson_provider_acceptance", "SaleEvidence", "evaluate_sale_evidence"]


def validate_program_customer_reply(event_store, tenant_id, business_id, provider_key, payload, binding):
    """Do not deliver a saved progress card after the identity/business has been revoked."""
    from application.organization.projector import active_businesses
    from crm.customer_registry import CustomerRegistry

    channel = provider_key.removesuffix("_messaging")
    from contracts.messaging_channels import private_event_recipient

    target = {**PRIVATE_CUSTOMER_REPLY_RECIPIENTS, "vk": "peer_id", "max": "user_id"}.get(channel)
    if (event_store is None or not target or not isinstance(binding, Mapping)
            or set(binding) != {"customer_id", "account", "recipient"}
            or not binding["recipient"] or payload.get(target) != private_event_recipient(channel, binding["recipient"], binding["account"])
            or channel == "max" and payload.get("chat_id")
            or not binding["account"] or payload.get("provider_account_id") != binding["account"]
            or business_id not in dict(active_businesses(event_store, tenant_id=tenant_id))
            or not binding["customer_id"]
            or CustomerRegistry.active_identity_owner(event_store, tenant_id=tenant_id, business_id=business_id,
                channel=channel, external_subject=binding["recipient"], provider_account_id=binding["account"]) != binding["customer_id"]):
        raise RuntimeError("program_customer_reply_binding_invalid")
