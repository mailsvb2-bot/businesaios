from __future__ import annotations

import runtime.execution.executor_trace_runtime as trace_runtime
from runtime.decision import DecisionEnvelope
from runtime.execution.context import assert_called_from_executor, executor_context
from runtime.execution.executor_autonomy_gate import (
    deny_autonomy_execution as executor_deny_autonomy_execution,
)
from runtime.execution.executor_autonomy_gate import (
    enforce_runtime_budget_and_blast_radius as executor_enforce_runtime_budget_and_blast_radius,
)
from runtime.execution.executor_autonomy_gate import (
    ensure_tenant_runtime_contracts as executor_ensure_tenant_runtime_contracts,
)
from runtime.execution.executor_autonomy_gate import (
    tenant_runtime_context as executor_tenant_runtime_context,
)
from runtime.execution.executor_queue_runtime import (
    campaign_or_heartbeat_recovery_leader as executor_campaign_or_heartbeat_recovery_leader,
)
from runtime.execution.executor_queue_runtime import (
    campaign_or_heartbeat_scheduler_leader as executor_campaign_or_heartbeat_scheduler_leader,
)
from runtime.execution.executor_queue_runtime import (
    campaign_recovery_leader as executor_campaign_recovery_leader,
)
from runtime.execution.executor_queue_runtime import (
    campaign_scheduler_leader as executor_campaign_scheduler_leader,
)
from runtime.execution.executor_queue_runtime import (
    enqueue_runtime_job as executor_enqueue_runtime_job,
)
from runtime.execution.executor_queue_runtime import (
    run_queue_tick as executor_run_queue_tick,
)
from runtime.execution.executor_queue_runtime import (
    run_queue_tick_as_leader as executor_run_queue_tick_as_leader,
)
from runtime.execution.executor_stages import dispatch_effects
from runtime.execution.executor_stages import preflight_and_verify as _preflight_and_verify


def preflight_and_verify(*args, **kwargs):
    return _preflight_and_verify(*args, **kwargs)


def execute_core_flow(*, executor, env, depth, timescale):
    return trace_runtime.execute_core_flow(
        executor=executor,
        env=env,
        depth=depth,
        timescale=timescale,
        preflight_fn=preflight_and_verify,
    )


def _ensure_tenant_runtime_contracts(self, tenant_id: str) -> None:
    executor_ensure_tenant_runtime_contracts(executor=self, tenant_id=tenant_id)


def _tenant_runtime_context(self, *, env: DecisionEnvelope, payload):
    return executor_tenant_runtime_context(executor=self, env=env, payload=payload)


def _deny_autonomy_execution(self, *, env: DecisionEnvelope, reason: str, payload=None) -> None:
    executor_deny_autonomy_execution(executor=self, env=env, reason=reason, payload=payload)


def _enforce_runtime_budget_and_blast_radius(self, env: DecisionEnvelope):
    return executor_enforce_runtime_budget_and_blast_radius(executor=self, env=env)


def _dispatch(self, env: DecisionEnvelope, *, depth: int, enqueue: bool):
    return dispatch_effects(executor=self, env=env, depth=depth, enqueue=enqueue)


def enqueue_runtime_job(self, request):
    return executor_enqueue_runtime_job(executor=self, request=request)


def run_queue_tick(self, *, tenant_id: str, queue_name: str, now=None):
    return executor_run_queue_tick(executor=self, tenant_id=tenant_id, queue_name=queue_name, now=now)


def campaign_scheduler_leader(self, *, tenant_id: str, owner_id: str, ttl_seconds: int | None = None, now=None):
    return executor_campaign_scheduler_leader(executor=self, tenant_id=tenant_id, owner_id=owner_id, ttl_seconds=ttl_seconds, now=now)


def campaign_or_heartbeat_scheduler_leader(self, *, tenant_id: str, owner_id: str, ttl_seconds: int | None = None, now=None):
    return executor_campaign_or_heartbeat_scheduler_leader(executor=self, tenant_id=tenant_id, owner_id=owner_id, ttl_seconds=ttl_seconds, now=now)


