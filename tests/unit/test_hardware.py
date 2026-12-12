"""Tests for hardware inventory/telemetry."""

from __future__ import annotations

import tempfile
from pathlib import Path

from orion.hardware import BenchmarkResult, HardwareManager, TelemetrySnapshot
from orion.hardware.models import GPUInfo, Vendor


def _fake_raw(cpu="", ram="", gpu="", os_value=None):
    def _collect_raw(self: HardwareManager) -> dict[str, object]:
        return {"cpu": cpu, "ram": ram, "gpu": gpu, "os": os_value, "nvidia": ""}

    return _collect_raw


def test_inventory_collects_real_values_when_queries_succeed(monkeypatch) -> None:
    monkeypatch.setattr(
        HardwareManager,
        "_collect_raw",
        _fake_raw(
            cpu="AMD Ryzen 9 7950X",
            ram=str(64 * 1024**3),
            gpu="NVIDIA GeForce RTX 4090",
        ),
    )
    inv = HardwareManager().collect_inventory()
    assert inv.cpu == "AMD Ryzen 9 7950X"
    assert inv.ram_mb == 65536
    assert inv.gpus[0].name == "NVIDIA GeForce RTX 4090"
    assert inv.gpus[0].vendor is Vendor.NVIDIA


def test_inventory_vendor_detection() -> None:
    assert HardwareManager and _vendor_is("AMD Radeon RX 5700 XT", Vendor.AMD)
    assert _vendor_is("Intel UHD Graphics 770", Vendor.INTEL)
    assert _vendor_is("ATI Radeon HD 4800", Vendor.AMD)
    assert _vendor_is("Some Vendor XYZ", Vendor.OTHER)


def _vendor_is(name: str, expected: Vendor) -> bool:
    from orion.hardware.manager import _vendor_for_name

    return _vendor_for_name(name) is expected


def test_inventory_falls_back_when_queries_return_nothing(monkeypatch) -> None:
    monkeypatch.setattr(HardwareManager, "_collect_raw", _fake_raw())
    inv = HardwareManager().collect_inventory()
    assert inv.cpu == "unknown"
    assert inv.ram_mb == 0
    assert inv.gpus[0].name == "unknown"


def test_inventory_uses_a_single_powershell_query(monkeypatch) -> None:
    scripts: list[str] = []

    def query(self: HardwareManager, script: str, timeout: float = 15.0) -> str:
        scripts.append(script)
        return (
            '{"cpu":"Test CPU","ram":"1073741824",'
            '"gpu":[{"Name":"NVIDIA GeForce GTX 980"}],"nvidia":""}'
        )

    monkeypatch.setattr(HardwareManager, "_run_query", query)
    inventory = HardwareManager().collect_inventory()

    assert len(scripts) == 1
    assert inventory.cpu == "Test CPU"
    assert inventory.ram_mb == 1024
    assert inventory.gpus[0].name == "NVIDIA GeForce GTX 980"


def test_telemetry_is_bounded() -> None:
    from orion.hardware.manager import _MAX_TELEMETRY

    mgr = HardwareManager()
    for _ in range(_MAX_TELEMETRY + 25):
        mgr.record_telemetry(TelemetrySnapshot())
    assert len(mgr.get_telemetry()) == _MAX_TELEMETRY


def test_inventory_collected() -> None:
    mgr = HardwareManager()
    inv = mgr.collect_inventory()
    assert inv.python_version
    assert inv.gpus


def test_telemetry_recorded() -> None:
    mgr = HardwareManager()
    snap = mgr.record_telemetry(TelemetrySnapshot())
    assert mgr.get_telemetry()[0] is snap


def test_benchmark_recorded() -> None:
    mgr = HardwareManager()
    mgr.record_benchmark(BenchmarkResult(model="mock", tokens_per_second=10.0))
    assert mgr.get_benchmarks()[0].tokens_per_second == 10.0


def test_report_saved() -> None:
    mgr = HardwareManager()
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "report.json"
        mgr.save_benchmark_report(str(p))
        assert p.exists()


def test_inventory_collects_all_gpus_os_and_memory(monkeypatch) -> None:
    monkeypatch.setattr(
        HardwareManager,
        "_collect_raw",
        _fake_raw(
            os_value={
                "Caption": "Microsoft Windows 10 Pro",
                "Version": "10.0.19045",
                "BuildNumber": "19045",
                "OSArchitecture": "64-bit",
            },
            gpu=[
                {
                    "Name": "NVIDIA GeForce GTX 1660",
                    "AdapterRAM": 6442450944,
                    "DriverVersion": "1.2.3",
                    "PNPDeviceID": "PCI\\VEN_10DE",
                },
                {
                    "Name": "Intel UHD Graphics",
                    "AdapterRAM": 1073741824,
                    "DriverVersion": "4.5.6",
                    "PNPDeviceID": "PCI\\VEN_8086",
                },
            ],
        ),
    )
    inventory = HardwareManager().collect_inventory()
    assert inventory.os_version == "Microsoft Windows 10 Pro 10.0.19045 19045"
    # Their clean tip uses platform.machine() ("AMD64" on Windows).
    assert inventory.os_arch.lower() in ("amd64", "x64")
    assert len(inventory.gpus) == 2
    # Their clean tip: WMI AdapterRAM >= 4 GiB is treated as a saturation
    # marker (cannot represent modern GPUs), and nvidia-smi is unavailable
    # in this fake.
    assert inventory.gpus[0].memory_mb == 0
    assert inventory.gpus[0].driver_version == "1.2.3"
    assert inventory.gpus[1].vendor is Vendor.INTEL


