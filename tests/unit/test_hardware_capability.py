"""Tests for honest, Qt-free hardware capability reporting."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

import pytest

# The current tree has a pre-existing circular import when ``orion.models``
# is imported before ``orion.core`` (outside this test's ownership). Prime core
# at collection time so this isolated run matches the full suite's import order;
# no capability behaviour depends on it.
import orion.core  # noqa: F401
from orion.hardware import BenchmarkResult, HardwareManager, TelemetrySnapshot
from orion.hardware import capability as capability_module
from orion.hardware.capability import (
    DISCOVERY_FAILED,
    DISCOVERY_NOT_RUN,
    DISCOVERY_OBSERVED,
    UNVALIDATED,
    HardwareCapabilityReporter,
)
from orion.hardware.models import GPUInfo, HardwareInventory, Vendor


@dataclass
class FakeProbe:
    """Deterministic probe result. Never claims validation on its own."""

    backend: str = "local"
    device: str = "unvalidated"
    available: bool = False
    reason: str = ""
    missing_modules: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)


def _inventory(*gpu_names: str) -> HardwareInventory:
    return HardwareInventory(
        os_version="Microsoft Windows 10 Pro 10.0.19045",
        os_arch="AMD64",
        cpu="Intel(R) Core(TM) i7-6700K CPU @ 4.00GHz",
        ram_mb=32768,
        python_version="3.12.10",
        gpus=[GPUInfo(name=name, vendor=Vendor.NVIDIA, memory_mb=4096) for name in gpu_names],
    )


def _report(*gpu_names: str, probe: Any | None = None, modules: tuple[str, ...] = ()) -> Any:
    probe_fn = (lambda: probe) if probe is not None else (lambda: FakeProbe())
    return HardwareCapabilityReporter(
        _inventory(*gpu_names), modules=modules, probe_fn=probe_fn
    ).report()


def test_report_observes_inventory_values_only() -> None:
    report = _report("NVIDIA GeForce GTX 980", "NVIDIA GeForce GTX 1660")
    observation = report.as_dict()["observation"]
    assert observation["os_version"] == "Microsoft Windows 10 Pro 10.0.19045"
    assert observation["os_arch"] == "AMD64"
    assert observation["cpu"] == "Intel(R) Core(TM) i7-6700K CPU @ 4.00GHz"
    assert observation["ram_mb"] == 32768
    assert observation["python_version"] == "3.12.10"
    assert [gpu["name"] for gpu in observation["gpus"]] == [
        "NVIDIA GeForce GTX 980",
        "NVIDIA GeForce GTX 1660",
    ]
    assert [gpu["vendor"] for gpu in observation["gpus"]] == ["NVIDIA", "NVIDIA"]
    assert [gpu["memory_mb"] for gpu in observation["gpus"]] == [4096, 4096]


def test_module_presence_uses_find_spec_without_importing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_find_spec(name: str) -> object | None:
        calls.append(name)
        return object() if name == "torch" else None

    monkeypatch.setattr(capability_module.importlib.util, "find_spec", fake_find_spec)
    report = _report(modules=("torch", "transformers"))
    assert report.modules == {"torch": True, "transformers": False}
    assert calls == ["torch", "transformers"]


def test_find_spec_failure_is_reported_as_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_find_spec(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(capability_module.importlib.util, "find_spec", failing_find_spec)
    report = _report(modules=("torch",))
    assert report.modules == {"torch": False}


def test_backend_device_discovery_is_not_run_without_probe_evidence() -> None:
    report = _report(
        probe=FakeProbe(device="cuda:0", available=True, details={"device_discovery": "not_run"})
    )
    assert report.backend.device_discovery == DISCOVERY_NOT_RUN
    assert report.backend.probe_reported_available is False
    assert "ignored" in report.backend.reason


def test_injected_probe_observed_discovery_does_not_become_validation() -> None:
    report = _report(
        "NVIDIA GeForce GTX 980",
        probe=FakeProbe(
            backend="local",
            device="observed-device",
            available=True,
            reason="probe observed a device",
            details={"device_discovery": "observed", "gtx_980_maxwell_validation": UNVALIDATED},
        ),
    )
    assert report.backend.device_discovery == DISCOVERY_OBSERVED
    assert report.backend.probe_reported_available is True
    assert report.validation.as_dict() == {
        "gtx_980_maxwell": UNVALIDATED,
        "gtx_1660_training_connector": UNVALIDATED,
        "inference_benchmarks": UNVALIDATED,
        "sustained_operation": UNVALIDATED,
    }
    assert report.maxwell_candidate_present() is True
    assert report.validation.gtx_980_maxwell == UNVALIDATED


def test_injected_probe_failure_is_explicit_and_never_available() -> None:
    def failing_probe() -> FakeProbe:
        raise ValueError("local/path/private-detail must not be echoed")

    report = HardwareCapabilityReporter(_inventory(), probe_fn=failing_probe).report()
    assert report.backend.device_discovery == DISCOVERY_FAILED
    assert report.backend.probe_reported_available is False
    assert "ValueError" in report.backend.reason
    assert "private-detail" not in report.backend.reason
    assert report.backend.details["probe_error"] == "ValueError"


def test_malformed_probe_result_is_failed() -> None:
    report = HardwareCapabilityReporter(_inventory(), probe_fn=lambda: None).report()
    assert report.backend.device_discovery == DISCOVERY_FAILED
    assert "NoneType" in report.backend.reason
    assert report.backend.probe_reported_available is False


def test_probe_details_are_redacted_and_bounded() -> None:
    probe = FakeProbe(
        details={
            "api_token": "secret-value",
            "device_discovery": "observed",
            "unknown": object(),
        }
    )
    report = _report(probe=probe)
    details = report.backend.as_dict()["details"]
    assert details["api_token"] == "[redacted]"
    assert details["device_discovery"] == "observed"
    assert details["unknown"].startswith("<")


def test_absent_gpus_and_modules_report_presence_only() -> None:
    report = _report(modules=("torch", "unsloth"))
    assert report.gpus == ()
    assert report.is_gpu_observed("980") is False
    assert report.maxwell_candidate_present() is False
    assert all(value is False for value in report.modules.values())
    assert report.as_dict()["predicates"]["gpu_observed"] is False

    unknown = HardwareCapabilityReporter(
        HardwareInventory(gpus=[GPUInfo(name="unknown", vendor=Vendor.OTHER)]),
        probe_fn=lambda: FakeProbe(),
    ).report()
    assert unknown.gpus == ()
    assert unknown.maxwell_candidate_present() is False
    assert unknown.as_dict()["predicates"]["gpu_observed"] is False


def test_gpu_predicates_are_presence_only() -> None:
    report = _report("ASUS ROG STRIX GTX 980 DirectCU II OC", "Intel UHD Graphics")
    assert report.is_gpu_observed("gtx 980") is True
    assert report.is_gpu_observed("") is False
    assert report.is_gpu_observed("rx 7900") is False
    assert report.maxwell_candidate_present() is True
    assert report.validation.gtx_980_maxwell == UNVALIDATED
    assert report.validation.gtx_1660_training_connector == UNVALIDATED


def test_report_as_dict_is_exportable_and_stable() -> None:
    report = _report("NVIDIA GeForce GTX 1660", probe=FakeProbe())
    data = json.loads(json.dumps(report.as_dict()))
    assert data == report.as_dict()
    assert data["schema_version"] == "1.0"
    assert data["generated_at"]
    assert data["backend"]["device_discovery"] == DISCOVERY_NOT_RUN
    assert all(value == UNVALIDATED for value in data["validation"].values())
    assert "cuda_version" not in json.dumps(data)


def test_manager_capability_report_reuses_cached_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = HardwareManager()
    cached = _inventory("NVIDIA GeForce GTX 980")
    manager._inventory = cached

    def forbidden_query(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("inventory must not be recollected")

    monkeypatch.setattr(manager, "_run_query", forbidden_query)
    report = manager.capability_report(probe_fn=lambda: FakeProbe())
    assert manager._inventory is cached
    assert report.as_dict()["observation"]["gpus"][0]["name"] == "NVIDIA GeForce GTX 980"


def test_manager_capability_report_collects_when_no_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = HardwareManager()

    def query(self: HardwareManager, script: str, timeout: float = 15.0) -> str:
        if "Win32_Processor" in script:
            return "Fake CPU"
        if "Win32_VideoController" in script:
            return "NVIDIA GeForce GTX 1660"
        return ""

    monkeypatch.setattr(HardwareManager, "_run_query", query)
    report = manager.capability_report(probe_fn=lambda: FakeProbe())
    assert manager._inventory is not None
    assert report.as_dict()["observation"]["cpu"] == "Fake CPU"
    assert report.maxwell_candidate_present() is False
    assert report.validation.gtx_1660_training_connector == UNVALIDATED


def test_manager_probe_backend_delegates_to_module_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = FakeProbe(backend="injected-probe")
    fake_module = ModuleType("orion.models.host_real")
    calls: list[int] = []

    def fake_probe() -> FakeProbe:
        calls.append(1)
        return sentinel

    fake_module.probe_local_backend = fake_probe  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "orion.models.host_real", fake_module)
    assert HardwareManager().probe_backend() is sentinel
    assert calls == [1]


def test_default_probe_is_read_only_and_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_module = ModuleType("orion.models.host_real")
    fake_module.probe_local_backend = lambda: FakeProbe(  # type: ignore[attr-defined]
        reason="no validation recorded", details={"device_discovery": "not_run"}
    )
    monkeypatch.setitem(sys.modules, "orion.models.host_real", fake_module)
    report = HardwareCapabilityReporter(_inventory()).report()
    assert report.backend.device_discovery == DISCOVERY_NOT_RUN
    assert report.backend.probe_reported_available is False
    assert all(value == UNVALIDATED for value in report.validation.as_dict().values())


def test_existing_manager_semantics_are_unchanged() -> None:
    manager = HardwareManager()
    manager._inventory = _inventory("NVIDIA GeForce GTX 1660")
    manager.record_telemetry(TelemetrySnapshot(ram_total_mb=32768))
    manager.record_benchmark(BenchmarkResult(model="fake", tokens_per_second=10.0))

    manifest = manager.export_environment()
    assert "validation_status" not in manifest.as_dict()
    assert set(manifest.as_dict()) == {
        "os_version",
        "os_arch",
        "cpu",
        "ram_mb",
        "gpus",
        "python_version",
        "cuda_version",
        "torch_version",
        "created_at",
    }
    manager.capability_report(probe_fn=lambda: FakeProbe())
    assert len(manager.get_telemetry()) == 1
    assert len(manager.get_benchmarks()) == 1
    assert manager.get_benchmarks()[0].tokens_per_second == 10.0
