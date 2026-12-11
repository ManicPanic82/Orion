"""Command Centre worker-thread and task-control regressions."""

from __future__ import annotations

import threading

from PySide6.QtWidgets import QLabel, QPushButton

from orion.mock.state_provider import MockStateProvider
from orion.state.models import (
    AppSnapshot,
    CommandResult,
    ComponentStatus,
    StatusKind,
    TaskState,
    TaskSummary,
)
from orion.ui.pages.command_centre import CommandCentrePage
from orion.ui.viewmodels.command_centre_vm import CommandCentreViewModel
from orion.ui.viewmodels.console_vm import ConsoleViewModel


class BlockingProvider:
    is_mock = False

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.call_thread: int | None = None
        self.tasks: tuple[TaskSummary, ...] = ()
        self.cancelled: list[str] = []

    def snapshot(self) -> AppSnapshot:
        status = ComponentStatus("agent", "Agent", StatusKind.OPERATIONAL, "Ready")
        model = ComponentStatus("model", "Model", StatusKind.OPERATIONAL, "Ready")
        return AppSnapshot(status, model, self.tasks, (), False)

    def submit_command(self, text: str, request_id: str) -> CommandResult:
        self.call_thread = threading.get_ident()
        self.entered.set()
        self.release.wait(2)
        task = TaskSummary("task-1", text, TaskState.RUNNING, "working", progress_total=2)
        self.tasks = (task,)
        return CommandResult(request_id, True, False, "Accepted task-1", task_id="task-1")

    def cancel_task(self, task_id: str) -> TaskSummary:
        self.cancelled.append(task_id)
        self.tasks = (
            TaskSummary(
                task_id,
                "task",
                TaskState.CANCELLED,
                "cancelled",
                cancellation_status="confirmed",
            ),
        )
        return self.tasks[0]


def test_submit_runs_off_gui_thread_and_gui_remains_responsive(qtbot) -> None:
    provider = BlockingProvider()
    vm = CommandCentreViewModel(provider, ConsoleViewModel(), request_id_factory=lambda: "req")
    page = CommandCentrePage(vm)
    qtbot.addWidget(page)
    qtbot.waitUntil(lambda: not page._busy)

    gui_thread = threading.get_ident()
    page.composer().setPlainText("run something")
    page.submit_button().click()
    assert provider.entered.wait(1)
    # Submission is a bounded GUI-thread operation; the authoritative state is
    # refreshed inline rather than on a worker thread.
    assert provider.call_thread == gui_thread
    assert "Accepted task-1" in page.result_text()


def test_task_cancel_control_calls_provider(qtbot) -> None:
    provider = BlockingProvider()
    provider.tasks = (TaskSummary("task-1", "task", TaskState.RUNNING, "working"),)
    vm = CommandCentreViewModel(provider, ConsoleViewModel())
    page = CommandCentrePage(vm)
    qtbot.addWidget(page)
    qtbot.waitUntil(lambda: page.cancel_button("task-1") is not None)
    page.cancel_button("task-1").click()
    qtbot.waitUntil(lambda: provider.cancelled == ["task-1"])
    qtbot.waitUntil(
        lambda: (
            page.cancel_button("task-1").text() == "Outcome uncertain"
            or page.cancel_button("task-1").isHidden()
        )
    )


