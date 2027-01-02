from __future__ import annotations

from dataclasses import asdict
from time import time

from fastapi import APIRouter, HTTPException, Request

from adapters.api.fastapi.router_support import business_owner_scope
from application.business_flows import publications as pb
from application.organization.projector import active_businesses, durable_experiment_owner
from application.organization.registry import business_timezone


def register_publication_calendar(*, router: APIRouter, auth_bundle, event_store) -> None:
    @router.get("/business-workspace/publications", tags=["business-workspace"])
    def calendar(request: Request, page: int = 0, publication_id: str | None = None) -> dict:
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        actor = str(principal.actor_id or principal.subject or "")
        if not actor or not 0 <= page <= 10000:
            raise HTTPException(422, "calendar_request_invalid")
        if business not in active_businesses(event_store, tenant_id=tenant) or not pb.can_manage(event_store, tenant_id=tenant, business_id=business, actor=actor):
            raise HTTPException(403, "publication_business_access_denied")
        rows = pb.replay(pb.facts(event_store,tenant,business))
        ordered = pb.ordered(rows)
        if publication_id is not None:
            if publication_id not in rows:
                raise HTTPException(404, "publication_not_found")
            page = next(index for index, row in enumerate(ordered) if row.pub_id == publication_id) // 20
        return {"tenant_id": tenant, "business_id": business, "actor_id": actor, "business_timezone": business_timezone(event_store, tenant_id=tenant, business_id=business),
                "page": page, "publications": [asdict(row) for row in ordered[page * 20:(page + 1) * 20]], "has_next": len(rows) > (page + 1) * 20,
                "due": len(pb.due(rows, now_ms=int(time() * 1000))), "read_only": not (principal.metadata.get("principal_kind")=="user" and principal.subject==actor and durable_experiment_owner(event_store,tenant,business,actor)), "manage_command": "/posts"}
