from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from adapters.api.fastapi.router_support import business_owner_scope, json_body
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


def _truth(provider_key: str, *, history: bool = False):
    if (row := provider_truth_map().get(str(provider_key or '').strip())) is None or not bool(row.read_only_supported or (history and bool(getattr(row, 'write_supported', False)))) or str(row.status) not in _READY:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='provider_not_customer_read_ready')
    return row


def register_business_workspace_provider_routes(*, router: APIRouter, auth_bundle, provider_admin_handlers: ProviderAdminRouteHandlers | None = None) -> None:
    handlers = provider_admin_handlers or ProviderAdminRouteHandlers()
    @router.get('/business-workspace/learning-review', tags=['business-workspace'])
    async def learning_review(request: Request, policy_id: str, subject_id: str, experiment_id: str, metric_key: str, expected_evidence: str = "") -> dict[str, Any]:
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        from runtime.experiments.wiring import build_experiments_service
        from runtime.handlers.learning_loop_run import LearningLoopRunHandler
        from runtime.learning_loop import DefaultLearningLoopService

        store = handlers.customer_event_store
        if expected_evidence and (len(expected_evidence) != 64 or any(c not in "0123456789abcdef" for c in expected_evidence)):
            raise HTTPException(status_code=422, detail="learning_evidence_fingerprint_invalid")
        if store is None:
            raise HTTPException(status_code=503, detail='learning_evidence_unavailable')
        if any(not value.strip() or len(value) > 200 for value in (policy_id, subject_id, experiment_id, metric_key)):
            raise HTTPException(status_code=422, detail='learning_scope_invalid')
        service = DefaultLearningLoopService(build_experiments_service(
            event_store=store, tenant_id=tenant_id, business_id=business_id,
        ))
        return LearningLoopRunHandler(service).handle(policy_id=policy_id, subject_id=subject_id, experiment_id=experiment_id, metric_key=metric_key, expected_evidence=expected_evidence)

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
    async def customer_workspace(request: Request, customer_id: str = '') -> dict[str, Any]:
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
        try:
            return handlers.get_business_customers(tenant_id=tenant_id, business_id=business_id, customer_id=str(customer_id or '').strip())
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='customer_not_found') from exc
    @router.get('/business-workspace/sales-sources', tags=['business-workspace'])
    async def sales_sources(request: Request, source: str = '') -> dict[str, Any]:
        from config.env_flags import env_bool
        _, tenant_id, business_id = _workspace_scope(request=request, auth_bundle=auth_bundle)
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
        principal, tenant_id, _ = _workspace_scope(request=request, auth_bundle=auth_bundle)
        if not env_bool('BAI_WEB_TEAM_ROLES_ENABLED', False):  # default OFF
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='team_roles_disabled')
        return handlers.get_team(tenant_id=tenant_id, actor_id=str(getattr(principal, 'actor_id', None) or getattr(principal, 'subject', '') or ''))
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
