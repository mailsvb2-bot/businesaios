"""Canonical root observability facade.

The package root is the owner surface for cross-cutting observability
primitives. Historical imports from ``observability.public_api`` continue to
resolve through an explicit thin compatibility module.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from canon.public_api_alias import install_public_api_alias

# Resolve the existing owner lazily: importing one primitive must not initialize
# unrelated durable stores, backends, tracing or inference services.
_EXPORT_TARGETS = {
    name: module
    for module, names in (
        ("observability.action_audit_log",
         "ActionAuditLog CANON_ACTION_AUDIT_LOG"),
        ("observability.alert_rule_contract",
         "AlertComparator AlertMatch AlertRule AlertSeverity AlertWindow"),
        ("observability.alerting_policy",
         "AlertingPolicy"),
        ("observability.audit_event_schema",
         "AuditCategory AuditEventRecord AuditSeverity"),
        ("observability.audit_export_service",
         "AuditExportService"),
        ("observability.decision_audit_log",
         "CANON_DECISION_AUDIT_LOG DecisionAuditLog"),
        ("observability.decision_trace_store",
         "InMemoryDecisionTraceStore NullDecisionTraceStore PersistentDecisionTraceStore"),
        ("observability.delivery_metrics",
         "CANON_DELIVERY_OBSERVABILITY_METRICS DeliveryObservabilityMetrics"),
        ("observability.distributed_trace_context",
         "CANON_DISTRIBUTED_TRACE_CONTEXT DistributedTraceContext"),
        ("observability.execution_span",
         "CANON_EXECUTION_SPAN ExecutionSpan"),
        ("observability.execution_trace_contract",
         "DecisionTraceEvent EffectDisposition ExecutionTraceEvent RuntimeEffectTraceEvent TraceStage"),
        ("observability.execution_trace_store",
         "InMemoryExecutionTraceStore NullExecutionTraceStore PersistentExecutionTraceStore"),
        ("observability.immutable_event_store",
         "CANON_IMMUTABLE_EVENT_STORE ImmutableEventRecord ImmutableEventStore"),
        ("observability.incident_signal_store",
         "InMemoryIncidentSignalStore IncidentSignalRecord IncidentStatus PersistentIncidentSignalStore"),
        ("observability.inference_acceleration_log",
         "InferenceAccelerationEvent InferenceAccelerationLog"),
        ("observability.inference_budget_burn_log",
         "InferenceBudgetBurnEvent InferenceBudgetBurnLog"),
        ("observability.inference_capacity_trace_store",
         "InferenceCapacityTrace InferenceCapacityTraceStore"),
        ("observability.inference_escalation_audit_log",
         "InferenceEscalationAuditEvent InferenceEscalationAuditLog"),
        ("observability.inference_provider_health_log",
         "InferenceProviderHealthEvent InferenceProviderHealthLog"),
        ("observability.inference_runtime_summary",
         "InferenceRuntimeSummaryService"),
        ("observability.inference_verification_log",
         "InferenceVerificationEvent InferenceVerificationLog"),
        ("observability.metrics",
         "CANON_INMEMORY_METRICS CounterStore InMemoryMetrics"),
        ("observability.metrics_exporter",
         "MetricsExporter"),
        ("observability.platform.decision_audit.jsonl_store",
         "CANON_DECISION_AUDIT_JSONL_STORE DecisionAuditEvent JsonlDecisionAuditStore"),
        ("observability.platform.logging",
         "CANON_PLATFORM_LOGGING_PUBLIC_API get_logger log_kv"),
        ("observability.platform.telemetry.event_store",
         "CANON_PLATFORM_TELEMETRY_EVENT_STORE CANON_PLATFORM_TELEMETRY_EVENT_STREAM EventStore "
         "EventStoreSink InMemoryEventStore JsonlEventStore SqliteEventStore build_default_event_store"),
        ("observability.runtime_effect_trace_store",
         "InMemoryRuntimeEffectTraceStore NullRuntimeEffectTraceStore PersistentRuntimeEffectTraceStore"),
        ("observability.runtime_trace_graph",
         "CANON_RUNTIME_TRACE_GRAPH RuntimeTraceGraph RuntimeTraceGraphBuilder"),
        ("observability.security_audit_log",
         "CANON_SECURITY_AUDIT_LOG SecurityAuditLog"),
        ("observability.sli_collector",
         "SLICollector"),
        ("observability.slo_contract",
         "SLIKind SLIReading SLOComparator SLODefinition SLOEvaluation"),
        ("observability.tenant_metrics_registry",
         "MetricAggregation MetricSample TenantMetricsRegistry"),
        ("observability.trace_exporter",
         "TraceExporter"),
        ("observability.tracing",
         "TraceSpan start_span"),
    )
    for name in names.split()
}


CANON_OBSERVABILITY_PUBLIC_API = True
CANON_OBSERVABILITY_PACKAGE_OWNER = True

_CATALOG_EXPORTS = {
    'ExecutionMetrics',
    'ExperimentMetrics',
    'LeadMetrics',
    'MagicMomentEvents',
    'OBSERVABILITY_COMPAT_EXPORTS',
    'PlatformMetrics',
    'RevenueMetrics',
    'SeoMetrics',
    'emit',
}


def __getattr__(name: str) -> Any:
    if name in _CATALOG_EXPORTS:
        catalog = import_module('observability.catalog')
        value = getattr(catalog, name)
        globals()[name] = value
        return value
    module = _EXPORT_TARGETS.get(name)
    if module is not None:
        value = getattr(import_module(module), name)
        globals()[name] = value
        return value
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')

def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORT_TARGETS) | _CATALOG_EXPORTS)


def log_audit(logger_name: str, message: str, **fields: object) -> None:
    from observability.platform.logging import get_logger, log_kv

    logger = get_logger(str(logger_name))
    log_kv(logger, message, **fields)


install_public_api_alias(__name__)

__all__ = sorted((*_EXPORT_TARGETS, *_CATALOG_EXPORTS,
                  "CANON_OBSERVABILITY_PUBLIC_API", "CANON_OBSERVABILITY_PACKAGE_OWNER", "log_audit"))

