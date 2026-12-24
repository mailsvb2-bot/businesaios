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


def role_grants(event_store: Any, *, tenant_id: str) -> dict[str, dict[tuple[str, str], bool]]:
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


def roles_for_user(event_store: Any, *, tenant_id: str = "default", user_id: str, business_id: str | None = None) -> set[str]:
    """Explicit scope for authorization; omitted scope is the legacy aggregate read model."""
    grants = role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {})
    scoped = business_id is not None and business_role_bindings_enabled()
    return {role for (role, scope), on in grants.items() if on and (not scoped or scope in ("", business_id))}


def business_role_bindings_enabled() -> bool:
    from config.env_flags import env_bool

    return env_bool("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", False)  # P5-5, default OFF


TENANT_OWNER_ROLES = frozenset({"owner", "admin"})


def role_bindings(event_store: Any, *, tenant_id: str, user_id: str) -> dict[str, set[str]]:
    """{business_id: roles} of the user's enabled business-scoped grants ("" = tenant-wide)."""
    out: dict[str, set[str]] = {}
    for (role, business), on in role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {}).items():
        if on:
            out.setdefault(business, set()).add(role)
    return out


def is_tenant_owner(event_store: Any, *, tenant_id: str, user_id: str, is_platform_admin: bool) -> bool:
    """P5-6: tenant-level views (legacy sales quarantine) are for tenant owners only: platform admin, a
    tenant-wide owner/admin grant, or the pre-RBAC owner identity (no role grants at all). Any staff grant
    without a tenant-wide owner/admin role is not an owner. Flag off -> unchanged (True)."""
    if not business_role_bindings_enabled() or is_platform_admin:
        return True
    granted = role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {})
    return any(on and not scope and role in TENANT_OWNER_ROLES for (role, scope), on in granted.items()) or not granted


def platform_admin(user_id: str) -> bool:
    from config.env_flags import env_csv

    return bool(user_id) and str(user_id) in set(env_csv("ADMIN_USER_IDS")) | set(env_csv("ADMIN_IDS"))


def tenant_owner(event_store: Any, *, tenant_id: str, user_id: str) -> bool:
    return is_tenant_owner(event_store, tenant_id=tenant_id, user_id=user_id, is_platform_admin=platform_admin(user_id))


def automation_actor(event_store: Any, *, tenant_id: str, business_id: str = "") -> str:
    """Whose current rights a scheduled job uses: the business owner, then a tenant owner, then the platform admin.

    Deterministic, and empty when nobody holds an owner role: the schedule then does nothing."""
    from config.env_flags import env_csv

    grants = role_grants(event_store, tenant_id=tenant_id)
    for role in ("owner", "admin"):
        for scope in (business_id, "") if business_id else ("",):
            if holders := sorted(user for user, held in grants.items() if held.get((role, scope))):
                return holders[0]
    return next(iter([*env_csv("ADMIN_USER_IDS"), *env_csv("ADMIN_IDS")]), "")


def allowed_businesses(event_store: Any, *, tenant_id: str, user_id: str, is_platform_admin: bool,
                       active: dict[str, str]) -> dict[str, str]:
    """P5-5 membership over the one RBAC source (admin_role_set), no second registry.

    Tenant owners keep every active business. Scoped staff see their current grants only.
    No grant history preserves the pre-P5 owner; revoked grants never restore legacy access."""
    if not business_role_bindings_enabled() or is_platform_admin:
        return dict(active)
    grants = role_grants(event_store, tenant_id=tenant_id).get(str(user_id), {})
    tenant_wide = {role for (role, scope), on in grants.items() if on and not scope}
    scoped = {scope for (_, scope), on in grants.items() if on and scope}
    if tenant_wide & TENANT_OWNER_ROLES or not grants or tenant_wide and not scoped:
        return dict(active)
    return {bid: name for bid, name in active.items() if bid in scoped}


def perms_for_user(event_store: Any, *, tenant_id: str = "default", user_id: str) -> set[str]:
    return set(team_perms_snapshot(event_store, tenant_id=tenant_id).get(str(user_id), ()))


