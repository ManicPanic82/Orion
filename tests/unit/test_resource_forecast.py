from __future__ import annotations

import pytest

from orion.hardware.forecast import ResourceSample, forecast_resource_pressure


def test_forecast_unknown_until_minimum_samples() -> None:
    result = forecast_resource_pressure([ResourceSample(0, 100, 1000)])
    assert result.status == "unknown"
    assert result.ram_predicted_mb is None


def test_forecast_warns_when_vram_reserve_will_be_breached() -> None:
    samples = [
        ResourceSample(0, 1000, 16000, 2000, 4096),
        ResourceSample(10, 1100, 16000, 2400, 4096),
        ResourceSample(20, 1200, 16000, 2800, 4096),
    ]
    result = forecast_resource_pressure(samples, horizon_seconds=30, reserve_mb=512)
    assert result.status == "warning"
    assert result.vram_headroom_mb == pytest.approx(96)


def test_forecast_marks_current_reserve_breach_critical() -> None:
    samples = [
        ResourceSample(0, 900, 1000),
        ResourceSample(10, 920, 1000),
        ResourceSample(20, 930, 1000),
    ]
    result = forecast_resource_pressure(samples, reserve_mb=100)
    assert result.status == "critical"
    assert "current RAM headroom is below reserve" in result.reasons


def test_forecast_handles_stable_usage_and_clamps_prediction() -> None:
    samples = [
        ResourceSample(0, 500, 8000, 1000, 4096),
        ResourceSample(10, 500, 8000, 1000, 4096),
        ResourceSample(20, 500, 8000, 1000, 4096),
    ]
    result = forecast_resource_pressure(samples, horizon_seconds=60)
    assert result.status == "normal"
    assert result.ram_predicted_mb == pytest.approx(500)
    assert result.vram_predicted_mb == pytest.approx(1000)


def test_forecast_rejects_invalid_samples_and_arguments() -> None:
    with pytest.raises(ValueError):
        ResourceSample(0, 200, 100)
    with pytest.raises(ValueError):
        forecast_resource_pressure([], horizon_seconds=0)
