"""Fail-closed standby model host.

This is a real provider state, not a mock: no inference is attempted and every
generation request is refused with a typed error. It exists so Core can start
without a configured model while remaining honest about the absence of a
runtime.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from orion.models.errors import ModelLoadError
from orion.models.host import BaseHostAdapter, RuntimeDescription
from orion.models.profile import ModelProfile

if TYPE_CHECKING:
    from orion.core.health import HealthCheck

__all__ = ["StandbyModelHost"]


class StandbyModelHost(BaseHostAdapter):
    """Non-mock host that refuses inference until a real profile is configured."""

    def __init__(self) -> None:
        super().__init__()
        self._description = RuntimeDescription(
            backend="standby",
            available=False,
            supports_adapters=False,
            supports_quantisation=["none"],
            device="none",
            mock=False,
            details={"connection": "standby", "reason": "no model runtime configured"},
        )

    def describe_runtime(self) -> RuntimeDescription:
        return self._description

    def supports_backend(self, backend: str) -> bool:
        return False

    def load(self, profile: ModelProfile) -> None:
        raise ModelLoadError(
            "no model runtime is configured; supply an Ollama/LM Studio host "
            "or inject a real adapter"
        )

    def generate(
        self,
        prompt: str,
        *,
        max_tokens: int | None = None,
        max_new_tokens: int | None = None,
        cancel_event: threading.Event | None = None,
        **_kwargs: object,
    ) -> str:
        raise ModelLoadError("standby host cannot generate; no model runtime configured")

    def cancel_generation(self) -> None:
        super().cancel_generation()

    def health_check(self) -> HealthCheck:
        # Imported lazily: orion.core.health triggers the heavy core package,
        # which imports this module, so a module-level import would deadlock
        # the first `import orion.conversations` / `import orion.models` path.
        from orion.core.health import HealthCheck, HealthStatus

        return HealthCheck(
            name="model",
            status=HealthStatus.OK,
            detail="standby — no model configured; deterministic planning active",
        )
