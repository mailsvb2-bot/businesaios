from __future__ import annotations

from fastapi import HTTPException, Request, Response, status

from adapters.api.fastapi.router_support import business_owner_scope, json_body
from application.public_site.cta_intake import CTALandingIntakeService, public_integration_marketplace
from application.public_site.event_landing_registry import (
    REMINDER_CONSENT_TEXT,
    REMINDER_CONSENT_VERSION,
    EventLandingRegistry,
)
from config.env_flags import env_bool
from entrypoints.api.request_context import RequestContext
from tenancy.tenant_registry import ensure_tenant_record

ORGANIZATION_OWNED_FIELDS = ("business_name", "organization_type")
SETTINGS_OWNED_FIELDS = ("activity_description", "timezone_name")
NAME_MIGRATION_VERSION = "intake_business_name_v1"


def canonical_organization_name_enabled() -> bool:
    from config.env_flags import env_bool

    return env_bool("BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED", False) and env_bool(
        "BAI_ORGANIZATION_NAME_CANONICAL_ENABLED", False
    )


def _canonical_name_read(registry, *, tenant_id: str, business_id: str, settings: dict) -> dict:
    from application.organization.registry import business_organization

    org = business_organization(registry, tenant_id=tenant_id, business_id=business_id)
    if org is None:
        return {**settings, "name_source": "intake_pending_migration",
                "organization_updated_at_ms": None}
    return {**settings, "business_name": org.name or settings["business_name"],
            "name_source": "application.organization.registry",
            "organization_updated_at_ms": org.updated_at_ms}


def _canonical_name_write(registry, *, tenant_id: str, business_id: str,
                          original_name: str, requested_name: str, key: str, actor: str):
    from application.organization.registry import business_organization

    identity = {"tenant_id": tenant_id, "business_id": business_id, "organization_id": business_id}
    org = business_organization(registry, tenant_id=tenant_id, business_id=business_id)
    if org is None:
        org = registry.create(**identity, idempotency_key=f"org-migration:{NAME_MIGRATION_VERSION}:{business_id}",
                              name=original_name, event_metadata={"actor_id": "system:migration",
                              "provenance": {"migration": NAME_MIGRATION_VERSION}})
    if org.name != requested_name:
        org = registry.update(**identity, idempotency_key=f"web-settings:{key}",
                              name=requested_name, event_metadata={"actor_id": actor})
    return org


_OWNER_RESUME_COOKIE = 'businessaios_owner_resume'


def unified_settings_enabled() -> bool:
    return env_bool('BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED', False)  # default OFF


# P5-3: with BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED the timezone moves to the Organization (its one owner);
# onboarding keeps its recorded value only as history/migration input and is never written for timezone.
TIMEZONE_SOURCE = 'application.organization.registry.business_timezone'


def _canonical_timezone(registry, event_store, service, *, tenant_id: str, business_id: str) -> dict:
    from application.organization.registry import business_timezone, migrate_business_timezone

    migrate_business_timezone(registry, event_store, tenant_id=tenant_id, business_id=business_id,
                              intake=service.business_settings_migration_input(tenant_id=tenant_id, business_id=business_id))
    return {'timezone_name': business_timezone(event_store, tenant_id=tenant_id, business_id=business_id), 'timezone_source': TIMEZONE_SOURCE}


def _tz_canonical(registry, event_store) -> bool:
    from application.organization.registry import business_timezone_canonical

    return business_timezone_canonical() and registry is not None and event_store is not None



def _org_name(registry, *, tenant_id: str, business_id: str, fallback) -> dict:
    """P5-4: a business name shown on public/owner pages is read from OrganizationRegistry. The onboarding
    snapshot is only a read-only fallback for a business without an Organization yet (no write on read)."""
    from application.organization.registry import business_organization

    org = business_organization(registry, tenant_id=tenant_id, business_id=business_id) if tenant_id and business_id else None
    if org is None or not org.name:
        return {'name': fallback, 'name_source': 'cta_intake'}
    return {'name': org.name, 'name_source': 'application.organization.registry'}


