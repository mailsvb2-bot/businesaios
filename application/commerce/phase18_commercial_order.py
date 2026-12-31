"""Phase 18 commercial orders over canonical Customer/Lead/Order/Billing.

This service never accepts buyer/AI-provided prices, payments or fulfilment
claims. No independent commercial database, PSP ledger or execution runtime.
Its read-only readiness result is NOT a completed delivery.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from billing.commercial_cycle_contract import InvoiceLifecycleStatus
from billing.invoice_lifecycle import CommercialInvoiceEnvelope
from billing.invoice_registry import InvoiceNotFound
from contracts.customer import CustomerStatus
from contracts.lead import LeadLifecycleStatus
from contracts.order import Order, OrderLifecycleStatus, OrderNotFound
from contracts.product_contract import CommercialScope
from core.offers.offer_catalog_resolver import OfferCatalogKey

CANON_PHASE18_COMMERCIAL_PURCHASE_COORDINATOR = True
_KEY = re.compile(r"^[A-Za-z0-9:_-]{1,128}$")
_KIND = "commercial_program"
_FORMAT = "commercial_program_v1"
OFFERING_ORDER_KIND = "commercial_offering"
_OFFERING_FORMAT, _REVISION_FORMAT = "commercial_offering_v1", "commercial_offering_v2"
COMMERCIAL_ORDER_KINDS = frozenset({_KIND, OFFERING_ORDER_KIND})


def _required(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
        raise ValueError(f"commercial_{name}_invalid")
    if any(ord(c) < 32 for c in value):
        raise ValueError(f"commercial_{name}_invalid")
    return value.strip()


def bound_fulfilment_receipt(programs: Any, evidence: object, **binding: str) -> str | None:
    """Check the order binding and, for courses, the original completion proof."""
    if not isinstance(evidence, dict) or any(evidence.get(k) != v for k, v in binding.items()):
        return None
    source, enrollment_id = evidence.get("source"), evidence.get("receipt_id")
    if not all(isinstance(value, str) and value.strip() for value in (source, enrollment_id)):
        return None
    if source != "program_completion":
        return enrollment_id
    scope = {k: binding[k] for k in ("tenant_id", "business_id", "program_id")}
    scope["enrollment_id"] = enrollment_id
    try:
        enrollment = programs.get_enrollment(**scope)
        if enrollment.get("commercial_order_id") != binding["order_id"] or enrollment["customer_id"] != binding["customer_id"]:
            return None
        proof = programs.commercial_completion_evidence(**scope)
    except KeyError as exc:
        if exc.args != ("program_enrollment_not_found",):
            raise
        return None
    return enrollment_id if proof and proof.get("receipt_id") == enrollment_id else None


def _quote_fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

def _invoice_metadata(order_id, link):
    product = ("offering_id", "offering_title", *(("quote_revision", "direction_id") if link.get("format") == _REVISION_FORMAT else ())) if "offering_id" in link else ("program_id",)
    return {"order_id": order_id, **{key: link[key] for key in ("customer_id", "lead_id", *product, "offer_id", "catalog_id", "offer_fingerprint")}}


def read_commercial_order(orders, *, tenant_id: str, business_id: str, order_id: str):
    order = orders.get_canonical_order(order_id, tenant_id=tenant_id, business_id=business_id)
    if order.order_kind not in COMMERCIAL_ORDER_KINDS:
        raise ValueError("commercial_order_kind_mismatch")
    offering = order.order_kind == OFFERING_ORDER_KIND
    link = orders.get_order_specialization(
        order_id=order_id, tenant_id=tenant_id, business_id=business_id,
    )
    if (link.get("format") not in ({_OFFERING_FORMAT, _REVISION_FORMAT} if offering else {_FORMAT}) or
            (offering and ("program_id" in link or not isinstance(link.get("offering_title"), str) or not link["offering_title"] or link.get("offering_id") != link.get("offer_id"))) or
            (not offering and "offering_id" in link) or
            not all(isinstance(link.get(k), str) and link[k] for k in (
                "customer_id", "lead_id", "offering_id" if offering else "program_id", "offer_id", "catalog_id",
                "offer_fingerprint", "invoice_id", "currency"
            )) or type(link.get("amount_minor")) is not int or link["amount_minor"] < 1):
        raise RuntimeError("commercial_order_specialization_invalid")
    if offering:
        quote = {**{k:link[k] for k in ("offering_id","offer_id","catalog_id","amount_minor","currency")}, "title":link["offering_title"]}
        if link["format"] == _REVISION_FORMAT:
            if not isinstance(link.get("quote_revision"), str) or not re.fullmatch(r"[0-9a-f]{64}", link["quote_revision"]) or "direction_id" not in link or (link["direction_id"] is not None and (not isinstance(link["direction_id"], str) or not link["direction_id"].strip())):
                raise RuntimeError("commercial_offering_revision_invalid")
            quote.update(quote_revision=link["quote_revision"], direction_id=link["direction_id"])
        if (link["catalog_id"]!="business_admin@v1" or link["currency"]!="RUB" or link["invoice_id"]!=str(uuid5(NAMESPACE_URL,"businessaios:commercial-invoice:"+order_id))
                or _quote_fingerprint({**quote,"tenant_id":tenant_id,"business_id":business_id})!=link["offer_fingerprint"]):
            raise RuntimeError("commercial_offering_original_quote_invalid")
    return order, link

def bound_order_invoice(invoices, order, link, *, error="commercial_invoice_provenance_invalid"):
    """One exact order/invoice/customer binding for every read surface."""
    invoice = invoices.get(tenant_id=order.tenant_id, business_id=order.business_id, invoice_id=link["invoice_id"])
    invoice.validate()
    if (invoice.tenant_id != order.tenant_id or invoice.business_id != order.business_id
            or invoice.invoice_id != link["invoice_id"] or invoice.total_minor != link["amount_minor"]
            or invoice.currency != link["currency"]
            or any(k not in invoice.metadata or invoice.metadata[k] != value for k, value in _invoice_metadata(order.order_id, link).items())):
        raise RuntimeError(error)
    return invoice

def commercial_invoice_snapshot(invoices, order, link):
    """Missing invoice is an incomplete order, never a manufactured Billing record."""
    try:
        invoice = bound_order_invoice(invoices, order, link)
    except InvoiceNotFound:
        if order.lifecycle_status is not OrderLifecycleStatus.ACTIVE:
            raise
        invoice = None
    status = invoice.status.value if invoice is not None else "not_created"
    return invoice, dict(invoice_id=link["invoice_id"], amount_minor=link["amount_minor"], currency=link["currency"],
                         paid_minor=invoice.paid_minor if invoice is not None else 0, invoice_status=status)


def priced_business_offering(facts, *, tenant_id, business_id, offering_id):
    """Quote an existing business offering through its canonical catalog and price facts."""
    from application.business_flows import admin, catalog

    state = catalog.replay(facts)
    _, (item,) = catalog.resolve_commercial_scope(state, CommercialScope(tenant_id, business_id, "OFFERING", offering_id=offering_id))
    all_offers = state.offerings
    if sum(o.title.casefold() == item.title.casefold() for o in all_offers.values()) != 1:
        raise ValueError("commercial_offering_price_title_ambiguous")
    boundary = max((i for i, p in enumerate(facts) if p.get("offering_id") == offering_id
                    and p.get("step") in {"offering_created", "offering_renamed", "offering_restored"}), default=-1)
    prices = [p for p in facts[boundary+1:] if p.get("step") == "price_set" and p.get("offering") == item.title]
    if not prices or type(prices[-1].get("amount_minor")) is not int or not 1 <= prices[-1]["amount_minor"] <= admin.MAX_MINOR:
        raise ValueError("commercial_offering_price_unconfirmed")
    amount, currency = admin.replay(facts).prices[item.title]
    if currency != "RUB":
        raise ValueError("commercial_offering_currency_unavailable")
    # Bind the ordered catalog/price evidence, not just its final value (ABA).
    revision = _quote_fingerprint([{k: p.get(k) for k in ("step", "offering_id", "direction_id", "title", "description", "format", "offering", "amount_minor", "currency")} for p in facts if (p.get("offering_id") == offering_id and p.get("step") in {"offering_created", "offering_renamed", "offering_direction_set", "offering_archived", "offering_restored"})
        or (item.direction_id and p.get("direction_id") == item.direction_id and p.get("step") in {"direction_created", "direction_edited", "direction_archived", "direction_restored"})
        or (p.get("step") == "price_set" and p.get("offering") == item.title)])
    quote = dict(offering_id=offering_id, offer_id=offering_id, title=item.title, catalog_id="business_admin@v1", amount_minor=amount, currency=currency, direction_id=item.direction_id, quote_revision=revision)
    return {**quote, "fingerprint": _quote_fingerprint({**quote, "tenant_id": tenant_id, "business_id": business_id})}


@dataclass(frozen=True)
class PricedProgramOffer:
    catalog_id: str
    offer_id: str
    program_id: str
    currency: str
    amount_minor: int
    fingerprint: str


@dataclass(frozen=True)
class CommercialPurchase:
    order_id: str
    invoice_id: str
    customer_id: str
    lead_id: str
    program_id: str | None
    offer_id: str
    catalog_id: str
    offer_fingerprint: str
    currency: str
    amount_minor: int
    invoice_status: str
    paid_minor: int
    offering_id: str | None = None


@dataclass(frozen=True)
class CommercialExecutionReadiness:
    order_id: str
    invoice_id: str
    eligible: bool
    reason: str
    invoice_paid: bool
    external_payment_verified: bool


class CommercialProgramPurchaseService:
    """Coordinates existing owners. Runtime OrderStore must use durable backend."""

    def __init__(self, *, leads: Any, customers: Any, programs: Any,
                 offers: Any, orders: Any, invoices: Any, event_store: Any = None) -> None:
        self.leads, self.customers, self.programs = leads, customers, programs
        self.offers, self.orders, self.invoices, self.events = offers, orders, invoices, event_store

    def _parties(self, *, tenant_id: str, business_id: str, lead_id: str,
                 customer_id: str, program_id: str | None = None, offering_id: str | None = None) -> None:
        scope = dict(tenant_id=tenant_id, business_id=business_id)
        lead = self.leads.get(**scope, lead_id=lead_id)
        if (lead.tenant_id != tenant_id or lead.business_id != business_id
                or lead.lead_id != lead_id or lead.lifecycle_status is not LeadLifecycleStatus.ACTIVE):
            raise ValueError("commercial_lead_inactive_or_unowned")
        # A paid product cannot be granted against an unrelated CRM Lead.
        # Only the canonical provider ingress establishes customer/conversation
        # identity; free-text lead/customer IDs are never sufficient evidence.
        if (lead.customer_id != customer_id or not lead.conversation_id
                or not lead.channel):
            raise ValueError("commercial_lead_customer_conversation_binding_missing")
        record = self.customers.get_customer(**scope, customer_id=customer_id)
        customer = record.customer
        if (customer.tenant_id != tenant_id or customer.business_id != business_id
                or customer.customer_id != customer_id or customer.status is not CustomerStatus.ACTIVE):
            raise ValueError("commercial_customer_inactive_or_unowned")
        if offering_id is not None:
            from runtime.messaging.conversation_registry import ConversationLifecycleStatus, ConversationProjector

            conversation = ConversationProjector(self.events).get(**scope, conversation_id=lead.conversation_id)
            if conversation.customer_id != customer_id or conversation.channel != lead.channel or conversation.lifecycle_status != ConversationLifecycleStatus.OPEN:
                raise ValueError("commercial_lead_customer_conversation_binding_missing")
            return
        program = self.programs.get(**scope, program_id=program_id)
        if (program.get("tenant_id") != tenant_id or program.get("business_id") != business_id
                or program.get("id") != program_id or program.get("status") != "active"):
            raise ValueError("commercial_program_unpublished_or_unowned")
        if program.get("access_mode", "free") != "paid":
            raise ValueError("commercial_product_not_configured_for_paid_access")

    def priced_offer(self, *, tenant_id: str, business_id: str,
                     program_id: str, offer_id: str, currency: str = "RUB") -> PricedProgramOffer:
        """Accept only a catalog offer explicitly bound to this program+business."""
        catalog = self.offers.resolve(key=OfferCatalogKey(
            tenant_id=tenant_id, business_id=business_id,
            product_id=program_id, environment="prod",
        ))
        matches = [item for item in catalog.list_offers() if item.offer_id == offer_id]
        if len(matches) != 1:
            raise ValueError("commercial_offer_unavailable")
        item = matches[0]
        meta = dict(item.meta)
        if (meta.get("program_id") != program_id or meta.get("business_id") != business_id
                or (meta.get("tenant_id") is not None and meta["tenant_id"] != tenant_id)):
            raise ValueError("commercial_offer_program_binding_invalid")
        rub = item.base_price_rub
        if type(rub) is not int or not 1 <= rub <= 100_000_000:
            raise ValueError("commercial_offer_price_invalid")
        if currency == "RUB":
            amount = rub * 100
        elif currency == "XTR":
            amount = meta.get("price_stars")
            if type(amount) is not int or not 1 <= amount <= 1_000_000:
                raise ValueError("commercial_offer_stars_price_missing_or_invalid")
        else:
            raise ValueError("commercial_currency_unsupported")
        catalog_id = _required("catalog_id", catalog.id)
        fingerprint = _quote_fingerprint({"catalog_id": catalog_id, "offer_id": offer_id, "program_id": program_id, "business_id": business_id,
                                          "currency": currency, "amount_minor": amount, "title": item.title, "meta": meta})
        return PricedProgramOffer(
            catalog_id=catalog_id, offer_id=offer_id, program_id=program_id,
            currency=currency, amount_minor=amount, fingerprint=fingerprint,
        )

    @staticmethod
    def _ids(tenant_id: str, business_id: str, key: str) -> tuple[str, str]:
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ValueError("commercial_idempotency_key_invalid")
        order_id = str(uuid5(NAMESPACE_URL,
            f"businessaios:commercial-order:{tenant_id}:{business_id}:{key}"))
        return order_id, str(uuid5(NAMESPACE_URL, "businessaios:commercial-invoice:" + order_id))

    def _read(self, *, tenant_id: str, business_id: str, order_id: str) -> tuple[Order, dict[str, Any]]:
        return read_commercial_order(self.orders, tenant_id=tenant_id, business_id=business_id, order_id=order_id)

    def prepare_purchase(self, *, tenant_id: str, business_id: str, lead_id: str, customer_id: str,
                         idempotency_key: str, program_id: str | None = None, offer_id: str = "",
                         offering_id: str | None = None, offer_fingerprint: str | None = None, currency: str = "RUB", scope_check=lambda: None) -> CommercialPurchase:
        if bool(program_id) == bool(offering_id):
            raise ValueError("commercial_exactly_one_product_required")
        offering = offering_id is not None
        product_key = "offering_id" if offering else "program_id"
        product = _required(product_key, offering_id if offering else program_id)
        scope = {key: _required(key, value) for key, value in (
            ("tenant_id", tenant_id), ("business_id", business_id), ("lead_id", lead_id), ("customer_id", customer_id),
        )}
        tenant_id, business_id = scope["tenant_id"], scope["business_id"]
        if currency not in ({"RUB"} if offering else {"RUB", "XTR"}) or not isinstance(currency, str):
            raise ValueError("commercial_currency_unsupported")
        if offering and (self.events is None or offer_id or not isinstance(offer_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", offer_fingerprint)):
            raise ValueError("commercial_offering_quote_required")
        order_id, invoice_id = self._ids(tenant_id, business_id, idempotency_key)
        requested = {"customer_id": scope["customer_id"], "lead_id": scope["lead_id"], product_key: product,
                     "offer_id": product if offering else _required("offer_id", offer_id)}
        try:
            order, link = self._read(tenant_id=tenant_id, business_id=business_id,
                                     order_id=order_id)
        except OrderNotFound:
            order, link = None, None
        if order is not None:
            if (any(link.get(key) != val for key, val in requested.items())
                    or link.get("currency") != currency or (offer_fingerprint is not None and link.get("offer_fingerprint") != offer_fingerprint)):
                raise ValueError("commercial_idempotency_conflict")
        else:
            self._parties(**scope, **{product_key: product})
            if offering:
                from application.business_flows.projection import flow_rows

                quote = priced_business_offering([p for _, p in flow_rows(self.events, tenant_id=tenant_id, business_id=business_id, event_type="business_admin@v1", strict=True)],
                    tenant_id=tenant_id, business_id=business_id, offering_id=product)
            else:
                from dataclasses import asdict

                quote = asdict(self.priced_offer(tenant_id=tenant_id, business_id=business_id, program_id=product, offer_id=requested["offer_id"], currency=currency))
            if offer_fingerprint is not None and quote["fingerprint"] != offer_fingerprint:
                raise ValueError("commercial_offering_quote_changed" if offering else "commercial_program_quote_changed")
            link = {"format": _REVISION_FORMAT if offering else _FORMAT, **requested, "invoice_id": invoice_id,
                    "catalog_id": quote["catalog_id"], "offer_fingerprint": quote["fingerprint"], "currency": quote["currency"], "amount_minor": quote["amount_minor"],
                    **({"offering_title": quote["title"], "direction_id": quote["direction_id"], "quote_revision": quote["quote_revision"]} if offering else {})}
            scope_check()
            now = int(time.time() * 1000)
            order = self.orders.create_order(
                Order(order_id=order_id, tenant_id=tenant_id, business_id=business_id,
                      order_kind=OFFERING_ORDER_KIND if offering else _KIND, state_key="awaiting_payment",
                      created_at_ms=now, updated_at_ms=now),
                specialization=link,
            )
        invoice = self._ensure_invoice(order, link, scope_check=scope_check)
        scope_check()
        return CommercialPurchase(
            order_id=order_id, invoice_id=invoice_id, customer_id=scope["customer_id"],
            lead_id=scope["lead_id"], program_id=None if offering else product, offer_id=requested["offer_id"],
            offering_id=product if offering else None,
            catalog_id=link["catalog_id"], offer_fingerprint=link["offer_fingerprint"],
            currency=link["currency"], amount_minor=link["amount_minor"],
            invoice_status=invoice.status.value, paid_minor=invoice.paid_minor,
        )

    def recover_order_invoice(self, *, tenant_id, business_id, order_id, scope_check):
        order, link = self._read(tenant_id=tenant_id, business_id=business_id, order_id=order_id)
        if (order.lifecycle_status is not OrderLifecycleStatus.ACTIVE or link["invoice_id"] != str(uuid5(NAMESPACE_URL, "businessaios:commercial-invoice:" + order_id))
                or link["currency"] not in {"RUB", "XTR"} or not re.fullmatch(r"[0-9a-f]{64}", link["offer_fingerprint"])):
            raise ValueError("commercial_invoice_recovery_invalid")
        def authorize():
            scope_check()
            self._parties(tenant_id=tenant_id, business_id=business_id, lead_id=link["lead_id"],
                          customer_id=link["customer_id"], offering_id=link.get("offering_id"), program_id=link.get("program_id"))
        invoice = self._ensure_invoice(order, link, scope_check=authorize)
        if invoice.status is not InvoiceLifecycleStatus.ISSUED or invoice.paid_minor:
            raise ValueError("commercial_invoice_recovery_invoice_closed")
        authorize()
        return invoice

    def _ensure_invoice(self, order, link, scope_check=lambda: None):
        if self.events is None and order.order_kind != OFFERING_ORDER_KIND:
            return self._write_invoice(order, link, scope_check)
        with self.events.serialized_effect("commercial-invoice:" + order.order_id):
            scope_check()
            current, canonical = self._read(tenant_id=order.tenant_id, business_id=order.business_id, order_id=order.order_id)
            if canonical != link:
                raise ValueError("commercial_order_recovery_changed")
            return self._write_invoice(current, canonical, scope_check)

    def _write_invoice(self, order, link, scope_check):
        if order.lifecycle_status is not OrderLifecycleStatus.ACTIVE:
            raise ValueError("commercial_order_not_active")
        tenant_id, business_id, order_id, invoice_id = order.tenant_id, order.business_id, order.order_id, link["invoice_id"]
        # Recovery after a mid-saga crash uses the original price snapshot.
        metadata = _invoice_metadata(order_id, link)
        try:
            invoice = self.invoices.get(
                tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            )
        except InvoiceNotFound:
            scope_check()
            invoice = self.invoices.create(
                business_id=business_id,
                invoice=CommercialInvoiceEnvelope(
                    tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
                    currency=link["currency"], subtotal_minor=link["amount_minor"],
                    total_minor=link["amount_minor"], metadata=metadata,
                ),
                idempotency_key="commercial-create:" + order_id,
            )
        if (invoice.tenant_id != tenant_id or invoice.business_id != business_id
                or invoice.invoice_id != invoice_id or dict(invoice.metadata) != metadata
                or invoice.currency != link["currency"]
                or invoice.total_minor != link["amount_minor"]):
            raise RuntimeError("commercial_invoice_order_price_mismatch")
        if invoice.status is InvoiceLifecycleStatus.DRAFT:
            scope_check()
            invoice = self.invoices.issue(
                tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
                idempotency_key="commercial-issue:" + order_id,
            )
        return invoice

    def bound_invoice(self, order, link, *, error="commercial_invoice_provenance_invalid"):
        return bound_order_invoice(self.invoices, order, link, error=error)

    def execution_readiness(self, *, tenant_id: str, business_id: str,
                            order_id: str, payment_evidence_reader: Any,
                            reversal_reader: Any) -> CommercialExecutionReadiness:
        """A server-owned verified PSP proof and reversal authority are REQUIRED."""
        tenant_id, business_id, order_id = (_required("tenant_id", tenant_id),
            _required("business_id", business_id), _required("order_id", order_id))
        order, link = self._read(tenant_id=tenant_id, business_id=business_id,
                                  order_id=order_id)
        invoice = self.bound_invoice(order, link)
        paid = (invoice.status is InvoiceLifecycleStatus.PAID
                and type(invoice.paid_minor) is int and invoice.paid_minor == link["amount_minor"])
        if order.order_kind == OFFERING_ORDER_KIND:
            return CommercialExecutionReadiness(order_id, invoice.invoice_id, False, "offering_payment_and_fulfilment_authority_unconfigured", paid, False)
        if not callable(payment_evidence_reader) or not callable(reversal_reader):
            raise RuntimeError("commercial_payment_authorities_required")
        verified = payment_evidence_reader(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
            invoice_id=invoice.invoice_id, amount_minor=link["amount_minor"],
            currency=link["currency"],
        )
        # A closed/unverified invoice cannot grant access. Historical capture
        # can still be read when the external reversal authority is unavailable.
        reverse = reversal_reader(
            tenant_id=tenant_id, business_id=business_id,
            order_id=order_id, invoice_id=invoice.invoice_id,
        ) if paid and verified else False
        if type(verified) is not bool or type(reverse) is not bool:
            raise RuntimeError("commercial_payment_authority_invalid")
        # FULFILLED keeps access (delivery happened); reversal still revokes it.
        if order.lifecycle_status not in (OrderLifecycleStatus.ACTIVE, OrderLifecycleStatus.FULFILLED):
            reason = "order_not_active"
        elif not paid:
            reason = "invoice_not_paid"
        elif not verified:
            reason = "psp_not_verified"
        elif reverse:
            reason = "payment_reversed_or_disputed"
        else:
            try:
                self._parties(tenant_id=tenant_id, business_id=business_id,
                              lead_id=link["lead_id"], customer_id=link["customer_id"],
                              program_id=link["program_id"])
            except (LookupError, ValueError):
                reason = "party_or_program_not_active"
            else:
                reason = "ready_for_governed_execution"
        return CommercialExecutionReadiness(
            order_id=order_id, invoice_id=invoice.invoice_id,
            eligible=reason == "ready_for_governed_execution", reason=reason,
            invoice_paid=paid, external_payment_verified=verified,
        )

    def record_fulfilment(self, *, tenant_id: str, business_id: str, order_id: str,
                          delivery_evidence: Any, payment_evidence_reader: Any,
                          reversal_reader: Any, occurred_at_ms: int) -> Order:
        """Mark a paid order FULFILLED only with a delivery receipt and fresh readiness."""
        # The receipt is supplied by the server-side delivery owner, never the browser.
        # Require explicit identity instead of deriving it from the caller's order ID.
        order, link = self._read(tenant_id=tenant_id, business_id=business_id, order_id=order_id)
        if order.order_kind == OFFERING_ORDER_KIND:
            raise ValueError("offering_fulfilment_authority_unconfigured")
        evidence = dict(delivery_evidence) if isinstance(delivery_evidence, dict) else {}
        expected = {"tenant_id": tenant_id, "business_id": business_id, "order_id": order_id,
                    "invoice_id": link["invoice_id"], "customer_id": link["customer_id"],
                    "program_id": link["program_id"]}
        if (set(evidence) != {*expected, "source", "receipt_id"}
                or any(evidence.get(key) != value for key, value in expected.items())):
            raise ValueError("commercial_fulfilment_delivery_evidence_required")
        for key in ("source", "receipt_id"):
            _required(key, evidence[key])
        if not bound_fulfilment_receipt(self.programs, evidence, **expected):
            raise ValueError("commercial_fulfilment_completion_binding_invalid")
        ready = self.execution_readiness(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
            payment_evidence_reader=payment_evidence_reader, reversal_reader=reversal_reader,
        )
        if not ready.eligible:
            raise ValueError(f"commercial_fulfilment_not_ready:{ready.reason}")
        return self.orders.transition_order(
            order_id=order_id, tenant_id=tenant_id, business_id=business_id,
            lifecycle_status=OrderLifecycleStatus.FULFILLED, occurred_at_ms=int(occurred_at_ms),
            fulfilment_evidence=evidence,
        )


__all__ = ["CANON_PHASE18_COMMERCIAL_PURCHASE_COORDINATOR",
           "PricedProgramOffer", "CommercialPurchase", "CommercialExecutionReadiness",
           "CommercialProgramPurchaseService"]
