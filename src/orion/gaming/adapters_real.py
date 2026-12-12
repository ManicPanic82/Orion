"""Real selected-window capture and action boundary.

The OS adapter is injected; no screen-capture or input library is imported at
module import time. Capture is limited to one explicitly selected window, the
foreground window is rechecked before every observation and action, and an
interrupt stops capture and input before it returns.
"""

from __future__ import annotations

import base64
import importlib.util
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from orion.gaming.models import ActionType, CaptureState, GamingAction, VisualObservation

__all__ = [
    "AvailabilityProbe",
    "CapturedFrame",
    "GamingActionError",
    "GamingCaptureError",
    "GamingRealError",
    "GamingSessionError",
    "GamingUnavailableError",
    "RealWindowSession",
    "WindowOSAdapter",
    "WindowScopeError",
]


class GamingRealError(RuntimeError):
    """Typed base error for real gaming adapters."""

    error_code = "gaming_real_error"

    def __init__(self, message: str, *, reason: str = "", details: dict[str, Any] | None = None):
        super().__init__(message)
        self.reason = reason or message
        self.details = dict(details or {})


class GamingUnavailableError(GamingRealError):
    """No usable OS adapter or capture runtime is configured."""

    error_code = "gaming_unavailable"


class GamingSessionError(GamingRealError):
    """The capture session is not active or has been interrupted."""

    error_code = "gaming_session_error"


class WindowScopeError(GamingRealError):
    """The foreground window is not the explicitly selected window."""

    error_code = "window_scope_violation"


class GamingCaptureError(GamingRealError):
    """Capture failed or returned an unusable frame."""

    error_code = "gaming_capture_failed"


class GamingActionError(GamingRealError):
    """An action was rejected or could not be delivered."""

    error_code = "gaming_action_failed"


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    """Raw pixel data and dimensions returned by the OS adapter."""

    data: bytes = b""
    width: int = 0
    height: int = 0


class WindowOSAdapter(Protocol):
    """Minimal injected OS contract for one selected window."""

    def foreground_window(self) -> str: ...

    def capture_window(self, window: str) -> CapturedFrame: ...

    def send_input(self, window: str, action: GamingAction) -> None: ...


AvailabilityProbe = Callable[[], bool]


def _missing_os_modules(modules: tuple[str, ...]) -> tuple[str, ...]:
    absent: list[str] = []
    for name in modules:
        try:
            present = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError, AttributeError):
            present = False
        if not present:
            absent.append(name)
    return tuple(absent)


