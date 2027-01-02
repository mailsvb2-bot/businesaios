from __future__ import annotations

import sqlite3
from datetime import timedelta

from runtime.queue.job_contract import JobDispatchRequest, utc_now
from runtime.queue.job_store_sqlite import SqliteJobStore


def _request(**overrides: object) -> JobDispatchRequest:
    data = {
        "tenant_id": "tenant-1",
        "job_id": "job-1",
        "queue_name": "email",
        "job_type": "send_email",
        "payload": {"recipient": "a@example.com"},
        "dedupe_key": "dedupe-1",
    }
    data.update(overrides)
    return JobDispatchRequest(**data)


def test_sqlite_store_renew_lease_extends_from_current_expiry(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "jobs.sqlite3")
    now = utc_now()
    store.put(_request().to_record(now=now))
    claimed = store.claim(tenant_id="tenant-1", job_id="job-1", owner_id="w1", lease_seconds=30, now=now)
    assert claimed is not None

    renewed = store.renew_lease(
        tenant_id="tenant-1",
        job_id="job-1",
        owner_id="w1",
        lease_seconds=15,
        now=now + timedelta(seconds=5),
    )
    assert renewed is not None
    assert renewed.lease is not None
    assert renewed.lease.expires_at >= claimed.lease.expires_at + timedelta(seconds=15)


def test_sqlite_store_reclaims_expired_claims(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "jobs.sqlite3")
    now = utc_now()
    store.put(_request().to_record(now=now))
    claimed = store.claim(tenant_id="tenant-1", job_id="job-1", owner_id="w1", lease_seconds=1, now=now)
    assert claimed is not None

    changed = store.reap_expired_claims(tenant_id="tenant-1", queue_name="email", now=now + timedelta(seconds=2))
    assert changed == 1
    jobs = store.list_due(tenant_id="tenant-1", queue_name="email", limit=10, now=now + timedelta(seconds=2))
    assert [item.job_id for item in jobs] == ["job-1"]


def test_sqlite_store_dedupe_returns_existing_live_job(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "jobs.sqlite3")
    now = utc_now()
    first = store.put(_request().to_record(now=now))
    second = store.put(_request(job_id="job-2").to_record(now=now + timedelta(seconds=1)))
    assert second.job_id == first.job_id


def test_sqlite_store_claim_increments_fencing_token_on_reclaim(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "jobs.sqlite3")
    now = utc_now()
    store.put(_request().to_record(now=now))
    first = store.claim(tenant_id="tenant-1", job_id="job-1", owner_id="w1", lease_seconds=1, now=now)
    assert first is not None and first.lease is not None
    store.reap_expired_claims(tenant_id="tenant-1", queue_name="email", now=now + timedelta(seconds=2))
    second = store.claim(tenant_id="tenant-1", job_id="job-1", owner_id="w1", lease_seconds=30, now=now + timedelta(seconds=2))
    assert second is not None and second.lease is not None
    assert second.lease.fencing_token == first.lease.fencing_token + 1


def test_sqlite_store_rejects_stale_fencing_token_even_with_same_owner(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "jobs.sqlite3")
    now = utc_now()
    store.put(_request().to_record(now=now))
    first = store.claim(tenant_id="tenant-1", job_id="job-1", owner_id="w1", lease_seconds=1, now=now)
    assert first is not None and first.lease is not None
    store.reap_expired_claims(tenant_id="tenant-1", queue_name="email", now=now + timedelta(seconds=2))
    second = store.claim(tenant_id="tenant-1", job_id="job-1", owner_id="w1", lease_seconds=30, now=now + timedelta(seconds=2))
    assert second is not None and second.lease is not None
    try:
        store.mark_succeeded(
            tenant_id="tenant-1",
            job_id="job-1",
            owner_id="w1",
            fencing_token=first.lease.fencing_token,
            now=now + timedelta(seconds=3),
        )
    except ValueError as exc:
        assert "fencing token mismatch" in str(exc)
    else:
        raise AssertionError("expected stale fencing token to be rejected")


