"""P3-49: business invoices reconciled against PSP-confirmed facts by the canonical billing reconciler."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from billing.invoice_lifecycle import CommercialInvoiceEnvelope, InvoiceLifecycleStatus
from billing.reconciliation_service import BillingReconciliationService

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 11, 18, tzinfo=UTC)


def _inv(invoice_id, status, paid, total=10_000, business="b1"):
    return CommercialInvoiceEnvelope(tenant_id="t1", invoice_id=invoice_id, business_id=business, currency="RUB",
                                     subtotal_minor=total, total_minor=total, status=status, issued_at=NOW, paid_minor=paid)


def test_paid_invoices_must_have_psp_proof():
    service = BillingReconciliationService()  # no ledger_store: the invoice registry is the only money record
    clean = service.reconcile_commercial(tenant_id="t1", business_id="b1", psp_verified_invoice_ids=["i1"],
                                         invoices=[_inv("i1", InvoiceLifecycleStatus.PAID, 10_000), _inv("i2", InvoiceLifecycleStatus.ISSUED, 0)])
    assert clean.is_clean
    report = service.reconcile_commercial(tenant_id="t1", business_id="b1", psp_verified_invoice_ids=[],
                                          invoices=[_inv("i1", InvoiceLifecycleStatus.PAID, 10_000),
                                                    _inv("x", InvoiceLifecycleStatus.PAID, 5_000, total=5_000, business="other")])
    keys = [d.drift_key for d in report.drifts]
    assert keys == ["commercial_paid_without_psp_proof", "commercial_paid_vs_psp_verified"]
    assert report.drifts[1].expected_minor == 10_000 and report.drifts[1].observed_minor == 0  # other business ignored
    assert all(d.details["source"] == "billing.invoice_registry" for d in report.drifts)


def test_proof_on_unpaid_invoice_and_void_invoices():
    service = BillingReconciliationService()
    report = service.reconcile_commercial(tenant_id="t1", business_id="b1", psp_verified_invoice_ids=["i3"],
                                          invoices=[_inv("i3", InvoiceLifecycleStatus.PARTIALLY_PAID, 4_000),
                                                    _inv("v", InvoiceLifecycleStatus.VOID, 0)])
    assert report.drifts[0].drift_key == "commercial_psp_proof_without_full_payment"


def test_platform_reconcile_still_requires_its_ledger():
    with pytest.raises(ValueError, match="ledger_store"):
        BillingReconciliationService().reconcile(tenant_id="t1", invoices=[], usage_rollups=[])


def test_route_reuses_owners_and_is_flagged():
    route = (ROOT / "adapters/api/fastapi/business_workspace_commercial_routes.py").read_text(encoding="utf-8")
    assert '"BAI_COMMERCIAL_RECONCILIATION_ENABLED", False' in route and "reconcile_commercial(" in route
    assert "LedgerStore" not in route and "InMemoryLedgerStore" not in route
    ui = (ROOT / "frontend/src/CommercialSalesWorkspace.jsx").read_text(encoding="utf-8")
    assert 'VITE_BAI_COMMERCIAL_RECONCILIATION === "true"' in ui and '"/reconciliation"' in ui


def test_end_to_end_with_canonical_settlement_reconciler():
    from adapters.api.fastapi.business_workspace_commercial_routes import _order_status
    from tests.integration.api.test_phase18_commercial_settlement_journey import build

    env = build()
    scope, order, purchases, checkout = env["scope"], env["order"], env["purchases"], env["checkout"]

    def report():
        row = _order_status(purchases, scope["tenant_id"], scope["business_id"], order.order_id, checkout=checkout)
        invoice = env["invoices"].get(**scope, invoice_id=row["invoice_id"])
        return BillingReconciliationService().reconcile_commercial(
            **scope, invoices=[invoice], psp_verified_invoice_ids=[row["invoice_id"]] if row["provider_verified"] else [])

    assert report().is_clean  # issued, unpaid: nothing claimed, nothing verified
    env["reconciler"].reconcile(**scope, order_id=order.order_id)
    assert report().is_clean  # paid through verified PSP evidence: claimed == verified


def test_opposite_currency_discrepancies_do_not_cancel():
    claimed_rub = _inv("rub", InvoiceLifecycleStatus.PAID, 10_000)
    observed_stars = replace(_inv("stars", InvoiceLifecycleStatus.ISSUED, 0), currency="XTR")
    report = BillingReconciliationService().reconcile_commercial(
        tenant_id="t1", business_id="b1", invoices=[claimed_rub, observed_stars],
        psp_verified_invoice_ids=["stars"],
    )
    assert not report.is_clean
    marker = next(d for d in report.drifts if d.drift_key == "commercial_mixed_currency")
    assert marker.details["currencies"] == ["RUB", "XTR"]
    assert marker.expected_minor == marker.observed_minor == marker.delta_minor == 0
    totals = {d.details["currency"]: d.delta_minor for d in report.drifts
              if d.drift_key == "commercial_paid_vs_psp_verified"}
    assert totals == {"RUB": -10_000, "XTR": 10_000}
    invoice_rows = {d.details["invoice_id"]: d.details["currency"] for d in report.drifts
                    if "invoice_id" in d.details}
    assert invoice_rows == {"rub": "RUB", "stars": "XTR"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_frontend_reconciliation_scope_currency_and_legacy_contract():
    subprocess.run(["node", str(ROOT / "frontend/scripts/check-commercial-reconciliation.mjs")], check=True, timeout=30)
    ui = (ROOT / "frontend/src/CommercialSalesWorkspace.jsx").read_text(encoding="utf-8")
    assert "reconcilePresentation(report, tenantId, businessId, orders)" in ui
    assert "generation !== reconciliationGeneration.current" in ui
    assert "reconciliationSnapshot?.auth === auth" in ui
    assert 'orders[0]?.currency || "RUB"' not in ui
