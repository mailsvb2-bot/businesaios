"""Verified VK/Telegram webhook → canonical CRM → Conversation → Message → Lead.

Uses the actual provider replay guard and EventStore; no fabricated customer
facts or second lead ledger. Sandbox transports are only used for signatures.
"""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from application.business_autonomy.provider_catalog import provider_map
from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
from application.lead.registry import LeadRegistry
from contracts.customer import CustomerNotFound
from contracts.lead import LeadNotFound
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.provider_inbound_webhook_service import ProviderInboundWebhookService
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault


class DecisionProcessor:
    def __init__(self):
        self.handoffs = []

    def process(self, *, handoff):
        self.handoffs.append(handoff)
        metadata = dict(handoff["inbound_message"]["metadata"])
        assert metadata["customer_id"]
        assert metadata["conversation_id"]
        assert metadata["lead_id"]
        return {"accepted": True, "decision_envelope": {"decision_id": "decision-" + str(len(self.handoffs))}}


def _wired(monkeypatch, *, verified=True, vault=None):
    if vault is None:
        monkeypatch.setattr(ProviderWebhookRuntime, "verify", lambda self, **kwargs: verified)
    events, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    customers = CustomerRegistry(
        event_store=events, idempotency_store=claims, pii_vault=InMemorySecretVault(),
    )
    conversations = ConversationRegistry(
        event_store=events, idempotency_store=claims, customer_registry=customers,
    )
    messages = MessageRegistry(event_store=events, idempotency_store=claims)
    leads = LeadRegistry(event_store=events, idempotency_store=claims)
    processor = DecisionProcessor()
    service = ProviderInboundWebhookService(
        webhook_runtime=ProviderWebhookRuntime(vault),
        replay_guard=ProviderWebhookReplayGuard(claims),
        customer_registry=customers, conversation_registry=conversations,
        message_registry=messages, lead_registry=leads,
        inbound_processor=processor,
    )
    return service, processor, customers, conversations, messages, leads, events, claims


def telegram_body(update_id, msg_id, *, from_id=42):
    return json.dumps({"update_id": update_id, "message": {"message_id": msg_id, "text": "I want a product", "chat": {"id": from_id}, "from": {"id": from_id}}}, separators=(",", ":")).encode()


def test_two_messages_same_customer_keep_one_canonical_lead_and_no_duplicate_on_retry(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch)
    provider = provider_map()["telegram_bot"]
    one = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=telegram_body(100, 10), event_key="event-100", topic="telegram_update")
    again = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=telegram_body(100, 10), event_key="event-100", topic="telegram_update")
    two = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=telegram_body(101, 11), event_key="event-101", topic="telegram_update")

    first = one.metadata["commercial_lead"]
    second = two.metadata["commercial_lead"]
    assert one.accepted is True and two.accepted is True
    assert again.status == "replayed"
    assert first["lead_id"] == second["lead_id"]
    assert first["customer_id"] == second["customer_id"]
    assert first["conversation_id"] == second["conversation_id"]
    assert first["message_id"] != second["message_id"]
    assert len(processor.handoffs) == 2
    assert len(leads.list_for_business(tenant_id="tenant-a", business_id="business-a")) == 1
    lead = leads.get(tenant_id="tenant-a", business_id="business-a", lead_id=first["lead_id"])
    assert lead.source == "telegram"
    assert lead.status == "new"
    assert lead.customer_id == first["customer_id"]
    assert lead.conversation_id == first["conversation_id"]
    assert lead.channel == "telegram"
    assert lead.origin_message_id == first["message_id"] != second["message_id"]
    assert customers.find_by_identity(tenant_id="tenant-a", business_id="business-a",
                                      channel="telegram", external_subject="42").customer.customer_id == lead.customer_id
    assert conversations.get(tenant_id="tenant-a", business_id="business-a",
                             conversation_id=lead.conversation_id).activity_count == 2
    assert len(messages.list_for_business(tenant_id="tenant-a", business_id="business-a")) == 2
    # No CRM/PII clone: only fact payloads with stable canonical references.
    lead_facts = [event for event in events if (event.get("payload") or {}).get("fact_type") == "lead.created"]
    assert len(lead_facts) == 1
    assert lead_facts[0]["payload"]["payload"]["origin_message_id"] == first["message_id"]
    assert "I want a product" not in str(lead_facts)


