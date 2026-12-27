"""Actual signed webhook HTTP -> existing CRM/lead/decision handoff -> SQLite sales owner.

Only the decision issuer/execution transport and credentials are synthetic;
the canonical policy, schema, signed ingress, replay, commercial registry and
storage paths are invoked unchanged. No provider API requests.
"""
import base64
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_admin_contract import ProviderActivationStatus
from application.business_autonomy.provider_admin_service import ProviderAdminService
from application.business_autonomy.provider_catalog import provider_map
from application.business_flows import bookings as bk
from application.business_flows import catalog as cg
from application.business_flows import projection, sales
from application.business_flows import promotions as pm
from application.lead.registry import LeadRegistry
from application.organization.registry import OrganizationRegistry
from core.actions.catalog import build_schema_registry
from core.events.log import EventLog
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from crm.customer_registry import CustomerRegistry
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.distributed_state import FileDistributedDocumentStore
from runtime.business_autonomy.provider_activation_store import FileProviderActivationStore
from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.execution.context import execution_business_scope
from runtime.handler_impl.domains.business_flow_ops import handle_bookings, handle_sales_pipeline
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from security.connector_secret_scope import ConnectorSecretScope
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault

CASES = [
    ("vk_messaging", "vk", "group_id", "901", "902"),
    ("max_messaging", "max", "bot_id", "901", "902"),
    ("whatsapp_cloud", "whatsapp", "phone_number_id", "account-a", "account-b"),
    ("instagram_messaging", "instagram", "ig_user_id", "1001", "1002"),
    ("messenger_messaging", "messenger", "page_id", "1001", "1002"),
    ("line_messaging", "line", "bot_user_id", "UaccountA", "UaccountB"),
    ("slack_messaging", "slack", "team_id", "TaccountA:Aapp", "TaccountB:Aapp"),
]
SECRET = "synthetic-shared-provider-secret"
USER = "777"
TEXT = "Хочу записаться"


def _body(provider_key, account, event="event-1", *, group=False, text=TEXT):
    if provider_key == "vk_messaging":
        return {"type": "message_new", "group_id": int(account), "event_id": event, "secret": SECRET,
                "object": {"message": {"from_id": int(USER), "peer_id": 2000000111 if group else int(USER), "text": text}}}
    if provider_key == "max_messaging":
        return {"update_type": "message_created", "message": {"sender": {"user_id": int(USER), "is_bot": False},
                "recipient": {"user_id": int(account), "chat_id": 171717, "chat_type": "chat" if group else "dialog"},
                "body": {"mid": event, "text": text}}}
    if provider_key == "whatsapp_cloud":
        return {"object": "whatsapp_business_account", "entry": [{"id": "waba", "changes": [
            {"field": "messages", "value": {"metadata": {"phone_number_id": account},
                "messages": [{"id": event, "from": USER, "type": "text", "text": {"body": TEXT}}]}}]}]}
    if provider_key in {"instagram_messaging", "messenger_messaging"}:
        return {"entry": [{"id": account, "messaging": [{"sender": {"id": USER},
                    "recipient": {"id": account}, "message": {"mid": event, "text": TEXT}}]}]}
    if provider_key == "line_messaging":
        return {"destination": account, "events": [{"type": "message", "webhookEventId": event,
                "source": {"type": "group" if group else "user", "userId": USER,
                           **({"groupId": "foreign-group"} if group else {})},
                "message": {"type": "text", "id": event, "text": TEXT}}]}
    team, app = account.split(":")
    return {"type": "event_callback", "team_id": team, "api_app_id": app, "event_id": event,
            "event": {"type": "message", "channel_type": "channel" if group else "im",
                      "channel": "Dprivate", "user": USER, "text": TEXT, "ts": event}}


