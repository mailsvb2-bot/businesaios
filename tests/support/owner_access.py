"""Canonical synthetic role fact shared by isolated integration and browser fixtures."""
from __future__ import annotations


def owner_access(store, tenant, business, enabled, actor="owner-a"):
    store.append_event({"tenant_id": tenant, "user_id": "workspace-admin", "event_type": "admin_role_set",
                        "payload": {"tenant_id": tenant, "target_user_id": actor, "business_id": business,
                                    "role": "owner", "enabled": enabled}})