def test_unverified_webhook_never_mutates_any_canonical_owner(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch, verified=False)
    result = service.ingest(provider=provider_map()["telegram_bot"], tenant_id="tenant-a",
        business_id="business-a", headers={}, body=telegram_body(100, 10),
        event_key="event-invalid", topic="telegram_update")
    assert result.status == "invalid_signature"
    assert not events
    assert not processor.handoffs
    assert not leads.list_for_business(tenant_id="tenant-a", business_id="business-a")


def test_same_external_contact_in_another_business_does_not_share_lead(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch)
    provider = provider_map()["telegram_bot"]
    p = telegram_body(100, 10)
    one = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=p, event_key="a-event", topic="telegram_update")
    two = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-b",
        headers={}, body=p, event_key="b-event", topic="telegram_update")
    first = one.metadata["commercial_lead"]
    second = two.metadata["commercial_lead"]
    assert first["lead_id"] != second["lead_id"]
    assert first["customer_id"] != second["customer_id"]
    assert first["conversation_id"] != second["conversation_id"]
    with pytest.raises(LeadNotFound):
        leads.get(tenant_id="tenant-a", business_id="business-b", lead_id=first["lead_id"])
    with pytest.raises(CustomerNotFound):
        customers.get_customer(tenant_id="tenant-a", business_id="business-b",
                               customer_id=first["customer_id"])


def test_archived_lead_never_silently_reopened_and_requires_explicit_recovery(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch)
    provider = provider_map()["telegram_bot"]
    one = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=telegram_body(100, 10), event_key="first", topic="telegram_update")
    lead_id = one.metadata["commercial_lead"]["lead_id"]
    leads.archive(tenant_id="tenant-a", business_id="business-a", lead_id=lead_id,
                  idempotency_key="operator-archived")
    with pytest.raises(ValueError, match="commercial_lead_archived_no_automatic_reopening"):
        service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
            headers={}, body=telegram_body(101, 11), event_key="second", topic="telegram_update")
    assert len(leads.list_for_business(tenant_id="tenant-a", business_id="business-a")) == 1
    assert len(processor.handoffs) == 1


def test_canonical_lead_rejects_foreign_conversation_or_message(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch)
    provider = provider_map()["telegram_bot"]
    one = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=telegram_body(100, 10, from_id=42), event_key="first", topic="telegram_update")
    two = service.ingest(provider=provider, tenant_id="tenant-a", business_id="business-a",
        headers={}, body=telegram_body(101, 11, from_id=88), event_key="second", topic="telegram_update")
    first = one.metadata["commercial_lead"]
    second = two.metadata["commercial_lead"]
    bridge = CommercialIngressCoordinator(
        customers=customers, conversations=conversations, messages=messages, leads=leads,
    )
    with pytest.raises(ValueError, match="commercial_ingress_canonical_binding_mismatch"):
        bridge.ensure_verified_ingress(
            tenant_id="tenant-a", business_id="business-a",
            customer_id=first["customer_id"], conversation_id=second["conversation_id"],
            message_id=first["message_id"], channel="telegram",
        )
    with pytest.raises(ValueError, match="commercial_ingress_canonical_binding_mismatch"):
        bridge.ensure_verified_ingress(
            tenant_id="tenant-a", business_id="business-a",
            customer_id=first["customer_id"], conversation_id=first["conversation_id"],
            message_id=second["message_id"], channel="telegram",
        )
    assert len(leads.list_for_business(tenant_id="tenant-a", business_id="business-a")) == 2


