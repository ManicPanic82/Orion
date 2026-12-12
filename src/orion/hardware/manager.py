"""Hardware and performance manager for Orion."""

from __future__ import annotations

import json
import platform
import sys
import threading
from collections import deque
from datetime import datetime
from math import isfinite
from typing import TYPE_CHECKING, Any

from orion.hardware.capability import (
    CapabilityReport,
    HardwareCapabilityReporter,
    ProbeFn,
    default_backend_probe,
)

if TYPE_CHECKING:
    from orion.models.host_real import BackendCapabilityProbe
from orion.hardware.forecast import (
    ResourceForecast,
    ResourceSample,
    forecast_resource_pressure,
)
from orion.hardware.models import (
    BenchmarkResult,
    EnvironmentManifest,
    GPUInfo,
    HardwareInventory,
    TelemetrySnapshot,
    Vendor,
)


def _vendor_for_name(name: str) -> Vendor:
    upper = name.upper()
    if "NVIDIA" in upper:
        return Vendor.NVIDIA
    if "AMD" in upper or "ATI" in upper:
        return Vendor.AMD
    if "INTEL" in upper:
        return Vendor.INTEL
    return Vendor.OTHER


# One PowerShell process per inventory collection: spawning five cost ~6.5 s.
_INVENTORY_SCRIPT = (
    "$result = [ordered]@{};"
    "$result.cpu = (Get-CimInstance -ClassName Win32_Processor -ErrorAction SilentlyContinue "
    "| Select-Object -First 1 -ExpandProperty Name);"
    "$result.ram = (Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction SilentlyContinue "
    "| Select-Object -First 1 -ExpandProperty TotalPhysicalMemory);"
    "$result.os = (Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction SilentlyContinue "
    "| Select-Object -First 1 Caption,Version,BuildNumber);"
    "$result.gpu = (Get-CimInstance -ClassName Win32_VideoController -ErrorAction SilentlyContinue "
    "| Where-Object { $_.Name -and $_.Name -notlike '*Microsoft*' } "
    "| Select-Object Name,DriverVersion,PNPDeviceID,AdapterRAM);"
    "$tool = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue;"
    "if ($tool) { $result.nvidia = ((& $tool.Source "
    "--query-gpu=name,memory.total,driver_version,uuid "
    '--format=csv,noheader,nounits) -join "`n") } '
    "else { $result.nvidia = '' };"
    "[pscustomobject]$result | ConvertTo-Json -Compress -Depth 4"
)


# Read-only live memory telemetry. NVIDIA VRAM is reported per physical GPU;
# values are never summed into a fictitious shared memory pool.
_TELEMETRY_SCRIPT = (
    "$os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction SilentlyContinue;"
    "$ramTotal = 0; $ramUsed = 0;"
    "if ($os) { $ramTotal = [math]::Round($os.TotalVisibleMemorySize / 1024, 0); "
    "$ramUsed = [math]::Round(($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / 1024, 0) };"
    "$gpus = @(); $tool = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue;"
    "if ($tool) { $rows = & $tool.Source --query-gpu=name,memory.used,memory.total,uuid "
    "--format=csv,noheader,nounits; foreach ($line in $rows) { "
    "$parts = $line -split ',\\s*'; if ($parts.Count -ge 4) { "
    "$gpus += [pscustomobject]@{ "
    "name=$parts[0]; used=$parts[1]; "
    "total=$parts[2]; uuid=$parts[3] } } } };"
    "[pscustomobject]@{ ram_total_mb=$ramTotal; ram_used_mb=$ramUsed; gpus=$gpus } "
    "| ConvertTo-Json -Compress -Depth 4"
)

_MAX_TELEMETRY = 1000


