"""Real trainer connector boundary for Orion Evolution.

All external communication goes through an injected transport callable; this
module imports no HTTP client and never simulates a training result. A run is
advanced only from fields actually present in a strictly validated transport
response. Unknown statuses, mismatched run IDs, missing completion artifacts,
timeouts and cancellation all produce typed errors instead of an assumed
success.
"""

from __future__ import annotations

import copy
import math
import threading
from collections.abc import Callable, Mapping
from typing import Any

from orion.learning.connector import TrainerConnector
from orion.learning.models import TrainingRun, TrainingStatus

__all__ = [
    "RealTrainerConnector",
    "TrainerCancelledError",
    "TrainerConfigError",
    "TrainerConnectorError",
    "TrainerResponseError",
    "TrainerTimeoutError",
    "TrainerTransportError",
    "TrainerUnavailableError",
    "TransportFn",
]

# The transport receives a request mapping plus explicit timeout/cancellation
# keyword arguments. It is responsible for enforcing both on the wire.
TransportFn = Callable[..., Mapping[str, Any]]

_STATUS_MAP: dict[str, TrainingStatus] = {
    "queued": TrainingStatus.QUEUED,
    "pending": TrainingStatus.QUEUED,
    "running": TrainingStatus.RUNNING,
    "in_progress": TrainingStatus.RUNNING,
    "completed": TrainingStatus.COMPLETED,
    "success": TrainingStatus.COMPLETED,
    "succeeded": TrainingStatus.COMPLETED,
    "failed": TrainingStatus.FAILED,
    "error": TrainingStatus.FAILED,
    "cancelled": TrainingStatus.CANCELLED,
    "canceled": TrainingStatus.CANCELLED,
}

_ALLOWED_RESPONSE_KEYS = frozenset(
    {
        "run_id",
        "status",
        "metrics",
        "output_path",
        "artifact_path",
        "started_at",
        "finished_at",
        "error",
        "dataset_id",
        "dataset_version",
        "base_model_revision",
        "trainer_version",
        "config",
    }
)


class TrainerConnectorError(RuntimeError):
    """Typed base error for real trainer operations."""

    error_code = "trainer_connector_error"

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


class TrainerConfigError(TrainerConnectorError):
    """The connector was configured with invalid bounds or transport."""

    error_code = "trainer_config_error"


class TrainerUnavailableError(TrainerConnectorError):
    """No usable transport is configured."""

    error_code = "trainer_unavailable"


class TrainerTransportError(TrainerConnectorError):
    """The injected transport failed or returned an unusable value."""

    error_code = "trainer_transport_failed"


class TrainerTimeoutError(TrainerTransportError):
    """The trainer transport timed out."""

    error_code = "trainer_timeout"


class TrainerResponseError(TrainerConnectorError):
    """The trainer response failed strict validation."""

    error_code = "trainer_response_invalid"


class TrainerCancelledError(TrainerConnectorError):
    """A local cancellation was requested for the operation."""

    error_code = "trainer_cancelled"


