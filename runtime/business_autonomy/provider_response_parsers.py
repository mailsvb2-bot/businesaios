from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from math import ceil
from typing import Any

from application.business_autonomy.provider_admin_contract import ProviderDefinition
from application.business_autonomy.provider_catalog import MESSAGING_GUARDED_WRITE_PROVIDER_KEYS

CANON_PROVIDER_RESPONSE_PARSERS = True


def json_mapping(result: Any) -> dict[str, Any]:
    payload = getattr(result, "json", None)
    if isinstance(payload, Mapping):
        return dict(payload)
    text = str(getattr(result, "text", "") or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


@dataclass(frozen=True)
class ProviderResponseParsers:
    def parse(self, *, provider: ProviderDefinition, operation: str, response: Mapping[str, Any]) -> dict[str, Any]:
        provider_key, status_code, raw_body = str(provider.provider_key), self._coerce_int(response.get('http_status')), str(response.get('response_body') or '')
        body = self._parse_json(raw_body)
        headers = {str(key).lower(): str(value) for key, value in dict(response.get('response_headers') or {}).items()} if isinstance(response.get('response_headers'), Mapping) else {}
        error_code = self._error_code(provider_key=provider_key, body=body)
        rate_limited = status_code == 429 or (provider_key == 'vk_messaging' and error_code == '6') or (provider_key == 'slack_messaging' and error_code in {'rate_limited', 'ratelimited'})
        max_media_not_ready = provider_key == 'max_messaging' and str(error_code or '').casefold() in {'attachment.not.ready', 'media.prepared'}
        max_media_token_rejected = provider_key == 'max_messaging' and str(error_code or '').casefold() in {'attachment.invalid', 'attachment.not.found', 'attachment.not_found', 'invalid_attachment', 'invalid_token', 'media.not.found'}
        retry_after_seconds = self._retry_after_seconds(headers=headers, body=body)
        error_category = 'rate_limit' if rate_limited else ('media_preparation' if str(error_code or '').casefold() == 'media.prepared' else ('media_not_ready' if max_media_not_ready else ('media_token_rejected' if max_media_token_rejected else ('provider_unavailable' if status_code is not None and status_code >= 500 else None))))
        message_send = str(operation) in {'message_send', 'communications_write'}
        native_send = message_send and provider_key in MESSAGING_GUARDED_WRITE_PROVIDER_KEYS - {'email_connector'}
        resource_id = self._resource_id(provider_key=provider_key, body=body, headers=headers, native_only=native_send)
        ok = status_code is not None and 200 <= status_code < 300 and not error_code
        retryable = rate_limited or max_media_not_ready or max_media_token_rejected or (status_code is not None and status_code >= 500)
        delivery_state = ('accepted' if ok else 'rejected') if message_send and status_code is not None else None
        if native_send:
            transport_error = bool(response.get('error_kind'))
            ok = ok and bool(resource_id) and not transport_error
            rejected = not transport_error and status_code is not None and (
                400 <= status_code < 500 and status_code not in {408, 409} or 200 <= status_code < 300 and bool(error_code))
            delivery_state = 'accepted' if ok else 'rejected' if rejected else 'unknown'
            if delivery_state == 'unknown':
                retryable = bool(status_code and status_code >= 500 and (not transport_error or provider_key == 'vk_messaging'))
                error_category = error_category if retryable else 'ambiguous_delivery'
        normalized = {
            'provider_key': provider_key,
            'operation': str(operation),
            'http_status': status_code,
            'ok': ok,
            'resource_count': self._resource_count(provider_key=provider_key, body=body),
            'resource_id': resource_id,
            'next_cursor': self._next_cursor(provider_key=provider_key, body=body),
            'error_code': error_code,
            'error_message': self._error_message(provider_key=provider_key, body=body), 'error_category': error_category,
            'retryable': retryable, 'retry_after_seconds': retry_after_seconds, 'delivery_state': delivery_state,
            'body_keys': tuple(sorted(body.keys())) if isinstance(body, dict) else (),
            'normalized_preview': self._preview(body),
        }
        return normalized

    def describe(self, *, provider: ProviderDefinition) -> dict[str, Any]:
        families = {
            'telegram_bot': ('ok', 'result', 'description'),
            'whatsapp_cloud': ('messages', 'contacts', 'error'), 'instagram_messaging': ('recipient_id', 'message_id', 'error'), 'messenger_messaging': ('recipient_id', 'message_id', 'error'), 'vk_messaging': ('response', 'error'), 'max_messaging': ('messages', 'code', 'message'), 'slack_messaging': ('ok', 'channel', 'ts', 'message', 'error'), 'discord_messaging': ('id', 'channel_id', 'content', 'code', 'message'), 'line_messaging': ('userId', 'basicId', 'displayName', 'message'), 'viber_messaging': ('status', 'status_message', 'id', 'message_token'),
            'shopify': ('orders', 'products', 'admin_graphql_api_id', 'errors', 'page_info'),
            'woocommerce': ('id', 'code', 'message', 'data'),
            'hubspot': ('results', 'paging', 'status', 'message'),
            'meta_ads': ('data', 'paging', 'error'),
            'google_ads': ('results', 'nextPageToken', 'error'),
            'tiktok_ads': ('data', 'page_info', 'message', 'code'),
        }
        return {
            'provider_key': provider.provider_key,
            'supported': True,
            'known_fields': families.get(provider.provider_key, ('status', 'data', 'error')),
            'response_history_endpoint': '/control-plane/provider-runtime/sync-history',
        }

    def _parse_json(self, raw: str) -> Any:
        raw = raw.strip()
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except Exception:
            return {'_raw_text': raw[:2000]}

    def _resource_count(self, *, provider_key: str, body: Any) -> int | None:
        if isinstance(body, dict):
            for key in ('results', 'result', 'data', 'messages', 'orders', 'products'):
                value = body.get(key)
                if isinstance(value, list):
                    return len(value)
            if provider_key in {'shopify', 'woocommerce'} and 'id' in body:
                return 1
        if isinstance(body, list):
            return len(body)
        return None

    def _resource_id(self, *, provider_key: str, body: Any, headers: Mapping[str, str] | None = None, native_only: bool = False) -> str | None:
        def identifier(value):
            return str(value).strip() if isinstance(value, str | int) and not isinstance(value, bool) and str(value).strip() not in {'', '0'} else None
        if isinstance(body, dict):
            if not native_only:
                for key in ('id', 'admin_graphql_api_id', 'message_id', 'message_token', 'campaign_id'):
                    if value := identifier(body.get(key)):
                        return value
            if provider_key == 'telegram_bot' and isinstance(body.get('result'), dict):
                return identifier(body['result'].get('message_id') or (None if native_only else body['result'].get('id')))
            if provider_key == 'whatsapp_cloud' and isinstance(body.get('messages'), list) and body['messages']:
                first = body['messages'][0]
                return identifier(first.get('id')) if isinstance(first, Mapping) else None
            if provider_key == 'vk_messaging':
                return identifier(body.get('response'))
            if provider_key == 'max_messaging':
                source = body.get('message') if isinstance(body.get('message'), dict) else (body['messages'][0] if isinstance(body.get('messages'), list) and body['messages'] and isinstance(body['messages'][0], dict) else {})
                return identifier(source.get('message_id') or source.get('id') or (source['body'].get('mid') if isinstance(source.get('body'), dict) else None))
            if provider_key == 'slack_messaging':
                source = body.get('message') if isinstance(body.get('message'), dict) else {}
                return identifier(body.get('ts') or source.get('ts'))
            if native_only and provider_key != 'line_messaging':
                key = {'discord_messaging': 'id', 'instagram_messaging': 'message_id', 'messenger_messaging': 'message_id', 'viber_messaging': 'message_token'}.get(provider_key)
                return identifier(body.get(key)) if key and (provider_key != 'discord_messaging' or identifier(body.get('channel_id'))) else None
        return identifier(headers.get('x-line-accepted-request-id') or headers.get('x-line-request-id')) if provider_key == 'line_messaging' and isinstance(headers, Mapping) else None

    def _next_cursor(self, *, provider_key: str, body: Any) -> str | None:
        if isinstance(body, dict):
            if isinstance(body.get('paging'), dict):
                paging, value = body['paging'], body['paging'].get('next')
                if isinstance(value, dict):
                    value = value.get('after')
                return str(value or paging.get('after') or '') or None
            if isinstance(body.get('page_info'), dict):
                value = body['page_info'].get('cursor') or body['page_info'].get('next_cursor')
                if value not in {None, ''}:
                    return str(value)
            for key in ('nextPageToken', 'next_page_token', 'page_token'):
                value = body.get(key)
                if value not in {None, ''}:
                    return str(value)
        return None

    def _error_code(self, *, provider_key: str, body: Any) -> str | None:
        if isinstance(body, dict):
            if provider_key == 'viber_messaging' and body.get('status') not in {None, 0, '0'}:
                return str(body.get('status'))
            if provider_key == 'telegram_bot' and body.get('ok') is False:
                return str(body.get('error_code') or 'telegram_api_error')
            if provider_key == 'slack_messaging' and body.get('ok') is False:
                return str(body.get('error') or 'slack_api_error')
            if isinstance(body.get('error'), dict):
                err = body['error']
                return str(err.get('code') or err.get('error_code') or err.get('type') or err.get('status') or '') or None
            for key in ('code', 'status', 'error_code'):
                value = body.get(key)
                if isinstance(value, int | str) and str(value).strip() and (provider_key not in {'telegram_bot', 'viber_messaging'} or key != 'status'):
                    return str(value)
        return None

    def _error_message(self, *, provider_key: str, body: Any) -> str | None:
        if isinstance(body, dict):
            if isinstance(body.get('error'), dict):
                err = body['error']
                return str(err.get('message') or err.get('error_msg') or err.get('error_user_msg') or '') or None
            for key in ('message', 'description', 'error_description'):
                value = body.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _retry_after_seconds(self, *, headers: Mapping[str, str], body: Any) -> int | None:
        value = body.get('retry_after') if isinstance(body, dict) else None
        if value in {None, ''}:
            value = headers.get('retry-after')
        try:
            return max(0, int(ceil(float(value)))) if value not in {None, ''} else None
        except (TypeError, ValueError):
            return None

    def _preview(self, body: Any) -> Any:
        if isinstance(body, dict):
            preview = {}
            for key, value in list(body.items())[:8]:
                if isinstance(value, str | int | float | bool) or value is None:
                    preview[key] = value
                elif isinstance(value, list):
                    preview[key] = f'list[{len(value)}]'
                elif isinstance(value, dict):
                    preview[key] = f'dict[{len(value)}]'
                else:
                    preview[key] = type(value).__name__
            return preview
        if isinstance(body, list):
            return f'list[{len(body)}]'
        return body

    def _coerce_int(self, value: Any) -> int | None:
        try:
            return None if value in {None, ''} else int(value)
        except Exception:
            return None


__all__ = ['CANON_PROVIDER_RESPONSE_PARSERS', 'ProviderResponseParsers']
