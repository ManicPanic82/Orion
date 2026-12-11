"""Learning pipeline manager for Orion Evolution."""

from __future__ import annotations

import copy
import datetime
import math
import threading
from typing import TYPE_CHECKING, Any

from orion.experience.models import Experience
from orion.learning.builder import build_dataset
from orion.learning.connector import TrainerConnector
from orion.learning.connector_real import TrainerUnavailableError
from orion.learning.models import (
    DatasetVersion,
    EvaluationResult,
    PromotionRecord,
    PromotionStatus,
    TrainingRun,
    TrainingStatus,
)
from orion.learning.store import LearningStateError, LearningStore

if TYPE_CHECKING:
    from orion.models import ModelManager


class LearningManager:
    """Manages the reviewed learning pipeline.

    With no store the manager keeps the original in-memory behaviour. When a
    :class:`LearningStore` is injected, every state-changing operation is
    persisted before it is applied in memory, so a failed write cannot leave
    the two views of state disagreeing. A store that cannot be read fails
    closed: no operation is permitted until the state is trustworthy again.
    """

    def __init__(
        self,
        connector: TrainerConnector | None = None,
        model_manager: ModelManager | None = None,
        *,
        store: LearningStore | None = None,
    ) -> None:
        self.connector = connector
        self.model_manager = model_manager
        self._store = store
        self._datasets: dict[str, DatasetVersion] = {}
        self._runs: dict[str, TrainingRun] = {}
        self._evaluations: dict[str, EvaluationResult] = {}
        self._promotions: dict[str, PromotionRecord] = {}
        self._lock = threading.RLock()
        self._state_error: LearningStateError | None = None
        if store is not None:
            self._restore(store)

    def _restore(self, store: LearningStore) -> None:
        try:
            state = store.load()
        except LearningStateError as exc:
            # Fail closed: unusable durable state must not grant operations.
            self._state_error = exc
            return
        self._datasets = state.datasets
        self._runs = state.runs
        self._evaluations = state.evaluations
        self._promotions = state.promotions

    def _require_healthy(self) -> None:
        if self._state_error is not None:
            raise LearningStateError(f"learning state unavailable: {self._state_error}") from (
                self._state_error
            )

    @property
    def is_mock(self) -> bool:
        """True when the trainer connector is a labelled mock."""
        return bool(getattr(self.connector, "is_mock", False))

    @property
    def trainer_available(self) -> bool:
        """Whether a trainer can actually accept work.

        A missing connector is an honest unavailable state, never an implicit
        mock. A mock connector is available but simulated; a real connector is
        available only when its transport is configured.
        """
        if self.connector is None:
            return False
        return bool(getattr(self.connector, "is_available", True))

    @property
    def trainer_unavailable_reason(self) -> str:
        if self.connector is None:
            return "no trainer connector is configured"
        if self.trainer_available:
            return ""
        return str(
            getattr(self.connector, "unavailable_reason", "")
            or "the trainer connector has no transport"
        )

    def trainer_status(self) -> tuple[str, str]:
        """``(MOCK|REAL|UNAVAILABLE, detail)`` for presentation layers."""
        if self.connector is None:
            return (
                "UNAVAILABLE",
                "No trainer transport is configured; training cannot be submitted.",
            )
        if getattr(self.connector, "is_mock", False):
            return ("MOCK", "Training runs and metrics are simulated, not measured.")
        if not self.trainer_available:
            return (
                "UNAVAILABLE",
                self.trainer_unavailable_reason or "the trainer connector has no transport",
            )
        return ("REAL", "")

    # -- datasets --------------------------------------------------------

    def build_dataset(self, experiences: list[Experience], **kwargs: Any) -> DatasetVersion:
        self._require_healthy()
        dataset = build_dataset(experiences, **kwargs)
        if self._store is not None:
            # Persist first: a failed write must not create a phantom version.
            self._store.save_dataset(dataset)
        with self._lock:
            self._datasets[dataset.dataset_id] = copy.deepcopy(dataset)
        return dataset

    def get_dataset(self, dataset_id: str) -> DatasetVersion:
        self._require_healthy()
        with self._lock:
            if dataset_id not in self._datasets:
                raise KeyError(f"dataset not found: {dataset_id}")
            return copy.deepcopy(self._datasets[dataset_id])

    def list_datasets(self) -> list[DatasetVersion]:
        self._require_healthy()
        with self._lock:
            return [copy.deepcopy(dataset) for dataset in self._datasets.values()]

    # -- training --------------------------------------------------------

    def submit_training(
        self,
        dataset: DatasetVersion,
        *,
        base_model_revision: str = "",
        config: dict[str, Any] | None = None,
    ) -> TrainingRun:
        self._require_healthy()
        with self._lock:
            registered = self._datasets.get(dataset.dataset_id)
        if registered is None or registered != dataset:
            raise ValueError(
                "training requires a dataset built and registered by this LearningManager"
            )
        if not dataset.train_ids:
            raise ValueError("training dataset must contain at least one training example")
        run = TrainingRun(
            dataset_id=dataset.dataset_id,
            dataset_version=dataset.version,
            base_model_revision=base_model_revision,
            config=dict(config or {}),
        )
        connector = self.connector
        if connector is None or not self.trainer_available:
            raise TrainerUnavailableError(
                "training requires an available trainer connector",
                reason=self.trainer_unavailable_reason,
                details={"dataset_id": dataset.dataset_id},
            )
        run = connector.submit(run)
        if self._store is not None:
            self._store.save_run(run)
        with self._lock:
            self._runs[run.run_id] = run
        return run

    def get_run(self, run_id: str) -> TrainingRun:
        self._require_healthy()
        with self._lock:
            if run_id not in self._runs:
                raise KeyError(f"run not found: {run_id}")
            return self._runs[run_id]

    def list_runs(self) -> list[TrainingRun]:
        self._require_healthy()
        with self._lock:
            return list(self._runs.values())

    def refresh_run(self, run_id: str) -> TrainingRun:
        """Poll the trainer for a run's latest status and persist the result."""
        self._require_healthy()
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise KeyError(f"run not found: {run_id}")
            if run.status in {
                TrainingStatus.COMPLETED,
                TrainingStatus.FAILED,
                TrainingStatus.CANCELLED,
            }:
                return run
        connector = self.connector
        if connector is None or not self.trainer_available:
            return run
        updated = connector.status(run_id)
        if self._store is not None:
            self._store.save_run(updated)
        with self._lock:
            self._runs[run_id] = updated
        return updated

    def cancel_run(self, run_id: str) -> TrainingRun:
        """Request cancellation from the trainer and persist the reported state."""
        self._require_healthy()
        with self._lock:
            if run_id not in self._runs:
                raise KeyError(f"run not found: {run_id}")
        connector = self.connector
        if connector is None or not self.trainer_available:
            raise TrainerUnavailableError(
                "training cannot be cancelled without a trainer connector",
                reason=self.trainer_unavailable_reason,
                details={"run_id": run_id},
            )
        updated = connector.cancel(run_id)
        if self._store is not None:
            self._store.save_run(updated)
        with self._lock:
            self._runs[run_id] = updated
        return updated

    # -- evaluation ------------------------------------------------------

    def evaluate_candidate(
        self,
        candidate_profile_id: str,
        *,
        baseline_profile_id: str | None = None,
        metrics: dict[str, Any] | None = None,
        passed: bool | None = None,
    ) -> EvaluationResult:
        self._require_healthy()
        metrics = dict(metrics or {})
        if passed is not None:
            raise ValueError(
                "passed is evaluator output, not caller input; omit it and provide held-out metrics"
            )
        accuracy = metrics.get("accuracy")
        if (
            isinstance(accuracy, bool)
            or not isinstance(accuracy, (int, float))
            or not math.isfinite(accuracy)
            or not 0.0 <= accuracy <= 1.0
        ):
            raise ValueError("evaluation requires a finite accuracy metric between 0 and 1")
        if metrics.get("held_out") is not True:
            raise ValueError("evaluation must identify a held-out dataset")
        dataset_id = metrics.get("dataset_id")
        with self._lock:
            dataset = self._datasets.get(dataset_id) if isinstance(dataset_id, str) else None
        if dataset is None or not dataset.eval_ids or not dataset.train_ids:
            raise ValueError("evaluation must reference a registered dataset with an eval split")
        if metrics.get("eval_dataset_checksum") != dataset.checksum:
            raise ValueError("evaluation dataset checksum does not match the registered dataset")
        evaluated_examples = metrics.get("eval_examples")
        if isinstance(evaluated_examples, bool) or not isinstance(evaluated_examples, int):
            raise ValueError("evaluation example count must be an integer")
        if evaluated_examples != len(dataset.eval_ids):
            raise ValueError("evaluation example count does not match the held-out split")
        passed = bool(accuracy >= 0.8)
        if metrics.get("regression") is False:
            # Regression checks: a known regression fails the candidate.
            passed = False
        ev = EvaluationResult(
            candidate_profile_id=candidate_profile_id,
            baseline_profile_id=baseline_profile_id or "",
            metrics=metrics,
            passed=passed,
            details="evaluation completed",
        )
        if self._store is not None:
            self._store.save_evaluation(ev)
        with self._lock:
            self._evaluations[ev.evaluation_id] = copy.deepcopy(ev)
        return ev

    def get_evaluation(self, evaluation_id: str) -> EvaluationResult:
        self._require_healthy()
        with self._lock:
            if evaluation_id not in self._evaluations:
                raise KeyError(f"evaluation not found: {evaluation_id}")
            return copy.deepcopy(self._evaluations[evaluation_id])

    def list_evaluations(self) -> list[EvaluationResult]:
        self._require_healthy()
        with self._lock:
            return [copy.deepcopy(item) for item in self._evaluations.values()]

    # -- promotion -------------------------------------------------------

    def promote_candidate(
        self,
        candidate_profile: Any,
        *,
        previous_profile_id: str | None = None,
        evaluation: EvaluationResult | None = None,
        approved: bool = False,
        approver: str = "",
    ) -> PromotionRecord:
        self._require_healthy()
        if not approved:
            raise PermissionError("promotion requires explicit approval")
        candidate_id = getattr(candidate_profile, "profile_id", str(candidate_profile))
        # Mandatory, candidate-specific held-out evaluation before promotion.
        if evaluation is None:
            raise ValueError("promotion requires a held-out evaluation result")
        with self._lock:
            registered = self._evaluations.get(evaluation.evaluation_id)
        if registered is None or registered != evaluation:
            raise ValueError("promotion requires an evaluation issued by this LearningManager")
        metrics = evaluation.metrics
        dataset_id = metrics.get("dataset_id")
        with self._lock:
            dataset = self._datasets.get(dataset_id) if isinstance(dataset_id, str) else None
        if (
            dataset is None
            or not dataset.eval_ids
            or not dataset.train_ids
            or metrics.get("held_out") is not True
            or metrics.get("eval_dataset_checksum") != dataset.checksum
        ):
            raise ValueError("evaluation lacks registered held-out dataset provenance")
        evaluated_examples = metrics.get("eval_examples")
        accuracy_value = metrics.get("accuracy")
        if (
            isinstance(evaluated_examples, bool)
            or not isinstance(evaluated_examples, int)
            or isinstance(accuracy_value, bool)
            or not isinstance(accuracy_value, (int, float))
        ):
            raise ValueError("evaluation metrics are incomplete or invalid")
        accuracy = float(accuracy_value)
        if (
            evaluated_examples != len(dataset.eval_ids)
            or not math.isfinite(accuracy)
            or not 0 <= accuracy <= 1
        ):
            raise ValueError("evaluation metrics are incomplete or invalid")
        if evaluation.candidate_profile_id != candidate_id:
            raise ValueError("evaluation does not belong to the candidate being promoted")
        if not evaluation.passed or accuracy < 0.8 or metrics.get("regression") is False:
            raise ValueError("candidate failed evaluation")
        record = PromotionRecord(
            candidate_profile_id=candidate_id,
            previous_profile_id=previous_profile_id,
            status=PromotionStatus.APPROVED,
            approver=approver or "user",
            approved_at=datetime.datetime.now(datetime.UTC).isoformat(),
            rollback_profile_id=previous_profile_id,
            details="promoted with user approval",
        )
        if self._store is not None:
            self._store.save_promotion(record)
        with self._lock:
            self._promotions[record.promotion_id] = record
        # Do not mutate active profile here; caller decides.
        return record

    def rollback(self, promotion_id: str) -> PromotionRecord:
        self._require_healthy()
        with self._lock:
            record = self._promotions.get(promotion_id)
            if record is None:
                raise KeyError(f"promotion not found: {promotion_id}")
            if self._store is None:
                record.status = PromotionStatus.ROLLED_BACK
                return record
            updated = copy.deepcopy(record)
            updated.status = PromotionStatus.ROLLED_BACK
        self._store.save_promotion(updated)
        with self._lock:
            self._promotions[promotion_id] = updated
        return updated

    def list_promotions(self) -> list[PromotionRecord]:
        self._require_healthy()
        with self._lock:
            return list(self._promotions.values())
