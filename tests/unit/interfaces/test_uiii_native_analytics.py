from __future__ import annotations

import os
from statistics import pstdev

import pytest

from core.experiments.evaluators.uplift_evaluator import UpliftEvaluator
import runtime.platform as native


@pytest.mark.skipif(not os.environ.get("BAIOS_UIII_ANALYTICS_LIBRARY"), reason="native release library not configured")
def test_real_native_calculation_parity(monkeypatch):
    assert native.diagnostics()["status"] == "native_verified"
    for a, b in [(0, 0), (100, 25), (0, 2**63 - 1), (2**63 - 1, 0)]:
        assert native.amount_delta(a, b) == b - a
    for values in [[1.0], [1.0, 3.0, 5.0], [-4.5, 1.2, 0.3]]:
        assert native.trend(values) == pytest.approx(
            ((values[-1] - values[0]) / max(1, len(values) - 1), pstdev(values))
        )
    for p, y in [([0.0, 0.5, 1.0], [0.0, 1.0, 1.0]), ([0.9], [0.0])]:
        assert native.brier(p, y) == pytest.approx(sum((a-b)**2 for a,b in zip(p,y)) / len(p))
    assert native.spend_total(0.1, 0.2) == 0.1 + 0.2
    assert native.distinct_evidence([("a",), ("a",), ("b",)]) == 2
    with pytest.raises(ValueError):
        native.spend_total(-1, 1)
    args = dict(control_conversions=2, control_exposures=20,
                treatment_conversions=4, treatment_exposures=20)
    actual = UpliftEvaluator(native=native.uplift).evaluate(**args)
    monkeypatch.delenv("BAIOS_UIII_ANALYTICS_LIBRARY")
    assert actual == pytest.approx(UpliftEvaluator().evaluate(**args))


def test_diagnostics_reports_unconfigured_and_broken_library(monkeypatch):
    monkeypatch.delenv("BAIOS_UIII_ANALYTICS_LIBRARY", raising=False)
    assert native.diagnostics()["status"] == "python_compatibility"
    monkeypatch.setenv("BAIOS_UIII_ANALYTICS_LIBRARY", "/nonexistent/uiii.so")
    assert native.diagnostics()["status"] == "native_failed"


def test_uplift_injected_kernel_and_fallback():
    args = dict(control_conversions=2, control_exposures=20,
                treatment_conversions=4, treatment_exposures=20)
    calls = []
    def kernel(*values):
        calls.append(values)
        return 1.0
    assert UpliftEvaluator(native=kernel).evaluate(**args) == 1.0
    assert calls == [(2, 20, 4, 20)]
    assert UpliftEvaluator(native=lambda *_: None).evaluate(**args) == UpliftEvaluator().evaluate(**args)