def campaign_recovery_leader(self, *, tenant_id: str, owner_id: str, ttl_seconds: int | None = None, now=None):
    return executor_campaign_recovery_leader(executor=self, tenant_id=tenant_id, owner_id=owner_id, ttl_seconds=ttl_seconds, now=now)


def campaign_or_heartbeat_recovery_leader(self, *, tenant_id: str, owner_id: str, ttl_seconds: int | None = None, now=None):
    return executor_campaign_or_heartbeat_recovery_leader(executor=self, tenant_id=tenant_id, owner_id=owner_id, ttl_seconds=ttl_seconds, now=now)


def run_queue_tick_as_leader(self, *, tenant_id: str, queue_name: str, owner_id: str, ttl_seconds: int | None = None, now=None):
    return executor_run_queue_tick_as_leader(
        executor=self,
        tenant_id=tenant_id,
        queue_name=queue_name,
        owner_id=owner_id,
        ttl_seconds=ttl_seconds,
        now=now,
    )


__all__ = [
    'preflight_and_verify',
    'execute_core_flow',
    'executor_context',
    'assert_called_from_executor',
    '_ensure_tenant_runtime_contracts',
    '_tenant_runtime_context',
    '_deny_autonomy_execution',
    '_enforce_runtime_budget_and_blast_radius',
    '_dispatch',
    'enqueue_runtime_job',
    'run_queue_tick',
    'campaign_scheduler_leader',
    'campaign_or_heartbeat_scheduler_leader',
    'campaign_recovery_leader',
    'campaign_or_heartbeat_recovery_leader',
    'run_queue_tick_as_leader',
]


def build_sealed_commercial_merchant_bundle(**kwargs):
    from runtime.executor import build_sealed_commercial_merchant_bundle as compose

    return compose(**kwargs)



def build_sealed_stars_commercial_merchant_bundle(**kwargs):
    from runtime.executor import build_sealed_stars_commercial_merchant_bundle as compose
    return compose(**kwargs)


def build_sealed_dual_commercial_merchant_bundle(**kwargs):
    from runtime.executor import build_sealed_dual_commercial_merchant_bundle as compose
    return compose(**kwargs)