def test_sqlite_schema_migrates_legacy_jobs_to_default_claim_expiry_policy(tmp_path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE runtime_queue_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runtime_queue_jobs (
                tenant_id TEXT NOT NULL, job_id TEXT NOT NULL, queue_name TEXT NOT NULL, job_type TEXT NOT NULL,
                payload_json TEXT NOT NULL, payload_hash TEXT NOT NULL, dedupe_key TEXT NOT NULL, run_at TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, priority INTEGER NOT NULL, state TEXT NOT NULL,
                attempts INTEGER NOT NULL, max_attempts INTEGER NOT NULL, last_error TEXT, correlation_id TEXT, causation_id TEXT,
                lease_owner_id TEXT, lease_fencing_token INTEGER NOT NULL DEFAULT 0, lease_claimed_at TEXT, lease_expires_at TEXT,
                claim_token_counter INTEGER NOT NULL DEFAULT 0, tags_json TEXT NOT NULL, PRIMARY KEY (tenant_id, job_id)
            );
            """
        )
    store = SqliteJobStore(path)
    columns = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(runtime_queue_jobs)").fetchall()}
    assert "claim_expiry_policy" in columns
    inserted = store.put(_request().to_record(now=utc_now()))
    assert inserted.claim_expiry_policy.value == "retry_if_budget"
    store.close()



def test_current_sqlite_queue_schema_reopens_without_journal_mode_negotiation(
    tmp_path,
    monkeypatch,
) -> None:
    from runtime.queue import _sqlite_job_store_db as db_module

    path = tmp_path / "current-schema.sqlite3"
    SqliteJobStore(path=path).close()
    calls: list[bool] = []
    original = db_module.configure_sqlite

    def observed(conn, *, prod, configure_journal_mode=True):
        calls.append(bool(configure_journal_mode))
        return original(
            conn,
            prod=prod,
            configure_journal_mode=configure_journal_mode,
        )

    monkeypatch.setattr(db_module, "configure_sqlite", observed)
    reopened = SqliteJobStore(path=path)
    reopened.close()

    assert calls
    assert calls[0] is False
    assert True not in calls



def test_sqlite_store_default_close_does_not_truncate_shared_wal(
    tmp_path,
    monkeypatch,
) -> None:
    store = SqliteJobStore(tmp_path / "shared.sqlite3")
    calls: list[str] = []
    original_connect = store._connect

    class _ObservedConnection:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self._inner.close()

        def execute(self, sql, params=()):
            calls.append(str(sql))
            return self._inner.execute(sql, params)

    def observed_connect():
        inner = original_connect()
        return _ObservedConnection(inner)

    monkeypatch.setattr(store, "_connect", observed_connect)
    store.close()

    assert not any("wal_checkpoint(TRUNCATE)" in sql for sql in calls)





def test_sqlite_queue_connections_use_full_synchronous_durability(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "durable.sqlite3")
    with store._connect() as db:
        row = db.execute("PRAGMA synchronous;").fetchone()
    store.close()

    assert row is not None
    assert int(row[0]) == 2


def test_live_claim_clock_starts_after_writer_contention(tmp_path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event
    from time import sleep

    store = SqliteJobStore(tmp_path / "jobs.sqlite3")
    store.put(_request().to_record(now=utc_now()))
    entered = Event()
    tx = store._tx

    @contextmanager
    def waiting_tx():
        entered.set()
        with tx() as db:
            yield db

    monkeypatch.setattr(store, "_tx", waiting_tx)
    with ThreadPoolExecutor(max_workers=1) as pool, sqlite3.connect(tmp_path / "jobs.sqlite3") as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        claimed = pool.submit(store.claim, tenant_id="tenant-1", job_id="job-1", owner_id="worker", lease_seconds=1)
        try:
            assert entered.wait(2)
            sleep(1.1)
            released_at = utc_now()
        finally:
            blocker.rollback()
        result = claimed.result(timeout=5)
        assert result is not None and result.lease is not None
        assert result.lease.claimed_at >= released_at
        assert result.lease.is_live()
    store.close()
