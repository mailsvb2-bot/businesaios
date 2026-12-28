from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from runtime.messaging.inbound_message import InboundMessage
from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state

CANON_PROVIDER_WEBHOOK_INBOUND_HANDOFF = True


def build_provider_webhook_inbound_handoff(
    *, tenant_id: str, business_id: str, provider_key: str,
    messaging_ingress: Mapping[str, Any] | None,
    route_metadata: Mapping[str, Any] | None = None, verified_provider_account_id: str = "",
) -> dict[str, Any]:
    ingress = dict(messaging_ingress or {})
    if not ingress:
        return {}

    message = InboundMessage(
        tenant_id=str(tenant_id), channel=str(ingress.get('channel') or ''), user_id=str(ingress.get('user_id') or ''),
        text=str(ingress.get('text') or ''), correlation_id=str(ingress.get('correlation_id') or ''), transport_message_id=str(ingress.get('transport_message_id') or ''),
        external_user_ref=str(ingress.get('external_user_ref') or ingress.get('user_id') or ''), payload=dict(route_metadata or {}),
        metadata={
            'provider_key': str(provider_key), 'business_id': str(business_id), 'chat_id': str(ingress.get('chat_id') or ''),
            'route_metadata': dict(route_metadata or {}), 'source': 'provider_webhook',
        },
    )
    world_state_input = map_inbound_to_world_state(message)
    return {
        'inbound_message': {**{key: getattr(message, key) for key in ('tenant_id', 'channel', 'user_id', 'external_user_ref', 'text', 'correlation_id', 'transport_message_id')},
                            'chat_id': str(ingress.get('chat_id') or ''), 'metadata': dict(message.metadata or {})},
        'world_state_input': {key: getattr(world_state_input, key) for key in ('tenant_id', 'user_id', 'channel', 'message_text', 'correlation_id', 'transport_message_id')},
        'verified_provider_account_id': verified_provider_account_id,
        'verified_interaction_at_ms': (route_metadata or {}).get('native_interaction_at_ms') if verified_provider_account_id and (route_metadata or {}).get('program_private_account') == verified_provider_account_id else None,
        'ingress_owner': 'runtime.messaging.inbound_entrypoint',
        'provider_key': str(provider_key),
        'business_id': str(business_id),
    }


__all__ = ['CANON_PROVIDER_WEBHOOK_INBOUND_HANDOFF', 'build_provider_webhook_inbound_handoff']
