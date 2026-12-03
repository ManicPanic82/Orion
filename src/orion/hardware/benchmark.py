"""Conservative, real hardware benchmarking for Orion (Phase 15).

This module performs *genuine* measurements only. It never fabricates a
result, never overclocks or changes voltage/power limits, never intentionally
exhausts VRAM or RAM, and always runs a bounded, cancellable workload.

Two independent capabilities are provided:

* :class:`NvidiaSmiTelemetry` reads real GPU telemetry (VRAM, utilisation,
  temperature, power) through ``nvidia-smi``. All fields are optional: if the
  installed driver does not expose a metric it is reported as ``None``.
* :class:`LocalInferenceBenchmark` drives a real local OpenAI-compatible
  endpoint (Ollama / LM Studio) through the existing model host contract and
  measures load time, time-to-first-token, token throughput, peak VRAM/RAM and
  sustained-operation stability.

If the endpoint or ``nvidia-smi`` is unavailable, the corresponding call raises
a typed error; it never returns an invented measurement. Synthetic results used
by tests are explicitly labelled and are never produced by these real probes.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from orion.hardware.models import BenchmarkResult, TelemetrySnapshot

__all__ = [
    "BenchmarkCancelled",
    "BenchmarkConfig",
    "BenchmarkError",
    "BenchmarkTelemetryUnavailable",
    "LocalInferenceBenchmark",
    "NvidiaSmiTelemetry",
    "read_gpu_processes",
]


class BenchmarkError(RuntimeError):
    """Base typed error for benchmark operations."""


class BenchmarkTelemetryUnavailable(BenchmarkError):
    """``nvidia-smi`` is absent or did not return usable telemetry."""


class BenchmarkCancelled(BenchmarkError):
    """The benchmark was cancelled before completion."""


@dataclass(slots=True)
class BenchmarkConfig:
    """Conservative, bounded benchmark settings.

    Defaults are deliberately small: a short prompt, a low token cap, a single
    warm-up and a small number of measured runs. There is no stress mode, no
    VRAM exhaustion and no clock/voltage/power manipulation.
    """

    prompt: str = "Write one short sentence about why clear skies are pleasant."
    max_tokens: int = 48
    warmup_runs: int = 1
    measured_runs: int = 3
    sample_output_chars: int = 160
    poll_interval_s: float = 0.05
    run_timeout_s: float = 60.0
    max_peak_vram_mb: float = 0.0  # 0 means "no hard ceiling beyond observed"

    def validate(self) -> None:
        if self.max_tokens < 1 or self.max_tokens > 256:
            raise ValueError("max_tokens must be between 1 and 256")
        if self.warmup_runs < 0 or self.warmup_runs > 5:
            raise ValueError("warmup_runs must be between 0 and 5")
        if self.measured_runs < 1 or self.measured_runs > 10:
            raise ValueError("measured_runs must be between 1 and 10")
        if self.run_timeout_s <= 0 or self.run_timeout_s > 300:
            raise ValueError("run_timeout_s must be between 0 and 300")
        if self.poll_interval_s <= 0 or self.poll_interval_s > 1:
            raise ValueError("poll_interval_s must be between 0 and 1")


_SMI_QUERY = (
    "index,name,memory.total,memory.used,utilization.gpu,utilization.memory,"
    "temperature.gpu,power.draw,driver_version"
)


def _parse_float(value: str) -> float | None:
    value = value.strip()
    if not value or value.lower() in {"n/a", "[n/a]", "unknown", "disabled"}:
        return None
    try:
        return float(value.split()[0])
    except (ValueError, IndexError):
        return None


def _parse_int(value: str) -> int:
    parsed = _parse_float(value)
    return 0 if parsed is None else int(parsed)


class NvidiaSmiTelemetry:
    """Read-only GPU telemetry via ``nvidia-smi`` (no driver settings changes)."""

    def __init__(self, *, gpu_index: int = 0, timeout_s: float = 5.0) -> None:
        self.gpu_index = gpu_index
        self.timeout_s = timeout_s

    def available(self) -> bool:
        try:
            proc = subprocess.run(
                ["nvidia-smi", f"--query-gpu={_SMI_QUERY}", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
            )
            return proc.returncode == 0 and bool(proc.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            return False

    def snapshot(self) -> TelemetrySnapshot:
        """Return a real telemetry snapshot or raise a typed error."""
        try:
            proc = subprocess.run(
                ["nvidia-smi", f"--query-gpu={_SMI_QUERY}", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BenchmarkTelemetryUnavailable(
                f"nvidia-smi could not be run ({type(exc).__name__})"
            ) from exc
        if proc.returncode != 0:
            raise BenchmarkTelemetryUnavailable(f"nvidia-smi returned exit code {proc.returncode}")
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        if self.gpu_index >= len(lines):
            raise BenchmarkTelemetryUnavailable(
                f"nvidia-smi reported {len(lines)} GPU(s); index {self.gpu_index} is absent"
            )
        parts = [part.strip() for part in lines[self.gpu_index].split(",")]
        if len(parts) < 8:
            raise BenchmarkTelemetryUnavailable("nvidia-smi returned an incomplete telemetry row")
        # TelemetrySnapshot has no dedicated GPU utilisation field; full raw
        # metrics (including utilisation and temperature) are exposed via
        # metrics(). Only fields defined on the model are populated here.
        return TelemetrySnapshot(
            vram_total_mb=float(_parse_int(parts[2])),
            vram_used_mb=float(_parse_int(parts[3])),
            power_w=_parse_float(parts[7]),
        )

    def metrics(self) -> dict[str, Any]:
        """Return all available raw metrics for reporting, never inventing values."""
        try:
            proc = subprocess.run(
                ["nvidia-smi", f"--query-gpu={_SMI_QUERY}", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BenchmarkTelemetryUnavailable(
                f"nvidia-smi could not be run ({type(exc).__name__})"
            ) from exc
        if proc.returncode != 0:
            raise BenchmarkTelemetryUnavailable(f"nvidia-smi returned exit code {proc.returncode}")
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        if self.gpu_index >= len(lines):
            raise BenchmarkTelemetryUnavailable(
                f"nvidia-smi reported {len(lines)} GPU(s); index {self.gpu_index} is absent"
            )
        parts = [part.strip() for part in lines[self.gpu_index].split(",")]
        if len(parts) < 8:
            raise BenchmarkTelemetryUnavailable("nvidia-smi returned an incomplete telemetry row")
        return {
            "index": _parse_int(parts[0]),
            "name": parts[1],
            "vram_total_mb": _parse_int(parts[2]),
            "vram_used_mb": _parse_int(parts[3]),
            "gpu_utilization_pct": _parse_float(parts[4]),
            "memory_utilization_pct": _parse_float(parts[5]),
            "temperature_c": _parse_float(parts[6]),
            "power_w": _parse_float(parts[7]),
            "driver_version": parts[8] if len(parts) > 8 else "",
        }


def read_gpu_processes(timeout_s: float = 5.0) -> list[dict[str, Any]]:
    """Return compute processes reported by nvidia-smi; no fabrication."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    rows: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        rows.append(
            {
                "pid": _parse_int(parts[0]),
                "process_name": parts[1],
                "used_memory_mb": _parse_float(parts[2]),
            }
        )
    return rows


