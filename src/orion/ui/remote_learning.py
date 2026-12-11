"""Remote learning adapters for the Workstation.

The Experience & Learning page is written against the recorder/manager
interfaces. In remote mode these adapters forward the read-only learning state
and the training-run status/cancel controls over the authenticated loopback Core
API. Mutating pipeline operations that the API does not expose yet fail with a
typed error instead of pretending to succeed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orion.experience.models import Experience
from orion.learning.models import EvaluationResult, PromotionRecord, TrainingRun

__all__ = [
    "RemoteDatasetSummary",
    "RemoteExperienceRecorder",
    "RemoteLearningGateway",
    "RemoteLearningUnsupported",
]


class RemoteLearningUnsupported(RuntimeError):
    """The remote API does not expose this mutating learning operation."""


@dataclass(frozen=True, slots=True)
class RemoteDatasetSummary:
    """Manifest-only dataset row: the page never needs the full examples."""

    dataset_id: str
    version: str
    checksum: str
    train_count: int
    eval_count: int


class RemoteLearningGateway:
    """Learning-manager-shaped client over :class:`CoreApiClient`."""

    def __init__(self, client: Any) -> None:
        self._client = client

    # -- availability ------------------------------------------------------

    def _state(self) -> dict[str, Any]:
        try:
            return self._client.learning_state()
        except Exception:  # noqa: BLE001 - the page reports unavailable separately
            return {}

    @property
    def is_mock(self) -> bool:
        return bool(self._state().get("is_mock", False))

    @property
    def trainer_available(self) -> bool:
        return bool(self._state().get("trainer_available", False))

    @property
    def trainer_unavailable_reason(self) -> str:
        state = self._state()
        if state.get("trainer_available"):
            return ""
        return str(state.get("detail", "") or "trainer is unavailable")

    def trainer_status(self) -> tuple[str, str]:
        state = self._state()
        return (
            str(state.get("trainer_state", "UNAVAILABLE") or "UNAVAILABLE"),
            str(state.get("detail", "") or ""),
        )

    # -- reads -------------------------------------------------------------

    def list_datasets(self) -> list[RemoteDatasetSummary]:
        return [
            RemoteDatasetSummary(
                dataset_id=str(row.get("dataset_id", "")),
                version=str(row.get("version", "")),
                checksum=str(row.get("checksum", "")),
                train_count=int(row.get("train_count", 0) or 0),
                eval_count=int(row.get("eval_count", 0) or 0),
            )
            for row in self._client.learning_datasets()
        ]

    def list_runs(self) -> list[TrainingRun]:
        return [TrainingRun.from_dict(row) for row in self._client.learning_runs()]

    def list_evaluations(self) -> list[EvaluationResult]:
        return [EvaluationResult.from_dict(row) for row in self._client.learning_evaluations()]

    def list_promotions(self) -> list[PromotionRecord]:
        return [PromotionRecord.from_dict(row) for row in self._client.learning_promotions()]

    # -- run lifecycle -----------------------------------------------------

    def refresh_run(self, run_id: str) -> TrainingRun:
        return TrainingRun.from_dict(self._client.learning_run(run_id))

    def cancel_run(self, run_id: str) -> TrainingRun:
        return TrainingRun.from_dict(self._client.cancel_learning_run(run_id))

    # -- not exposed remotely yet -----------------------------------------

    def get_dataset(self, dataset_id: str) -> Any:
        raise RemoteLearningUnsupported("reading a full dataset is not exposed remotely")

    def build_dataset(self, experiences: list[Any], **kwargs: Any) -> Any:
        raise RemoteLearningUnsupported("building a dataset is not exposed remotely")

    def submit_training(self, dataset: Any, **kwargs: Any) -> Any:
        raise RemoteLearningUnsupported("submitting training is not exposed remotely")

    def evaluate_candidate(self, candidate_profile_id: str, **kwargs: Any) -> Any:
        raise RemoteLearningUnsupported("evaluating a candidate is not exposed remotely")

    def promote_candidate(self, candidate_profile: str, **kwargs: Any) -> Any:
        raise RemoteLearningUnsupported("promoting a candidate is not exposed remotely")


class RemoteExperienceRecorder:
    """Read-only experience view over the Core API."""

    is_mock = False

    def __init__(self, client: Any) -> None:
        self._client = client

    def list_experiences(self) -> list[Experience]:
        return [Experience.from_dict(row) for row in self._client.learning_experiences()]

    def get(self, experience_id: str) -> Experience:
        for experience in self.list_experiences():
            if experience.experience_id == experience_id:
                return experience
        raise KeyError(f"experience not found: {experience_id}")

    def review_privacy(self, experience_id: str, state: str) -> Any:
        raise RemoteLearningUnsupported("privacy review is not exposed remotely")

    def review_quality(self, experience_id: str, state: str) -> Any:
        raise RemoteLearningUnsupported("quality review is not exposed remotely")

    def exclude(self, experience_id: str) -> Any:
        raise RemoteLearningUnsupported("experience exclusion is not exposed remotely")

    def redact(self, experience_id: str, fields: list[str]) -> Any:
        raise RemoteLearningUnsupported("experience redaction is not exposed remotely")
