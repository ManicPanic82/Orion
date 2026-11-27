"""Unit tests for the real trainer connector boundary.

The transport is a deterministic fake. These tests prove strict response
handling and typed failures; they do not claim a real trainer was contacted.
"""

from __future__ import annotations

import threading

import pytest

from orion.learning import (
    LearningManager,
    RealTrainerConnector,
    TrainerCancelledError,
    TrainerConfigError,
    TrainerResponseError,
    TrainerTimeoutError,
    TrainerTransportError,
    TrainerUnavailableError,
)
from orion.learning.models import TrainingRun, TrainingStatus


class FakeTransport:
    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(
        self, request: dict, *, timeout_s: float | None, cancel_event: threading.Event | None
    ) -> dict:
        self.calls.append(
            {"request": request, "timeout_s": timeout_s, "cancel_event": cancel_event}
        )
        if not self.responses:
            raise AssertionError("transport called more often than configured")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response  # type: ignore[return-value]


def _response(run_id: str, status: str, **extra: object) -> dict:
    return {"run_id": run_id, "status": status, **extra}


def _run(run_id: str = "run-1") -> TrainingRun:
    return TrainingRun(
        run_id=run_id,
        dataset_id="dataset-1",
        dataset_version="1",
        trainer_version="real-trainer-2.0",
    )


def test_connector_without_transport_fails_clearly_and_is_not_mock() -> None:
    connector = RealTrainerConnector()
    assert connector.is_mock is False
    assert connector.is_available is False
    assert "no trainer transport" in connector.unavailable_reason

    with pytest.raises(TrainerUnavailableError) as exc:
        connector.submit(_run())
    assert exc.value.error_code == "trainer_unavailable"
    with pytest.raises(TrainerUnavailableError):
        connector.status("run-1")
    with pytest.raises(TrainerUnavailableError):
        connector.cancel("run-1")


def test_invalid_connector_configuration_is_rejected() -> None:
    with pytest.raises(TrainerConfigError):
        RealTrainerConnector(timeout_s=0)
    with pytest.raises(TrainerConfigError):
        RealTrainerConnector(transport="not callable")  # type: ignore[arg-type]


def test_submit_reports_only_actual_status_and_metrics() -> None:
    transport = FakeTransport(_response("run-1", "running", metrics={"loss": 0.42, "step": 3}))
    connector = RealTrainerConnector(transport=transport, timeout_s=5.0)

    run = connector.submit(_run())

    assert run.status is TrainingStatus.RUNNING
    assert run.metrics == {"loss": 0.42, "step": 3}
    assert run.finished_at is None
    assert run.output_path == ""
    assert transport.calls[0]["request"]["op"] == "submit"
    assert transport.calls[0]["request"]["timeout_s"] == 5.0
    assert transport.calls[0]["timeout_s"] == 5.0


def test_completed_run_requires_reported_artifact_and_never_fabricates_metrics() -> None:
    transport = FakeTransport(
        _response(
            "run-1",
            "completed",
            output_path="artifacts/adapter-1",
            metrics={"accuracy": 0.87},
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:05:00Z",
        )
    )
    connector = RealTrainerConnector(transport=transport)
    run = connector.submit(_run())

    assert run.status is TrainingStatus.COMPLETED
    assert run.output_path == "artifacts/adapter-1"
    assert run.metrics == {"accuracy": 0.87}
    assert run.started_at == "2026-01-01T00:00:00Z"
    assert run.finished_at == "2026-01-01T00:05:00Z"
    assert "loss" not in run.metrics

    no_artifact = RealTrainerConnector(transport=FakeTransport(_response("run-2", "completed")))
    with pytest.raises(TrainerResponseError) as exc:
        no_artifact.submit(_run("run-2"))
    assert exc.value.details["reason_code"] == "missing_artifact"

    no_metrics = RealTrainerConnector(
        transport=FakeTransport(_response("run-3", "completed", output_path="artifacts/x"))
    )
    assert no_metrics.submit(_run("run-3")).metrics == {}


@pytest.mark.parametrize(
    "response",
    [
        {"run_id": "run-1", "status": "teleported"},
        {"run_id": "run-other", "status": "running"},
        {"run_id": "run-1"},
        {"run_id": "run-1", "status": "running", "invented_field": True},
        {"run_id": "run-1", "status": "running", "metrics": {"passed": True}},
        {"run_id": "run-1", "status": "running", "dataset_id": "another-dataset"},
    ],
)
def test_invalid_trainer_responses_are_rejected(response: dict) -> None:
    connector = RealTrainerConnector(transport=FakeTransport(response))
    with pytest.raises(TrainerResponseError):
        connector.submit(_run())


def test_transport_failure_timeout_and_bad_value_are_typed() -> None:
    timeout = RealTrainerConnector(transport=FakeTransport(TimeoutError("timeout")))
    with pytest.raises(TrainerTimeoutError) as exc:
        timeout.submit(_run())
    assert exc.value.error_code == "trainer_timeout"

    failed = RealTrainerConnector(transport=FakeTransport(RuntimeError("network down")))
    with pytest.raises(TrainerTransportError) as exc:
        failed.submit(_run())
    assert exc.value.error_code == "trainer_transport_failed"

    bad_value = RealTrainerConnector(transport=FakeTransport(["not a mapping"]))
    with pytest.raises(TrainerResponseError):
        bad_value.submit(_run())


def test_local_cancellation_blocks_the_transport_call() -> None:
    transport = FakeTransport(_response("run-1", "running"))
    connector = RealTrainerConnector(transport=transport)
    event = threading.Event()
    event.set()

    with pytest.raises(TrainerCancelledError) as exc:
        connector.submit(_run(), cancel_event=event)
    assert exc.value.error_code == "trainer_cancelled"
    assert transport.calls == []


def test_status_and_cancel_follow_reported_state_without_guessing() -> None:
    transport = FakeTransport(
        _response("run-1", "queued"),
        _response("run-1", "running"),
        _response("run-1", "completed", output_path="artifacts/final"),
    )
    connector = RealTrainerConnector(transport=transport)

    submitted = connector.submit(_run())
    assert submitted.status is TrainingStatus.QUEUED
    assert connector.status("run-1").status is TrainingStatus.RUNNING
    cancelled = connector.cancel("run-1")
    # The trainer reported completion before cancellation arrived: report the
    # truth instead of claiming cancellation.
    assert cancelled.status is TrainingStatus.COMPLETED
    assert [call["request"]["op"] for call in transport.calls] == ["submit", "status", "cancel"]


def test_untracked_run_is_rejected_without_a_transport_call() -> None:
    transport = FakeTransport()
    connector = RealTrainerConnector(transport=transport)
    with pytest.raises(TrainerResponseError):
        connector.status("missing-run")
    assert transport.calls == []


def test_learning_manager_does_not_present_real_connector_as_mock() -> None:
    connector = RealTrainerConnector(transport=FakeTransport())
    manager = LearningManager(connector=connector)
    assert manager.is_mock is False
    assert isinstance(manager.connector, RealTrainerConnector)
