from __future__ import annotations

from typing import Any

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
    bindings: dict[str, Any | None] = {
        "_organization_registry": None,
        "_lead_registry": None,
        "_person_registry": None,
        "_employee_registry": None,
        "_partner_registry": None,
        "_business_constraint_registry": None,
        "_business_goal_registry": None,
        "_business_resource_registry": None,
        "_business_service_registry": None,
        "_task_registry": None,
        "_artifact_registry": None,
        "_asset_registry": None,
        "_document_registry": None,
        "_deal_registry": None,
        "_campaign_registry": None,
        "_opportunity_registry": None,
        "_invoice_registry": None,
        "_expense_registry": None,
        "_risk_registry": None,
        "_revenue_registry": None,
        "_conversation_registry": None,
        "_message_registry": None,
    }
    customer_registry: Any | None = None
    if event_store is not None:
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

        customer_registry = CustomerRegistry(
            event_store=event_store,
            idempotency_store=idempotency_store,
            pii_vault=pii_vault,
        )
        artifact_registry = ArtifactRegistry(
            event_store=event_store,
            idempotency_store=idempotency_store,
        )
        bindings = {
            "_organization_registry": OrganizationRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_lead_registry": LeadRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_person_registry": PersonRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_employee_registry": EmployeeRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_partner_registry": PartnerRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_business_constraint_registry": BusinessConstraintRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_business_goal_registry": BusinessGoalRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_business_resource_registry": BusinessResourceRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_business_service_registry": BusinessServiceRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_task_registry": DurableTaskRegistry(
                event_store=event_store,
                idempotency_store=idempotency_store,
                artifact_registry=artifact_registry,
            ),
            "_artifact_registry": artifact_registry,
            "_asset_registry": AssetRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_document_registry": DocumentRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_deal_registry": DealRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_campaign_registry": CampaignRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_opportunity_registry": OpportunityRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_invoice_registry": InvoiceRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_expense_registry": ExpenseRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_risk_registry": RiskRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_revenue_registry": RevenueRegistry(event_store=event_store, idempotency_store=idempotency_store),
            "_conversation_registry": ConversationRegistry(
                event_store=event_store,
                idempotency_store=idempotency_store,
                customer_registry=customer_registry,
            ),
            "_message_registry": MessageRegistry(
                event_store=event_store,
                idempotency_store=idempotency_store,
            ),
        }
    for attribute, registry in bindings.items():
        setattr(service, attribute, registry)
    return customer_registry


__all__ = [
    "CANON_BUSINESS_ONTOLOGY_RUNTIME_WIRING",
    "build_canonical_ontology_event_store",
    "wire_business_ontology_runtime",
]
