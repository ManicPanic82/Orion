"""Concrete in-process delegation transport.

This is a real, practical transport for delegating work to a local handler
inside Orion (or to a locally injected adapter). It is **not** a network
service and is never exposed externally. All permission decisions remain with
:class:`~orion.delegation.provider_real.RealDelegationProvider` and the Core
PermissionGateway; this transport only carries the handoff and reports results.

The transport implements the ``TransportFn = Callable[[dict], dict]`` contract
used by ``RealDelegationProvider``:

* ``submit`` (a handoff dict with no ``op``) validates the handoff, starts the
  handler on a bounded worker and returns a ``provider_task_id`` with status
  ``submitted``;
* ``progress`` returns the current status/result/artifacts;
* ``cancel`` requests cancellation and records the outcome.

It validates requests and artifacts, enforces a timeout without fabricating a
result, injects a cancellation event into cooperating handlers, is idempotent
for repeated submits of the same handoff, and keeps an in-memory audit trail.
A handoff that does not carry Orion's inherited permission decision is refused
(default deny).
"""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from orion.delegation.provider_real import DelegationTransportError

__all__ = ["LocalDelegationTransport", "LocalTaskRecord"]


@dataclass(slots=True)
class _Record:
    provider_task_id: str
    handoff_id: str
    status: str = "submitted"
    result: dict[str, Any] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    created_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True, slots=True)
class LocalTaskRecord:
    """Read-only view of a local transport task."""

    provider_task_id: str
    handoff_id: str
    status: str
    result: dict[str, Any]
    artifacts: tuple[str, ...]
    error: str | None


