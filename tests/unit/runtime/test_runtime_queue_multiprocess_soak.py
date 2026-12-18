from __future__ import annotations

import multiprocessing as mp
import sqlite3
import time

from runtime.queue.job_contract import JobDispatchRequest, JobState
from runtime.queue.job_dispatcher import JobDispatcher
from runtime.queue.job_janitor import JobQueueJanitor
from runtime.queue.job_retry_policy import JobRetryPolicy
from runtime.queue.job_scheduler import JobScheduler
from runtime.queue.job_store import SqlitePersistentJobStore
from runtime.queue.job_worker import JobWorker


def _worker_process(db_path: str, rounds: int, ready, start, drained, executions) -> None:
    store = SqlitePersistentJobStore(path=db_path)
    scheduler = JobScheduler(store=store)

    def runner(job):
        with executions.get_lock():
            executions[job.payload['idx']] += 1
        return {'ok': True, 'status': 'ok'}

    worker = JobWorker(
        worker_id='mp-soak-worker',
        store=store,
        scheduler=scheduler,
        runner=runner,
        retry_policy=JobRetryPolicy(base_delay_seconds=1, max_delay_seconds=1, jitter_seconds=0),
        lease_seconds=5,
    )
    ready.set()
    if not start.wait(timeout=20):
        raise TimeoutError('multiprocess soak did not start')
    for _ in range(rounds):
        # Competing SQLite writers can temporarily reject BEGIN IMMEDIATE.
        # Retry only a lock-contention error, within a finite test deadline;
        # other errors and persistent contention must still fail this soak.
        for attempt in range(12):
            try:
                worker.tick(tenant_id='tenant-a', queue_name='ops')
                break
            except sqlite3.OperationalError as exc:
                if not any(token in str(exc).lower() for token in ("locked", "busy")) or attempt == 11:
                    raise
                time.sleep(min(0.02 * (attempt + 1), 0.1))
        if drained.wait(timeout=0.005):
            # After the durable drain each worker still verifies an idle tick.
            assert worker.tick(tenant_id='tenant-a', queue_name='ops').claimed == 0
            break


def test_runtime_queue_multiprocess_soak_finishes_all_jobs(tmp_path):
    db_path = tmp_path / 'jobs.sqlite3'
    store = SqlitePersistentJobStore(path=db_path)
    dispatcher = JobDispatcher(store=store)
    janitor = JobQueueJanitor(store=store)
    total_jobs = 64
    for idx in range(total_jobs):
        dispatcher.dispatch(
            JobDispatchRequest(
                tenant_id='tenant-a',
                job_id=f'job-{idx}',
                queue_name='ops',
                job_type='demo',
                payload={'idx': idx},
                dedupe_key=f'd-{idx}',
            )
        )

    ctx = mp.get_context('spawn')
    start = ctx.Event()
    ready = [ctx.Event() for _ in range(3)]
    drained = ctx.Event()
    executions = ctx.Array('i', total_jobs)
    procs = [
        ctx.Process(target=_worker_process, args=(str(db_path), 120, signal, start, drained, executions))
        for signal in ready
    ]
    started = []
    try:
        boot_deadline = time.monotonic() + 20
        for proc in procs:
            proc.start()
            started.append(proc)
        for proc, signal in zip(procs, ready, strict=True):
            assert signal.wait(timeout=max(0, boot_deadline - time.monotonic())), (
                f"{proc.name} did not initialize (exitcode={proc.exitcode})"
            )

        # Keep the janitor running while workers execute, not during spawn imports.
        deadline = time.monotonic() + 10
        start.set()
        while time.monotonic() < deadline:
            janitor.tick(tenant_id='tenant-a', queue_name='ops')
            if store.count(tenant_id='tenant-a', queue_name='ops', state=JobState.SUCCEEDED) == total_jobs:
                drained.set()
                break
            time.sleep(0.01)
        assert drained.is_set(), "64 jobs did not finish within the active-work deadline"
        for proc in started:
            proc.join(timeout=max(0, deadline - time.monotonic()))
            assert proc.exitcode == 0, f"{proc.name} did not complete (exitcode={proc.exitcode})"
    finally:
        for proc in started:
            if proc.is_alive():
                proc.kill()
            proc.join()

    assert store.count(tenant_id='tenant-a', queue_name='ops', state=JobState.SUCCEEDED) == total_jobs
    assert store.count(tenant_id='tenant-a', queue_name='ops', state=JobState.PENDING) == 0
    assert store.count(tenant_id='tenant-a', queue_name='ops', state=JobState.CLAIMED) == 0
    assert list(executions) == [1] * total_jobs


def test_empty_expiry_reap_does_not_take_sqlite_writer_lock(tmp_path):
    """Routine scheduler polling must remain read-only under writer contention."""
    db_path = tmp_path / "jobs.sqlite3"
    store = SqlitePersistentJobStore(path=db_path)
    try:
        with sqlite3.connect(db_path, timeout=0.1) as writer:
            writer.execute("BEGIN IMMEDIATE;")
            assert store.reap_expired_claims(tenant_id="tenant-a", queue_name="ops") == 0
            writer.rollback()
    finally:
        store.close()


def test_unclaimable_job_does_not_take_sqlite_writer_lock(tmp_path):
    db_path = tmp_path / 'jobs.sqlite3'
    store = SqlitePersistentJobStore(path=db_path)
    try:
        JobDispatcher(store=store).dispatch(JobDispatchRequest(
            tenant_id='tenant-a', job_id='done', queue_name='ops', job_type='demo',
            payload={}, dedupe_key='done',
        ))
        claimed = store.claim(tenant_id='tenant-a', job_id='done', owner_id='owner')
        assert claimed is not None
        store.mark_succeeded(tenant_id='tenant-a', job_id='done', owner_id='owner',
                             fencing_token=claimed.lease.fencing_token)
        with sqlite3.connect(db_path, timeout=0.1) as writer:
            writer.execute('BEGIN IMMEDIATE;')
            assert store.claim(tenant_id='tenant-a', job_id='done', owner_id='other') is None
            writer.rollback()
    finally:
        store.close()
