from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, status
from starlette.datastructures import URL

from adapters.api.fastapi.router_support import business_owner_scope, json_body
from application.public_site.event_landing_registry import EventLandingRegistry, event_landing_payload
from contracts.landing_page import EventLandingContent


def register_business_workspace_event_landing_routes(*, router: APIRouter, auth_bundle, event_landing_registry: EventLandingRegistry) -> None:
    def scope(request: Request):
        return business_owner_scope(request=request, auth_bundle=auth_bundle)

    def owner_payload(state, tenant_id, business_id):
        payload = event_landing_payload(state)
        if state.webinar:
            payload["webinar_available"] = event_landing_registry.webinar_available(tenant_id, business_id, state.event_id)
        return payload
    @router.get('/business-workspace/event-landings', tags=['business-workspace'])
    async def list_event_landings(request: Request, include_webinars: bool = False):
        _, tenant_id, business_id = scope(request)
        result = {'items': event_landing_registry.list_pages(tenant_id=tenant_id, business_id=business_id), 'tenant_id': tenant_id, 'business_id': business_id}
        if include_webinars:
            result['webinars'] = list(event_landing_registry.webinar_templates(tenant_id, business_id))
        return result
    @router.get('/business-workspace/event-landings/{event_id}', tags=['business-workspace'])
    async def get_event_landing(event_id: str, request: Request):
        _,tenant_id,business_id=scope(request)
        try:
            state = event_landing_registry.get(tenant_id=tenant_id,business_id=business_id,event_id=event_id)
            payload = owner_payload(state, tenant_id, business_id)
            # Same-origin destination only, derived from authenticated scope and published state.
            path = "/public-site/events/" + "/".join(quote(part, safe="") for part in (tenant_id, business_id, state.event_id))
            payload["advertising_destination"] = (
                str(URL(path).include_query_params(source="ads", campaign_ref=f"event:{state.event_id}"))
                if state.is_published and payload.get("webinar_available", True) else None
            )
            return payload
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,detail='event_landing_not_found') from exc
    def registrations(request: Request, event_id: str, method: str):
        _, tenant_id, business_id = scope(request)
        try:
            return getattr(event_landing_registry, method)(
                tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='event_landing_not_found') from exc

    @router.get('/business-workspace/event-landings/{event_id}/registrations/summary', tags=['business-workspace'])
    async def get_event_registrations_summary(event_id: str, request: Request, include_activity: bool = False):
        activity = registrations(request, event_id, 'participation') if include_activity else {}
        count = activity["active"] if activity else registrations(request, event_id, 'registration_count')
        return {'event_id':event_id,'registrations':count,'delivery_status':'not_proven','payments_status':'not_proven', **activity}

    @router.get('/business-workspace/event-landings/{event_id}/registrations', tags=['business-workspace'])
    async def get_event_registration_receipts(event_id: str, request: Request):
        receipts = registrations(request, event_id, 'list_registration_receipts')
        return {'event_id': event_id, 'registrations': receipts, 'total': len(receipts)}

    @router.get('/business-workspace/event-landings/{event_id}/registrations/links', tags=['business-workspace'])
    async def get_event_registration_links(event_id: str, request: Request):
        if not EventLandingRegistry._links_enabled():  # P2-45, default OFF
            raise HTTPException(status_code=404, detail='event_registration_links_disabled')
        rows = registrations(request, event_id, 'registration_links')
        return {'event_id': event_id, 'registrations': rows, 'total': len(rows)}

    @router.get('/business-workspace/event-landings/{event_id}/commercial-results', tags=['business-workspace'])
    async def get_event_commercial_results(event_id: str, request: Request):
        if not EventLandingRegistry._links_enabled():
            raise HTTPException(status_code=404, detail='event_registration_links_disabled')
        return registrations(request, event_id, 'commercial_results')

    @router.post('/business-workspace/event-landings/{event_id}/registrations/{registration_id}/attendance', tags=['business-workspace'])
    async def record_event_attendance(event_id: str, registration_id: str, request: Request):
        if not EventLandingRegistry._links_enabled():
            raise HTTPException(status_code=404, detail='event_registration_links_disabled')
        principal, tenant_id, business_id = scope(request)
        body = await json_body(request)
        if set(body) != {'outcome', 'idempotency_key'}:
            raise HTTPException(status_code=422, detail='attendance_fields_invalid')
        actor = str(getattr(principal, 'actor_id', None) or getattr(principal, 'subject', '') or 'owner')
        try:
            return event_landing_registry.record_attendance(tenant_id=tenant_id, business_id=business_id, event_id=event_id,
                                                            registration_id=registration_id, outcome=str(body['outcome']),
                                                            idempotency_key=str(body['idempotency_key']), actor_id=actor)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get('/business-workspace/event-landings/{event_id}/registrations/{registration_id}/reminder-plan', tags=['business-workspace'])
    async def event_reminder_plan(event_id: str, registration_id: str, request: Request):
        # P3-45: owner review only; the send itself is /actions/execute -> approval -> executor.
        _, tenant_id, business_id = scope(request)
        try:
            return event_landing_registry.reminder_plan(tenant_id=tenant_id, business_id=business_id, event_id=event_id, registration_id=registration_id)
        except PermissionError as exc:
            raise HTTPException(status_code=404 if 'disabled' in str(exc) else 409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='event_landing_not_found') from exc

    @router.post('/business-workspace/event-landings/{event_id}/registrations/{registration_id}/reminder-consent/revoke', tags=['business-workspace'])
    async def event_reminder_revoke(event_id: str, registration_id: str, request: Request):
        _, tenant_id, business_id = scope(request)
        try:
            return event_landing_registry.revoke_reminder_consent(tenant_id=tenant_id, business_id=business_id, event_id=event_id,
                                                                  registration_id=registration_id, by='owner')
        except PermissionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post('/business-workspace/event-landings/{event_id}', tags=['business-workspace'])
    async def mutate_event_landing(event_id: str, request: Request):
        principal,tenant_id,business_id=scope(request)
        body=await json_body(request)
        allowed={'action','content','source','expected_revision','idempotency_key'}
        if body.get('action') == 'create' and type(body.get('webinar')) is bool:
            allowed.add('webinar')
        if set(body)-allowed:
            raise HTTPException(status_code=422,detail='event_landing_unknown_fields')
        action=str(body.get('action') or '').strip()
        idem=str(body.get('idempotency_key') or '').strip()
        if not idem:
            raise HTTPException(status_code=422,detail='idempotency_key_required')
        actor=str(getattr(principal,'actor_id',None) or getattr(principal,'subject','') or 'owner')
        try:
            if action=='create':
                content=EventLandingContent.from_payload(body.get('content'))
                state=event_landing_registry.create(tenant_id=tenant_id,business_id=business_id,event_id=event_id,content=content,
                    source=str(body.get('source') or 'manual'),idempotency_key=idem,actor_id=actor,webinar=body.get("webinar", False))
            else:
                rev=body.get('expected_revision')
                if isinstance(rev,bool) or not isinstance(rev,int):
                    raise ValueError('expected_revision_required')
                content=EventLandingContent.from_payload(body.get('content')) if action=='save' else None
                state=event_landing_registry.transition(tenant_id=tenant_id,business_id=business_id,event_id=event_id,action=action,expected_revision=rev,idempotency_key=idem,actor_id=actor,content=content,source=str(body.get('source') or 'manual'))
            return owner_payload(state, tenant_id, business_id)
        except RuntimeError as exc:
            if str(exc) == 'event_landing_already_exists':
                raise HTTPException(status_code=409, detail='event_landing_already_exists') from exc
            if 'revision_conflict' in str(exc):
                raise HTTPException(status_code=409,detail='event_landing_revision_conflict') from exc
            raise
        except (TypeError,ValueError) as exc:
            raise HTTPException(status_code=422,detail=str(exc)) from exc
