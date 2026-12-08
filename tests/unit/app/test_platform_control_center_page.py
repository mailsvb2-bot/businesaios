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
