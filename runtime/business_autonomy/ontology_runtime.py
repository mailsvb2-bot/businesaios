from __future__ import annotations

from typing import Any

from application.artifact import ArtifactRegistry
from application.asset import AssetRegistry
from application.business_constraint import BusinessConstraintRegistry
from application.business_goal import BusinessGoalRegistry
from application.business_resource import BusinessResourceRegistry
from application.business_service import BusinessServiceRegistry
from application.campaign.registry import CampaignRegistry
from application.deal import DealRegistry
from application.document import DocumentRegistry
from application.employee import EmployeeRegistry
from application.expense import ExpenseRegistry
from application.lead import LeadRegistry
from application.opportunity import OpportunityRegistry
from application.organization import OrganizationRegistry
from application.partner import PartnerRegistry
from application.person import PersonRegistry
from application.revenue import RevenueRegistry
from application.risk import RiskRegistry
from application.task import DurableTaskRegistry
from billing.invoice_registry import InvoiceRegistry
from crm import CustomerRegistry
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry

CANON_BUSINESS_ONTOLOGY_RUNTIME_WIRING = True


def build_canonical_ontology_event_store(customer_event_store: Any | None):
    if customer_event_store is not None:
        return customer_event_store, None
    from contextlib import ExitStack

    from application.business_autonomy.persistence import business_autonomy_runtime_dir
    from runtime.wiring import build_event_store, resolve_storage_config
    stack = ExitStack()
    try:
        base_dir = business_autonomy_runtime_dir()
        base_dir.mkdir(parents=True, exist_ok=True)
        return build_event_store(
            stack,
            base_dir=str(base_dir),
            storage=resolve_storage_config(),
        ), stack
    except Exception:
        stack.close()
        raise


def wire_business_ontology_runtime(
    *,
    service: Any,
    event_store: Any | None,
    idempotency_store: Any,
    pii_vault: Any,
) -> Any | None:
    """Attach canonical ontology owners to one guarded service composition.

    This module owns wiring only. Entity semantics and durable writes remain in
    their registries; all event-sourced entities share the supplied EventStore.
    """
    factories: dict[str, Any] = {
        "_organization_registry": OrganizationRegistry,
        "_lead_registry": LeadRegistry,
        "_person_registry": PersonRegistry,
        "_employee_registry": EmployeeRegistry,
        "_partner_registry": PartnerRegistry,
        "_business_constraint_registry": BusinessConstraintRegistry,
        "_business_goal_registry": BusinessGoalRegistry,
        "_business_resource_registry": BusinessResourceRegistry,
        "_business_service_registry": BusinessServiceRegistry,
        "_task_registry": DurableTaskRegistry,
        "_artifact_registry": ArtifactRegistry,
        "_asset_registry": AssetRegistry,
        "_document_registry": DocumentRegistry,
        "_deal_registry": DealRegistry,
        "_campaign_registry": CampaignRegistry,
        "_opportunity_registry": OpportunityRegistry,
        "_invoice_registry": InvoiceRegistry,
        "_expense_registry": ExpenseRegistry,
        "_risk_registry": RiskRegistry,
        "_revenue_registry": RevenueRegistry,
        "_conversation_registry": ConversationRegistry,
        "_message_registry": MessageRegistry,
    }
    bindings: dict[str, Any | None] = dict.fromkeys(factories)
    customer_registry: Any | None = None
    if event_store is not None:
        customer_registry = CustomerRegistry(event_store=event_store, idempotency_store=idempotency_store, pii_vault=pii_vault)
        artifact_registry = ArtifactRegistry(event_store=event_store, idempotency_store=idempotency_store)
        for name, factory in factories.items():
            if name == "_artifact_registry":
                bindings[name] = artifact_registry
            elif name == "_task_registry":
                bindings[name] = DurableTaskRegistry(event_store=event_store, idempotency_store=idempotency_store, artifact_registry=artifact_registry)
            elif name == "_conversation_registry":
                bindings[name] = ConversationRegistry(event_store=event_store, idempotency_store=idempotency_store, customer_registry=customer_registry)
            else:
                bindings[name] = factory(event_store=event_store, idempotency_store=idempotency_store)
    for attribute, registry in bindings.items():
        setattr(service, attribute, registry)
    return customer_registry


__all__ = [
    "CANON_BUSINESS_ONTOLOGY_RUNTIME_WIRING",
    "build_canonical_ontology_event_store",
    "wire_business_ontology_runtime",
]