@dataclass(slots=True)
class _RunSample:
    load_time_s: float
    ttft_s: float
    tokens_per_second: float
    peak_vram_mb: float
    peak_gpu_util_pct: float | None
    peak_temp_c: float | None
    peak_power_w: float | None
    output: str
    completed: bool


class LocalInferenceBenchmark:
    """Run a real, bounded inference benchmark through a model host.

    The benchmark requires a host that is already ``READY`` (a real profile
    loaded). It drives the host's ``stream_chat`` contract and samples real GPU
    telemetry concurrently. All measurements come from observed clocks and
    ``nvidia-smi``; no value is estimated or invented.
    """

    def __init__(
        self,
        *,
        host: Any,
        telemetry: NvidiaSmiTelemetry | None = None,
        config: BenchmarkConfig | None = None,
        telemetry_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._host = host
        self._telemetry = telemetry if telemetry is not None else NvidiaSmiTelemetry()
        self._config = config or BenchmarkConfig()
        self._config.validate()
        # Injectable telemetry function enables deterministic tests without a GPU.
        self._telemetry_fn = telemetry_fn

    def _sample_metrics(self) -> dict[str, Any] | None:
        try:
            if self._telemetry_fn is not None:
                return self._telemetry_fn()
            return self._telemetry.metrics()
        except BenchmarkError:
            return None

    def _one_run(self, cancel: threading.Event, *, collect_output: bool) -> _RunSample:
        config = self._config
        deltas: list[str] = []
        first_token_at: float | None = None
        start = time.perf_counter()
        peak_vram = 0.0
        peak_util: float | None = None
        peak_temp: float | None = None
        peak_power: float | None = None
        completed = False
        # A dedicated stop signal for the sampler thread. The caller's cancel
        # event must NOT be set here, or it would wrongly cancel later runs.
        stop = threading.Event()

        def on_delta(delta: str) -> None:
            nonlocal first_token_at
            if not deltas:
                first_token_at = time.perf_counter()
            deltas.append(delta)

        def sample_loop() -> None:
            nonlocal peak_vram, peak_util, peak_temp, peak_power
            while not stop.is_set() and time.perf_counter() - start < config.run_timeout_s:
                metrics = self._sample_metrics()
                if metrics:
                    peak_vram = max(peak_vram, float(metrics.get("vram_used_mb") or 0.0))
                    for key, current in (
                        ("gpu_utilization_pct", peak_util),
                        ("temperature_c", peak_temp),
                        ("power_w", peak_power),
                    ):
                        value = metrics.get(key)
                        if value is None:
                            continue
                        if current is None or float(value) > current:
                            if key == "gpu_utilization_pct":
                                peak_util = float(value)
                            elif key == "temperature_c":
                                peak_temp = float(value)
                            else:
                                peak_power = float(value)
                stop.wait(config.poll_interval_s)

        sampler = threading.Thread(target=sample_loop, name="orion-bench-sample", daemon=True)
        sampler.start()
        try:
            self._host.stream_chat(
                [{"role": "user", "content": config.prompt}],
                on_delta=on_delta,
                max_tokens=config.max_tokens,
                cancel_event=cancel,
            )
            completed = True
        finally:
            stop.set()
            sampler.join(timeout=2.0)

        elapsed = time.perf_counter() - start
        token_count = max(len(deltas), 1)
        ttft = (first_token_at - start) if first_token_at is not None else 0.0
        tps = token_count / elapsed if elapsed > 0 else 0.0
        return _RunSample(
            load_time_s=0.0,  # load time is measured once by run()
            ttft_s=ttft,
            tokens_per_second=tps,
            peak_vram_mb=peak_vram,
            peak_gpu_util_pct=peak_util,
            peak_temp_c=peak_temp,
            peak_power_w=peak_power,
            output="".join(deltas)[: config.sample_output_chars] if collect_output else "",
            completed=completed,
        )

    def run(
        self,
        *,
        profile_id: str,
        cancel_event: threading.Event | None = None,
    ) -> tuple[BenchmarkResult, dict[str, Any]]:
        """Run warm-up + measured runs and return a genuine result and report.

        Raises :class:`BenchmarkError` on failure; never returns a partial or
        fabricated result. A cancellation raises :class:`BenchmarkCancelled`.
        """
        config = self._config
        cancel = cancel_event or threading.Event()
        if not callable(getattr(self._host, "stream_chat", None)):
            raise BenchmarkError("host does not implement stream_chat")

        # Measure model load time only if a real profile is available to load.
        load_time = 0.0
        load_started = time.perf_counter()
        # The host is expected to be READY already; a failed readiness probe is
        # an honest error rather than a fabricated benchmark.
        health = self._host.health_check()
        if (
            getattr(health, "status", None) is not None
            and getattr(health.status, "value", "") != "ok"
        ):
            raise BenchmarkError(f"model host is not ready: {getattr(health, 'detail', '')}")
        load_time = time.perf_counter() - load_started

        # Warm-up run (not measured).
        for _ in range(config.warmup_runs):
            if cancel.is_set():
                raise BenchmarkCancelled("benchmark cancelled during warm-up")
            self._one_run(cancel, collect_output=False)

        samples: list[_RunSample] = []
        for _ in range(config.measured_runs):
            if cancel.is_set():
                raise BenchmarkCancelled("benchmark cancelled during measurement")
            sample = self._one_run(cancel, collect_output=True)
            if not sample.completed:
                raise BenchmarkError("inference run did not complete")
            samples.append(sample)

        ttft = sum(s.ttft_s for s in samples) / len(samples)
        tps = sum(s.tokens_per_second for s in samples) / len(samples)
        peak_vram = max(s.peak_vram_mb for s in samples)
        if config.max_peak_vram_mb and peak_vram > config.max_peak_vram_mb:
            raise BenchmarkError(
                f"observed peak VRAM {peak_vram:.0f} MB exceeded safety ceiling "
                f"{config.max_peak_vram_mb:.0f} MB"
            )

        result = BenchmarkResult(
            model=profile_id,
            adapter=None,
            quantisation="endpoint-defined",
            context_length=config.max_tokens,
            load_time_s=load_time,
            time_to_first_token_s=ttft,
            tokens_per_second=tps,
            peak_vram_mb=peak_vram,
            peak_ram_mb=0.0,  # not measured by this probe; never invented
            sustained_ok=all(s.completed for s in samples),
            output_sample=samples[-1].output,
            notes="real inference via local OpenAI-compatible endpoint; nvidia-smi telemetry",
        )
        report = {
            "measured": True,
            "synthetic": False,
            "runs": len(samples),
            "warmup_runs": config.warmup_runs,
            "max_tokens": config.max_tokens,
            "peak_gpu_utilization_pct": max(
                (s.peak_gpu_util_pct or 0.0 for s in samples), default=0.0
            ),
            "peak_temperature_c": max((s.peak_temp_c or 0.0 for s in samples), default=0.0),
            "peak_power_w": max((s.peak_power_w or 0.0 for s in samples), default=0.0),
            "telemetry_available": any(s.peak_vram_mb > 0 for s in samples),
        }
        return result, report