class LocalDelegationTransport:
    """In-process transport with a concrete, bounded, cancellable lifecycle."""

    def __init__(
        self,
        handler: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        timeout_s: float = 30.0,
        require_inherited_permission: bool = True,
    ) -> None:
        if not callable(handler):
            raise TypeError("handler must be callable")
        if timeout_s <= 0 or timeout_s > 600:
            raise ValueError("timeout_s must be between 0 and 600")
        self._handler = handler
        self._timeout_s = timeout_s
        self._require_inherited = require_inherited_permission
        self._tasks: dict[str, _Record] = {}
        self._by_handoff: dict[str, str] = {}
        self._audit: list[dict[str, Any]] = []
        self._lock = threading.RLock()

    # -- validation --------------------------------------------------------

    @staticmethod
    def _validate_handoff(request: dict[str, Any]) -> None:
        if request.get("contract_version") != "1.0":
            raise DelegationTransportError("unsupported delegation handoff contract")
        payload = request.get("payload")
        if not isinstance(payload, dict) or not str(payload.get("objective", "")).strip():
            raise DelegationTransportError("handoff payload must contain a non-empty objective")
        context = request.get("permission_context")
        if not isinstance(context, dict):
            raise DelegationTransportError("handoff is missing its permission context")

    @staticmethod
    def _validate_result(response: Any) -> dict[str, Any]:
        if not isinstance(response, dict):
            raise DelegationTransportError("local handler returned a non-mapping result")
        status = str(response.get("status", "completed")).strip().lower()
        if status not in {"submitted", "running", "completed", "failed", "timed_out", "cancelled"}:
            raise DelegationTransportError(f"local handler returned an invalid status: {status!r}")
        result = response.get("result", {})
        if result is not None and not isinstance(result, dict):
            raise DelegationTransportError("local handler result must be a mapping")
        artifacts = response.get("artifacts", [])
        if not isinstance(artifacts, list) or not all(isinstance(a, str) for a in artifacts):
            raise DelegationTransportError("local handler artifacts must be a list of strings")
        return response

    # -- transport contract ------------------------------------------------

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise DelegationTransportError("delegation request must be a mapping")
        op = str(request.get("op", "submit")).strip().lower()
        if op == "submit":
            return self._submit(request)
        if op == "progress":
            return self._progress(request)
        if op == "cancel":
            return self._cancel(request)
        raise DelegationTransportError(f"unsupported delegation operation: {op!r}")

    def _submit(self, request: dict[str, Any]) -> dict[str, Any]:
        self._validate_handoff(request)
        if self._require_inherited and request["permission_context"].get("inherited") is not True:
            raise DelegationTransportError("handoff does not inherit Orion permission decision")
        handoff_id = str(request.get("handoff_id") or "")
        with self._lock:
            if handoff_id and handoff_id in self._by_handoff:
                prior = self._tasks[self._by_handoff[handoff_id]]
                self._audit.append({"op": "duplicate_submit", "handoff_id": handoff_id})
                return {"provider_task_id": prior.provider_task_id, "status": prior.status}
            provider_task_id = str(uuid4())
            record = _Record(provider_task_id=provider_task_id, handoff_id=handoff_id)
            self._tasks[provider_task_id] = record
            if handoff_id:
                self._by_handoff[handoff_id] = provider_task_id
            self._audit.append(
                {"op": "submit", "provider_task_id": provider_task_id, "handoff_id": handoff_id}
            )

        worker = threading.Thread(
            target=self._run_handler,
            args=(provider_task_id, request),
            name=f"orion-delegation-{provider_task_id[:8]}",
            daemon=True,
        )
        worker.start()
        # Submit is non-blocking: progress() is the authoritative status source.
        return {"provider_task_id": provider_task_id, "status": "submitted"}

    def _call_handler(self, handoff: dict[str, Any], cancel_event: threading.Event):
        kwargs: dict[str, Any] = {}
        try:
            if "cancel_event" in inspect.signature(self._handler).parameters:
                kwargs["cancel_event"] = cancel_event
        except (TypeError, ValueError):  # pragma: no cover - builtins
            pass
        return self._handler(handoff, **kwargs)

    def _run_handler(self, provider_task_id: str, handoff: dict[str, Any]) -> None:
        record = self._tasks[provider_task_id]
        outcome: dict[str, Any] = {}

        def invoke() -> None:
            try:
                outcome["response"] = self._validate_result(
                    self._call_handler(handoff, record.cancel_event)
                )
            except DelegationTransportError as exc:
                outcome["error"] = str(exc)
            except Exception as exc:  # a worker thread must never lose its outcome
                outcome["error"] = f"local handler failed ({type(exc).__name__})"

        worker = threading.Thread(
            target=invoke, name=f"orion-delegation-handler-{provider_task_id[:8]}", daemon=True
        )
        worker.start()
        worker.join(timeout=self._timeout_s)
        if worker.is_alive():
            # Python cannot kill a thread. Record the honest outcome: the
            # handler may still be running, so cancellation is requested and
            # no result is fabricated.
            with self._lock:
                record.status = "timed_out"
                record.error = "local handler exceeded its time budget; cancellation requested"
                record.cancel_event.set()
                self._audit.append({"op": "timeout", "provider_task_id": provider_task_id})
            return
        with self._lock:
            if record.cancel_event.is_set():
                record.status = "cancelled"
            elif "error" in outcome:
                record.status = "failed"
                record.error = str(outcome["error"])
                self._audit.append({"op": "handler_failed", "provider_task_id": provider_task_id})
            else:
                response = outcome["response"]
                status = str(response.get("status", "completed")).lower()
                if status == "submitted":
                    status = "completed"  # a finished handler cannot still be merely submitted
                record.status = status
                record.result = dict(response.get("result") or {})
                record.artifacts = list(response.get("artifacts") or [])
                record.error = None if response.get("error") is None else str(response["error"])
                self._audit.append(
                    {
                        "op": "handler_finished",
                        "provider_task_id": provider_task_id,
                        "status": status,
                    }
                )

    def _progress(self, request: dict[str, Any]) -> dict[str, Any]:
        task_id = str(request.get("task_id") or "")
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                raise DelegationTransportError(f"delegation task not found: {task_id!r}")
            return {
                "status": record.status,
                "result": dict(record.result),
                "artifacts": list(record.artifacts),
                "error": record.error,
            }

    def _cancel(self, request: dict[str, Any]) -> dict[str, Any]:
        task_id = str(request.get("task_id") or "")
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                raise DelegationTransportError(f"delegation task not found: {task_id!r}")
            record.cancel_event.set()
            if record.status in {"submitted", "running"}:
                record.status = "cancelled"
            self._audit.append({"op": "cancel", "provider_task_id": task_id})
            return {"status": record.status}

    # -- diagnostics -------------------------------------------------------

    def record(self, provider_task_id: str) -> LocalTaskRecord:
        with self._lock:
            task = self._tasks.get(provider_task_id)
            if task is None:
                raise DelegationTransportError(f"delegation task not found: {provider_task_id!r}")
            return LocalTaskRecord(
                provider_task_id=task.provider_task_id,
                handoff_id=task.handoff_id,
                status=task.status,
                result=dict(task.result),
                artifacts=tuple(task.artifacts),
                error=task.error,
            )

    def audit_trail(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for entry in self._audit]
