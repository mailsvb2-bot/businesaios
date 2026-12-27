"""Cold package/module import orders and exact historical public symbol identities."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
# The published eager façade exported exactly these names in this order;
# lock canonical owning module independently of the lazy façade implementation.
EXPECTED = {
    'BillingQueueDispatchResult': 'billing.scheduler.queue_bridge',
    'BillingQueueDispatcherContract': 'billing.scheduler.queue_bridge',
    'BillingQueueJobSpec': 'billing.scheduler.queue_bridge',
    'CANON_BILLING_QUEUE_BRIDGE': 'billing.scheduler.queue_bridge',
    'build_billing_job_request': 'billing.scheduler.queue_bridge',
    'dispatch_billing_job': 'billing.scheduler.queue_bridge',
    'BillingCycleWindow': 'billing.commercial_cycle_contract',
    'BillingMeterKey': 'billing.plan_contract',
    'BillingMonetizationAdapter': 'billing.monetization_adapter',
    'BillingPlanBinding': 'billing.plan_contract',
    'BillingPlanSpec': 'billing.plan_contract',
    'BillingReconciliationService': 'billing.reconciliation_service',
    'BillingRevenueOSBridge': 'billing.revenue_os_bridge',
    'RenewalJob': 'billing.scheduler',
    'BillingJobLeaseStoreContract': 'billing.scheduler',
    'InMemoryBillingJobLeaseStore': 'billing.scheduler',
    'SqliteBillingJobLeaseStore': 'billing.scheduler',
    'create_job_lease': 'billing.scheduler',
    'ReconciliationJob': 'billing.scheduler',
    'InvoiceIssueJob': 'billing.scheduler',
    'InMemoryBillingJobRunStore': 'billing.scheduler',
    'DunningRetryJob': 'billing.scheduler',
    'BillingJobRun': 'billing.scheduler',
    'SqliteBillingJobRunStore': 'billing.scheduler',
    'BillingJobRunStoreContract': 'billing.scheduler',
    'BillingTaxCountryPolicy': 'billing.tax_policy_bridge',
    'BillingTaxPolicyBridge': 'billing.tax_policy_bridge',
    'BillingTaxPolicyRegistry': 'billing.tax_policy_bridge',
    'BillableEvent': 'billing.billable_event',
    'CommercialCollectionAttempt': 'billing.commercial_cycle_contract',
    'CommercialCollectionResult': 'billing.commercial_cycle_contract',
    'CommercialInvoiceEnvelope': 'billing.invoice_lifecycle',
    'ConnectorUsageMeter': 'billing.connector_usage_meter',
    'ConnectorUsageRecord': 'billing.connector_usage_meter',
    'ChargebackCase': 'billing.chargeback_orchestrator',
    'ChargebackOrchestrator': 'billing.chargeback_orchestrator',
    'CreditBalance': 'billing.credit_balance',
    'SqliteRefundStore': 'billing.recovery_store',
    'SqliteChargebackStore': 'billing.recovery_store',
    'RefundStoreContract': 'billing.recovery_store',
    'ChargebackStoreContract': 'billing.recovery_store',
    'DisputeClassification': 'billing.dispute_policy',
    'DisputePolicy': 'billing.dispute_policy',
    'DisputeCase': 'billing.dispute_orchestrator',
    'DisputeOrchestrator': 'billing.dispute_orchestrator',
    'DisputeStoreContract': 'billing.dispute_orchestrator',
    'InMemoryDisputeStore': 'billing.dispute_orchestrator',
    'SqliteDisputeStore': 'billing.dispute_orchestrator',
    'DunningAction': 'billing.commercial_cycle_contract',
    'DunningOrchestrator': 'billing.dunning_orchestrator',
    'DunningPolicy': 'billing.dunning_policy',
    'EffectiveQuotaPolicy': 'billing.quota_policy',
    'InMemoryCollectionResultStore': 'billing.payment_collection',
    'InMemoryChargebackStore': 'billing.chargeback_orchestrator',
    'InMemoryCreditBalanceStore': 'billing.credit_balance',
    'InMemoryDunningScheduleStore': 'billing.dunning_orchestrator',
    'InMemoryLedgerStore': 'billing.ledger_store',
    'InMemoryTenantPlanStore': 'billing.tenant_plan_store',
    'InMemoryUsageMeter': 'billing.usage_meter',
    'InvoiceBuilder': 'billing.invoice_builder',
    'InvoiceEventMapper': 'billing.invoice_event_mapper',
    'InvoiceLifecycleService': 'billing.invoice_lifecycle',
    'InvoiceRegistry': 'billing.invoice_registry',
    'InvoiceLifecycleStatus': 'billing.commercial_cycle_contract',
    'InvoiceLineItem': 'billing.invoice_event_mapper',
    'LedgerEntry': 'billing.ledger_event',
    'LedgerPosting': 'billing.ledger_event',
    'LedgerStoreContract': 'billing.ledger_store',
    'OutcomeTariff': 'billing.outcome_tariff',
    'PaymentCollectionOrchestrator': 'billing.payment_collection',
    'PaymentCheckoutRequest': 'billing.payment_provider_contract',
    'PaymentCheckoutSession': 'billing.payment_provider_contract',
    'PaymentCustomerProfile': 'billing.payment_provider_contract',
    'PaymentProviderHealthRegistry': 'billing.payment_provider_health_registry',
    'PaymentProviderRegistration': 'billing.payment_provider_registry',
    'PaymentProviderRegistry': 'billing.payment_provider_registry',
    'PaymentProviderRouter': 'billing.payment_provider_router',
    'PaymentProviderSelection': 'billing.payment_provider_router',
    'PaymentProviderContract': 'billing.payment_provider_contract',
    'PaymentProviderCapabilities': 'billing.payment_provider_capability',
    'RoutingPaymentProviderAdapter': 'billing.payment_provider_adapter',
    'PlanChangePolicy': 'billing.plan_change_policy',
    'PlanChangeQuote': 'billing.plan_change_policy',
    'PlanQuotaLimit': 'billing.plan_contract',
    'PlanRateCardItem': 'billing.plan_contract',
    'QuotaEnforcementDecision': 'billing.quota_enforcement',
    'QuotaEnforcer': 'billing.quota_enforcement',
    'QuotaPolicyResolver': 'billing.quota_policy',
    'ReconciliationDrift': 'billing.commercial_cycle_contract',
    'ReconciliationReport': 'billing.reconciliation_service',
    'SettlementEngine': 'billing.settlement_engine',
    'SqliteCollectionResultStore': 'billing.sqlite_store',
    'SqliteLedgerStore': 'billing.sqlite_store',
    'SpendGuard': 'billing.spend_guard',
    'SpendGuardVerdict': 'billing.commercial_cycle_contract',
    'SpendLimitPolicy': 'billing.spend_guard',
    'SubscriptionCommercialEnvelope': 'billing.commercial_cycle_contract',
    'SubscriptionLifecycleService': 'billing.subscription_lifecycle',
    'SubscriptionLifecycleStatus': 'billing.commercial_cycle_contract',
    'TenantPlanStoreContract': 'billing.tenant_plan_store',
    'UsageMeterContract': 'billing.usage_meter',
    'ProviderHealthStatus': 'billing.payment_provider_health_registry',
    'RefundOrchestrator': 'billing.refund_orchestrator',
    'RefundRequest': 'billing.refund_orchestrator',
    'RefundResult': 'billing.refund_orchestrator',
    'InMemoryRefundStore': 'billing.refund_orchestrator',
    'UsageRecord': 'billing.usage_meter',
    'UsageRollup': 'billing.usage_rollup',
    'UsageRollupBuilder': 'billing.usage_rollup',
    'derive_lineage_metadata': 'billing.lineage',
    'invoice_lineage_root': 'billing.lineage',
    'next_cycle_window': 'billing.commercial_cycle_contract',
}

@pytest.mark.parametrize("first", [
    "runtime.platform.billing_scheduler_job_store",
    "runtime.platform.billing_scheduler_lease_store",
    "runtime.platform.billing_sqlite_store",
    "runtime.platform.billing_recovery_store",
    "runtime.platform.billing_dispute_store",
    "billing.commercial_cycle_contract",
    "billing.sqlite_store",
    "billing.invoice_registry",
    "billing",
])
def test_cold_module_order_and_exact_public_owner_identity(first):
    code = """
import importlib, json, sys
sys.path.insert(0, sys.argv[1])
first = sys.argv[2]
expected = json.loads(sys.argv[3])
module = importlib.import_module(first)
import billing
assert billing.__all__ == list(expected)
assert set(expected) <= set(dir(billing))
if first == "billing":
    assert not any(owner in sys.modules for owner in set(expected.values()))
namespace = {}
exec("from billing import *", namespace)
assert set(namespace) == set(expected) | {"__builtins__"}
for name, owner in expected.items():
    exact = getattr(importlib.import_module(owner), name)
    assert namespace[name] is exact
    assert getattr(billing, name) is exact
    assert vars(billing)[name] is exact
try:
    getattr(billing, "not_a_billing_export")
except AttributeError:
    pass
else:
    raise AssertionError("unknown export did not fail")
"""
    result = subprocess.run([sys.executable,"-I","-B","-c",code,str(ROOT),first,json.dumps(EXPECTED)],
                            capture_output=True,text=True,timeout=30)
    assert result.returncode == 0, result.stdout+result.stderr
