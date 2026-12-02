from __future__ import annotations

from typing import Any

from core.admin.read_models.pricing_support import iter_pricing_events, resolve_now_ms

# Current governed-pricing facts plus legacy compatibility.
_REQUESTED = ("admin_pricing_change_requested", "pricing_change_requested")
_APPLIED = ("admin_pricing_change_applied", "pricing_change_applied")
_REJECTED = ("admin_pricing_change_rejected", "pricing_change_rejected")


def _request_ids(event_store: Any, *, tenant_id: str,
                 event_types: tuple[str, ...], end_ms: int) -> set[str]:
    ids: set[str] = set()
    for event_type in event_types:
        try:
            for event in iter_pricing_events(
                event_store, tenant_id=tenant_id, event_type=event_type, end_ms=end_ms
            ):
                request_id = str((event.get("payload") or {}).get("request_id") or "").strip()
                if request_id:
                    ids.add(request_id)
        except Exception:
            continue
    return ids


def pricing_change_requests(event_store: Any, *, tenant_id: str = "default",
                            limit: int = 20, now_ms: int | None = None) -> list[dict[str, Any]]:
    """Last canonical or legacy pricing change requests and lifecycle status."""
    if event_store is None or not hasattr(event_store, "iter_events"):
        return []
    end_ms = resolve_now_ms(now_ms=now_ms)
    applied = _request_ids(event_store, tenant_id=str(tenant_id),
                           event_types=_APPLIED, end_ms=end_ms)
    rejected = _request_ids(event_store, tenant_id=str(tenant_id),
                            event_types=_REJECTED, end_ms=end_ms)
    requests: dict[str, dict[str, Any]] = {}
    try:
        for event_type in _REQUESTED:
            for event in iter_pricing_events(event_store, tenant_id=str(tenant_id),
                                             event_type=event_type, end_ms=end_ms):
                payload = event.get("payload") or {}
                request_id = str(payload.get("request_id") or "").strip()
                if not request_id or request_id in requests:
                    continue
                requests[request_id] = {
                    "request_id": request_id,
                    "plan_id": int(payload.get("plan_id") or 0),
                    "new_price": int(payload.get("new_price") or 0),
                    "product_id": str(payload.get("product_id") or "").strip(),
                    "business_id": str(payload.get("business_id") or "").strip(),
                    "suggested_pricing_version": str(payload.get("suggested_pricing_version") or "").strip(),
                    "reason": str(payload.get("reason") or "").strip(),
                    "requested_by": str(payload.get("requested_by") or event.get("user_id") or "").strip(),
                    "timestamp_ms": int(event.get("timestamp_ms") or 0),
                }
    except (TypeError, ValueError, AttributeError, RuntimeError):
        return []
    out: list[dict[str, Any]] = []
    for row in sorted(requests.values(), key=lambda r: r["timestamp_ms"], reverse=True):
        request_id = row["request_id"]
        row["status"] = "applied" if request_id in applied else (
            "rejected" if request_id in rejected else "pending"
        )
        out.append(row)
        if len(out) >= int(limit):
            break
    return out


def _scoped(payload: dict[str, Any], *, business_id: str | None, product_id: str | None) -> bool:
    biz, prod = str(payload.get("business_id") or "").strip(), str(payload.get("product_id") or "").strip()
    return (not business_id or not biz or biz == business_id) and (not product_id or not prod or prod == product_id)


def pricing_change_history(event_store: Any, *, tenant_id: str, business_id: str | None = None,
                           product_id: str | None = None, limit: int = 20, now_ms: int | None = None) -> list[dict[str, Any]]:
    """P1-29: tariff change history - versions, approvals and authors - from the governed pricing facts.

    Newest first; scoped to the business/product when given. Read-only.
    """
    if event_store is None or not hasattr(event_store, "iter_events") or not str(tenant_id or "").strip():
        return []
    end_ms = resolve_now_ms(now_ms=now_ms)
    rows: dict[str, dict[str, Any]] = {}

    def events(types: tuple[str, ...]):
        for event_type in types:
            try:
                yield from iter_pricing_events(event_store, tenant_id=str(tenant_id), event_type=event_type, end_ms=end_ms)
            except Exception:  # noqa: BLE001 - a broken legacy stream must not hide the others
                continue

    for ev in events(_REQUESTED):
        p = ev.get("payload") or {}
        rid = str(p.get("request_id") or "").strip()
        if not rid or rid in rows or not _scoped(p, business_id=business_id, product_id=product_id):
            continue
        rows[rid] = {"request_id": rid, "plan_id": int(p.get("plan_id") or 0), "new_price": int(p.get("new_price") or 0),
                     "old_price": None, "product_id": str(p.get("product_id") or ""),
                     "requested_by": str(p.get("requested_by") or ev.get("user_id") or ""),
                     "requested_at_ms": int(ev.get("timestamp_ms") or 0), "reason": str(p.get("reason") or ""),
                     "suggested_version": str(p.get("suggested_pricing_version") or ""), "status": "pending",
                     "version": "", "catalog_revision": "", "decided_by": "", "decided_at_ms": None}
    for status, types in (("applied", _APPLIED), ("rejected", _REJECTED)):
        for ev in events(types):
            p = ev.get("payload") or {}
            row = rows.get(str(p.get("request_id") or "").strip())
            if row is None or row["status"] != "pending":
                continue
            row.update(status=status, decided_by=str(ev.get("user_id") or p.get("rejected_by") or ""),
                       decided_at_ms=int(ev.get("timestamp_ms") or 0))
            if status == "applied":
                row.update(version=str(p.get("pricing_version") or ""), catalog_revision=str(p.get("catalog_revision_after") or ""),
                           old_price=p.get("old_price") if type(p.get("old_price")) is int else None)
            elif p.get("reason"):
                row["reason"] = str(p.get("reason"))
    ordered = sorted(rows.values(), key=lambda r: (r["decided_at_ms"] or r["requested_at_ms"], r["request_id"]), reverse=True)
    return ordered[:max(1, int(limit))]


def render_pricing_history(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "🧾 История тарифов\n\nИзменений цен по этому продукту пока не было."
    titles = {"applied": "✅ применено", "rejected": "❌ отклонено", "pending": "🕒 ждёт подтверждения"}
    lines = ["🧾 История тарифов (последние изменения)\n"]
    for r in rows[:10]:
        price = f"{r['old_price']} → {r['new_price']} ₽" if r["old_price"] is not None else f"→ {r['new_price']} ₽"
        lines.append(f"• Тариф #{r['plan_id']}: {price} — {titles.get(r['status'], r['status'])}")
        lines.append(f"  автор: {r['requested_by'] or '—'}" + (f", решение: {r['decided_by']}" if r["decided_by"] else "")
                     + (f", версия: {r['version']}" if r["version"] else ""))
    return "\n".join(lines)