def team_roles_snapshot(event_store: Any, *, tenant_id: str = "default") -> dict[str, list[str]]:
    """Return {user_id: [roles...]} for all users with any role."""
    return {uid: sorted({role for (role, _), on in m.items() if on}) for uid, m in role_grants(event_store, tenant_id=tenant_id).items()}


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


def team_cards(event_store: Any, *, tenant_id: str, business_id: str = "") -> dict[str, Any]:
    """P1-27: staff cards (roles, extra permissions, effective permissions) for the web, read-only."""
    from core.users.roles import GRANTABLE_ROLES, PERMISSIONS, effective_role, permissions_for

    roles = (team_roles_snapshot(event_store, tenant_id=tenant_id) if not business_id else {
        uid: sorted({role for (role, scope), on in grants.items() if on and scope == business_id})
        for uid, grants in role_grants(event_store, tenant_id=tenant_id).items()
        if any(scope == business_id for _, scope in grants)})
    perms = {} if business_id else team_perms_snapshot(event_store, tenant_id=tenant_id)
    staff = [{"user_id": uid, "roles": list(roles.get(uid, ())), "extra_permissions": list(perms.get(uid, ())),
              "effective_role": effective_role(is_platform_admin=False, roles=roles.get(uid, ())),
              "permissions": sorted(permissions_for(is_platform_admin=False, roles=roles.get(uid, ())) | set(perms.get(uid, ())))}
             for uid in sorted(set(roles) | set(perms))]
    return {"staff": staff, "grantable_roles": sorted(GRANTABLE_ROLES - ({"marketing", "admin"} if business_id else {"marketing"})), "permissions": sorted(PERMISSIONS)}


