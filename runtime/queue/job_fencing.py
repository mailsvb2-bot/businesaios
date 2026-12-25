"""Process-level fencing helpers for runtime queue workers.

Operational only:
- generate process-scoped worker ownership identifiers
- validate monotonic fencing tokens carried by job leases
- prevent stale workers from committing terminal transitions

This module must never introduce business decisions or a second execution path.
"""

from __future__ import annotations

import os
import platform
import threading
import time
from dataclasses import dataclass

from runtime.queue.job_contract import JobRecord, JobState

CANON_RUNTIME_QUEUE_JOB_FENCING = True

_PROCESS_NONCE = f"{time.time_ns()}-{threading.get_ident()}"


def build_process_scoped_worker_id(*, prefix: str = "runtime-queue-worker") -> str:
    value = str(prefix).strip() or "runtime-queue-worker"
    hostname = platform.node().strip() or "localhost"
    pid = os.getpid()
    return f"{value}@{hostname}:pid={pid}:nonce={_PROCESS_NONCE}"


@dataclass(frozen=True)
class FencingExpectation:
    owner_id: str
    fencing_token: int

    def __post_init__(self) -> None:
        owner = str(self.owner_id).strip()
        if not owner:
            raise ValueError("owner_id is required")
        if int(self.fencing_token) <= 0:
            raise ValueError("fencing_token must be > 0")


def validate_fencing_token(*, fencing_token: int | None, required: bool = False) -> int | None:
    if fencing_token is None:
        if required:
            raise ValueError("fencing_token is required")
        return None
    token = int(fencing_token)
    if token <= 0:
        raise ValueError("fencing_token must be > 0")
    return token


def validate_claim_guard(current: JobRecord, owner_id: str | None, fencing_token: int | None) -> None:
    if owner_id is None and fencing_token is None:
        return
    if current.state is not JobState.CLAIMED or current.lease is None:
        raise ValueError("claim-scoped transition requires claimed job")
    if owner_id is not None and current.lease.owner_id != str(owner_id).strip():
        raise ValueError("claim-scoped transition rejected: lease owner mismatch")
    token = validate_fencing_token(fencing_token=fencing_token)
    if token is not None and current.lease.fencing_token != token:
        raise ValueError("claim-scoped transition rejected: fencing token mismatch")


__all__ = [
    "CANON_RUNTIME_QUEUE_JOB_FENCING",
    "FencingExpectation",
    "build_process_scoped_worker_id",
    "validate_fencing_token",
    "validate_claim_guard",
]
