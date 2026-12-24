from __future__ import annotations

import hashlib
import ssl
import time
from pathlib import Path

BUNDLE = Path(__file__).resolve().parents[2] / "deploy" / "certs" / "russian_trusted_ca.pem"
FINGERPRINTS = {  # published by the Ministry of Digital Development; checked against the ClientPlatform copy
    "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31",
    "bbbde2103e790b999ec62bd03cf625a5a2e7c316e10afe6a490eedead8b3fd9b",
}


def test_bundle_holds_exactly_the_reviewed_certificates_and_none_is_about_to_expire() -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(BUNDLE))
    assert {hashlib.sha256(der).hexdigest() for der in context.get_ca_certs(binary_form=True)} == FINGERPRINTS
    for cert in context.get_ca_certs():
        assert ssl.cert_time_to_seconds(cert["notAfter"]) - time.time() > 30 * 86_400, cert["subject"]


def test_max_messenger_accepts_the_shipped_root(monkeypatch) -> None:
    from runtime.business_autonomy.provider_transport_bindings import max_tls_ca_file, provider_endpoint_url

    root = BUNDLE.with_name("russian_trusted_root_ca.crt")
    monkeypatch.setenv("BUSINESAIOS_MAX_CA_FILE", str(root))
    assert max_tls_ca_file(provider_endpoint_url("max_messaging")) == str(root)
