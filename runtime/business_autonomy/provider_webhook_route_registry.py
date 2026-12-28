from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from application.business_autonomy.provider_admin_contract import ProviderDefinition
from runtime.business_autonomy.provider_payload_normalizers import ProviderPayloadNormalizers
from runtime.business_autonomy.provider_webhook_messaging_bridge import (
    messaging_ingress_to_metadata,
    resolve_provider_webhook_messaging_ingress,
)

CANON_PROVIDER_WEBHOOK_ROUTE_REGISTRY = True
META_BATCH_PROVIDERS = frozenset({"whatsapp_cloud", "instagram_messaging", "messenger_messaging"})


_PROVIDER_HEADERS: Mapping[str, Mapping[str, tuple[str, ...]]] = {
    'shopify': {'event_key_headers': ('X-Shopify-Webhook-Id', 'X-Request-Id'), 'topic_headers': ('X-Shopify-Topic',), 'source_headers': ('X-Shopify-Shop-Domain',)},
    'telegram_bot': {'event_key_headers': ('X-Telegram-Update-Id', 'X-Request-Id'), 'topic_headers': ('X-Telegram-Event',), 'source_headers': ()},
    'whatsapp_cloud': {'event_key_headers': ('X-Hub-Signature-256', 'X-Request-Id'), 'topic_headers': ('X-Hub-Topic',), 'source_headers': ()},
    'generic_website': {'event_key_headers': ('X-Event-Id', 'X-Request-Id'), 'topic_headers': ('X-Topic', 'X-Webhook-Topic'), 'source_headers': ('X-Origin-Site',)},
    'wordpress': {'event_key_headers': ('X-WordPress-Event-Id', 'X-Request-Id'), 'topic_headers': ('X-WordPress-Topic', 'X-Webhook-Topic'), 'source_headers': ('X-WordPress-Site',)},
}


def _obj(value):
    return value if isinstance(value, Mapping) else {}


def _private_program_coordinate(key, raw, ingress):
    """Only native, private, customer-originated text with an event ID may authorize program UX."""
    subject, chat = ingress.get('user_id'), ingress.get('chat_id')
    text = ingress.get('text')
    if key == 'slack_messaging':
        from contracts.messaging_channels import slack_event_account
        event = _obj(raw.get('event'))
        if (raw.get('type') == 'event_callback' and raw.get('event_id') and event.get('type') == 'message'
                and event.get('channel_type') == 'im' and not any(k in event for k in ('subtype', 'bot_id', 'bot_profile'))
                and subject and subject.startswith(('U', 'W')) and event.get('user') == subject and event.get('channel') == chat
                and isinstance(event.get('text'), str) and event['text'].strip() == text):
            return slack_event_account(raw.get('team_id'), raw.get('api_app_id'), chat), str(raw['event_id'])
        return "", ""
    if not subject or chat != subject:
        return "", ""
    if key == 'line_messaging':
        events = raw.get('events')
        event = events[0] if isinstance(events, list) and events and isinstance(events[0], Mapping) else {}
        source, message = _obj(event.get('source')), _obj(event.get('message'))
        if source.get('type') == 'user' and not (source.get('groupId') or source.get('roomId')) and source.get('userId') == subject and event.get('type') == 'message' and event.get('mode') != 'standby' and message.get('type') == 'text' and isinstance(message.get('text'), str) and message['text'].strip() == text and message.get('id') and event.get('webhookEventId'):
            return str(raw.get('destination') or ''), ""
    elif key == 'viber_messaging':
        message = _obj(raw.get('message'))
        if raw.get('event') == 'message' and str(_obj(raw.get('sender')).get('id') or '') == subject and message.get('type') == 'text' and isinstance(message.get('text'), str) and message['text'].strip() == text and raw.get('message_token'):
            return 'native-viber', ""
    elif key in {'instagram_messaging', 'messenger_messaging'}:
        if raw.get('object') != ('instagram' if key == 'instagram_messaging' else 'page'):
            return "", ""
        entries = raw.get('entry')
        if not (isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], Mapping)):
            return "", ""
        events = entries[0].get('messaging')
        if not (isinstance(events, list) and len(events) == 1 and isinstance(events[0], Mapping)):
            return "", ""
        event, account = events[0], str(entries[0].get('id') or '')
        message = _obj(event.get('message'))
        if (account and str(_obj(event.get('recipient')).get('id') or '') == account
                and str(_obj(event.get('sender')).get('id') or '') == subject != account
                and isinstance(message.get('text'), str) and message['text'].strip() == text and message.get('mid') and not message.get('is_echo')):
            return account, str(message['mid'])
    return "", ""


