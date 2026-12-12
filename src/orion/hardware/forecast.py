"""Short-horizon resource pressure forecasting from measured telemetry.

This is a pure analysis layer. It does not poll hardware or claim forecast
values are measurements. The caller owns sampling, freshness checks and UI.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite
from statistics import fmean


@dataclass(frozen=True, slots=True)
class ResourceSample:
    """One monotonic-time resource measurement."""

    elapsed_seconds: float
    ram_used_mb: float
    ram_total_mb: float
    vram_used_mb: float = 0.0
    vram_total_mb: float = 0.0

    def __post_init__(self) -> None:
        values = (
            self.elapsed_seconds,
            self.ram_used_mb,
            self.ram_total_mb,
            self.vram_used_mb,
            self.vram_total_mb,
        )
        if not all(isfinite(value) for value in values):
            raise ValueError("resource samples must contain finite values")
        if self.elapsed_seconds < 0 or min(
            self.ram_used_mb, self.ram_total_mb, self.vram_used_mb, self.vram_total_mb
        ) < 0:
            raise ValueError("resource measurements cannot be negative")
        if self.ram_used_mb > self.ram_total_mb or self.vram_used_mb > self.vram_total_mb:
            raise ValueError("used memory cannot exceed total memory")


@dataclass(frozen=True, slots=True)
class ResourceForecast:
    status: str
    samples_used: int
    horizon_seconds: float
    ram_predicted_mb: float | None
    vram_predicted_mb: float | None
    ram_headroom_mb: float | None
    vram_headroom_mb: float | None
    reasons: tuple[str, ...]


def _slope(samples: list[ResourceSample], field: str) -> float:
    xs = [sample.elapsed_seconds for sample in samples]
    ys = [float(getattr(sample, field)) for sample in samples]
    mean_x, mean_y = fmean(xs), fmean(ys)
    denominator = sum((value - mean_x) ** 2 for value in xs)
    if denominator <= 0:
        return 0.0
    return sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / denominator


def forecast_resource_pressure(
    samples: Iterable[ResourceSample],
    *,
    horizon_seconds: float = 60.0,
    reserve_mb: float = 512.0,
    minimum_samples: int = 3,
) -> ResourceForecast:
    """Forecast RAM/VRAM headroom using bounded linear least-squares trends.

    Fewer than minimum_samples observations yield unknown. Predicted usage is
    clamped to zero and capacity. Warning means forecast headroom is below the
    reserve; critical means the reserve is already breached or capacity is hit.
    """
    if not isfinite(horizon_seconds) or horizon_seconds <= 0:
        raise ValueError("horizon_seconds must be finite and positive")
    if not isfinite(reserve_mb) or reserve_mb < 0:
        raise ValueError("reserve_mb must be finite and non-negative")
    if (
        isinstance(minimum_samples, bool)
        or not isinstance(minimum_samples, int)
        or minimum_samples < 2
    ):
        raise ValueError("minimum_samples must be an integer of at least 2")

    ordered = sorted(samples, key=lambda item: item.elapsed_seconds)[-100:]
    if len(ordered) < minimum_samples:
        return ResourceForecast(
            "unknown", len(ordered), horizon_seconds, None, None, None, None,
            ("insufficient telemetry samples",),
        )
    if len({sample.elapsed_seconds for sample in ordered}) < 2:
        return ResourceForecast(
            "unknown", len(ordered), horizon_seconds, None, None, None, None,
            ("telemetry timestamps do not span an interval",),
        )

    latest = ordered[-1]
    ram_prediction = min(
        latest.ram_total_mb,
        max(0.0, latest.ram_used_mb + _slope(ordered, "ram_used_mb") * horizon_seconds),
    )
    ram_headroom = latest.ram_total_mb - ram_prediction

    vram_prediction: float | None = None
    vram_headroom: float | None = None
    if latest.vram_total_mb > 0:
        vram_prediction = min(
            latest.vram_total_mb,
            max(0.0, latest.vram_used_mb + _slope(ordered, "vram_used_mb") * horizon_seconds),
        )
        vram_headroom = latest.vram_total_mb - vram_prediction

    headrooms = [ram_headroom]
    if vram_headroom is not None:
        headrooms.append(vram_headroom)
    reasons: list[str] = []
    if latest.ram_total_mb - latest.ram_used_mb < reserve_mb:
        reasons.append("current RAM headroom is below reserve")
    if ram_headroom < reserve_mb:
        reasons.append("forecast RAM headroom is below reserve")
    if vram_headroom is not None:
        if latest.vram_total_mb - latest.vram_used_mb < reserve_mb:
            reasons.append("current VRAM headroom is below reserve")
        if vram_headroom < reserve_mb:
            reasons.append("forecast VRAM headroom is below reserve")

    critical = any(value <= 0 for value in headrooms) or any(
        reason.startswith("current ") for reason in reasons
    )
    status = "critical" if critical else "warning" if reasons else "normal"
    return ResourceForecast(
        status,
        len(ordered),
        horizon_seconds,
        ram_prediction,
        vram_prediction,
        ram_headroom,
        vram_headroom,
        tuple(reasons),
    )