def account_consolidation_preview(event_store: Any, *, tenant_id: str, business_id: str,
                                  source_user_id: str, target_user_id: str) -> dict[str, Any]:
    """Read-only scoped IAM impact, never proof of personhood or merge permission."""
    import json
    from hashlib import sha256

    source, target = source_user_id, target_user_id
    if not tenant_id or not business_id or any(
        not isinstance(uid, str) or not uid.isascii() or not uid.isdecimal()
        or uid.startswith("0") or len(uid) > 20 for uid in (source, target)
    ) or source == target:
        raise ValueError("invalid_account_pair")
    if event_store is None or not business_role_bindings_enabled():
        raise ValueError("scoped_identity_authority_unavailable")
    grants = role_grants(event_store, tenant_id=tenant_id)
    # No existence oracle about foreign businesses: both accounts must have
    # a current, explicit grant here. Legacy unscoped owner defaults do not count.
    local = [{role for (role, scope), on in grants.get(uid, {}).items()
              if on and scope == business_id} for uid in (source, target)]
    if not all(local):
        raise KeyError("account_pair_not_found")
    blockers = ["ownership_not_verified", "platform_account_merge_authority_missing"]
    # Extra permissions are tenant-wide in the current IAM. Never imply that
    # they or any outside-business grants can be carried into this workspace.
    if any(on and scope != business_id for uid in (source, target)
           for (_, scope), on in grants.get(uid, {}).items()) or any(
        perms_for_user(event_store, tenant_id=tenant_id, user_id=uid) or platform_admin(uid)
        for uid in (source, target)
    ):
        blockers.append("nonlocal_access_requires_platform_review")
    expansion = sorted(local[0] - local[1])
    if expansion:
        blockers.append("access_expansion_requires_review")
    snapshot = {"source_user_id": source, "target_user_id": target,
                "source_roles": sorted(local[0]), "target_roles": sorted(local[1]),
                "proposed_role_expansion": expansion, "blockers": blockers,
                "can_apply": False, "read_only": True}
    # A revoke/re-grant must not resurrect old consent even if roles match again.
    revisions = [(kind, ev.get("event_id"), ev.get("payload"))
                 for kind in ("admin_role_set", "admin_perm_set") for ev in _iter(event_store, tenant_id=tenant_id, event_type=kind)
                 if str((ev.get("payload") or {}).get("target_user_id") or "") in (source, target)]
    fingerprint = sha256(json.dumps([tenant_id, business_id, snapshot, revisions],
                                   sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {**snapshot, "preview_fingerprint": fingerprint}

def account_review_records(event_store: Any, *, tenant_id: str, business_id: str, review_id: str, now_ms: int, participant_id: str | None = None):
    from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW

    rows = [ev for ev in _iter(event_store, tenant_id=tenant_id, event_type=ACCOUNT_CONSOLIDATION_REVIEW)
            if ev.get("source") == "account_consolidation_review" and (ev.get("payload") or {}).get("business_id") == business_id
            and ev["payload"].get("review_id") == review_id]
    requests = [ev for ev in rows if ev["payload"].get("step") == "requested"]
    if not requests:
        raise KeyError("account_review_not_found")
    requests.sort(key=lambda ev: ev["timestamp_ms"])
    request = requests[0]["payload"]
    keys = ("source_user_id", "target_user_id", "preview_fingerprint")
    if any(ev["user_id"] != requests[0]["user_id"] or any(ev["payload"].get(key) != request[key] for key in keys) for ev in requests):
        raise ValueError("account_review_conflict")
    pair = {request["source_user_id"], request["target_user_id"]}
    if participant_id is not None and participant_id not in pair:
        raise KeyError("account_review_not_found")
    try:
        plan = account_consolidation_preview(event_store, tenant_id=tenant_id, business_id=business_id,
            source_user_id=request["source_user_id"], target_user_id=request["target_user_id"])
    except KeyError as exc:
        raise ValueError("account_review_stale") from exc
    valid = request["preview_fingerprint"] == plan["preview_fingerprint"] and requests[0]["timestamp_ms"] <= now_ms < request["expires_at_ms"]
    attestations = [ev for ev in rows if ev["payload"].get("preview_fingerprint") == request["preview_fingerprint"]
                    and ev.get("user_id") in pair and requests[0]["timestamp_ms"] <= ev["timestamp_ms"] < request["expires_at_ms"]]
    withdrawn = sorted({ev["user_id"] for ev in attestations if ev["payload"].get("step") == "withdrawn"})
    valid = valid and not withdrawn
    confirmed = sorted({ev["user_id"] for ev in attestations if valid and ev["payload"].get("step") == "confirmed"})
    return {**plan, "review_id": review_id, "expires_at_ms": request["expires_at_ms"], "review_valid": valid, "requested_by": requests[0]["user_id"],
            "confirmed_account_ids": confirmed, "withdrawn_account_ids": withdrawn, "both_accounts_confirmed": len(confirmed) == 2,
            # Proof of account control is not proof of one human or authority to merge.
            "can_apply": False}


def account_review_business(event_store, *, tenant_id: str, review_id: str) -> str:
    """Resolve an opaque code in this tenant only; collisions fail closed."""
    from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW

    scopes = {ev["payload"]["business_id"] for ev in _iter(event_store, tenant_id=tenant_id, event_type=ACCOUNT_CONSOLIDATION_REVIEW)
              if ev.get("source") == "account_consolidation_review" and (ev.get("payload") or {}).get("step") == "requested"
              and ev["payload"].get("review_id") == review_id and ev["payload"].get("business_id")}
    if len(scopes) != 1:
        raise KeyError("account_review_not_found")
    return scopes.pop()


def account_merge_record(event_store: Any, *, tenant_id: str, review_id: str) -> dict[str, Any]:
    """The approved merge plan and whether it is finished; {} when no merge was started."""
    from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW

    rows = [ev["payload"] for ev in _iter(event_store, tenant_id=tenant_id, event_type=ACCOUNT_CONSOLIDATION_REVIEW)
            if (ev.get("payload") or {}).get("review_id") == review_id]
    started = next((p for p in rows if p.get("step") == "merge_started"), None)
    return {**started, "merged": any(p.get("step") == "merged" for p in rows)} if started else {}
