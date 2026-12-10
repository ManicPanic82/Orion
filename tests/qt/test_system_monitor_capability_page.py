"""System Monitor displays validation markers without claiming hardware support."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel

from orion.hardware.capability import (
    BackendObservation,
    CapabilityReport,
    ObservedGpu,
    ValidationStatus,
)
from orion.hardware.models import HardwareInventory, TelemetrySnapshot
from orion.ui.pages.system_monitor import SystemMonitorPage


def _report() -> CapabilityReport:
    return CapabilityReport(
        gpus=(ObservedGpu(name="GTX 980", vendor="NVIDIA", memory_mb=4096),),
        modules={"torch": True, "transformers": False},
        backend=BackendObservation(
            device_discovery="observed", backend="local", reason="probe observed a device"
        ),
        validation=ValidationStatus(),
    )


def test_system_monitor_shows_observations_and_unvalidated_status(qtbot) -> None:
    report = _report()

    class FakeHardware:
        def collect_inventory(self) -> HardwareInventory:
            return HardwareInventory()

        def get_inventory(self) -> HardwareInventory:
            return self.collect_inventory()

        def record_telemetry(self, snapshot: TelemetrySnapshot) -> TelemetrySnapshot:
            return snapshot

        def get_telemetry(self) -> list[TelemetrySnapshot]:
            return []

        def capability_report(self) -> CapabilityReport:
            return report

    page = SystemMonitorPage(FakeHardware())  # type: ignore[arg-type]
    qtbot.addWidget(page)
    # The inventory collection is asynchronous; wait for the worker to finish.
    qtbot.waitUntil(lambda: page._inventory_worker is None)
    label = page.findChild(QLabel, "CapabilitySummary")
    assert label is not None
    text = label.text().lower()
    assert "device discovery: observed" in text
    assert "torch=yes" in text
    assert "transformers=no" in text
    assert text.count("unvalidated") == 4
    assert "probe observed a device" in text
