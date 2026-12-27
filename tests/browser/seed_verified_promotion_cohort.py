"""Private synthetic historical fixture for real production owner UI proof.

Actual signed native ingress writing this same opaque proof is independently
covered by test_native_business_ingress_extended. No real provider or message.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from application.business_flows import promotions
from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
from application.lead.registry import LeadRegistry
from application.organization.registry import OrganizationRegistry
from contracts.messaging_event_identity import MessageDirection, MessageIdentity
from contracts.product_contract import CommercialScope
from core.events.log import EventLog
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from security.secret_vault import build_default_secret_vault
from tests.support.owner_access import owner_access


def main():
    directory, intake, tenant, business, user, channel = sys.argv[1:]
    root = Path(directory).resolve()
    dsn=urlparse(os.environ.get("POSTGRES_DSN") or os.environ.get("DATABASE_URL",""))
    if (not root.is_dir() or not root.name.startswith("businessaios-browser-e2e-") or dsn.hostname!="127.0.0.1"
            or dsn.path!="/bai_promotion_funnel_proof" or os.environ.get("BUSINESAIOS_ALLOW_NETWORK")!="0"
            or not re.fullmatch(r"cta-[0-9a-f]{16}",intake) or channel not in {"vk","max"}
            or (tenant,business,user)!=tuple(f"{kind}-{intake}" for kind in ("tenant","business","user"))):
        raise RuntimeError("isolated_synthetic_promotion_fixture_required")
    scope={"tenant_id":tenant,"business_id":business}
    claims=InMemoryIdempotencyStore()
    store, stack=build_canonical_ontology_event_store(None)
    with stack:
        OrganizationRegistry(event_store=store,idempotency_store=claims).create(**scope,organization_id=business,idempotency_key="promotion-owner")
        owner_access(store,tenant,business,True,actor=user)
        customers=CustomerRegistry(event_store=store,idempotency_store=claims,pii_vault=build_default_secret_vault())
        conversations=ConversationRegistry(event_store=store,idempotency_store=claims,customer_registry=customers)
        messages=MessageRegistry(event_store=store,idempotency_store=claims)
        leads=LeadRegistry(event_store=store,idempotency_store=claims)
        historical=time.time()-45*86400
        with patch("time.time",return_value=historical),patch("time.time_ns",return_value=int(historical*1_000_000_000)):
            customer=customers.ensure_customer_identity(**scope,channel=channel,external_subject="778",provider_account_id="901").customer
            conversation=conversations.ensure_ingress(**scope,customer_id=customer.customer_id,channel=channel,route_ref="778" if channel=="vk" else "171718",contact_id="synthetic-promotion-"+intake)
            parties={"customer_id":customer.customer_id,"conversation_id":conversation.conversation_id}
            message=messages.record(identity=MessageIdentity(message_id="synthetic-promotion-"+intake,**scope,channel=channel,direction=MessageDirection.INBOUND),**parties)
            receipt=CommercialIngressCoordinator(customers=customers,conversations=conversations,messages=messages,leads=leads).ensure_verified_ingress(**scope,**parties,message_id=message.message_id,channel=channel)
        campaign=promotions.save({},slot_id="synthetic-slot",channel=channel,brief=promotions.Brief("Business","services","Synthetic","", "Test",60),
                                 new_token="fixtureToken123",commercial_scope=CommercialScope(tenant,business,"BUSINESS"))
        camp=promotions.replay([campaign])[campaign["promotion_id"]]
        origin={"lead_id":receipt.lead_id,"customer_id":customer.customer_id,"message_id":message.message_id,"channel":channel}
        log=EventLog(store,tenant=tenant)
        at=int(historical*1000)
        for offset,fact in [(-86400000,campaign),(1,{**promotions.opened_fact(camp,f"{channel}:901:778"),"crm_origin":origin}),
                            (2,promotions.opened_fact(camp,f"{channel}:901:779"))]:
            log.emit(event_type="bookings@v1",source="synthetic-promotion-browser-fixture",user_id=user,timestamp_ms=at+offset,payload={**scope,**fact})
        print("PROMOTION_COHORT_SEED_OK "+json.dumps({"lead_id":receipt.lead_id,"promotion_id":campaign["promotion_id"]}))


if __name__=="__main__":
    main()
