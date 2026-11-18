"""Stand finding: the recipient ID supplied through «Указать» (update_access -> rotate) reached the vault and
webhooks were accepted, but the P3 checklist kept saying «Заполните ID получателя» — rotation never bound new fields."""
from __future__ import annotations

from runtime.business_autonomy.provider_webhook_runtime import webhook_recipient_checklist
from tests.unit.application.test_provider_runtime_ops_wave230 import ProviderCredentialSubmission, _service


def _row(service, tenant, business, key):
    status = service.activation_store.get(tenant_id=tenant, business_id=business, provider_key=key)
    provider = service.provider_registry.get(key)
    return {"provider_key": key, "connected": status.connected,
            "secret_fields": [{"secret_name": f.secret_name, "field_key": f.field_key, "label": f.label} for f in provider.secret_fields],
            "bound_secret_fields": [f.field_key for f in provider.secret_fields
                                    if any(str(n).endswith(f".{f.secret_name}") for n in status.secret_fields_bound)]}


def test_recipient_id_added_by_rotation_is_bound_and_clears_the_checklist(tmp_path):
    service = _service(tmp_path)
    service.activate_provider(ProviderCredentialSubmission(
        tenant_id="tenant-a", business_id="vk-a", provider_key="vk_messaging", ownership_key="owner:vk-a", requested_by="owner",
        external_ref="vk-community", secrets={"access_token": "t", "webhook_secret": "vk-secret-0123456789"}, metadata={"probe_mode": "dry_run"}))
    before = webhook_recipient_checklist([_row(service, "tenant-a", "vk-a", "vk_messaging")])
    assert before[0]["webhooks_accepted"] is False
    rotated = service.rotate_provider_secrets(tenant_id="tenant-a", business_id="vk-a", provider_key="vk_messaging",
                                              secrets={"group_id": "123456"}, requested_by="owner")
    assert rotated.connected is True
    assert "messaging.vk.group_id" in rotated.secret_fields_bound
    assert {"messaging.vk.access_token", "messaging.vk.webhook_secret"} <= set(rotated.secret_fields_bound)
    after = webhook_recipient_checklist([_row(service, "tenant-a", "vk-a", "vk_messaging")])
    assert after[0]["webhooks_accepted"] is True
