import pytest
from interfaces.ucr import gateway as g


@pytest.mark.parametrize("body", [b'{"ok":false,"ok":true}', b'{"result":{"x":1,"x":2}}',
                                  b'{"result":NaN}', b'{"result":Infinity}'])
def test_gateway_rejects_ambiguous_json(body):
    with pytest.raises(g.UcrGatewayProtocolError):
        g._decode_response(body)


def test_gateway_accepts_unambiguous_json():
    assert g._decode_response(b'{"ok":true,"result":{"id":"a"}}')["ok"] is True