def _org_named(registry, payload: dict) -> dict:
    """Overlay registry names on a CTA/owner payload (business_profile + owner_businesses); identity unchanged."""
    if not canonical_organization_name_enabled() or registry is None or not payload.get('ok', True):
        return payload
    out = dict(payload)
    if isinstance(out.get('business_profile'), dict) and out.get('business_id'):
        hit = _org_name(registry, tenant_id=str(out.get('tenant_id') or ''), business_id=str(out['business_id']), fallback=out['business_profile'].get('name'))
        out['business_profile'] = {**out['business_profile'], **hit}
    for key in ('owner_businesses', 'businesses'):
        if isinstance(out.get(key), list):
            out[key] = [{**row, **_org_name(registry, tenant_id=str(row.get('tenant_id') or ''), business_id=str(row.get('business_id') or ''),
                                            fallback=row.get('name'))} for row in out[key]]
    return out


_OWNER_RESUME_TTL_SECONDS = 86400
_OWNER_ACCOUNT_COOKIE = 'businessaios_owner_account'
_OWNER_ACCOUNT_TTL_SECONDS = 86400
def _product_fields(value) -> dict:
    return {
        'business_profile': dict(getattr(value, 'business_profile', None) or {}),
        'selected_providers': list(getattr(value, 'selected_providers', ()) or ()),
        'integration_plan': list(getattr(value, 'integration_plan', ()) or ()),
        'autonomy_mode': str(getattr(value, 'autonomy_mode', 'advisor') or 'advisor'),
        'first_value_preview': dict(getattr(value, 'first_value_preview', None) or {}),
        'onboarding_progress': dict(getattr(value, 'onboarding_progress', None) or {}),
    }
def _base_response(value) -> dict:
    return {
        'ok': True,
        'intake_id': value.intake_id,
        'created_at': value.created_at,
        'tenant_id': value.tenant_id,
        'business_id': value.business_id,
        'user_id': value.user_id,
        'onboarding_status': value.onboarding_status,
        'next_actions': list(value.next_actions),
        'user_functionality': dict(value.user_functionality or {}),
        'admin_visibility': dict(value.admin_visibility or {}),
        'measurable_outcome': value.outcome,
        'write_actions_enabled': False,
        'approval_required_before_execution': True,
        **_product_fields(value),
    }
def _cta_submit_response(result, owner_session: dict | None = None, owner_businesses=()) -> dict:
    payload = {**_base_response(result), 'next': {'ui_url': result.app_url}, 'owner_businesses': list(owner_businesses or ())}
    return {**payload, 'owner_session': owner_session} if owner_session else payload
def _cta_status_response(status_payload, owner_session: dict | None = None, owner_businesses=()) -> dict:
    if not status_payload.found:
        return {'ok': False, 'error': 'not_found', 'intake_id': status_payload.intake_id}
    payload = {**_base_response(status_payload), 'found': True, 'owner_businesses': list(owner_businesses or ())}
    return {**payload, 'owner_session': owner_session} if owner_session else payload


def _owner_session_payload(record, raw_key: str, *, tenant_id: str, business_id: str) -> dict[str, object]:
    return {
        'api_key': raw_key,
        'tenant_id': tenant_id,
        'business_id': business_id,
        'expires_at': None if record.expires_at is None else record.expires_at.isoformat(),
        'storage': 'session_only',
    }


def _owner_display_name(value) -> str | None:
    return str((getattr(value, 'business_profile', None) or {}).get('name') or '').strip() or None


def _display_name(value, registry=None) -> str | None:
    return _org_named(registry, {'tenant_id': value.tenant_id, 'business_id': value.business_id,
                                 'business_profile': {'name': _owner_display_name(value)}})['business_profile']['name']


