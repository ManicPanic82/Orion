"""Held-out evaluation for Orion Evolution.

Accuracy is derived only from per-example results returned by an injected
evaluation callable. Labels come from the registered dataset, results must
match the held-out IDs exactly, and the dataset split/checksum are checked
before any evaluation runs. The returned metrics are shaped for
:meth:`orion.learning.manager.LearningManager.evaluate_candidate`; no pass
verdict is fabricated here — the manager derives that from real accuracy.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from orion.learning.models import DatasetExample, DatasetVersion

__all__ = [
    "EvaluationCallError",
    "EvaluationCancelledError",
    "EvaluationDataError",
    "EvaluationError",
    "EvaluationFn",
    "EvaluationUnavailableError",
    "HeldOutEvaluator",
]

# ``evaluation_fn(example, expected_label)`` must return a mapping with
# ``example_id`` and ``predicted``. The label is read from the dataset, never
# from the evaluator result, so a result cannot invent its own ground truth.
EvaluationFn = Callable[[DatasetExample, Any], Mapping[str, Any]]

_DEFAULT_LABEL_KEYS: tuple[str, ...] = ("label", "expected", "answer", "outcome")


class EvaluationError(RuntimeError):
    """Typed base error for held-out evaluation."""

    error_code = "evaluation_error"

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


class EvaluationUnavailableError(EvaluationError):
    """No usable evaluation callable is configured."""

    error_code = "evaluation_unavailable"


class EvaluationCallError(EvaluationError):
    """The injected evaluation callable raised an exception."""

    error_code = "evaluation_call_failed"


class EvaluationDataError(EvaluationError):
    """Dataset labels, split, or per-example results are missing/mismatched."""

    error_code = "evaluation_data_invalid"


class EvaluationCancelledError(EvaluationError):
    """Evaluation was cancelled before or during the run."""

    error_code = "evaluation_cancelled"


def _is_scalar(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) <= 10**12
    if isinstance(value, float):
        return math.isfinite(value) and abs(value) <= 1e12
    if isinstance(value, str):
        return len(value) <= 2000 and not any(ord(char) < 32 for char in value)
    return False


def _labels_equal(expected: Any, predicted: Any) -> bool:
    """Strict equality: never compare a bool with an int or a str with a number."""
    if isinstance(expected, bool) or isinstance(predicted, bool):
        return isinstance(expected, bool) and isinstance(predicted, bool) and expected is predicted
    if isinstance(expected, str) or isinstance(predicted, str):
        return isinstance(expected, str) and isinstance(predicted, str) and expected == predicted
    return (
        type(expected) in (int, float) and type(predicted) in (int, float) and expected == predicted
    )


class HeldOutEvaluator:
    """Run a real evaluator over a registered dataset's held-out split."""

    is_mock = False

    def __init__(
        self,
        evaluation_fn: EvaluationFn | None = None,
        *,
        label_keys: Sequence[str] = _DEFAULT_LABEL_KEYS,
        max_examples: int = 10000,
        benchmark_version: str = "1.0",
    ) -> None:
        if evaluation_fn is not None and not callable(evaluation_fn):
            raise EvaluationUnavailableError("evaluation_fn must be callable or None")
        if (
            isinstance(max_examples, bool)
            or not isinstance(max_examples, int)
            or not 1 <= max_examples <= 100000
        ):
            raise EvaluationError("max_examples must be an integer between 1 and 100000")
        if (
            not isinstance(benchmark_version, str)
            or not benchmark_version
            or len(benchmark_version) > 128
        ):
            raise EvaluationError("benchmark_version must be bounded non-empty text")
        keys = tuple(label_keys)
        if not keys or not all(isinstance(key, str) and key for key in keys):
            raise EvaluationError("label_keys must contain non-empty strings")
        self._evaluation_fn = evaluation_fn
        self._label_keys = keys
        self._max_examples = max_examples
        self._benchmark_version = benchmark_version

    @property
    def is_available(self) -> bool:
        return self._evaluation_fn is not None

    def _require_available(self) -> EvaluationFn:
        if self._evaluation_fn is None:
            raise EvaluationUnavailableError(
                "held-out evaluation unavailable: no evaluation callable is configured",
                reason="no evaluation_fn",
            )
        return self._evaluation_fn

    @staticmethod
    def _require_not_cancelled(event: threading.Event | None) -> None:
        if event is not None and event.is_set():
            raise EvaluationCancelledError("evaluation cancelled", details={"stage": "examples"})

    def _validate_dataset(self, dataset: DatasetVersion) -> dict[str, DatasetExample]:
        if not isinstance(dataset, DatasetVersion):
            raise EvaluationDataError("evaluation requires a DatasetVersion")
        if not dataset.immutable:
            raise EvaluationDataError(
                "evaluation requires an immutable dataset", details={"reason_code": "mutable"}
            )
        if not dataset.checksum or dataset.checksum != dataset.compute_checksum():
            raise EvaluationDataError(
                "dataset checksum does not match its examples",
                details={"reason_code": "checksum_mismatch"},
            )
        eval_ids = dataset.eval_ids
        train_ids = dataset.train_ids
        if not eval_ids or not train_ids:
            raise EvaluationDataError(
                "evaluation requires both a held-out split and a training split",
                details={"reason_code": "missing_split"},
            )
        if len(eval_ids) > self._max_examples:
            raise EvaluationDataError(
                "held-out split exceeds the evaluation budget",
                details={"reason_code": "eval_budget"},
            )
        if not all(isinstance(item, str) and item for item in eval_ids + train_ids):
            raise EvaluationDataError("dataset split IDs must be non-empty strings")
        if len(set(eval_ids)) != len(eval_ids) or len(set(train_ids)) != len(train_ids):
            raise EvaluationDataError(
                "dataset split IDs must be unique", details={"reason_code": "duplicate_ids"}
            )
        if set(eval_ids) & set(train_ids):
            raise EvaluationDataError(
                "held-out and training splits overlap",
                details={"reason_code": "train_eval_leakage"},
            )

        by_id: dict[str, DatasetExample] = {}
        for example in dataset.examples:
            if not isinstance(example, DatasetExample):
                raise EvaluationDataError("dataset contains an invalid example")
            if not isinstance(example.example_id, str) or not example.example_id:
                raise EvaluationDataError("dataset example has no valid ID")
            if example.example_id in by_id:
                raise EvaluationDataError(
                    "dataset contains duplicate example IDs",
                    details={"reason_code": "duplicate_examples"},
                )
            by_id[example.example_id] = example
        missing = [item for item in eval_ids if item not in by_id]
        if missing:
            raise EvaluationDataError(
                "dataset is missing held-out examples",
                details={"reason_code": "missing_eval_examples", "count": len(missing)},
            )
        return by_id

    def _expected_label(self, example: DatasetExample) -> Any:
        if not isinstance(example.output, Mapping):
            raise EvaluationDataError(
                "dataset example output is not a mapping",
                details={"example_id": example.example_id},
            )
        for key in self._label_keys:
            if key in example.output:
                label = example.output[key]
                if label is None or not _is_scalar(label):
                    raise EvaluationDataError(
                        "dataset label is missing or non-scalar",
                        details={"example_id": example.example_id, "label_key": key},
                    )
                return label
        raise EvaluationDataError(
            "dataset example has no registered label",
            details={"example_id": example.example_id, "reason_code": "missing_label"},
        )

    def evaluate(
        self,
        dataset: DatasetVersion,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Return manager-compatible metrics from real per-example results."""
        evaluation_fn = self._require_available()
        self._require_not_cancelled(cancel_event)
        by_id = self._validate_dataset(dataset)

        examples: list[tuple[DatasetExample, Any]] = []
        for example_id in dataset.eval_ids:
            example = by_id[example_id]
            examples.append((example, self._expected_label(example)))

        correct = 0
        for example, expected in examples:
            self._require_not_cancelled(cancel_event)
            try:
                result = evaluation_fn(example, expected)
            except EvaluationError:
                raise
            except Exception as exc:
                raise EvaluationCallError(
                    f"evaluation callable failed ({type(exc).__name__})",
                    details={"example_id": example.example_id},
                ) from exc
            self._require_not_cancelled(cancel_event)
            if not isinstance(result, Mapping):
                raise EvaluationDataError(
                    "evaluation result is not a mapping",
                    details={"example_id": example.example_id},
                )
            result_id = result.get("example_id")
            if not isinstance(result_id, str) or result_id != example.example_id:
                raise EvaluationDataError(
                    "evaluation result ID does not match the held-out example",
                    details={"example_id": example.example_id, "reason_code": "result_mismatch"},
                )
            if "predicted" not in result:
                raise EvaluationDataError(
                    "evaluation result has no prediction",
                    details={"example_id": example.example_id, "reason_code": "missing_prediction"},
                )
            predicted = result["predicted"]
            if predicted is None or not _is_scalar(predicted):
                raise EvaluationDataError(
                    "evaluation prediction is missing or non-scalar",
                    details={"example_id": example.example_id},
                )
            if _labels_equal(expected, predicted):
                correct += 1

        total = len(examples)
        return {
            "held_out": True,
            "dataset_id": dataset.dataset_id,
            "eval_dataset_checksum": dataset.checksum,
            "checksum": dataset.checksum,
            "eval_examples": total,
            "accuracy": correct / total,
            "correct": correct,
            "incorrect": total - correct,
            "benchmark_version": self._benchmark_version,
            "split_strategy": dataset.split_strategy,
        }