class RealTrainerConnector(TrainerConnector):
    """Real trainer adapter implementing the existing connector contract."""

    is_mock = False

    def __init__(self, *, transport: TransportFn | None = None, timeout_s: float = 30.0) -> None:
        if transport is not None and not callable(transport):
            raise TrainerConfigError("transport must be callable or None")
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or not 0 < timeout_s <= 3600
        ):
            raise TrainerConfigError("timeout_s must be a finite number between 0 and 3600")
        self._transport = transport
        self._timeout_s = float(timeout_s)
        self._runs: dict[str, TrainingRun] = {}
        self._lock = threading.RLock()
        self.last_error: str | None = None

    # -- availability -----------------------------------------------------

    @property
    def is_available(self) -> bool:
        if self._transport is None:
            return False
        return bool(getattr(self._transport, "is_available", True))

    @property
    def unavailable_reason(self) -> str:
        if self._transport is None:
            return "no trainer transport callable is configured"
        reason = str(getattr(self._transport, "unavailable_reason", "") or "")
        return reason

    def _require_available(self, operation: str) -> None:
        if not self.is_available:
            raise TrainerUnavailableError(
                f"real trainer cannot {operation}: provider unavailable",
                reason=self.unavailable_reason,
                details={"operation": operation},
            )

    # -- transport --------------------------------------------------------

    @staticmethod
    def _require_not_cancelled(event: threading.Event | None) -> None:
        if event is not None and event.is_set():
            raise TrainerCancelledError("trainer operation cancelled", details={"stage": "local"})

    def _call(
        self,
        request: dict[str, Any],
        operation: str,
        event: threading.Event | None,
    ) -> dict[str, Any]:
        self._require_not_cancelled(event)
        assert self._transport is not None  # guarded by _require_available
        try:
            response = self._transport(dict(request), timeout_s=self._timeout_s, cancel_event=event)
        except TrainerConnectorError:
            raise
        except TimeoutError as exc:
            self.last_error = f"trainer {operation} timed out"
            raise TrainerTimeoutError(f"trainer {operation} transport timed out") from exc
        except Exception as exc:
            self.last_error = f"trainer {operation} failed ({type(exc).__name__})"
            raise TrainerTransportError(
                f"trainer {operation} transport failed ({type(exc).__name__})"
            ) from exc
        self._require_not_cancelled(event)
        if not isinstance(response, Mapping):
            raise TrainerResponseError(
                "trainer transport returned a non-mapping response",
                details={"response_type": type(response).__name__},
            )
        return dict(response)

    # -- response validation ---------------------------------------------

    @staticmethod
    def _parse_status(value: Any) -> TrainingStatus:
        if isinstance(value, TrainingStatus):
            return value
        key = str(value or "").strip().lower()
        if key not in _STATUS_MAP:
            raise TrainerResponseError(
                "trainer returned an unrecognised status",
                details={"reason_code": "unknown_status"},
            )
        return _STATUS_MAP[key]

    @staticmethod
    def _validate_scalar(value: Any, *, field_name: str) -> Any:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int):
            if abs(value) > 10**12:
                raise TrainerResponseError(
                    "trainer response integer is out of range", details={"field": field_name}
                )
            return value
        if isinstance(value, float):
            if not math.isfinite(value) or abs(value) > 1e12:
                raise TrainerResponseError(
                    "trainer response float is out of range", details={"field": field_name}
                )
            return value
        if isinstance(value, str):
            if len(value) > 2000 or any(ord(char) < 32 for char in value):
                raise TrainerResponseError(
                    "trainer response string is out of range", details={"field": field_name}
                )
            return value
        raise TrainerResponseError(
            "trainer response field is not a scalar",
            details={"field": field_name, "value_type": type(value).__name__},
        )

    def _apply_response(
        self,
        run: TrainingRun,
        response: dict[str, Any],
        *,
        operation: str,
    ) -> TrainingRun:
        unknown = set(response) - _ALLOWED_RESPONSE_KEYS
        if unknown:
            raise TrainerResponseError(
                "trainer response contains unknown fields",
                details={"operation": operation, "fields": sorted(str(key) for key in unknown)},
            )
        run_id = response.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise TrainerResponseError(
                "trainer response has no valid run_id", details={"operation": operation}
            )
        if run_id != run.run_id:
            raise TrainerResponseError(
                "trainer response run_id does not match the requested run",
                details={"operation": operation, "reason_code": "run_id_mismatch"},
            )
        if "status" not in response:
            raise TrainerResponseError(
                "trainer response has no status", details={"operation": operation}
            )
        status = self._parse_status(response["status"])

        metrics: dict[str, Any] | None = None
        if "metrics" in response:
            raw_metrics = response["metrics"]
            if not isinstance(raw_metrics, Mapping):
                raise TrainerResponseError(
                    "trainer metrics must be a mapping", details={"operation": operation}
                )
            metrics = {}
            for key, value in raw_metrics.items():
                if not isinstance(key, str) or not key or len(key) > 128:
                    raise TrainerResponseError(
                        "trainer metric key is invalid", details={"operation": operation}
                    )
                if key.lower() == "passed":
                    raise TrainerResponseError(
                        "trainer metrics must not declare a pass verdict",
                        details={"operation": operation, "reason_code": "fabricated_pass"},
                    )
                metrics[key] = self._validate_scalar(value, field_name=f"metrics.{key}")

        output_path = ""
        for key in ("output_path", "artifact_path"):
            if key in response:
                candidate = response[key]
                if candidate is not None and not isinstance(candidate, str):
                    raise TrainerResponseError(
                        "trainer artifact path must be text or null",
                        details={"operation": operation, "field": key},
                    )
                output_path = candidate or ""
        if status is TrainingStatus.COMPLETED and not output_path:
            raise TrainerResponseError(
                "completed trainer run has no output artifact",
                details={"operation": operation, "reason_code": "missing_artifact"},
            )

        updated = copy.deepcopy(run)
        updated.status = status
        if metrics is not None:
            updated.metrics = metrics
        if output_path:
            updated.output_path = output_path
        for field_name in ("started_at", "finished_at", "error"):
            if field_name in response:
                value = self._validate_scalar(response[field_name], field_name=field_name)
                if value is not None and not isinstance(value, str):
                    raise TrainerResponseError(
                        f"trainer {field_name} must be text or null",
                        details={"operation": operation},
                    )
                setattr(updated, field_name, value)
        for field_name in ("dataset_id", "dataset_version", "base_model_revision"):
            if field_name in response:
                value = response[field_name]
                if not isinstance(value, str) or len(value) > 256:
                    raise TrainerResponseError(
                        f"trainer {field_name} must be bounded text",
                        details={"operation": operation},
                    )
                if value != getattr(run, field_name):
                    raise TrainerResponseError(
                        f"trainer {field_name} does not match the submitted run",
                        details={"operation": operation, "reason_code": "provenance_mismatch"},
                    )
        if "trainer_version" in response:
            value = response["trainer_version"]
            if not isinstance(value, str) or len(value) > 256:
                raise TrainerResponseError(
                    "trainer trainer_version must be bounded text",
                    details={"operation": operation},
                )
            updated.trainer_version = value
        if "config" in response:
            config = response["config"]
            if not isinstance(config, Mapping):
                raise TrainerResponseError(
                    "trainer config must be a mapping", details={"operation": operation}
                )
            updated.config = dict(config)
        return updated

    def _store(self, run: TrainingRun) -> TrainingRun:
        stored = copy.deepcopy(run)
        with self._lock:
            self._runs[stored.run_id] = stored
        return stored

    def _get_run(self, run_id: str) -> TrainingRun:
        if not isinstance(run_id, str) or not run_id:
            raise TrainerResponseError("run_id must be non-empty text")
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise TrainerResponseError(
                "trainer run is not tracked by this connector",
                details={"reason_code": "unknown_run"},
            )
        return copy.deepcopy(run)

    # -- contract ---------------------------------------------------------

    def submit(
        self,
        run: TrainingRun,
        *,
        cancel_event: threading.Event | None = None,
    ) -> TrainingRun:
        self._require_available("submit")
        self._require_not_cancelled(cancel_event)
        if not isinstance(run, TrainingRun):
            raise TrainerConfigError("submit requires a TrainingRun")
        if not run.run_id:
            raise TrainerConfigError("submit requires a run with a run_id")
        response = self._call(
            {"op": "submit", "run": run.as_dict(), "timeout_s": self._timeout_s},
            "submit",
            cancel_event,
        )
        updated = self._apply_response(run, response, operation="submit")
        return self._store(updated)

    def status(
        self,
        run_id: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> TrainingRun:
        self._require_available("status")
        self._require_not_cancelled(cancel_event)
        run = self._get_run(run_id)
        response = self._call(
            {"op": "status", "run_id": run_id, "timeout_s": self._timeout_s},
            "status",
            cancel_event,
        )
        updated = self._apply_response(run, response, operation="status")
        return self._store(updated)

    def cancel(
        self,
        run_id: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> TrainingRun:
        self._require_available("cancel")
        self._require_not_cancelled(cancel_event)
        run = self._get_run(run_id)
        response = self._call(
            {"op": "cancel", "run_id": run_id, "timeout_s": self._timeout_s},
            "cancel",
            cancel_event,
        )
        # Report the status the trainer actually returned, even if it finished
        # before the cancellation reached it. Never claim cancellation itself.
        updated = self._apply_response(run, response, operation="cancel")
        return self._store(updated)
