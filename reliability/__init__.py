"""Reliability / recovery / crash-safety primitives.

Infra-only namespace.
Must never become a second decision center.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

# Resolve the existing owner lazily: importing one primitive must not initialize
# unrelated durable stores, backends, tracing or inference services.
_EXPORT_TARGETS = {
    name: module
    for module, names in (
        ("reliability.dead_letter_policy",
         "DeadLetterDecision DeadLetterPolicy"),
        ("reliability.distributed_lock",
         "DistributedLock InMemoryDistributedLock LockLease PluggableDistributedLock build_distributed_lock"),
        ("reliability.distributed_lock_backend",
         "DistributedLockBackend LockBackendRecord"),
        ("reliability.distributed_lock_postgres",
         "PostgresDistributedLockBackend"),
        ("reliability.distributed_lock_redis",
         "RedisDistributedLockBackend"),
        ("reliability.execution_checkpoint_store",
         "CANON_CHECKPOINT_STAGE_ORDER ExecutionCheckpoint ExecutionCheckpointStore "
         "InMemoryExecutionCheckpointStore JsonlExecutionCheckpointStore"),
        ("reliability.execution_reconciliation",
         "ExecutionReconciliation ReconciliationReport"),
        ("reliability.idempotency_backend",
         "BaseBackendIdempotencyStore IdempotencyBackend"),
        ("reliability.idempotency_contract",
         "IdempotencyDecision IdempotencyKey IdempotencyRecord IdempotencyResolution IdempotencyState "
         "IdempotencyStore"),
        ("reliability.idempotency_scope",
         "IdempotencyScope build_evidence_persistence_scope build_headless_scope build_idempotency_key "
         "build_runtime_request_scope"),
        ("reliability.idempotency_sqlite_backend",
         "SQLiteIdempotencyBackend SQLiteIdempotencyStore"),
        ("reliability.idempotency_store",
         "InMemoryIdempotencyStore JsonlIdempotencyStore"),
        ("reliability.inbox_dedup",
         "InboxDedup InboxReceipt"),
        ("reliability.job_recovery_policy",
         "JobRecoveryDecision JobRecoveryPolicy"),
        ("reliability.leader_election",
         "LeaderElection LeadershipLease"),
        ("reliability.lease_fencing_token",
         "LeaseFencingToken assert_fencing_token_progression"),
        ("reliability.lease_manager",
         "LeaseHeartbeat LeaseManager"),
        ("reliability.outbox_backend",
         "OutboxBackend OutboxBackendHealth OutboxBackendInspector OutboxBackendMode OutboxDeliveryConflict "
         "OutboxDeliveryError OutboxDeliveryReceipt OutboxDeliveryRecord OutboxDeliveryStatus"),
        ("reliability.outbox_delivery_worker",
         "OutboxDeliveryAttemptReport OutboxDeliveryRunReport OutboxDeliveryWorker"),
        ("reliability.outbox_file_backend",
         "FileOutboxBackend"),
        ("reliability.outbox_reconciliation",
         "OutboxReconciliation OutboxReconciliationFinding OutboxReconciliationReport"),
        ("reliability.outbox_sqlite_backend",
         "SQLiteOutboxBackend"),
        ("reliability.outbox_store",
         "InMemoryOutboxStore OutboxMessage OutboxState OutboxStore"),
        ("reliability.outbox_worker_contract",
         "GlobalOutboxDeliveryReport GlobalOutboxWorker OutboxWorkerDescriptor"),
        ("reliability.recovery_execution_graph",
         "RecoveryExecutionEdge RecoveryExecutionGraph RecoveryExecutionNode RecoveryGraphValidationReport "
         "RecoveryResumePoint build_canonical_recovery_execution_graph"),
        ("reliability.recovery_orchestrator",
         "RecoveryOrchestrator RecoveryPlan TransportRecoveryResult"),
        ("reliability.recovery_policy_engine",
         "RecoveryPolicyConfig RecoveryPolicyDecision RecoveryPolicyEngine"),
        ("reliability.recovery_run_rebuilder",
         "RebuiltRunFacts RecoveryRunRebuilder"),
        ("reliability.replay_guard",
         "ReplayGuard ReplayVerdict"),
    )
    for name in names.split()
}


CANON_RELIABILITY_PUBLIC_API = True

def __getattr__(name: str) -> Any:
    module = _EXPORT_TARGETS.get(name)
    if module is not None:
        value = getattr(import_module(module), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORT_TARGETS))

__all__ = sorted((*_EXPORT_TARGETS, "CANON_RELIABILITY_PUBLIC_API"))
