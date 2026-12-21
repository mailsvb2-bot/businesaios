import pytest
from interfaces.ucr import gateway as g


@pytest.mark.parametrize("url", ["https://example.org:99999", "https://example.org:bad",
                                 "https://exam\nple.org", "https://example.org\\bad"])
def test_invalid_gateway_authority(url):
    with pytest.raises(g.UcrGatewayConfigurationError):
        g.ucr_gateway_config({"BUSINESAIOS_UCR_GATEWAY_ENABLED": "1",
                              "BUSINESAIOS_UCR_GATEWAY_URL": url})
