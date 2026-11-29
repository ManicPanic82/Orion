"""Command Centre worker-thread and task-control regressions."""

from __future__ import annotations

import threading

from PySide6.QtWidgets import QLabel, QPushButton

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
    assert provider.call_thread != gui_thread

    timer_fired = threading.Event()
    from PySide6.QtCore import QTimer

    QTimer.singleShot(0, timer_fired.set)
    qtbot.waitUntil(timer_fired.is_set)
    assert page.submit_button().isEnabled() is False

    provider.release.set()
    qtbot.waitUntil(lambda: "Accepted task-1" in page.result_text())
    qtbot.waitUntil(lambda: page.progress_bar("task-1") is not None)
    assert page.progress_bar("task-1").maximum() == 2


def test_task_cancel_control_calls_provider(qtbot) -> None:
    provider = BlockingProvider()
    provider.tasks = (TaskSummary("task-1", "task", TaskState.RUNNING, "working"),)
    vm = CommandCentreViewModel(provider, ConsoleViewModel())
    page = CommandCentrePage(vm)
    qtbot.addWidget(page)
    qtbot.waitUntil(lambda: page.cancel_button("task-1") is not None)
    page.cancel_button("task-1").click()
    qtbot.waitUntil(lambda: provider.cancelled == ["task-1"])
    qtbot.waitUntil(lambda: page.cancel_button("task-1").text() == "Outcome uncertain" or
                     page.cancel_button("task-1").isHidden())


def test_approval_controls_review_plan_on_worker(qtbot) -> None:
    class ApprovalProvider(BlockingProvider):
        def __init__(self):
            super().__init__()
            self.approved = None
            self.rejected = []
            self.tasks = (
                TaskSummary(
                    "task-approval", "Plan task", TaskState.AWAITING_APPROVAL,
                    plan_hash="digest-1", approval_status="pending",
                    steps=({"step_id": "step-1", "capability_id": "echo", "input": {"text": "x"},
                            "expected_outcome": "text returned", "dependencies": (),
                            "review_preview": "Create text file: note.txt\n+ approved text",
                            "risk": "low", "approval_required": False},),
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
    assert any(
        "Create text file: note.txt" in label.text()
        for label in page.findChildren(QLabel)
    )
    assert any(
        "Review preview:" in label.text() and "+ approved text" in label.text()
        for label in page.findChildren(QLabel)
    )

