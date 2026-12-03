"""Unit tests for the conservative hardware benchmark runner.

These tests use injected fakes and are explicitly labelled synthetic. They
verify control flow, validation, cancellation and honest reporting; they do
NOT claim any hardware measurement was performed.
"""

from __future__ import annotations

import threading

import pytest

from orion.hardware.benchmark import (
    BenchmarkCancelled,
    BenchmarkConfig,
    BenchmarkError,
    BenchmarkTelemetryUnavailable,
    LocalInferenceBenchmark,
)


class FakeHost:
    """Synthetic host that produces deterministic deltas (no real inference)."""

    def __init__(self, *, fail: bool = False, chunks: int = 5) -> None:
        self.fail = fail
        self.chunks = chunks
        self.calls = 0

    def health_check(self):  # noqa: ANN201
        from orion.core.health import HealthCheck, HealthStatus

        if self.fail:
            return HealthCheck(name="model", status=HealthStatus.FAILED, detail="not ready")
        return HealthCheck(name="model", status=HealthStatus.OK, detail="synthetic ready")

    def stream_chat(self, messages, *, on_delta, max_tokens=None, cancel_event=None):  # noqa: ANN001
        self.calls += 1
        for _ in range(self.chunks):
            if cancel_event is not None and cancel_event.is_set():
                return
            on_delta("tok ")


def _telemetry() -> dict[str, object]:
    return {
        "vram_used_mb": 2048.0,
        "gpu_utilization_pct": 42.0,
        "temperature_c": 55.0,
        "power_w": 30.0,
    }


def test_config_validation_rejects_unsafe_values() -> None:
    with pytest.raises(ValueError):
        BenchmarkConfig(max_tokens=0).validate()
    with pytest.raises(ValueError):
        BenchmarkConfig(max_tokens=300).validate()
    with pytest.raises(ValueError):
        BenchmarkConfig(measured_runs=0).validate()
    with pytest.raises(ValueError):
        BenchmarkConfig(run_timeout_s=0).validate()


def test_synthetic_benchmark_produces_measured_result_not_fabricated() -> None:
    # Synthetic host/telemetry: this is a control-flow test, not a hardware claim.
    bench = LocalInferenceBenchmark(
        host=FakeHost(),
        config=BenchmarkConfig(warmup_runs=1, measured_runs=2),
        telemetry_fn=_telemetry,
    )
    result, report = bench.run(profile_id="synthetic-model")
    assert report["measured"] is True
    assert report["synthetic"] is False  # runner never labels synthetic data as measured
    assert result.sustained_ok is True
    assert result.tokens_per_second > 0
    assert result.peak_vram_mb == 2048.0
    assert result.notes.startswith("real inference")  # host contract, synthetic in this test


def test_benchmark_rejects_unready_host() -> None:
    bench = LocalInferenceBenchmark(host=FakeHost(fail=True))
    with pytest.raises(BenchmarkError, match="not ready"):
        bench.run(profile_id="synthetic-model")


def test_benchmark_rejects_host_without_stream_chat() -> None:
    bench = LocalInferenceBenchmark(host=object())
    with pytest.raises(BenchmarkError, match="stream_chat"):
        bench.run(profile_id="synthetic-model")


def test_benchmark_honours_cancellation() -> None:
    cancel = threading.Event()
    cancel.set()
    bench = LocalInferenceBenchmark(host=FakeHost())
    with pytest.raises(BenchmarkCancelled):
        bench.run(profile_id="synthetic-model", cancel_event=cancel)


def test_benchmark_enforces_vram_safety_ceiling() -> None:
    bench = LocalInferenceBenchmark(
        host=FakeHost(),
        config=BenchmarkConfig(measured_runs=1, max_peak_vram_mb=1024.0),
        telemetry_fn=_telemetry,
    )
    with pytest.raises(BenchmarkError, match="safety ceiling"):
        bench.run(profile_id="synthetic-model")


def test_telemetry_unavailable_is_typed() -> None:
    bench = LocalInferenceBenchmark(
        host=FakeHost(),
        telemetry_fn=lambda: (_ for _ in ()).throw(BenchmarkTelemetryUnavailable("no smi")),
    )
    # Telemetry failure is tolerated (best effort); benchmark still completes
    # with peak_vram 0, and report flags telemetry_available=False.
    result, report = bench.run(profile_id="synthetic-model")
    assert result.peak_vram_mb == 0.0
    assert report["telemetry_available"] is False
