"""Admin roles & permissions (event-sourced read models).

This module is READ-ONLY.

Strict tenant contract:
- every read must pass tenant_id explicitly to the event store
- no silent defaults inside iter_events
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

ROLE_ADMIN = "admin"
ROLE_MARKETING = "marketing"

def _iter(event_store: Any, *, tenant_id: str, event_type: str) -> Iterable[dict[str, Any]]:
    if event_store is None or not hasattr(event_store, "iter_events"):
        return []
    return event_store.iter_events(tenant_id=str(tenant_id), start_ms=0, end_ms=None, event_type=str(event_type))


def _role_grants(event_store: Any, *, tenant_id: str) -> dict[str, dict[tuple[str, str], bool]]:
    """{user: {(role, business_id or ""): enabled}} — last grant per (role, scope) wins.

    P5-5: ``business_id`` on admin_role_set (admin_set_role@v1) binds the role to ONE business;
    without it the grant is tenant-wide (the pre-P5 contract, unchanged)."""
    out: dict[str, dict[tuple[str, str], bool]] = {}
    for ev in _iter(event_store, tenant_id=tenant_id, event_type="admin_role_set"):
        p = ev.get("payload") or {}
        uid, role = str(p.get("target_user_id") or "").strip(), str(p.get("role") or "").strip()
        if uid and role:
            out.setdefault(uid, {})[(role, str(p.get("business_id") or "").strip())] = bool(p.get("enabled", True))
    return out


def roles_for_user(event_store: Any, *, tenant_id: str = "default", user_id: str) -> set[str]:
    """Roles enabled in any scope (what the user may do); WHERE is decided by allowed_businesses()."""
    grants = _role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {})
    return {role for (role, _), on in grants.items() if on}


def business_role_bindings_enabled() -> bool:
    from config.env_flags import env_bool

    return env_bool("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", False)  # P5-5, default OFF


TENANT_OWNER_ROLES = frozenset({"owner", "admin"})


def role_bindings(event_store: Any, *, tenant_id: str, user_id: str) -> dict[str, set[str]]:
    """{business_id: roles} of the user's enabled business-scoped grants ("" = tenant-wide)."""
    out: dict[str, set[str]] = {}
    for (role, business), on in _role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {}).items():
        if on:
            out.setdefault(business, set()).add(role)
    return out


def is_tenant_owner(event_store: Any, *, tenant_id: str, user_id: str, is_platform_admin: bool) -> bool:
    """P5-6: tenant-level views (legacy sales quarantine) are for tenant owners only: platform admin, a
    tenant-wide owner/admin grant, or the pre-RBAC owner identity (no role grants at all). Any staff grant
    without a tenant-wide owner/admin role is not an owner. Flag off -> unchanged (True)."""
    if not business_role_bindings_enabled() or is_platform_admin:
        return True
    bindings = role_bindings(event_store, tenant_id=tenant_id, user_id=user_id)
    granted = _role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {})
    return bool(bindings.get("", set()) & TENANT_OWNER_ROLES) or not granted


def platform_admin(user_id: str) -> bool:
    from config.env_flags import env_csv

    return bool(user_id) and str(user_id) in set(env_csv("ADMIN_USER_IDS")) | set(env_csv("ADMIN_IDS"))


def tenant_owner(event_store: Any, *, tenant_id: str, user_id: str) -> bool:
    return is_tenant_owner(event_store, tenant_id=tenant_id, user_id=user_id, is_platform_admin=platform_admin(user_id))


def allowed_businesses(event_store: Any, *, tenant_id: str, user_id: str, is_platform_admin: bool,
                       active: dict[str, str]) -> dict[str, str]:
    """P5-5 membership over the one RBAC source (admin_role_set), no second registry.

    Tenant owners (platform admin, tenant-wide owner/admin grant) keep every active business. A member
    with business-scoped bindings sees only those businesses. Without scoped bindings the pre-P5
    contract holds (tenant-wide). Flag off -> unchanged."""
    if not business_role_bindings_enabled() or is_platform_admin:
        return dict(active)
    bindings = role_bindings(event_store, tenant_id=tenant_id, user_id=user_id)
    tenant_wide = bindings.pop("", set())
    if tenant_wide & TENANT_OWNER_ROLES or not bindings:
        return dict(active)
    return {bid: name for bid, name in active.items() if bid in bindings}


def perms_for_user(event_store: Any, *, tenant_id: str = "default", user_id: str) -> set[str]:
    user_id = str(user_id)
    perms: dict[str, bool] = {}
    for ev in _iter(event_store, tenant_id=tenant_id, event_type="admin_perm_set"):
        p = ev.get("payload") or {}
        if str(p.get("target_user_id") or "") != user_id:
            continue
        perm = str(p.get("perm") or "").strip()
        if not perm:
            continue
        enabled = bool(p.get("enabled", True))
        perms[perm] = enabled
    return {x for x, on in perms.items() if on}


def team_roles_snapshot(event_store: Any, *, tenant_id: str = "default") -> dict[str, list[str]]:
    """Return {user_id: [roles...]} for all users with any role."""
    return {uid: sorted({role for (role, _), on in m.items() if on}) for uid, m in _role_grants(event_store, tenant_id=tenant_id).items()}


def team_perms_snapshot(event_store: Any, *, tenant_id: str = "default") -> dict[str, list[str]]:
    by_user: dict[str, dict[str, bool]] = {}
    for ev in _iter(event_store, tenant_id=tenant_id, event_type="admin_perm_set"):
        p = ev.get("payload") or {}
        uid = str(p.get("target_user_id") or "").strip()
        perm = str(p.get("perm") or "").strip()
        if not uid or not perm:
            continue
        enabled = bool(p.get("enabled", True))
        by_user.setdefault(uid, {})[perm] = enabled
    out: dict[str, list[str]] = {}
    for uid, m in by_user.items():
        out[uid] = sorted([r for r, on in m.items() if on])
    return out


def team_cards(event_store: Any, *, tenant_id: str) -> dict[str, Any]:
    """P1-27: staff cards (roles, extra permissions, effective permissions) for the web, read-only."""
    from core.users.roles import GRANTABLE_ROLES, PERMISSIONS, effective_role, permissions_for

    roles = team_roles_snapshot(event_store, tenant_id=tenant_id) if event_store is not None else {}
    perms = team_perms_snapshot(event_store, tenant_id=tenant_id) if event_store is not None else {}
    staff = [{"user_id": uid, "roles": list(roles.get(uid, ())), "extra_permissions": list(perms.get(uid, ())),
              "effective_role": effective_role(is_platform_admin=False, roles=roles.get(uid, ())),
              "permissions": sorted(permissions_for(is_platform_admin=False, roles=roles.get(uid, ())) | set(perms.get(uid, ())))}
             for uid in sorted(set(roles) | set(perms))]
    return {"staff": staff, "grantable_roles": sorted(GRANTABLE_ROLES - {"marketing"}), "permissions": sorted(PERMISSIONS)}
