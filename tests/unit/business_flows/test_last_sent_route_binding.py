from application.business_flows.delivery_routing import event_messenger_target


def test_historical_dispatch_is_not_an_identity_binding():
    rows = [dict(id="a", platform="vk", status="active", type="vk_community")]
    identity = dict(id="i", platform="vk", external_subject="42")
    last = dict(connection_id="a", customer_identity_id="i")
    assert event_messenger_target(rows, platform="vk", channel=None, identities=[identity], last_sent=last) is None
    assert event_messenger_target(rows, platform="vk", channel=None, identities=[{**identity, "connection_id": "a"}], last_sent=last).connection_id == "a"
