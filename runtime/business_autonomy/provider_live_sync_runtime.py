from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Protocol

from application.business_autonomy.provider_admin_contract import ProviderDefinition
from application.business_autonomy.provider_runtime_contract import ProviderSyncRunResult
from connectors.platform.connector_quota_guard import ConnectorQuotaGuard
from contracts.owner_decision_provenance import normalize_owner_decision_provenance
from runtime.business_autonomy.provider_connector_health import (
    PROVIDER_HEALTH_CONNECTION_BLOCKING_STATUSES,
    ProviderConnectorHealthService,
)
from runtime.business_autonomy.provider_error_taxonomy import ProviderErrorTaxonomy
from runtime.business_autonomy.provider_incident_registry import FileProviderIncidentRegistry
from runtime.business_autonomy.provider_media import public_provider_media_payload
from runtime.business_autonomy.provider_response_parsers import ProviderResponseParsers
from runtime.business_autonomy.provider_retry_policy import ProviderRetryPolicy
from runtime.business_autonomy.provider_runtime_audit import ProviderRuntimeAuditRecorder
from runtime.business_autonomy.provider_runtime_export_bridge import ProviderRuntimeExportBridge
from runtime.business_autonomy.provider_runtime_observability import ProviderRuntimeObservability
from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
from runtime.business_autonomy.provider_sync_history import ProviderSyncHistory
from runtime.business_autonomy.provider_sync_runtime import ProviderSyncRuntimePlanner
from runtime.business_autonomy.provider_transport_bindings import ProviderTransportBindings
from security.secret_vault import SecretVault

CANON_PROVIDER_LIVE_SYNC_RUNTIME = True


def _vk_random_id_for_queue_job(queue_job_id: str) -> int:
    job_id = str(queue_job_id or '').strip()
    if not job_id:
        raise ValueError('queue_job_id is required for VK provider idempotency')
    digest = hashlib.sha256(f'vk-message-send:{job_id}'.encode()).digest()
    value = int.from_bytes(digest[:4], 'big') & 0x7FFFFFFF
    return value or 1