def test_lead_binding_survives_status_change_and_is_immutable(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch)
    one = service.ingest(provider=provider_map()["telegram_bot"],
        tenant_id="tenant-a", business_id="business-a", headers={},
        body=telegram_body(100, 10), event_key="first", topic="telegram_update")
    original = one.metadata["commercial_lead"]
    qualified = leads.update(tenant_id="tenant-a", business_id="business-a",
                             lead_id=original["lead_id"], idempotency_key="qualified", status="qualified")
    assert qualified.status == "qualified"
    assert qualified.customer_id == original["customer_id"]
    assert qualified.conversation_id == original["conversation_id"]
    two = service.ingest(provider=provider_map()["telegram_bot"],
        tenant_id="tenant-a", business_id="business-a", headers={},
        body=telegram_body(101, 11), event_key="second", topic="telegram_update")
    assert two.metadata["commercial_lead"]["lead_id"] == original["lead_id"]
    assert two.metadata["commercial_lead"]["sales_stage"] == "qualified"
    with pytest.raises(ValueError, match="already exists with different identity"):
        leads.create(
            tenant_id="tenant-a", business_id="business-a", lead_id=original["lead_id"],
            idempotency_key="rewrite", source="telegram", status="qualified",
            customer_id="alien", conversation_id=original["conversation_id"],
            channel="telegram",
        )


def test_same_transport_contact_reused_in_distinct_chats_has_separate_claims(monkeypatch):
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch)
    tenant, business = "tenant-a", "business-a"
    record = customers.ensure_customer_identity(
        tenant_id=tenant, business_id=business, channel="telegram", external_subject="42",
    )
    customer_id = record.customer.customer_id
    first = conversations.ensure_ingress(
        tenant_id=tenant, business_id=business, customer_id=customer_id,
        channel="telegram", route_ref="chat:private", contact_id="message:1",
    )
    second = conversations.ensure_ingress(
        tenant_id=tenant, business_id=business, customer_id=customer_id,
        channel="telegram", route_ref="chat:group", contact_id="message:1",
    )
    assert first.conversation_id != second.conversation_id
    assert conversations.get(
        tenant_id=tenant, business_id=business, conversation_id=first.conversation_id,
    ).activity_count == 1
    assert conversations.get(
        tenant_id=tenant, business_id=business, conversation_id=second.conversation_id,
    ).activity_count == 1
    # Retry is idempotent in the same conversation and never changes
    # another conversation's activity.
    replay = conversations.ensure_ingress(
        tenant_id=tenant, business_id=business, customer_id=customer_id,
        channel="telegram", route_ref="chat:private", contact_id="message:1",
    )
    assert replay.activity_count == 1


def _meta_fixture(provider_key):
    provider, vault = provider_map()[provider_key], InMemorySecretVault()
    field = {'whatsapp_cloud': 'phone_number_id', 'instagram_messaging': 'ig_user_id', 'messenger_messaging': 'page_id'}[provider_key]
    for key, value in (('app_secret', 'fixture-secret'), (field, '10001')):
        vault.seed_plaintext(ref=SecretRef(tenant_id='tenant-a', connector_id=provider.connector_id, scope='business-a', secret_name=f'{provider.connector_id}.{key}'), plaintext=value)
    whatsapp = provider_key == 'whatsapp_cloud'
    def message(i, customer):
        if whatsapp:
            return {'id': f'wamid-{i}', 'from': customer, 'type': 'text', 'text': {'body': f'message-{i}'}}
        return {'sender': {'id': customer}, 'recipient': {'id': '10001'}, 'timestamp': i, 'message': {'mid': f'mid-{i}', 'text': f'message-{i}'}}
    def envelope(events, *, account='10001', request_time=1, observation=False):
        if whatsapp:
            value = {'metadata': {'phone_number_id': account}, 'messages': events, 'contacts': [{'wa_id': '15550001111', 'profile': {'name': f'rename-{request_time}'}}]}
            if observation:
                value['statuses'] = [{'id': 'outbound-id', 'recipient_id': '15550001111', 'status': 'delivered', 'timestamp': '123'}]
            return {'object': 'whatsapp_business_account', 'entry': [{'id': 'waba-id', 'changes': [{'field': 'messages', 'value': value}]}]}
        if observation:
            events = [*events, {'sender': {'id': '10001'}, 'recipient': {'id': '15550001111'}, 'timestamp': 8, 'message': {'mid': 'echo', 'text': 'own message', 'is_echo': True}}, {'sender': {'id': '15550001111'}, 'recipient': {'id': '10001'}, 'timestamp': 9, 'read': {'watermark': 1}}]
        return {'object': 'page' if provider_key == 'messenger_messaging' else 'instagram', 'entry': [{'id': account, 'time': request_time, 'messaging': events}]}
    return provider, vault, message, envelope


