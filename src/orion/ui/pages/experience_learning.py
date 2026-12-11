"""Experience & Learning (Phases 7–8): experience review and Evolution pipelines."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from orion.experience.manager import ExperienceRecorder
from orion.experience.models import PrivacyState, QualityState
from orion.learning.manager import LearningManager
from orion.ui.viewmodels.experience_learning_vm import ExperienceLearningViewModel
from orion.ui.widgets.card import Card


class ExperienceLearningPage(QWidget):
    """Shows experiences, datasets, training runs, and promotions.

    This page allows users to review experiences for privacy/quality,
    build datasets, submit training runs, evaluate candidates, and promote
    adaptations — enabling Orion to build a real character from experience.
    """

    def __init__(
        self,
        experience_recorder: ExperienceRecorder | None,
        learning_manager: LearningManager | None,
        view_model: ExperienceLearningViewModel | None = None,
        parent: QWidget | None = None,
        *,
        remote: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ExperienceLearningPage")
        self._vm = view_model or ExperienceLearningViewModel(
            experience_recorder or ExperienceRecorder(),
            learning_manager or LearningManager(),
            remote=remote,
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Experience & Learning", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        trainer_state, trainer_detail = self._vm.trainer_state
        self._trainer_state = trainer_state
        self._trainer_notice = QLabel(
            self._trainer_notice_text(trainer_state, trainer_detail), self
        )
        self._trainer_notice.setObjectName("TrainerNotice")
        self._trainer_notice.setProperty("role", "muted")
        self._trainer_notice.setWordWrap(True)
        outer.addWidget(self._trainer_notice)

        self._remote_notice = QLabel(
            (
                "Remote Core: learning state is read-only here. "
                "Refresh run and Cancel run are available."
                if not self._vm.supports_pipeline_actions
                else ""
            ),
            self,
        )
        self._remote_notice.setObjectName("RemoteLearningNotice")
        self._remote_notice.setProperty("role", "muted")
        self._remote_notice.setWordWrap(True)
        self._remote_notice.setVisible(not self._vm.supports_pipeline_actions)
        outer.addWidget(self._remote_notice)

        # --- Experiences card ---

        self._experiences_card = Card(
            "Experiences", "Task episodes recorded by Orion (eligible vs. excluded).", self
        )
        self._experiences_list = QListWidget(self._experiences_card)
        self._experiences_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._experiences_card.add_widget(self._experiences_list)
        outer.addWidget(self._experiences_card)

        # Buttons for experience review actions
        self._exp_action_row = QHBoxLayout()
        self._exp_action_row.setSpacing(8)
        self._exp_action_row.addStretch(1)
        self._btn_review_privacy = QPushButton("Review privacy", self)
        self._btn_review_privacy.clicked.connect(self._on_review_privacy)
        self._exp_action_row.addWidget(self._btn_review_privacy)
        self._btn_review_quality = QPushButton("Review quality", self)
        self._btn_review_quality.clicked.connect(self._on_review_quality)
        self._exp_action_row.addWidget(self._btn_review_quality)
        self._btn_exclude = QPushButton("Exclude from training", self)
        self._btn_exclude.clicked.connect(self._on_exclude)
        self._exp_action_row.addWidget(self._btn_exclude)
        self._btn_redact = QPushButton("Redact fields...", self)
        self._btn_redact.clicked.connect(self._on_redact)
        self._exp_action_row.addWidget(self._btn_redact)
        outer.addLayout(self._exp_action_row)

        # --- Datasets card ---

        self._datasets_card = Card(
            "Datasets", "Immutable versioned Orion Evolution datasets.", self
        )
        self._datasets_list = QListWidget(self._datasets_card)
        self._datasets_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._datasets_card.add_widget(self._datasets_list)
        outer.addWidget(self._datasets_card)

        # Buttons for dataset operations
        self._ds_action_row = QHBoxLayout()
        self._ds_action_row.setSpacing(8)
        self._ds_action_row.addStretch(1)
        self._btn_build_dataset = QPushButton("Build dataset", self)
        self._btn_build_dataset.clicked.connect(self._on_build_dataset)
        self._ds_action_row.addWidget(self._btn_build_dataset)
        self._btn_submit_training = QPushButton("Submit training", self)
        self._btn_submit_training.clicked.connect(self._on_submit_training)
        self._ds_action_row.addWidget(self._btn_submit_training)
        outer.addLayout(self._ds_action_row)

        # --- Training runs card ---

        self._runs_card = Card("Training runs", "Registered training runs and their status.", self)
        self._runs_list = QListWidget(self._runs_card)
        self._runs_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._runs_card.add_widget(self._runs_list)
        outer.addWidget(self._runs_card)

        # Buttons for run operations
        self._run_action_row = QHBoxLayout()
        self._run_action_row.setSpacing(8)
        self._run_action_row.addStretch(1)
        self._btn_refresh_run = QPushButton("Refresh run", self)
        self._btn_refresh_run.clicked.connect(self._on_refresh_run)
        self._run_action_row.addWidget(self._btn_refresh_run)
        self._btn_cancel_run = QPushButton("Cancel run", self)
        self._btn_cancel_run.clicked.connect(self._on_cancel_run)
        self._run_action_row.addWidget(self._btn_cancel_run)
        self._btn_evaluate = QPushButton("Evaluate candidate", self)
        self._btn_evaluate.clicked.connect(self._on_evaluate)
        self._run_action_row.addWidget(self._btn_evaluate)
        self._btn_promote = QPushButton("Promote candidate", self)
        self._btn_promote.clicked.connect(self._on_promote)
        self._run_action_row.addWidget(self._btn_promote)
        outer.addLayout(self._run_action_row)

        # --- Promotions card ---

        self._promotions_card = Card(
            "Promotions", "Candidate promotions issued by this Learning Manager.", self
        )
        self._promotions_list = QListWidget(self._promotions_card)
        self._promotions_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._promotions_card.add_widget(self._promotions_list)
        outer.addWidget(self._promotions_card)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("Secondary")
        self._refresh_button.clicked.connect(self.refresh)
        row.addWidget(self._refresh_button, 0)
        outer.addLayout(row)

        self._apply_action_availability()
        self.refresh()

        # Poll active runs only while the page is visible; a finished run is
        # never re-queried and a trainer outage is silently retried next tick.
        self._run_timer = QTimer(self)
        self._run_timer.setInterval(5_000)
        self._run_timer.timeout.connect(self._refresh_active_runs)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._run_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._run_timer.stop()
        super().hideEvent(event)

    def _refresh_active_runs(self) -> None:
        active = [run for run in self._vm.runs() if run.status.value in {"queued", "running"}]
        changed = False
        for run in active:
            try:
                self._vm.refresh_run(run.run_id)
                changed = True
            except Exception:  # noqa: BLE001 - keep the last authoritative row
                continue
        if changed:
            self.refresh()

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _trainer_notice_text(state: str, detail: str) -> str:
        if state == "MOCK":
            return f"MOCK trainer: {detail}"
        if state == "UNAVAILABLE":
            return f"Trainer UNAVAILABLE: {detail}"
        return "Trainer connected; submitted runs are executed by the configured transport."

    def _apply_action_availability(self) -> None:
        """Disable pipeline mutations the remote API does not expose."""
        if self._vm.supports_pipeline_actions:
            return
        for button in (
            self._btn_review_privacy,
            self._btn_review_quality,
            self._btn_exclude,
            self._btn_redact,
            self._btn_build_dataset,
            self._btn_submit_training,
            self._btn_evaluate,
            self._btn_promote,
        ):
            button.setEnabled(False)

    def _dataset_for_run(self, run):
        return next(
            (dataset for dataset in self._vm.datasets() if dataset.dataset_id == run.dataset_id),
            None,
        )

    @staticmethod
    def _split_count(dataset: object, split: str) -> int:
        ids = getattr(dataset, f"{split}_ids", None)
        if ids is not None:
            return len(ids)
        return int(getattr(dataset, f"{split}_count", 0) or 0)

    def _evaluation_for_promotion(self, candidate_profile_id: str):
        passed = [
            evaluation
            for evaluation in self._vm.evaluations()
            if evaluation.candidate_profile_id == candidate_profile_id and evaluation.passed
        ]
        return passed[-1] if passed else None

    def _fill(self, list_widget: QListWidget, rows: list[str]) -> None:
        list_widget.clear()
        for text in rows or []:
            list_widget.addItem(QListWidgetItem(text))

    def _show_input_dialog(self, title: str, label: str, default: str = "") -> str | None:
        """Show a simple input dialog and return the user's text, or None if cancelled."""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(label)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.addButton(QMessageBox.StandardButton.Cancel)
        text_box = QLineEdit()
        text_box.setText(default)
        box.layout().addWidget(text_box, 1, 0, 1, 2)
        result = box.exec()
        if result == QMessageBox.StandardButton.Ok:
            return text_box.text()
        return None

    def _show_info(self, title: str, message: str) -> None:
        QMessageBox.information(self, title, message)

    # -- refresh ------------------------------------------------------------

    def refresh(self) -> None:
        trainer_state, trainer_detail = self._vm.trainer_state
        self._trainer_state = trainer_state
        self._trainer_notice.setText(self._trainer_notice_text(trainer_state, trainer_detail))
        self._btn_submit_training.setEnabled(
            trainer_state != "UNAVAILABLE" and self._vm.supports_pipeline_actions
        )

        experiences = self._vm.experiences()
        rows = []
        for exp in experiences:
            redacted = f"  redacted={','.join(exp.redacted_fields)}" if exp.redacted_fields else ""
            rows.append(
                f"{exp.experience_id[:8]}  outcome={exp.outcome.value}"
                f"  privacy={exp.privacy_state.value}  quality={exp.quality_state.value}"
                f"  excluded={exp.excluded}{redacted}"
                + (f"  task={exp.task_id[:8]}" if exp.task_id else "")
            )
        self._fill(self._experiences_list, rows or ["No experiences yet."])

        datasets = self._vm.datasets()
        rows = [
            f"{ds.dataset_id[:8]}  v{ds.version}"
            f"  train={self._split_count(ds, 'train')}"
            f"  eval={self._split_count(ds, 'eval')}"
            f"  checksum={ds.checksum[:8]}"
            for ds in datasets
        ]
        self._fill(self._datasets_list, rows or ["No datasets yet."])

        runs = self._vm.runs()
        rows = [
            f"{run.run_id[:8]}  status={run.status.value}"
            f"  dataset={run.dataset_version}"
            f"  metrics={sorted((run.metrics or {}).keys())}"
            for run in runs
        ]
        self._fill(self._runs_list, rows or ["No training runs yet."])

        promotions = self._vm.promotions()
        rows = [
            f"{promo.promotion_id[:8]}"
            f"  candidate={promo.candidate_profile_id}  status={promo.status.value}"
            + (f"  approver={promo.approver}" if promo.approver else "")
            for promo in promotions
        ]
        self._fill(self._promotions_list, rows or ["No promotions yet."])

    # -- experience review actions -----------------------------------------

    def _on_review_privacy(self) -> None:
        selected = self._experiences_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select an experience to review.")
            return
        exp_id = selected.text()[:8]
        # Find the full experience ID - we need to search
        experiences = self._vm.experiences()
        exp = next(
            (
                e
                for e in experiences
                if e.experience_id.startswith(exp_id) or e.experience_id[:8] == exp_id
            ),
            None,
        )
        if not exp:
            self._show_info(
                "Not found", f"Could not find experience with ID starting with {exp_id}."
            )
            return

        state, ok = self._get_enum_input(
            "Review privacy state",
            "Enter privacy state (approved/redacted/pending/rejected):",
            "approved",
            allowed={item.value for item in PrivacyState},
        )
        if not ok:
            return
        result = self._vm.review_experience_privacy(exp.experience_id, state)
        self._show_info(
            "Privacy reviewed",
            f"Experience {result['experience_id'][:8]}... privacy set to "
            f"{result['privacy_state']}, eligible: {result['eligible_for_training']}",
        )
        self.refresh()

    def _on_review_quality(self) -> None:
        selected = self._experiences_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select an experience to review.")
            return
        exp_id = selected.text()[:8]
        experiences = self._vm.experiences()
        exp = next(
            (
                e
                for e in experiences
                if e.experience_id.startswith(exp_id) or e.experience_id[:8] == exp_id
            ),
            None,
        )
        if not exp:
            self._show_info(
                "Not found", f"Could not find experience with ID starting with {exp_id}."
            )
            return

        state, ok = self._get_enum_input(
            "Review quality state",
            "Enter quality state (approved/pending/rejected):",
            "approved",
            allowed={item.value for item in QualityState},
        )
        if not ok:
            return
        result = self._vm.review_experience_quality(exp.experience_id, state)
        self._show_info(
            "Quality reviewed",
            f"Experience {result['experience_id'][:8]}... quality set to "
            f"{result['quality_state']}, eligible: {result['eligible_for_training']}",
        )
        self.refresh()

    def _on_exclude(self) -> None:
        selected = self._experiences_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select an experience to exclude.")
            return
        exp_id = selected.text()[:8]
        experiences = self._vm.experiences()
        exp = next(
            (
                e
                for e in experiences
                if e.experience_id.startswith(exp_id) or e.experience_id[:8] == exp_id
            ),
            None,
        )
        if not exp:
            self._show_info(
                "Not found", f"Could not find experience with ID starting with {exp_id}."
            )
            return

        result = self._vm.exclude_experience(exp.experience_id)
        self._show_info(
            "Experience excluded",
            f"Experience {result['experience_id'][:8]}... excluded: "
            f"{result['excluded']}, eligible: {result['eligible_for_training']}",
        )
        self.refresh()

    def _on_redact(self) -> None:
        selected = self._experiences_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select an experience to redact.")
            return
        exp_id = selected.text()[:8]
        experiences = self._vm.experiences()
        exp = next(
            (
                e
                for e in experiences
                if e.experience_id.startswith(exp_id) or e.experience_id[:8] == exp_id
            ),
            None,
        )
        if not exp:
            self._show_info(
                "Not found", f"Could not find experience with ID starting with {exp_id}."
            )
            return

        # Ask for fields to redact
        fields, ok = self._get_multiline_input(
            "Redact fields", "Enter comma-separated field names to redact (or 'all'):", ""
        )
        if not ok:
            return
        field_list = [f.strip() for f in fields.split(",") if f.strip()]
        if not field_list:
            self._show_info("No fields", "No fields specified; nothing redacted.")
            return
        result = self._vm.redact_experience(exp.experience_id, field_list)
        self._show_info(
            "Fields redacted",
            f"Experience {result['experience_id'][:8]}... redacted_fields: "
            f"{','.join(result['redacted_fields'])}, "
            f"eligible: {result['eligible_for_training']}",
        )
        self.refresh()

    def _get_enum_input(
        self,
        title: str,
        label: str,
        default: str,
        *,
        allowed: set[str] | None = None,
    ) -> tuple[str, bool]:
        """Simple enum-style input dialog; returns ``(value, accepted)``.

        ``_show_input_dialog`` returns text or None, so the result is checked
        rather than unpacked. An entered value outside ``allowed`` is rejected
        with a visible explanation instead of raising later in the manager.
        """
        text = self._show_input_dialog(title, label, default)
        if text is None:
            return default, False
        value = text.strip().lower()
        if not value:
            return default, False
        if allowed is not None and value not in allowed:
            self._show_info(
                "Invalid value",
                f"{value!r} is not valid. Choose one of: {', '.join(sorted(allowed))}.",
            )
            return default, False
        return value, True

    def _get_multiline_input(self, title: str, label: str, default: str) -> tuple[str, bool]:
        """Multiline input dialog for field names."""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(label)
        box.setInformativeText("Enter one field name per line.")
        box.addButton(QMessageBox.StandardButton.Ok)
        box.addButton(QMessageBox.StandardButton.Cancel)

        text_edit = QTextEdit()
        text_edit.setPlainText(default)
        text_edit.setFixedHeight(100)
        box.layout().addWidget(text_edit, 1, 0, 1, 2)

        result = box.exec()
        if result == QMessageBox.StandardButton.Ok:
            return (text_edit.toPlainText(), True)
        return ("", False)

    # -- learning pipeline operations ---------------------------------------

    def _on_build_dataset(self) -> None:
        selected = self._experiences_list.currentItem()
        if not selected:
            self._show_info(
                "No selection", "Please select one or more experiences to build a dataset from."
            )
            return

        # Collect all selected experiences (we'll use all eligible ones for simplicity)
        exp_id_text = selected.text()
        exp_id = exp_id_text.split()[0]

        experiences = self._vm.experiences()
        exp = next(
            (e for e in experiences if e.experience_id == exp_id or e.experience_id[:8] == exp_id),
            None,
        )
        if not exp:
            self._show_info("Not found", f"Could not find experience with ID {exp_id}.")
            return

        # Ask for dataset version
        version, ok = self._get_input("Build dataset", "Enter dataset version (default: 1):", "1")
        if not ok:
            return

        try:
            result = self._vm.build_dataset_from_experiences([exp.experience_id], version=version)
            self._show_info(
                "Dataset built",
                f"Dataset {result['dataset_id'][:8]}... version {result['version']}, "
                f"train: {result['train_count']}, eval: {result['eval_count']}",
            )
        except Exception as e:
            self._show_info("Error", f"Failed to build dataset: {e}")

    def _on_submit_training(self) -> None:
        selected = self._datasets_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select a dataset to submit for training.")
            return
        ds_id_text = selected.text()
        ds_id = ds_id_text.split()[0]

        datasets = self._vm.datasets()
        ds = next((d for d in datasets if d.dataset_id == ds_id or d.dataset_id[:8] == ds_id), None)
        if not ds:
            self._show_info("Not found", f"Could not find dataset with ID {ds_id}.")
            return

        run_name, ok = self._get_input("Submit training", "Enter run name/identifier:", "")
        if not ok:
            return

        try:
            result = self._vm.submit_training(ds.dataset_id, base_model_revision=run_name)
            self._show_info(
                "Training submitted", f"Run {result['run_id'][:8]}... status: {result['status']}"
            )
        except Exception as e:
            self._show_info("Error", f"Failed to submit training: {e}")

    def _selected_run(self):
        selected = self._runs_list.currentItem()
        if not selected:
            return None
        run_id = selected.text().split()[0]
        return next(
            (run for run in self._vm.runs() if run.run_id == run_id or run.run_id[:8] == run_id),
            None,
        )

    def _on_refresh_run(self) -> None:
        run = self._selected_run()
        if run is None:
            self._show_info("No selection", "Please select a training run to refresh.")
            return
        try:
            result = self._vm.refresh_run(run.run_id)
            detail = f"Run {result['run_id'][:8]}… status: {result['status']}"
            if result["output_path"]:
                detail += f"\nArtifact: {result['output_path']}"
            if result["metrics"]:
                detail += f"\nMetrics: {result['metrics']}"
            if result["error"]:
                detail += f"\nError: {result['error']}"
            self._show_info("Run status", detail)
            self.refresh()
        except Exception as e:
            self._show_info("Error", f"Failed to refresh run: {e}")

    def _on_cancel_run(self) -> None:
        run = self._selected_run()
        if run is None:
            self._show_info("No selection", "Please select a training run to cancel.")
            return
        try:
            result = self._vm.cancel_run(run.run_id)
            self._show_info(
                "Run cancellation",
                f"Run {result['run_id'][:8]}… status: {result['status']}",
            )
            self.refresh()
        except Exception as e:
            self._show_info("Error", f"Failed to cancel run: {e}")

    def _on_evaluate(self) -> None:
        selected = self._runs_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select a training run to evaluate.")
            return
        run_id_text = selected.text()
        run_id = run_id_text.split()[0]

        runs = self._vm.runs()
        run = next((r for r in runs if r.run_id == run_id or r.run_id[:8] == run_id), None)
        if not run:
            self._show_info("Not found", f"Could not find run with ID {run_id}.")
            return

        # Ask for evaluation metrics
        accuracy, ok = self._get_input("Evaluate candidate", "Enter accuracy (0.0 to 1.0):", "0.9")
        if not ok:
            return

        try:
            acc_float = float(accuracy)
        except ValueError:
            self._show_info("Error", "Accuracy must be a number between 0.0 and 1.0.")
            return

        dataset = self._dataset_for_run(run)
        if dataset is None:
            self._show_info(
                "Dataset missing",
                f"The dataset for run {run.run_id[:8]}… is no longer registered.",
            )
            return

        try:
            result = self._vm.evaluate_candidate(
                candidate_profile_id=run.run_id,
                metrics={
                    "accuracy": acc_float,
                    "held_out": True,
                    "dataset_id": dataset.dataset_id,
                    "eval_dataset_checksum": dataset.checksum,
                    "eval_examples": len(dataset.eval_ids),
                },
            )
            self._show_info(
                "Evaluation result", f"Passed: {result['passed']}, details: {result['details']}"
            )
            self.refresh()
        except Exception as e:
            self._show_info("Error", f"Failed to evaluate: {e}")

    def _on_promote(self) -> None:
        selected = self._promotions_list.currentItem()
        if not selected:
            self._show_info("No selection", "Please select a promotion to review.")
            return
        prom_id_text = selected.text()
        prom_id = prom_id_text.split()[0]

        promotions = self._vm.promotions()
        promo = next(
            (p for p in promotions if p.promotion_id == prom_id or p.promotion_id[:8] == prom_id),
            None,
        )
        if not promo:
            self._show_info("Not found", f"Could not find promotion with ID {prom_id}.")
            return

        # Show promotion details and ask for approval
        detail_text = (
            f"Promotion ID: {promo.promotion_id}\n"
            f"Candidate: {promo.candidate_profile_id}\n"
            f"Previous profile: {promo.previous_profile_id or 'None'}\n"
            f"Status: {promo.status.value}\n"
            f"Approver: {promo.approver or 'None'}\n"
            f"Details: {promo.details}"
        )
        self._show_info("Promotion details", detail_text)

        # Ask if user wants to promote
        msg = QMessageBox(self)
        msg.setWindowTitle("Promote candidate")
        msg.setText(f"Promote candidate {promo.candidate_profile_id}?")
        msg.setInformativeText(
            f"Current status: {promo.status.value}\n\nThis will create a new model profile version."
        )
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.Yes)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            evaluation = self._evaluation_for_promotion(promo.candidate_profile_id)
            if evaluation is None:
                self._show_info(
                    "No passing evaluation",
                    "This candidate has no passed held-out evaluation to promote.",
                )
                return
            try:
                result = self._vm.promote_candidate(
                    promo.candidate_profile_id,
                    evaluation=evaluation,
                    approved=True,
                    approver="user",
                )
                self._show_info(
                    "Promotion successful",
                    f"Promotion {result['promotion_id'][:8]}... status: "
                    f"{result['status']}, approver: {result['approver']}",
                )
                self.refresh()
            except Exception as e:
                self._show_info("Error", f"Failed to promote: {e}")

    def _get_input(self, title: str, label: str, default: str) -> tuple[str, bool]:
        """Simple input dialog."""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(label)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.addButton(QMessageBox.StandardButton.Cancel)

        text_edit = QLineEdit()
        text_edit.setText(default)
        box.layout().addWidget(text_edit, 1, 0, 1, 2)

        result = box.exec()
        if result == QMessageBox.StandardButton.Ok:
            return (text_edit.text(), True)
        return ("", False)

    # -- test helpers -----------------------------------------------------

    def trainer_notice_text(self) -> str:
        return self._trainer_notice.text()

    def remote_notice_text(self) -> str:
        return self._remote_notice.text() if not self._remote_notice.isHidden() else ""

    def submit_training_button(self) -> QPushButton:
        return self._btn_submit_training

    def refresh_run_button(self) -> QPushButton:
        return self._btn_refresh_run

    def cancel_run_button(self) -> QPushButton:
        return self._btn_cancel_run
