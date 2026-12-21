from application.business_flows.delivery_routing import event_messenger_target


def test_route_requires_account_identity_binding():
    connections = [dict(id="a", platform="vk", status="active", type="vk_community"),
                   dict(id="b", platform="vk", status="active", type="vk_community")]
    ident = dict(id="i", platform="vk", external_subject="42", connection_id="b")
    def target(rows, identity, **kw):
        return event_messenger_target(rows, platform="vk", channel=None, identities=[identity], **kw)
    assert target(connections, ident).connection_id == "b"
    assert target(connections[:1], ident) is None
    assert target(connections[:1], {k:v for k,v in ident.items() if k != "connection_id"}) is None
    assert target(connections, ident, last_sent={"connection_id":"a", "customer_identity_id":"i"}) is None