class RealWindowSession:
    """One selected-window capture/input session with immediate interrupt."""

    def __init__(
        self,
        *,
        os_adapter: WindowOSAdapter | None = None,
        selected_window: str = "",
        availability_probe: AvailabilityProbe | None = None,
        required_modules: tuple[str, ...] = ("mss", "win32gui"),
        max_actions_per_second: float = 10.0,
        max_duration_ms: int = 5000,
    ) -> None:
        self._adapter = os_adapter
        self.selected_window = selected_window
        self._probe = availability_probe
        self._missing_modules = _missing_os_modules(required_modules)
        self.max_actions_per_second = max_actions_per_second
        self.max_duration_ms = max_duration_ms
        self.capture_state = CaptureState.OFF
        self._interrupt = threading.Event()
        self._lock = threading.RLock()
        self._last_action_time = 0.0
        self._delivered: list[GamingAction] = []
        self.is_mock = False
        self.last_error: str | None = None
        self._reason = ""
        self._available = self._evaluate_availability()

    # -- availability -----------------------------------------------------

    def _evaluate_availability(self) -> bool:
        if self._adapter is None:
            self._reason = "no OS capture/input adapter is configured"
            return False
        if self._probe is not None:
            try:
                ok = bool(self._probe())
            except Exception as exc:
                self._reason = f"OS availability probe failed ({type(exc).__name__})"
                return False
            if not ok:
                self._reason = "OS availability probe reported unavailable"
                return False
        # An injected adapter owns the OS boundary: the session must not
        # second-guess it with module checks that only apply to the concrete
        # adapter's own lazy imports. Ask it when it can report availability.
        report = getattr(self._adapter, "available", None)
        if callable(report):
            try:
                if not report():
                    self._reason = "OS adapter reported its runtime is unavailable"
                    return False
            except Exception as exc:
                self._reason = f"OS adapter availability check failed ({type(exc).__name__})"
                return False
        return True

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    @property
    def missing_modules(self) -> tuple[str, ...]:
        return self._missing_modules

    @property
    def is_interrupted(self) -> bool:
        return self._interrupt.is_set()

    def _require_available(self, operation: str) -> None:
        if not self.is_available:
            raise GamingUnavailableError(
                f"real window session cannot {operation}: adapter unavailable",
                reason=self.unavailable_reason,
                details={"missing_modules": list(self._missing_modules)},
            )

    # -- session lifecycle ------------------------------------------------

    def start(self, window: str | None = None) -> CaptureState:
        self._require_available("start capture")
        selected = window or self.selected_window
        if not selected:
            raise GamingSessionError("a selected window is required before capture")
        with self._lock:
            self.selected_window = selected
            self._interrupt.clear()
            self._last_action_time = 0.0
            self.capture_state = CaptureState.ACTIVE
        return self.capture_state

    def stop(self) -> CaptureState:
        with self._lock:
            self.capture_state = CaptureState.STOPPED
            self._interrupt.set()
            self._cancel_input()
        return self.capture_state

    def interrupt(self) -> CaptureState:
        """Stop capture and input synchronously, without waiting for a step."""
        return self.stop()

    def _cancel_input(self) -> None:
        if self._adapter is None:
            return
        cancel = getattr(self._adapter, "cancel_input", None)
        if cancel is None:
            return
        try:
            cancel()
        except Exception as exc:
            self.last_error = f"input cancellation failed ({type(exc).__name__})"

    # -- scope enforcement ------------------------------------------------

    def _check_scope(self, operation: str) -> str:
        if self.capture_state is not CaptureState.ACTIVE or self._interrupt.is_set():
            raise GamingSessionError(f"cannot {operation}: capture session is not active")
        if self._adapter is None:
            raise GamingUnavailableError(f"cannot {operation}: adapter unavailable")
        try:
            foreground = self._adapter.foreground_window()
        except Exception as exc:
            raise GamingCaptureError(
                f"cannot {operation}: foreground window check failed ({type(exc).__name__})"
            ) from exc
        if foreground != self.selected_window:
            raise WindowScopeError(
                f"cannot {operation}: foreground window {foreground!r} is not the selected "
                f"window {self.selected_window!r}",
                details={"foreground": foreground, "selected": self.selected_window},
            )
        return foreground

    def is_action_allowed(self) -> bool:
        """Non-throwing scope/rate/state check for diagnostics."""
        if not self.is_available:
            return False
        with self._lock:
            try:
                self._check_scope("send input")
            except GamingRealError:
                return False
            interval = 1.0 / self.max_actions_per_second if self.max_actions_per_second > 0 else 0.0
            return not time.monotonic() - self._last_action_time < interval

    # -- observation and action ------------------------------------------

    def capture(self, *, task_id: str = "") -> VisualObservation:
        self._require_available("capture")
        with self._lock:
            self._check_scope("capture")
            try:
                frame = self._adapter.capture_window(self.selected_window)  # type: ignore[union-attr]
            except GamingRealError:
                raise
            except Exception as exc:
                raise GamingCaptureError(f"window capture failed ({type(exc).__name__})") from exc
            if not isinstance(frame, CapturedFrame) or not isinstance(frame.data, bytes):
                raise GamingCaptureError("OS adapter returned an invalid frame")
            if self._interrupt.is_set():
                raise GamingSessionError("capture interrupted before observation was published")
            return VisualObservation(
                window_handle=self.selected_window,
                image_data=base64.b64encode(frame.data).decode("ascii"),
                width=frame.width,
                height=frame.height,
                task_id=task_id,
            )

    def send_action(self, action: GamingAction) -> GamingAction:
        self._require_available("send input")
        with self._lock:
            self._check_scope("send input")
            self._validate_action(action)
            interval = 1.0 / self.max_actions_per_second if self.max_actions_per_second > 0 else 0.0
            now = time.monotonic()
            if now - self._last_action_time < interval:
                raise GamingActionError("action rate limit exceeded")
            try:
                self._adapter.send_input(self.selected_window, action)  # type: ignore[union-attr]
            except GamingRealError:
                raise
            except Exception as exc:
                raise GamingActionError(f"input delivery failed ({type(exc).__name__})") from exc
            self._last_action_time = now
            self._delivered.append(action)
            return action

    def _validate_action(self, action: GamingAction) -> None:
        if not isinstance(action, GamingAction):
            raise GamingActionError("action must be a GamingAction")
        if not 0 <= action.duration_ms <= self.max_duration_ms:
            raise GamingActionError(
                f"action duration {action.duration_ms}ms is outside the allowed bound"
            )
        if action.action_type is ActionType.KEY and not action.keys:
            raise GamingActionError("key actions require at least one key")
        if action.action_type is ActionType.MOUSE and not action.button and action.coords is None:
            raise GamingActionError("mouse actions require a button or coordinates")

    def delivered_actions(self) -> list[GamingAction]:
        with self._lock:
            return list(self._delivered)
