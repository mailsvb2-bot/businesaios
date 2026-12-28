"""Canonical facade access must not initialize unrelated runtime owners."""
from __future__ import annotations

import subprocess
import sys


def test_lazy_primitive_access_and_existing_public_identity() -> None:
    script = """
import hashlib
import importlib
import sys
import reliability
from reliability.idempotency_contract import IdempotencyKey
assert reliability.IdempotencyKey is IdempotencyKey
assert 'reliability.distributed_lock_postgres' not in sys.modules
assert 'reliability.distributed_lock_redis' not in sys.modules

import observability
from observability import get_logger
assert get_logger is importlib.import_module('observability.platform.logging').get_logger
assert 'observability.inference_acceleration_log' not in sys.modules
assert 'observability.audit_export_service' not in sys.modules
assert importlib.import_module('observability.public_api') is observability

expected = {
    'reliability': '4df73b41faac2b7b62b1f8a0faeb10cd5424f238a80e02fd0c3d2280573486f2',
    'observability': '37895f7f7b076ec6d3505e9af0512af582ec6d03a2703e31f660b545f4867272',
}
for package in (reliability, observability):
    assert hashlib.sha256(chr(10).join(sorted(package.__all__)).encode()).hexdigest() == expected[package.__name__]
    assert set(package._EXPORT_TARGETS) <= set(package.__all__)
    for name in package.__all__:
        value = getattr(package, name)
        assert name in dir(package)
        if name in package._EXPORT_TARGETS:
            owner = importlib.import_module(package._EXPORT_TARGETS[name])
            assert value is getattr(owner, name), name
    try:
        getattr(package, 'not_a_public_primitive')
    except AttributeError:
        pass
    else:
        raise AssertionError('unknown public primitive was invented')
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=30)
