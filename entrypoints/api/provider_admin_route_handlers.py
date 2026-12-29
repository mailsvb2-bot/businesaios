from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from application.business_autonomy.provider_admin_contract import ProviderCredentialSubmission
from application.business_autonomy.provider_catalog import MESSAGING_GUARDED_WRITE_PROVIDER_KEYS, provider_map
from application.business_autonomy.provider_delivery_truth import provider_approval_completion_truth
from contracts.customer import CustomerNotFound
from contracts.owner_decision_provenance import normalize_owner_decision_provenance
from crm.customer_timeline import CustomerTimelineProjector
from governance.approval_store import build_default_approval_store
from runtime.business_autonomy.bootstrap import build_business_autonomy_guarded_service
from runtime.business_autonomy.provider_payload_normalizers import ProviderPayloadNormalizers
from runtime.messaging.channel_normalizer import normalize_channel
from runtime.wiring import load_archived_decision

CANON_API_PROVIDER_ADMIN_ROUTE_HANDLERS = True
# Backward-compatible symbol; canonical implementation lives in provider_delivery_truth.
_approval_completion_truth = provider_approval_completion_truth
_PROVIDER_MESSAGE_ACTIONS = {f"provider.{key}.message_send": key for key in MESSAGING_GUARDED_WRITE_PROVIDER_KEYS}


def _reject(condition: bool, reason: str) -> None:
    if condition:
        raise RuntimeError(reason)
