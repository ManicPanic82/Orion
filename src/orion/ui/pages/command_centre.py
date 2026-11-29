"""Command Centre: status, tasks, activity, and the command composer."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLayout,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.state.models import ComponentStatus, EventRecord, StatusKind, TaskState, TaskSummary
from orion.ui.viewmodels.command_centre_vm import COMMAND_MAX_LENGTH, CommandCentreViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.mock_badge import MockBadge
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["CommandCentrePage"]


class _WorkerSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _Worker(QRunnable):
    def __init__(self, operation: str, function: Callable[[], object]) -> None:
        super().__init__()
        self.operation = operation
        self.function = function
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            self.signals.completed.emit(self.operation, self.function())
        except Exception as error:
            self.signals.failed.emit(self.operation, f"{type(error).__name__}: {error}")

_PILL_TEXT: dict[StatusKind, str] = {
    StatusKind.MOCK: "MOCK",
    StatusKind.OPERATIONAL: "OPERATIONAL",
    StatusKind.DEGRADED: "DEGRADED",
    StatusKind.UNAVAILABLE: "UNAVAILABLE",
}


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            # deleteLater alone leaves the widget visible at its old geometry
            # until the deferred-delete event is processed, producing ghost
            # text over fresh content. Remove it from the visual tree now.
            widget.setParent(None)
            widget.hide()
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)
            child.deleteLater()


class CommandCentrePage(QWidget):
    """Renders authoritative state from the command-centre view model."""

    def __init__(self, view_model: CommandCentreViewModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CommandCentrePage")
        self._vm = view_model

        self._agent_pill: StatusPill
        self._agent_detail: QLabel
        self._model_pill: StatusPill
        self._model_detail: QLabel
        self._tasks_box: QVBoxLayout
        self._events_box: QVBoxLayout
        self._composer: QPlainTextEdit
        self._submit: QPushButton
        self._result_label: QLabel
        self._progress_bars: dict[str, QProgressBar] = {}
        self._cancel_buttons: dict[str, QPushButton] = {}
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._busy = False
        self._connect_when_idle = False
        self._seeded_console = False
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)

        self._build()
        self._timer.start()
        self.refresh()

    # -- construction -----------------------------------------------------

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        heading = QHBoxLayout()
        heading.setSpacing(10)
        title = QLabel("Command Centre", self)
        title.setProperty("role", "display")
        heading.addWidget(title)
        heading.addWidget(MockBadge(self))
        heading.addStretch(1)
        outer.addLayout(heading)

        subtitle = QLabel(
            "Orion Workstation with the resident agent connected: objectives "
            "run through the permission gateway and the durable task engine.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        status_row = QHBoxLayout()
        status_row.setSpacing(16)
        agent_card, self._agent_pill, self._agent_detail = self._status_card("Resident Agent")
        model_card, self._model_pill, self._model_detail = self._status_card("Model Runtime")
        status_row.addWidget(agent_card, 1)
        status_row.addWidget(model_card, 1)
        outer.addLayout(status_row)

        middle = QHBoxLayout()
        middle.setSpacing(16)

        tasks_card = Card(
            "Active tasks",
            "Authoritative tasks from Orion Core; simulated until a real planner is connected.",
            self,
        )
        self._tasks_box = tasks_card.body_layout()
        middle.addWidget(tasks_card, 3)

        events_card = Card(
            "Recent events",
            "Newest first. Events are notifications; Core state is authoritative.",
            self,
        )
        self._events_box = events_card.body_layout()
        middle.addWidget(events_card, 2)

        outer.addLayout(middle, 1)

        composer_card = Card(
            "Objective",
            "Objectives run through the resident agent and durable task engine.",
            self,
        )
        self._composer = QPlainTextEdit(self)
        self._composer.setObjectName("Composer")
        self._composer.setPlaceholderText(
            "Describe the outcome you want. Execution is simulated until a real model is connected."
        )
        self._composer.setFixedHeight(84)
        self._composer.setTabChangesFocus(True)
        self._composer.textChanged.connect(self._sync_submit_state)
        composer_card.add_widget(self._composer)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._result_label = QLabel("", self)
        self._result_label.setProperty("role", "muted")
        self._result_label.setWordWrap(True)
        actions.addWidget(self._result_label, 1)

        self._submit = QPushButton("Submit objective", self)
        self._submit.setObjectName("Primary")
        self._submit.setEnabled(False)
        self._submit.clicked.connect(self._on_submit)
        actions.addWidget(self._submit, 0)
        composer_card.add_layout(actions)

        outer.addWidget(composer_card)

        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self._composer)
        shortcut.activated.connect(self._on_submit)

        self._sync_submit_state()

    def _status_card(self, label: str) -> tuple[Card, StatusPill, QLabel]:
        card = Card(label, None, self)
        row = QHBoxLayout()
        row.setSpacing(8)
        pill = StatusPill("MOCK", "mock", card)
        row.addWidget(pill)
        row.addStretch(1)
        card.add_layout(row)

        detail = QLabel("", card)
        detail.setProperty("role", "muted")
        detail.setWordWrap(True)
        card.add_widget(detail)
        return card, pill, detail

    # -- behaviour --------------------------------------------------------

    def _sync_submit_state(self) -> None:
        text = self._composer.toPlainText()
        self._submit.setEnabled(not self._busy and self._vm.can_submit(text))
        if len(text.strip()) > COMMAND_MAX_LENGTH:
            self._result_label.setText(
                f"Objective exceeds {COMMAND_MAX_LENGTH} characters; shorten it to submit."
            )

    def _on_submit(self) -> None:
        prepared = self._vm.prepare_submission(self._composer.toPlainText())
        if not isinstance(prepared, tuple):
            self._vm.record_result(prepared)
            self._result_label.setText(prepared.message)
            return
        text, request_id = prepared
        self._result_label.setText("Submitting objective…")
        self._submit.setEnabled(False)
        self._start_worker(
            "submit",
            lambda: self._vm.provider.submit_command(text, request_id),
        )

    def refresh(self) -> None:
        if self._busy:
            return
        self._start_worker("snapshot", self._vm.snapshot)

    def start_provider(self) -> None:
        """Connect to Core and load its first snapshot off the GUI thread."""
        if self._busy:
            self._connect_when_idle = True
            return
        self._connect_when_idle = False
        starter = getattr(self._vm.provider, "start", None)

        def _connect_and_snapshot():
            if callable(starter):
                starter()
            return self._vm.snapshot()

        self._start_worker("snapshot", _connect_and_snapshot)

    def _start_worker(self, operation: str, function: Callable[[], object]) -> None:
        if self._busy:
            return
        self._busy = True
        self._submit.setEnabled(False)
        for button in self._cancel_buttons.values():
            button.setEnabled(False)
        worker = _Worker(operation, function)
        worker.signals.completed.connect(self._worker_completed)
        worker.signals.failed.connect(self._worker_failed)
        self._pool.start(worker)

    def _worker_completed(self, operation: str, result: object) -> None:
        self._busy = False
        self._submit.setEnabled(self._vm.can_submit(self._composer.toPlainText()))
        if operation == "snapshot":
            snapshot = result
            self._apply_snapshot(snapshot)
            if self._connect_when_idle:
                self.start_provider()
            return
        if operation == "submit":
            self._vm.record_result(result)
            self._result_label.setText(result.message)
            if result.accepted:
                self._composer.clear()
            self._submit.setEnabled(self._vm.can_submit(self._composer.toPlainText()))
            self.refresh()
            return
        if operation.startswith("cancel:"):
            self._result_label.setText("Cancellation request sent; waiting for task confirmation.")
            self.refresh()

    def _worker_failed(self, operation: str, message: str) -> None:
        self._busy = False
        self._submit.setEnabled(self._vm.can_submit(self._composer.toPlainText()))
        prefix = "Core unavailable" if operation == "snapshot" else "Task operation failed"
        self._result_label.setText(f"{prefix}: {message}")
        if self._connect_when_idle:
            self.start_provider()

    def _apply_snapshot(self, snapshot) -> None:
        if not self._seeded_console and snapshot.events:
            self._vm.seed_events(snapshot)
            self._seeded_console = True
        self._apply_status(snapshot.agent, self._agent_pill, self._agent_detail)
        self._apply_status(snapshot.model, self._model_pill, self._model_detail)
        self._render_tasks(snapshot.tasks)
        self._render_events(snapshot.events)

    # -- rendering --------------------------------------------------------

    @staticmethod
    def _apply_status(status: ComponentStatus, pill: StatusPill, detail: QLabel) -> None:
        pill.setText(_PILL_TEXT[status.kind])
        pill.set_status_kind(status.kind)
        detail.setText(status.detail)

    def _render_tasks(self, tasks: tuple[TaskSummary, ...]) -> None:
        self._progress_bars.clear()
        self._cancel_buttons.clear()
        _clear_layout(self._tasks_box)
        if not tasks:
            empty = QLabel("No objectives yet. Submit one below to create a task.", self)
            empty.setProperty("role", "muted")
            empty.setWordWrap(True)
            self._tasks_box.addWidget(empty)
            self._tasks_box.addStretch(1)
            return

        for task in reversed(tasks):
            row = QWidget(self)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 2, 0, 2)
            row_layout.setSpacing(10)

            identifier = QLabel(task.task_id, row)
            identifier.setProperty("role", "mono")
            row_layout.addWidget(identifier)

            title = QLabel(task.title, row)
            title.setWordWrap(True)
            row_layout.addWidget(title, 1)

            state = task.state.value.upper()
            tone = {
                "COMPLETED": "operational",
                "RUNNING": "mock",
                "CREATED": "mock",
                "PLANNED": "mock",
                "AWAITING_APPROVAL": "warning",
                "REJECTED": "degraded",
                "CANCELLED": "degraded",
                "FAILED": "danger",
                "PARTIAL": "degraded",
                "PAUSED": "degraded",
            }.get(state, "unavailable")
            pill = StatusPill(state, tone, row)
            row_layout.addWidget(pill)

            progress = QProgressBar(row)
            progress.setObjectName(f"Progress-{task.task_id}")
            progress.setTextVisible(True)
            if task.progress_total:
                progress.setRange(0, task.progress_total)
                progress.setValue(task.progress_completed)
                progress.setFormat("%v/%m steps")
            elif task.state in {TaskState.CREATED, TaskState.RUNNING}:
                progress.setRange(0, 0)
                progress.setFormat("Planning…")
            else:
                progress.setRange(0, 1)
                progress.setValue(0)
                progress.setFormat("No steps")
            row_layout.addWidget(progress)
            self._progress_bars[task.task_id] = progress

            cancel = QPushButton("Cancel", row)
            cancel.setObjectName(f"Cancel-{task.task_id}")
            active = task.state.value in {
                "created", "planned", "running", "paused", "awaiting_approval"
            }
            uncertain = task.cancellation_status == "uncertain" or not task.recovery_safe
            requested = task.cancellation_status == "requested"
            cancel.setVisible(active or uncertain)
            cancel.setEnabled(active and not requested and not uncertain)
            if uncertain:
                cancel.setText("Outcome uncertain")
            elif requested:
                cancel.setText("Cancel requested")
            cancel.clicked.connect(
                lambda _checked=False, task_id=task.task_id: self._cancel(task_id)
            )
            row_layout.addWidget(cancel)
            self._cancel_buttons[task.task_id] = cancel

            self._tasks_box.addWidget(row)

            if task.state is TaskState.AWAITING_APPROVAL:
                for step in task.steps:
                    review_preview = step.get("review_preview", "")
                    preview_line = f"Review preview:\n{review_preview}\n" if review_preview else ""
                    review_input = step.get("input", {})
                    if step.get("capability_id") in {
                        "fs.create_text_file", "fs.replace_text_file"
                    } and isinstance(review_input, dict):
                        review_input = {
                            key: value for key, value in review_input.items()
                            if key != "content"
                        }
                    detail = QLabel(
                        f"Step {step.get('step_id', '')}: {step.get('capability_id', '')} "
                        f"({step.get('risk', 'unknown')} risk)\n"
                        + preview_line
                        + f"Inputs: {review_input}\n"
                        f"Expected: {step.get('expected_outcome', '')}\n"
                        f"Depends on: {', '.join(step.get('dependencies', ())) or 'nothing'}",
                        self,
                    )
                    detail.setTextFormat(Qt.TextFormat.PlainText)
                    detail.setWordWrap(True)
                    detail.setProperty("role", "muted")
                    self._tasks_box.addWidget(detail)
                controls = QHBoxLayout()
                approve = QPushButton("Approve & run", self)
                approve.setObjectName(f"Approve-{task.task_id}")
                approve.clicked.connect(
                    lambda _checked=False, task_id=task.task_id, digest=task.plan_hash:
                    self._approve(task_id, digest)
                )
                reject = QPushButton("Reject", self)
                reject.setObjectName(f"Reject-{task.task_id}")
                reject.clicked.connect(
                    lambda _checked=False, task_id=task.task_id: self._reject(task_id)
                )
                controls.addWidget(approve)
                controls.addWidget(reject)
                controls.addStretch(1)
                self._tasks_box.addLayout(controls)

            for step in task.steps:
                output = step.get("output")
                if output is not None:
                    result = QLabel(f"Result: {str(output)[:20_000]}", self)
                    result.setTextFormat(Qt.TextFormat.PlainText)
                    result.setWordWrap(True)
                    result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    self._tasks_box.addWidget(result)

            note = QLabel(task.note, self)
            note.setProperty("role", "muted")
            note.setWordWrap(True)
            self._tasks_box.addWidget(note)

        self._tasks_box.addStretch(1)

    def _render_events(self, events: tuple[EventRecord, ...]) -> None:
        _clear_layout(self._events_box)
        if not events:
            empty = QLabel("No events recorded.", self)
            empty.setProperty("role", "muted")
            self._events_box.addWidget(empty)
            self._events_box.addStretch(1)
            return

        for event in reversed(events[-6:]):
            row = QWidget(self)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 2, 0, 2)
            row_layout.setSpacing(8)

            stamp = QLabel(event.timestamp.astimezone().strftime("%H:%M:%S"), row)
            stamp.setProperty("role", "mono")
            row_layout.addWidget(stamp)

            source = QLabel(event.source, row)
            source.setProperty("role", "muted")
            source.setMinimumWidth(70)
            row_layout.addWidget(source)

            message = QLabel(event.message, row)
            message.setWordWrap(True)
            message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row_layout.addWidget(message, 1)

            self._events_box.addWidget(row)

        self._events_box.addStretch(1)

    def _cancel(self, task_id: str) -> None:
        self._result_label.setText("Sending cancellation request…")
        self._start_worker(
            f"cancel:{task_id}",
            lambda: self._vm.provider.cancel_task(task_id),
        )

    def _approve(self, task_id: str, plan_hash: str) -> None:
        self._result_label.setText("Approving the displayed plan and starting it…")
        self._start_worker(
            f"approve:{task_id}", lambda: self._vm.provider.approve_task(task_id, plan_hash)
        )

    def _reject(self, task_id: str) -> None:
        self._result_label.setText("Rejecting the proposed plan…")
        self._start_worker(f"reject:{task_id}", lambda: self._vm.provider.reject_task(task_id))

    # -- test helpers -----------------------------------------------------

    def composer(self) -> QPlainTextEdit:
        return self._composer

    def submit_button(self) -> QPushButton:
        return self._submit

    def result_text(self) -> str:
        return self._result_label.text()

    def cancel_button(self, task_id: str) -> QPushButton | None:
        return self._cancel_buttons.get(task_id)

    def progress_bar(self, task_id: str) -> QProgressBar | None:
        return self._progress_bars.get(task_id)
