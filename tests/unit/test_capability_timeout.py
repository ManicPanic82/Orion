"""Capability execution must honour its declared timeout."""

from __future__ import annotations

import threading
import time

from orion.capabilities.executor import CapabilityExecutor
from orion.capabilities.models import Capability, IdempotencyClass
from orion.capabilities.registry import CapabilityRegistry
from orion.tasks.models import TaskStep


def _executor(handler) -> tuple[CapabilityExecutor, CapabilityRegistry]:
    registry = CapabilityRegistry()
    registry.register(
        Capability(
            capability_id="bounded",
            idempotency=IdempotencyClass.READ_ONLY,
            handler=handler,
        )
    )
    # Read-only + no resources means no gateway decision is required.
    return CapabilityExecutor(registry, permission_gateway=None), registry


def test_slow_handler_returns_timeout_and_requests_cancellation() -> None:
    cancel = threading.Event()

    def _slow(_args, *, cancel_event=None):
        if cancel_event is not None:
            cancel_event.wait(5)
        else:
            time.sleep(5)
        return "too late"

    executor, _ = _executor(_slow)
    step = TaskStep(capability_id="bounded", input={}, timeout_s=0.05)
    started = time.monotonic()
    result = executor.execute(step, cancel_event=cancel)
    elapsed = time.monotonic() - started

    assert result["success"] is False
    assert result["error_code"] == "timeout"
    assert elapsed < 2.0
    assert cancel.is_set() is True


def test_fast_handler_returns_output() -> None:
    executor, _ = _executor(lambda args, **kwargs: {"seen": args["value"]})
    step = TaskStep(capability_id="bounded", input={"value": 7}, timeout_s=1.0)
    result = executor.execute(step)
    assert result == {"success": True, "output": {"seen": 7}, "error": None}


def test_handler_exception_is_reported() -> None:
    def _fail(_args, **_kwargs):
        raise RuntimeError("boom")

    executor, _ = _executor(_fail)
    result = executor.execute(TaskStep(capability_id="bounded", input={}, timeout_s=1.0))
    assert result["success"] is False
    assert result["error_code"] == "execution_failed"
    assert "boom" in result["error"]


def test_capability_timeout_is_used_when_step_has_none() -> None:
    registry = CapabilityRegistry()
    registry.register(
        Capability(
            capability_id="slow_default",
            idempotency=IdempotencyClass.READ_ONLY,
            timeout_s=0.05,
            handler=lambda _args, **_kwargs: time.sleep(5),
        )
    )
    result = CapabilityExecutor(registry).execute(TaskStep(capability_id="slow_default", input={}))
    assert result["error_code"] == "timeout"
