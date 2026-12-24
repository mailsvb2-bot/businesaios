from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from application.business_autonomy.provider_admin_contract import ProviderDefinition
from runtime.business_autonomy.provider_max_media_http import execute_max_media_message
from runtime.business_autonomy.provider_media import ProviderMediaPreparationCoordinator, public_provider_media_payload
from runtime.business_autonomy.provider_payload_normalizers import ProviderPayloadNormalizers
from runtime.business_autonomy.provider_response_parsers import ProviderResponseParsers
from runtime.business_autonomy.provider_transport_bindings import (
    META_GRAPH_API_VERSION,
    ProviderTransportBindings,
    max_tls_ca_file,
)
from runtime.business_autonomy.provider_vk_media_http import prepare_vk_attachment
from runtime.handler_loader import import_internal_attr
from security.secret_contract import SecretRef
from security.secret_vault import SecretVault

CANON_PROVIDER_HTTP_LIVE_CLIENTS = True


def _public_request_view(prepared: Mapping[str, Any]) -> dict[str, Any]:
    public = {**dict(prepared), 'headers': {k: ('***' if str(k).lower() in {'authorization', 'x-shopify-access-token', 'access-token', 'developer-token', 'x-viber-auth-token'} else v) for k, v in dict(prepared.get('headers') or {}).items()}}
    for body_key in ('form_body', 'json_body'):
        body = prepared.get(body_key)
        if isinstance(body, Mapping):
            safe = public_provider_media_payload(dict(body))
            if body_key == 'form_body' and 'access_token' in safe:
                safe['access_token'] = '***'
            public[body_key] = safe
    return public


def _sync_request(*args: Any, **kwargs: Any) -> Any:
    return import_internal_attr('runtime._internal.http_transport', 'sync_request')(*args, **kwargs)


