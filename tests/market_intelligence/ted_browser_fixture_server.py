"""Only the official anonymous HTTP response is replaced in the isolated local browser proof."""
import os
from datetime import UTC, datetime
from urllib.parse import urlparse

from runtime._internal.market_intelligence.http_transport import CanonicalHttpTransport, HttpResponse
from scripts.server.run_profile import main


def fixture(self, provider, request):
    assert provider == "ted_public_procurement"
    assert request.method == "POST" and request.url == "https://api.ted.europa.eu/v3/notices/search"
    assert not request.params and not request.headers
    body = request.body
    assert body["fields"] == ["publication-number", "publication-date", "notice-type"]
    assert body["scope"] == "ACTIVE" and body["limit"] == 10
    assert body["query"].startswith("classification-cpv = 30000000 AND notice-type IN")
    print("SYNTHETIC_TED_HTTP_READ", flush=True)
    return HttpResponse(200, {}, "", {"totalNoticeCount": 11272, "timedOut": False,
        "iterationNextToken": None, "notices": [{"publication-number": "30945-2017",
        "publication-date": "2017-01-26+01:00", "notice-type": "qu-sy",
        "buyer-contact": "must-not-retain@example.invalid"}]}, requested_at=datetime.now(UTC).isoformat())

if __name__ == "__main__":
    assert os.environ["BUSINESAIOS_ALLOW_NETWORK"] == "0"
    assert urlparse(os.environ["DATABASE_URL"]).hostname == "127.0.0.1"
    assert os.environ["API_HOST"] == "127.0.0.1"
    assert "businessaios-browser-e2e-" in os.environ["APP_RUNTIME_DATA_DIR"]
    CanonicalHttpTransport.execute = fixture
    raise SystemExit(main())
