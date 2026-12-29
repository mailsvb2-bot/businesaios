"""Synthetic role/organization seed for an isolated Playwright-generated CTA account.

Never invoked by application code. The browser first proves provisional CTA denial;
this fixture then models a separately verified owner in the disposable test store.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from application.organization.registry import OrganizationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
from tests.support.owner_access import owner_access


def main() -> None:
    runtime_path, intake, tenant, business, user, *extra = sys.argv[1:]
    if extra not in ([], ["crm-next", "telegram"], ["crm-next", "line"], ["mature-loss", "telegram"], ["mature-loss", "line"], ["mature-growth", "telegram"], ["mature-growth", "line"], ["observed-funnel", "telegram"], ["observed-funnel", "line"]):
        raise RuntimeError("unsupported_synthetic_seed")
    root = Path(runtime_path).resolve()
    if not root.is_dir() or not root.name.startswith("businessaios-browser-e2e-"):
        raise RuntimeError("isolated_browser_runtime_required")
    if not re.fullmatch(r"cta-[0-9a-f]{16}", intake) or (tenant, business, user) != tuple(f"{kind}-{intake}" for kind in ("tenant", "business", "user")):
        raise RuntimeError("synthetic_cta_coordinates_required")
    os.environ["DATA_DIR"] = str(root / "data")
    os.environ["EVENTS_SQLITE_PATH"] = str(root / "data" / "runtime" / "events.db")
    if os.environ.get("BAIOS_E2E_STORAGE_BACKEND") == "postgres":
        dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("DATABASE_URL", "")
        # Deep release CI provisions its own pinned PostgreSQL service at the
        # Docker bridge gateway. Never accept arbitrary private or remote DSNs.
        address = urlparse(dsn)
        if os.environ.get("CI") != "1" or os.environ.get("GITHUB_ACTIONS") != "true" or (address.username, address.password, address.port, address.path) != ("postgres", "postgres", 5432, "/businesaios"):
            raise RuntimeError("isolated_ci_postgres_required")
        gateway = subprocess.check_output(["docker", "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}"], text=True, timeout=5).strip()
        if address.hostname not in {"localhost", "127.0.0.1", "postgres", gateway}:
            raise RuntimeError("isolated_ci_postgres_required")
    else:
        os.environ["STORAGE_BACKEND"] = "sqlite"
        if not (root / "data" / "runtime" / "events.db").is_file():
            raise RuntimeError("browser_event_store_missing")
    store, stack = build_canonical_ontology_event_store(None)
    with stack:
        claims = InMemoryIdempotencyStore()
        OrganizationRegistry(event_store=store, idempotency_store=claims).create(
            tenant_id=tenant, business_id=business, organization_id=business,
            name="Verified synthetic commercial owner", idempotency_key="browser-verified-" + intake,
            timezone_name="Europe/Berlin" if extra else None,
        )
        owner_access(store, tenant, business, True, actor=user)
        if extra:
            from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
            from application.lead.registry import LeadRegistry
            from contracts.messaging_event_identity import MessageDirection, MessageIdentity
            from crm.customer_registry import CustomerRegistry
            from runtime.messaging.conversation_registry import ConversationRegistry
            from runtime.messaging.message_registry import MessageRegistry
            from security.secret_vault import build_default_secret_vault

            channel = extra[1]
            scope = {"tenant_id": tenant, "business_id": business}
            subject = "U-fixture-" + intake if channel == "line" else "synthetic-" + intake
            customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=build_default_secret_vault())
            conversations = ConversationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
            messages, leads = MessageRegistry(event_store=store, idempotency_store=claims), LeadRegistry(event_store=store, idempotency_store=claims)
            def seed_ingress(subject, reference):
                customer = customers.ensure_customer_identity(**scope, channel=channel, external_subject=subject).customer
                conversation = conversations.ensure_ingress(**scope, customer_id=customer.customer_id, channel=channel,
                    route_ref=subject, contact_id=reference)
                parties = {"customer_id": customer.customer_id, "conversation_id": conversation.conversation_id}
                message = messages.record(identity=MessageIdentity(**scope, channel=channel, direction=MessageDirection.INBOUND,
                    message_id=reference), **parties)
                return CommercialIngressCoordinator(customers=customers, conversations=conversations, messages=messages,
                    leads=leads).ensure_verified_ingress(**scope, channel=channel, message_id=message.message_id, **parties)

            if extra[0] == "observed-funnel":
                import json

                from tests.api.test_recorded_sales_funnel_owner_journey import seed_recorded_sales

                identities = seed_recorded_sales(store, customers, tenant=tenant, business=business, actor=user, channel=channel,
                    subject_prefix=subject, tag=intake)
                print("RECORDED_SALES_FUNNEL_SEED_OK", json.dumps(identities))
                return

            if extra[0] in {"mature-loss", "mature-growth"}:
                import json
                import time
                from unittest.mock import patch

                now = time.time()
                seeded = {}
                for name, age in ((("new", 70), ("qualified", 45), ("immature", 10)) if extra[0] == "mature-loss" else tuple((f"lead-{i}", 60) for i in range(30))):
                    historical = now-age*86400
                    with patch("time.time", return_value=historical), patch("time.time_ns", return_value=int(historical*1_000_000_000)):
                        receipt = seed_ingress(subject+"-"+name, "fixture-inbound-"+intake+"-"+name)
                    if name == "qualified" or name in {f"lead-{i}" for i in range(4)}:
                        leads.update(**scope, lead_id=receipt.lead_id, status="qualified", idempotency_key="fixture-loss-q-"+intake+"-"+name,
                            occurred_at_ms=int((historical+86400)*1000))
                    seeded[name] = receipt.lead_id
                print("MATURE_FUNNEL_SEED_OK", json.dumps(seeded))
            else:
                receipt = seed_ingress(subject, "fixture-inbound-" + intake)
                lead = leads.update(**scope, lead_id=receipt.lead_id, status="qualified", idempotency_key="fixture-qualified-" + intake)
                print("CRM_NEXT_SEED_OK", lead.lead_id)


if __name__ == "__main__":
    main()