def _set_cookie(*, response: Response, request: Request, key: str, raw_key: str, max_age: int) -> None:
    response.set_cookie( key=key, value=raw_key, max_age=max_age, httponly=True, secure=str(request.url.scheme).lower() == 'https',
        samesite='strict', path='/', )


def _set_owner_resume_cookie(*, response: Response, request: Request, raw_key: str) -> None:
    _set_cookie(response=response, request=request, key=_OWNER_RESUME_COOKIE, raw_key=raw_key, max_age=_OWNER_RESUME_TTL_SECONDS)


def _set_owner_account_cookie(*, response: Response, request: Request, raw_key: str) -> None:
    _set_cookie(response=response, request=request, key=_OWNER_ACCOUNT_COOKIE, raw_key=raw_key, max_age=_OWNER_ACCOUNT_TTL_SECONDS)


def _owner_account_identity(*, request: Request, policy):
    raw_key = str(request.cookies.get(_OWNER_ACCOUNT_COOKIE) or '').strip()
    return (raw_key, policy.resolve_owner_account_session(resume_key=raw_key)) if policy is not None and raw_key else ('', None)


def _refresh_owner_account_cookie_if_needed(*, response: Response, request: Request, policy, raw_key: str, owner_account_id: str, subject: str, tenant_id: str, display_name: str | None) -> None:
    if not raw_key or not policy.owner_account_session_needs_refresh(resume_key=raw_key):
        return
    binding = policy.resolve_owner_account_session_binding(resume_key=raw_key)
    if binding is None or binding[:2] != (owner_account_id, subject):
        return
    _, refreshed = policy.issue_owner_account_session(tenant_id=tenant_id, owner_account_id=owner_account_id, subject=subject,
        display_name=display_name, ttl_seconds=_OWNER_ACCOUNT_TTL_SECONDS, session_binding=binding[2])
    _set_owner_account_cookie(response=response, request=request, raw_key=refreshed)


def verified_owner_oauth_session(*, request: Request, policy, principal, business_id: str) -> str | None:
    """Bind the owner to this verified HttpOnly account session, not a rotated short-lived access key."""
    raw_key = request.cookies.get(_OWNER_ACCOUNT_COOKIE)
    if not raw_key:
        return None
    binding = policy.resolve_owner_account_session_binding(resume_key=raw_key) if policy is not None else None
    if not binding or binding[1] != principal.subject or principal.actor_id != principal.subject:
        raise PermissionError("oauth_owner_session_invalid")
    if not any(row["tenant_id"] == principal.tenant_id and row["business_id"] == business_id
               for row in CTALandingIntakeService().list_owner_businesses(owner_account_id=binding[0], limit=200)):
        raise PermissionError("oauth_owner_session_invalid")
    return f"owner-account:{binding[2]}"


def _organization_payload(registry, *, tenant_id: str, business_id: str) -> dict:
    """P1-25: the Organization card of this business from the one registry Telegram uses."""
    from application.organization.registry import business_organization

    org = business_organization(registry, tenant_id=tenant_id, business_id=business_id)
    card = None if org is None else {'organization_id': org.organization_id, 'name': org.name, 'organization_type': org.organization_type,
                                     'status': org.status.value, 'updated_at_ms': org.updated_at_ms}
    return {'business_id': business_id, 'organization': card, 'projection_source': 'application.organization.registry'}


