"""Unit tests for held-out evaluation.

The evaluation callable is a deterministic fake. Tests verify that accuracy is
computed from actual per-example results and that malformed data fails closed;
they do not claim a real benchmark or model evaluation was performed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from orion.experience import ExperienceRecorder, OutcomeClass, PrivacyState, QualityState
from orion.learning import (
    EvaluationCallError,
    EvaluationCancelledError,
    EvaluationDataError,
    EvaluationUnavailableError,
    HeldOutEvaluator,
    LearningManager,
)
from orion.learning.models import DatasetExample, DatasetVersion


class FakeEvaluator:
    def __init__(self, result_fn: Callable[[DatasetExample, Any], Mapping[str, Any]]) -> None:
        self.result_fn = result_fn
        self.calls: list[tuple[str, Any]] = []

    def __call__(self, example: DatasetExample, expected: Any) -> Mapping[str, Any]:
        self.calls.append((example.example_id, expected))
        return self.result_fn(example, expected)


def _dataset(
    *,
    labels: tuple[str, ...] = ("success", "success", "failure", "success"),
    eval_ids: tuple[str, ...] = ("e0", "e1"),
    train_ids: tuple[str, ...] = ("e2", "e3"),
    checksum: str | None = None,
) -> DatasetVersion:
    examples = [
        DatasetExample(
            example_id=f"e{index}", input={"objective": f"task-{index}"}, output={"label": label}
        )
        for index, label in enumerate(labels)
    ]
    dataset = DatasetVersion(
        dataset_id="dataset-1",
        examples=examples,
        eval_ids=list(eval_ids),
        train_ids=list(train_ids),
        split_strategy="held_out_50",
    )
    dataset.checksum = dataset.compute_checksum() if checksum is None else checksum
    return dataset


def _result_fn(predictions: dict[str, Any]) -> Callable[[DatasetExample, Any], Mapping[str, Any]]:
    return lambda example, expected: {
        "example_id": example.example_id,
        "predicted": predictions[example.example_id],
    }


def _registered_dataset() -> tuple[LearningManager, DatasetVersion]:
    recorder = ExperienceRecorder()
    for index in range(2):
        experience = recorder.capture_experience(
            objective_id=f"objective-{index}",
            task_id=f"task-{index}",
            outcome=OutcomeClass.SUCCESS,
        )
        recorder.review_privacy(experience.experience_id, PrivacyState.APPROVED)
        recorder.review_quality(experience.experience_id, QualityState.APPROVED)
    manager = LearningManager()
    return manager, manager.build_dataset(recorder.list_experiences())


def test_evaluator_without_callable_fails_clearly() -> None:
    evaluator = HeldOutEvaluator()
    assert evaluator.is_available is False
    with pytest.raises(EvaluationUnavailableError) as exc:
        evaluator.evaluate(_dataset())
    assert exc.value.error_code == "evaluation_unavailable"


def test_accuracy_comes_from_actual_per_example_results() -> None:
    fake = FakeEvaluator(_result_fn({"e0": "success", "e1": "failure"}))
    evaluator = HeldOutEvaluator(fake)

    metrics = evaluator.evaluate(_dataset())

    assert evaluator.is_mock is False
    assert metrics["accuracy"] == 0.5
    assert metrics["correct"] == 1
    assert metrics["incorrect"] == 1
    assert metrics["eval_examples"] == 2
    assert metrics["held_out"] is True
    assert metrics["dataset_id"] == "dataset-1"
    assert metrics["eval_dataset_checksum"] == metrics["checksum"]
    assert metrics["benchmark_version"] == "1.0"
    assert "passed" not in metrics
    assert fake.calls == [("e0", "success"), ("e1", "success")]


def test_scalar_types_are_not_silently_coerced() -> None:
    dataset = _dataset(labels=("1", "1", "1", "1"))  # type: ignore[arg-type]
    fake = FakeEvaluator(_result_fn({"e0": 1, "e1": "1"}))
    metrics = HeldOutEvaluator(fake).evaluate(dataset)
    assert metrics["accuracy"] == 0.5
    assert metrics["correct"] == 1


def test_missing_labels_reject_before_any_evaluation() -> None:
    dataset = _dataset()
    dataset.examples[1].output = {}
    fake = FakeEvaluator(_result_fn({"e0": "success", "e1": "success"}))

    with pytest.raises(EvaluationDataError) as exc:
        HeldOutEvaluator(fake).evaluate(dataset)
    assert exc.value.error_code == "evaluation_data_invalid"
    assert fake.calls == []


@pytest.mark.parametrize(
    "result_fn",
    [
        lambda example, expected: {"example_id": "different", "predicted": "success"},
        lambda example, expected: {"example_id": example.example_id},
        lambda example, expected: {
            "example_id": example.example_id,
            "predicted": {"nested": "value"},
        },
        lambda example, expected: ["not", "a", "mapping"],
    ],
)
def test_missing_or_mismatched_results_are_rejected(
    result_fn: Callable[[DatasetExample, Any], Any],
) -> None:
    with pytest.raises(EvaluationDataError):
        HeldOutEvaluator(result_fn).evaluate(_dataset())


def test_evaluator_exception_is_typed_without_a_partial_pass() -> None:
    def fail(example: DatasetExample, expected: Any) -> Mapping[str, Any]:
        raise RuntimeError("benchmark crashed")

    with pytest.raises(EvaluationCallError) as exc:
        HeldOutEvaluator(fail).evaluate(_dataset())
    assert exc.value.error_code == "evaluation_call_failed"


def test_checksum_mismatch_and_train_eval_leakage_are_rejected() -> None:
    with pytest.raises(EvaluationDataError):
        HeldOutEvaluator(_result_fn({})).evaluate(_dataset(checksum="tampered"))

    with pytest.raises(EvaluationDataError):
        HeldOutEvaluator(_result_fn({})).evaluate(
            _dataset(eval_ids=("e0", "e1"), train_ids=("e1", "e3"))
        )


def test_cancellation_stops_evaluation_before_any_call() -> None:
    fake = FakeEvaluator(_result_fn({"e0": "success", "e1": "success"}))
    event = threading.Event()
    event.set()

    with pytest.raises(EvaluationCancelledError) as exc:
        HeldOutEvaluator(fake).evaluate(_dataset(), cancel_event=event)
    assert exc.value.error_code == "evaluation_cancelled"
    assert fake.calls == []


def test_metrics_are_accepted_by_learning_manager_and_pass_reflects_accuracy() -> None:
    manager, dataset = _registered_dataset()
    evaluator = HeldOutEvaluator(
        lambda example, expected: {
            "example_id": example.example_id,
            "predicted": expected,
        }
    )
    metrics = evaluator.evaluate(dataset)

    result = manager.evaluate_candidate("candidate-1", metrics=metrics)
    assert result.passed is True
    assert result.metrics["accuracy"] == 1.0
    assert result.metrics["held_out"] is True
    assert result.metrics["eval_dataset_checksum"] == dataset.checksum
    assert result.metrics["eval_examples"] == len(dataset.eval_ids)


def test_no_fabricated_pass_when_all_results_are_wrong() -> None:
    manager, dataset = _registered_dataset()
    evaluator = HeldOutEvaluator(
        lambda example, expected: {
            "example_id": example.example_id,
            "predicted": "__wrong__",
        }
    )
    metrics = evaluator.evaluate(dataset)

    assert metrics["accuracy"] == 0.0
    assert metrics["correct"] == 0
    result = manager.evaluate_candidate("candidate-2", metrics=metrics)
    assert result.passed is False
