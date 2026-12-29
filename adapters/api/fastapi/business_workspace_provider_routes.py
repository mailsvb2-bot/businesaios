from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status

from adapters.api.fastapi.router_support import authorize_request, business_owner_scope, json_body
from application.business_autonomy.integration_capability_catalog import (
    CAPABILITY_SCHEMA_VERSION,
    list_integration_capability_payloads,
)
from application.business_autonomy.provider_truth_matrix import provider_truth_map
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers

CANON_BUSINESS_WORKSPACE_PROVIDER_ROUTES = True
_READY = frozenset({'live_ready', 'read_only_ready', 'implemented', 'partial'})


def _workspace_scope(*, request: Request, auth_bundle) -> tuple[object, str, str]:
    principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle)
    if 'provider_control_plane' not in tuple(principal.scopes):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='owner_provider_scope_required')
    return principal, tenant_id, business_id


def _review_actor(principal) -> str:
    actor = str(principal.actor_id or "")
    if not actor or actor != principal.subject or principal.metadata.get("principal_kind") != "user":
        raise HTTPException(status_code=403, detail="self_authenticated_user_required")
    return actor


def _truth(provider_key: str, *, history: bool = False):
    if (row := provider_truth_map().get(str(provider_key or '').strip())) is None or not bool(row.read_only_supported or (history and bool(getattr(row, 'write_supported', False)))) or str(row.status) not in _READY:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='provider_not_customer_read_ready')
    return row