def _owner_settings_extras(event_store, *, tenant_id: str, business_id: str) -> dict:
    """P1-26: canonical owner parameters shown next to the profile (read side only)."""
    from application.business_flows import admin as ad
    from application.business_flows import sales_ai as sa
    from application.business_flows.projection import flow_rows
    from core.admin.roles_read_model import team_perms_snapshot, team_roles_snapshot
    from runtime.boot.settings.messaging_settings_gateway import build_messaging_settings_gateway
    from runtime.messaging_policy_alert_subscriptions.settings_key import SETTING_KEY
    from runtime.messaging_policy_alert_subscriptions.settings_value_builder import canonical_alert_subscriptions_value

    facts = [p for _, p in flow_rows(event_store, tenant_id=tenant_id, event_type='business_admin@v1', strict=True)]
    sales, consent = sa.scoped_settings(facts, business_id), sa.consent_target(facts, business_id)
    operational = {**{k: v for k, v in ad.replay(facts).settings.items() if k not in sa.SALES_AI_SETTINGS | {"sales_ai_consent_status"}}, **sales}
    if sales.get("sales_ai") == "on":
        operational["sales_ai_consent_status"] = ("облако запрещено" if sales.get("sales_ai_mode") == "no_cloud" else
            "подтверждено" if consent and consent == sa.provider_target(sa.provider_key()) else "требуется повторное подтверждение")
    raw = build_messaging_settings_gateway(event_store=event_store).get_value(tenant_id=tenant_id, key=SETTING_KEY)
    alerts = [{'recipient_user_id': row['recipient_user_id'], 'channel': row['channel'], 'enabled': bool(row['enabled']), 'min_level': row['min_level']}
              for row in canonical_alert_subscriptions_value(raw, tenant_id=tenant_id)
              if not row['business_id'] or row['business_id'] == business_id]
    roles, perms = team_roles_snapshot(event_store, tenant_id=tenant_id), team_perms_snapshot(event_store, tenant_id=tenant_id)
    return {'operational_settings': dict(sorted(operational.items())), 'notifications': alerts,
            'permissions': {'members': len(set(roles) | set(perms)), 'source': 'admin_role_set/admin_perm_set'},
            'changed_via': {'operational_settings': 'telegram:business_admin@v1', 'notifications': 'telegram:cp:settings:notifications',
                            'permissions': 'web:/business-workspace/team', 'linked_channels': 'web:/business-workspace/providers'}}


