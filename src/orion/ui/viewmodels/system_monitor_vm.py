"""System Monitor view model — real hardware inventory, telemetry and capability observations."""

from __future__ import annotations

from orion.hardware.capability import CapabilityReport
from orion.hardware.manager import HardwareManager
from orion.hardware.models import HardwareInventory, TelemetrySnapshot

__all__ = ["SystemMonitorViewModel"]


class SystemMonitorViewModel:
    """Hardware inventory, latest telemetry, and refresh via the Hardware Manager."""

    def __init__(self, hardware_manager: HardwareManager) -> None:
        self._hardware = hardware_manager

    def inventory(self) -> HardwareInventory:
        return self._hardware.get_inventory()

    def telemetry(self) -> tuple[TelemetrySnapshot, ...]:
        return tuple(self._hardware.get_telemetry())

    def capability(self) -> CapabilityReport:
        """Conservative capability observations; validation stays unvalidated."""
        return self._hardware.capability_report()

    def refresh(self) -> HardwareInventory:
        """Collect inventory and real usage telemetry without inventing readings."""
        inventory = self._hardware.collect_inventory()
        collect = getattr(self._hardware, "collect_telemetry", None)
        if callable(collect):
            collect()
        return inventory

    def forecasts(self):
        """Return RAM and per-GPU forecasts from recorded telemetry only."""
        forecast = getattr(self._hardware, "forecast_resource_pressure", None)
        if not callable(forecast):
            return ()
        telemetry = self.telemetry()
        rows = [("RAM", forecast())]
        seen: set[str] = set()
        for snapshot in telemetry:
            gpu = snapshot.gpu
            if gpu is None or not gpu.device_id or gpu.device_id in seen:
                continue
            seen.add(gpu.device_id)
            rows.append((gpu.name, forecast(gpu_device_id=gpu.device_id)))
        return tuple(rows)
