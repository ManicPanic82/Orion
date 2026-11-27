"""Regression tests for import cycles between agent, tasks and Core.

A green full-suite run can hide an import-order-dependent cycle: pytest happens
to import Core first, while a real consumer importing the agent directly fails.
These tests use clean interpreters so the real import order is exercised.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_fresh_import(code: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    source = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = source + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_agent_imports_first_in_a_fresh_interpreter() -> None:
    result = _run_fresh_import("from orion.agent import ResidentAgent; print('ok')")
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_tasks_imports_first_in_a_fresh_interpreter() -> None:
    result = _run_fresh_import("from orion.tasks import TaskManager; print('ok')")
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_constructing_a_task_manager_in_a_fresh_interpreter() -> None:
    # The deferred EventStream import must resolve once Core has loaded.
    result = _run_fresh_import(
        "from orion.tasks import TaskManager; "
        "from orion.tasks.repository import InMemoryTaskRepository; "
        "TaskManager(repository=InMemoryTaskRepository()); print('ok')"
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
