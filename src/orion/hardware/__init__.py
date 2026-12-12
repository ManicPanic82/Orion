"""Hardware and performance validation for Orion."""

from orion.hardware.forecast import ResourceForecast, ResourceSample, forecast_resource_pressure
from orion.hardware.manager import HardwareManager
from orion.hardware.models import (
    BenchmarkResult,
    EnvironmentManifest,
    GPUInfo,
    HardwareInventory,
    TelemetrySnapshot,
    Vendor,
)

__all__ = [
    "BenchmarkResult",
    "EnvironmentManifest",
    "GPUInfo",
    "HardwareInventory",
    "HardwareManager",
    "ResourceForecast",
    "ResourceSample",
    "TelemetrySnapshot",
    "forecast_resource_pressure",
    "Vendor",
]
# Aliases
HardwareMonitor = HardwareManager