def _signed_meta(service, provider, payload, request_id='request-1', *, broken=False):
    body = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode()
    sig = hmac.new(b'fixture-secret', body, hashlib.sha256).hexdigest()
    return service.ingest(provider=provider, tenant_id='tenant-a', business_id='business-a', headers={'X-Hub-Signature-256': 'sha256=' + ('0' * 64 if broken else sig), 'X-Request-Id': request_id}, body=body, event_key=request_id)


@pytest.mark.parametrize('provider_key', ['whatsapp_cloud', 'instagram_messaging', 'messenger_messaging'])
def test_signed_meta_batch_preserves_every_customer_message_and_native_dedup(monkeypatch, tmp_path, provider_key):
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    provider, vault, make_message, envelope = _meta_fixture(provider_key)
    service, processor, customers, conversations, messages, leads, events, claims = _wired(monkeypatch, vault=vault)
    events_ = [make_message(1, '15550001111'), make_message(2, '15550002222'), make_message(3, '15550001111')]
    first = _signed_meta(service, provider, envelope(events_[:2], observation=True))
    assert len(processor.handoffs) == 2
    assert first.metadata['batch_transport_ack_safe'] is True
    second = _signed_meta(service, provider, envelope([events_[2], events_[1], events_[0]], request_time=2), 'new-envelope')
    assert second.metadata['batch_transport_ack_safe'] is True
    assert len(processor.handoffs) == 3
    assert [h['inbound_message']['text'] for h in processor.handoffs] == ['message-1', 'message-2', 'message-3']
    meta = [h['inbound_message']['metadata'] for h in processor.handoffs]
    assert meta[0]['customer_id'] != meta[1]['customer_id'] and meta[0]['customer_id'] == meta[2]['customer_id']
    assert meta[0]['lead_id'] == meta[2]['lead_id'] != meta[1]['lead_id']
    assert len(leads.list_for_business(tenant_id='tenant-a', business_id='business-a')) == 2
    again = _signed_meta(service, provider, envelope([events_[0]], request_time=3), 'single-rebatch')
    assert again.status == 'replayed' and len(processor.handoffs) == 3
    malformed = envelope([events_[0]])
    malformed['entry'].append(envelope([make_message(9, '15550003333')], account='other')['entry'][0])
    assert _signed_meta(service, provider, malformed, 'bad-account').status == 'invalid_signature'
    assert _signed_meta(service, provider, envelope([make_message(4, '15550003333')]), 'bad-signature', broken=True).status == 'invalid_signature'
    assert len(processor.handoffs) == 3
    altered = make_message(1, '15550001111')
    if provider_key == 'whatsapp_cloud':
        altered['text']['body'] = 'tampered existing message'
    else:
        altered['message']['text'] = 'tampered existing message'
    denied = _signed_meta(service, provider, envelope([altered]), 'same-id-altered')
    assert denied.status == 'replayed' and not service.transport_ack_safe(denied)
    assert len(processor.handoffs) == 3
    if provider_key != 'whatsapp_cloud':
        mismatch = make_message(5, '15550001111')
        mismatch['recipient']['id'] = 'other'
        denied = _signed_meta(service, provider, envelope([mismatch]), 'wrong-event-recipient')
        assert denied.status == 'recipient_missing' and not service.transport_ack_safe(denied)
        contradictory = make_message(10, '15550001111')
        contradictory['message']['is_echo'] = True
        mixed = _signed_meta(service, provider, envelope([make_message(11, '15550003333'), contradictory]), 'contradictory-echo')
        assert mixed.status == 'recipient_missing' and not service.transport_ack_safe(mixed)
        assert len(processor.handoffs) == 3
    multi_entry = envelope([make_message(6, '15550001111')])
    multi_entry['entry'].append(envelope([make_message(7, '15550002222')])['entry'][0])
    more = _signed_meta(service, provider, multi_entry, 'two-entries')
    assert more.metadata['batch_transport_ack_safe'] and len(processor.handoffs) == 5


