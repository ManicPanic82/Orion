"""Runtime routing must reject missing, stale and malformed benchmark evidence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from orion.core.composition import routing_benchmark_is_fresh


NOW = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)


def record(**overrides):
    value = {
        "benchmark_id": "run-001",
        "benchmark_measured_at": NOW.isoformat(),
        "benchmark_max_age_days": 30,
    }
    value.update(overrides)
    return value


def test_fresh_benchmark_evidence_is_accepted():
    assert routing_benchmark_is_fresh(record(), now=NOW)


def test_stale_future_and_missing_benchmarks_are_rejected():
    assert not routing_benchmark_is_fresh(
        record(benchmark_measured_at=(NOW - timedelta(days=31)).isoformat()), now=NOW
    )
    assert not routing_benchmark_is_fresh(
        record(benchmark_measured_at=(NOW + timedelta(seconds=1)).isoformat()), now=NOW
    )
    assert not routing_benchmark_is_fresh({"supported_tasks": ["general"]}, now=NOW)


def test_benchmark_age_cannot_be_extended_beyond_policy():
    assert not routing_benchmark_is_fresh(record(benchmark_max_age_days=365), now=NOW)
    assert not routing_benchmark_is_fresh(record(benchmark_max_age_days=0), now=NOW)
    assert not routing_benchmark_is_fresh(record(benchmark_max_age_days=float("nan")), now=NOW)


def test_naive_timestamps_are_rejected():
    assert not routing_benchmark_is_fresh(
        record(benchmark_measured_at="2026-12-12T16:00:00"), now=NOW
    )
    assert not routing_benchmark_is_fresh(record(), now=datetime(2026, 12, 12, 16, 0))