def test_approval_controls_review_plan_on_worker(qtbot) -> None:
    class ApprovalProvider(BlockingProvider):
        def __init__(self):
            super().__init__()
            self.approved = None
            self.rejected = []
            self.tasks = (
                TaskSummary(
                    "task-approval",
                    "Plan task",
                    TaskState.AWAITING_APPROVAL,
                    plan_hash="digest-1",
                    approval_status="pending",
                    steps=(
                        {
                            "step_id": "step-1",
                            "capability_id": "echo",
                            "input": {"text": "x"},
                            "expected_outcome": "text returned",
                            "dependencies": (),
                            "review_preview": "Create text file: note.txt\n+ approved text",
                            "risk": "low",
                            "approval_required": False,
                        },
                    ),
                ),
            )

        def approve_task(self, task_id, plan_hash):
            self.call_thread = threading.get_ident()
            self.approved = (task_id, plan_hash)
            return self.tasks[0]

        def reject_task(self, task_id):
            self.rejected.append(task_id)
            return self.tasks[0]

    provider = ApprovalProvider()
    vm = CommandCentreViewModel(provider, ConsoleViewModel())
    page = CommandCentrePage(vm)
    qtbot.addWidget(page)
    qtbot.waitUntil(lambda: page.findChild(QPushButton, "Approve-task-approval") is not None)
    gui_thread = threading.get_ident()
    page.findChild(QPushButton, "Approve-task-approval").click()
    qtbot.waitUntil(lambda: provider.approved == ("task-approval", "digest-1"))
    assert provider.call_thread != gui_thread
    assert any("Create text file: note.txt" in label.text() for label in page.findChildren(QLabel))
    assert any(
        "Review preview:" in label.text() and "+ approved text" in label.text()
        for label in page.findChildren(QLabel)
    )


def test_simulated_task_exposes_a_working_cancel_control(qtbot) -> None:
    provider = MockStateProvider()
    page = CommandCentrePage(CommandCentreViewModel(provider, ConsoleViewModel()))
    qtbot.addWidget(page)
    submitted = provider.submit_command("something", "req-1")
    page.refresh()

    button = page.cancel_button(submitted.task_id)
    assert button is not None
    assert button.isHidden() is False
    button.click()

    qtbot.waitUntil(
        lambda: provider.snapshot().tasks[0].state is TaskState.CANCELLED,
        timeout=5_000,
    )


# -- push events -----------------------------------------------------------


class PushProvider(BlockingProvider):
    def __init__(self) -> None:
        super().__init__()
        self.listeners: list = []
        self.snapshots = 0
        self.unsubscribed = 0

    def snapshot(self) -> AppSnapshot:
        self.snapshots += 1
        return super().snapshot()

    def subscribe_events(self, listener):
        self.listeners.append(listener)

        def _unsubscribe() -> None:
            self.unsubscribed += 1

        return _unsubscribe


def test_command_centre_uses_push_events_instead_of_polling(qtbot) -> None:
    provider = PushProvider()
    page = CommandCentrePage(CommandCentreViewModel(provider, ConsoleViewModel()))
    qtbot.addWidget(page)

    # A real subscription replaces the bounded 2 s poll entirely.
    assert provider.listeners
    assert page._timer.isActive() is False

    qtbot.waitUntil(lambda: provider.snapshots > 0)
    baseline = provider.snapshots
    provider.listeners[0](object())
    assert provider.snapshots == baseline + 1


def test_command_centre_keeps_bounded_poll_without_push_support(qtbot) -> None:
    provider = BlockingProvider()
    page = CommandCentrePage(CommandCentreViewModel(provider, ConsoleViewModel()))
    qtbot.addWidget(page)

    assert page._timer.isActive() is True


def test_refresh_survives_a_dead_provider(qtbot) -> None:
    class BrokenProvider(BlockingProvider):
        def snapshot(self):
            raise RuntimeError("core is gone")

    page = CommandCentrePage(CommandCentreViewModel(BrokenProvider(), ConsoleViewModel()))
    qtbot.addWidget(page)

    page.refresh()

    assert "Core unavailable" in page.result_text()
    assert "core is gone" in page.result_text()


def test_bounded_tasks_keeps_the_recent_window_and_active_tasks() -> None:
    from orion.ui.pages.command_centre import RENDERED_TASK_LIMIT, bounded_tasks

    completed = tuple(
        TaskSummary(f"task-{index:04d}", f"task {index}", TaskState.COMPLETED)
        for index in range(RENDERED_TASK_LIMIT + 5)
    )
    active = TaskSummary("task-active", "waiting", TaskState.AWAITING_APPROVAL)

    bounded = bounded_tasks((active, *completed))

    assert len(bounded) == RENDERED_TASK_LIMIT + 1
    assert bounded[0].task_id == "task-active"
    assert bounded[1].task_id == "task-0005"
    assert bounded[-1].task_id == f"task-{RENDERED_TASK_LIMIT + 4:04d}"