@dataclass(frozen=True)
class ProviderAdminRouteHandlers:
    service_factory: Any = build_business_autonomy_guarded_service
    approval_store_factory: Any = build_default_approval_store
    decision_loader: Any = load_archived_decision
    approval_completion_handler: Any = None
    customer_event_store: Any = None
    customer_registry: Any = None
    programs: Any = None
    def _programs(self):
        return self.programs() if callable(self.programs) else self.programs
    def _service(self, business_id: str):
        kwargs = {"business_id": business_id}
        if self.customer_event_store is not None:
            kwargs["customer_event_store"] = self.customer_event_store
        if (programs := self._programs()) is not None:
            kwargs["programs"] = programs
        service = self.service_factory(**kwargs)
        return getattr(service, "_provider_admin_service", service)
    def list_provider_catalog(self, *, tenant_id: str, business_id: str) -> dict[str, Any]:
        service = self._service(business_id)
        providers = service.list_provider_definitions()
        statuses = {item.provider_key: item for item in service.list_activation_statuses(tenant_id=tenant_id, business_id=business_id)}
        return {
            "tenant_id": tenant_id,
            "business_id": business_id,
            "providers": [
                {
                    "provider_key": item.provider_key,
                    "title": item.title,
                    "connector_id": item.connector_id,
                    "channel_kind": item.channel_kind.value,
                    "domain": item.domain,
                    "description": item.description,
                    "secret_fields": [
                        {
                            "field_key": field.field_key,
                            "secret_name": field.secret_name,
                            "label": field.label,
                            "placeholder": field.placeholder,
                            "required": field.required,
                            "multiline": field.multiline,
                            "secret_kind": field.secret_kind,
                        }
                        for field in item.secret_fields
                    ],
                    "connected": bool(statuses.get(item.provider_key) and statuses[item.provider_key].connected), "onboarding_ready": bool(statuses.get(item.provider_key) and statuses[item.provider_key].onboarding_ready), "credential_state": "bound" if statuses.get(item.provider_key) and statuses[item.provider_key].secret_fields_bound else "missing", "bound_secret_fields": [] if statuses.get(item.provider_key) is None else [field.field_key for field in item.secret_fields if any(str(name).endswith(f".{field.secret_name}") for name in statuses[item.provider_key].secret_fields_bound)], "external_ref": "" if statuses.get(item.provider_key) is None else str(statuses[item.provider_key].metadata.get("external_ref") or ""), "transport_binding": {} if statuses.get(item.provider_key) is None else dict(statuses[item.provider_key].metadata.get("transport_binding") or {}), "health_probe": {} if statuses.get(item.provider_key) is None else dict(statuses[item.provider_key].metadata.get("health_probe") or {}), "runtime_plan": {} if statuses.get(item.provider_key) is None else dict(statuses[item.provider_key].metadata.get("runtime_plan") or {}), "write_actions_enabled": False,
                    "last_updated_utc": None if statuses.get(item.provider_key) is None else statuses[item.provider_key].last_updated_utc, "actions": {"activate": "/control-plane/provider-admin/activate", "probe": "/control-plane/provider-runtime/live-probe", "read_sync": "/control-plane/provider-runtime/sync", "sync_history": "/control-plane/provider-runtime/sync-history"},
                }
                for item in providers
            ],
        }
    def get_business_customers(self, *, tenant_id: str, business_id: str, customer_id: str = '', actor_id: str = '') -> dict[str, Any]:
        registry = (
            self.customer_registry if self.customer_registry is not None
            else getattr(self._service(business_id), 'customer_registry', None)
        )
        selected = str(customer_id or '').strip()
        rows = [] if registry is None else [
            {**asdict(customer), 'status': customer.status.value, 'identities': [
                {**asdict(identity), 'status': identity.status.value}
                for identity in registry.get_customer(tenant_id=tenant_id, business_id=business_id, customer_id=customer.customer_id).identities
                if identity.status.value == 'active'
            ]}
            for customer in registry.list_customers(tenant_id=tenant_id, business_id=business_id)
        ]
        rows.sort(key=lambda row: (-int(row.get('updated_at_ms') or 0), str(row.get('customer_id') or '')))
        result = {'tenant_id': tenant_id, 'business_id': business_id, 'customers': rows, 'count': len(rows)}
        if not selected:
            return result
        if not any(str(row.get('customer_id') or '') == selected for row in rows):
            raise KeyError('customer_not_found')
        if self.customer_event_store is None:
            return {**result, 'timeline': {'available': False, 'entries': []}}
        try:
            timeline = CustomerTimelineProjector(self.customer_event_store).get(tenant_id=tenant_id, business_id=business_id, customer_id=selected)
        except CustomerNotFound as exc:
            raise KeyError('customer_not_found') from exc
        out = {**result, 'timeline': {'available': True, 'entries': [asdict(item) for item in timeline.entries]}}
        from config.env_flags import env_bool
        if env_bool('BAI_CUSTOMER_CARD_SALES_ENABLED', False):  # default OFF: sales block on the customer card
            out['sales'] = self._customer_sales(tenant_id=tenant_id, business_id=business_id, actor_id=actor_id, customer=next(r for r in rows if str(r.get('customer_id') or '') == selected))
        return out
    def get_sales_sources(self, *, tenant_id: str, business_id: str, requested: str = '') -> dict[str, Any]:
        """Sales Center sources (read-only): channel pipeline + CRMs with confirmed live reads."""
        from application.business_autonomy.provider_truth_matrix import sales_source_provider_keys
        from application.business_flows import cockpit_sales as sales_center
        from application.business_flows import sales
        from application.business_flows.projection import flow_rows
        keys = sales_source_provider_keys()
        catalog = list(self.list_provider_catalog(tenant_id=tenant_id, business_id=business_id).get('providers') or [])
        import time

        now = int(time.time() * 1000)
        rows = [] if self.customer_event_store is None else [(ts,p) for ts,p in flow_rows(self.customer_event_store, tenant_id=tenant_id, business_id=business_id, event_type='sales_pipeline@v1', strict=True) if ts <= now]
        st = sales.replay([payload for _, payload in rows])
        connected = [str(p.get('provider_key')) for p in catalog if p.get('connected') and p.get('provider_key') in keys['channels']]
        sources = [{**sales_center.channel_source(leads=st.leads, last_fact_ms=rows[-1][0] if rows else None, connected_channels=connected),
                    'funnel': sales_center.pipeline_funnel(rows, now_ms=now)}]
        for provider in (p for p in catalog if p.get('provider_key') in keys['crm']):
            history = list(self.list_provider_sync_history(tenant_id=tenant_id, business_id=business_id, provider_key=str(provider['provider_key']), limit=50).get('history') or []) if provider.get('connected') else []
            sources.append({**sales_center.crm_source(provider=provider, history=history),
                            'funnel': self._deal_funnel(tenant_id=tenant_id, business_id=business_id, provider_key=str(provider['provider_key']), now_ms=now) if provider.get('connected') else None})
        return {'tenant_id': tenant_id, 'business_id': business_id, **sales_center.choose(sources, str(requested or '').strip())}
    def _deal_funnel(self, *, tenant_id: str, business_id: str, provider_key: str, now_ms: int) -> dict[str, Any] | None:
        """CRM funnel over canonical Deal facts (DealRegistry projection) via the provider stage map."""
        from application.business_flows import cockpit_sales as sales_center
        from application.deal.registry import DealProjector
        if self.customer_event_store is None:
            return None
        try:
            deals = list(DealProjector(self.customer_event_store).list_for_business(tenant_id=tenant_id, business_id=business_id))
        except Exception:
            return None
        return sales_center.deal_funnel(deals, provider_key=provider_key, now_ms=now_ms)
    def _customer_sales(self, *, tenant_id: str, business_id: str, customer: Mapping[str, Any], actor_id: str = "") -> dict[str, Any]:
        import time

        from application.business_flows import cockpit_sales, sales, sales_ai
        try:
            facts, consent = sales_ai.read_snapshot(self.customer_event_store, tenant_id, business_id)
            st = sales.replay(facts)
        except Exception:
            return {'available': False, 'leads': []}
        leads = [row for row in cockpit_sales.customer_sales_view(st, list(customer.get('identities') or []), now_ms=int(time.time() * 1000)) if sales_ai.customer_bound(self.customer_event_store, tenant_id, business_id, customer.get('customer_id'), st.leads[row['lead_id']])]
        from application.decisioning.authenticated_command import durable_experiment_owner
        provider = sales_ai.provider_key()
        owner = durable_experiment_owner(self.customer_event_store, tenant_id, business_id, actor_id)
        for row in leads:
            lead = st.leads[row["lead_id"]]
            coordinates = sales_ai.source_coordinates(self.customer_event_store, tenant_id, business_id, customer.get("customer_id"), lead, facts, consent, provider) if owner else None
            row["ai_draft"] = (sales_ai.current_review(lead, facts, consent, business_id, provider).get("text") or None) if owner else None
            row["ai_triage"] = sales_ai.triage_status(lead,facts,consent,business_id,provider) if coordinates else ""
            row["ai_source_action"] = {"actor_id":actor_id,"arg":coordinates} if coordinates and row["ai_triage"] == "новое сообщение — ждёт Вашего решения" else None
        return {'available': True, 'leads': leads, 'source': 'sales_pipeline@v1'}
    def get_team(self, *, tenant_id: str, actor_id: str, business_id: str = "") -> dict[str, Any]:
        """P1-27: staff cards from the event-sourced RBAC (admin_role_set / admin_perm_set), read-only."""
        from core.admin.roles_read_model import team_cards

        view = team_cards(self.customer_event_store, tenant_id=tenant_id, business_id=business_id)
        return {'tenant_id': tenant_id, 'actor_id': actor_id, 'business_id': business_id, **view,
                'change_actions': {'role': 'admin_set_role@v1', **({} if business_id else {'permission': 'admin_set_perm@v1'})},
                'change_endpoint': '/actions/execute', 'approval_required': True}
    def preview_account_consolidation(self, *, tenant_id: str, business_id: str, actor_id: str, source_user_id: str, target_user_id: str) -> dict[str, Any]:
        from application.organization.account_review import require_account_review_scope
        from core.admin.roles_read_model import account_consolidation_preview

        require_account_review_scope(self.customer_event_store, tenant_id=tenant_id, business_id=business_id, actor_id=actor_id)
        return account_consolidation_preview(self.customer_event_store, tenant_id=tenant_id,
            business_id=business_id, source_user_id=source_user_id, target_user_id=target_user_id, requester_id=actor_id)
    def account_consolidation_review(self, *, tenant_id: str, business_id: str, actor_id: str,
                                     action: str, body: Mapping[str, Any]) -> dict[str, Any]:
        from application.organization.account_review import review_account_consolidation

        return review_account_consolidation(self.customer_event_store, tenant_id=tenant_id, business_id=business_id,
                                            actor_id=actor_id, action=action, body=body)
    def get_tariff_history(self, *, tenant_id: str, business_id: str) -> dict[str, Any]:
        """P1-29: governed tariff changes of this business (versions, approvals, authors), read-only."""
        from core.admin.read_models.pricing import pricing_change_history

        rows = pricing_change_history(self.customer_event_store, tenant_id=tenant_id, business_id=business_id, limit=50)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'changes': rows,
                'source': 'admin_pricing_change_requested/applied/rejected'}
    def get_ai_budget(self, *, tenant_id: str) -> dict[str, Any]:
        """P1-32: AI token spend vs caps (tenant-wide budget owner core.llm.budget), read-only."""
        from core.admin.read_models.analytics_dashboard import ai_budget_overview

        if self.customer_event_store is None:
            return {'tenant_id': tenant_id, 'available': False, 'periods': []}
        return ai_budget_overview(self.customer_event_store, tenant_id=tenant_id)
    def get_recovery(self, *, tenant_id: str, business_id: str, limit: int = 50) -> dict[str, Any]:
        """P1-36: provider actions that need recovery attention for this business, read-only."""
        from reliability.recovery_orchestrator import RECOVERY_ALLOWED_ACTIONS, classify_provider_recovery

        groups: dict[str, list[dict[str, Any]]] = {name: [] for name in RECOVERY_ALLOWED_ACTIONS}
        errors: list[str] = []
        connected = [str(row.get('provider_key') or '') for row in self.list_provider_catalog(tenant_id=tenant_id, business_id=business_id).get('providers', ()) if row.get('connected')]
        for provider_key in sorted(filter(None, connected)):
            try:
                jobs = {str(job.get('job_id') or ''): job for job in self.list_provider_queue_jobs(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit).get('jobs', ())}
                history = list(self.list_provider_sync_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit).get('history', ()))
            except Exception:  # noqa: BLE001 - one broken provider must not hide the others
                errors.append(provider_key)
                continue
            seen: set[str] = set()
            for row in history:
                job_id = str(row.get('queue_job_id') or '')
                seen.add(job_id)
                job = jobs.get(job_id)
                kind = classify_provider_recovery(job=job, truth=provider_approval_completion_truth(provider_key=provider_key, result=row))
                if kind:
                    groups[kind].append({'provider_key': provider_key, 'job_id': job_id or None, 'operation': row.get('operation'), 'status': row.get('status'),
                                         'attempts': (job or {}).get('attempts'), 'at': row.get('recorded_at') or row.get('completed_at') or row.get('created_at'),
                                         'error': str(dict(row.get('error') or {}).get('category') or ''), 'allowed_actions': list(RECOVERY_ALLOWED_ACTIONS[kind])})
            for job_id, job in jobs.items():
                if job_id in seen or not (kind := classify_provider_recovery(job=job)):
                    continue
                groups[kind].append({'provider_key': provider_key, 'job_id': job_id, 'operation': dict(job.get('payload') or {}).get('operation'), 'status': job.get('state'),
                                     'attempts': job.get('attempts'), 'at': job.get('run_at'), 'error': '', 'allowed_actions': list(RECOVERY_ALLOWED_ACTIONS[kind])})
        return {'tenant_id': tenant_id, 'business_id': business_id, 'groups': groups, 'counts': {k: len(v) for k, v in groups.items()},
                'unavailable_providers': errors,
                # Telegram ingress dead-letter is per bot token (platform-level): operators only.
                'telegram_dead_letter': {'visible': False, 'reason': 'platform_only', 'endpoint': '/control-plane/recovery/telegram-dead-letter'}}
    def get_communications(self, *, tenant_id: str, business_id: str) -> dict[str, Any]:
        """P1-22: web communications center over existing message/provider owners (read-only)."""
        from application.business_autonomy.provider_catalog import MESSAGING_GUARDED_WRITE_PROVIDER_KEYS
        from application.business_flows import cockpit_sales as communications_center
        from runtime.messaging.message_registry import MessageProjector

        service = self._service(business_id)
        connected = {str(row.get('provider_key')) for row in self.list_provider_catalog(tenant_id=tenant_id, business_id=business_id).get('providers', ()) if row.get('connected')}
        providers = {key: (service.list_provider_sync_history(tenant_id=tenant_id, business_id=business_id, provider_key=key, limit=communications_center.COMMS_LIMIT),
                           service.list_provider_queue_jobs(tenant_id=tenant_id, business_id=business_id, provider_key=key, limit=communications_center.COMMS_LIMIT))
                     for key in sorted(MESSAGING_GUARDED_WRITE_PROVIDER_KEYS & connected)}
        messages = MessageProjector(self.customer_event_store).list_for_business(tenant_id=tenant_id, business_id=business_id) if self.customer_event_store is not None else ()
        from interfaces.web.chat_widget.runner_components import web_chat_delivery_status

        return {'tenant_id': tenant_id, 'business_id': business_id, 'providers': sorted(providers),
                'web_chat': web_chat_delivery_status(), **communications_center.communications_view(messages=messages, providers=providers)}
    def list_provider_secret_history(self, *, tenant_id: str, business_id: str, provider_key: str) -> dict[str, Any]:
        rows = self._service(business_id).list_provider_secret_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'versions': list(rows)}
    def rollback_provider_secret(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        result = self._service(str(data.get('business_id') or '').strip()).rollback_provider_secret_version(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), secret_name=str(data.get('secret_name') or '').strip(), version=str(data.get('version') or '').strip(), requested_by=str(data.get('requested_by') or 'admin_console').strip() or 'admin_console')
        status = result['status']
        return {'rollback': dict(result['rollback']), 'status': {'tenant_id': status.tenant_id, 'business_id': status.business_id, 'provider_key': status.provider_key, 'connected': status.connected, 'last_updated_utc': status.last_updated_utc, 'metadata': dict(status.metadata)}}
    def get_provider_runtime_routes(self, *, provider_key: str) -> dict[str, Any]:
        return self._service('default-business').describe_provider_runtime_routes(provider_key=provider_key)
    def probe_provider_live(self, *, tenant_id: str, business_id: str, provider_key: str, mode: str = 'dry_run') -> dict[str, Any]:
        return self._service(business_id).probe_provider_live(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, mode=mode)
    def paginate_provider_sync(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        return self._service(str(data.get('business_id') or '').strip()).paginate_provider_sync(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), operation=str(data.get('operation') or '').strip(), mode=str(data.get('mode') or 'dry_run').strip() or 'dry_run', payload=dict(data.get('payload') or {}), max_pages=int(data.get('max_pages', 3) or 3))
    def mark_provider_secret_compromised(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        result = self._service(str(data.get('business_id') or '').strip()).mark_provider_secret_compromised(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), secret_name=str(data.get('secret_name') or '').strip(), requested_by=str(data.get('requested_by') or 'admin_console').strip() or 'admin_console', reason=str(data.get('reason') or 'suspected_compromise').strip() or 'suspected_compromise')
        status = result['status']
        return {'compromise': dict(result['compromise']), 'status': {'tenant_id': status.tenant_id, 'business_id': status.business_id, 'provider_key': status.provider_key, 'connected': status.connected, 'last_updated_utc': status.last_updated_utc, 'metadata': dict(status.metadata)}}
    def schedule_provider_retry(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        return self._service(str(data.get('business_id') or '').strip()).schedule_provider_retry(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), operation=str(data.get('operation') or '').strip(), category=str(data.get('category') or '').strip(), retryable=bool(data.get('retryable', True)))
    def list_provider_retry_jobs(self, *, tenant_id: str, business_id: str, provider_key: str, limit: int = 20) -> dict[str, Any]:
        rows = self._service(business_id).list_provider_retry_jobs(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'jobs': list(rows)}
    def list_provider_export_history(self, *, tenant_id: str, business_id: str, provider_key: str, limit: int = 20) -> dict[str, Any]:
        rows = self._service(business_id).list_provider_export_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'exports': list(rows)}
    def activate_provider(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        submission = ProviderCredentialSubmission(tenant_id=str(data.get("tenant_id") or "").strip(), business_id=str(data.get("business_id") or "").strip(), provider_key=str(data.get("provider_key") or "").strip(), ownership_key=str(data.get("ownership_key") or "").strip(), requested_by=str(data.get("requested_by") or "admin_console").strip() or "admin_console", external_ref=str(data.get("external_ref") or "").strip(), region=None if data.get("region") in {None, ""} else str(data.get("region")), metadata=dict(data.get("metadata") or {}), secrets={str(k): str(v) for k, v in dict(data.get("secrets") or {}).items()})
        status = self._service(submission.business_id).activate_provider(submission)
        return {"tenant_id": status.tenant_id, "business_id": status.business_id, "provider_key": status.provider_key, "connected": status.connected, "connector_id": status.connector_id, "channel_kind": status.channel_kind, "secret_fields_bound": list(status.secret_fields_bound), "persistent_surfaces": list(status.persistent_surfaces), "governance_enabled": status.governance_enabled, "onboarding_ready": status.onboarding_ready, "last_updated_utc": status.last_updated_utc, "metadata": dict(status.metadata)}
    def revoke_provider(self, *, tenant_id: str, business_id: str, provider_key: str, requested_by: str = 'admin_console') -> dict[str, Any]:
        status = self._service(business_id).revoke_provider(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, requested_by=requested_by)
        return {'tenant_id': status.tenant_id, 'business_id': status.business_id, 'provider_key': status.provider_key, 'connected': status.connected, 'onboarding_ready': status.onboarding_ready, 'last_updated_utc': status.last_updated_utc, 'metadata': dict(status.metadata)}
    def reconnect_provider(self, *, tenant_id: str, business_id: str, provider_key: str, requested_by: str = 'admin_console', probe_mode: str = 'dry_run', activate_runtime: bool = False) -> dict[str, Any]:
        status = self._service(business_id).reconnect_provider(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, requested_by=requested_by, probe_mode=probe_mode, activate_runtime=activate_runtime)
        return {'tenant_id': status.tenant_id, 'business_id': status.business_id, 'provider_key': status.provider_key, 'connected': status.connected, 'onboarding_ready': status.onboarding_ready, 'last_updated_utc': status.last_updated_utc, 'metadata': dict(status.metadata)}
    def rotate_provider(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        tenant_id = str(data.get('tenant_id') or '').strip()
        business_id = str(data.get('business_id') or '').strip()
        provider_key = str(data.get('provider_key') or '').strip()
        requested_by = str(data.get('requested_by') or 'admin_console').strip() or 'admin_console'
        secrets = {str(k): str(v) for k, v in dict(data.get('secrets') or {}).items()}
        status = self._service(business_id).rotate_provider_secrets(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, secrets=secrets, requested_by=requested_by)
        return {'tenant_id': status.tenant_id, 'business_id': status.business_id, 'provider_key': status.provider_key, 'connected': status.connected, 'onboarding_ready': status.onboarding_ready, 'last_updated_utc': status.last_updated_utc, 'metadata': dict(status.metadata)}
    def trigger_provider_sync(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        return self._service(str(data.get('business_id') or '').strip()).trigger_provider_sync(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), operation=str(data.get('operation') or '').strip(), mode=str(data.get('mode') or 'dry_run').strip() or 'dry_run', payload=dict(data.get('payload') or {}))
    def ingest_provider_webhook(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        headers = {str(k): str(v) for k, v in dict(data.get('headers') or {}).items()}
        body = bytes(raw) if isinstance((raw := data.get('body') or b''), bytes | bytearray) else str(raw).encode('utf-8')
        return self._service(str(data.get('business_id') or '').strip()).ingest_provider_webhook(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), headers=headers, body=body, event_key=str(data.get('event_key') or '').strip(), topic=str(data.get('topic') or '').strip(), owner_id=str(data.get('owner_id') or 'provider_admin').strip() or 'provider_admin')
    def enqueue_provider_sync(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        return self._service(str(data.get('business_id') or '').strip()).enqueue_provider_sync(tenant_id=str(data.get('tenant_id') or '').strip(), business_id=str(data.get('business_id') or '').strip(), provider_key=str(data.get('provider_key') or '').strip(), operation=str(data.get('operation') or '').strip(), mode=str(data.get('mode') or 'live').strip() or 'live', payload=dict(data.get('payload') or {}))
    def resume_approved_message(self, *, tenant_id: str, approval_id: str, resolve_only: bool = False) -> dict[str, Any]:
        record = self.approval_store_factory().get(str(approval_id).strip())
        if record is None:
            raise ValueError(f'approval not found: {approval_id}')
        _reject(str(record.request.tenant_id) != str(tenant_id), 'cross_tenant_provider_approval_resume_forbidden')
        _reject(str(getattr(record.status, 'value', record.status)) != 'approved', f'provider_approval_not_approved:{getattr(record.status, "value", record.status)}')
        request_metadata = dict(record.request.metadata or {})
        provenance_raw = request_metadata.get('decision_provenance')
        decision_provenance = normalize_owner_decision_provenance(provenance_raw)
        _reject(provenance_raw is not None and not decision_provenance, 'provider_approval_decision_provenance_invalid')
        action_name, decision_id = str(request_metadata.get('action_name') or '').strip(), str(request_metadata.get('decision_id') or '').strip()
        provider_key = _PROVIDER_MESSAGE_ACTIONS.get(action_name)
        _reject(provider_key is None, f'approval_not_provider_message_send:{action_name}')
        _reject(not decision_id, 'provider_approval_decision_id_missing')
        envelope = self.decision_loader(tenant_id=str(tenant_id), decision_id=decision_id)
        decision = getattr(envelope, 'decision', None)
        _reject(decision is None or str(getattr(decision, 'decision_id', '') or '') != decision_id, 'provider_approval_decision_archive_mismatch')
        archived_payload = dict(getattr(decision, 'payload', {}) or {})
        _reject(str(archived_payload.get('tenant_id') or tenant_id) != str(tenant_id), 'provider_approval_resume_tenant_mismatch')
        resume_context = request_metadata.get('approval_resume_context')
        _reject(not isinstance(resume_context, Mapping) and str(getattr(decision, 'action', '') or '') != 'send_message@v1', 'provider_approval_resume_requires_send_message_v1')
        provider_payload: dict[str, Any] | None = None
        if isinstance(resume_context, Mapping):
            context = dict(resume_context)
            _reject(str(context.get('provider_key') or '').strip() != provider_key, 'provider_approval_resume_provider_mismatch')
            _reject(str(context.get('operation') or '').strip() != 'message_send', 'provider_approval_resume_operation_mismatch')
            business_id = str(context.get('business_id') or '').strip()
            approved_payload = context.get('payload')
            _reject(not isinstance(approved_payload, Mapping), 'provider_approval_resume_payload_missing')
            provider_payload = dict(approved_payload)
            _reject(any(str(key).startswith('_') for key in provider_payload), 'provider_approval_resume_payload_contains_internal_controls')
        else:
            expected_channel = provider_map()[provider_key].messaging_channel
            business_id = str(archived_payload.get('business_id') or '').strip()
            _reject(normalize_channel(str(archived_payload.get('channel') or '')) != expected_channel, 'provider_approval_resume_channel_mismatch')
            _reject(provider_key in {'slack_messaging', 'discord_messaging'} and not str(archived_payload.get('channel_id') or '').strip(), 'provider_approval_resume_channel_id_missing')
        _reject(not business_id, 'provider_approval_resume_business_id_missing')
        if decision_provenance:
            _reject(str(decision_provenance.get('tenant_id') or '') != str(tenant_id), 'provider_approval_decision_provenance_tenant_mismatch')
            _reject(str(decision_provenance.get('business_id') or '') != business_id, 'provider_approval_decision_provenance_business_mismatch')
        if resolve_only:
            return {'business_id': business_id}
        service = self._service(business_id)
        if provider_payload is None:
            provider_payload = ProviderPayloadNormalizers().normalize_outbound(provider=service.provider_registry.get(provider_key), operation='message_send', payload={'user_id': str(archived_payload.get('user_id') or archived_payload.get('recipient') or archived_payload.get('email') or ''), 'text': str(archived_payload.get('text') or archived_payload.get('body') or ''), **({'subject': archived_payload.get('subject')} if archived_payload.get('subject') else {}), **{key: archived_payload[key] for key in ('peer_id', 'chat_id', 'random_id', 'channel_id') if archived_payload.get(key) not in {None, ''}}})
        provider_payload = {**provider_payload, **({'_decision_provenance': decision_provenance} if decision_provenance else {}), '_approval': {'decision_id': decision_id, 'execution_id': str(record.request.subject_id), 'approval_id': str(record.request.approval_id)}}
        completion = request_metadata.get('approval_completion_context')
        completion = dict(completion) if isinstance(completion, Mapping) else {}
        from application.commerce.phase18_program_lesson_delivery import (
            is_program_lesson_decision,
            validate_program_lesson_binding,
        )
        program_binding = completion.get("program_lesson")
        _reject(is_program_lesson_decision(tenant_id, decision_id) != isinstance(program_binding, Mapping),
                "program_lesson_approval_context_missing_or_unexpected")
        if program_binding is not None:
            validate_program_lesson_binding(self._programs(), tenant_id, business_id, provider_key, provider_payload, program_binding, decision_id)
        _reject(getattr(decision, 'action', '') == 'event_series@v1' and archived_payload.get('op') == 'pub_send' and provider_key in {'line_messaging', 'viber_messaging', 'instagram_messaging', 'messenger_messaging', 'slack_messaging'} and 'event_campaign' not in completion, 'event_campaign_approval_context_missing')
        if 'event_campaign' in completion:
            from application.business_flows.event_consent import validate_approved_campaign
            validate_approved_campaign(self.customer_event_store, tenant_id, business_id, provider_key, provider_payload,
                                       completion['event_campaign'], decision=decision)
        booking_action = getattr(decision, 'action', '') == 'bookings@v1'
        customer_reply = completion.get('program_customer_reply')
        if customer_reply is not None:
            _reject(not booking_action or not isinstance(customer_reply, Mapping)
                    or archived_payload.get('op') not in {'programs_list', 'program_detail', 'program_complete', 'orders_list', 'list', 'book', 'mine', 'cancel', 'home'}
                    or archived_payload.get('business_id') != business_id or archived_payload.get('channel') != provider_map()[provider_key].messaging_channel
                    or archived_payload.get('user_id') != customer_reply.get('recipient') or archived_payload.get('provider_account_id') != customer_reply.get('account'), 'program_customer_reply_decision_mismatch')
            from application.commerce.phase18_program_lesson_delivery import validate_program_customer_reply
            validate_program_customer_reply(self.customer_event_store, tenant_id, business_id, provider_key, provider_payload, customer_reply)
        message = str(provider_payload.get('message') or provider_payload.get('text') or '')
        event_room = completion.get('event_participant_room')
        from application.business_autonomy.provider_messaging_binding import (
            PRIVATE_EVENT_RECIPIENTS,
            line_text_message,
        )
        _reject(getattr(decision, 'action', '') == 'event_series@v1' and archived_payload.get('op') in {'pub_room', 'pub_offer'}
                and archived_payload.get('channel') in {*PRIVATE_EVENT_RECIPIENTS, 'telegram', 'vk', 'max'} and (line_text_message(provider_payload) if provider_key == 'line_messaging' else message).startswith(('🔴', 'Предложение ·')) and event_room is None,
                'event_participant_room_approval_context_missing')
        if event_room is not None:
            from application.business_flows.event_owner_flow import validate_approved_participant_room
            validate_approved_participant_room(self.customer_event_store, tenant_id, business_id, provider_key, provider_payload, event_room, decision=decision)
        for kind, starts in (('booking_reminder', ('⏰ Напоминание',)), ('booking_notice', ('✅ Вы записаны:', '❎ Запись отменена:', '🔁 Время изменено:', '✏️ Условия записи изменены.'))):
            binding = completion.get(kind)
            _reject(booking_action and (line_text_message(provider_payload) if provider_key == "line_messaging" else message).startswith(starts) and binding is None, kind+'_approval_context_missing')
            if binding is not None:
                _reject(not booking_action, kind+'_approval_decision_mismatch')
                from application.business_flows.bookings import validate_approved_reminder
                validate_approved_reminder(self.customer_event_store, tenant_id, business_id, provider_key, provider_payload, binding, notice=kind=='booking_notice')
        followup = completion.get('sales_followup')
        _reject(getattr(decision, 'action', '') == 'sales_pipeline@v1' and archived_payload.get('op') in {'followup_dispatch', 'crm_followup'} and followup is None, 'sales_followup_approval_context_missing')
        if followup is not None:
            _reject(getattr(decision, 'action', '') != 'sales_pipeline@v1' or archived_payload.get('op') not in {'followup_dispatch', 'crm_followup'}, 'sales_followup_approval_decision_mismatch')
            from application.business_flows.followup_execution import validate_approved_followup
            validate_approved_followup(self.customer_event_store, tenant_id, business_id, provider_key, provider_payload, followup)
        execution = service.execute_queued_provider_sync(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, operation='message_send', mode='live', payload=provider_payload, worker_id='provider-approval-resume', approval_completion_context=completion or None)
        result = dict(execution.get('result') or {})
        delivered, ambiguous, terminal_non_delivery = provider_approval_completion_truth(provider_key=provider_key, result=result)
        if callable(self.approval_completion_handler) and (delivered or terminal_non_delivery or ambiguous):
            self.approval_completion_handler(tenant_id=str(tenant_id), approval_id=str(record.request.approval_id), dedup_key=str(completion.get('dedup_key') or ''), reservation_id=str(completion.get('reservation_id') or ''), delivered=delivered, ambiguous=ambiguous)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'approval_id': record.request.approval_id, 'decision_id': decision_id, **({'decision_provenance': decision_provenance} if decision_provenance else {}), 'execution': execution}
    def resolve_approved_message_business_id(self, *, tenant_id: str, approval_id: str) -> str:
        return str(self.resume_approved_message(tenant_id=tenant_id, approval_id=approval_id, resolve_only=True)['business_id'])
    def approved_message_completion_dispositions(self, *, tenant_id: str, business_id: str, candidates: tuple[Mapping[str, Any], ...]) -> dict[str, str]:
        service = self._service(business_id)
        identities = {str(row.get('approval_id') or ''): (_PROVIDER_MESSAGE_ACTIONS.get(str(row.get('action_name') or '')), str(row.get('subject_fingerprint') or '').strip()) for row in candidates}
        identities = {approval_id: (provider_key, f'provider-sync-{provider_key}-{fingerprint[:32]}') for approval_id, (provider_key, fingerprint) in identities.items() if approval_id and provider_key and fingerprint}
        histories = {provider_key: service.find_provider_sync_history_jobs(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, queue_job_ids=tuple(job_id for candidate_provider, job_id in identities.values() if candidate_provider == provider_key)) for provider_key in {provider_key for provider_key, _ in identities.values()}}
        def disposition(provider_key: str, row: Mapping[str, Any] | None) -> str:
            delivered, ambiguous, terminal = provider_approval_completion_truth(provider_key=provider_key, result=row or {})
            return 'delivered' if delivered else 'terminal_non_delivery' if terminal else 'ambiguous' if ambiguous else 'unknown'
        return {approval_id: disposition(provider_key, histories.get(provider_key, {}).get(job_id)) for approval_id, (provider_key, job_id) in identities.items()}
    def tick_provider_sync_queue(self, *, tenant_id: str, worker_id: str = 'provider-runtime-worker') -> dict[str, Any]:
        return self._service('default-business').tick_provider_sync_queue(tenant_id=tenant_id, worker_id=worker_id)
    def list_provider_queue_jobs(self, *, tenant_id: str, business_id: str | None = None, provider_key: str, limit: int = 50) -> dict[str, Any]:
        service_business_id = str(business_id or 'default-business').strip()
        rows = self._service(service_business_id).list_provider_queue_jobs(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'jobs': list(rows)}
    def list_provider_sync_history(self, *, tenant_id: str, business_id: str, provider_key: str, limit: int = 50) -> dict[str, Any]:
        rows = self._service(business_id).list_provider_sync_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'history': list(rows)}
    def list_provider_runtime_incidents(self, *, tenant_id: str, business_id: str, provider_key: str, limit: int = 50) -> dict[str, Any]:
        rows = self._service(business_id).list_provider_runtime_incidents(tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit)
        return {'tenant_id': tenant_id, 'business_id': business_id, 'provider_key': provider_key, 'incidents': list(rows)}
    def describe_provider_response_parser(self, *, provider_key: str) -> dict[str, Any]:
        return self._service('default-business').describe_provider_response_parser(provider_key=provider_key)
    def describe_provider_live_client(self, *, provider_key: str) -> dict[str, Any]:
        return self._service('default-business').describe_provider_live_client(provider_key=provider_key)
    def dispatch_provider_queue(self, *, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.enqueue_provider_sync(payload=payload)
    def tick_provider_queue(self, *, tenant_id: str) -> dict[str, Any]:
        return self.tick_provider_sync_queue(tenant_id=tenant_id)
    def get_provider_live_client(self, *, provider_key: str) -> dict[str, Any]:
        return self.describe_provider_live_client(provider_key=provider_key)
    def get_provider_queue_metrics(self, *, tenant_id: str) -> dict[str, Any]:
        return self._service('default-business').get_provider_queue_metrics(tenant_id=tenant_id)

__all__ = ["CANON_API_PROVIDER_ADMIN_ROUTE_HANDLERS", "ProviderAdminRouteHandlers"]
