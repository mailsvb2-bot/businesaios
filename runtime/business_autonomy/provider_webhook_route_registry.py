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
        if provider.provider_key in {'instagram_messaging', 'messenger_messaging'} and isinstance(raw_payload.get('entry'), list):
            payloads = [dict(raw_payload, entry=[dict(entry, messaging=[event])])
                        for entry in raw_payload['entry'] if isinstance(entry, Mapping) and isinstance(entry.get('messaging'), list)
                        for event in entry['messaging'] if isinstance(event, Mapping)]
            if payloads:
                routes = tuple(self._extract(provider, headers, json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()) for payload in payloads)
                for route in routes:
                    if len(routes) > 1 and not route['program_private_account']:
                        route['event_key'] = f"{provider.provider_key}:{route['payload_digest'][:24]}"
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

    def _extract(self, provider: ProviderDefinition, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        route = self.describe(provider)
        normalized_headers = {str(k): str(v) for k, v in dict(headers or {}).items()}
        normalized_payload = self.normalizers.normalize_webhook_payload(provider=provider, headers=normalized_headers, body=body)
        raw_payload = self.normalizers.parse_webhook_json(body)
        event_hint = str(normalized_payload.get('event_key_hint') or '')
        event_key = (event_hint or self._first(normalized_headers, route['event_key_headers'])) if provider.provider_key in {'line_messaging', 'viber_messaging'} else (self._first(normalized_headers, route['event_key_headers']) or event_hint)
        event_key = event_key or f"{provider.provider_key}:{hashlib.sha256(bytes(body)).hexdigest()[:24]}"
        ingress = messaging_ingress_to_metadata(resolve_provider_webhook_messaging_ingress(provider=provider, normalized_payload=raw_payload))
        sales_account = ''
        if provider.provider_key == 'vk_messaging' and raw_payload.get('type') == 'message_new':
            obj = raw_payload.get('object')
            msg = obj.get('message') if isinstance(obj, Mapping) else None
            if isinstance(msg, Mapping) and msg.get('from_id') and msg.get('peer_id') == msg.get('from_id'):
                sales_account = str(raw_payload.get('group_id') or '')
        elif provider.provider_key == 'max_messaging' and raw_payload.get('update_type') == 'message_created':
            msg = raw_payload.get('message')
            recipient = msg.get('recipient') if isinstance(msg, Mapping) else None
            if isinstance(recipient, Mapping) and recipient.get('chat_type') == 'dialog':
                sales_account = str(recipient.get('user_id') or '')
        program_account, program_event = _private_program_coordinate(provider.provider_key, raw_payload, ingress)
        return {
            'event_key': program_event or event_key,
            'program_private_account': program_account,
            'topic': self._first(normalized_headers, route['topic_headers']) or str(normalized_payload.get('topic') or ''),
            'source_ref': self._first(normalized_headers, route.get('source_headers', ())) or str(normalized_payload.get('source_ref') or ''),
            'resource_id': str(normalized_payload.get('resource_id') or ''),
            'payload_digest': hashlib.sha256(bytes(body)).hexdigest(),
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