@dataclass(frozen=True)
class ProviderWebhookRouteRegistry:
    normalizers: ProviderPayloadNormalizers = field(default_factory=ProviderPayloadNormalizers)

    def describe(self, provider: ProviderDefinition) -> dict[str, Any]:
        path = f'/providers/webhook/{{tenant_id}}/{{business_id}}/{provider.provider_key}'
        headers = dict(_PROVIDER_HEADERS.get(provider.provider_key) or {'event_key_headers': ('X-Event-Id', 'X-Request-Id'), 'topic_headers': ('X-Topic', 'X-Webhook-Topic'), 'source_headers': ()})
        return {'provider_key': provider.provider_key, 'route_family': 'provider_webhook_ingress', 'path_template': path, 'method': 'POST', **headers}

    def extract(self, provider: ProviderDefinition, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        return self.extract_many(provider, headers, body)[0]

    def extract_many(self, provider: ProviderDefinition, headers: Mapping[str, str], body: bytes) -> tuple[dict[str, Any], ...]:
        raw_payload = self.normalizers.parse_webhook_json(body)
        if provider.provider_key in META_BATCH_PROVIDERS and raw_payload.get('entry'):
            routes = self._extract_meta_events(provider, headers, raw_payload)
            if routes:
                return routes
        if provider.provider_key == 'line_messaging' and isinstance(raw_payload.get('events'), list):
            event_payloads = [dict(raw_payload, events=[event]) for event in raw_payload['events'] if isinstance(event, Mapping)]
            if event_payloads:
                routes = []
                for payload in event_payloads:
                    route = self._extract(provider, headers, json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))
                    stable_event = dict(payload['events'][0])
                    stable_event.pop('deliveryContext', None)
                    route['payload_digest'] = hashlib.sha256(json.dumps(dict(payload, events=[stable_event]), sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()
                    routes.append(route)
                return tuple(routes)
        return (self._extract(provider, headers, body),)

    def _extract_meta_events(self, provider, headers, payload):
        routes = []
        whatsapp = provider.provider_key == 'whatsapp_cloud'
        for entry in payload['entry']:
            changes = entry.get('changes', ()) if whatsapp else ({'value': {'messaging': entry.get('messaging', ())}},)
            for change in changes:
                value = change.get('value') or {}
                account = str((value.get('metadata') or {}).get('phone_number_id') if whatsapp else entry.get('id'))
                for kind in (('messages', 'statuses') if whatsapp else ('messaging',)):
                    for event in value.get(kind, ()):
                        if not isinstance(event, Mapping):
                            raise ValueError('PROVIDER_INBOUND_RECIPIENT_MISSING')
                        # Rebatching, reordered contacts, and request headers must not change the event digest.
                        canonical = json.dumps([account, kind, event], sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
                        digest = hashlib.sha256(canonical).hexdigest()
                        if whatsapp:
                            isolated_value = {k: v for k, v in value.items() if k not in ('messages', 'statuses', 'contacts')}
                            isolated_value[kind] = [event]
                            isolated_entry = {**entry, 'changes': [{**change, 'value': isolated_value}]}
                        else:
                            isolated_entry = {**entry, 'messaging': [event]}
                        isolated = json.dumps({**payload, 'entry': [isolated_entry]}, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
                        route = self._extract(provider, headers, isolated)
                        message = event if whatsapp else (event.get('message') or event.get('postback') or {})
                        if not isinstance(message, Mapping):
                            raise ValueError('PROVIDER_INBOUND_RECIPIENT_MISSING')
                        native_id = str(message.get('id' if whatsapp else 'mid') or digest)
                        sender = str((event.get('sender') or {}).get('id') or '') if not whatsapp else ''
                        # A real outgoing Meta echo belongs to the configured account. A customer
                        # message marked as an echo is contradictory, not a deliverable message.
                        if not whatsapp and message.get('is_echo') and sender != account:
                            raise ValueError('PROVIDER_INBOUND_RECIPIENT_MISSING')
                        echo = not whatsapp and sender == account
                        if not whatsapp and message and not echo and event.get('recipient') and str(event['recipient'].get('id') or '') != account:
                            raise ValueError('PROVIDER_INBOUND_RECIPIENT_MISSING')
                        if kind == 'statuses' or echo or not message:
                            route['messaging_ingress'] = {}  # receipt/echo is never a customer message
                            native_id = digest
                        elif whatsapp or (event.get('recipient') and str(event['recipient'].get('id') or '') == account):
                            route['sales_account'] = account  # authenticated recipient, not a generic webhook ID
                        route.update(event_key=f'meta:{account}:{kind}:{native_id}', payload_digest=digest, topic=f'meta_{kind}')
                        if not whatsapp and route.get('program_private_account') and type(event.get('timestamp')) is int:
                            route['native_interaction_at_ms'] = event['timestamp']
                        routes.append(route)
        return tuple(routes)

    def envelope_metadata(self, provider: ProviderDefinition, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        route = self.describe(provider)
        normalized_headers = {str(k): str(v) for k, v in dict(headers or {}).items()}
        normalized_payload = self.normalizers.normalize_webhook_payload(provider=provider, headers=normalized_headers, body=body)
        event_hint = str(normalized_payload.get('event_key_hint') or '')
        event_key = (event_hint or self._first(normalized_headers, route['event_key_headers'])) if provider.provider_key in {'line_messaging', 'viber_messaging'} else (self._first(normalized_headers, route['event_key_headers']) or event_hint)
        digest = hashlib.sha256(bytes(body)).hexdigest()
        return {'event_key': event_key or f"{provider.provider_key}:{digest[:24]}", 'topic': self._first(normalized_headers, route['topic_headers']) or str(normalized_payload.get('topic') or ''),
                'source_ref': self._first(normalized_headers, route.get('source_headers', ())) or str(normalized_payload.get('source_ref') or ''), 'resource_id': str(normalized_payload.get('resource_id') or ''), 'payload_digest': digest}

    def _extract(self, provider: ProviderDefinition, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        coordinate = self.envelope_metadata(provider, headers, body)
        raw_payload = self.normalizers.parse_webhook_json(body)
        ingress = messaging_ingress_to_metadata(resolve_provider_webhook_messaging_ingress(provider=provider, normalized_payload=raw_payload))
        sales_account = ''
        if provider.provider_key == 'vk_messaging' and raw_payload.get('type') in {'message_new', 'message_event'}:
            obj = raw_payload.get('object')
            msg = obj.get('message') if isinstance(obj, Mapping) and raw_payload.get('type') == 'message_new' else obj
            if isinstance(msg, Mapping) and (actor := str(msg.get('from_id') or msg.get('user_id') or '')).isdecimal() and str(msg.get('peer_id')) == actor:
                sales_account = str(raw_payload.get('group_id') or '')
        elif provider.provider_key == 'max_messaging' and raw_payload.get('update_type') in {'message_created', 'message_callback'}:
            msg = raw_payload.get('message')
            recipient = msg.get('recipient') if isinstance(msg, Mapping) else None
            if isinstance(recipient, Mapping) and recipient.get('chat_type') == 'dialog':
                sales_account = str((msg.get('sender') or {}).get('user_id') or '') if raw_payload.get('update_type') == 'message_callback' else str(recipient.get('user_id') or '')
        elif provider.provider_key == 'line_messaging':
            event = next(iter(raw_payload.get('events') or []), {})
            if isinstance(event, Mapping) and isinstance(event.get('source'), Mapping) and event['source'].get('type') == 'user' and not (event['source'].get('groupId') or event['source'].get('roomId')) and event.get('mode') != 'standby':
                sales_account = str(raw_payload.get('destination') or '')
        elif provider.provider_key == 'slack_messaging':
            event = raw_payload.get('event')
            if isinstance(event, Mapping) and event.get('channel_type') == 'im' and event.get('type') == 'message' and not (event.get('bot_id') or event.get('subtype')):
                sales_account = f"{raw_payload.get('team_id')}:{raw_payload.get('api_app_id')}"
        # HTTP request IDs can change with each provider retry. For native
        # Telegram and Kakao requests use the verified event/turn identity.
        native_event_key = ''
        if provider.provider_key == 'telegram_bot':
            update = raw_payload.get('update_id')
            if isinstance(update, int) and not isinstance(update, bool) and update >= 0:
                native_event_key = str(update)
        elif provider.provider_key in {'vk_messaging', 'max_messaging'} or (provider.provider_key == 'kakaotalk_messaging' and isinstance(raw_payload.get('userRequest'), Mapping)):
            native_event_key = str((coordinate.get('resource_id') if provider.provider_key in {'vk_messaging', 'max_messaging'} else ingress.get('transport_message_id')) or '')
        program_account, program_event = _private_program_coordinate(provider.provider_key, raw_payload, ingress)
        return {
            **coordinate,
            'event_key': program_event or coordinate['event_key'],
            'program_private_account': program_account,
            'native_event_key': native_event_key,
            'messaging_ingress': ingress,
            'sales_account': sales_account,
            'external_user_ref': ingress.get('external_user_ref') or None,
        }

    @staticmethod
    def _first(headers: Mapping[str, str], names: tuple[str, ...]) -> str:
        lower = {k.lower(): v for k, v in headers.items()}
        for name in names:
            value = lower.get(str(name).lower(), '')
            if str(value).strip():
                return str(value).strip()
        return ''


__all__ = ['CANON_PROVIDER_WEBHOOK_ROUTE_REGISTRY', 'ProviderWebhookRouteRegistry']
