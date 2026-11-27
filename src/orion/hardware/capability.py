"""Honest, Qt-free hardware capability reporting for Orion.

This module *observes* only. It combines an existing :class:`HardwareInventory`
with a conservative backend signal from
``orion.models.host_real.probe_local_backend`` and produces a versioned report.

Presence is not compatibility: GPU/module observations and probe-reported
device discovery never become claims of CUDA support, benchmark performance,
Maxwell compatibility, training readiness or sustained operation. Those items
are always reported as ``unvalidated`` until real validation is recorded by a
separate, explicitly validated workflow.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from orion.hardware.models import HardwareInventory

REPORT_SCHEMA_VERSION = "1.0"
UNVALIDATED = "unvalidated"
DISCOVERY_NOT_RUN = "not_run"
DISCOVERY_OBSERVED = "observed"
DISCOVERY_FAILED = "failed"

#: Modules whose *presence* is checked with ``find_spec`` only. No module is
#: imported and no version, CUDA capability or runtime readiness is inferred.
DEFAULT_MODULES: tuple[str, ...] = ("torch", "transformers", "bitsandbytes", "unsloth")

_PROBE_FIELDS = ("backend", "device", "available", "reason", "missing_modules", "details")
_SENSITIVE_PARTS = ("token", "password", "secret", "credential", "api_key", "private_key")
_OBSERVED_WORDS = frozenset({"observed", "discovered", "run", "complete"})
_FAILED_WORDS = frozenset({"failed", "error", "unavailable"})

ProbeFn = Callable[[], Any]

_NOTES: tuple[str, ...] = (
    "Presence-only observations; no CUDA support, compatibility or performance is inferred.",
    "GPU VRAM figures are reported values only; no benchmark or OOM measurement was performed.",
    "Validation statuses remain unvalidated until real hardware validation is recorded.",
)


def _module_present(name: str) -> bool:
    """Return whether a top-level module can be found, without importing it."""
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        # find_spec can raise for dotted/invalid names or broken import hooks.
        return False


def _probe_value(probe: Any, name: str, default: Any = None) -> Any:
    """Read a probe field from a mapping or attribute-style result, safely."""
    try:
        if isinstance(probe, Mapping):
            return probe.get(name, default)
        return getattr(probe, name, default)
    except Exception:
        return default


def _safe_details(raw: Any) -> dict[str, Any]:
    """Copy probe details into bounded, export-safe, redacted values."""
    if not isinstance(raw, Mapping):
        return {}
    safe: dict[str, Any] = {}
    for key, value in list(raw.items())[:32]:
        name = str(key)
        if any(part in name.lower() for part in _SENSITIVE_PARTS):
            safe[name] = "[redacted]"
        elif value is None or isinstance(value, (str, int, float, bool)):
            safe[name] = value
        elif isinstance(value, (list, tuple)):
            safe[name] = [str(item) for item in list(value)[:16]]
        elif isinstance(value, Mapping):
            safe[name] = {
                str(k): v if v is None or isinstance(v, (str, int, float, bool)) else str(v)
                for k, v in list(value.items())[:16]
            }
        else:
            safe[name] = f"<{type(value).__name__}>"
    return safe


def _text(value: Any, *, limit: int = 400) -> str:
    if value is None:
        return ""
    return str(value)[:limit]


def _module_tuple(value: Any) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        return ()
    return tuple(str(item) for item in list(value)[:32])


def _discovery_status(value: Any) -> str:
    word = _text(value, limit=64).strip().lower()
    if word in _OBSERVED_WORDS:
        return DISCOVERY_OBSERVED
    if word in _FAILED_WORDS:
        return DISCOVERY_FAILED
    return DISCOVERY_NOT_RUN


@dataclass(frozen=True, slots=True)
class ObservedGpu:
    """A GPU as reported by inventory. Presence only, never a support claim."""

    name: str = ""
    vendor: str = ""
    memory_mb: int = 0
    driver_version: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "vendor": self.vendor,
            "memory_mb": self.memory_mb,
            "driver_version": self.driver_version,
        }


@dataclass(frozen=True, slots=True)
class BackendObservation:
    """What a backend probe actually reported, with no validation inferred."""

    device_discovery: str = DISCOVERY_NOT_RUN
    backend: str = ""
    device: str = ""
    probe_reported_available: bool = False
    reason: str = "no backend device discovery has been run"
    missing_modules: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "device_discovery": self.device_discovery,
            "backend": self.backend,
            "device": self.device,
            "probe_reported_available": self.probe_reported_available,
            "reason": self.reason,
            "missing_modules": list(self.missing_modules),
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class ValidationStatus:
    """The honesty boundary. None of these items has been validated."""

    gtx_980_maxwell: str = UNVALIDATED
    gtx_1660_training_connector: str = UNVALIDATED
    inference_benchmarks: str = UNVALIDATED
    sustained_operation: str = UNVALIDATED

    def as_dict(self) -> dict[str, str]:
        return {
            "gtx_980_maxwell": self.gtx_980_maxwell,
            "gtx_1660_training_connector": self.gtx_1660_training_connector,
            "inference_benchmarks": self.inference_benchmarks,
            "sustained_operation": self.sustained_operation,
        }


@dataclass(frozen=True, slots=True)
class CapabilityReport:
    """Versioned, exportable summary of observations and unvalidated items."""

    schema_version: str = REPORT_SCHEMA_VERSION
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    os_version: str = ""
    os_arch: str = ""
    cpu: str = ""
    ram_mb: int = 0
    python_version: str = ""
    gpus: tuple[ObservedGpu, ...] = ()
    modules: dict[str, bool] = field(default_factory=dict)
    backend: BackendObservation = field(default_factory=BackendObservation)
    validation: ValidationStatus = field(default_factory=ValidationStatus)
    notes: tuple[str, ...] = _NOTES

    def is_gpu_observed(self, name_part: str) -> bool:
        """Whether an inventory-observed GPU name contains ``name_part``."""
        needle = name_part.strip().lower()
        if not needle:
            return False
        return any(needle in gpu.name.lower() for gpu in self.gpus)

    def maxwell_candidate_present(self) -> bool:
        """Whether a GTX 980 / Maxwell-named GPU was observed. No compatibility claim."""
        return any("980" in gpu.name.lower() or "maxwell" in gpu.name.lower() for gpu in self.gpus)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at,
            "observation": {
                "os_version": self.os_version,
                "os_arch": self.os_arch,
                "cpu": self.cpu,
                "ram_mb": self.ram_mb,
                "python_version": self.python_version,
                "gpus": [gpu.as_dict() for gpu in self.gpus],
            },
            "modules": dict(self.modules),
            "backend": self.backend.as_dict(),
            "validation": self.validation.as_dict(),
            "predicates": {
                "gpu_observed": bool(self.gpus),
                "maxwell_candidate_present": self.maxwell_candidate_present(),
            },
            "notes": list(self.notes),
        }


def _failed_backend(reason: str, *, details: dict[str, Any] | None = None) -> BackendObservation:
    return BackendObservation(
        device_discovery=DISCOVERY_FAILED,
        reason=reason,
        probe_reported_available=False,
        details=details or {},
    )


def _backend_from_result(result: Any) -> BackendObservation:
    if not isinstance(result, Mapping) and not any(hasattr(result, name) for name in _PROBE_FIELDS):
        return _failed_backend(
            f"capability probe returned unsupported result ({type(result).__name__})"
        )

    details = _safe_details(_probe_value(result, "details", {}))
    raw_discovery = _probe_value(result, "device_discovery", None)
    if raw_discovery is None:
        raw_discovery = details.get("device_discovery", "")
    status = _discovery_status(raw_discovery)
    reason = _text(_probe_value(result, "reason", ""))
    available = bool(_probe_value(result, "available", False))

    notes: list[str] = []
    if available and status != DISCOVERY_OBSERVED:
        available = False
        notes.append(
            "probe-reported availability ignored because device discovery was not observed"
        )
    if not reason:
        if status == DISCOVERY_OBSERVED:
            reason = (
                "device discovery reported; no compatibility or performance validation performed"
            )
        elif status == DISCOVERY_FAILED:
            reason = "backend probe reported a failed device discovery"
        else:
            reason = "no backend device discovery has been run"

    observation = BackendObservation(
        device_discovery=status,
        backend=_text(_probe_value(result, "backend", ""), limit=120),
        device=_text(_probe_value(result, "device", ""), limit=120),
        probe_reported_available=available,
        reason=(reason + "; " + "; ".join(notes)) if notes else reason,
        missing_modules=_module_tuple(_probe_value(result, "missing_modules", ())),
        details=details,
    )
    return observation


def default_backend_probe() -> ProbeFn:
    """Import and return the read-only local backend probe.

    The import happens at call time so diagnostics never import an inference
    library at module import. The one retry is a compatibility shim for the
    current tree, where importing ``orion.models`` before ``orion.core`` can
    trigger a pre-existing package cycle.
    """
    try:
        from orion.models.host_real import probe_local_backend
    except ImportError:
        import orion.core  # noqa: F401
        from orion.models.host_real import probe_local_backend
    return probe_local_backend


def _observe_backend(probe_fn: ProbeFn | None) -> BackendObservation:
    """Run an injected probe, or the read-only default probe, and report safely."""
    probe = probe_fn
    if probe is None:
        try:
            probe = default_backend_probe()
        except Exception as exc:
            return _failed_backend(
                f"backend probe import failed ({type(exc).__name__})",
                details={"probe_error": type(exc).__name__},
            )
    try:
        result = probe()
    except Exception as exc:
        # Never echo exception text: it may contain local paths or credentials.
        return _failed_backend(
            f"capability probe failed ({type(exc).__name__})",
            details={"probe_error": type(exc).__name__},
        )
    return _backend_from_result(result)


class HardwareCapabilityReporter:
    """Combine a supplied inventory with a conservative backend probe.

    All inputs are injectable; the default probe is read-only and never claims
    an available backend merely because modules are present.
    """

    def __init__(
        self,
        inventory: HardwareInventory,
        *,
        modules: Iterable[str] = DEFAULT_MODULES,
        probe_fn: ProbeFn | None = None,
    ) -> None:
        self._inventory = inventory
        self._modules = tuple(modules)
        self._probe_fn = probe_fn

    def report(self) -> CapabilityReport:
        inventory = self._inventory
        # The inventory uses an "unknown" placeholder when no adapter was seen;
        # that is not an observation and must not become a GPU presence claim.
        gpus = tuple(
            ObservedGpu(
                name=gpu.name,
                vendor=str(gpu.vendor.value if hasattr(gpu.vendor, "value") else gpu.vendor),
                memory_mb=gpu.memory_mb,
                driver_version=gpu.driver_version,
            )
            for gpu in inventory.gpus
            if gpu.name and gpu.name.strip().lower() != "unknown"
        )
        return CapabilityReport(
            os_version=inventory.os_version,
            os_arch=inventory.os_arch,
            cpu=inventory.cpu,
            ram_mb=inventory.ram_mb,
            python_version=inventory.python_version,
            gpus=gpus,
            modules={name: _module_present(name) for name in self._modules},
            backend=_observe_backend(self._probe_fn),
            validation=ValidationStatus(),
        )


__all__ = [
    "BackendObservation",
    "CapabilityReport",
    "DEFAULT_MODULES",
    "DISCOVERY_FAILED",
    "DISCOVERY_NOT_RUN",
    "DISCOVERY_OBSERVED",
    "default_backend_probe",
    "HardwareCapabilityReporter",
    "ObservedGpu",
    "REPORT_SCHEMA_VERSION",
    "UNVALIDATED",
    "ValidationStatus",
]