def register_public_site_routes(*, router, enforce_public_security, auth_bundle=None, tenant_registry=None, event_landing_registry=None,
                                organization_registry=None, workspace_event_store=None) -> None:
    service = CTALandingIntakeService()

    def secure(request: Request, route: str, body: dict) -> None:
        enforce_public_security( route_path=route, request_context=RequestContext.from_http_request(request,
        metadata={'route': route}), body=body, http_request=request, )

    def api_key_policy():
        return getattr(getattr(auth_bundle, 'auth_policy', None), 'api_key_policy', None)

    @router.get('/business-workspace/settings', tags=['business-workspace'])
    async def owner_business_settings(http_request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope( request=http_request, auth_bundle=auth_bundle,
        required_scope='provider_control_plane', )
        try:
            settings = service.read_business_settings(tenant_id=tenant_id, business_id=business_id)
            if canonical_organization_name_enabled():
                if organization_registry is None:
                    raise HTTPException(status_code=503, detail="organization_owner_unavailable")
                settings = _canonical_name_read(organization_registry, tenant_id=tenant_id,
                                                business_id=business_id, settings=settings)
            if _tz_canonical(organization_registry, workspace_event_store):
                settings = {**settings, **_canonical_timezone(organization_registry, workspace_event_store, service,
                                                              tenant_id=tenant_id, business_id=business_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='business_settings_not_found') from exc
        if unified_settings_enabled():
            if organization_registry is not None:
                try:
                    settings = {**settings, **_organization_payload(organization_registry, tenant_id=tenant_id, business_id=business_id)}
                except ValueError:
                    settings = {**settings, 'organization': None, 'organization_error': 'multiple_organizations_require_explicit_selection'}
            if workspace_event_store is not None:
                settings = {**settings, **_owner_settings_extras(workspace_event_store, tenant_id=tenant_id, business_id=business_id)}
        return settings

    @router.post('/business-workspace/organization', tags=['business-workspace'])
    async def save_owner_organization(http_request: Request) -> dict:
        """P1-25/26: organization requisites through the single OrganizationRegistry writer."""
        principal, tenant_id, business_id = business_owner_scope( request=http_request, auth_bundle=auth_bundle,
        required_scope='provider_control_plane', )
        if not unified_settings_enabled() or organization_registry is None:
            raise HTTPException(status_code=404, detail='organization_settings_disabled')
        body = await json_body(http_request)
        if not set(body) <= {'name', 'organization_type', 'expected_updated_at_ms'} or not str(body.get('name') or '').strip():
            raise HTTPException(status_code=422, detail='organization_fields_invalid')
        key = str(http_request.headers.get('x-idempotency-key') or '').strip()
        if not key or len(key) > 200:
            raise HTTPException(status_code=422, detail='organization_idempotency_key_required')
        actor = str(getattr(principal, 'actor_id', None) or getattr(principal, 'subject', '') or '')
        meta = {'actor_id': actor}  # source is visible in the 'web-org:' idempotency key
        identity = {'tenant_id': tenant_id, 'business_id': business_id, 'idempotency_key': f'web-org:{key}', 'event_metadata': meta}
        name, kind = str(body['name']).strip(), (str(body.get('organization_type') or '').strip() or None)
        from application.organization.registry import business_organization
        try:
            current = business_organization(organization_registry, tenant_id=tenant_id, business_id=business_id)
            expected = body.get('expected_updated_at_ms')
            if current is not None and expected is not None and int(expected) != current.updated_at_ms:
                raise HTTPException(status_code=409, detail='organization_stale_revision')
            if current is None:
                organization_registry.create(organization_id=business_id, name=name, organization_type=kind, **identity)
            else:
                organization_registry.update(organization_id=current.organization_id, name=name, organization_type=kind, **identity)
            return _organization_payload(organization_registry, tenant_id=tenant_id, business_id=business_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)[:120]) from exc

    @router.post('/business-workspace/settings', tags=['business-workspace'])
    async def save_owner_business_settings(http_request: Request) -> dict:
        principal, tenant_id, business_id = business_owner_scope( request=http_request, auth_bundle=auth_bundle,
        required_scope='provider_control_plane', )
        body = await json_body(http_request)
        required = {'business_name', 'activity_description', 'timezone_name', 'expected_revision'}
        canonical = canonical_organization_name_enabled()
        permitted = required | ({"expected_organization_updated_at_ms"} if canonical else set())
        if not isinstance(body, dict) or set(body) - permitted or not required <= set(body):
            raise HTTPException(status_code=422, detail='business_settings_fields_invalid')
        if canonical and organization_registry is None:
            raise HTTPException(status_code=503, detail="organization_owner_unavailable")
        key = str(http_request.headers.get('x-idempotency-key') or '').strip()
        if not key or len(key) > 200:
            raise HTTPException(status_code=422, detail='business_settings_idempotency_key_required')
        actor = str(getattr(principal, "actor_id", None) or getattr(principal, "subject", "") or "")
        tz_owner = _tz_canonical(organization_registry, workspace_event_store)
        try:
            body_tz, intake_tz = body["timezone_name"], body["timezone_name"]
            if tz_owner:  # P5-3: validate first, keep the onboarding value (no dual write), write the Organization after
                from contracts.organization import _timezone

                try:
                    body_tz = _timezone(body_tz) or ""
                except ValueError as exc:
                    raise ValueError("business_settings_timezone_invalid") from exc
                intake_tz = str(service.read_business_settings(tenant_id=tenant_id, business_id=business_id)["timezone_name"])
            if canonical:
                from application.organization.registry import business_organization

                original = service.read_business_settings(tenant_id=tenant_id, business_id=business_id)
                org = business_organization(organization_registry, tenant_id=tenant_id, business_id=business_id)
                expected_org = body.get("expected_organization_updated_at_ms")
                new_name = str(body["business_name"] or "").strip()
                if not 1 <= len(new_name) <= 200:
                    raise ValueError("business_settings_fields_invalid")
                if (org is not None and org.name != new_name
                        and (expected_org is None or isinstance(expected_org, bool)
                             or not isinstance(expected_org, int) or expected_org != org.updated_at_ms)):
                    raise RuntimeError("business_settings_stale_revision")
                # An idempotent intake receipt survives a partially completed
                # Organization update. Retrying the SAME key resumes the latter.
                saved = service.update_business_settings(
                    tenant_id=tenant_id, business_id=business_id, business_name=None,
                    activity_description=body["activity_description"], timezone_name=intake_tz,
                    expected_revision=body["expected_revision"], idempotency_key=key, actor_id=actor,
                )
                updated = _canonical_name_write(
                    organization_registry, tenant_id=tenant_id, business_id=business_id,
                    original_name=str(original["business_name"] or "").strip(), requested_name=new_name,
                    key=key, actor=actor,
                )
                saved = {**saved, "business_name": updated.name, "name_source": "application.organization.registry",
                         "organization_updated_at_ms": updated.updated_at_ms}
            else:
                saved = service.update_business_settings(
                    tenant_id=tenant_id, business_id=business_id,
                    business_name=body["business_name"], activity_description=body["activity_description"],
                    timezone_name=intake_tz, expected_revision=body["expected_revision"],
                    idempotency_key=key, actor_id=actor,
                )
            if tz_owner and body_tz:
                from application.organization.registry import set_business_timezone

                set_business_timezone(organization_registry, tenant_id=tenant_id, business_id=business_id, timezone_name=body_tz,
                                      idempotency_key=f"web-settings-tz:{key}", event_metadata={"actor_id": actor})
                saved = {**saved, **_canonical_timezone(organization_registry, workspace_event_store, service,
                                                        tenant_id=tenant_id, business_id=business_id)}
            return saved
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='business_settings_not_found') from exc
        except ValueError as exc:
            if str(exc) == 'business_settings_idempotency_conflict':
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            if str(exc) == 'business_settings_stale_revision':
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise

    def event_scope(request, tenant_id, business_id, event_id, suffix=""):
        # Never pass a participant key, ticket or e-mail to security telemetry.
        scope = dict(tenant_id=tenant_id, business_id=business_id, event_id=event_id)
        secure(request, '/public-site/events/{tenant_id}/{business_id}/{event_id}' + suffix, scope)
        if event_landing_registry is None:
            raise HTTPException(status_code=404, detail='event_landing_not_found')
        return scope

    @router.get('/public-site/events/{tenant_id}/{business_id}/{event_id}', tags=['public-site'])
    async def public_event_landing(tenant_id: str, business_id: str, event_id: str, http_request: Request) -> dict:
        scope = event_scope(http_request, tenant_id, business_id, event_id)
        try:
            state = event_landing_registry.get(**scope)
            extra = {"registration_open": event_landing_registry.registration_open(tenant_id, business_id, state),
                     "schedule": event_landing_registry.webinar_schedule(tenant_id, business_id, event_id)} if state.webinar else {}
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='event_landing_not_found') from exc
        published = state.public_content()
        if published is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='event_landing_not_published')
        if EventLandingRegistry.reminder_consent_enabled():  # P3-45: the page ASKS; storing needs an explicit yes
            extra['reminder_consent'] = {'version': REMINDER_CONSENT_VERSION, 'text': REMINDER_CONSENT_TEXT}
        return {'ok': True, 'event_id': event_id, 'revision': state.published_revision, 'content': published.to_payload(), **extra}

    @router.post('/public-site/events/{tenant_id}/{business_id}/{event_id}/registrations', tags=['public-site'])
    async def public_event_registration(tenant_id: str, business_id: str, event_id: str, http_request: Request) -> dict:
        scope = event_scope(http_request, tenant_id, business_id, event_id, '/registrations')
        body = await json_body(http_request)
        if set(body) - {'participant_key'} not in ({'email', 'consent'}, {'email', 'consent', 'reminder_consent', 'reminder_consent_version'}):
            raise HTTPException(status_code=422, detail='registration_fields_invalid')
        key = str(http_request.headers.get('x-idempotency-key') or '').strip()
        try:
            return event_landing_registry.register(**scope,
                email=body['email'], consent=body['consent'], idempotency_key=key, participant_key=body.get("participant_key", ""),
                reminder_consent=body.get('reminder_consent') is True, reminder_consent_version=str(body.get('reminder_consent_version') or ''))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='event_landing_not_found') from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post('/public-site/events/{tenant_id}/{business_id}/{event_id}/participant', tags=['public-site'])
    async def public_participant(tenant_id: str, business_id: str, event_id: str, http_request: Request, response: Response):
        scope = event_scope(http_request, tenant_id, business_id, event_id, '/participant')
        body = await json_body(http_request)
        response.headers.update({"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})
        if set(body) not in ({"ticket", "action"}, {"ticket", "action", "position"}, {"ticket", "action", "position", "schedule_revision"}):
            raise HTTPException(status_code=404, detail="registration_unavailable")
        try:
            return event_landing_registry.participant(**scope, **body)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="registration_unavailable") from exc

    @router.post('/public-site/events/{tenant_id}/{business_id}/{event_id}/reminder-consent/revoke', tags=['public-site'])
    async def public_event_reminder_revoke(tenant_id: str, business_id: str, event_id: str, http_request: Request) -> dict:
        scope = event_scope(http_request, tenant_id, business_id, event_id, '/reminder-consent/revoke')
        if not EventLandingRegistry.reminder_consent_enabled():
            raise HTTPException(status_code=404, detail='event_reminder_consent_disabled')
        body = await json_body(http_request)
        if set(body) != {'email'}:
            raise HTTPException(status_code=422, detail='revoke_fields_invalid')
        try:
            rid = event_landing_registry.registration_for_email(**scope, email=str(body['email']))
            event_landing_registry.revoke_reminder_consent(**scope, registration_id=rid, by='participant')
        except KeyError:
            pass  # same answer for unknown addresses: no registration oracle
        return {'ok': True, 'status': 'revoked_if_present'}

    @router.get('/public-site/integrations', tags=['public-site'])
    async def public_site_integrations(http_request: Request) -> dict:
        secure(http_request, '/public-site/integrations', {})
        rows = public_integration_marketplace()
        return {
            'ok': True,
            'items': list(rows),
            'total': len(rows),
            'policy': {
                'initial_sync': 'read_only',
                'write_actions_enabled': False,
                'credential_activation_requires_authenticated_control_plane': True,
            },
        }

    @router.get('/public-site/owner/businesses', tags=['public-site'])
    async def public_site_owner_businesses(http_request: Request) -> dict:
        secure(http_request, '/public-site/owner/businesses', {})
        policy = api_key_policy()
        _, account = _owner_account_identity(request=http_request, policy=policy)
        if account is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='owner_account_session_required')
        owner_account_id, _ = account
        return _org_named(organization_registry, {'ok': True, 'businesses': list(service.list_owner_businesses(owner_account_id=owner_account_id))})

    @router.post('/public-site/cta/start', tags=['public-site'])
    async def public_site_cta_start(http_request: Request, response: Response) -> dict:
        try:
            payload = await http_request.json()
        except Exception:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        secure(http_request, '/public-site/cta/start', payload)
        policy = api_key_policy()
        account_key, account = _owner_account_identity(request=http_request, policy=policy)
        account_id, owner_subject = account if account is not None else (None, None)
        result = service.submit(payload=payload, owner_account_id=account_id, owner_subject=owner_subject)
        owner_session, owner_businesses = None, ()
        if tenant_registry is not None and policy is not None:
            display_name = _display_name(result, organization_registry)
            ensure_tenant_record(tenant_registry, result.tenant_id, display_name=display_name or result.tenant_id)
            record, raw_key = policy.issue_owner_session( tenant_id=result.tenant_id, business_id=result.business_id,
        subject=result.user_id, display_name=display_name, )
            _, raw_resume_key = policy.issue_owner_resume_session( tenant_id=result.tenant_id, business_id=result.business_id, intake_id=result.intake_id, subject=result.user_id,
        display_name=display_name, ttl_seconds=_OWNER_RESUME_TTL_SECONDS, )
            _set_owner_resume_cookie(response=response, request=http_request, raw_key=raw_resume_key)
            if account is None:
                _, account_key = policy.issue_owner_account_session( tenant_id=result.tenant_id, owner_account_id=result.owner_account_id, subject=result.user_id,
        display_name=display_name, ttl_seconds=_OWNER_ACCOUNT_TTL_SECONDS, )
                _set_owner_account_cookie(response=response, request=http_request, raw_key=account_key)
            else:
                _refresh_owner_account_cookie_if_needed( response=response, request=http_request, policy=policy, raw_key=account_key, owner_account_id=result.owner_account_id,
        subject=result.user_id, tenant_id=result.tenant_id, display_name=display_name, )
            response.headers['Cache-Control'] = 'no-store'
            owner_session = _owner_session_payload(record, raw_key, tenant_id=result.tenant_id, business_id=result.business_id)
            owner_businesses = service.list_owner_businesses(owner_account_id=result.owner_account_id)
        return _org_named(organization_registry, _cta_submit_response(result, owner_session, owner_businesses))

    @router.get('/public-site/cta/{intake_id}', tags=['public-site'])
    async def public_site_cta_status(http_request: Request, response: Response, intake_id: str) -> dict:
        secure(http_request, '/public-site/cta/{intake_id}', {'intake_id': intake_id})
        status_payload, owner_session, owner_businesses, policy = service.get_status(intake_id=intake_id), None, (), api_key_policy()
        if not status_payload.found or policy is None:
            return _org_named(organization_registry, _cta_status_response(status_payload, owner_session, owner_businesses))

        account_key, account = _owner_account_identity(request=http_request, policy=policy)
        resumed = None
        if account is not None and account == (status_payload.owner_account_id, status_payload.user_id):
            display_name = _display_name(status_payload, organization_registry)
            resumed = policy.resume_owner_account_business( resume_key=account_key, owner_account_id=status_payload.owner_account_id, subject=status_payload.user_id,
        tenant_id=status_payload.tenant_id, business_id=status_payload.business_id, display_name=display_name, )
            _refresh_owner_account_cookie_if_needed( response=response, request=http_request, policy=policy, raw_key=account_key, owner_account_id=status_payload.owner_account_id,
        subject=status_payload.user_id, tenant_id=status_payload.tenant_id, display_name=display_name, )
            owner_businesses = service.list_owner_businesses(owner_account_id=status_payload.owner_account_id)
        else:
            resume_key = str(http_request.cookies.get(_OWNER_RESUME_COOKIE) or '').strip()
            if resume_key:
                resumed = policy.resume_owner_session( resume_key=resume_key, intake_id=status_payload.intake_id, tenant_id=status_payload.tenant_id,
        business_id=status_payload.business_id, )
                if resumed is not None:
                    _, raw_account_key = policy.issue_owner_account_session( tenant_id=status_payload.tenant_id, owner_account_id=status_payload.owner_account_id, subject=status_payload.user_id,
        display_name=_display_name(status_payload, organization_registry), ttl_seconds=_OWNER_ACCOUNT_TTL_SECONDS, )
                    _set_owner_account_cookie(response=response, request=http_request, raw_key=raw_account_key)
                    owner_businesses = service.list_owner_businesses(owner_account_id=status_payload.owner_account_id)
                else:
                    response.delete_cookie(key=_OWNER_RESUME_COOKIE, path='/', samesite='strict')

        if resumed is not None:
            record, raw_key = resumed
            response.headers['Cache-Control'] = 'no-store'
            owner_session = _owner_session_payload(record, raw_key, tenant_id=status_payload.tenant_id, business_id=status_payload.business_id)
        return _org_named(organization_registry, _cta_status_response(status_payload, owner_session, owner_businesses))
