from __future__ import annotations

import re
from dataclasses import dataclass, field

from runtime.messaging.channel_normalizer import split_command
from runtime.messaging.inbound_message import InboundMessage

_CALLBACK_MARKERS = ("bk:", "cpm:", "cp:", "eap:", "cpb:", "cps:", "cpg:", "prg:", "pev:", "menu:", "menu_", "settings:", "ads:", "admin:", "state:", "gift:", "sub:", "pay:", "autopilot:", "ceo:", "growth:", "profit_sprint:")


@dataclass(frozen=True)
class WorldStateMessageInput:
    tenant_id: str
    user_id: str
    channel: str
    message_text: str
    correlation_id: str
    transport_message_id: str
    session: dict[str, object] = field(default_factory=dict)
    product: dict[str, object] = field(default_factory=dict)


def map_inbound_to_world_state(msg: InboundMessage) -> WorldStateMessageInput:
    md, text = dict(msg.metadata or {}), str(msg.text)
    stripped = text.strip()
    command, args = split_command(text)
    callback = str(md.get("callback_data") or "")
    is_cb = bool(callback or md.get("callback_query_id") or (
        not command and any(stripped.startswith(marker) for marker in _CALLBACK_MARKERS)))
    if is_cb and not callback:
        callback = stripped
    session = {"source": "messaging", "channel": msg.canonical_identity.channel,
               "transport_message_id": msg.canonical_identity.transport_message_id,
               "chat_id": str(md.get("chat_id") or ""), "text": text,
               "command": command, "args": args, "is_callback": is_cb,
               "callback_data": callback, "callback_query_id": md.get("callback_query_id")}
    if msg.verified_business_id and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", msg.verified_provider_account_id) and (msg.channel not in {"telegram", "vk", "max"} or (msg.verified_provider_account_id.isascii() and msg.verified_provider_account_id.isdecimal())):
        session["verified_provider_account_id"] = msg.verified_provider_account_id
        if msg.channel in {"instagram", "messenger"} and type(msg.verified_interaction_at_ms) is int and msg.verified_interaction_at_ms > 0:
            session["verified_interaction_at_ms"] = msg.verified_interaction_at_ms
    # Provider metadata is not a tenant/business membership proof. The canonical
    # authenticated binding must supply business authority, never a webhook field.
    return WorldStateMessageInput(
        tenant_id=str(msg.tenant_id), user_id=str(msg.user_id), channel=str(msg.channel),
        message_text=text, correlation_id=str(msg.correlation_id or ""),
        transport_message_id=str(msg.transport_message_id or ""), session=session,
        product={"business_id": msg.verified_business_id} if msg.verified_business_id else {},
    )
