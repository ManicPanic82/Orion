"""Validation for reproducible model benchmark evidence and routing metadata."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from orion.models.benchmark import ModelBenchmark, apply_benchmark_to_profile
from orion.models.profile import ModelProfile


NOW = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)


def make_benchmark(**overrides: object) -> ModelBenchmark:
    values = {
        "benchmark_id": "run-20261212-001",
        "measured_at": NOW.isoformat(),
        "model_id": "qwen2.5-1.5b",
        "model_revision": "revision-abc",
        "model_sha256": "a" * 64,
        "backend": "llama.cpp",
        "backend_version": "b12532",
        "quantisation": "Q4_K_M",
        "context_tokens": 4096,
        "device": "gpu",
        "gpu_uuid": "GPU-980-UUID",
        "gpu_name": "NVIDIA GeForce GTX 980",
        "gpu_total_vram_mb": 4096,
        "driver_version": "560.94",
        "cuda_version": "12.6",
        "load_time_ms": 2570.0,
        "first_token_latency_ms": 225.0,
        "prompt_tokens_per_second": 120.0,
        "generation_tokens_per_second": 39.6,
        "peak_vram_mb": 2770,
        "peak_ram_mb": 8200,
        "quality_score": 0.91,
        "quality_dataset": "orion-heldout-v1",
        "sample_count": 60,
        "supported_tasks": ("general", "reasoning"),
        "environment": {"os": "Windows 10", "python": "3.12"},
    }
    values.update(overrides)
    return ModelBenchmark(**values)  # type: ignore[arg-type]


def make_profile(**overrides: object) -> ModelProfile:
    values = {
        "profile_id": "qwen-profile",
        "name": "Qwen profile",
        "base_model": {
            "identity": "qwen2.5-1.5b",
            "revision": "revision-abc",
            "backend": "llama.cpp",
        },
        "backend": "llama.cpp",
        "quantisation": "Q4_K_M",
        "context_limit": 2048,
        "generation_limit": 512,
        "metadata": {"model_sha256": "a" * 64},
    }
    values.update(overrides)
    return ModelProfile(**values)  # type: ignore[arg-type]


def test_benchmark_round_trips_and_retains_device_identity(tmp_path) -> None:
    benchmark = make_benchmark()
    path = tmp_path / "benchmarks" / "gtx980.json"
    benchmark.save(path)
    restored = ModelBenchmark.load(path)
    assert restored == benchmark
    assert restored.gpu_uuid == "GPU-980-UUID"
    assert restored.peak_vram_mb == 2770


def test_fresh_gpu_benchmark_produces_routing_metadata_without_pooling() -> None:
    benchmark = make_benchmark()
    routing = benchmark.routing_metadata(now=NOW + timedelta(days=1))
    assert routing["gpu_uuid"] == "GPU-980-UUID"
    assert routing["measured_peak_vram_mb"] == 2770
    assert routing["estimated_vram_mb"] == 3186
    assert "available_vram_mb" not in routing
    assert "available_vram_by_device" not in routing


def test_stale_or_future_benchmark_cannot_produce_routing_metadata() -> None:
    stale = make_benchmark(measured_at=(NOW - timedelta(days=31)).isoformat())
    future = make_benchmark(measured_at=(NOW + timedelta(minutes=1)).isoformat())
    with pytest.raises(ValueError, match="stale"):
        stale.routing_metadata(now=NOW)
    with pytest.raises(ValueError, match="stale"):
        future.routing_metadata(now=NOW)


def test_gpu_benchmark_requires_explicit_device_uuid_and_real_vram() -> None:
    with pytest.raises(ValueError, match="gpu_uuid"):
        make_benchmark(gpu_uuid=None)
    with pytest.raises(ValueError, match="peak_vram_mb"):
        make_benchmark(peak_vram_mb=None)


def test_invalid_metrics_and_hash_are_rejected() -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        make_benchmark(model_sha256="not-a-hash")
    with pytest.raises(ValueError, match="finite and positive"):
        make_benchmark(generation_tokens_per_second=float("nan"))
    with pytest.raises(ValueError, match="quality_score"):
        make_benchmark(quality_score=1.1)


def test_cpu_benchmark_does_not_claim_gpu_memory() -> None:
    benchmark = make_benchmark(
        device="cpu",
        gpu_uuid=None,
        gpu_name=None,
        gpu_total_vram_mb=None,
        driver_version=None,
        cuda_version=None,
        peak_vram_mb=None,
    )
    routing = benchmark.routing_metadata(now=NOW)
    assert routing["device"] == "cpu"
    assert "gpu_uuid" not in routing
    assert "estimated_vram_mb" not in routing


def test_profile_only_receives_metadata_from_matching_fresh_benchmark() -> None:
    profile = make_profile()
    routing = apply_benchmark_to_profile(profile, make_benchmark(), now=NOW)
    assert profile.metadata["routing"] == routing
    assert profile.metadata["model_sha256"] == "a" * 64
    assert routing["gpu_uuid"] == "GPU-980-UUID"
    assert routing["quality_score"] == 0.91


def test_profile_artifact_hash_must_match_exact_benchmark() -> None:
    profile = make_profile(metadata={"model_sha256": "b" * 64})
    with pytest.raises(ValueError, match="model_sha256"):
        apply_benchmark_to_profile(profile, make_benchmark(), now=NOW)
    assert "routing" not in profile.metadata


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("model_id", "different-model", "model_id"),
        ("model_revision", "different-revision", "model_revision"),
        ("backend", "other-backend", "backend"),
        ("quantisation", "Q8_0", "quantisation"),
        ("context_tokens", 1024, "context"),
    ],
)
def test_profile_identity_and_configuration_mismatch_is_rejected(
    field: str, value: object, message: str
) -> None:
    profile = make_profile()
    benchmark = make_benchmark(**{field: value})
    with pytest.raises(ValueError, match=message):
        apply_benchmark_to_profile(profile, benchmark, now=NOW)
    assert "routing" not in profile.metadata


def test_profile_is_not_mutated_when_benchmark_is_stale() -> None:
    profile = make_profile()
    benchmark = make_benchmark(measured_at=(NOW - timedelta(days=31)).isoformat())
    with pytest.raises(ValueError, match="stale"):
        apply_benchmark_to_profile(profile, benchmark, now=NOW)
    assert "routing" not in profile.metadata