@pytest.mark.parametrize('provider_key', ['whatsapp_cloud', 'instagram_messaging', 'messenger_messaging'])
def test_meta_partial_batch_does_not_ack_or_duplicate_already_processed_event(monkeypatch, tmp_path, provider_key):
    from datetime import UTC, datetime, timedelta

    import reliability.idempotency_store as idem
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    clock = [datetime(2026, 12, 23, tzinfo=UTC)]
    monkeypatch.setattr(idem, 'utc_now', lambda: clock[0])
    provider, vault, make_message, envelope = _meta_fixture(provider_key)
    service, processor, *_ = _wired(monkeypatch, vault=vault)
    original = processor.process
    def partial(*, handoff):
        if handoff['inbound_message']['text'] == 'message-2':
            return {}
        return original(handoff=handoff)
    monkeypatch.setattr(processor, 'process', partial)
    payload = envelope([make_message(1, '15550001111'), make_message(2, '15550002222')])
    first = _signed_meta(service, provider, payload)
    assert not first.metadata.get('batch_transport_ack_safe', service.transport_ack_safe(first))
    assert len(processor.handoffs) == 1
    monkeypatch.setattr(processor, 'process', original)
    assert not _signed_meta(service, provider, payload, 'retry-immediate').metadata['batch_transport_ack_safe']
    clock[0] += timedelta(seconds=301)
    assert _signed_meta(service, provider, payload, 'retry-after-lease').metadata['batch_transport_ack_safe']
    assert [h['inbound_message']['text'] for h in processor.handoffs] == ['message-1', 'message-2']


def test_exact_legacy_meta_envelope_replay_is_not_resent(monkeypatch, tmp_path):
    from runtime.business_autonomy.provider_webhook_route_registry import ProviderWebhookRouteRegistry
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    provider, vault, make_message, envelope = _meta_fixture('whatsapp_cloud')
    service, processor, *_ = _wired(monkeypatch, vault=vault)
    payload = envelope([make_message(1, '15550001111'), make_message(2, '15550002222')])
    body = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode()
    legacy = ProviderWebhookRouteRegistry().envelope_metadata(provider, {'X-Request-Id': 'request-1'}, body)
    args = dict(provider=provider, tenant_id='tenant-a', business_id='business-a', event_key='request-1', payload_digest=legacy['payload_digest'], topic=legacy['topic'])
    reserved = service.replay_guard.reserve_event(**args)
    service.replay_guard.mark_completed(**args, owner_id=reserved.owner_id)
    replay = _signed_meta(service, provider, payload)
    assert replay.status == 'replayed' and not processor.handoffs and service.transport_ack_safe(replay)