def _request(provider_key, payload):
    raw = json.dumps(payload).encode()
    if provider_key == "vk_messaging":
        return raw, {}
    if provider_key == "max_messaging":
        return raw, {"X-Max-Bot-Api-Secret": SECRET}
    if provider_key == "line_messaging":
        sig = base64.b64encode(hmac.digest(SECRET.encode(), raw, "sha256")).decode()
        return raw, {"X-Line-Signature": sig}
    if provider_key == "slack_messaging":
        stamp = str(int(time.time()))
        sig = hmac.new(SECRET.encode(), b"v0:" + stamp.encode() + b":" + raw, hashlib.sha256).hexdigest()
        return raw, {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": "v0=" + sig}
    return raw, {"X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()}


@pytest.mark.parametrize("provider_key,channel,account_field,account_a,account_b", CASES)
def test_signed_native_account_scopes_sales_fact_and_prevents_telegram_fallback(
        tmp_path, monkeypatch, provider_key, channel, account_field, account_a, account_b):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BAI_WEBHOOK_RECIPIENT_BINDING_STRICT", raising=False)
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    provider = provider_map()[provider_key]
    vault, claims = InMemorySecretVault(), InMemoryIdempotencyStore()
    activation = FileProviderActivationStore(FileDistributedDocumentStore(tmp_path / "docs"))
    states, effects_calls, local_replies = [], [], []

    with SqliteEventStore(str(tmp_path / "target.sqlite")) as store:
        for business, account in (("business-a", account_a), ("business-b", account_b)):
            orgs = OrganizationRegistry(event_store=store, idempotency_store=claims)
            orgs.create(tenant_id="t", business_id=business, organization_id=business,
                        idempotency_key="org-" + business, name=business)
            secret_field = "channel_secret" if provider_key == "line_messaging" else "webhook_secret" if provider_key in {"slack_messaging", "vk_messaging", "max_messaging"} else "app_secret"
            values = {secret_field: SECRET, account_field: account}
            if provider_key == "slack_messaging":
                team, app = account.split(":")
                values.update(team_id=team, api_app_id=app)
            for field, value in values.items():
                vault.seed_plaintext(ref=SecretRef(tenant_id="t", connector_id=provider.connector_id,
                    scope=business, secret_name=f"{provider.connector_id}.{field}"), plaintext=value)
            activation.put(ProviderActivationStatus(tenant_id="t", business_id=business,
                provider_key=provider_key, connected=True, connector_id=provider.connector_id,
                title=provider.title, channel_kind=provider.channel_kind, secret_fields_bound=tuple(values),
                last_updated_utc="", governance_enabled=True, persistent_surfaces=(), onboarding_ready=True))
        customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=InMemorySecretVault())
        conversations = ConversationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
        messages, leads = MessageRegistry(event_store=store, idempotency_store=claims), LeadRegistry(event_store=store, idempotency_store=claims)

        class Core:
            def issue(self, state):
                states.append(state)
                action = UnifiedTelegramPolicyV3().propose(state)
                assert action.action in {"sales_pipeline@v1", "bookings@v1"}
                payload = {"tenant_id": state.tenant_id, **action.payload}
                build_schema_registry().validate(action.action, payload)
                return SimpleNamespace(decision=SimpleNamespace(decision_id=state.correlation_id,
                    correlation_id=state.correlation_id), payload=payload, action=action.action)

        class Effects:
            def track_event(self, **kw):
                effects_calls.append(kw)
                at = int(time.time()*1000) if kw.get("payload",{}).get("step") == "promotion_opened" else 1790000000000
                EventLog(store, tenant="t").emit(**kw, source="tracking", timestamp_ms=at)
                return {"ok": True}

            def send_message(self, **kw):
                assert kw["channel"] == channel and channel in {"vk", "max"}
                local_replies.append(kw)
                if kw.get("track_event_type"):
                    EventLog(store, tenant="t").emit(event_type=kw["track_event_type"], source="tracking",
                        user_id=kw["user_id"], payload=kw["track_payload"], decision_id=kw["decision_id"],
                        correlation_id=kw["correlation_id"], timestamp_ms=1790000000010 + len(local_replies))
                return {"ok": True, "router_evidence": {"source": "synthetic-fixture", "message_id": "synthetic-accept"}}

        class Executor:
            def execute(self, envelope):
                handler = handle_bookings if envelope.action == "bookings@v1" else handle_sales_pipeline
                with execution_business_scope(envelope.payload.get("business_id")):
                    return handler(envelope.payload, Effects(), envelope, event_store=store)

        service = ProviderAdminService(onboarding_service=None, secret_vault=vault,
            connector_secret_scope=ConnectorSecretScope(), activation_store=activation,
            idempotency_store=claims, inbound_processor=ProviderWebhookInboundProcessor(Core(), Executor()),
            customer_registry=customers, conversation_registry=conversations,
            message_registry=messages, lead_registry=leads)
        handlers = ProviderAdminRouteHandlers(service_factory=lambda **_: service)
        router = APIRouter()
        register_provider_webhook_routes(router=router, provider_admin_handlers=handlers)
        app = FastAPI()
        app.include_router(router)

        def post(business, payload):
            raw, headers = _request(provider_key, payload)
            return client.post(f"/providers/webhook/t/{business}/{provider_key}", content=raw, headers=headers)

        with TestClient(app) as client:
            # Even an app secret shared between A/B cannot authorize the other account.
            payload = _body(provider_key, account_a)
            assert post("business-b", payload).status_code == 403
            assert not states
            assert post("business-a", payload).status_code == 200
            assert post("business-a", payload).status_code == 200
            assert len(states) == 1
            # Concurrent retries must not produce two sales facts/decisions.
            with ThreadPoolExecutor(max_workers=2) as pool:
                codes = list(pool.map(lambda _: post("business-b", _body(provider_key, account_b)).status_code, range(2)))
            assert 200 in codes and set(codes) <= {200, 503}
            assert len(states) == 2

            prior = activation.get(tenant_id="t", business_id="business-a", provider_key=provider_key)
            activation.put(replace(prior, connected=False, onboarding_ready=False))
            assert post("business-a", _body(provider_key, account_a, "revoked")).status_code == 403
            activation.put(prior)
            original_verify = ProviderWebhookRuntime.verify
            def race(self, **kw):
                result = original_verify(self, **kw)
                activation.put(replace(prior, connected=False, onboarding_ready=False))
                return result
            with monkeypatch.context() as patch:
                patch.setattr(ProviderWebhookRuntime, "verify", race)
                assert post("business-a", _body(provider_key, account_a, "revoked-in-flight")).status_code == 403
            activation.put(prior)
            assert len(states) == 2
            if channel in {"slack", "line", "vk", "max"}:
                response = post("business-a", _body(provider_key, account_a, "event-group", group=True))
                assert response.status_code == 200 and len(states) == 2
                if channel == "vk":
                    assert response.text == "ok"  # official VK transport ACK; no business decision
                else:
                    assert response.json()["metadata"]["messaging_inbound_result"]["status"] == "private_commercial_scope_unverified"
                    assert not response.json()["metadata"]["commercial_lead"]
            if channel == "max":
                # Provider callback references the bot-authored menu; the actor is
                # callback.user, not message.sender. Native callback acknowledgement
                # stays disabled here; transport is a sandbox.
                monkeypatch.delenv("BAI_MAX_NATIVE_BUTTONS_ENABLED", raising=False)
                callback = {"update_type": "message_callback", "callback": {"callback_id": "cb-1",
                    "payload": "bk:list:0", "user": {"user_id": int(USER), "is_bot": False}},
                    "message": {"sender": {"user_id": int(account_a), "is_bot": True},
                                "recipient": {"chat_id": 171717, "chat_type": "dialog", "user_id": int(USER)},
                                "body": {"text": "old menu", "mid": "bot-mid"}}}
                assert post("business-b", callback).status_code == 403
                assert post("business-a", callback).status_code == 200
                assert post("business-a", callback).status_code == 200
                assert states[-1].user_id == USER and states[-1].session["verified_provider_account_id"] == account_a
                assert len(local_replies) == 1
            if channel in {"vk", "max"}:
                # The actual scoped catalog owner and promotion owner create an
                # opaque token, consumed by the ordinary native /start route.
                direction = cg.create_direction(cg.replay([]), "Service A")
                offering = cg.create_offering(cg.replay([direction]), "individual | Service A | description | 1")
                catalogue = cg.replay([direction, offering])
                off = next(iter(catalogue.offerings.values()))
                scoped, _ = pm.scope_for_slot(catalogue, "t", "business-a", off.offering_id)
                slot = {**bk.parse_slot("2027-01-21 15:00 60 Service A", now_ms=1790000000000),
                        "offering_id": off.offering_id}
                # Use the actual existing owner promotion sub-dispatch so
                # its product scope is registered by the same code as production.
                for offset, (event_type, fact) in enumerate((("business_admin@v1", direction), ("business_admin@v1", offering),
                                         ("bookings@v1", slot))):
                    EventLog(store, tenant="t").emit(event_type=event_type, source="fixture-owner", user_id="owner",
                        timestamp_ms=1790000000000 + offset, payload={**fact, "tenant_id": "t", "business_id": "business-a"})
                from runtime.handler_impl.domains.business_promotion_ops import _promotions
                saved = _promotions(lambda text, change: change, bk, "promote", "1 "+channel, 1790000000000,
                    bk.replay([slot]), [slot], user_id="owner", tenant_id="t", event_store=store, tz="UTC", business_id="business-a")
                assert saved["offering_id"] == off.offering_id and saved["direction_id"] == off.direction_id
                assert saved["commercial_scope"] == pm.scope_fact(scoped)["commercial_scope"]
                EventLog(store, tenant="t").emit(event_type="bookings@v1", source="fixture-owner", user_id="owner",
                    timestamp_ms=1790000000003, payload={**saved, "tenant_id": "t", "business_id": "business-a"})
                # Same token, correctly signed for the other business, is not
                # attributed; no native sender/context remapping occurs.
                text = "/start cpa_" + saved["source_token"]
                assert post("business-b", _body(provider_key, account_b, "foreign-promo", text=text)).status_code == 200
                assert "не найдена" in local_replies[-1]["text"]
                assert post("business-a", _body(provider_key, account_a, "own-promo", text=text)).status_code == 200
                assert post("business-a", _body(provider_key, account_a, "own-promo", text=text)).status_code == 200
                touches = [f for f in projection.flow_payloads(store, tenant_id="t", event_type="bookings@v1", business_id="business-a") if f.get("step") == "promotion_opened"]
                touch, = touches
                assert touch["commercial_scope"]["offering_id"] == off.offering_id
                assert touch["customer_id"] == f"{channel}:{account_a}:{USER}"
                assert not projection.flow_payloads(store, tenant_id="t", event_type="bookings@v1", business_id="business-b")
                assert "crm_origin" not in touch  # existing lead predates the promotion
                # A genuinely first native inquiry can bind the canonical origin;
                # a replay is still one touch, not another buyer or lead.
                first = _body(provider_key, account_a, "first-promo", text=text)
                if channel == "vk":
                    first["object"]["message"].update(from_id=778, peer_id=778)
                else:
                    first["message"]["sender"]["user_id"] = 778
                    first["message"]["recipient"]["chat_id"] = 171718
                assert post("business-a", first).status_code == 200
                assert post("business-a", first).status_code == 200
                opened = [f for f in projection.flow_payloads(store, tenant_id="t", event_type="bookings@v1", business_id="business-a") if f.get("step") == "promotion_opened"]
                assert len(opened) == 2
                [bound] = [f for f in opened if f.get("crm_origin")]
                scope = {"tenant_id":"t","business_id":"business-a"}
                origin = bound["crm_origin"]
                lead = leads.get(**scope,lead_id=origin["lead_id"])
                assert (lead.origin_message_id,lead.customer_id,lead.channel) == (origin["message_id"],origin["customer_id"],channel)
                assert bound["customer_id"] == f"{channel}:{account_a}:778"
                from application.business_flows.promotion_attribution import verified_promotion_funnel
                from application.commerce.phase18_commercial_context import CommercialJourneyContextReader
                reader = CommercialJourneyContextReader(leads=leads,customers=customers,conversations=conversations,messages=messages,programs=None,orders=None,invoices=None)
                report=verified_promotion_funnel(projection.flow_rows(store,event_type="bookings@v1",strict=True,**scope),leads.commercial_history(**scope),[],
                    now_ms=int(time.time()*1000),origin_reader=reader.inquiry_origin,event_store=store,proof_available=False,scope=scope)
                assert report["verified_first_inquiries"] == report["unallocated_opens"] == 1
                # An otherwise valid historical origin copied to a different
                # native sender/account is not another current verified inquiry.
                rows=projection.flow_rows(store,event_type="bookings@v1",strict=True,**scope)
                mismatched={**bound,"customer_id":f"{channel}:{account_b}:778"}
                checked=verified_promotion_funnel([*rows,(int(time.time()*1000),mismatched)],leads.commercial_history(**scope),[],
                    now_ms=int(time.time()*1000),origin_reader=reader.inquiry_origin,event_store=store,proof_available=False,scope=scope)
                assert checked["verified_first_inquiries"]==1 and checked["unallocated_opens"]==2
                [row]=report["rows"]
                assert row["campaign_id"] == saved["promotion_id"] and row["channel"] == channel
                assert row["review"]["primary_review_stage"] is None and not report["causality_proven"] and not report["outreach_authorized"]
                assert not projection.flow_payloads(store, tenant_id="t", event_type="bookings@v1", business_id="business-b")

        for business, account in (("business-a", account_a), ("business-b", account_b)):
            rows = projection.flow_payloads(store, tenant_id="t", business_id=business, event_type="sales_pipeline@v1")
            fact, = rows
            assert fact["source"] == channel and fact["provider_account_id"] == account
            assert fact["customer_id"] == USER and "note" not in fact
            assert len(sales.replay(rows).leads) == 1
            assert leads.list_for_business(tenant_id="t", business_id=business)
        assert sum(call["event_type"] == "sales_pipeline@v1" for call in effects_calls) == 2
        assert states[0].session["verified_provider_account_id"] == account_a
        assert states[1].session["verified_provider_account_id"] == account_b
        assert states[0].product["business_id"] == "business-a"
        assert states[1].product["business_id"] == "business-b"
