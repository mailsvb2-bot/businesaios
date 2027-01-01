from __future__ import annotations

import math
from contextlib import suppress
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from acquisition import evaluate_acquisition_payload
from adapters.api.fastapi.router_support import business_owner_scope, json_body
from application.campaign.registry import event_advertising_destination
from core.admin.roles_read_model import roles_for_user
from interfaces.ads.registry import CONNECTORS, funding_capabilities
from presentation import build_acquisition_view_model

CANON_BUSINESS_WORKSPACE_ACQUISITION_ROUTES = True
def _calculate(payload):
    try:
        result = evaluate_acquisition_payload(payload)
        return result, build_acquisition_view_model(result)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)) from exc

def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value


def _direct(tenant_id: str, resolver=None):
    """P4-1: the executor's Direct transport registered by build_ads_runtime (404 while the flag is off)."""
    from runtime.ads.connector_wiring import registered_ad_provider_transport

    direct = (resolver or registered_ad_provider_transport)(tenant_id)
    if direct is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='direct_connection_disabled')
    return direct


def _direct_redirect_uri() -> str:
    """The project's existing advertising OAuth redirect (ad_spend_guard: BAI_AD_OAUTH_REDIRECT_URI or
    https://BAI_DOMAIN/oauth/yandex-direct/callback); the client id/secret stay YANDEX_DIRECT_CLIENT_ID /
    YANDEX_DIRECT_CLIENT_SECRET_REF read by connector_wiring. Must match the redirect registered in the Yandex app."""
    from application.business_flows.ad_spend_guard import redirect_uri

    try:
        uri = redirect_uri()
    except RuntimeError:
        uri = ''
    if not uri.startswith('https://'):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='direct_redirect_uri_not_configured')
    return uri


def _oauth_context(request: Request, auth_bundle, principal, business_id: str) -> tuple[str, ...]:
    session = principal.session_id or principal.metadata.get("key_id")
    if principal.metadata.get("session_kind") == "owner_onboarding":
        from adapters.api.fastapi.public_site_routes import verified_owner_oauth_session

        policy = getattr(getattr(auth_bundle, "auth_policy", None), "api_key_policy", None)
        session = verified_owner_oauth_session(request=request, policy=policy, principal=principal,
                                               business_id=business_id) or session
    return (business_id, str(principal.subject or ""), str(principal.actor_id or principal.subject or ""),
            str(principal.metadata.get("auth_type") or ""), str(session or ""))


def direct_cabinet_view(payloads: list[dict[str, Any]], *, business_id: str) -> dict[str, Any]:
    """Latest cabinet read-back of this business (recorded by the executor) + per-draft target/creative/status."""
    from application.business_flows import ad_proposals as ap

    campaigns, groups, currencies, observed_at = [], {}, {}, None
    for p in payloads:
        if p.get('business_id') == business_id and p.get('step') == 'ad_cabinet_campaigns':
            campaigns = list(p.get('campaigns') or [])
            currencies, observed_at = p.get('account_currencies') or {}, p.get('currency_observed_at')
        elif p.get('business_id') == business_id and p.get('step') == 'ad_cabinet_groups':
            groups[f"{p['account_id']}|{p['campaign_id']}"] = list(p.get('ad_groups') or [])
    drafts = [{'draft_id': d.draft_id, 'title': d.title, 'status': d.status, 'target': d.target, 'creative': d.creative,
               'publication': d.publication} for d in ap.replay(payloads, business_id=business_id).values()]
    return {'campaigns': campaigns, 'ad_groups': groups, 'drafts': drafts, 'account_currencies': currencies, 'currency_observed_at': observed_at}


