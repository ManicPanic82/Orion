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
from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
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


#: Widget cost per task row is significant (measured ~3.5 ms/task, growing
#: superlinearly with word-wrapped labels), so the page renders the same window
#: Core publishes: the most recent tasks plus anything still active.
RENDERED_TASK_LIMIT = 50

_ACTIVE_TASK_STATES = frozenset(
    {
        TaskState.CREATED,
        TaskState.PLANNED,
        TaskState.AWAITING_APPROVAL,
        TaskState.RUNNING,
        TaskState.PAUSED,
    }
)


def bounded_tasks(tasks: tuple[TaskSummary, ...]) -> tuple[TaskSummary, ...]:
    """Most recent tasks plus every non-terminal one, in the original order."""
    recent = tasks[-RENDERED_TASK_LIMIT:]
    recent_ids = {task.task_id for task in recent}
    return tuple(
        task for task in tasks if task.task_id in recent_ids or task.state in _ACTIVE_TASK_STATES
    )


# -- main page ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _TaskEntry:
    """Widgets owned by one rendered task, reusable while the task is unchanged."""

    task: TaskSummary
    widgets: list[QWidget]
    progress: QProgressBar
    cancel: QPushButton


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
    # Startup progress is reported to the shell (status bar) from real Core
    # lifecycle state, never from a scripted animation.
    startup_status_changed = Signal(str)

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
        self._task_entries: dict[str, _TaskEntry] = {}
        self._empty_label: QLabel | None = None
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        # Keep QRunnable wrappers alive until the pool has started them; PySide
        # can otherwise garbage-collect the Python object before run() executes.
        self._workers: set[_Worker] = set()
        self._busy = False
        self._seeded_console = False
        self._last_render_key: tuple[AppSnapshot, str] | None = None
        self._start_in_flight = False
        self._last_startup_status = ""
        self._timer = QTimer(self)
        self._timer.setInterval(2000)  # bounded fallback only
        self._timer.timeout.connect(self.refresh)
        self._push_unsubscribe: Callable[[], None] | None = None
        self._core_event_received.connect(self._on_pushed_event)
        # Progress is polled from real lifecycle state while Core starts.
        self._startup_status_timer = QTimer(self)
        self._startup_status_timer.setInterval(250)
        self._startup_status_timer.timeout.connect(self._poll_startup_status)

        self._build()
        # Prefer real push events. Keep the bounded timer only when the provider
        # cannot subscribe (remote mode, test doubles, or a failed subscription).
        self._subscribe_push_events()
        if self._push_unsubscribe is None:
            self._timer.start()
        # Defer the first snapshot until construction is complete; starting a
        # QRunnable from inside __init__ can leave it unstarted under PySide6.
        QTimer.singleShot(0, self._initial_refresh)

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

    def _initial_refresh(self) -> None:
        """Load a snapshot once, unless the Core connection worker will do it."""
        if self._start_in_flight:
            return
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
        self._mock_badge = MockBadge(self)
        self._mock_badge.setObjectName("CommandMockBadge")
        heading.addWidget(self._mock_badge)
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
        tasks_card = Card(
            "Active Tasks",
            "Most recent 50 tasks plus anything active; older history stays in Orion Core",
            self,
        )
        self._tasks_box = tasks_card.body_layout()
        # The task list is unbounded content: a scroll area keeps its full
        # height-for-width from propagating into the page layout, which made
        # re-showing this page spend tens of seconds laying out every row.
        self._tasks_scroll = QScrollArea(self)
        self._tasks_scroll.setObjectName("TasksScroll")
        self._tasks_scroll.setWidgetResizable(True)
        self._tasks_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._tasks_scroll.setWidget(tasks_card)
        middle.addWidget(self._tasks_scroll, 3)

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
        pill = StatusPill("CHECKING", "degraded", card)
        pill.setObjectName(f"{label.replace(' ', '')}StatusPill")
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
        card = Card("Autonomy", "Permission Gateway autonomy mode", self)
        row = QHBoxLayout()
        row.setSpacing(8)
        pill = StatusPill("UNKNOWN", "unavailable", card)
        pill.setObjectName("AutonomyStatusPill")
        row.addWidget(pill)
        row.addStretch(1)
        card.add_layout(row)

        detail = QLabel("Unknown — autonomy mode could not be read.", self)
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
        # the displayed state is immediately authoritative. A disconnected or
        # stopped Core must surface as an error line, never as an exception in
        # the Qt event loop.
        try:
            snapshot = self._vm.snapshot()
        except Exception as error:  # noqa: BLE001 - provider boundary
            self._result_label.setText(f"Core unavailable: {type(error).__name__}: {error}")
            return
        # Rebuilding every task row for an unchanged snapshot is pure cost:
        # navigation and push bursts often deliver the state already rendered.
        # Autonomy is read live rather than carried in the snapshot, so it is
        # part of the key.
        render_key = (snapshot, self._autonomy_mode())
        if render_key == self._last_render_key:
            return
        self._last_render_key = render_key
        self._apply_snapshot(snapshot)

    def start_provider(self) -> None:
        """Connect to Core and load its first snapshot off the GUI thread."""
        if self._busy:
            self._connect_when_idle = True
            return
        self._connect_when_idle = False
        starter = getattr(self._vm.provider, "start", None)
        self._start_in_flight = True
        self._report_startup_status("Starting Orion Core…")
        self._startup_status_timer.start()

        def _connect_and_snapshot():
            if callable(starter):
                starter()
            return self._vm.snapshot()

        self._start_worker("snapshot", _connect_and_snapshot)

    def _report_startup_status(self, text: str) -> None:
        """Publish one startup phase; repeats are suppressed."""
        if text == self._last_startup_status:
            return
        self._last_startup_status = text
        self.startup_status_changed.emit(text)

    def _poll_startup_status(self) -> None:
        """Derive the phase from real Core/model state, never from a script."""
        if not self._start_in_flight:
            self._startup_status_timer.stop()
            return
        phase = "Starting Orion Core…"
        try:
            services = self._vm.provider.services
            core = getattr(self._vm.provider, "core", None)
            state_obj = services.model_manager.status.state
            model_state = str(getattr(state_obj, "value", state_obj)).lower()
            llama_server = getattr(services, "llama_server", None)
            server_state = ""
            if llama_server is not None:
                server_state = str(llama_server.status().get("state", "")).lower()
            if core is not None and str(core.state.value) == "starting":
                if server_state in {"starting", "stopping"}:
                    phase = "Starting the model server…"
                elif model_state == "loading":
                    phase = "Loading the resident model…"
                else:
                    phase = "Starting Orion Core services…"
        except Exception:  # noqa: BLE001 - progress must never break startup
            phase = "Starting Orion Core…"
        self._report_startup_status(phase)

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
            self._start_in_flight = False
            self._startup_status_timer.stop()
            self._report_startup_status("Orion Core ready")
            snapshot = result
            self._last_render_key = (snapshot, self._autonomy_mode())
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
        if operation == "snapshot":
            self._start_in_flight = False
            self._startup_status_timer.stop()
            self._report_startup_status(f"Orion Core unavailable: {message}")
        prefix = "Core unavailable" if operation == "snapshot" else "Task operation failed"
        self._result_label.setText(f"{prefix}: {message}")
        self.refresh()

    def _apply_snapshot(self, snapshot: AppSnapshot) -> None:
        """Apply a fresh snapshot to the UI, updating all displays."""
        # Agent status
        self._apply_status(snapshot.agent, self._agent_pill, self._agent_detail)

        # Model runtime status
        self._apply_status(snapshot.model, self._model_pill, self._model_detail)

        # Mock marker and autonomy come from authoritative state, never from a
        # hardcoded label: a real provider must not be marked MOCK, and the
        # autonomy shown must be the mode the gateway is actually enforcing.
        self._mock_badge.setVisible(snapshot.is_mock)
        self._apply_autonomy(self._autonomy_mode())

        # Renders tasks
        self._render_tasks(snapshot.tasks)

        # Renders events
        self._render_events(snapshot.events)

        # Console seed (first snapshot only)
        if not self._seeded_console and snapshot.events:
            self._seeded_console = True

    def _autonomy_mode(self) -> str:
        """Read the enforced autonomy mode from the provider when it exposes one."""
        reader = getattr(self._vm.provider, "autonomy_mode", None)
        if not callable(reader):
            return ""
        try:
            value = reader()
        except Exception:  # noqa: BLE001 - a dead provider is shown as unknown
            return ""
        return str(getattr(value, "value", value) or "").strip().lower()

    def _apply_autonomy(self, mode: str) -> None:
        descriptions = {
            "assist": (
                "Assist — Orion proposes work; every side effect waits for explicit approval."
            ),
            "supervised": (
                "Supervised — Orion may execute approved multi-step objectives, and the "
                "gateway still checks every side effect."
            ),
            "independent": (
                "Independent — Orion may act on low-risk permitted work; consequential "
                "actions still require approval."
            ),
            "restricted": (
                "Restricted — only explicitly granted work may run; everything else is denied."
            ),
            "simulated": (
                "Simulated provider — no Core permission gateway is connected; nothing here "
                "is enforced."
            ),
        }
        tones = {
            "assist": "operational",
            "supervised": "operational",
            "independent": "operational",
            "restricted": "operational",
            "simulated": "mock",
        }
        text = mode.upper() if mode else "UNKNOWN"
        tone = tones.get(mode, "unavailable")
        description = descriptions.get(mode, "Unknown — autonomy mode could not be read.")
        policy = self._autonomy_policy_display()
        if policy:
            description = f"{description}\nPolicy: {policy}"
        self._autonomy_pill.setText(text)
        self._autonomy_pill.set_tone(tone)
        self._autonomy_detail.setText(description)

    def _autonomy_policy_display(self) -> str:
        reader = getattr(self._vm.provider, "autonomy_policy_display", None)
        if not callable(reader):
            return ""
        try:
            return str(reader() or "")
        except Exception:  # noqa: BLE001 - a dead provider is shown as no policy
            return ""

    def _apply_status(self, status: ComponentStatus, pill: StatusPill, detail: QLabel) -> None:
        pill.set_text(status.label)
        pill.set_status_kind(status.kind)
        detail.setText(status.detail or "")

    def _render_tasks(self, tasks: tuple[TaskSummary, ...]) -> None:
        """Render the task window, rebuilding only tasks whose content changed.

        A snapshot that changes one task no longer re-creates (and re-shapes)
        every row: unchanged ``TaskSummary`` values keep their widgets.
        """
        tasks = bounded_tasks(tasks)
        self._progress_bars.clear()
        self._cancel_buttons.clear()
        desired = list(reversed(tasks))

        previous = self._task_entries
        entries: dict[str, _TaskEntry] = {}
        for task in desired:
            existing = previous.get(task.task_id)
            if existing is not None and existing.task == task:
                entries[task.task_id] = existing
            else:
                if existing is not None:
                    self._discard_task_entry(existing)
                entries[task.task_id] = self._build_task_entry(task)
        for task_id, entry in previous.items():
            if task_id not in entries:
                self._discard_task_entry(entry)
        self._task_entries = entries

        # Detach every item without touching the widgets we are keeping.
        while self._tasks_box.count():
            item = self._tasks_box.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None and widget is self._empty_label:
                widget.deleteLater()
                self._empty_label = None

        if not desired:
            empty = QLabel("No objectives yet. Submit one below to create a task.", self)
            empty.setProperty("role", "muted")
            empty.setWordWrap(True)
            self._tasks_box.addWidget(empty)
            self._empty_label = empty
            self._tasks_box.addStretch(1)
            return

        for task in desired:
            entry = entries[task.task_id]
            self._progress_bars[task.task_id] = entry.progress
            self._cancel_buttons[task.task_id] = entry.cancel
            for widget in entry.widgets:
                self._tasks_box.addWidget(widget)
        self._tasks_box.addStretch(1)

    def _build_task_entry(self, task: TaskSummary) -> _TaskEntry:
        """Create the widgets for one task, with heavy output details collapsed."""
        widgets: list[QWidget] = []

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
            "RUNNING": "operational",
            "CREATED": "degraded",
            "PLANNED": "degraded",
            "AWAITING_APPROVAL": "degraded",
            "REJECTED": "degraded",
            "CANCELLED": "degraded",
            "FAILED": "danger",
            "PARTIAL": "degraded",
            "PAUSED": "degraded",
            "SIMULATED": "mock",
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
            "simulated",
        }
        uncertain = task.cancellation_status == "uncertain" or not task.recovery_safe
        requested = task.cancellation_status == "requested"
        cancel.setVisible(active or uncertain)
        cancel.setEnabled(active and not requested and not uncertain)
        if uncertain:
            cancel.setText("Outcome uncertain")
        elif requested:
            cancel.setText("Cancel requested")
        cancel.clicked.connect(lambda _checked=False, task_id=task.task_id: self._cancel(task_id))
        row_layout.addWidget(cancel, 0)

        widgets.append(row)

        # Show step details for awaiting_approval tasks. These stay visible:
        # the preview informs the approval decision.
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
                widgets.append(detail)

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
                controls_host = QWidget(self)
                controls_host.setLayout(controls)
                widgets.append(controls_host)

        # Step output is the expensive part to lay out: build it on demand.
        output_steps = [step for step in task.steps if step.get("output") is not None]
        if output_steps:
            toggle = QPushButton(f"Show output ({len(output_steps)})", self)
            toggle.setCheckable(True)
            toggle.setObjectName(f"Details-{task.task_id}")
            container = QWidget(self)
            container_layout = QVBoxLayout(container)
            container_layout.setContentsMargins(0, 0, 0, 0)
            container.setVisible(False)
            built = False

            def _toggle_outputs(checked: bool) -> None:
                nonlocal built
                if checked and not built:
                    for step in output_steps:
                        result = QLabel(f"Result: {str(step.get('output'))[:20_000]}", container)
                        result.setTextFormat(Qt.TextFormat.PlainText)
                        result.setWordWrap(True)
                        result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                        container_layout.addWidget(result)
                    built = True
                container.setVisible(checked)
                toggle.setText(("Hide" if checked else "Show") + f" output ({len(output_steps)})")

            toggle.toggled.connect(_toggle_outputs)
            widgets.extend([toggle, container])

        # Task note
        note = QLabel(task.note, self)
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        widgets.append(note)
        return _TaskEntry(task, widgets, progress, cancel)

    def _discard_task_entry(self, entry: _TaskEntry) -> None:
        for widget in entry.widgets:
            widget.hide()
            widget.deleteLater()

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

    def autonomy_text(self) -> str:
        return self._autonomy_pill.text()

    def autonomy_tone(self) -> str:
        return self._autonomy_pill.tone()

    def autonomy_detail(self) -> str:
        return self._autonomy_detail.text()

    def mock_badge_visible(self) -> bool:
        """Whether the heading MOCK marker is explicitly shown."""
        return not self._mock_badge.isHidden()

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
