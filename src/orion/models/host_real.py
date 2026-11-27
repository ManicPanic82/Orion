"""Real model-host adapter boundary.

This module is a skeleton for a genuinely validated local inference backend.
It deliberately imports no inference library at module import time: dependency
and hardware presence are detected by an explicit capability probe, and a real
backend is never assumed to be available or READY. The GTX 980 / Maxwell
resident-inference target stays explicitly *unvalidated* until real hardware
tests have been run and recorded.
"""

from __future__ import annotations

import importlib.util
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only; avoids the models/core cycle
    from orion.core.health import HealthCheck

from orion.models.errors import (
    AdapterRequiredError,
    ModelLoadError,
    ModelProfileError,
    PartialLoadError,
    UnsupportedBackendError,
)
from orion.models.host import BaseHostAdapter, RuntimeDescription
from orion.models.profile import AdapterRequirement, ModelProfile
from orion.models.state import ModelLoadState

__all__ = [
    "BackendCapabilityError",
    "BackendCapabilityProbe",
    "BackendUnavailableError",
    "GenerateFn",
    "HealthFn",
    "LoadFn",
    "ProbeFn",
    "RealBackendError",
    "RealLocalModelHost",
    "RealModelHost",
    "RealRuntimeDescription",
    "UnloadFn",
    "probe_local_backend",
]


class RealBackendError(ModelProfileError):
    """Typed base error for real model-host operations."""

    error_code = "real_backend_error"

    def __init__(
        self,
        message: str,
        *,
        reason: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason or message
        self.details = dict(details or {})


class BackendUnavailableError(RealBackendError):
    """The real backend has not been proven available."""

    error_code = "backend_unavailable"

    def __init__(
        self,
        message: str,
        *,
        reason: str = "",
        missing_modules: tuple[str, ...] = (),
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, reason=reason, details=details)
        self.missing_modules = tuple(missing_modules)


class BackendCapabilityError(RealBackendError):
    """A validated runtime cannot satisfy the requested capability."""

    error_code = "backend_capability_error"


@dataclass(frozen=True, slots=True)
class BackendCapabilityProbe:
    """Result of an explicit device/backend/adapter capability probe."""

    backend: str = ""
    device: str = "unvalidated"
    available: bool = False
    supports_adapters: bool = False
    supports_quantisation: tuple[str, ...] = ()
    reason: str = "no real backend has been validated"
    missing_modules: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)


LoadFn = Callable[[ModelProfile], Any]
GenerateFn = Callable[[Any, str, int | None, threading.Event | None], str]
UnloadFn = Callable[[Any], None]
HealthFn = Callable[[Any], bool]
ProbeFn = Callable[[], BackendCapabilityProbe]


