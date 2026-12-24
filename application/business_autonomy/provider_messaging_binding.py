from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass

from application.business_autonomy.provider_admin_contract import ProviderDefinition


@dataclass(frozen=True)
class ProviderMessagingBinding:
    provider_key: str
    channel: str
    required_capabilities: Mapping[str, bool]
    live_probe_supported: bool
    inbound_mode: str = 'provider_webhook'


def describe_provider_messaging_binding(provider: ProviderDefinition) -> ProviderMessagingBinding | None:
    channel = str(getattr(provider, 'messaging_channel', '') or '').strip()
    if not channel:
        return None
    capabilities = dict(getattr(provider, 'messaging_capabilities', {}) or {})
    return ProviderMessagingBinding(
        provider_key=str(provider.provider_key),
        channel=channel,
        required_capabilities={
            'plain_text': bool(capabilities.get('plain_text', True)),
            'html': bool(capabilities.get('html', False)),
            'buttons': bool(capabilities.get('buttons', False)),
            'attachments': bool(capabilities.get('attachments', False)),
            'structured_payload': bool(capabilities.get('structured_payload', False)),
            'subject_line': bool(capabilities.get('subject_line', False)),
        },
        live_probe_supported=bool(getattr(provider, 'messaging_live_probe_supported', False)),
        inbound_mode={'telegram': 'poll_or_webhook', 'email': 'mailbox_or_provider_webhook', 'web_chat': 'direct_ingress'}.get(channel, 'provider_webhook'),
    )


def line_text_message(payload: Mapping[str, object]) -> str:
    """Parse one LINE text message consistently before approval and at transport."""
    if "messages" not in payload:
        return str(payload.get("text") or payload.get("message") or "")
    rows = payload["messages"]
    if isinstance(rows, list) and len(rows) == 1 and isinstance(row := rows[0], Mapping) and set(row) == {"type", "text"} and row["type"] == "text" and isinstance(row["text"], str) and all(payload.get(key) in (None, row["text"]) for key in ("text", "message")):
        return row["text"]
    return ""

# These native transports currently render text, not canonical callback rows.
PRIVATE_PROGRAM_RECIPIENTS = {"line": "to", "viber": "receiver", "instagram": "recipient_id", "messenger": "recipient_id"}
PRIVATE_PROGRAM_ACCOUNT_FIELDS = {"line": "bot_user_id", "viber": "auth_token", "instagram": "ig_user_id", "messenger": "page_id"}


def private_program_account(channel: str, configured: str) -> str:
    """Bind replies to the live account; Viber exposes no public account ID in callbacks."""
    if not configured or len(configured) > 512:
        return ""
    return "sha256:" + hmac.new(configured.encode(), b"businessaios:private-program-reply-account", hashlib.sha256).hexdigest() if channel == "viber" else configured


PRIVATE_CUSTOMER_REPLY_RECIPIENTS = {**PRIVATE_PROGRAM_RECIPIENTS, "slack": "channel"}
PRIVATE_EVENT_RECIPIENTS = PRIVATE_CUSTOMER_REPLY_RECIPIENTS