class ProviderTransportPort(Protocol):
    def execute(self, *, provider: ProviderDefinition, tenant_id: str, business_id: str, operation: str, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class ProviderLiveSyncRuntime:
    secret_vault: SecretVault
    transports: Mapping[str, ProviderTransportPort] = field(default_factory=dict)
    error_taxonomy: ProviderErrorTaxonomy = field(default_factory=ProviderErrorTaxonomy)
    audit_recorder: ProviderRuntimeAuditRecorder = field(default_factory=ProviderRuntimeAuditRecorder.in_memory)
    observability: ProviderRuntimeObservability = field(default_factory=ProviderRuntimeObservability)
    export_bridge: ProviderRuntimeExportBridge = field(default_factory=ProviderRuntimeExportBridge)
    retry_policy: ProviderRetryPolicy = field(default_factory=ProviderRetryPolicy)
    response_parsers: ProviderResponseParsers = field(default_factory=ProviderResponseParsers)
    sync_history: ProviderSyncHistory = field(default_factory=ProviderSyncHistory)
    incident_registry: FileProviderIncidentRegistry = field(default_factory=FileProviderIncidentRegistry)
    write_guard: ProviderRuntimeWriteGuard = field(default_factory=ProviderRuntimeWriteGuard)
    connector_quota_guard: ConnectorQuotaGuard | None = None
    customer_event_store: Any | None = None

    def describe_runner(self, provider: ProviderDefinition) -> dict[str, Any]:
        planner = ProviderSyncRuntimePlanner().describe(provider)
        binding = ProviderTransportBindings().describe(provider)
        return {
            'provider_key': provider.provider_key, 'transport_bound': provider.provider_key in self.transports,
            'dry_run_supported': True, 'live_run_supported': provider.provider_key in self.transports, 'live_read_supported': provider.provider_key in self.transports and bool(binding.get('live_read_ready', binding.get('live_ready'))),
            'operations': list(planner.operations), 'read_operations': list(planner.read_operations), 'write_operations': list(planner.write_operations),
            'write_guard': {'enabled': True, 'source': 'runtime.business_autonomy.provider_runtime_write_guard', 'truth_source': 'application.business_autonomy.provider_truth_matrix', 'fail_closed': True},
            'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider),
        }

    def _finalize_result(self, *, tenant_id: str, business_id: str, provider: ProviderDefinition, operation: str, mode: str, result: ProviderSyncRunResult, payload: Mapping[str, Any]) -> ProviderSyncRunResult:
        raw_payload = dict(payload or {})
        decision_provenance = normalize_owner_decision_provenance(raw_payload.pop('_decision_provenance', None))
        refs = self.audit_recorder.record_sync_run(tenant_id=tenant_id, business_id=business_id, provider_key=provider.provider_key, operation=operation, mode=mode, status=result.status, accepted=result.accepted, payload=raw_payload, metadata={**dict(result.metadata), **({'decision_provenance': decision_provenance} if decision_provenance else {})})
        export_refs = self.export_bridge.export_runtime_event(tenant_id=str(tenant_id), business_id=str(business_id), provider_key=provider.provider_key, event_kind='sync', payload={'operation': operation, 'mode': mode, 'status': result.status, 'accepted': result.accepted})
        history_row = self.sync_history.append({'tenant_id': str(tenant_id), 'business_id': str(business_id), 'provider_key': provider.provider_key, 'operation': operation, 'mode': mode, 'status': result.status, 'accepted': result.accepted, 'queue_job_id': str(dict(payload or {}).get('_provider_queue_job_id') or '') or None, 'recorded_at_utc': refs.get('recorded_at_utc') if isinstance(refs, dict) else None, 'transport_latency_ms': dict(result.metadata or {}).get('transport_latency_ms'), 'parsed_response': dict(result.metadata.get('parsed_response') or {}), 'transport_response': dict(result.metadata.get('transport_response') or {}), 'error': dict(result.metadata.get('error') or {}), 'retry_policy': dict(result.metadata.get('retry_policy') or {}), 'connector_quota': dict(result.metadata.get('connector_quota') or {}), **({'decision_provenance': decision_provenance} if decision_provenance else {})})
        self.observability.record_sync(tenant_id=str(tenant_id), provider_key=provider.provider_key, operation=operation, status=result.status, accepted=result.accepted, mode=mode, latency_ms=dict(result.metadata or {}).get('transport_latency_ms'))
        if not result.accepted or str(result.status).startswith('live_execution_failed'):
            error_view = dict(result.metadata.get('error') or {})
            retry_view = dict(result.metadata.get('retry_policy') or {})
            incident = self.incident_registry.append({'tenant_id': str(tenant_id), 'business_id': str(business_id), 'provider_key': provider.provider_key, 'kind': 'sync', 'status': result.status, 'severity': 'critical' if str(result.status) == 'live_execution_failed' else 'major', 'category': str(error_view.get('category') or 'sync_runtime'), 'message': str(error_view.get('message') or result.status), 'retryable': bool(retry_view.get('retryable', False)), 'metadata': {'operation': operation, 'mode': mode, 'error': error_view, 'retry_policy': retry_view}})
        else:
            incident = None
        return ProviderSyncRunResult(**{**result.__dict__, 'metadata': {**dict(result.metadata), 'audit_refs': refs, 'export_refs': export_refs, 'history_row': history_row, 'incident': incident}})

    def _retry_metadata(self, *, provider_key: str, category: str, retryable: bool, attempts: int = 1, retry_after_seconds: int | None = None) -> dict[str, Any]:
        decision = self.retry_policy.evaluate(provider_key=provider_key, category=category, retryable=retryable, attempt=attempts)
        provider_delay = max(0, int(retry_after_seconds or 0))
        next_delay = provider_delay if decision.retryable and provider_delay else decision.next_delay_seconds
        return {'retry_policy': {'category': decision.category, 'retryable': decision.retryable, 'next_delay_seconds': next_delay, 'max_attempts': decision.max_attempts, 'metadata': {**dict(decision.metadata), 'retry_after_source': 'provider' if provider_delay else 'policy'}}}

    def run(self, *, provider: ProviderDefinition, tenant_id: str, business_id: str, operation: str, mode: str = 'dry_run', payload: Mapping[str, Any] | None = None, attempts: int = 1, _queue_job_id: str | None = None, _approval_completion_context: Mapping[str, Any] | None = None) -> ProviderSyncRunResult:
        planner = ProviderSyncRuntimePlanner().describe(provider)
        normalized_mode = str(mode or 'dry_run').strip().lower() or 'dry_run'
        normalized_operation = str(operation or '').strip()
        source_payload = dict(payload or {})
        provenance_raw = source_payload.get('_decision_provenance')
        decision_provenance = normalize_owner_decision_provenance(provenance_raw)
        if provenance_raw is not None and not decision_provenance:
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='decision_provenance_invalid', accepted=False, metadata={'reason': 'decision_provenance_invalid'})
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload={})
        caller_payload = {str(key): value for key, value in source_payload.items() if str(key) not in {'_provider_queue_execution', '_provider_queue_job_id', '_provider_write_approved', '_allow_network', '_decision_provenance'}}
        queue_job_id = str(_queue_job_id or '').strip()
        execution_payload = {**caller_payload, **({'_decision_provenance': decision_provenance} if decision_provenance else {}), **({'_provider_queue_job_id': queue_job_id} if queue_job_id else {})}
        public_caller_payload = public_provider_media_payload(caller_payload)
        public_execution_payload = {**public_caller_payload, **({'_decision_provenance': decision_provenance} if decision_provenance else {}), **({'_provider_queue_job_id': queue_job_id} if queue_job_id else {})}
        if normalized_operation not in planner.operations:
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='unsupported_operation', accepted=False, metadata={'available_operations': list(planner.operations)})
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=execution_payload)
        binding = ProviderTransportBindings().describe(provider)
        request_base = {'provider_key': provider.provider_key, 'operation': normalized_operation, 'tenant_id': str(tenant_id), 'business_id': str(business_id), 'payload': dict(public_caller_payload), 'domain': provider.domain, 'adapter_key': provider.adapter_key, 'transport_binding': binding, 'response_parser': self.response_parsers.describe(provider=provider)}
        if normalized_mode == 'live' and normalized_operation in planner.read_operations and not bool(binding.get('live_read_ready', binding.get('live_ready'))):
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='live_read_unsupported', accepted=False, metadata={'request_envelope': request_base, 'reason': 'live_read_transport_not_ready'}), payload=public_execution_payload)
        write_guard_decision = self.write_guard.evaluate(provider=provider, operation=normalized_operation, mode=normalized_mode, tenant_id=str(tenant_id), business_id=str(business_id), payload=execution_payload, approval_completion_context=_approval_completion_context)
        if not write_guard_decision.allowed:
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status=write_guard_decision.status, accepted=False, metadata={'provider_write_guard': write_guard_decision.to_metadata(), 'request_envelope': request_base})
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=public_execution_payload)
        if normalized_mode == 'live' and write_guard_decision.is_write_operation and not queue_job_id:
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='rejected_provider_write_requires_queue', accepted=False, metadata={'provider_write_guard': write_guard_decision.to_metadata(), 'request_envelope': request_base}), payload=public_execution_payload)
        health = ProviderConnectorHealthService(self.secret_vault).probe(provider=provider, tenant_id=tenant_id, business_id=business_id, probe_mode=normalized_mode)
        if health.status in PROVIDER_HEALTH_CONNECTION_BLOCKING_STATUSES:
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='rejected_misconfigured', accepted=False, metadata={'health_probe': {'status': health.status, 'reason': health.reason, 'metadata': dict(health.metadata or {})}, 'provider_write_guard': write_guard_decision.to_metadata()})
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=public_execution_payload)
        envelope = {**request_base, 'provider_write_guard': write_guard_decision.to_metadata()}
        if normalized_mode != 'live':
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='dry_run_ready', accepted=True, metadata={'request_envelope': envelope, 'health_probe': {'status': health.status, 'reason': health.reason}, 'provider_write_guard': write_guard_decision.to_metadata()})
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=public_execution_payload)
        transport = self.transports.get(provider.provider_key)
        if transport is None:
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='live_transport_unbound', accepted=False, metadata={'request_envelope': envelope, 'health_probe': {'status': health.status, 'reason': health.reason}, 'provider_write_guard': write_guard_decision.to_metadata()})
            return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=public_execution_payload)
        quota_evidence: dict[str, Any] = {}
        if self.connector_quota_guard is not None:
            quota = self.connector_quota_guard.consume(
                tenant_id=str(tenant_id),
                connector_id=provider.connector_id,
                requested_calls=1.0,
            )
            quota_evidence = {
                'allowed': bool(quota.allowed),
                'connector_id': provider.connector_id,
                'requested_calls': float(quota.requested_calls),
                'remaining': quota.remaining,
                'reason': quota.reason,
                'retry_after_seconds': quota.retry_after_seconds,
                'source': 'connectors.platform.connector_quota_guard',
            }
            if not quota.allowed:
                result = ProviderSyncRunResult(
                    provider_key=provider.provider_key,
                    operation=normalized_operation,
                    mode=normalized_mode,
                    status='connector_quota_exceeded',
                    accepted=False,
                    metadata={
                        'request_envelope': envelope,
                        'health_probe': {'status': health.status, 'reason': health.reason},
                        'provider_write_guard': write_guard_decision.to_metadata(),
                        'connector_quota': quota_evidence,
                    },
                )
                return self._finalize_result(
                    tenant_id=tenant_id,
                    business_id=business_id,
                    provider=provider,
                    operation=normalized_operation,
                    mode=normalized_mode,
                    result=result,
                    payload=public_execution_payload,
                )
        if 'event_campaign' in (_approval_completion_context or {}):
            from application.business_flows.event_consent import validate_approved_campaign
            try:
                validate_approved_campaign(self.customer_event_store, tenant_id, business_id, provider.provider_key,
                                           caller_payload, _approval_completion_context['event_campaign'])
            except RuntimeError:
                result = ProviderSyncRunResult(provider.provider_key, normalized_operation, normalized_mode, 'event_campaign_blocked', False,
                                               {'parsed_response': {'delivery_state': 'not_attempted'}, 'provider_write_guard': write_guard_decision.to_metadata()})
                return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=public_execution_payload)
        transport_started = perf_counter()
        try:
            transport_payload = {**caller_payload, '_allow_network': True, '_provider_write_approved': bool(write_guard_decision.allowed and write_guard_decision.is_write_operation), **({'_provider_queue_job_id': queue_job_id} if queue_job_id else {})}
            if provider.provider_key == 'vk_messaging' and normalized_operation == 'message_send' and queue_job_id:
                raw_random_id = transport_payload.get('random_id')
                if raw_random_id in {None, '', 0, '0'}:
                    transport_payload['random_id'] = _vk_random_id_for_queue_job(queue_job_id)
            response = dict(transport.execute(provider=provider, tenant_id=str(tenant_id), business_id=str(business_id), operation=normalized_operation, payload=transport_payload) or {})
            parsed_response = dict(response.get('parsed_response') or {})
            if not parsed_response and not response.get('_prepared_only'):
                parsed_response = self.response_parsers.parse(provider=provider, operation=normalized_operation, response=response)
            response['parsed_response'] = parsed_response
            response_ok = bool(response.pop('_response_ok', parsed_response.get('ok', True))) and not parsed_response.get('error_code')
            if response.pop('_prepared_only', False):
                result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='live_prepared_only', accepted=False, metadata={'request_envelope': envelope, 'transport_response': response, 'health_probe': {'status': health.status, 'reason': health.reason}, 'response_parser': self.response_parsers.describe(provider=provider), 'provider_write_guard': write_guard_decision.to_metadata(), 'connector_quota': quota_evidence, 'transport_latency_ms': (perf_counter() - transport_started) * 1000.0})
            else:
                retry_metadata = self._retry_metadata(provider_key=provider.provider_key, category=str(parsed_response.get('error_category') or 'provider_runtime_error'), retryable=bool(parsed_response.get('retryable')), attempts=max(1, int(attempts or 1)), retry_after_seconds=parsed_response.get('retry_after_seconds')) if not response_ok else {}
                result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='live_executed' if response_ok else 'live_execution_failed', accepted=response_ok, metadata={'request_envelope': envelope, 'transport_response': response, 'parsed_response': parsed_response, 'health_probe': {'status': health.status, 'reason': health.reason}, 'response_parser': self.response_parsers.describe(provider=provider), 'provider_write_guard': write_guard_decision.to_metadata(), 'connector_quota': quota_evidence, 'transport_latency_ms': (perf_counter() - transport_started) * 1000.0, **retry_metadata})
        except Exception as exc:
            error_view = self.error_taxonomy.classify(provider_key=provider.provider_key, error=exc)
            retry_metadata = self._retry_metadata(provider_key=provider.provider_key, category=error_view.category, retryable=error_view.retryable, attempts=max(1, int(attempts or 1)))
            result = ProviderSyncRunResult(provider_key=provider.provider_key, operation=normalized_operation, mode=normalized_mode, status='live_execution_failed', accepted=False, metadata={'request_envelope': envelope, 'health_probe': {'status': health.status, 'reason': health.reason}, 'provider_write_guard': write_guard_decision.to_metadata(), 'connector_quota': quota_evidence, 'transport_latency_ms': (perf_counter() - transport_started) * 1000.0, 'error': {'category': error_view.category, 'code': error_view.code, 'retryable': error_view.retryable, 'message': error_view.message, 'metadata': dict(error_view.metadata)}, **retry_metadata})
        return self._finalize_result(tenant_id=tenant_id, business_id=business_id, provider=provider, operation=normalized_operation, mode=normalized_mode, result=result, payload=public_execution_payload)


__all__ = ['CANON_PROVIDER_LIVE_SYNC_RUNTIME', 'ProviderLiveSyncRuntime', 'ProviderTransportPort']
