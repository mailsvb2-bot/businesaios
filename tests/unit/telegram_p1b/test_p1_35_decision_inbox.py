"""P1-35: «Требуют моего решения» over the existing approvals API (read cards; decide via /decide)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from adapters.api.fastapi import control_plane_routes
from entrypoints.api.approval_route_support import owner_decision_card, owner_decision_inbox
from tests.unit.adapters.test_control_plane_routes_coverage_wave5 import (
    FakePrincipal,
    FakeRequest,
    FakeRequestContext,
    _build_router,
)


def _row(aid, *, business="biz-1", status="requested", category="budget_change", cost=150000, approvers=1, expires="2026-11-20T10:00:00+00:00", action="ads.budget_change", payload=None):
    resume = {"business_id": business, "provider_key": "vk_ads", "payload": payload or {}} if business is not None else {}
    return {"approval_id": aid, "status": status, "action_name": action, "reason": "Поднять дневной бюджет", "requested_by": "decision-core",
            "min_distinct_approvers": approvers, "created_at": "2026-11-18T10:00:00+00:00", "expires_at": expires,
            "metadata": {"action_name": action, "approval_resume_context": resume,
                         "impact_summary": {"category": category, "cost_minor": cost, "outbound_count": 0}}}


def test_card_shows_recipient_action_cost_risk_deadline():
    card = owner_decision_card(_row("a1", category="outbound", cost=0, action="provider.telegram.message_send", payload={"recipient": "@client"}))
    assert card["recipient"] == "@client" and card["risk"] == "medium" and card["is_message_send"] is True
    big = owner_decision_card(_row("a2"))
    assert big["cost_minor"] == 150000 and big["risk"] == "high" and big["expires_at"].startswith("2026-11-20")
    assert owner_decision_card(_row("a3", category="internal_write", approvers=2))["risk"] == "high"  # dual control


def test_inbox_is_business_scoped_and_open_only():
    payload = {"records": [_row("own"), _row("tenant-wide", business=None), _row("foreign", business="biz-2"),
                           _row("done", status="approved"), _row("soon", expires="2026-11-19T00:00:00+00:00")]}
    view = owner_decision_inbox(payload, business_id="biz-1")
    assert [c["approval_id"] for c in view["cards"]] == ["soon", "own"]
    assert [c["approval_id"] for c in owner_decision_inbox(payload, business_id="")["cards"]] == ["tenant-wide"]
    assert view["decide_endpoint"] == "/control-plane/approvals/{approval_id}/decide"


class Approvals:
    def __init__(self):
        self.calls = []

    def list_open(self, **kw):
        self.calls.append(kw)
        rows = [{**row, "tenant_id": tenant} for row, tenant in (
            (_row("own"), "tenant-demo"), (_row("foreign", business="biz-2"), "tenant-demo"),
            (_row("unbound", business=None), "tenant-demo"), (_row("other-tenant"), "other-tenant"),
        )]
        scope = kw.get("record_scope")
        return {"records": [row for row in rows if scope is None or scope(row)]}


@pytest.mark.asyncio
async def test_route_is_flagged_guarded_and_uses_principal_business(monkeypatch):
    approvals = Approvals()
    router, security = _build_router(monkeypatch, approval_handlers=approvals)
    principal = FakePrincipal()
    principal.metadata = {"business_id": "biz-1"}
    monkeypatch.setattr(control_plane_routes, "authorize_request", lambda **_: (FakeRequestContext(), principal))
    route = next(r for r in router.routes if getattr(r, "path", "") == "/control-plane/approvals/owner-inbox")
    monkeypatch.delenv("BAI_WEB_DECISION_INBOX_ENABLED", raising=False)
    with pytest.raises(HTTPException) as off:
        await route.endpoint(FakeRequest(), business_id="biz-2")
    assert off.value.status_code == 404
    monkeypatch.setenv("BAI_WEB_DECISION_INBOX_ENABLED", "1")
    view = await route.endpoint(FakeRequest(), business_id="biz-2")  # attacker-chosen id is ignored
    assert [c["approval_id"] for c in view["cards"]] == ["own"]
    args = approvals.calls[-1]
    scope = args["record_scope"]
    assert {key: value for key, value in args.items() if key != "record_scope"} == {"tenant_id": "tenant-demo", "subject_type": "action_execution"}
    assert scope({**_row("own"), "tenant_id": "tenant-demo"})
    assert not scope({**_row("foreign", business="biz-2"), "tenant_id": "tenant-demo"})
    assert not scope({**_row("unbound", business=None), "tenant_id": "tenant-demo"})
    assert not scope({**_row("foreign-tenant"), "tenant_id": "other-tenant"})
    assert any(c.get("action_name") == "api.control_plane.approvals.owner_inbox" for c in security.calls)
