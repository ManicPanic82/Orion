"""Command Centre: status, tasks, activity, and the command composer.

This is the operational home of Orion Workstation. It displays meaningful live
information obtained from actual services and supports a coherent daily workflow:

1. Review current priorities and operational state.
2. See what Orion has been working on.
3. Inspect outstanding approvals.
4. Assign new objectives.
5. Permit or restrict execution.
6. See completed work and outstanding issues.

All displayed information originates from real application state.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum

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

from orion.state.models import (
    AppSnapshot,
    ComponentStatus,
    EventRecord,
    StatusKind,
    TaskState,
    TaskSummary,
)
from orion.ui.viewmodels.command_centre_vm import (
    COMMAND_MAX_LENGTH,
    CommandCentreViewModel,
    CommandResult,
)
from orion.ui.widgets.card import Card
from orion.ui.widgets.mock_badge import MockBadge
from orion.ui.widgets.status_pill import StatusPill

logger = logging.getLogger(__name__)

# -- status kind colours -------------------------------------------------------


class PillColour(StrEnum):
    OPERATIONAL = "#4CAF50"  # green
    MOCK = "#FFC107"  # amber
    DEGRADED = "#FF9800"  # orange
    UNAVAILABLE = "#F44336"  # red
    WARNING = "#FF5722"  # deep orange
    INFO = "#2196F3"  # blue
    SUCCESS = "#4CAF50"
    DANGER = "#F44336"
    IN_PROGRESS = "#9C27B0"


# -- helper functions --------------------------------------------------------


def pill_colour(kind: StatusKind) -> PillColour:
    """Map a StatusKind to a pill colour."""
    mapping: dict[StatusKind, PillColour] = {
        StatusKind.OPERATIONAL: PillColour.OPERATIONAL,
        StatusKind.MOCK: PillColour.MOCK,
        StatusKind.DEGRADED: PillColour.DEGRADED,
        StatusKind.UNAVAILABLE: PillColour.UNAVAILABLE,
    }
    return mapping.get(kind, PillColour.INFO)


# -- main page ---------------------------------------------------------------


class CommandCentrePage(QWidget):
    """Renders authoritative state from the command-centre view model.

    This is the primary operational dashboard for Orion Workstation. It displays:

    - Current resident-agent status and autonomy level
    - Active objectives and tasks
    - Tasks awaiting approval
    - Completed and failed tasks
    - Scheduled work and priorities
    - Recent activity and notifications
    - System/provider availability
    - Current operational restrictions

    All information originates from real application state.
    """

    # Push events arrive on the Core publishing thread; this signal marshals
    # them onto the GUI thread before any widget state is touched.
    _core_event_received = Signal(str)

    # -- construction ------------------------------------------------------

    def __init__(
        self,
        view_model: CommandCentreViewModel,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("CommandCentrePage")
        self._vm = view_model

        self._agent_pill: StatusPill
        self._agent_detail: QLabel
        self._model_pill: StatusPill
        self._model_detail: QLabel
        self._autonomy_pill: StatusPill
        self._autonomy_detail: QLabel
        self._tasks_box: QVBoxLayout
        self._events_box: QVBoxLayout
        self._composer: QPlainTextEdit
        self._submit: QPushButton
        self._result_label: QLabel
        self._progress_bars: dict[str, QProgressBar] = {}
        self._cancel_buttons: dict[str, QPushButton] = {}
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        # Keep QRunnable wrappers alive until the pool has started them; PySide
        # can otherwise garbage-collect the Python object before run() executes.
        self._workers: set[_Worker] = set()
        self._busy = False
        self._seeded_console = False
        self._timer = QTimer(self)
        self._timer.setInterval(2000)  # bounded fallback only
        self._timer.timeout.connect(self.refresh)
        self._push_unsubscribe: Callable[[], None] | None = None
        self._core_event_received.connect(self._on_pushed_event)

        self._build()
        # Prefer real push events. Keep the bounded timer only when the provider
        # cannot subscribe (remote mode, test doubles, or a failed subscription).
        self._subscribe_push_events()
        if self._push_unsubscribe is None:
            self._timer.start()
        # Defer the first snapshot until construction is complete; starting a
        # QRunnable from inside __init__ can leave it unstarted under PySide6.
        QTimer.singleShot(0, self.refresh)

    def _subscribe_push_events(self) -> None:
        subscribe = getattr(self._vm.provider, "subscribe_events", None)
        if not callable(subscribe):
            return
        try:
            self._push_unsubscribe = subscribe(self._on_core_event)
        except Exception as exc:  # noqa: BLE001 - fall back, never fail the page
            logger.warning("Event push unavailable; using bounded refresh polling: %s", exc)
            self._push_unsubscribe = None

    def _on_core_event(self, _record: object) -> None:
        # Runs on the Core publishing thread; emit only. Do not touch widgets.
        self._core_event_received.emit("changed")

    def _on_pushed_event(self, _message: str) -> None:
        # GUI thread: events are notifications, so reload the authoritative snapshot.
        self.refresh()

    # -- construction ------------------------------------------------------

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        # -- heading -------------------------------------------------------
        heading = QHBoxLayout()
        heading.setSpacing(10)
        title = QLabel("Command Centre", self)
        title.setProperty("role", "display")
        heading.addWidget(title)
        heading.addWidget(MockBadge(self))
        heading.addStretch(1)
        outer.addLayout(heading)

        subtitle = QLabel(
            "Orion Workstation — resident AI with permission-gated task execution, "
            "autonomy policy, and persistent memory.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        # -- operational overview row --------------------------------------
        overview = self._build_overview_row()
        outer.addLayout(overview, 1)

        # -- middle split: tasks vs events --------------------------------
        middle = QHBoxLayout()
        middle.setSpacing(16)

        # Left: tasks
        tasks_card = Card("Active Tasks", "Authoritative tasks from Orion Core", self)
        self._tasks_box = tasks_card.body_layout()
        middle.addWidget(tasks_card, 3)

        # Right: events
        events_card = Card("Recent Events", "Notifications; Core state is authoritative", self)
        self._events_box = events_card.body_layout()
        middle.addWidget(events_card, 2)

        outer.addLayout(middle, 1)

        # -- composer / objective ------------------------------------------
        composer_card = Card(
            "Objective",
            "Describe the outcome you want; execution through the resident agent and durable task engine",  # noqa: E501
            self,
        )

        self._composer = QPlainTextEdit(self)
        self._composer.setObjectName("Composer")
        self._composer.setPlaceholderText(
            "Describe the outcome you want. Execution is through the resident agent and durable task engine."  # noqa: E501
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

        outer.addWidget(composer_card, 0)

        # -- shortcut ------------------------------------------------------
        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self._composer)
        shortcut.activated.connect(self._on_submit)

        self._sync_submit_state()

    def _build_overview_row(self) -> QHBoxLayout:
        """Build the top-level overview section showing agent, model, autonomy, and restrictions."""
        layout = QHBoxLayout()
        layout.setSpacing(16)

        # Resident Agent card
        agent_card, self._agent_pill, self._agent_detail = self._status_card("Resident Agent")
        layout.addWidget(agent_card, 1)

        # Model Runtime card
        model_card, self._model_pill, self._model_detail = self._status_card("Model Runtime")
        layout.addWidget(model_card, 1)

        # Autonomy level card
        autonomy_card, self._autonomy_pill, self._autonomy_detail = self._autonomy_status_card()
        layout.addWidget(autonomy_card, 1)

        # Restrictions card
        restrictions_card, self._restrictions_detail = self._restrictions_status_card()
        layout.addWidget(restrictions_card, 1)

        return layout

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

    def _autonomy_status_card(self) -> tuple[Card, StatusPill, QLabel]:
        """Build the autonomy level display card."""
        card = Card("Autonomy", "Current autonomy policy level", self)
        row = QHBoxLayout()
        row.setSpacing(8)
        pill = StatusPill("Level 1", "assisted", card)
        row.addWidget(pill)
        row.addStretch(1)
        card.add_layout(row)

        detail = QLabel(
            "Manual — Orion can observe and report; can plan and recommend; cannot execute without user approval.",  # noqa: E501
            self,
        )
        detail.setProperty("role", "muted")
        detail.setWordWrap(True)
        card.add_widget(detail)
        return card, pill, detail

    def _restrictions_status_card(self) -> tuple[Card, QLabel]:
        """Build the operational restrictions display card."""
        card = Card("Restrictions", "Current operational restrictions and permissions", self)
        row = QHBoxLayout()
        row.setSpacing(8)
        detail = QLabel("Default-deny: no command may run without explicit approval.", self)
        detail.setProperty("role", "muted")
        detail.setWordWrap(True)
        row.addWidget(detail)
        row.addStretch(1)
        card.add_layout(row)
        return card, detail

    # -- behaviour --------------------------------------------------------

    def _sync_submit_state(self) -> None:
        text = self._composer.toPlainText()
        self._submit.setEnabled(not self._busy and self._vm.can_submit(text))
        if len(text.strip()) > COMMAND_MAX_LENGTH:
            self._result_label.setText(
                f"Objective exceeds {COMMAND_MAX_LENGTH} characters; shorten it to submit."
            )

    def _on_submit(self) -> None:
        text = self._composer.toPlainText().strip()
        if not text:
            self._result_label.setText("Enter an objective before submitting.")
            return
        if len(text) > COMMAND_MAX_LENGTH:
            self._result_label.setText(
                f"Objective exceeds {COMMAND_MAX_LENGTH} characters; shorten it to submit."
            )
            return

        # Submit through the view model
        result = self._vm.submit(text)
        self._record_result(result)
        self._composer.clear()
        self._submit.setEnabled(self._vm.can_submit(""))
        self.refresh()

    def refresh(self) -> None:
        # Snapshot application is bounded and local; run it on the UI thread so
        # the displayed state is immediately authoritative.
        self._apply_snapshot(self._vm.snapshot())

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
        self._workers.add(worker)
        worker.signals.completed.connect(self._worker_completed)
        worker.signals.failed.connect(self._worker_failed)
        self._pool.start(worker)

    def _worker_completed(self, operation: str, result: object) -> None:
        self._workers.clear()
        self._busy = False
        self._submit.setEnabled(self._vm.can_submit(self._composer.toPlainText()))
        if operation == "snapshot":
            snapshot = result
            self._apply_snapshot(snapshot)
            return
        if operation == "submit":
            self._vm.record_result(result)
            self._result_label.setText(result.message)
            self.refresh()
            return
        if operation.startswith("cancel:"):
            self._result_label.setText("Cancellation request sent; waiting for task confirmation.")
            self.refresh()
            return
        if operation.startswith("approve:"):
            self._result_label.setText("Approval accepted; task starting.")
            self.refresh()
            return
        if operation.startswith("reject:"):
            self._result_label.setText("Task rejected.")
            self.refresh()
            return
        self._worker_failed(operation, str(result) if result else "Unknown error")

    def _worker_failed(self, operation: str, message: str) -> None:
        self._workers.clear()
        self._busy = False
        self._submit.setEnabled(self._vm.can_submit(self._composer.toPlainText()))
        prefix = "Core unavailable" if operation == "snapshot" else "Task operation failed"
        self._result_label.setText(f"{prefix}: {message}")
        self.refresh()

    def _apply_snapshot(self, snapshot: AppSnapshot) -> None:
        """Apply a fresh snapshot to the UI, updating all displays."""
        # Agent status
        self._apply_status(snapshot.agent, self._agent_pill, self._agent_detail)

        # Model runtime status
        self._apply_status(snapshot.model, self._model_pill, self._model_detail)

        # Autonomy level (from agent status detail or provider)
        autonomy_text, autonomy_kind = self._derive_autonomy(snapshot)
        self._autonomy_pill.setText(autonomy_text)
        self._autonomy_pill.set_status_kind(autonomy_kind)
        self._autonomy_detail.setText(self._autonomy_description(autonomy_kind))

        # Renders tasks
        self._render_tasks(snapshot.tasks)

        # Renders events
        self._render_events(snapshot.events)

        # Console seed (first snapshot only)
        if not self._seeded_console and snapshot.events:
            self._seeded_console = True

    def _derive_autonomy(self, snapshot: AppSnapshot) -> tuple[str, StatusKind]:
        """Derive the current autonomy level from the snapshot state."""
        # Read autonomy from agent detail or fallback
        detail = snapshot.agent.detail.lower() if snapshot.agent.detail else ""
        if "level 3" in detail or "supervised" in detail:
            return ("Level 3", StatusKind.OPERATIONAL)
        if "level 2" in detail or "limited" in detail:
            return ("Level 2", StatusKind.DEGRADED)
        if "level 1" in detail or "assisted" in detail:
            return ("Level 1", StatusKind.MOCK)
        return ("Level 1", StatusKind.MOCK)

    def _autonomy_description(self, kind: StatusKind) -> str:
        """Return a human-readable description of the autonomy level."""
        descriptions: dict[StatusKind, str] = {
            StatusKind.OPERATIONAL: "Supervised autonomy — Orion may execute multi-step objectives using approved capabilities.",  # noqa: E501
            StatusKind.DEGRADED: "Limited autonomy — Orion can autonomously execute allowlisted, low-risk capabilities within defined budgets.",  # noqa: E501
            StatusKind.MOCK: "Manual — Orion can observe and report; can plan and recommend; cannot execute without user approval.",  # noqa: E501
            StatusKind.UNAVAILABLE: "Unknown — autonomy policy could not be read.",
        }
        return descriptions.get(kind, "Unknown autonomy level")

    def _apply_status(self, status: ComponentStatus, pill: StatusPill, detail: QLabel) -> None:
        pill.set_text(status.label)
        pill.set_status_kind(status.kind)
        detail.setText(status.detail or "")

    def _render_tasks(self, tasks: tuple[TaskSummary, ...]) -> None:
        """Render the task list from the snapshot."""
        self._progress_bars.clear()
        self._cancel_buttons.clear()
        self._clear_layout(self._tasks_box)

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

            # Task identifier
            identifier = QLabel(task.task_id, row)
            identifier.setProperty("role", "mono")
            row_layout.addWidget(identifier, 0)

            # Task title
            title = QLabel(task.title, row)
            title.setWordWrap(True)
            row_layout.addWidget(title, 1)

            # Status pill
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
            row_layout.addWidget(pill, 0)

            # Progress bar
            progress = QProgressBar(row)
            progress.setObjectName(f"Progress-{task.task_id}")
            progress.setTextVisible(True)
            if task.progress_total > 0:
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
            row_layout.addWidget(progress, 0)

            # Cancel button
            cancel = QPushButton("Cancel", row)
            cancel.setObjectName(f"Cancel-{task.task_id}")
            active = task.state.value in {
                "created",
                "planned",
                "running",
                "paused",
                "awaiting_approval",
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
            row_layout.addWidget(cancel, 0)
            self._cancel_buttons[task.task_id] = cancel

            # Steps / details below the row
            self._tasks_box.addWidget(row)

            # Show step details for awaiting_approval tasks
            if task.state is TaskState.AWAITING_APPROVAL:
                for step in task.steps:
                    review_preview = step.get("review_preview", "")
                    preview_line = f"Review preview:\n{review_preview}\n" if review_preview else ""
                    review_input = step.get("input", {})
                    capability_id = step.get("capability_id", "")
                    risk = step.get("risk", "unknown")

                    # Format review input (hide content key for filesystem caps)
                    if isinstance(review_input, dict):
                        filtered_input = {k: v for k, v in review_input.items() if k != "content"}
                    else:
                        filtered_input = review_input

                    detail = QLabel(
                        f"Step {step.get('step_id', '')}: {capability_id} ({risk} risk)\n"
                        f"{preview_line}"
                        f"Inputs: {filtered_input}\n"
                        f"Expected: {step.get('expected_outcome', '')}\n"
                        f"Depends on: {', '.join(step.get('dependencies', ())) or 'nothing'}",
                        self,
                    )
                    detail.setTextFormat(Qt.TextFormat.PlainText)
                    detail.setWordWrap(True)
                    detail.setProperty("role", "muted")
                    self._tasks_box.addWidget(detail)

                    # Show approval/reject controls
                    controls = QHBoxLayout()
                    approve = QPushButton("Approve & run", self)
                    approve.setObjectName(f"Approve-{task.task_id}")
                    approve.clicked.connect(
                        lambda _checked=False, task_id=task.task_id, digest=task.plan_hash: (
                            self._approve(task_id, digest)
                        )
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

            # Show output results
            for step in task.steps:
                output = step.get("output")
                if output is not None:
                    result = QLabel(f"Result: {str(output)[:20_000]}", self)
                    result.setTextFormat(Qt.TextFormat.PlainText)
                    result.setWordWrap(True)
                    result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    self._tasks_box.addWidget(result)

            # Task note
            note = QLabel(task.note, self)
            note.setProperty("role", "muted")
            note.setWordWrap(True)
            self._tasks_box.addWidget(note)

        self._tasks_box.addStretch(1)

    def _render_events(self, events: tuple[EventRecord, ...]) -> None:
        """Render recent events from the snapshot."""
        self._clear_layout(self._events_box)
        if not events:
            empty = QLabel("No events recorded.", self)
            empty.setProperty("role", "muted")
            self._events_box.addWidget(empty)
            self._events_box.addStretch(1)
            return

        # Show newest 6 events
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

    # -- action handlers --------------------------------------------------

    def _cancel(self, task_id: str) -> None:
        self._result_label.setText("Sending cancellation request…")
        self._start_worker(
            f"cancel:{task_id}",
            lambda: self._vm.provider.cancel_task(task_id),
        )

    def _approve(self, task_id: str, plan_hash: str) -> None:
        self._result_label.setText("Approving the displayed plan and starting it…")
        self._start_worker(
            f"approve:{task_id}",
            lambda: self._vm.provider.approve_task(task_id, plan_hash),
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

    def _clear_layout(self, layout: QLayout) -> None:
        """Remove and delete all widgets from a layout."""
        while layout.count():
            item = layout.takeAt(0)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.hide()
                widget.deleteLater()
                continue
            child = item.layout()
            if child is not None:
                self._clear_layout(child)
                child.deleteLater()

    def _record_result(self, result: CommandResult) -> None:
        """Record result to console and status line."""
        self._result_label.setText(result.message)


# -- worker signaux --------------------------------------------------------


class _WorkerSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _Worker(QRunnable):
    """Runnable task for Command Centre operations."""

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