def build_canonical_program_commerce(*, event_store, idempotency_store, canonical_customers,
                                     commercial_payment_adapter=None, commercial_payment_verifier=None,
                                     commercial_reversal_reader=None, commercial_merchant_id=None):
    """Compose the same Program/commerce owners for the API and durable provider worker."""
    from application.commerce.phase18_commercial_order import CommercialProgramPurchaseService
    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
    from application.lead.registry import LeadRegistry
    from billing.invoice_registry import InvoiceRegistry
    from core.offers.offer_catalog_resolver import OfferCatalogResolver
    from lead_outcomes.client_outcome_order_store import OrderStore
    from runtime.platform.client_outcome_persistence import ClientOutcomePersistenceOwner

    canonical_programs = ProgramPublicationRegistry(
        event_store=event_store,
        idempotency_store=idempotency_store,
        customer_registry=canonical_customers,
    )
    commercial_purchases = CommercialProgramPurchaseService(
        leads=LeadRegistry(event_store=event_store, idempotency_store=idempotency_store),
        customers=canonical_customers,
        programs=canonical_programs,
        offers=OfferCatalogResolver(),
        orders=OrderStore(
            backend=ClientOutcomePersistenceOwner.default().registry("order"),
            event_store=event_store, require_event_spine=True,
        ),
        invoices=InvoiceRegistry(event_store=event_store, idempotency_store=idempotency_store), event_store=event_store,
    )
    # Configure the *existing* checkout and Billing owners only when
    # all external money and reversal authorities are explicitly supplied
    # by server bootstrap. Partial configuration is a startup error.
    from runtime.platform.config.env_flags import env_str

    commercial_yookassa_opt_in = env_str("BUSINESAIOS_COMMERCIAL_PSP_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}
    commercial_stars_opt_in = env_str("BUSINESAIOS_COMMERCIAL_STARS_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}
    commercial_provider_parts = (commercial_payment_adapter, commercial_payment_verifier, commercial_reversal_reader, commercial_merchant_id)
    injected = tuple(part is not None for part in commercial_provider_parts)
    if (commercial_yookassa_opt_in or commercial_stars_opt_in) and any(injected):
        raise RuntimeError("commercial_conflicting_payment_authorities")
    if any(injected) and not all(injected):
        raise RuntimeError("commercial_payment_authorities_incomplete")
    commercial_checkout = commercial_settlement = commercial_paid_access = None
    if all(injected):
        from application.commerce.phase18_commercial_checkout import compose_commercial_merchant_bundle

        bundle = compose_commercial_merchant_bundle(purchases=commercial_purchases, event_store=event_store,
            idempotency_store=idempotency_store, payment_adapter=commercial_payment_adapter,
            payment_verifier=commercial_payment_verifier, reversal_reader=commercial_reversal_reader,
            configured_merchant_id=commercial_merchant_id)
        commercial_checkout, commercial_settlement, commercial_paid_access = bundle.checkout, bundle.settlement, bundle.paid_access
        canonical_programs.bind_paid_access_authority(commercial_paid_access)
    if commercial_stars_opt_in:
        from contracts.customer import CustomerIdentityStatus, CustomerStatus

        def canonical_stars_payer(*, tenant_id, business_id, customer_id):
            customer = canonical_customers.get_customer(
                tenant_id=tenant_id, business_id=business_id,
                customer_id=customer_id,
            )
            if customer.customer.status is not CustomerStatus.ACTIVE:
                raise RuntimeError("stars_customer_inactive")
            identities = [
                identity for identity in customer.identities
                if identity.channel == "telegram"
                and identity.status is CustomerIdentityStatus.ACTIVE
            ]
            if len(identities) != 1:
                raise RuntimeError("stars_telegram_identity_missing_or_ambiguous")
            subject = identities[0].external_subject
            if (not isinstance(subject, str) or not subject.isascii()
                    or not subject.isdecimal() or int(subject) < 1):
                raise RuntimeError("stars_telegram_payer_id_invalid")
            return int(subject)

        builder = (
            build_sealed_dual_commercial_merchant_bundle
            if commercial_yookassa_opt_in
            else build_sealed_stars_commercial_merchant_bundle
        )
        merchant_bundle = builder(
            purchases=commercial_purchases, event_store=event_store,
            idempotency_store=idempotency_store,
            payer_resolver=canonical_stars_payer,
        )
    elif commercial_yookassa_opt_in:
        merchant_bundle = build_sealed_commercial_merchant_bundle(
            purchases=commercial_purchases, event_store=event_store,
            idempotency_store=idempotency_store,
        )
    if commercial_stars_opt_in or commercial_yookassa_opt_in:
        commercial_checkout = merchant_bundle.checkout
        commercial_settlement = merchant_bundle.settlement
        commercial_paid_access = merchant_bundle.paid_access
        canonical_programs.bind_paid_access_authority(commercial_paid_access)
    return canonical_programs, commercial_purchases, commercial_checkout, commercial_settlement, commercial_paid_access


def read_historical_order_cost_binding(event_store, **scope):
    from application.commerce.phase18_commercial_access import historical_cost_binding
    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
    from billing.invoice_registry import InvoiceProjector
    from lead_outcomes.client_outcome_order_store import OrderStore
    from runtime.platform.client_outcome_persistence import ClientOutcomePersistenceOwner

    orders=OrderStore(backend=ClientOutcomePersistenceOwner.default().registry("order"),event_store=event_store,require_event_spine=True)
    return historical_cost_binding(orders,InvoiceProjector(event_store),ProgramPublicationRegistry(event_store=event_store,idempotency_store=None),event_store,**scope)


def read_stored_owner_visual_image(*, job_id: str, tenant_id: str) -> tuple[bytes, str]:
    from runtime.executor import read_stored_owner_visual_image as read

    return read(job_id=job_id, tenant_id=tenant_id)