def register_business_workspace_provider_routes(*, router: APIRouter, auth_bundle, provider_admin_handlers: ProviderAdminRouteHandlers | None = None) -> None:
    handlers = provider_admin_handlers or ProviderAdminRouteHandlers()
    @router.get('/business-workspace/providers', tags=['business-workspace'])
    async def provider_workspace(request: Request, provider_key: str | None = None, limit: int = 50) -> dict[str, Any]:
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if provider_key:
            _truth(provider_key, history=True)
            return handlers.list_provider_sync_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=max(1, min(int(limit), 100)))
        payload, truth = handlers.list_provider_catalog(tenant_id=tenant_id, business_id=business_id), provider_truth_map()
        rows = [{**dict(raw), 'truth_status': 'not_implemented' if (row := truth.get(str(raw.get('provider_key') or '').strip())) is None else str(row.status), 'customer_selectable': bool(row and row.read_only_supported and str(row.status) in _READY), 'read_supported': bool(row and row.read_only_supported and str(row.status) in _READY), 'write_supported': bool(row and getattr(row, 'write_supported', False)), 'approval_required': bool(row and getattr(row, 'approval_required', False)), 'live_ready': bool(row and getattr(row, 'live_ready', False)), 'write_actions_enabled': False} for raw in list(payload.get('providers') or [])]
        unified = {}
        from config.env_flags import env_bool
        if env_bool('BAI_UNIFIED_INTEGRATION_STATUS_ENABLED', False):
            import time

            from application.business_autonomy.provider_truth_matrix import (
                provider_channel_live_readiness,
                unified_integration_statuses,
            )
            from interfaces.ads.registry import CONNECTORS

            channels = provider_channel_live_readiness(
                event_store=getattr(handlers, 'customer_event_store', None), tenant_id=tenant_id,
                business_id=business_id, now_ms=int(time.time() * 1000),
            )
            unified = {'integration_statuses': unified_integration_statuses(
                provider_rows=rows, channel_readiness=channels, ad_connectors=CONNECTORS)}
        from interfaces.web.chat_widget.runner_components import web_chat_delivery_status
        unified['web_chat_delivery'] = web_chat_delivery_status()
        from runtime.business_autonomy.provider_webhook_runtime import webhook_recipient_checklist
        unified['webhook_recipient_checklist'] = webhook_recipient_checklist(rows)  # P3: read-only, values never echoed
        return {**payload, **unified, 'providers': rows, 'capabilities': list_integration_capability_payloads(active_provider_keys=tuple(str(raw.get('provider_key') or '').strip() for raw in rows if raw.get('connected'))), 'capabilities_source': 'application.business_autonomy.integration_capability_catalog', 'capabilities_schema_version': CAPABILITY_SCHEMA_VERSION, 'write_actions_enabled': False, 'scope_source': 'authenticated_owner_session'}
    @router.get('/business-workspace/customers', tags=['business-workspace'])
    async def customer_workspace(request: Request, response: Response, customer_id: str = '') -> dict[str, Any]:
        principal, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        response.headers['Cache-Control'] = 'no-store'
        try:
            return handlers.get_business_customers(tenant_id=tenant_id, business_id=business_id, customer_id=str(customer_id or '').strip(), actor_id=str(principal.actor_id or '') if principal.actor_id==principal.subject and principal.metadata.get('principal_kind')=='user' else '')
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='customer_not_found') from exc
    @router.get('/business-workspace/sales-sources', tags=['business-workspace'])
    async def sales_sources(request: Request, response: Response, source: str = '') -> dict[str, Any]:
        from config.env_flags import env_bool
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        response.headers['Cache-Control'] = 'no-store'
        if not env_bool('BAI_SALES_CENTER_SOURCES_ENABLED', False):  # default OFF
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='sales_sources_disabled')
        return handlers.get_sales_sources(tenant_id=tenant_id, business_id=business_id, requested=str(source or '')[:64])
    @router.get('/business-workspace/communications', tags=['business-workspace'])
    async def communications(request: Request) -> dict[str, Any]:
        from config.env_flags import env_bool
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if not env_bool('BAI_COMMUNICATIONS_CENTER_ENABLED', False):  # default OFF
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='communications_center_disabled')
        return handlers.get_communications(tenant_id=tenant_id, business_id=business_id)
    @router.get('/business-workspace/team', tags=['business-workspace'])
    async def team(request: Request) -> dict[str, Any]:
        from config.env_flags import env_bool
        principal, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if not (env_bool('BAI_WEB_TEAM_ROLES_ENABLED', False) and env_bool('BAI_BUSINESS_ROLE_BINDINGS_ENABLED', False)):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='team_roles_disabled')
        return handlers.get_team(tenant_id=tenant_id, business_id=business_id, actor_id=str(getattr(principal, 'actor_id', None) or getattr(principal, 'subject', '') or ''))
    @router.get('/business-workspace/team/account-consolidation', tags=['business-workspace'])
    async def account_consolidation(request: Request, response: Response, source_user_id: str, target_user_id: str) -> dict[str, Any]:
        from config.env_flags import env_bool
        principal, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        response.headers["Cache-Control"] = "no-store"
        if not env_bool('BAI_WEB_TEAM_ROLES_ENABLED', False):
            raise HTTPException(status_code=404, detail='team_roles_disabled')
        try:
            return handlers.preview_account_consolidation(tenant_id=tenant_id, business_id=business_id,
                actor_id=_review_actor(principal), source_user_id=source_user_id, target_user_id=target_user_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail="account_review_authority_unavailable") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='account_pair_not_found') from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    @router.post('/business-workspace/team/account-consolidation/review', tags=['business-workspace'])
    async def account_review(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        from config.env_flags import env_bool
        if not (env_bool('BAI_WEB_TEAM_ROLES_ENABLED', False) and env_bool('BAI_BUSINESS_ROLE_BINDINGS_ENABLED', False)):
            raise HTTPException(status_code=404, detail='team_roles_disabled')
        body = await json_body(request)
        action = body.get('action')
        if action in ('request', 'status'):
            principal, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        elif action in ('participant_status', 'confirm', 'withdraw'):
            _, principal = authorize_request(request=request, auth_bundle=auth_bundle)
            tenant_id = str(principal.tenant_id or '')
            business_id = str(principal.metadata.get('business_id') or '')
            if 'account_consolidation_consent' not in principal.scopes:
                raise HTTPException(status_code=403, detail='account_consent_scope_required')
        else:
            raise HTTPException(status_code=422, detail='invalid_account_review_action')
        # Only a self-authenticated user principal, never an owner-entered employee ID
        # or a generic service credential, can attest control of their own account.
        actor_id = _review_actor(principal)
        if not business_id:
            raise HTTPException(status_code=403, detail="business_workspace_scope_missing")
        try:
            result = handlers.account_consolidation_review(tenant_id=tenant_id, business_id=business_id,
                actor_id=actor_id, action=action, body=body)
            if action in ("participant_status", "confirm", "withdraw"):
                return {**{key: result[key] for key in ("source_user_id", "target_user_id", "review_id", "preview_fingerprint", "review_valid", "expires_at_ms", "can_apply")},
                        "self_confirmed": actor_id in result["confirmed_account_ids"], "self_withdrawn": actor_id in result["withdrawn_account_ids"]}
            return result
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail="account_review_authority_unavailable") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='account_review_not_found') from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    @router.get('/business-workspace/tariff-history', tags=['business-workspace'])
    async def tariff_history(request: Request) -> dict[str, Any]:
        from config.env_flags import env_bool
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if not env_bool('BAI_WEB_TARIFF_HISTORY_ENABLED', False):  # default OFF
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='tariff_history_disabled')
        return handlers.get_tariff_history(tenant_id=tenant_id, business_id=business_id)
    @router.get('/business-workspace/ai-budget', tags=['business-workspace'])
    async def ai_budget(request: Request) -> dict[str, Any]:
        from config.env_flags import env_bool
        _, tenant_id, _business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if not env_bool('BAI_WEB_AI_BUDGET_ENABLED', False):  # default OFF
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='ai_budget_disabled')
        return handlers.get_ai_budget(tenant_id=tenant_id)
    @router.get('/business-workspace/recovery', tags=['business-workspace'])
    async def recovery(request: Request) -> dict[str, Any]:
        from config.env_flags import env_bool
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if not env_bool('BAI_WEB_RECOVERY_ENABLED', False):  # default OFF
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='recovery_disabled')
        return handlers.get_recovery(tenant_id=tenant_id, business_id=business_id)
    @router.post('/business-workspace/providers', tags=['business-workspace'])
    async def provider_action(request: Request) -> dict[str, Any]:
        principal, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        body = await json_body(request)
        action, provider_key = str(body.get('action') or '').strip(), str(body.get('provider_key') or '').strip()
        truth = _truth(provider_key)
        if action == 'activate':
            external_ref, secrets = str(body.get('external_ref') or '').strip(), body.get('secrets')
            if not external_ref:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='external_ref_required')
            if secrets is not None and not isinstance(secrets, Mapping):
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='provider_secrets_invalid')
            if any(not str((secrets or {}).get(name) or '').strip() for name in tuple(truth.required_credentials)):
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='provider_required_credentials_missing')
            return handlers.activate_provider(payload={'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'ownership_key': f'owner:{principal.subject}:{provider_key}', 'requested_by': str(principal.actor_id or principal.subject), 'external_ref': external_ref, 'region': body.get('region'), 'metadata': dict(body.get('metadata') or {}) if isinstance(body.get('metadata'), Mapping) else {}, 'secrets': {str(k): str(v) for k, v in dict(secrets or {}).items()}})
        if action == 'update_access':
            secrets = body.get('secrets')
            if secrets is not None and not isinstance(secrets, Mapping):
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='provider_secrets_invalid')
            clean = {str(k): str(v).strip() for k, v in dict(secrets or {}).items() if str(v or '').strip()}
            if not clean:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='provider_secrets_required')
            return handlers.rotate_provider(payload={'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'requested_by': str(principal.actor_id or principal.subject), 'secrets': clean})
        if action == 'read':
            operation, mode = str(body.get('operation') or '').strip(), str(body.get('mode') or 'live').strip() or 'live'
            if mode not in {'dry_run', 'live'} or (operation and operation not in tuple(truth.read_capabilities)):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='provider_read_action_forbidden')
            if not operation:
                return handlers.probe_provider_live(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, mode=mode)
            return handlers.trigger_provider_sync(payload={'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'operation': operation, 'mode': mode, 'payload': dict(body.get('payload')) if isinstance(body.get('payload'), Mapping) else {}})
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='unsupported_provider_workspace_action')


__all__ = ['CANON_BUSINESS_WORKSPACE_PROVIDER_ROUTES', 'register_business_workspace_provider_routes']
