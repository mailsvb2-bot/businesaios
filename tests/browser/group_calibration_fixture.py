"""Private synthetic historical proof for actual owner calibration journeys."""
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
from application.organization.registry import OrganizationRegistry
from billing.payment_provider_contract import PaymentCheckoutSession
from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime import executor_api_support
from security.secret_vault import build_default_secret_vault
from tests.integration.api.test_phase18_commercial_context_journey import _build
from tests.support.owner_access import owner_access

MERCHANT = "calibration-synthetic-merchant"


def synthetic_payment():
    proofs, calls = {}, []
    def create(request):
        ref = request.metadata["order_id"]
        calls.append("checkout")
        return PaymentCheckoutSession(tenant_id=request.tenant_id, provider_name="sandbox", external_reference=ref,
            checkout_url="https://sandbox.example/checkout", status="pending", amount_minor=request.amount_minor, currency=request.currency)
    def lookup(**kwargs):
        calls.append("lookup")
        return proofs[kwargs["external_reference"]]
    return SimpleNamespace(create_checkout=create), SimpleNamespace(fetch_settlement_evidence=lookup), proofs, calls


@contextmanager
def synthetic_commerce():
    adapter, verifier, _, calls = synthetic_payment()
    original = executor_api_support.build_canonical_program_commerce
    def commerce(**kwargs):
        return original(**{**kwargs, "commercial_payment_adapter":adapter,"commercial_payment_verifier":verifier,
                           "commercial_reversal_reader":lambda **scope: False,"commercial_merchant_id":MERCHANT})
    with patch.object(executor_api_support, "build_canonical_program_commerce", commerce):
        yield calls


def boot_with_synthetic_provider(builder):
    with synthetic_commerce() as calls:
        return builder(), calls


@contextmanager
def historical(now_ms, age):
    ts = (now_ms-age*86400000)/1000
    with patch("time.time", return_value=ts), patch("time.time_ns", return_value=int(ts*1_000_000_000)):
        yield


def seed_calibration(store, scope, actor):
    claims = InMemoryIdempotencyStore()
    OrganizationRegistry(event_store=store,idempotency_store=claims).create(**scope, organization_id=scope["business_id"],idempotency_key="calibration-owner")
    owner_access(store, scope["tenant_id"], scope["business_id"], True, actor=actor)
    now = int(time.time()*1000)
    with historical(now,105):
        with patch("tests.integration.api.test_phase18_commercial_context_journey.InMemorySecretVault", return_value=build_default_secret_vault()):
            ctx = _build(store, verified_ingress=True, scope=scope)
        def make_lead(i):
            customer = ctx["customers"].ensure_customer_identity(**scope,channel="telegram",external_subject=f"calibration-{i}").customer
            conversation = ctx["conversations"].ensure_ingress(**scope,customer_id=customer.customer_id,channel="telegram",route_ref=f"calibration-chat:{i}",contact_id=f"calibration-message:{i}")
            return ctx["leads"].create(**scope,lead_id=f"calibration-lead-{i}",idempotency_key=f"calibration-lead-{i}",customer_id=customer.customer_id,conversation_id=conversation.conversation_id,channel="telegram",status="new")
        train=[ctx["lead"]]+[make_lead(i) for i in range(1,100)]
    with historical(now,45):
        holdout=[make_lead(i) for i in range(100,180)]
    adapter, verifier, proofs, calls = synthetic_payment()
    _, canonical, _, _, _ = executor_api_support.build_canonical_program_commerce(event_store=store,idempotency_store=ctx["claims"],canonical_customers=ctx["customers"])
    ctx["purchase"].orders=canonical.orders
    checkout=CommercialCheckoutCoordinator(purchase_service=ctx["purchase"],payment_adapter=adapter,event_store=store,idempotency_store=ctx["claims"])
    settlement=CommercialSettlementReconciler(purchases=ctx["purchase"],checkouts=checkout,payment_verifier=verifier,configured_merchant_id=MERCHANT)
    def purchase(lead, age, verified=True):
        key="calibration-"+lead.lead_id
        with historical(now,age):
            order=ctx["purchase"].prepare_purchase(**scope,lead_id=lead.lead_id,customer_id=lead.customer_id,
                program_id=ctx["published"]["id"],offer_id="verified",idempotency_key=key,currency="RUB")
            if verified:
                opened=checkout.open_checkout(**scope,order_id=order.order_id)
                proofs[opened.external_reference]=ProviderSettlementEvidence(provider_name="sandbox",merchant_id=MERCHANT,external_reference=opened.external_reference,
                    order_id=order.order_id,invoice_id=order.invoice_id,**scope,currency=order.currency,amount_minor=order.amount_minor,status="succeeded",evidence_id=key)
                assert settlement.reconcile(**scope,order_id=order.order_id).provider_verified
            else:
                ctx["invoices"].record_payment(**scope,invoice_id=order.invoice_id,amount_minor=order.amount_minor,idempotency_key=key)
    for leads, age in ((train[:12],95),(holdout[:10],35)):
        for lead in leads:
            with historical(now,age+1):
                ctx["leads"].record_work(**scope,lead_id=lead.lead_id,actor_id=actor,idempotency_key="calibration-q-"+lead.lead_id,status="qualified",occurred_at_ms=now-(age+1)*86400000)
            purchase(lead,age)
    assert calls.count("checkout")==calls.count("lookup")==22
    return lambda: purchase(holdout[-1],35,False)


def main():
    dsn=urlparse(os.environ.get("POSTGRES_DSN") or os.environ.get("DATABASE_URL",""))
    if dsn.hostname!="127.0.0.1" or dsn.path!="/bai_acg4_proof" or os.environ.get("BUSINESAIOS_ALLOW_NETWORK")!="0":
        raise RuntimeError("isolated_calibration_pg_required")
    if sys.argv[1]=="server":
        from scripts.server.run_profile import main as run
        if os.environ.get("API_HOST")!="127.0.0.1" or "businessaios-browser-e2e-" not in os.environ.get("APP_RUNTIME_DATA_DIR",""):
            raise RuntimeError("isolated_calibration_browser_required")
        with synthetic_commerce() as calls:
            run()
        assert not calls
        return
    mode, runtime, intake, tenant, business, user=sys.argv[1:]
    root=Path(runtime).resolve()
    if mode!="seed" or not root.is_dir() or not root.name.startswith("businessaios-browser-e2e-") or not re.fullmatch(r"cta-[0-9a-f]{16}",intake) or (tenant,business,user)!=tuple(f"{kind}-{intake}" for kind in ("tenant","business","user")):
        raise RuntimeError("isolated_calibration_cta_required")
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
    store, stack=build_canonical_ontology_event_store(None)
    with stack:
        seed_calibration(store,{"tenant_id":tenant,"business_id":business},user)
    print("SYNTHETIC_CALIBRATION_SEEDED")


if __name__=="__main__":
    main()
