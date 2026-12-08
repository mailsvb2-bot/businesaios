"""Runtime platform: calculation-only native ABI; no state, authorization or business effects."""
from __future__ import annotations

import ctypes as c
import os
from functools import lru_cache
from math import isfinite
from pathlib import Path


@lru_cache(maxsize=1)
def _load(path: str):
    resolved = Path(path)
    if not resolved.is_absolute() or not resolved.is_file():
        raise RuntimeError("UIII_ANALYTICS_LIBRARY_UNAVAILABLE")
    return c.CDLL(str(resolved))


def _kernel(name, argtypes):
    path = os.environ.get("BAIOS_UIII_ANALYTICS_LIBRARY", "")
    if not path:
        return None
    fn = getattr(_load(path), name)
    fn.argtypes = argtypes
    fn.restype = c.c_int
    return fn


def amount_delta(before: int, after: int) -> int | None:
    if not all(type(x) is int and 0 <= x <= 2**63 - 1 for x in (before, after)):
        raise ValueError("UIII_AMOUNT_OUT_OF_RANGE")
    fn = _kernel("uiii_amount_delta_v1", [c.c_int64, c.c_int64, c.POINTER(c.c_int64)])
    if fn is None:
        return None
    out = c.c_int64()
    if fn(before, after, c.byref(out)):
        raise ValueError("UIII_AMOUNT_INVALID")
    return out.value


def spend_total(used: float, estimated: float) -> float | None:
    if not all(isfinite(x) and x >= 0 for x in (used, estimated)) or not isfinite(used + estimated):
        raise ValueError("UIII_SPEND_INVALID")
    fn = _kernel("uiii_spend_total_v1", [c.c_double, c.c_double, c.POINTER(c.c_double)])
    if fn is None:
        return None
    out = c.c_double()
    if fn(used, estimated, c.byref(out)) or not isfinite(out.value) or out.value < 0:
        raise ValueError("UIII_SPEND_INVALID")
    return out.value


def trend(values: list[float]) -> tuple[float, float] | None:
    fn = _kernel("uiii_trend_v1", [c.POINTER(c.c_double), c.c_size_t, c.POINTER(c.c_double)])
    if fn is None:
        return None
    if not 0 < len(values) <= 1_000_000:
        raise ValueError("UIII_TREND_BATCH_INVALID")
    data = (c.c_double * len(values))(*values)
    out = (c.c_double * 2)()
    if fn(data, len(values), out) or not all(isfinite(v) for v in out) or out[1] < 0:
        raise ValueError("UIII_TREND_INVALID")
    return out[0], out[1]


def brier(probabilities: list[float], outcomes: list[float]) -> float | None:
    pointer = c.POINTER(c.c_double)
    fn = _kernel("uiii_brier_v1", [pointer, pointer, c.c_size_t, pointer])
    if fn is None:
        return None
    if not 0 < len(probabilities) == len(outcomes) <= 1_000_000:
        raise ValueError("UIII_ANALYTICS_BATCH_INVALID")
    array = c.c_double * len(probabilities)
    out = c.c_double()
    if fn(array(*probabilities), array(*outcomes), len(probabilities), c.byref(out)):
        raise ValueError("UIII_ANALYTICS_INPUT_INVALID")
    if not isfinite(out.value) or not 0.0 <= out.value <= 1.0:
        raise RuntimeError("UIII_ANALYTICS_RESULT_INVALID")
    return out.value


def uplift(cc: int, ce: int, tc: int, te: int) -> float | None:
    if not all(type(v) is int and 0 <= v <= 2**53 for v in (cc, ce, tc, te)):
        return None
    if not (0 < ce and 0 < te and cc <= ce and tc <= te):
        return None
    fn = _kernel("uiii_uplift_v1", [c.c_uint64] * 4 + [c.POINTER(c.c_double)])
    if fn is None:
        return None
    out = c.c_double()
    if fn(cc, ce, tc, te, c.byref(out)) or not isfinite(out.value):
        raise ValueError("UIII_UPLIFT_INVALID")
    return out.value


def distinct_evidence(identities: list[tuple[str, ...]]) -> int | None:
    fn = _kernel("uiii_distinct_evidence_v1", [c.POINTER(c.c_uint64), c.c_size_t, c.POINTER(c.c_size_t)])
    if fn is None:
        return None
    if len(identities) > 1_000_000:
        raise ValueError("UIII_EVIDENCE_BATCH_INVALID")
    # Collision-free sequential labels, never send customer or source strings to FFI.
    labels: dict[tuple[str, ...], int] = {}
    values = [labels.setdefault(identity, len(labels)) for identity in identities]
    data = (c.c_uint64 * len(values))(*values)
    out = c.c_size_t()
    if fn(data, len(values), c.byref(out)) or out.value > len(values):
        raise ValueError("UIII_EVIDENCE_RESULT_INVALID")
    return out.value


def diagnostics() -> dict:
    """Live synthetic arithmetic probe, not proof of production readiness."""
    if not os.environ.get("BAIOS_UIII_ANALYTICS_LIBRARY"):
        return {"status": "python_compatibility", "native_enabled": False}
    try:
        from math import isclose

        checks = {
            "price": amount_delta(100, 125) == 25,
            "spend": spend_total(1.0, 2.0) == 3.0,
            "trend": trend([1.0, 3.0]) == (2.0, 1.0),
            "brier": brier([0.5], [1.0]) == 0.25,
            "uplift": isclose(uplift(1, 4, 2, 4), 1.0),
            "evidence": distinct_evidence([("a",), ("a",), ("b",)]) == 2,
        }
        return {"status": "native_verified" if all(checks.values()) else "native_failed",
                "native_enabled": True, "checks": checks}
    except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
        return {"status": "native_failed", "native_enabled": True}
