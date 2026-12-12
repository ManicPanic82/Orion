"""Experience & Learning reports an honest trainer state and gates submission."""

from __future__ import annotations

from orion.experience.manager import ExperienceRecorder
from orion.learning.connector import MockTrainerConnector
from orion.learning.manager import LearningManager
from orion.ui.pages.experience_learning import ExperienceLearningPage


class _AvailableTrainer:
    is_mock = False
    is_available = True


def _page(qtbot, connector) -> ExperienceLearningPage:
    page = ExperienceLearningPage(ExperienceRecorder(), LearningManager(connector=connector))
    qtbot.addWidget(page)
    return page


def test_missing_trainer_is_shown_as_unavailable_and_blocks_submission(qtbot) -> None:
    page = _page(qtbot, None)

    assert page.trainer_notice_text().startswith("Trainer UNAVAILABLE")
    assert page.submit_training_button().isEnabled() is False


def test_mock_trainer_is_labelled_and_remains_usable(qtbot) -> None:
    page = _page(qtbot, MockTrainerConnector())

    assert page.trainer_notice_text().startswith("MOCK trainer")
    assert "simulated" in page.trainer_notice_text()
    assert page.submit_training_button().isEnabled() is True


def test_real_trainer_is_reported_as_connected(qtbot) -> None:
    page = _page(qtbot, _AvailableTrainer())

    assert page.trainer_notice_text().startswith("Trainer connected")
    assert page.submit_training_button().isEnabled() is True


def test_learning_flow_evaluates_and_promotes_a_mock_run(qtbot) -> None:
    from orion.experience import OutcomeClass, PrivacyState, QualityState

    recorder = ExperienceRecorder()
    experience_ids = []
    for index in range(2):
        experience = recorder.capture_experience(
            objective_id=f"objective-{index}",
            task_id=f"task-{index}",
            outcome=OutcomeClass.SUCCESS,
        )
        recorder.review_privacy(experience.experience_id, PrivacyState.APPROVED)
        recorder.review_quality(experience.experience_id, QualityState.APPROVED)
        experience_ids.append(experience.experience_id)

    page = ExperienceLearningPage(recorder, LearningManager(connector=MockTrainerConnector()))
    qtbot.addWidget(page)
    built = page._vm.build_dataset_from_experiences(experience_ids, version="1")
    page._vm.submit_training(built["dataset_id"], base_model_revision="rev1")

    run = page._vm.runs()[0]
    dataset = page._dataset_for_run(run)
    assert dataset is not None
    evaluated = page._vm.evaluate_candidate(
        run.run_id,
        metrics={
            "accuracy": 0.9,
            "held_out": True,
            "dataset_id": dataset.dataset_id,
            "eval_dataset_checksum": dataset.checksum,
            "eval_examples": len(dataset.eval_ids),
        },
    )
    assert evaluated["passed"] is True

    evaluation = page._evaluation_for_promotion(run.run_id)
    assert evaluation is not None
    promotion = page._vm.promote_candidate(
        run.run_id, evaluation=evaluation, approved=True, approver="user"
    )
    assert promotion["status"] == "approved"

    refreshed = page._vm.refresh_run(run.run_id)
    assert refreshed["status"] == "completed"
    cancelled = page._vm.cancel_run(run.run_id)
    assert cancelled["status"] == "cancelled"


def test_active_runs_are_polled_only_while_the_page_is_visible(qtbot) -> None:
    from orion.experience import OutcomeClass, PrivacyState, QualityState
    from orion.learning.models import TrainingStatus

    class PollingTrainer:
        is_mock = False
        is_available = True

        def __init__(self) -> None:
            self._runs: dict[str, object] = {}

        def submit(self, run):
            run.status = TrainingStatus.RUNNING
            self._runs[run.run_id] = run
            return run

        def status(self, run_id):
            run = self._runs[run_id]
            run.status = TrainingStatus.COMPLETED
            run.output_path = "adapter"
            return run

        def cancel(self, run_id):
            run = self._runs[run_id]
            run.status = TrainingStatus.CANCELLED
            return run

    recorder = ExperienceRecorder()
    experience_ids = []
    for index in range(2):
        experience = recorder.capture_experience(
            objective_id=f"objective-{index}",
            task_id=f"task-{index}",
            outcome=OutcomeClass.SUCCESS,
        )
        recorder.review_privacy(experience.experience_id, PrivacyState.APPROVED)
        recorder.review_quality(experience.experience_id, QualityState.APPROVED)
        experience_ids.append(experience.experience_id)

    page = ExperienceLearningPage(recorder, LearningManager(connector=PollingTrainer()))
    qtbot.addWidget(page)
    built = page._vm.build_dataset_from_experiences(experience_ids, version="1")
    page._vm.submit_training(built["dataset_id"])
    assert page._vm.runs()[0].status.value == "running"

    assert page._run_timer.isActive() is False
    page.show()
    assert page._run_timer.isActive() is True

    page._refresh_active_runs()
    assert page._vm.runs()[0].status.value == "completed"

    page.hide()
    assert page._run_timer.isActive() is False


def test_privacy_review_dialog_handles_text_cancel_and_invalid_values(qtbot, monkeypatch) -> None:
    from orion.experience import OutcomeClass, PrivacyState

    recorder = ExperienceRecorder()
    experience = recorder.capture_experience(
        objective_id="objective-1", task_id="task-1", outcome=OutcomeClass.SUCCESS
    )
    page = ExperienceLearningPage(recorder, LearningManager(connector=MockTrainerConnector()))
    qtbot.addWidget(page)
    page.refresh()
    assert page._experiences_list.count() >= 1
    page._experiences_list.setCurrentRow(0)

    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(page, "_show_info", lambda title, message: shown.append((title, message)))

    # The input dialog returns text or None - never a (text, ok) pair.
    monkeypatch.setattr(page, "_show_input_dialog", lambda *_a, **_k: "approved")
    page._on_review_privacy()
    assert recorder.get(experience.experience_id).privacy_state is PrivacyState.APPROVED

    # Cancelling changes nothing (refresh clears the selection, so reselect).
    page._experiences_list.setCurrentRow(0)
    monkeypatch.setattr(page, "_show_input_dialog", lambda *_a, **_k: None)
    page._on_review_privacy()
    assert recorder.get(experience.experience_id).privacy_state is PrivacyState.APPROVED

    # An unknown value is rejected with a visible message instead of raising.
    page._experiences_list.setCurrentRow(0)
    monkeypatch.setattr(page, "_show_input_dialog", lambda *_a, **_k: "bogus")
    page._on_review_privacy()
    assert recorder.get(experience.experience_id).privacy_state is PrivacyState.APPROVED
    assert any(title == "Invalid value" for title, _message in shown)
