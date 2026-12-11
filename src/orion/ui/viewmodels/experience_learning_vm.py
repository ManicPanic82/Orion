"""Experience & Learning view model — review experiences and Evolution pipelines."""

from __future__ import annotations

from orion.experience.manager import ExperienceRecorder
from orion.learning.manager import LearningManager
from orion.learning.models import DatasetVersion, PromotionRecord, TrainingRun

__all__ = ["ExperienceLearningViewModel"]


class ExperienceLearningViewModel:
    """Exposes experience review and Orion Evolution pipeline state."""

    def __init__(
        self,
        experience_recorder: ExperienceRecorder,
        learning_manager: LearningManager,
        *,
        remote: bool = False,
    ) -> None:
        self._experience_recorder = experience_recorder
        self._learning_manager = learning_manager
        self._remote = remote

    @property
    def supports_pipeline_actions(self) -> bool:
        """False when the page only has read/run lifecycle access (remote Core)."""
        return not self._remote

    @property
    def is_mock(self) -> bool:
        """True when training runs and metrics are produced by a mock connector."""
        return bool(getattr(self._learning_manager, "is_mock", False))

    @property
    def trainer_state(self) -> tuple[str, str]:
        """``(state, detail)`` where state is ``MOCK``, ``REAL`` or ``UNAVAILABLE``."""
        reader = getattr(self._learning_manager, "trainer_status", None)
        if callable(reader):
            return reader()
        connector = getattr(self._learning_manager, "connector", None)
        if connector is None:
            return (
                "UNAVAILABLE",
                "No trainer transport is configured; training cannot be submitted.",
            )
        if getattr(connector, "is_mock", False):
            return ("MOCK", "Training runs and metrics are simulated, not measured.")
        if not getattr(connector, "is_available", True):
            reason = str(
                getattr(connector, "unavailable_reason", "")
                or "the trainer connector has no transport"
            )
            return ("UNAVAILABLE", reason)
        return ("REAL", "")

    def experiences(self):  # noqa: ANN201 - list[Experience]
        return self._experience_recorder.list_experiences()

    def datasets(self) -> list[DatasetVersion]:
        return self._learning_manager.list_datasets()

    def runs(self) -> list[TrainingRun]:
        return self._learning_manager.list_runs()

    def evaluations(self):
        return self._learning_manager.list_evaluations()

    def promotions(self) -> list[PromotionRecord]:
        return self._learning_manager.list_promotions()

    # -- experience review ----------------------------------------------------

    def review_experience_privacy(self, experience_id: str, state: str) -> dict:
        """Review and set privacy state for an experience.

        Returns the updated experience summary.
        """
        exp = self._experience_recorder.review_privacy(experience_id, state)
        return {
            "experience_id": exp.experience_id,
            "privacy_state": exp.privacy_state.value,
            "eligible_for_training": exp.eligible_for_training,
        }

    def review_experience_quality(self, experience_id: str, state: str) -> dict:
        """Review and set quality state for an experience.

        Returns the updated experience summary.
        """
        exp = self._experience_recorder.review_quality(experience_id, state)
        return {
            "experience_id": exp.experience_id,
            "quality_state": exp.quality_state.value,
            "eligible_for_training": exp.eligible_for_training,
        }

    def exclude_experience(self, experience_id: str) -> dict:
        """Mark an experience as excluded from training.

        Returns the updated experience summary.
        """
        exp = self._experience_recorder.exclude(experience_id)
        return {
            "experience_id": exp.experience_id,
            "excluded": exp.excluded,
            "eligible_for_training": exp.eligible_for_training,
        }

    def redact_experience(self, experience_id: str, fields: list[str]) -> dict:
        """Redact sensitive fields from an experience.

        Returns the updated experience summary.
        """
        exp = self._experience_recorder.redact(experience_id, fields)
        return {
            "experience_id": exp.experience_id,
            "redacted_fields": exp.redacted_fields,
            "privacy_state": exp.privacy_state.value,
            "eligible_for_training": exp.eligible_for_training,
        }

    # -- learning pipeline operations -----------------------------------------

    def build_dataset_from_experiences(self, experience_ids: list[str], **kwargs: object) -> dict:
        """Build a dataset from selected experiences.

        Returns the dataset summary including train/eval splits.
        """
        experiences = [self._experience_recorder.get(eid) for eid in experience_ids]
        dataset = self._learning_manager.build_dataset(experiences, **kwargs)
        return {
            "dataset_id": dataset.dataset_id,
            "version": dataset.version,
            "train_count": len(dataset.train_ids),
            "eval_count": len(dataset.eval_ids),
            "checksum": dataset.checksum[:8],
        }

    def submit_training(
        self, dataset_id: str, base_model_revision: str = "", **kwargs: object
    ) -> dict:
        """Submit a training run for a dataset.

        Returns the training run summary.
        """
        dataset = self._learning_manager.get_dataset(dataset_id)
        run = self._learning_manager.submit_training(
            dataset, base_model_revision=base_model_revision, **kwargs
        )
        return {
            "run_id": run.run_id,
            "status": run.status.value,
            "dataset_version": run.dataset_version,
        }

    def refresh_run(self, run_id: str) -> dict:
        """Poll the trainer for the latest status of a run."""
        run = self._learning_manager.refresh_run(run_id)
        return {
            "run_id": run.run_id,
            "status": run.status.value,
            "output_path": run.output_path,
            "metrics": dict(run.metrics),
            "error": run.error or "",
        }

    def cancel_run(self, run_id: str) -> dict:
        """Request cancellation of a training run."""
        run = self._learning_manager.cancel_run(run_id)
        return {"run_id": run.run_id, "status": run.status.value}

    def evaluate_candidate(
        self, candidate_profile_id: str, metrics: dict[str, object], **kwargs: object
    ) -> dict:
        """Evaluate a candidate model profile.

        Returns the evaluation result.
        """
        eval_result = self._learning_manager.evaluate_candidate(
            candidate_profile_id=candidate_profile_id, metrics=metrics, **kwargs
        )
        return {
            "evaluation_id": eval_result.evaluation_id,
            "passed": eval_result.passed,
            "metrics": eval_result.metrics,
            "details": eval_result.details,
        }

    def promote_candidate(
        self,
        candidate_profile: str,
        evaluation: object | None = None,
        approved: bool = True,
        approver: str = "user",
    ) -> dict:
        """Promote a candidate model profile.

        Returns the promotion record.
        """
        # If no evaluation provided, try to get the latest evaluation
        if evaluation is None:
            evaluations = self._learning_manager.list_evaluations()
            if evaluations:
                evaluation = evaluations[0]

        promotion = self._learning_manager.promote_candidate(
            candidate_profile=candidate_profile,
            evaluation=evaluation,  # type: ignore[arg-type]
            approved=approved,
            approver=approver,
        )
        return {
            "promotion_id": promotion.promotion_id,
            "status": promotion.status.value,
            "approver": promotion.approver,
            "details": promotion.details,
        }
