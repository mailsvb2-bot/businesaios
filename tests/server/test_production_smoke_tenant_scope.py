from scripts.server import smoke_flow


def test_production_smoke_uses_tenant_scoped_control_plane(monkeypatch):
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", "test-service-key")
    monkeypatch.setenv("SMOKE_TENANT_ID", "tenant-live")
    monkeypatch.setenv("SMOKE_BASE_URL", "https://api.example.test")
    monkeypatch.setenv("EXPECTED_SHA", "a" * 40)
    monkeypatch.setenv("BUSINESAIOS_DEPLOY_ROOT", "/not-production")
    monkeypatch.setattr(smoke_flow, "run_isolated_candidate", lambda *args: None)
    calls = []

    def fake_fetch(url, *, method, headers, payload, timeout, follow_redirects):
        calls.append((url, method, dict(headers)))
        if url.endswith("/health"):
            return 200, {"status": "ok"}
        if url.endswith("/readyz"):
            return 200, {"status": "ready"}
        if url.endswith("/control-plane/admin/tenant-policy/tenant-live"):
            return 200, {"tenant_id": "tenant-live", "policy": {}}
        if url.endswith("/control-plane/audit/actions?limit=0"):
            return 200, {"kind": "action_audit", "records": []}
        raise AssertionError(f"unexpected smoke endpoint: {url}")

    monkeypatch.setattr(smoke_flow, "fetch_json", fake_fetch)
    result = smoke_flow.run_smoke_flow()
    assert result["tenant_id"] == "tenant-live"
    assert any("/tenant-policy/tenant-live" in url for url, _, _ in calls)
    assert not any("/admin/tenants" in url for url, _, _ in calls)
    assert all(method == "GET" and headers["x-tenant-id"] == "tenant-live" for _, method, headers in calls)
    assert result["candidate_mode"] == "isolated_sqlite" and result["public_mode"] == "read_only"
