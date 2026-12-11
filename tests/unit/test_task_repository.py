"""Tests for the SQLite-backed task repository."""

from __future__ import annotations

from pathlib import Path

from orion.tasks import SQLiteTaskRepository, TaskManager
from orion.tasks.models import TaskState


def test_sqlite_repository_roundtrip(tmp_path: Path) -> None:
    repo = SQLiteTaskRepository(tmp_path / "tasks.db")
    tm = TaskManager(repository=repo)
    obj = tm.create_objective("obj")
    task = tm.create_task(obj, title="t")
    got = repo.get(task.task_id)
    assert got.task_id == task.task_id
    assert got.title == "t"
    assert got.state is TaskState.CREATED


def test_sqlite_repository_survives_restart(tmp_path: Path) -> None:
    db = tmp_path / "tasks.db"
    tm = TaskManager(repository=SQLiteTaskRepository(db))
    obj = tm.create_objective("obj")
    task = tm.create_task(obj, title="t")

    tm2 = TaskManager(repository=SQLiteTaskRepository(db))
    ids = {t.task_id for t in tm2.list_tasks()}
    assert task.task_id in ids
    assert tm2.get_task(task.task_id).title == "t"


def test_sqlite_repository_delete(tmp_path: Path) -> None:
    repo = SQLiteTaskRepository(tmp_path / "tasks.db")
    tm = TaskManager(repository=repo)
    task = tm.create_task(tm.create_objective("obj"), title="t")
    repo.delete(task.task_id)
    assert tm.list_tasks() == []


def test_request_id_deduplication_survives_restart(tmp_path: Path) -> None:
    db = tmp_path / "tasks.db"
    first_manager = TaskManager(repository=SQLiteTaskRepository(db))
    original = first_manager.create_task(
        first_manager.create_objective("original request"),
        title="original",
        request_id="client-request-42",
    )

    restarted_manager = TaskManager(repository=SQLiteTaskRepository(db))
    duplicate = restarted_manager.create_task(
        restarted_manager.create_objective("duplicate request"),
        title="duplicate",
        request_id="client-request-42",
    )
    assert duplicate.task_id == original.task_id
    assert duplicate.title == "original"
    assert len(restarted_manager.list_tasks()) == 1


def test_list_window_reads_recent_and_active_tasks_only(tmp_path: Path) -> None:
    """The window query must not parse the whole ledger as it grows."""
    from orion.tasks.models import Task

    repo = SQLiteTaskRepository(tmp_path / "tasks.db")
    for index in range(120):
        repo.save(
            Task(
                task_id=f"task-{index:04d}",
                state=TaskState.COMPLETED,
                created_at=f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}",
            )
        )
    repo.save(
        Task(
            task_id="task-active",
            state=TaskState.AWAITING_APPROVAL,
            created_at="2025-12-31T00:00:00",
        )
    )

    window = repo.list_window(limit=50, active_states=frozenset({TaskState.AWAITING_APPROVAL}))

    ids = [task.task_id for task in window]
    assert len(ids) == 51
    assert ids[0] == "task-active"
    assert ids[1] == "task-0070"
    assert ids[-1] == "task-0119"
    assert "task-0000" not in ids


def test_list_window_has_a_matching_state_index(tmp_path: Path) -> None:
    from orion.tasks.models import Task

    repo = SQLiteTaskRepository(tmp_path / "tasks.db")
    repo.save(Task(task_id="t1", state=TaskState.RUNNING))

    conn = repo._connect()  # noqa: SLF001 - query-plan assertion
    try:
        plan = " ".join(
            str(row[3])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT task_id FROM tasks "
                "WHERE json_extract(task_json, '$.state') IN ('running')"
            )
        )
    finally:
        conn.close()
    assert "idx_tasks_state" in plan