def _module_present(name: str) -> bool:
    """Check module presence without importing it."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def probe_local_backend(
    *,
    backend: str = "local",
    modules: tuple[str, ...] = ("torch",),
    device: str = "unvalidated",
) -> BackendCapabilityProbe:
    """Default conservative probe.

    Module presence is detected, but presence alone is not validation. This
    probe therefore never reports an available backend; only an injected probe
    backed by measured hardware/runtime evidence may do so.
    """
    missing = tuple(name for name in modules if not _module_present(name))
    details: dict[str, Any] = {
        "gtx_980_maxwell_validation": "unvalidated",
        "device_discovery": "not_run",
        "module_presence": {name: name not in missing for name in modules},
    }
    if missing:
        reason = "required inference modules are not installed: " + ", ".join(missing)
    else:
        reason = "backend modules detected but no hardware/runtime validation has been recorded"
    return BackendCapabilityProbe(
        backend=backend,
        device=device,
        available=False,
        supports_adapters=False,
        supports_quantisation=(),
        reason=reason,
        missing_modules=missing,
        details=details,
    )


class RealRuntimeDescription(RuntimeDescription):
    """Runtime description that never accepts the mock backend."""

    __slots__ = ()

    def supports_backend(self, backend: str) -> bool:
        return bool(self.available) and backend == self.backend and backend != "mock"


class RealLocalModelHost(BaseHostAdapter):
    """Real local backend adapter skeleton.

    All real work is delegated to injected backend callables. Until a probe
    proves availability, every operation fails with a typed error and no fake
    READY state or simulated generation is produced.
    """

    def __init__(
        self,
        *,
        probe: ProbeFn | None = None,
        load_fn: LoadFn | None = None,
        generate_fn: GenerateFn | None = None,
        unload_fn: UnloadFn | None = None,
        health_fn: HealthFn | None = None,
        backend: str = "local",
        required_modules: tuple[str, ...] = ("torch",),
    ) -> None:
        super().__init__()
        self._load_fn = load_fn
        self._generate_fn = generate_fn
        self._unload_fn = unload_fn
        self._health_fn = health_fn
        self._handle: Any = None
        self._last_error: str | None = None
        check = probe or (lambda: probe_local_backend(backend=backend, modules=required_modules))
        try:
            self._capability = check()
        except Exception as exc:
            # A broken probe fails closed; do not leak exception payloads.
            self._capability = BackendCapabilityProbe(
                backend=backend,
                available=False,
                reason=f"capability probe failed ({type(exc).__name__})",
                details={"probe_error": type(exc).__name__},
            )

    # -- availability -----------------------------------------------------

    @property
    def is_available(self) -> bool:
        return bool(self._capability.available)

    @property
    def capability(self) -> BackendCapabilityProbe:
        return self._capability

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def describe_runtime(self) -> RuntimeDescription:
        probe = self._capability
        details = dict(probe.details)
        details.update(
            {
                "reason": probe.reason,
                "missing_modules": list(probe.missing_modules),
                "gtx_980_maxwell_validation": "unvalidated",
            }
        )
        return RealRuntimeDescription(
            backend=probe.backend or "local",
            available=probe.available,
            supports_adapters=probe.supports_adapters,
            supports_quantisation=list(probe.supports_quantisation),
            device=probe.device,
            mock=False,
            details=details,
        )

    def _ensure_available(self, operation: str) -> None:
        if not self.is_available:
            raise BackendUnavailableError(
                f"real model host cannot {operation}: backend unavailable",
                reason=self._capability.reason,
                missing_modules=self._capability.missing_modules,
                details={"operation": operation, **self._capability.details},
            )

    # -- lifecycle --------------------------------------------------------

    def load(self, profile: ModelProfile) -> None:
        self._ensure_available("load")
        backend = profile.base_model.backend
        if backend in ("", "mock"):
            raise UnsupportedBackendError(f"real host cannot load backend {backend!r}")
        if not self.supports_backend(backend):
            raise UnsupportedBackendError(
                f"backend {backend!r} is not supported by the probed runtime "
                f"{self._capability.backend!r}"
            )
        if (
            profile.adapter.requirement is AdapterRequirement.REQUIRED
            and not profile.adapter.path
            and not profile.adapter.identity
        ):
            raise AdapterRequiredError("required adapter is missing")
        if (
            profile.adapter.requirement is AdapterRequirement.REQUIRED
            and not self._capability.supports_adapters
        ):
            raise BackendCapabilityError(
                "probed runtime does not support required adapters",
                reason=self._capability.reason,
            )
        if (
            profile.quantisation != "none"
            and profile.quantisation not in self._capability.supports_quantisation
        ):
            raise BackendCapabilityError(
                f"quantisation {profile.quantisation!r} is not validated for this runtime",
                reason=self._capability.reason,
            )
        if self._load_fn is None:
            raise BackendCapabilityError("no real backend load callable is configured")

        self._state = ModelLoadState.LOADING
        self._last_error = None
        try:
            handle = self._load_fn(profile)
        except Exception as exc:
            self._state = ModelLoadState.FAILED
            self._last_error = f"load failed ({type(exc).__name__})"
            raise PartialLoadError(
                f"real backend load failed ({type(exc).__name__}); no READY state was published"
            ) from exc
        self._handle = handle
        self._profile = profile
        self._state = ModelLoadState.READY

    def unload(self) -> None:
        if self._state is ModelLoadState.UNLOADED and self._handle is None:
            return
        self._state = ModelLoadState.UNLOADING
        handle, self._handle = self._handle, None
        try:
            if handle is not None and self._unload_fn is not None:
                self._unload_fn(handle)
        except Exception as exc:
            self._profile = None
            self._state = ModelLoadState.FAILED
            self._last_error = f"unload failed ({type(exc).__name__})"
            raise ModelLoadError(f"real backend unload failed ({type(exc).__name__})") from exc
        self._profile = None
        self._state = ModelLoadState.UNLOADED

    # -- inference --------------------------------------------------------

    def generate(
        self,
        prompt: str,
        *,
        max_tokens: int | None = None,
        max_new_tokens: int | None = None,
        cancel_event: threading.Event | None = None,
        **_kwargs: Any,
    ) -> str:
        self._ensure_available("generate")
        if self._state is not ModelLoadState.READY or self._profile is None:
            raise ModelLoadError("no validated profile is loaded")
        if self._handle is None:
            raise BackendCapabilityError("no real backend handle is loaded")
        if self._generate_fn is None:
            raise BackendCapabilityError("no real backend generation callable is configured")

        event = cancel_event or self._cancel_event
        self._cancel_event = threading.Event()
        if event.is_set():
            raise ModelLoadError("generation cancelled before start")
        limit = max_tokens if max_tokens is not None else max_new_tokens
        if limit is None:
            limit = self._profile.generation_limit
        try:
            output = self._generate_fn(self._handle, prompt, limit, event)
        except Exception as exc:
            self._last_error = f"generation failed ({type(exc).__name__})"
            raise ModelLoadError(f"real backend generation failed ({type(exc).__name__})") from exc
        if not isinstance(output, str):
            raise BackendCapabilityError("real backend returned a non-text generation")
        if event.is_set():
            raise ModelLoadError("generation cancelled")
        return output

    # -- health / reporting ----------------------------------------------

    def health_check(self) -> HealthCheck:
        # Imported at call time: ``orion.core.__init__`` eagerly imports the
        # Core services, which import ``orion.models``. A module-level import
        # here would make ``import orion.models`` depend on import order.
        from orion.core.health import HealthCheck, HealthStatus

        if not self.is_available:
            return HealthCheck(
                name="model", status=HealthStatus.FAILED, detail=self._capability.reason
            )
        if self._state is not ModelLoadState.READY or self._profile is None:
            return HealthCheck(
                name="model", status=HealthStatus.FAILED, detail="no validated profile is loaded"
            )
        if self._health_fn is None:
            return HealthCheck(
                name="model",
                status=HealthStatus.DEGRADED,
                detail="no real backend health probe is configured",
            )
        try:
            healthy = bool(self._health_fn(self._handle))
        except Exception as exc:
            return HealthCheck(
                name="model",
                status=HealthStatus.FAILED,
                detail=f"health probe failed ({type(exc).__name__})",
            )
        if not healthy:
            return HealthCheck(
                name="model",
                status=HealthStatus.FAILED,
                detail="backend health probe returned false",
            )
        return HealthCheck(
            name="model", status=HealthStatus.OK, detail="validated backend health probe passed"
        )

    def runtime_info(self) -> dict[str, Any]:
        info = super().runtime_info()
        info.update(
            {
                "is_available": self.is_available,
                "is_mock": False,
                "capability_probe": {
                    "backend": self._capability.backend,
                    "device": self._capability.device,
                    "available": self._capability.available,
                    "supports_adapters": self._capability.supports_adapters,
                    "reason": self._capability.reason,
                },
                "gtx_980_maxwell_validation": "unvalidated",
                "loaded_profile": None
                if self._profile is None
                else self._profile.profile_id_or_name,
                "last_error": self._last_error,
            }
        )
        return info


# Friendly alias for callers using the shorter name.
RealModelHost = RealLocalModelHost
