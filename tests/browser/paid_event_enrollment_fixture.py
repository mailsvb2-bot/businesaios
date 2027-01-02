"""Signed synthetic paid event registrations; no financial/network operation."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
from application.public_site.event_landing_registry import EventLandingRegistry
from billing.phase18_commercial_settlement import ProviderSettlementEvidence
from tests.api.test_owner_cost_statement_journey import build_cost_proof_fixture
from tests.integration.api.test_phase18_webinar_participant_journey import create_webinar, owner_commands
from tests.unit.application.public_site.test_event_landing_registry_phase18 import _content


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert runtime.name.startswith("bai-paid-event-enrollment-proof-")
    assert Path(os.environ["DATA_DIR"]).resolve() == data
    assert os.environ["BUSINESAIOS_ALLOW_NETWORK"] == "0"
    if os.environ["STORAGE_BACKEND"] == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert os.environ["STORAGE_BACKEND"] == "sqlite"
    f = build_cost_proof_fixture()
    original_pepper = os.environ["API_CONTROL_PLANE_API_KEY_PEPPER"]
    os.environ["API_CONTROL_PLANE_API_KEY_PEPPER"] = "isolated-cost-proof-registration-secret"
    app = f.surface.http_app
    assert type(f.store).__name__ == ("PostgresEventStore" if os.environ["STORAGE_BACKEND"] == "postgres" else "SqliteEventStore")
    scope = f.scope
    route = owner_commands(f.store, f.claims, scope["tenant_id"], scope["business_id"], actor=f.actor)
    event = create_webinar(route, f.store, scope["tenant_id"], scope["business_id"])
    registry = EventLandingRegistry(event_store=f.store, idempotency_store=f.claims, lead_registry=f.ctx["leads"])
    registry.commercial_ingress = CommercialIngressCoordinator(
        **{k: f.ctx[k] for k in ("customers", "conversations", "leads", "messages")})
    registry.create(**scope, event_id=event.event_id, webinar=True, content=_content("Synthetic webinar"),
                    source="manual", actor_id=f.actor, idempotency_key="paid-event-page")
    registry.transition(**scope, event_id=event.event_id, action="publish", expected_revision=1,
                        actor_id=f.actor, idempotency_key="paid-event-publish")
    program_id = f.ctx["published"]["id"]
    orders = {}
    for case, char in (("desk", "a"), ("mobile", "b")):
        registered = registry.register(**scope, event_id=event.event_id, email=f"{case}@example.org",
                                       participant_key=char*64, consent=True, idempotency_key=case)
        record = next(r for r in registry.registration_links(**scope, event_id=event.event_id)
                      if r["registration_id"] == registered["registration_id"])
        lead = f.ctx["leads"].get(**scope, lead_id=record["inquiry"]["lead_id"])
        assert lead.channel == "event_registration"
        order = f.ctx["purchase"].prepare_purchase(**scope, lead_id=lead.lead_id, customer_id=lead.customer_id,
                    program_id=program_id, offer_id="verified", idempotency_key="paid-event-"+case)
        opened = f.checkout.open_checkout(**scope, order_id=order.order_id)
        f.proofs[opened.external_reference] = ProviderSettlementEvidence(
            provider_name="sandbox", merchant_id="merchant", external_reference=opened.external_reference,
            order_id=order.order_id, invoice_id=order.invoice_id, **scope, currency=order.currency,
            amount_minor=order.amount_minor, status="succeeded", evidence_id="paid-event-"+case)
        assert f.settlement.reconcile(**scope, order_id=order.order_id).provider_verified
        orders[case] = {"order_id": order.order_id, "customer_id": lead.customer_id, "lead_id": lead.lead_id}
    os.environ["API_CONTROL_PLANE_API_KEY_PEPPER"] = original_pepper
    assert len(f.programs.list_enrollments(**scope, program_id=program_id)) == 1

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def bundle():
        return FileResponse(runtime / "bundle.js", media_type="application/javascript")

    @app.get("/styles.css")
    def styles():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def config():
        return {"owner": {**scope, "key": f.headers["x-api-key"]},
                "other": {"tenant_id": scope["tenant_id"], "business_id": "foreign", "key": f.foreign["x-api-key"]},
                "orders": orders, "program_id": program_id}

    @app.get("/__fixture__/counts")
    def counts():
        return {"calls": f.calls, "orders": len(f.purchases.orders.list_for_business(**scope)),
                "invoices": len(f.purchases.invoices.list_for_business(**scope)),
                "enrollments": f.programs.list_enrollments(**scope, program_id=program_id)}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
        ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
