"""Tests for durable learning provenance state."""

from __future__ import annotations

import copy
import sqlite3
from dataclasses import dataclass

import pytest

from orion.experience import (
    ExperienceRecorder,
    OutcomeClass,
    PrivacyState,
    QualityState,
)
from orion.learning import (
    LearningManager,
    LearningStateError,
    LearningStore,
    MockTrainerConnector,
)


@dataclass(slots=True)
class StubProfile:
    """Test-only profile identifier; no model profile is registered or loaded."""

    profile_id: str


def _recorder(count: int = 2) -> ExperienceRecorder:
    recorder = ExperienceRecorder()
    for index in range(count):
        exp = recorder.capture_experience(
            objective_id=f"objective-{index}",
            task_id=f"task-{index}",
            outcome=OutcomeClass.SUCCESS,
        )
        recorder.review_privacy(exp.experience_id, PrivacyState.APPROVED)
        recorder.review_quality(exp.experience_id, QualityState.APPROVED)
    return recorder


def _metrics(manager: LearningManager, accuracy: float = 0.9) -> dict[str, object]:
    dataset = manager.build_dataset(_recorder().list_experiences())
    return {
        "accuracy": accuracy,
        "held_out": True,
        "dataset_id": dataset.dataset_id,
        "eval_dataset_checksum": dataset.checksum,
        "eval_examples": len(dataset.eval_ids),
    }


def _promote(manager: LearningManager, evaluation: object) -> object:
    return manager.promote_candidate(
        StubProfile(profile_id="cand"),
        evaluation=evaluation,
        approved=True,
        approver="user",
        previous_profile_id="prev",
    )


def test_store_round_trips_all_record_types(tmp_path) -> None:
    store = LearningStore(tmp_path / "learning.db")
    manager = LearningManager(connector=MockTrainerConnector(), store=store)
    dataset = manager.build_dataset(_recorder().list_experiences())
    run = manager.submit_training(dataset, config={"seed": 7})
    evaluation = manager.evaluate_candidate("cand", metrics=_metrics(manager))
    promotion = _promote(manager, evaluation)

    state = store.load()
    assert state.datasets[dataset.dataset_id] == dataset
    assert state.runs[run.run_id] == run
    assert state.evaluations[evaluation.evaluation_id] == evaluation
    assert state.promotions[promotion.promotion_id] == promotion


def test_manager_restores_all_state_after_restart(tmp_path) -> None:
    db = tmp_path / "learning.db"
    store = LearningStore(db)
    manager = LearningManager(connector=MockTrainerConnector(), store=store)
    dataset = manager.build_dataset(_recorder().list_experiences())
    run = manager.submit_training(dataset)
    evaluation = manager.evaluate_candidate("cand", metrics=_metrics(manager))
    promotion = _promote(manager, evaluation)

    restored = LearningManager(store=LearningStore(db))
    assert restored.get_dataset(dataset.dataset_id) == dataset
    assert restored.get_run(run.run_id) == run
    assert restored.get_evaluation(evaluation.evaluation_id) == evaluation
    assert restored.list_promotions()[0].promotion_id == promotion.promotion_id
    # Restored provenance still enforces the approval/evaluation gates.
    with pytest.raises(PermissionError):
        restored.promote_candidate(StubProfile(profile_id="cand"), approved=False)


def test_rollback_is_persisted(tmp_path) -> None:
    db = tmp_path / "learning.db"
    manager = LearningManager(store=LearningStore(db))
    evaluation = manager.evaluate_candidate("cand", metrics=_metrics(manager))
    promotion = _promote(manager, evaluation)
    manager.rollback(promotion.promotion_id)

    restored = LearningManager(store=LearningStore(db))
    assert restored.list_promotions()[0].status.value == "rolled_back"


def test_no_store_keeps_original_in_memory_behaviour() -> None:
    manager = LearningManager()
    assert manager.list_datasets() == []
    dataset = manager.build_dataset(_recorder().list_experiences())
    assert manager.get_dataset(dataset.dataset_id) == dataset
    assert manager.list_runs() == []


def test_corrupt_payload_fails_closed(tmp_path) -> None:
    db = tmp_path / "learning.db"
    store = LearningStore(db)
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "INSERT INTO learning_datasets (dataset_id, payload) VALUES (?, ?)",
            ("broken", "{not-json"),
        )
    with pytest.raises(LearningStateError):
        store.load()

    manager = LearningManager(store=store)
    with pytest.raises(LearningStateError):
        manager.build_dataset(_recorder().list_experiences())
    with pytest.raises(LearningStateError):
        manager.list_datasets()
    with pytest.raises(LearningStateError):
        manager.list_promotions()


class _FailingStore(LearningStore):
    """Explicit test double: a store that cannot write durable state."""

    def save_dataset(self, dataset) -> None:  # type: ignore[no-untyped-def]
        raise OSError("disk unavailable")


def test_failed_persist_does_not_create_phantom_state(tmp_path) -> None:
    manager = LearningManager(store=_FailingStore(tmp_path / "learning.db"))
    with pytest.raises(OSError, match="disk unavailable"):
        manager.build_dataset(_recorder().list_experiences())
    assert manager.list_datasets() == []


def test_unknown_schema_version_fails_closed(tmp_path) -> None:
    db = tmp_path / "learning.db"
    LearningStore(db)
    with sqlite3.connect(str(db)) as conn:
        conn.execute("INSERT INTO learning_schema_migrations(version) VALUES (?)", (999,))
    with pytest.raises(LearningStateError, match="unknown learning schema version"):
        LearningStore(db)


def test_secrets_are_scrubbed_before_persistence(tmp_path) -> None:
    db = tmp_path / "learning.db"
    manager = LearningManager(connector=MockTrainerConnector(), store=LearningStore(db))
    dataset = manager.build_dataset(_recorder().list_experiences())
    manager.submit_training(dataset, config={"seed": 1, "api_key": "super-secret-value"})

    with sqlite3.connect(str(db)) as conn:
        payloads = [row[0] for row in conn.execute("SELECT payload FROM learning_runs")]
    raw = "".join(payloads)
    assert "super-secret-value" not in raw
    assert "[REDACTED]" in raw


def test_dataset_versions_are_immutable_in_store(tmp_path) -> None:
    store = LearningStore(tmp_path / "learning.db")
    manager = LearningManager(store=store)
    dataset = manager.build_dataset(_recorder().list_experiences())
    mutated = copy.deepcopy(dataset)
    mutated.version = "2"
    with pytest.raises(LearningStateError, match="immutable"):
        store.save_dataset(mutated)
    assert store.load().datasets[dataset.dataset_id].version == dataset.version