@dataclass(frozen=True)
class VendorHttpLiveTransport:
    secret_vault: SecretVault
    provider_key: str
    bind_live_network: bool = False
    timeout_seconds: float = 10.0
    normalizers: ProviderPayloadNormalizers = field(default_factory=ProviderPayloadNormalizers)
    response_parsers: ProviderResponseParsers = field(default_factory=ProviderResponseParsers)
    media_preparation: ProviderMediaPreparationCoordinator | None = None
    def execute(self, *, provider: ProviderDefinition, tenant_id: str, business_id: str, operation: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        binding = ProviderTransportBindings().describe(provider)
        queue_job_id = str(payload.get('_provider_queue_job_id') or '').strip()
        normalized_payload = self.normalizers.normalize_outbound(provider=provider, operation=operation, payload={k: v for k, v in payload.items() if not str(k).startswith('_')})
        account = str(payload.get("provider_account_id") or "").strip()
        secrets = None
        from application.business_autonomy.provider_messaging_binding import (
            PRIVATE_PROGRAM_ACCOUNT_FIELDS,
            private_program_account,
        )
        from contracts.messaging_channels import slack_event_account
        channel = str(provider.messaging_channel or "")
        if account and operation == "message_send" and channel in PRIVATE_PROGRAM_ACCOUNT_FIELDS:
            secrets = self._load_secrets(provider=provider, tenant_id=tenant_id, business_id=business_id)
            if private_program_account(channel, str(secrets.get(PRIVATE_PROGRAM_ACCOUNT_FIELDS[channel]) or "")) != account:
                return {"_prepared_only": True, "network_capable": False, "reason": "provider_account_mismatch"}
        if account and operation == "message_send" and channel == "slack":
            secrets = self._load_secrets(provider=provider, tenant_id=tenant_id, business_id=business_id)
            if account != slack_event_account(secrets.get("team_id"), secrets.get("api_app_id"), normalized_payload.get("channel")):
                return {"_prepared_only": True, "network_capable": False, "reason": "provider_account_mismatch"}
        if account and operation == "message_send" and provider.provider_key in {"telegram_bot", "vk_messaging", "max_messaging"}:
            secrets = self._load_secrets(provider=provider, tenant_id=tenant_id, business_id=business_id)
            if provider.provider_key == "telegram_bot":
                bot_id, separator, suffix = str(secrets.get("bot_token") or "").partition(":")
                configured = bot_id if separator and suffix else ""
            else:
                configured = str(secrets.get("group_id" if provider.provider_key == "vk_messaging" else "bot_id") or "").strip()
            if not (configured.isascii() and configured.isdecimal() and configured == account):
                return {"_prepared_only": True, "network_capable": False, "reason": "provider_account_mismatch"}
            if provider.provider_key == "max_messaging" and normalized_payload.get("chat_id"):
                normalized_payload.pop("user_id", None)
        normalized_payload.pop("provider_account_id", None)
        prepared = self._prepare_request(provider=provider, tenant_id=tenant_id, business_id=business_id, operation=operation, payload=normalized_payload, binding=binding, secrets=secrets)
        public_request = _public_request_view(prepared)
        guarded_native_write = provider.provider_key in {'telegram_bot', 'whatsapp_cloud', 'vk_messaging', 'max_messaging', 'slack_messaging', 'discord_messaging', 'instagram_messaging', 'messenger_messaging', 'line_messaging', 'viber_messaging'}
        bot_token_native = provider.provider_key in {'slack_messaging', 'discord_messaging'}
        webhook_read_native = provider.provider_key in {'whatsapp_cloud', 'line_messaging', 'viber_messaging'}
        outbound_only_native = provider.provider_key in {'instagram_messaging', 'messenger_messaging'}
        native_write_approved = operation == 'message_send' and bool(payload.get('_provider_write_approved', False))
        if not self.bind_live_network or not bool(payload.get('_allow_network', False)) or (guarded_native_write and operation not in {'health_probe', 'message_read', 'contact_profile_read'} and not native_write_approved) or (webhook_read_native and operation not in {'health_probe', 'message_send'}) or (outbound_only_native and operation != 'message_send'):
            return {
                '_prepared_only': True,
                'provider_key': provider.provider_key,
                'network_capable': True,
                'request': public_request,
                'normalized_payload': public_provider_media_payload(normalized_payload),
                'transport_binding': binding,
                'response_parser': self.response_parsers.describe(provider=provider),
            }
        if guarded_native_write and '{access_token}' in str(prepared):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_access_token_missing'}
        if provider.provider_key == 'telegram_bot' and '{bot_token}' in str(prepared):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_bot_token_missing'}
        if provider.provider_key == 'whatsapp_cloud' and '{phone_number_id}' in str(prepared):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_phone_number_id_missing'}
        if webhook_read_native and (('{channel_access_token}' in str(prepared)) or ('{auth_token}' in str(prepared))):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_probe_token_missing'}
        if bot_token_native and '{bot_token}' in str(prepared):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_bot_token_missing'}
        if outbound_only_native and ('{access_token}' in str(prepared) or any(token in str(prepared) for token in ('{ig_user_id}', '{page_id}'))):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_meta_credentials_missing'}
        if bot_token_native and operation == 'message_read' and (((channel_id := str(normalized_payload.get('channel') or normalized_payload.get('channel_id') or '')) in {'', '{channel_id}'}) or (provider.provider_key == 'discord_messaging' and not (channel_id.isascii() and channel_id.isdigit()))):
            return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_message_read_payload_invalid'}
        if native_write_approved and operation == 'message_send':
            channel_id = str(normalized_payload.get('channel') or normalized_payload.get('channel_id') or '')
            whatsapp_recipient = str(normalized_payload.get('to') or '').strip()
            invalid_recipient = (
                (provider.provider_key == 'telegram_bot' and str(normalized_payload.get('chat_id') or '') in {'', '{chat_id}'})
                or (provider.provider_key == 'whatsapp_cloud' and not (whatsapp_recipient.isascii() and whatsapp_recipient.isdigit() and 7 <= len(whatsapp_recipient) <= 15))
                or (provider.provider_key == 'vk_messaging' and str(normalized_payload.get('peer_id') or '') in {'', '{peer_id}'})
                or (provider.provider_key == 'max_messaging' and not (normalized_payload.get('chat_id') or normalized_payload.get('user_id')))
                or (provider.provider_key == 'slack_messaging' and channel_id in {'', '{channel_id}'})
                or (provider.provider_key == 'discord_messaging' and not (channel_id.isascii() and channel_id.isdigit()))
                or (provider.provider_key in {'instagram_messaging', 'messenger_messaging', 'line_messaging', 'viber_messaging'} and (str(normalized_payload.get({'instagram_messaging': 'recipient_id', 'messenger_messaging': 'recipient_id', 'line_messaging': 'to', 'viber_messaging': 'receiver'}[provider.provider_key]) or '') in {'', '{recipient_id}'} or (provider.provider_key == 'viber_messaging' and str(dict(dict(prepared.get('json_body') or {}).get('sender') or {}).get('name') or '') in {'', '{sender_name}'})))
            )
            nested_text = str(dict(normalized_payload.get('text') or {}).get('body') or '') if isinstance(normalized_payload.get('text'), Mapping) else ''
            has_text = bool(str(next((item.get('text') for item in (normalized_payload.get('messages') or ()) if isinstance(item, Mapping) and item.get('text')), '') or normalized_payload.get('message') or nested_text or normalized_payload.get('text') or '').strip())
            has_attachments = isinstance(normalized_payload.get('attachments'), list) and bool(normalized_payload.get('attachments'))
            if invalid_recipient or not (has_text or has_attachments):
                return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': public_provider_media_payload(normalized_payload), 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'native_message_send_payload_invalid'}
        if provider.provider_key == 'vk_messaging' and operation == 'message_send' and normalized_payload.get('attachments'):
            if self.media_preparation is None or not queue_job_id:
                return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': {**normalized_payload, 'attachments': '[redacted-media-source]'}, 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'canonical_media_preparation_unavailable'}
            secrets = self._load_secrets(provider=provider, tenant_id=tenant_id, business_id=business_id)
            attachment = prepare_vk_attachment(tenant_id=tenant_id, business_id=business_id, queue_job_id=queue_job_id, peer_id=str(normalized_payload.get('peer_id') or ''), payload=normalized_payload, access_token=str(secrets.get('access_token') or ''), media_preparation=self.media_preparation, timeout_seconds=float(self.timeout_seconds), provider_base_url=str(binding.get('base_url') or ''))
            if attachment:
                normalized_payload = {k: v for k, v in normalized_payload.items() if k != 'attachments'}
                normalized_payload['attachment'] = attachment
                prepared = self._prepare_request(provider=provider, tenant_id=tenant_id, business_id=business_id, operation=operation, payload=normalized_payload, binding=binding)
                public_request = _public_request_view(prepared)
        if provider.provider_key == 'max_messaging' and operation == 'message_send' and normalized_payload.get('attachments'):
            if self.media_preparation is None or not queue_job_id:
                return {'_prepared_only': True, 'provider_key': provider.provider_key, 'network_capable': False, 'request': public_request, 'normalized_payload': {**normalized_payload, 'attachments': '[redacted-media-source]'}, 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider), 'reason': 'canonical_media_preparation_unavailable'}
            access_token = str(self._load_secrets(provider=provider, tenant_id=tenant_id, business_id=business_id).get('access_token') or '').strip()
            media_response = execute_max_media_message(tenant_id=tenant_id, business_id=business_id, queue_job_id=queue_job_id, payload=normalized_payload, access_token=access_token, media_preparation=self.media_preparation, timeout_seconds=float(self.timeout_seconds), provider_base_url=str(binding.get('base_url') or ''))
            if media_response is not None:
                response = dict(media_response)
                parsed = dict(response.get('parsed_response') or self.response_parsers.parse(provider=provider, operation=operation, response=response))
                response['parsed_response'] = parsed
                response['_response_ok'] = bool(response.pop('_response_ok', not response.get('error_kind') and bool(parsed.get('ok')) and not parsed.get('error_code')))
                return response
        body, form = prepared.get('json_body'), prepared.get('form_body')
        raw = import_internal_attr('runtime._internal.http_transport', 'form_urlencode')(dict(form)) if isinstance(form, Mapping) else (None if body is None else json.dumps(body, sort_keys=True).encode('utf-8'))
        result = _sync_request(
            method=str(prepared.get('method') or 'POST'),
            url=str(prepared['url']),
            headers={str(k): str(v) for k, v in dict(prepared.get('headers') or {}).items()},
            body=raw,
            timeout_s=float(self.timeout_seconds),
            **({"tls_ca_file": max_tls_ca_file(str(prepared["url"]))} if provider.provider_key == "max_messaging" else {}),
        )
        http_status = int(result.status or 599)
        raw_payload = str(result.text or '')
        payload_text = raw_payload[:2000]
        response_headers = {
            str(key): str(value)
            for key, value in dict(result.headers or {}).items()
            if str(key).lower().startswith('x-ratelimit-') or str(key).lower() in {'retry-after', 'x-business-use-case-usage', 'x-app-usage', 'x-page-usage', 'x-fb-request-id', 'x-line-request-id', 'x-line-accepted-request-id'}
        }
        parsed = self.response_parsers.parse(
            provider=provider,
            operation=operation,
            response={'http_status': http_status, 'response_body': raw_payload[:262144], 'response_headers': response_headers, 'error_kind': result.error_kind},
        )
        response: dict[str, Any] = {
            'provider_key': provider.provider_key,
            'network_capable': True,
            'http_status': http_status,
            'response_body': payload_text,
            'response_headers': response_headers,
            'request': public_request,
            'parsed_response': parsed, '_response_ok': not result.error_kind and bool(parsed.get('ok')) and not parsed.get('error_code'),
        }
        if result.error_kind:
            response['error_kind'] = result.error_kind
            response['error_message'] = result.error_message or ''
        return response
    def _prepare_request(self, *, provider: ProviderDefinition, tenant_id: str, business_id: str, operation: str, payload: Mapping[str, Any], binding: Mapping[str, Any], secrets: Mapping[str, str] | None = None) -> Mapping[str, Any]:
        if secrets is None:
            secrets = self._load_secrets(provider=provider, tenant_id=tenant_id, business_id=business_id)
        url = self._render_url(provider=provider, operation=operation, payload=payload, binding=binding, secrets=secrets)
        headers = self._build_headers(provider=provider, secrets=secrets)
        if provider.provider_key in {'instagram_messaging', 'messenger_messaging'}:
            body = {'recipient': {'id': str(payload.get('recipient_id') or '')}, **({'messaging_type': 'RESPONSE'} if provider.provider_key == 'messenger_messaging' else {}), 'message': {'text': str(payload.get('text') or '')}}
            return {'url': url, 'method': 'POST', 'headers': headers, 'json_body': body}
        if provider.provider_key == 'line_messaging':
            return {'url': url, 'method': 'GET' if operation == 'health_probe' else 'POST', 'headers': headers, 'json_body': None if operation == 'health_probe' else dict(payload or {})}
        if provider.provider_key == 'viber_messaging':
            body = dict(payload or {})
            sender = dict(body.get('sender') or {})
            sender['name'] = str(secrets.get('sender_name') or '{sender_name}') if str(sender.get('name') or '') in {'', '{sender_name}'} else str(sender['name'])
            body['sender'] = sender
            return {'url': url, 'method': 'POST', 'headers': headers, 'json_body': {} if operation == 'health_probe' else body}
        if provider.provider_key == 'vk_messaging':
            form_body = dict(payload or {})
            if operation == 'health_probe' and secrets.get('group_id'):
                form_body['group_id'] = secrets['group_id']
            elif operation == 'message_send' and str(form_body.get('group_id') or '') in {'', '{group_id}'}:
                form_body.pop('group_id', None)
            return {'url': url, 'method': 'POST', 'headers': headers, 'form_body': {**form_body, 'access_token': secrets.get('access_token', '{access_token}'), 'v': '5.199'}}
        if provider.provider_key == 'slack_messaging':
            method = 'GET' if operation == 'message_read' else 'POST'
            return {'url': url, 'method': method, 'headers': headers, 'json_body': None if operation in {'health_probe', 'message_read'} else {'channel': str(payload.get('channel') or payload.get('channel_id') or ''), 'text': str(payload.get('text') or '')}}
        if provider.provider_key == 'discord_messaging':
            method = 'GET' if operation in {'health_probe', 'message_read'} else 'POST'
            return {'url': url, 'method': method, 'headers': headers, 'json_body': None if operation in {'health_probe', 'message_read'} else {'content': str(payload.get('text') or ''), 'allowed_mentions': {'parse': []}}}
        method = 'GET' if operation in {'health_probe', 'message_read', 'contact_profile_read'} or operation.endswith('_sync') else 'POST'
        json_body = None if method == 'GET' else ({'text': str(payload.get('text') or ''), **({'attachments': [{'type': 'inline_keyboard', 'payload': {'buttons': payload['keyboard']}}]} if isinstance(payload.get('keyboard'), list) and payload['keyboard'] else {})} if provider.provider_key == 'max_messaging' and operation == 'message_send' else dict(payload or {}))
        return {'url': url, 'method': method, 'headers': headers, 'json_body': json_body}
    def _load_secrets(self, *, provider: ProviderDefinition, tenant_id: str, business_id: str) -> dict[str, str]:
        values = {}
        for secret_field in provider.secret_fields:
            ref = SecretRef(tenant_id=str(tenant_id), connector_id=provider.connector_id, scope=str(business_id), secret_name=f"{provider.connector_id}.{secret_field.secret_name}")
            try:
                values[secret_field.secret_name] = self.secret_vault.get(ref).decode('utf-8')
            except Exception:
                continue
        return values
    def _build_headers(self, *, provider: ProviderDefinition, secrets: Mapping[str, str]) -> Mapping[str, str]:
        key = provider.provider_key
        auth = {'whatsapp_cloud': ('Authorization', f"Bearer {secrets.get('access_token','{access_token}')}"), 'max_messaging': ('Authorization', secrets.get('access_token', '{access_token}')), 'slack_messaging': ('Authorization', f"Bearer {secrets.get('bot_token','{bot_token}')}"), 'discord_messaging': ('Authorization', f"Bot {secrets.get('bot_token','{bot_token}')}"), 'instagram_messaging': ('Authorization', f"Bearer {secrets.get('access_token','{access_token}')}"), 'messenger_messaging': ('Authorization', f"Bearer {secrets.get('access_token','{access_token}')}"), 'line_messaging': ('Authorization', f"Bearer {secrets.get('channel_access_token','{channel_access_token}')}"), 'viber_messaging': ('X-Viber-Auth-Token', secrets.get('auth_token', '{auth_token}')), 'shopify': ('X-Shopify-Access-Token', secrets.get('admin_access_token', '{admin_access_token}')), 'hubspot': ('Authorization', f"Bearer {secrets.get('private_app_token','{private_app_token}')}"), 'meta_ads': ('Authorization', f"Bearer {secrets.get('access_token','{access_token}')}"), 'tiktok_ads': ('Access-Token', secrets.get('access_token', '{access_token}'))}.get(key)
        headers = {'Content-Type': 'application/x-www-form-urlencoded' if key == 'vk_messaging' else 'application/json'}
        if auth:
            headers[auth[0]] = auth[1]
        if key == 'google_ads':
            headers.update({'Authorization': f"Bearer {secrets.get('access_token','{access_token}')}", 'developer-token': secrets.get('developer_token', '{developer_token}')})
        return headers
    def _render_url(self, *, provider: ProviderDefinition, operation: str, payload: Mapping[str, Any], binding: Mapping[str, Any], secrets: Mapping[str, str]) -> str:
        base_url = str(binding.get('base_url') or '')
        path_family = str(binding.get('sync_path_family') or '')
        if provider.provider_key in {'instagram_messaging', 'messenger_messaging'}:
            return f"{base_url}{path_family.format(**({'ig_user_id': secrets.get('ig_user_id') or payload.get('ig_user_id') or '{ig_user_id}'} if provider.provider_key == 'instagram_messaging' else {'page_id': secrets.get('page_id') or payload.get('page_id') or '{page_id}'}))}"
        if provider.provider_key == 'line_messaging':
            return f"{base_url}{'/v2/bot/info' if operation == 'health_probe' else '/v2/bot/message/push'}"
        if provider.provider_key == 'viber_messaging':
            return f"{base_url}{'/get_account_info' if operation == 'health_probe' else '/send_message'}"
        if provider.provider_key == 'telegram_bot':
            endpoint = {'health_probe': 'getMe', 'message_read': 'getUpdates', 'contact_profile_read': 'getMe', 'message_send': 'sendMessage'}.get(operation, operation)
            return f"{base_url}/bot{secrets.get('bot_token','{bot_token}')}/{endpoint}"
        if provider.provider_key == 'whatsapp_cloud':
            phone_number_id = secrets.get('phone_number_id') or payload.get('phone_number_id') or '{phone_number_id}'
            if operation == 'health_probe':
                return f"{base_url}/{META_GRAPH_API_VERSION}/{phone_number_id}"
            if operation == 'message_send':
                return f"{base_url}/{META_GRAPH_API_VERSION}/{phone_number_id}/messages"
            return f"{base_url}{path_family.format(phone_number_id=phone_number_id, operation=operation)}"
        if provider.provider_key == 'vk_messaging':
            return f"{base_url}/{ {'health_probe': 'groups.getById', 'message_read': 'messages.getConversations', 'message_send': 'messages.send'}.get(operation, operation) }"
        if provider.provider_key == 'max_messaging':
            candidates = (('chat_id', payload.get('chat_id')), ('message_ids', payload.get('message_ids'))) if operation == 'message_read' else (('chat_id', payload.get('chat_id')), ('user_id', payload.get('user_id'))) if operation == 'message_send' else ()
            query = {k: (','.join(map(str, v)) if k == 'message_ids' and isinstance(v, list | tuple) else v) for k, v in candidates if v is not None and v != ''}
            return import_internal_attr('runtime._internal.http_transport', 'url_with_params')(url=f"{base_url}{'/me' if operation == 'health_probe' else '/messages'}", params=query or None)
        if provider.provider_key == 'slack_messaging':
            endpoint = {'health_probe': '/auth.test', 'message_read': '/conversations.history', 'message_send': '/chat.postMessage'}.get(operation, f'/{operation}')
            params = {'channel': payload.get('channel') or payload.get('channel_id')} if operation == 'message_read' else None
            return import_internal_attr('runtime._internal.http_transport', 'url_with_params')(url=f"{base_url}{endpoint}", params=params)
        if provider.provider_key == 'discord_messaging':
            if operation == 'health_probe':
                return f"{base_url}/users/@me"
            return f"{base_url}/channels/{payload.get('channel_id') or '{channel_id}'}/messages"
        if provider.provider_key == 'shopify':
            return f"{base_url.format(shop=str(payload.get('shop') or secrets.get('shop') or '{shop}'))}{path_family.format(operation=operation)}"
        if provider.provider_key == 'woocommerce':
            store_url = str(secrets.get('store_url') or payload.get('store_url') or '{store_url}')
            return f"{store_url}{path_family.format(operation=operation)}"
        if provider.provider_key == 'hubspot':
            return import_internal_attr('runtime._internal.http_transport', 'url_with_params')(url=f"{base_url}/crm/objects/2026-03/{({'health_probe': 'contacts', 'contact_sync': 'contacts', 'deal_sync': 'deals'}.get(operation, operation))}", params={'after': payload.get('cursor')} if payload.get('cursor') not in {None, ''} else None)
        if provider.provider_key == 'meta_ads':
            return f"{base_url}{path_family.format(operation=operation).replace('{account_id}', str(secrets.get('account_id') or payload.get('account_id') or '{account_id}'))}"
        if provider.provider_key == 'google_ads':
            return f"{base_url}{path_family.format(operation=operation).replace('{customer_id}', str(secrets.get('customer_id') or payload.get('customer_id') or '{customer_id}'))}"
        if provider.provider_key == 'tiktok_ads':
            return f"{base_url}{path_family.format(operation=operation)}"
        return f"{base_url}{path_family.format(operation=operation)}"


def build_live_http_transports(secret_vault: SecretVault, *, bind_live_network: bool = False, media_preparation: ProviderMediaPreparationCoordinator | None = None) -> dict[str, VendorHttpLiveTransport]:
    providers = ('telegram_bot','whatsapp_cloud','vk_messaging','max_messaging','slack_messaging','discord_messaging','instagram_messaging','messenger_messaging','line_messaging','viber_messaging','shopify','woocommerce','hubspot','meta_ads','google_ads','tiktok_ads')
    live_network_keys = {'telegram_bot','whatsapp_cloud','hubspot','vk_messaging','max_messaging','slack_messaging','discord_messaging','instagram_messaging','messenger_messaging','line_messaging','viber_messaging'}
    return {key: VendorHttpLiveTransport(secret_vault=secret_vault, provider_key=key, bind_live_network=bind_live_network and key in live_network_keys, media_preparation=media_preparation) for key in providers}


__all__ = ['CANON_PROVIDER_HTTP_LIVE_CLIENTS', 'VendorHttpLiveTransport', 'build_live_http_transports']