class HardwareManager:
    def __init__(self) -> None:
        self._inventory: HardwareInventory | None = None
        self._telemetry: deque[TelemetrySnapshot] = deque(maxlen=_MAX_TELEMETRY)
        self._telemetry_lock = threading.RLock()
        self._benchmarks: list[BenchmarkResult] = []
        self._telemetry_refresh_lock = threading.Lock()

    def _run_query(self, script: str, timeout: float = 15.0) -> str:
        """Run a PowerShell query and return its trimmed stdout, or "" on failure."""
        import subprocess

        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return (proc.stdout or "").strip()
        except Exception:
            return ""

    def _collect_raw(self) -> dict[str, Any]:
        """Run the single inventory query and decode its JSON (empty on failure)."""
        raw = self._run_query(_INVENTORY_SCRIPT)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def collect_inventory(self) -> HardwareInventory:
        # Real collection: one PowerShell (no external deps) query on Windows.
        raw = self._collect_raw()
        cpu = str(raw.get("cpu") or "").strip()
        try:
            ram_mb = int(raw.get("ram") or 0) // (1024 * 1024)
        except (TypeError, ValueError):
            ram_mb = 0
        os_raw = raw.get("os")
        gpu_raw = raw.get("gpu")
        nvidia_value = raw.get("nvidia")
        if isinstance(nvidia_value, list):
            nvidia_raw = "\n".join(str(item) for item in nvidia_value)
        else:
            nvidia_raw = str(nvidia_value or "")

        os_version = platform.platform()
        if isinstance(os_raw, dict):
            caption = str(os_raw.get("Caption", "")).strip()
            version = str(os_raw.get("Version", "")).strip()
            build = str(os_raw.get("BuildNumber", "")).strip()
            os_version = " ".join(part for part in (caption, version, build) if part)
        elif os_raw:
            os_version = str(os_raw)

        gpu_items: list[dict[str, object] | str] = []
        if isinstance(gpu_raw, dict):
            gpu_items = [gpu_raw]
        elif isinstance(gpu_raw, list):
            gpu_items = gpu_raw
        elif isinstance(gpu_raw, str) and gpu_raw:
            # Retain compatibility with a single plain-text device name
            # returned by older PowerShell wrappers and test doubles.
            gpu_items = [line.strip() for line in gpu_raw.splitlines() if line.strip()]

        gpus: list[GPUInfo] = []
        for item in gpu_items:
            if isinstance(item, str):
                name = item
                driver = ""
                device_id = ""
                memory_bytes = 0
            elif isinstance(item, dict):
                name = str(item.get("Name") or "")
                driver = str(item.get("DriverVersion") or "")
                device_id = str(item.get("PNPDeviceID") or "")
                try:
                    memory_bytes = int(item.get("AdapterRAM") or 0)
                except (TypeError, ValueError):
                    memory_bytes = 0
                # Win32_VideoController.AdapterRAM is a 32-bit field; a
                # 4-GiB value is commonly a saturation marker, not real VRAM.
                if memory_bytes >= 4 * 1024**3:
                    memory_bytes = 0
            else:
                continue
            if name:
                vendor = _vendor_for_name(name)
                # Prefer nvidia-smi's per-device rows for NVIDIA adapters;
                # WMI cannot distinguish identical models reliably.
                if vendor is Vendor.NVIDIA and nvidia_raw:
                    continue
                gpus.append(
                    GPUInfo(
                        name=name,
                        vendor=vendor,
                        memory_mb=max(memory_bytes, 0) // (1024 * 1024),
                        driver_version=driver,
                        device_id=device_id,
                    )
                )

        inventory = HardwareInventory(
            os_version=os_version,
            os_arch=platform.machine() or "unknown",
            cpu=cpu or "unknown",
            ram_mb=ram_mb,
            python_version=sys.version.split()[0],
            gpus=gpus or [GPUInfo(name="unknown", vendor=Vendor.OTHER)],
        )
        for line in nvidia_raw.splitlines():
            parts = [part.strip() for part in line.split(",")]
            if len(parts) < 4:
                continue
            name, memory_text, driver, device_id = parts[:4]
            try:
                memory_mb = int(memory_text)
            except ValueError:
                memory_mb = 0
            gpus.append(
                GPUInfo(
                    name=name,
                    vendor=Vendor.NVIDIA,
                    memory_mb=max(memory_mb, 0),
                    driver_version=driver,
                    device_id=device_id,
                )
            )
        gpus.sort(key=lambda gpu: (gpu.vendor is not Vendor.NVIDIA, gpu.name, gpu.device_id))
        inventory.gpus = gpus or [GPUInfo(name="unknown", vendor=Vendor.OTHER)]
        self._inventory = inventory
        return inventory

    def get_inventory(self) -> HardwareInventory:
        if self._inventory is None:
            return self.collect_inventory()
        return self._inventory

    def record_telemetry(self, snap: TelemetrySnapshot) -> TelemetrySnapshot:
        with self._telemetry_lock:
            self._telemetry.append(snap)
        return snap

    def get_telemetry(self) -> list[TelemetrySnapshot]:
        with self._telemetry_lock:
            return list(self._telemetry)

    def request_telemetry_refresh(self) -> bool:
        """Schedule one non-blocking telemetry refresh if none is already running.

        Conversation routing must never wait for a PowerShell/NVIDIA query.
        Until the worker records a fresh sample, routing safely retains the
        active model rather than guessing a device budget.
        """
        if not self._telemetry_refresh_lock.acquire(blocking=False):
            return False

        def refresh() -> None:
            try:
                self.collect_telemetry()
            finally:
                self._telemetry_refresh_lock.release()

        worker = threading.Thread(
            target=refresh,
            name="orion-gpu-telemetry-refresh",
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError:
            self._telemetry_refresh_lock.release()
            return False
        return True

    def collect_telemetry(self) -> list[TelemetrySnapshot]:
        """Collect actual RAM and per-NVIDIA-GPU memory usage on Windows.

        If the operating-system memory query fails, no snapshot is recorded.
        A RAM-only snapshot is retained separately from each GPU snapshot so
        forecasts never combine independent VRAM pools.
        """
        raw_text = self._run_query(_TELEMETRY_SCRIPT, timeout=15.0)
        if not raw_text:
            return []
        try:
            raw = json.loads(raw_text)
        except (TypeError, ValueError):
            return []
        if not isinstance(raw, dict):
            return []

        def number(value: Any) -> float | None:
            try:
                parsed = float(str(value).replace(",", "").strip())
            except (TypeError, ValueError):
                return None
            return parsed if isfinite(parsed) and parsed >= 0 else None

        ram_total = number(raw.get("ram_total_mb"))
        ram_used = number(raw.get("ram_used_mb"))
        if ram_total is None or ram_used is None or ram_total <= 0 or ram_used > ram_total:
            return []

        timestamp = datetime.now().astimezone().isoformat()
        snapshots = [
            TelemetrySnapshot(
                timestamp=timestamp,
                ram_used_mb=ram_used,
                ram_total_mb=ram_total,
            )
        ]
        gpu_rows = raw.get("gpus", [])
        if isinstance(gpu_rows, dict):
            gpu_rows = [gpu_rows]
        if isinstance(gpu_rows, list):
            for item in gpu_rows:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                used = number(item.get("used"))
                total = number(item.get("total"))
                device_id = str(item.get("uuid") or "").strip()
                if not name or used is None or total is None or total <= 0 or used > total:
                    continue
                gpu = GPUInfo(
                    name=name,
                    vendor=_vendor_for_name(name),
                    memory_mb=int(total),
                    device_id=device_id,
                )
                snapshots.append(
                    TelemetrySnapshot(
                        timestamp=timestamp,
                        gpu=gpu,
                        vram_used_mb=used,
                        vram_total_mb=total,
                        ram_used_mb=ram_used,
                        ram_total_mb=ram_total,
                    )
                )
        for snapshot in snapshots:
            self.record_telemetry(snapshot)
        return snapshots

    def forecast_resource_pressure(
        self,
        *,
        horizon_seconds: float = 60.0,
        reserve_mb: float = 512.0,
        minimum_samples: int = 3,
        gpu_device_id: str | None = None,
    ) -> ResourceForecast:
        """Forecast near-term memory pressure from recorded real telemetry.

        Snapshots without parseable timestamps are ignored. The forecast is
        unknown until enough timestamped samples exist; no synthetic samples
        or estimated hardware readings are inserted.
        """
        timestamped: list[tuple[float, TelemetrySnapshot]] = []
        for snapshot in self.get_telemetry():
            if gpu_device_id is None and snapshot.gpu is not None:
                continue
            if gpu_device_id is not None and (
                snapshot.gpu is None or snapshot.gpu.device_id != gpu_device_id
            ):
                continue
            try:
                timestamp = datetime.fromisoformat(snapshot.timestamp).timestamp()
            except (TypeError, ValueError, OverflowError):
                continue
            timestamped.append((timestamp, snapshot))
        timestamped.sort(key=lambda item: item[0])
        if not timestamped:
            return forecast_resource_pressure(
                [],
                horizon_seconds=horizon_seconds,
                reserve_mb=reserve_mb,
                minimum_samples=minimum_samples,
            )
        origin = timestamped[0][0]
        samples = [
            ResourceSample(
                elapsed_seconds=timestamp - origin,
                ram_used_mb=snapshot.ram_used_mb,
                ram_total_mb=snapshot.ram_total_mb,
                vram_used_mb=snapshot.vram_used_mb,
                vram_total_mb=snapshot.vram_total_mb,
            )
            for timestamp, snapshot in timestamped
        ]
        return forecast_resource_pressure(
            samples,
            horizon_seconds=horizon_seconds,
            reserve_mb=reserve_mb,
            minimum_samples=minimum_samples,
        )

    def record_benchmark(self, result: BenchmarkResult) -> BenchmarkResult:
        self._benchmarks.append(result)
        return result

    def get_benchmarks(self) -> list[BenchmarkResult]:
        return list(self._benchmarks)

    def export_environment(self) -> EnvironmentManifest:
        inv = self.get_inventory()
        return EnvironmentManifest(
            os_version=inv.os_version,
            os_arch=inv.os_arch,
            cpu=inv.cpu,
            ram_mb=inv.ram_mb,
            gpus=inv.gpus,
            python_version=inv.python_version,
        )

    def probe_backend(self) -> BackendCapabilityProbe:
        """Run the read-only, conservative local backend capability probe.

        The probe is imported at call time so hardware reporting never imports
        an inference library at module import. It reports module presence and
        device discovery only; it never validates hardware or CUDA support.
        """
        return default_backend_probe()()

    def capability_report(self, probe_fn: ProbeFn | None = None) -> CapabilityReport:
        """Build a versioned, Qt-free capability report from current observations.

        Uses cached inventory when present; otherwise collects it once through
        the existing inventory path. An injected probe replaces the default
        read-only probe; probe failures are reported as an explicit reason.
        """
        inventory = self._inventory if self._inventory is not None else self.get_inventory()
        reporter = HardwareCapabilityReporter(
            inventory,
            probe_fn=self.probe_backend if probe_fn is None else probe_fn,
        )
        return reporter.report()

    def save_benchmark_report(self, path: str) -> None:
        data = [b.as_dict() for b in self._benchmarks]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {"benchmarks": data, "inventory": self.get_inventory().as_dict()}, f, indent=2
            )