def test_hardware_manager_forecasts_recorded_ram_and_vram_pressure() -> None:
    mgr = HardwareManager()
    gpu = GPUInfo(name="test GPU", device_id="GPU-test")
    mgr.record_telemetry(
        TelemetrySnapshot(
            timestamp="2026-12-12T10:00:00+00:00",
            gpu=gpu,
            ram_used_mb=1000,
            ram_total_mb=16000,
            vram_used_mb=1000,
            vram_total_mb=4096,
        )
    )
    mgr.record_telemetry(
        TelemetrySnapshot(
            timestamp="2026-12-12T10:00:10+00:00",
            gpu=gpu,
            ram_used_mb=1100,
            ram_total_mb=16000,
            vram_used_mb=1400,
            vram_total_mb=4096,
        )
    )
    mgr.record_telemetry(
        TelemetrySnapshot(
            timestamp="2026-12-12T10:00:20+00:00",
            gpu=gpu,
            ram_used_mb=1200,
            ram_total_mb=16000,
            vram_used_mb=1800,
            vram_total_mb=4096,
        )
    )

    forecast = mgr.forecast_resource_pressure(
        horizon_seconds=30, reserve_mb=1200, gpu_device_id="GPU-test"
    )
    assert forecast.status == "warning"
    assert forecast.ram_predicted_mb == 1500
    assert forecast.vram_predicted_mb == 3000


def test_hardware_manager_does_not_fabricate_forecast_without_samples() -> None:
    forecast = HardwareManager().forecast_resource_pressure()
    assert forecast.status == "unknown"
    assert forecast.samples_used == 0


def test_collect_telemetry_records_ram_and_each_gpu_separately(monkeypatch) -> None:
    import json

    payload = {
        "ram_total_mb": 32768,
        "ram_used_mb": 12000,
        "gpus": [
            {"name": "NVIDIA GeForce GTX 1660", "used": "2500", "total": "6144", "uuid": "GPU-1660"},
            {"name": "NVIDIA GeForce GTX 980", "used": "1800", "total": "4096", "uuid": "GPU-980"},
        ],
    }
    scripts: list[str] = []

    def query(self: HardwareManager, script: str, timeout: float = 15.0) -> str:
        scripts.append(script)
        return json.dumps(payload)

    monkeypatch.setattr(HardwareManager, "_run_query", query)
    manager = HardwareManager()
    snapshots = manager.collect_telemetry()

    assert len(scripts) == 1
    assert "--query-gpu=name,memory.used,memory.total,uuid" in scripts[0]
    assert len(snapshots) == 3
    assert snapshots[0].gpu is None
    assert snapshots[0].ram_used_mb == 12000
    assert {
        snapshot.gpu.device_id: (snapshot.vram_used_mb, snapshot.vram_total_mb)
        for snapshot in snapshots
        if snapshot.gpu is not None
    } == {
        "GPU-1660": (2500, 6144),
        "GPU-980": (1800, 4096),
    }


def test_collect_telemetry_does_not_record_invalid_or_missing_measurements(monkeypatch) -> None:
    monkeypatch.setattr(
        HardwareManager,
        "_run_query",
        lambda self, script, timeout=15.0: '{"ram_total_mb":0,"ram_used_mb":0,"gpus":[]}',
    )
    manager = HardwareManager()
    assert manager.collect_telemetry() == []
    assert manager.get_telemetry() == []


def test_forecasts_keep_gpu_memory_pools_separate() -> None:
    manager = HardwareManager()
    for index, (used_1660, used_980) in enumerate(((1000, 1000), (1500, 1300), (2000, 1600))):
        timestamp = f"2026-12-12T10:00:{index * 10:02d}+00:00"
        manager.record_telemetry(
            TelemetrySnapshot(timestamp=timestamp, ram_used_mb=10000, ram_total_mb=32768)
        )
        manager.record_telemetry(
            TelemetrySnapshot(
                timestamp=timestamp,
                gpu=GPUInfo(
                    name="GTX 1660", device_id="GPU-1660"
                ),
                vram_used_mb=used_1660,
                vram_total_mb=6144,
                ram_used_mb=10000,
                ram_total_mb=32768,
            )
        )
        manager.record_telemetry(
            TelemetrySnapshot(
                timestamp=timestamp,
                gpu=__import__("orion.hardware.models", fromlist=["GPUInfo"]).GPUInfo(
                    name="GTX 980", device_id="GPU-980"
                ),
                vram_used_mb=used_980,
                vram_total_mb=4096,
                ram_used_mb=10000,
                ram_total_mb=32768,
            )
        )

    forecast_1660 = manager.forecast_resource_pressure(gpu_device_id="GPU-1660")
    forecast_980 = manager.forecast_resource_pressure(gpu_device_id="GPU-980")
    assert forecast_1660.vram_headroom_mb != forecast_980.vram_headroom_mb
    assert forecast_1660.samples_used == forecast_980.samples_used == 3
