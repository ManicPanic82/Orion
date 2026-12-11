"""Command Centre task rendering: incremental reuse and lazy output details."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPushButton

from orion.mock.state_provider import MockStateProvider
from orion.state.models import TaskState, TaskSummary
from orion.ui.pages.command_centre import CommandCentrePage
from orion.ui.viewmodels.command_centre_vm import CommandCentreViewModel
from orion.ui.viewmodels.console_vm import ConsoleViewModel


def _page(qtbot) -> CommandCentrePage:
    page = CommandCentrePage(CommandCentreViewModel(MockStateProvider(), ConsoleViewModel()))
    qtbot.addWidget(page)
    # Let the deferred initial snapshot finish so no worker outlives the test.
    qtbot.waitUntil(lambda: page._last_render_key is not None, timeout=5_000)
    return page


def _task(task_id: str = "task-1", *, with_output: bool = True, **overrides) -> TaskSummary:
    steps = (
        (
            {
                "step_id": "s1",
                "capability_id": "files.list",
                "risk": "medium",
                "input": {"path": "."},
                "output": {"detail": "x" * 100},
            },
        )
        if with_output
        else ()
    )
    values = {
        "task_id": task_id,
        "title": "Objective title",
        "state": TaskState.COMPLETED,
        "steps": steps,
    }
    values.update(overrides)
    return TaskSummary(**values)


def test_unchanged_task_rows_are_reused(qtbot) -> None:
    page = _page(qtbot)
    task = _task("task-1")

    page._render_tasks((task,))
    first_bar = page.progress_bar("task-1")

    page._render_tasks((task,))
    assert page.progress_bar("task-1") is first_bar

    changed = _task("task-1", progress_completed=1, progress_total=2)
    page._render_tasks((changed,))
    assert page.progress_bar("task-1") is not first_bar


def test_output_details_are_built_only_when_expanded(qtbot) -> None:
    page = _page(qtbot)
    page._render_tasks((_task("task-1"),))

    toggle = page.findChild(QPushButton, "Details-task-1")
    assert toggle is not None
    assert not any(label.text().startswith("Result:") for label in page.findChildren(QLabel))

    toggle.click()

    assert any(label.text().startswith("Result:") for label in page.findChildren(QLabel))


def test_removed_tasks_are_discarded(qtbot) -> None:
    page = _page(qtbot)
    page._render_tasks((_task("task-1"), _task("task-2")))

    page._render_tasks((_task("task-2"),))

    assert page.cancel_button("task-1") is None
    assert page.cancel_button("task-2") is not None
