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


def test_system_monitor_refresh_collects_only_real_telemetry() -> None:
    from orion.hardware.models import GPUInfo, HardwareInventory, TelemetrySnapshot
    from orion.hardware.forecast import ResourceForecast

    class FakeHardware:
        def __init__(self) -> None:
            self.collected = 0
            self.samples = [
                TelemetrySnapshot(
                    timestamp=f"2026-12-12T10:00:{index * 10:02d}+00:00",
                    ram_used_mb=1000 + index * 100,
                    ram_total_mb=16000,
                )
                for index in range(3)
            ]
            self.samples.extend(
                [
                    TelemetrySnapshot(
                        timestamp=f"2026-12-12T10:00:{index * 10:02d}+00:00",
                        gpu=GPUInfo(name="GTX 980", device_id="GPU-980"),
                        vram_used_mb=1000 + index * 100,
                        vram_total_mb=4096,
                        ram_used_mb=1000 + index * 100,
                        ram_total_mb=16000,
                    )
                    for index in range(3)
                ]
            )

        def collect_inventory(self) -> HardwareInventory:
            return HardwareInventory()

        def collect_telemetry(self) -> list[TelemetrySnapshot]:
            self.collected += 1
            return self.samples

        def get_telemetry(self) -> list[TelemetrySnapshot]:
            return self.samples

        def forecast_resource_pressure(self, *, gpu_device_id=None) -> ResourceForecast:
            return ResourceForecast(
                "normal", 3, 60, 1200, 1200 if gpu_device_id else None,
                14800, 2896 if gpu_device_id else None, (),
            )

        def capability_report(self) -> CapabilityReport:
            return CapabilityReport(
                backend=BackendObservation(device_discovery="not_run"),
                validation=ValidationStatus(),
            )

    hardware = FakeHardware()
    vm = SystemMonitorViewModel(hardware)  # type: ignore[arg-type]
    vm.refresh()
    assert hardware.collected == 1
    forecasts = vm.forecasts()
    assert [name for name, _forecast in forecasts] == ["RAM", "GTX 980"]
    assert all(forecast.status == "normal" for _name, forecast in forecasts)