def register_business_workspace_acquisition_routes(*, router: APIRouter, auth_bundle, event_store=None, evidence_store=None, direct_resolver=None, event_landing_registry=None) -> None:
    def owner_current(principal, tenant, business):
        from application.organization.projector import durable_experiment_owner
        return direct_resolver is None or durable_experiment_owner(event_store, tenant, business, str(principal.actor_id or principal.subject or ""))

    def direct_owner(principal, tenant, business):
        if not owner_current(principal, tenant, business):
            raise HTTPException(403, "business_owner_revoked")
        return _direct(tenant, direct_resolver)

    @router.get('/business-workspace/acquisition/market-observations', tags=['business-workspace'])
    async def market_observations(request: Request) -> dict[str, Any]:
        principal, tenant, business = business_owner_scope(request=request, auth_bundle=auth_bundle)
        if evidence_store is None:
            raise HTTPException(status_code=503, detail='market_observation_evidence_unavailable')
        records = evidence_store.list_for_tenant(tenant_id=tenant, business_id=business, source_type='market_intelligence_derived', limit=100)
        observations = {row.evidence_id: dict(evidence_id=row.evidence_id, **row.payload['payload']) for row in records
                        if row.tenant_id == tenant and row.business_id == business and (row.source, row.labels.get('derived_kind')) in {
                            ('github_open_products', 'public_repository_observation'), ('ted_public_procurement', 'public_procurement_observation')}}
        limited = len(records) == 100 or len(observations) > 30
        observations = dict(list(observations.items())[:30])
        opportunities, actor, candidates = [], str(principal.actor_id or principal.subject or ""), []
        if event_store is not None:
            from application.opportunity import OpportunityProjector
            from application.organization.projector import durable_experiment_owner
            from core.growth.strategy.plan_manifest import saved_growth_advisory
            from core.growth.strategy.service import market_funnel_hypotheses
            if durable_experiment_owner(event_store, tenant, business, actor):
                candidates = [row for row in OpportunityProjector(event_store).public_market_candidates(tenant_id=tenant, business_id=business)
                    if row["source"].get("evidence_id") and row["opportunity"]["stage_key"] == "research_prioritized" and row["opportunity"]["lifecycle_status"] == "active"]
                selections = [(evidence_store.get(tenant_id=tenant, evidence_id=c["source"]["evidence_id"]),
                    {"market_opportunity_id": c["opportunity"]["opportunity_id"], "market_review_revision": c["revision"]}) for c in candidates[:30]]
                for (record, _), hint in zip(selections, market_funnel_hypotheses(event_store, selections, tenant_id=tenant, business_id=business), strict=True):
                    if hint is not None:  # Prioritized, fresh exact evidence is independent of the recent observation window.
                        observations.setdefault(record.evidence_id, dict(evidence_id=record.evidence_id, **record.payload['payload']))
                        plan = saved_growth_advisory(event_store,tenant,business,{k:hint.action_hints[k] for k in ("market_evidence_id","market_opportunity_id","market_review_revision")} | {"constraints":[hint.action_hints["review_key"]]},hint)
                        saved = [plan[0][0].top_hypotheses[0].hypothesis_id] if plan else []
                        opportunities.append({**asdict(hint), "saved_hypothesis_ids": saved, "actor_id": actor})
        return {'tenant_id': tenant, 'business_id': business, 'observations': list(observations.values()),
                'opportunities': opportunities, 'history_limited': limited or len(candidates) > 30, 'buyer_demand_verified': False, 'write_actions_enabled': False}

    @router.get('/business-workspace/ads/budget', tags=['business-workspace'])
    async def advertising_budget(request: Request) -> dict[str, Any]:
        principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle)
        from application.business_flows.ad_spend_guard import budget_view
        from application.organization.projector import active_businesses
        from core.admin.roles_read_model import platform_admin, roles_for_user
        from core.users.roles import permissions_for

        budget, actor = None, str(principal.actor_id or principal.subject or "")
        if event_store is not None and business_id in active_businesses(event_store, tenant_id=tenant_id) and "payments" in permissions_for(
                is_platform_admin=platform_admin(actor), roles=roles_for_user(event_store, tenant_id=tenant_id, user_id=actor, business_id=business_id, strict_business=True)):
            with suppress(RuntimeError):
                budget = budget_view(event_store, tenant_id, business_id)
        if budget is None:
            raise HTTPException(status_code=403, detail="advertising_budget_access_or_store_unavailable")
        return {**budget, "action": {"tenant_id": tenant_id, "business_id": business_id, "actor_id": actor}}

    @router.get('/business-workspace/ads/yandex-direct', tags=['business-workspace'])
    async def direct_cabinet(request: Request) -> dict[str, Any]:
        """P4-1: connection of THIS business, campaigns/ad groups read through the executor, drafts' status."""
        from application.business_flows.projection import flow_payloads
        from runtime.ads.connector_wiring import list_ad_connections

        principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle)
        direct = direct_owner(principal, tenant_id, business_id)
        try:
            accounts = await direct.business_accounts(tenant_id=tenant_id, business_id=business_id)
            connections = await list_ad_connections(tenant_id=tenant_id, account_ids=accounts, token_store=direct.tokens, business_id=business_id)
        except (RuntimeError, ValueError, OSError):
            raise HTTPException(503,"direct_credentials_unavailable") from None
        payloads = flow_payloads(event_store, tenant_id=tenant_id, event_type='business_admin@v1') if event_store is not None else []
        view = direct_cabinet_view(payloads, business_id=business_id)
        from application.business_flows.ad_proposals import direct_balance_view, funding_view, live_direct_inventory
        from application.organization.projector import active_businesses
        from contracts.product_contract import CommercialScope
        if not owner_current(principal, tenant_id, business_id):
            raise HTTPException(403, "business_owner_revoked")
        if event_store is not None and business_id in dict(active_businesses(event_store,tenant_id=tenant_id)) and "owner" in roles_for_user(event_store,tenant_id=tenant_id,user_id=str(principal.actor_id or principal.subject or ""),business_id=business_id,strict_business=True):
            view["account_balances"] = direct_balance_view(event_store,tenant_id=tenant_id,business_id=business_id,accounts=[row["account_id"] for row in connections if row["connected"]])
            versions = {}
            for row in connections:
                if row["connected"]:
                    with suppress(PermissionError,RuntimeError,ValueError):
                        versions[row["account_id"]] = await direct.credential_version(tenant_id,business_id,row["account_id"])
            if business_id not in dict(active_businesses(event_store,tenant_id=tenant_id)) or "owner" not in roles_for_user(event_store,tenant_id=tenant_id,user_id=str(principal.actor_id or principal.subject or ""),business_id=business_id,strict_business=True):
                raise HTTPException(status_code=403,detail="business_owner_revoked")
            inventory=direct_cabinet_view([e["payload"] for e in live_direct_inventory(event_store,tenant_id,business_id,versions).values()],business_id=business_id)
            view.update({key:inventory[key] for key in ("campaigns","ad_groups","account_currencies","currency_observed_at")})
            from core.llm.budget import has_durable_budget_store
            if has_durable_budget_store(event_store):
                view.update(funding_view(event_store,CommercialScope(tenant_id,business_id,"BUSINESS"),str(principal.actor_id or principal.subject or ""),versions))
        if not owner_current(principal,tenant_id,business_id):
            raise HTTPException(403,"business_owner_revoked")
        view['account_currencies'] = {row['account_id']: view['account_currencies'].get(row['account_id']) for row in connections if row['connected']}
        return {'tenant_id': tenant_id, 'business_id': business_id, 'connections': connections, 'funding_capabilities': funding_capabilities('yandex_direct'),
                'global_production_ready': bool(CONNECTORS['yandex_direct']['production_ready']),
                **view,
                'action': {'endpoint': '/actions/execute', 'action_type': 'business_admin@v1', 'tenant_id': tenant_id, 'business_id': business_id,
                           'actor_id': str(getattr(principal, 'actor_id', '') or getattr(principal, 'subject', '') or '')}}

    @router.post('/business-workspace/ads/yandex-direct/connect', tags=['business-workspace'])
    async def direct_connect(request: Request) -> dict[str, Any]:
        from runtime.ads.connector_wiring import start_yandex_direct_oauth

        principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane")
        redirect_uri = _direct_redirect_uri()
        direct = direct_owner(principal, tenant_id, business_id)
        try:
            return {'authorize_url': start_yandex_direct_oauth(tenant_id=tenant_id, redirect_uri=redirect_uri, context=_oauth_context(request, auth_bundle, principal, business_id), oauth_store=direct.oauth_store), 'business_id': business_id}
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        finally:
            if direct_resolver is not None:
                direct.oauth_store.close()

    @router.post('/business-workspace/ads/yandex-direct/connect/complete', tags=['business-workspace'])
    async def direct_connect_complete(request: Request) -> dict[str, Any]:
        """Owner returns from Yandex OAuth: bind the token to THIS business (verified scope, never the provider)."""
        from runtime.ads.connector_wiring import complete_yandex_direct_oauth, direct_connection_key

        principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane")
        body = await json_body(request)
        if not isinstance(body, dict) or set(body) != {'state', 'code', 'account_id'} or any(not isinstance(value,str) or not value for value in body.values()):
            raise HTTPException(status_code=422, detail='direct_connect_fields_invalid')
        direct = direct_owner(principal, tenant_id, business_id)
        try:
            direct_connection_key(business_id=business_id, account_id=str(body['account_id']))
            return await complete_yandex_direct_oauth(
                tenant_id=tenant_id, state=str(body['state']), code=str(body['code']), account_id=str(body['account_id']),
                redirect_uri=_direct_redirect_uri(), http=direct.oauth_http, account_http=direct.http, vault=direct.oauth_vault,
                token_store=direct.tokens, oauth_store=direct.oauth_store, business_id=business_id,
                context=_oauth_context(request, auth_bundle, principal, business_id),
                authorize=lambda: owner_current(principal,tenant_id,business_id))
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail='direct_oauth_exchange_failed') from exc
        finally:
            if direct_resolver is not None:
                direct.oauth_store.close()

    @router.post('/business-workspace/ads/yandex-direct/creative', tags=['business-workspace'])
    async def direct_creative(request: Request) -> dict[str, Any]:
        """Stage the owner's image (content-addressed, no provider call); /ad_creative uploads and reads it back."""
        import base64
        import binascii

        principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle)
        direct = direct_owner(principal, tenant_id, business_id)
        body = await json_body(request)
        if not isinstance(body, dict) or set(body) != {'content_type', 'image_b64'} or len(str(body['image_b64'])) > 14_000_000:
            raise HTTPException(status_code=422, detail='direct_creative_fields_invalid')
        try:
            data = base64.b64decode(str(body['image_b64']), validate=True)
            return direct.stage_creative(tenant_id=tenant_id, business_id=business_id, data=data, content_type=str(body['content_type']))
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(status_code=422, detail='direct_creative_image_invalid') from exc

    @router.post('/business-workspace/acquisition-plan', tags=['business-workspace'])
    async def acquisition_plan(request: Request) -> dict[str, Any]:
        _, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle)
        body = await json_body(request)
        destination = None
        if isinstance(body, dict) and 'event_selection' in body:
            body = dict(body)
            selected = body.pop('event_selection')
            if not isinstance(selected, dict) or set(selected) != {'event_id', 'revision'} or not isinstance(selected['event_id'], str) or not 1 <= len(selected['event_id']) <= 200 or type(selected['revision']) is not int or selected['revision'] < 1:
                raise HTTPException(422, 'event_destination_selection_invalid')
            if event_landing_registry is None:
                raise HTTPException(503, 'event_destination_unavailable')
            try:
                state = event_landing_registry.get(tenant_id=tenant_id, business_id=business_id, event_id=selected['event_id'])
            except KeyError as exc:
                raise HTTPException(404, 'event_landing_not_found') from exc
            path = event_advertising_destination(tenant_id, business_id, state, webinar_available=not state.webinar or event_landing_registry.webinar_available(tenant_id, business_id, state.event_id))
            if state.revision != selected['revision'] or path is None:
                raise HTTPException(409, 'event_destination_stale_or_unpublished')
            destination = {'event_id': state.event_id, 'revision': state.revision, 'published_revision': state.published_revision, 'url': path}
        result, view = _calculate(body)
        return _json_safe({
            'ok': True, 'tenant_id': tenant_id, 'business_id': business_id,
            'assumption_source': 'owner_input', 'calculation_only': True,
            'write_actions_enabled': False,
            'ad_provider_truth': {name: {'production_ready': bool(row['production_ready']), 'write': bool(row['write']), 'verify': bool(row['verify'])} for name, row in CONNECTORS.items()},
            'ad_provider_capability_ready': any(row['production_ready'] and row['write'] and row['verify'] for row in CONNECTORS.values()),
            'plan': asdict(view),
            'event_destination': destination,
            'economics': {
                'feasibility_score': result.feasibility_score,
                'overall_conversion_rate': result.funnel.overall_conversion_rate,
                'blended_cac': result.cac.blended_cac,
                'max_sustainable_cac': result.cac.max_sustainable_cac,
                'ltv_to_cac_ratio': result.cac.ltv_to_cac_ratio,
                'payback_months': result.cac.payback_months,
                'sustainable': result.cac.sustainable,
            },
        })


    @router.post('/business-workspace/acquisition-plan/launch', tags=['business-workspace'])
    async def acquisition_launch(request: Request) -> dict[str, Any]:
        from config.env_flags import env_bool
        from headless.acquisition_execution import promotion_launch_preview

        if not env_bool('BAI_PROMOTION_LAUNCH_ENABLED', False):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='promotion_launch_disabled')
        principal, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle)
        body = await json_body(request)
        if not isinstance(body, dict) or not isinstance(body.get('plan_input'), dict):
            raise HTTPException(status_code=422, detail='promotion_launch_plan_input_required')
        mode, provider = body.get('mode', 'dry_run'), str(body.get('provider') or 'yandex_direct')
        if mode not in {'dry_run', 'apply'} or set(body) - {'plan_input', 'mode', 'provider', 'ad', 'target', 'creative'}:
            raise HTTPException(status_code=422, detail='promotion_launch_fields_invalid')
        if 'event_selection' in body['plan_input']:
            raise HTTPException(409, 'event_destination_read_only')
        result, view = _calculate(body['plan_input'])
        from runtime.ads.connector_wiring import registered_ad_provider_transport

        direct = None
        if provider == 'yandex_direct':
            if not owner_current(principal, tenant_id, business_id):
                raise HTTPException(403, 'business_owner_revoked')
            direct = (direct_resolver or registered_ad_provider_transport)(tenant_id)
        bound = bool(await direct.business_accounts(tenant_id=tenant_id, business_id=business_id)) if direct is not None else None
        preview = promotion_launch_preview(plan=asdict(view), sustainable=bool(result.cac.sustainable), provider=provider,
                                           connectors=CONNECTORS, connection_bound=bound)
        if mode == 'apply':
            # This route never performs effects. Even a fully verified provider goes through the
            # governed ad draft + owner approval of the exact cap, executed by the executor.
            if preview['blockers'] or not env_bool('BAI_PROMOTION_APPLY_ENABLED', False):  # P3-47, default OFF
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
                    'error': 'promotion_apply_blocked' if preview['blockers'] else 'promotion_apply_requires_governed_approval',
                    'blockers': preview['blockers']})
            from config.env_flags import env_str
            from headless.acquisition_execution import promotion_apply_plan
            try:
                plan = promotion_apply_plan(preview=preview, ad=body.get('ad') or {},
                                            min_weekly_minor=int(env_str('BUSINESAIOS_AD_MIN_WEEKLY_MINOR', '30000') or 30000), business_id=business_id,
                                            target=(body.get('target') or {}) if direct is not None else None,
                                            creative=(body.get('creative') or {}) if direct is not None else None)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _json_safe({'ok': True, 'tenant_id': tenant_id, 'business_id': business_id, 'checks': preview['checks'],
                               'actor_id': str(getattr(principal, 'actor_id', '') or getattr(principal, 'subject', '') or ''), **plan})
        return _json_safe({'ok': True, 'tenant_id': tenant_id, 'business_id': business_id, **preview})


__all__ = ['CANON_BUSINESS_WORKSPACE_ACQUISITION_ROUTES', 'register_business_workspace_acquisition_routes']
