from __future__ import annotations

import pytest

from interfaces.messaging_runtime.channel_loader import load_bindings
from runtime.messaging_ingress import (
    messaging_event_to_world_state,
    slack_payload_to_messaging_event,
    whatsapp_payload_to_messaging_event,
)


@pytest.mark.parametrize(
    ("channel", "payload", "expected_user", "expected_text", "expected_id"),
    [
        (
            "whatsapp",
            {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "contacts": [
                                        {
                                            "wa_id": "79990001122",
                                            "profile": {"name": "Anna"},
                                        }
                                    ],
                                    "messages": [
                                        {
                                            "from": "79990001122",
                                            "id": "wamid.1",
                                            "timestamp": "1710000000",
                                            "text": {"body": "Привет"},
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ]
            },
            "79990001122",
            "Привет",
            "wamid.1",
        ),
        (
            "slack",
            {
                "event_id": "Ev01",
                "event_time": 1710000000,
                "event": {
                    "type": "message",
                    "user": "U01",
                    "channel": "C01",
                    "text": "hello slack",
                    "ts": "1710000000.000100",
                },
            },
            "U01",
            "hello slack",
            "Ev01",
        ),
        (
            "vk",
            {
                "type": "message_new",
                "event_id": "vk-event-1",
                "object": {
                    "message": {
                        "id": 77,
                        "from_id": 42,
                        "peer_id": 42,
                        "date": 1710000000,
                        "text": "Привет VK",
                    }
                },
            },
            "42",
            "Привет VK",
            "vk-event-1",
        ),
        (
            "max",
            {
                "update_type": "message_created",
                "timestamp": 1710000000000,
                "message": {
                    "sender": {"user_id": 55, "name": "Max User"},
                    "recipient": {"chat_id": 9001},
                    "body": {"mid": "max-mid-1", "text": "Привет MAX"},
                },
            },
            "55",
            "Привет MAX",
            "max-mid-1",
        ),
        (
            "messenger",
            {
                "entry": [
                    {
                        "messaging": [
                            {
                                "sender": {"id": "fb-user-1"},
                                "timestamp": 1710000000000,
                                "message": {
                                    "mid": "fb-mid-1",
                                    "text": "Hello FB",
                                },
                            }
                        ]
                    }
                ]
            },
            "fb-user-1",
            "Hello FB",
            "fb-mid-1",
        ),
        (
            "line",
            {
                "events": [
                    {
                        "webhookEventId": "line-event-1",
                        "timestamp": 1710000000000,
                        "source": {
                            "type": "user",
                            "userId": "line-user-1",
                        },
                        "message": {
                            "id": "line-mid-1",
                            "type": "text",
                            "text": "Hello LINE",
                        },
                    }
                ]
            },
            "line-user-1",
            "Hello LINE",
            "line-mid-1",
        ),
        (
            "telegram",
            {
                "update_id": 123,
                "message": {
                    "message_id": 456,
                    "date": 1710000000,
                    "from": {"id": 789, "username": "tester"},
                    "chat": {"id": 789},
                    "text": "/start",
                },
            },
            "789",
            "/start",
            "456",
        ),
    ],
)
def test_nested_provider_payloads_reach_canonical_message_envelope(
    channel: str,
    payload: dict,
    expected_user: str,
    expected_text: str,
    expected_id: str,
) -> None:
    binding = load_bindings(enabled_channels=(channel,))[0]

    envelope = binding.parse_inbound(payload)

    assert envelope.channel == channel
    assert envelope.user_id == expected_user
    assert envelope.text == expected_text
    assert envelope.message_id == expected_id
    assert envelope.metadata["raw"] == payload


def test_provider_payload_without_message_id_gets_stable_dedupe_identity() -> None:
    payload = {
        "userRequest": {
            "user": {"id": "kakao-user-1"},
            "utterance": "안녕하세요",
            "timestamp": "2026-07-29T08:00:00Z",
        }
    }
    binding = load_bindings(enabled_channels=("kakaotalk",))[0]

    first = binding.parse_inbound(payload)
    retried = binding.parse_inbound(dict(payload))
    changed = binding.parse_inbound(
        {
            "userRequest": {
                **payload["userRequest"],
                "utterance": "다른 메시지",
            }
        }
    )

    assert first.message_id.startswith("synthetic-kakaotalk-")
    assert retried.message_id == first.message_id
    assert changed.message_id != first.message_id


def test_whatsapp_binding_and_world_state_ingress_decode_identically() -> None:
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "from": "79990001122",
                                    "id": "wamid.2",
                                    "timestamp": "1710000000",
                                    "text": {"body": "/start demo"},
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }
    envelope = load_bindings(enabled_channels=("whatsapp",))[0].parse_inbound(
        payload
    )
    event = whatsapp_payload_to_messaging_event(
        payload,
        tenant_id="tenant-a",
    )
    state = messaging_event_to_world_state(event)

    assert event.user_id == envelope.user_id == "79990001122"
    assert event.text == envelope.text == "/start demo"
    assert str(event.update_id) == envelope.message_id == "wamid.2"
    assert state.session["command"] == "/start"
    assert state.session["args"] == "demo"


def test_slack_world_state_ingress_uses_inner_event_payload() -> None:
    payload = {
        "event_id": "Ev02",
        "event_time": 1710000000,
        "event": {
            "type": "message",
            "user": "U02",
            "channel": "C02",
            "text": "nested slack",
            "ts": "1710000000.000200",
        },
    }
    event = slack_payload_to_messaging_event(
        payload,
        tenant_id="tenant-a",
    )
    state = messaging_event_to_world_state(event)

    assert event.user_id == "U02"
    assert event.chat_id == "C02"
    assert event.text == "nested slack"
    assert event.update_id == "Ev02"
    assert state.user_id == "U02"
    assert state.session["text"] == "nested slack"


def test_kakao_skill_payload_with_explicit_bridge_event_id_distinguishes_identical_turns():
    """A relay can attest a per-turn ID; the static skill/block IDs are never used."""
    from application.business_autonomy.provider_catalog import provider_map
    from runtime.business_autonomy.provider_webhook_messaging_bridge import resolve_provider_webhook_messaging_ingress

    provider = provider_map()["kakaotalk_messaging"]
    request = {"bot": {"id": "bot"}, "userRequest": {"user": {"id": "botUserKey"},
        "block": {"id": "static-block"}, "utterance": "hello"},
        "action": {"id": "static-skill", "params": {"message_id": "unrelated-context"}}}
    first = resolve_provider_webhook_messaging_ingress(provider=provider, normalized_payload=request)
    assert first.chat_id == "botUserKey"
    assert first.transport_message_id.startswith("synthetic-kakaotalk-")
    for value in ("turn-1", "turn-2"):
        turn = resolve_provider_webhook_messaging_ingress(provider=provider, normalized_payload={**request, "event_id": value})
        assert turn.transport_message_id == value
