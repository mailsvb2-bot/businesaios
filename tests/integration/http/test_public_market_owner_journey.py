"""Owner onboarding -> authenticated data read -> actual market loop and source evidence."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bootstrap.http_boot_surface import build_http_boot_surface
from runtime._internal.market_intelligence.http_transport import CanonicalHttpTransport, HttpResponse


@pytest.mark.parametrize("ted", [False, True], ids=["github", "ted"])
def test_owner_public_market_observation_through_actual_runtime(tmp_path, monkeypatch, ted):
    # The public CTA ledger and cross-process lock are intentionally relative to the runtime cwd.
    monkeypatch.chdir(tmp_path)
    for name in ("APP_PROFILE", "APP_ENV", "ENV"):
        monkeypatch.setenv(name, "api" if name == "APP_PROFILE" else "dev")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BUSINESAIOS_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APP_RUNTIME_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("BUSINESAIOS_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_MARKET_INTELLIGENCE_OPERATOR_STORE_PATH", str(tmp_path / "operator.json"))
    monkeypatch.setenv("BUSINESAIOS_MARKET_INTELLIGENCE_OBSERVABILITY_STORE_PATH", str(tmp_path / "observability.json"))
    monkeypatch.setenv("BUSINESAIOS_API_KEY_STORE_PATH", str(tmp_path / "api_keys.json"))
    monkeypatch.setenv("BUSINESAIOS_TENANT_REGISTRY_PATH", str(tmp_path / "tenant_registry.json"))
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", "public-market-e2e-pepper")
    calls, failures = [], []
    from application.business_discovery.workspace import BusinessDiscoveryWorkspace
    from runtime import market_intelligence_provider_support
    from runtime.platform.app_paths import runtime_data_dir

    # The canonical provider client is process-owned and binds its SQLite
    # state path when first constructed. Each parametrized case boots a new
    # isolated runtime root; the prior case may already have been deleted by
    # CI's tmp_path_retention_policy=failed. Match a fresh runtime process,
    # never reuse the previous case's provider state or change production
    # ownership/replay behavior.
    support = market_intelligence_provider_support.RuntimeMarketIntelligenceProviderSupport()
    monkeypatch.setattr(market_intelligence_provider_support, "_DEFAULT_SUPPORT", support)
    assert runtime_data_dir() == tmp_path / "runtime"
    read_market = BusinessDiscoveryWorkspace.read_public_market

    def observe_failure(self, **kwargs):
        try:
            return read_market(self, **kwargs)
        except RuntimeError as exc:
            # Keep the HTTP response fail-closed and capture only the synthetic
            # test diagnostic; provider payloads and credentials are not logged.
            failures.append((type(exc).__name__, getattr(exc, "code", None)))
            raise

    monkeypatch.setattr(BusinessDiscoveryWorkspace, "read_public_market", observe_failure)

    def provider(self, source, req):
        if ted:
            assert source == "ted_public_procurement"
            assert req.url == "https://api.ted.europa.eu/v3/notices/search" and req.method == "POST"
            assert not req.params and "Authorization" not in req.headers
            assert req.body["query"].startswith("classification-cpv = 30000000 AND notice-type IN")
            assert req.body["scope"] == "ACTIVE" and req.body["limit"] == 10
            assert req.body["fields"] == ["publication-number", "publication-date", "notice-type"]
            calls.append(req.body)
            return HttpResponse(200, {}, "", {"totalNoticeCount": 1, "timedOut": False, "iterationNextToken": None, "notices": [
                {"publication-number": "33945-2017", "publication-date": "2017-01-26+01:00", "notice-type": "qu-sy",
                 "buyer-contact": "must-not-retain@example.invalid"}]}, requested_at=datetime.now(UTC).isoformat())
        assert source == "github_open_products"
        assert req.url == "https://api.github.com/search/repositories"
        assert req.method == "GET" and "Authorization" not in req.headers
        calls.append(req.params)
        return HttpResponse(200, {}, "", {"total_count": 1, "incomplete_results": False, "items": [
            {"id": 123, "full_name": "example/appointments", "private": False, "visibility": "public",
             "html_url": "https://github.com/example/appointments", "description": "Public project",
             "stargazers_count": 12, "forks_count": 3, "open_issues_count": 1,
             "updated_at": "2026-12-01T10:00:00Z"},
        ]}, requested_at=datetime.now(UTC).isoformat())

    monkeypatch.setattr(CanonicalHttpTransport, "execute", provider)
    surface = build_http_boot_surface()
    with TestClient(surface.http_app, base_url="https://testserver") as client:
        cta = client.post("/public-site/cta/start", json={
            "business_name": "Synthetic Public Market Owner", "industry": "services", "city": "Test",
            "goal": "growth", "selected_providers": [], "autonomy_mode": "advisor",
        })
        assert cta.status_code == 200, cta.text
        owner = cta.json()
        path = "/business-workspace/discovery/public-market-observations"
        body = {"query": "CPV 30000000" if ted else "appointment scheduling", "confirmed_public_query": True, **({"provider": "ted_public_procurement"} if ted else {})}
        headers = {"X-API-Key": owner["owner_session"]["api_key"], "X-Idempotency-Key": "public-observation-owner-1"}
        anonymous = client.post(path, json=body)
        assert anonymous.status_code in {401, 403}
        foreign = client.post(path, headers=headers, json={**body, "business_id": "foreign"})
        assert foreign.status_code == 422
        invalid = client.post(path, headers=headers, json={**body, "query": "user@example.invalid"})
        assert invalid.status_code == 422
        assert not calls
        result = client.post(path, headers=headers, json=body)
        assert result.status_code == 200, (result.text, failures, len(calls))
        actual = result.json()
        assert actual["status"] == "verified_observation", actual
        assert len(calls) == 1, actual
        assert support._shared_client is not None
        state_path = support._shared_client.state_store.db_path
        assert state_path == tmp_path / "runtime" / "market_intelligence" / "state.sqlite3"
        assert state_path.is_file()
        if ted:
            assert actual["provider"] == "ted_public_procurement"
            assert actual["records"][0]["title"] == "TED №33945-2017"
            assert actual["records"][0]["publication_date"] == "2017-01-26+01:00"
            assert actual["records"][0]["notice_type"] == "qu-sy"
            assert actual["summary"]["matching_public_notices"] == 1
            assert "must-not-retain" not in str(actual)
            assert actual["records"][0]["stars"] is None
        else:
            assert actual["records"][0]["title"] == "example/appointments"
            assert actual["records"][0]["stars"] == 12
        assert "not buyers" in actual["summary"]["interpretation"]
        assert actual["business_id"] == owner["business_id"]
        assert not actual["commercial_action_executed"] and not actual["ad_spend"]
        assert "telemetry_snapshot" not in actual
        replay = client.post(path, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json()["observation_id"] == actual["observation_id"], replay.text
        assert replay.json()["summary"]["observation_replayed"] is True
        assert replay.json()["summary"]["observed_at"] == actual["summary"]["observed_at"]
        assert replay.json()["records"] == actual["records"]
        assert len(calls) == 1
        changed = client.post(path, headers=headers, json={**body, "query": "CPV 31000000" if ted else "calendar application"})
        assert changed.status_code == 409 and len(calls) == 1

        candidates = "/business-workspace/discovery/public-market-candidates"
        qualification = {
            "query": body["query"], "observation_key": headers["X-Idempotency-Key"],
            "observation_id": actual["observation_id"], "source_url": actual["records"][0]["url"],
            "confirmed_research_candidate": True, "research_focus": "customer_need",
            **({"provider": body["provider"]} if ted else {}),
        }
        assert client.get(candidates, headers=headers).json()["candidates"] == []
        assert client.post(candidates, json=qualification).status_code in {401, 403}
        assert client.post(candidates, headers=headers, json={**qualification, "confirmed_research_candidate": False}).status_code == 422
        assert client.post(candidates, headers=headers, json={**qualification, "source_url": "https://github.com/other/product"}).status_code == 404
        assert client.post(candidates, headers=headers, json={**qualification, "observation_id": "forged"}).status_code == 404
        assert client.post(candidates, headers=headers, json={**qualification, "query": "CPV 31000000" if ted else "other topic"}).status_code == 404
        assert client.post(candidates, headers=headers, json={**qualification, "research_focus": "verified_demand"}).status_code == 422
        assert client.get(candidates, headers=headers).json()["candidates"] == []
        historical = {"evidence_id": actual["evidence_id"], "source_url": qualification["source_url"],
                      "research_focus": qualification["research_focus"], "confirmed_research_candidate": True}
        assert client.post(candidates, headers=headers, json=historical).status_code == 403
        from application.organization.registry import OrganizationRegistry
        from reliability.idempotency_store import InMemoryIdempotencyStore
        from tests.support.owner_access import owner_access

        store = surface.dependency_container.canonical_business_event_store()
        def verify_owner(account):
            tenant, business, actor = (account[k] for k in ("tenant_id", "business_id", "user_id"))
            OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
                tenant_id=tenant, business_id=business, organization_id=business, name="Synthetic verified market owner",
                idempotency_key="test-owner-" + business)
            owner_access(store, tenant, business, True, actor=actor)
        verify_owner(owner)
        from application.opportunity import OpportunityRegistry
        with monkeypatch.context() as narrow:
            def forbid_full_projection(*args, **kwargs):
                pytest.fail("one verified qualification must not project the full candidate catalog")
            narrow.setattr(OpportunityRegistry, "public_market_candidates", forbid_full_projection)
            saved = client.post(candidates, headers=headers, json=historical)
            assert saved.status_code == 200, saved.text
            assert client.post(candidates, headers=headers, json=qualification).json() == saved.json()
        assert client.post(candidates, headers=headers, json=historical).json() == saved.json()
        assert client.post(candidates, headers=headers, json={**historical, "evidence_id": "foreign"}).status_code == 404
        assert client.post(candidates, headers=headers, json={**historical, "source_url": "https://github.com/other/product"}).status_code == 404
        assert client.post(candidates, headers=headers, json={**historical, "observation_key": "must-not-use"}).status_code == 422
        from application.business_discovery import workspace as market_workspace

        class StaleClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(UTC) + timedelta(days=15)

        with monkeypatch.context() as stale:
            stale.setattr(market_workspace, "datetime", StaleClock)
            assert client.post(candidates, headers=headers, json=historical).status_code == 404
        owner_access(store, owner["tenant_id"], owner["business_id"], False, actor=owner["user_id"])
        assert client.post(candidates, headers=headers, json=historical).status_code == 403
        owner_access(store, owner["tenant_id"], owner["business_id"], True, actor=owner["user_id"])
        assert len(calls) == 1
        row = saved.json()
        assert row["opportunity"]["stage_key"] == "research_candidate"
        assert row["opportunity"]["source_kind"] == ("public_procurement_notice" if ted else "public_repository_activity")
        assert row["opportunity"]["expected_value_minor"] is None and row["opportunity"]["currency"] is None
        assert row["source"]["observation_id"] == actual["observation_id"]
        assert row["source"]["research_focus"] == "customer_need"
        if ted:
            assert row["source"]["publication_date"] == "2017-01-26+01:00" and row["source"]["provider"] == "ted_public_procurement"
        assert row["source"]["url"] == actual["records"][0]["url"]
        assert row["source"]["observed_at"] == actual["summary"]["observed_at"]
        repeated = client.post(candidates, headers=headers, json=qualification)
        assert repeated.json() == row, repeated.text
        assert client.get(candidates, headers=headers).json()["candidates"] == [row]
        other = client.post("/public-site/cta/start", json={
            "business_name": "Separate Synthetic Market Owner", "industry": "services", "city": "Test",
            "goal": "growth", "selected_providers": [], "autonomy_mode": "advisor",
        }).json()
        other_headers = {"X-API-Key": other["owner_session"]["api_key"]}
        assert client.get(candidates, headers=other_headers).json()["candidates"] == []
        assert client.post(candidates, headers=other_headers, json=qualification).status_code == 404
        verify_owner(other)
        assert client.post(candidates, headers=other_headers, json=historical).status_code == 404
        initial = row
        review = {"opportunity_id": row["opportunity"]["opportunity_id"], "expected_revision": row["revision"],
                  "review_decision": "prioritize", "confirmed_review": True}
        assert row["review"] is None
        assert client.post(candidates, json=review).status_code in {401, 403}
        assert client.post(candidates, headers=other_headers, json=review).status_code == 404
        assert client.post(candidates, headers=headers, json={**review, "confirmed_review": False}).status_code == 422
        assert client.post(candidates, headers=headers, json={**review, "review_decision": "verified_demand"}).status_code == 422
        assert client.post(candidates, headers=headers, json={**review, "expected_revision": "stale"}).status_code == 409
        assert client.get(candidates, headers=headers).json()["candidates"] == [initial]
        reviewed = client.post(candidates, headers=headers, json=review)
        assert reviewed.status_code == 200, reviewed.text
        priority = reviewed.json()
        assert priority["opportunity"]["stage_key"] == "research_prioritized"
        assert priority["source"] == initial["source"]
        assert priority["review"] == {"ingress": "public_market_owner_review", "expected_revision": initial["revision"],
                                      "review_decision": "prioritize", "observation_id": actual["observation_id"]}
        assert priority["revision"] != initial["revision"]
        assert client.post(candidates, headers=headers, json=review).json() == priority
        assert client.get(candidates, headers=headers).json()["candidates"] == [priority]
        observed_history = client.get("/business-workspace/acquisition/market-observations", headers=headers)
        assert observed_history.status_code == 200, observed_history.text
        history = observed_history.json()
        assert history["buyer_demand_verified"] is False and history["write_actions_enabled"] is False
        persisted = next(item for item in history["observations"] if item["evidence_id"] == actual["evidence_id"])
        assert persisted["summary"]["evidence_kind"] == ("public_procurement_notice" if ted else "public_repository_activity")
        assert persisted["observation_id"] == actual["observation_id"]
        if ted:
            assert persisted["notices"][0]["evidence"]["publication_date"] == "2017-01-26+01:00"
            assert history["opportunities"] == [] and "must-not-retain" not in str(history)
        assert client.post(candidates, headers=headers, json={**review, "review_decision": "archive"}).status_code == 409
        archive = {**review, "expected_revision": priority["revision"], "review_decision": "archive"}
        archived = client.post(candidates, headers=headers, json=archive)
        assert archived.status_code == 200, archived.text
        row = archived.json()
        assert row["opportunity"]["lifecycle_status"] == "archived"
        assert row["opportunity"]["expected_value_minor"] is None and row["opportunity"]["currency"] is None
        assert row["source"] == initial["source"]
        assert row["review"]["expected_revision"] == priority["revision"]
        assert row["review"]["review_decision"] == "archive"
        assert row["revision"] != priority["revision"]
        assert client.post(candidates, headers=headers, json=archive).json() == row
        assert client.post(candidates, headers=headers, json=review).status_code == 409
        assert client.get(candidates, headers=headers).json()["candidates"] == [row]
        assert client.post(candidates, headers=headers, json=qualification).json() == row
        assert client.get(candidates, headers=other_headers).json()["candidates"] == []
        assert len(calls) == 1

    # A fresh boot must restore the canonical opportunity, not browser state.
    with TestClient(build_http_boot_surface().http_app, base_url="https://testserver") as restarted:
        assert restarted.get(candidates, headers=headers).json()["candidates"] == [row]
        assert restarted.post(candidates, headers=headers, json=qualification).json() == row
        assert restarted.post(candidates, headers=headers, json=archive).json() == row
        assert restarted.post(candidates, headers=headers, json=review).status_code == 409
        assert len(calls) == 1
