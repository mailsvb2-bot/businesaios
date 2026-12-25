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
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_admin_contract import ProviderActivationStatus
from application.business_autonomy.provider_admin_service import ProviderAdminService
from application.business_autonomy.provider_catalog import provider_map
from application.business_flows import projection, sales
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
from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from security.connector_secret_scope import ConnectorSecretScope
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault

CASES = [
    ("whatsapp_cloud", "whatsapp", "phone_number_id", "account-a", "account-b"),
    ("instagram_messaging", "instagram", "ig_user_id", "1001", "1002"),
    ("messenger_messaging", "messenger", "page_id", "1001", "1002"),
    ("line_messaging", "line", "bot_user_id", "UaccountA", "UaccountB"),
    ("slack_messaging", "slack", "team_id", "TaccountA:Aapp", "TaccountB:Aapp"),
]
SECRET = "synthetic-shared-provider-secret"
USER = "777"
TEXT = "Хочу записаться"


def _body(provider_key, account, event="event-1", *, group=False):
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
    monkeypatch.setenv("BAI_WEBHOOK_RECIPIENT_BINDING_STRICT", "1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    provider = provider_map()[provider_key]
    vault, claims = InMemorySecretVault(), InMemoryIdempotencyStore()
    activation = FileProviderActivationStore(FileDistributedDocumentStore(tmp_path / "docs"))
    states, effects_calls = [], []

    with SqliteEventStore(str(tmp_path / "target.sqlite")) as store:
        for business, account in (("business-a", account_a), ("business-b", account_b)):
            orgs = OrganizationRegistry(event_store=store, idempotency_store=claims)
            orgs.create(tenant_id="t", business_id=business, organization_id=business,
                        idempotency_key="org-" + business, name=business)
            secret_field = "channel_secret" if provider_key == "line_messaging" else "webhook_secret" if provider_key == "slack_messaging" else "app_secret"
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
                assert action.action == "sales_pipeline@v1"
                payload = {"tenant_id": state.tenant_id, **action.payload}
                build_schema_registry().validate(action.action, payload)
                return SimpleNamespace(decision=SimpleNamespace(decision_id=state.correlation_id,
                    correlation_id=state.correlation_id), payload=payload)

        class Effects:
            def track_event(self, **kw):
                effects_calls.append(kw)
                EventLog(store, tenant="t").emit(**kw, source="tracking", timestamp_ms=1790000000000)
                return {"ok": True}

            def send_message(self, **kw):
                pytest.fail("unverified native delivery must not fall through to Telegram")

        class Executor:
            def execute(self, envelope):
                return handle_sales_pipeline(envelope.payload, Effects(), envelope, event_store=store)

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
            assert post("business-b", _body(provider_key, account_b)).status_code == 200
            if channel in {"slack", "line"}:
                assert post("business-a", _body(provider_key, account_a, "event-group", group=True)).status_code == 200
                assert not states[-1].session.get("verified_provider_account_id")

        for business, account in (("business-a", account_a), ("business-b", account_b)):
            rows = projection.flow_payloads(store, tenant_id="t", business_id=business, event_type="sales_pipeline@v1")
            fact, = rows
            assert fact["source"] == channel and fact["provider_account_id"] == account
            assert fact["customer_id"] == USER and "note" not in fact
            assert len(sales.replay(rows).leads) == 1
            assert leads.list_for_business(tenant_id="t", business_id=business)
        assert len(effects_calls) == 2
        assert states[0].session["verified_provider_account_id"] == account_a
        assert states[1].session["verified_provider_account_id"] == account_b
        assert states[0].product["business_id"] == "business-a"
        assert states[1].product["business_id"] == "business-b"
