"""System Monitor exposes conservative capability observations, not validation."""

from __future__ import annotations

from orion.hardware.capability import (
    BackendObservation,
    CapabilityReport,
    ObservedGpu,
    ValidationStatus,
)
from orion.hardware.manager import HardwareManager
from orion.ui.viewmodels.system_monitor_vm import SystemMonitorViewModel


def test_system_monitor_vm_reports_unvalidated_capability() -> None:
    report = SystemMonitorViewModel(HardwareManager()).capability()
    assert isinstance(report, CapabilityReport)
    validation = report.validation.as_dict()
    assert set(validation) == {
        "gtx_980_maxwell",
        "gtx_1660_training_connector",
        "inference_benchmarks",
        "sustained_operation",
    }
    assert set(validation.values()) == {"unvalidated"}
    assert report.backend.device_discovery in {"not_run", "observed", "failed"}


def test_system_monitor_vm_uses_injected_hardware_manager() -> None:
    report = CapabilityReport(
        gpus=(ObservedGpu(name="GTX 980", vendor="NVIDIA", memory_mb=4096),),
        modules={"torch": True},
        backend=BackendObservation(device_discovery="observed", reason="probe observed a device"),
        validation=ValidationStatus(),
    )

    class FakeHardware:
        def capability_report(self) -> CapabilityReport:
            return report

    assert SystemMonitorViewModel(FakeHardware()).capability() is report  # type: ignore[arg-type]