@pytest.mark.parametrize('channel', ['telegram', 'kakaotalk'])
def test_distinct_customer_turns_with_reused_provider_local_identifier(monkeypatch, tmp_path, channel):
    """Two users may both have Telegram message #1 or hit the very same Kakao block."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    provider = provider_map()[{'telegram': 'telegram_bot', 'kakaotalk': 'kakaotalk_messaging'}[channel]]
    vault = InMemorySecretVault()
    secrets = ({'webhook_secret': 'fixture-secret', 'bot_token': '10001:fixture-token'}
               if channel == 'telegram' else {'webhook_secret': 'fixture-secret', 'bot_id': '10001'})
    for key, value in secrets.items():
        vault.seed_plaintext(ref=SecretRef(tenant_id='tenant-a', connector_id=provider.connector_id,
            scope='business-a', secret_name=f'{provider.connector_id}.{key}'), plaintext=value)
    service, processor, customers, conversations, messages, leads, *_ = _wired(monkeypatch, vault=vault)
    def submit(event, sender, text, number, *, proxy_id=None, legacy=None):
        if channel == 'telegram':
            payload = {'update_id': 100 + event, 'message': {'message_id': number, 'text': text,
                       'from': {'id': sender}, 'chat': {'id': sender, 'type': 'private'}}}
            headers = {'X-Telegram-Bot-Api-Secret-Token': 'fixture-secret'}
        else:
            payload = {'bot': {'id': '10001'}, 'userRequest': {'user': {'id': str(sender),
                       'properties': {'botUserKey': str(sender)}},
                       'utterance': text, 'block': {'id': 'shared-scenario-block'},
                       'timestamp': f'2026-12-23T12:00:0{event}Z'}}
            headers = {'X-BusinessAIOS-Webhook-Secret': 'fixture-secret'}
        body = json.dumps(payload).encode()
        key = proxy_id or f'event-{event}'
        if legacy:
            # Simulate the durable pre-upgrade receipt, without creating or
            # mutating any production customer data or executing an effect.
            args = dict(provider=provider, tenant_id='tenant-a', business_id='business-a',
                        event_key=key, payload_digest=hashlib.sha256(body).hexdigest(),
                        topic='telegram_update' if channel == 'telegram' else '')
            claim = service.replay_guard.reserve_event(**args)
            if legacy == 'completed':
                service.replay_guard.mark_completed(**args, owner_id=claim.owner_id)
        return service.ingest(provider=provider, tenant_id='tenant-a', business_id='business-a',
            headers=headers, body=body, event_key=key)
    first = submit(1, 42, 'I want a product', 1)
    second = submit(2, 43, 'I want a different product', 1)
    third = submit(3, 42, 'Please tell me more', 2)
    replay = submit(3, 42, 'Please tell me more', 2)
    proxy_replay = submit(3, 42, 'Please tell me more', 2, proxy_id='new-proxy-id')
    assert proxy_replay.status == 'replayed' and service.transport_ack_safe(proxy_replay)
    assert all(service.transport_ack_safe(row) for row in (first, second, third, replay))
    assert replay.status == 'replayed'
    if channel == 'telegram':
        changed = submit(3, 42, 'Changed content for already processed update', 2, proxy_id='tamper')
        assert changed.status == 'replayed' and not service.transport_ack_safe(changed)
    prior = submit(4, 42, 'Previously processed', 3, legacy='completed')
    assert prior.status == 'replayed' and service.transport_ack_safe(prior)
    pending = submit(5, 42, 'Prior pending receipt', 4, legacy='pending')
    assert pending.status == 'replayed' and not service.transport_ack_safe(pending)
    assert len(processor.handoffs) == 3
    assert len(messages.list_for_business(tenant_id='tenant-a', business_id='business-a')) == 3
    receipts = [row.metadata['commercial_lead'] for row in (first, second, third)]
    assert receipts[0]['customer_id'] != receipts[1]['customer_id']
    assert receipts[0]['customer_id'] == receipts[2]['customer_id']
    assert receipts[0]['lead_id'] == receipts[2]['lead_id'] != receipts[1]['lead_id']
    assert len({row['message_id'] for row in receipts}) == 3
    assert len(leads.list_for_business(tenant_id='tenant-a', business_id='business-a')) == 2


def test_concurrent_verified_inquiries_keep_the_committed_original_message(monkeypatch):
    from contracts.messaging_event_identity import MessageDirection, MessageIdentity

    _, _, customers, conversations, messages, leads, events, _ = _wired(monkeypatch)
    scope = dict(tenant_id="t", business_id="b", channel="telegram")
    customer = customers.ensure_customer_identity(**scope, external_subject="synthetic").customer
    conv = conversations.ensure_ingress(**scope, customer_id=customer.customer_id, route_ref="chat", contact_id="initial")
    pair = [messages.record(identity=MessageIdentity(**scope, message_id=str(i), direction=MessageDirection.INBOUND),
        customer_id=customer.customer_id, conversation_id=conv.conversation_id) for i in range(2)]
    bridge = CommercialIngressCoordinator(customers=customers, conversations=conversations, messages=messages, leads=leads)
    def accept(message):
        return bridge.ensure_verified_ingress(**scope, customer_id=customer.customer_id,
            conversation_id=conv.conversation_id, message_id=message.message_id)
    create = leads.create
    def raced(**kw):
        monkeypatch.setattr(leads, "create", create)
        winner = accept(pair[1])
        assert winner.lead_id == kw["lead_id"]
        # The formerly absent lead now exists with the other verified origin.
        return create(**kw)
    monkeypatch.setattr(leads, "create", raced)
    receipt = accept(pair[0])
    stored = leads.get(tenant_id="t", business_id="b", lead_id=receipt.lead_id)
    assert stored.origin_message_id == pair[1].message_id
    assert accept(pair[0]).lead_id == accept(pair[1]).lead_id == receipt.lead_id
    assert len([e for e in events if e["payload"].get("fact_type") == "lead.created"]) == 1
