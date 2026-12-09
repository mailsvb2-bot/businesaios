from app.web.pages.platform_control_center import PlatformControlCenterPage


def test_platform_control_center_page_builds_expected_actions() -> None:
    page = PlatformControlCenterPage()
    payload = page.build({'tenant_id': 'tenant-demo', 'business_id': 'biz-1', 'summary_cards': [{'title': 'x', 'value': 1}]})
    body = payload['payload']
    assert body['tenant_id'] == 'tenant-demo'
    assert body['actions']['overview_endpoint'] == '/control-plane/admin/platform-overview'
    assert body['ui_schema']['primary_buttons']


def test_native_diagnostics_are_visible_in_existing_summary_cards():
    body = PlatformControlCenterPage().build({'tenant_id': 'tenant-demo', 'native_analytics': {'status': 'native_failed', 'checks': {'price': True, 'trend': False}}})['payload']
    assert body['native_analytics']['status'] == 'native_failed'
    assert [(row['title'], row['value']) for row in body['summary_cards']] == [('UIII / price', 'OK'), ('UIII / trend', 'FAIL')]


def test_engineering_and_native_evidence_share_one_control_center(tmp_path, monkeypatch):
    from application.admin.platform_control_center_service import PlatformControlCenterService
    from runtime import platform
    from runtime.business_autonomy.platform_admin_snapshot_store import FilePlatformAdminSnapshotStore
    from runtime.business_autonomy.sqlite_distributed_state import SQLiteDistributedDocumentStore, SQLiteStateDatabase

    repo = tmp_path / "repo"
    repo.mkdir()
    block = repo / "engine"
    block.mkdir()
    (block / "owner.py").write_text("x = 1\n" * 710, encoding="utf-8")
    store = FilePlatformAdminSnapshotStore(SQLiteDistributedDocumentStore(SQLiteStateDatabase(tmp_path / "state.db")))
    service = PlatformControlCenterService(repo_root=repo, snapshot_store=store)
    calls = []

    def native_diagnostics():
        calls.append(True)
        return {"status": "native_failed", "native_enabled": True, "checks": {"price": True, "trend": False}}

    monkeypatch.setattr(platform, "diagnostics", native_diagnostics)
    overview = service.build_overview(tenant_id="tenant-demo", business_id="biz-demo")
    body = PlatformControlCenterPage().build(overview)["payload"]
    assert calls == [True]
    assert overview["graphs"]["source"] == "representative_scan"
    assert overview["risk_rows"][0]["file_path"] == "engine/owner.py"
    assert body["engineering_evidence"]["status"] == "unavailable"
    assert body["native_analytics"] == overview["native_analytics"]
    assert body["snapshot_capture_available"] is True
    assert any(row["action"] == "capture_snapshot" for row in body["ui_schema"]["primary_buttons"] if "action" in row)
    assert any(row["title"] == "UIII / trend" and row["value"] == "FAIL" for row in body["summary_cards"])
    assert body["canon_status"]["production_ready"] is False
