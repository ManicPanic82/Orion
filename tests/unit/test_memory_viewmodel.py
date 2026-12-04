"""Qt-free tests for the Memory page view model (Phase 6).

Every assertion is about state read from a real ``MemoryManager`` over a
temporary SQLite store, or about an explicitly unavailable state. No test
accepts an invented record, and no test lets secret-like content through.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from orion.memory import MemoryManager, MemoryStore
from orion.ui.viewmodels.memory_vm import MemoryViewModel


def _manager(tmp_path: Path) -> MemoryManager:
    return MemoryManager(MemoryStore(tmp_path / "memory.db"))


# -- availability ----------------------------------------------------------


def test_vm_without_manager_is_unavailable() -> None:
    vm = MemoryViewModel(None)
    snapshot = vm.snapshot()

    assert vm.is_connected is False
    assert snapshot.available is False
    assert "not connected" in snapshot.error
    assert snapshot.rows == ()
    assert snapshot.capture_enabled is False


def test_vm_writes_fail_clearly_without_a_store() -> None:
    vm = MemoryViewModel(None)

    assert vm.create("anything").startswith("Cannot create")
    assert vm.update("abc12345", content="x").startswith("Cannot update")
    assert vm.delete("abc12345").startswith("Cannot delete")
    assert vm.set_capture(True).startswith("Cannot change")
    assert vm.export_to("unused.json").startswith("Cannot export")


def test_vm_from_provider_without_memory_manager_is_unavailable() -> None:
    provider = SimpleNamespace(services=SimpleNamespace(task_manager=object()))

    assert MemoryViewModel.from_provider(provider).is_connected is False


def test_vm_from_provider_finds_memory_manager(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    provider = SimpleNamespace(services=SimpleNamespace(memory_manager=manager))

    vm = MemoryViewModel.from_provider(provider)

    assert vm.is_connected is True
    assert vm.snapshot().available is True


def test_vm_accepts_a_manager_directly(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("direct fact", scope="global")

    snapshot = MemoryViewModel(manager).snapshot()

    assert len(snapshot.rows) == 1
    assert snapshot.rows[0].content == "direct fact"


# -- reads -----------------------------------------------------------------


def test_vm_reads_real_records_with_provenance_and_scope(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory(
        "Orion uses SQLite",
        category="fact",
        scope="project:orion",
        provenance="docs/ARCHITECTURE.md",
    )
    manager.create_memory("prefers dark themes", category="preference", scope="global")

    snapshot = MemoryViewModel(manager).snapshot()

    assert snapshot.available is True
    assert snapshot.error == ""
    assert len(snapshot.rows) == 2
    rows = {row.scope: row for row in snapshot.rows}
    orion = rows["project:orion"]
    assert orion.category == "fact"
    assert orion.sensitivity == "normal"
    assert orion.confidence == 1.0
    text = orion.display()
    assert "provenance=docs/ARCHITECTURE.md" in text
    assert "scope=project:orion" in text
    assert "category=fact" in text


def test_vm_filters_by_query_category_and_scope(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("alpha fact", category="fact", scope="global")
    manager.create_memory("beta preference", category="preference", scope="project:a")
    vm = MemoryViewModel(manager)

    assert [row.content for row in vm.snapshot(query="alpha").rows] == ["alpha fact"]
    assert [row.content for row in vm.snapshot(category="preference").rows] == ["beta preference"]
    assert [row.content for row in vm.snapshot(scope="project:a").rows] == ["beta preference"]
    assert vm.snapshot(query="nothing-matches").rows == ()


def test_vm_excludes_superseded_unless_requested(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    old = manager.create_memory("old fact", scope="global")
    new = manager.create_memory("new fact", scope="global")
    manager.supersede(old.memory_id, new)
    vm = MemoryViewModel(manager)

    assert [row.content for row in vm.snapshot().rows] == ["new fact"]
    contents = [row.content for row in vm.snapshot(include_superseded=True).rows]
    assert set(contents) == {"old fact", "new fact"}


def test_vm_reports_excluded_scopes_and_capture_state(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.exclude_scope("private")
    manager.pause_capture()

    snapshot = MemoryViewModel(manager).snapshot()

    assert snapshot.excluded_scopes == ("private",)
    assert snapshot.capture_enabled is False


def test_vm_read_failure_is_reported_not_shown_as_empty_healthy(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.search = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("store locked"))

    snapshot = MemoryViewModel(manager).snapshot()

    assert snapshot.available is True
    assert "store locked" in snapshot.error
    assert snapshot.rows == ()


def test_vm_keeps_full_content_for_editing_but_bounds_the_row(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("x" * 1000, scope="global")

    row = MemoryViewModel(manager).snapshot().rows[0]

    assert row.content == "x" * 1000
    assert len(row.display()) < 700


# -- writes ----------------------------------------------------------------


def test_vm_create_persists_a_real_record(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    vm = MemoryViewModel(manager)

    message = vm.create(
        "  Orion targets Windows x64  ",
        category="decision",
        scope="project:orion",
        provenance="README.md",
    )

    assert message.startswith("Created memory")
    stored = manager.search("Windows")
    assert len(stored) == 1
    assert stored[0].content == "Orion targets Windows x64"
    assert stored[0].category.value == "decision"
    assert stored[0].scope == "project:orion"
    assert stored[0].provenance == "README.md"


def test_vm_create_refuses_empty_and_secret_like_content(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    vm = MemoryViewModel(manager)

    assert "content is empty" in vm.create("   ")
    message = vm.create("password: hunter2")
    assert "not created" in message
    assert "secret" in message
    assert "hunter2" not in message
    assert manager.search("") == []


def test_vm_update_writes_changes_and_rejects_empty_content(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    record = manager.create_memory("first draft", category="fact", scope="global")
    vm = MemoryViewModel(manager)

    message = vm.update(
        record.memory_id,
        content="corrected fact",
        category="preference",
        scope="project:b",
        provenance="user correction",
        sensitivity="sensitive",
    )

    assert message.startswith("Updated memory")
    stored = manager.get(record.memory_id)
    assert stored.content == "corrected fact"
    assert stored.category.value == "preference"
    assert stored.scope == "project:b"
    assert stored.provenance == "user correction"
    assert stored.sensitivity.value == "sensitive"

    assert "content is empty" in vm.update(record.memory_id, content="  ")
    assert vm.update(record.memory_id) == "No changes to save."


def test_vm_update_refuses_secret_like_content(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    record = manager.create_memory("safe fact", scope="global")

    message = MemoryViewModel(manager).update(record.memory_id, content="api_key: abcdef123456")

    assert "not updated" in message
    assert "secret" in message
    assert manager.get(record.memory_id).content == "safe fact"


def test_vm_soft_delete_hides_the_record_and_hard_delete_removes_it(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    first = manager.create_memory("delete me softly", scope="global")
    second = manager.create_memory("delete me permanently", scope="global")
    vm = MemoryViewModel(manager)

    assert vm.delete(first.memory_id).startswith("Deleted memory")
    assert manager.get(first.memory_id).state.value == "deleted"
    assert [row.memory_id for row in vm.snapshot().rows] == [second.memory_id]

    assert vm.delete(second.memory_id, hard=True).startswith("Permanently deleted memory")
    assert manager.get(second.memory_id) is None
    assert vm.snapshot().rows == ()


def test_vm_delete_of_unknown_id_says_nothing_was_deleted(tmp_path: Path) -> None:
    message = MemoryViewModel(_manager(tmp_path)).delete("does-not-exist")

    assert "not found" in message


def test_vm_capture_toggle_round_trips(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    vm = MemoryViewModel(manager)

    assert vm.set_capture(False) == "Memory capture paused."
    assert vm.snapshot().capture_enabled is False
    assert "paused" in vm.create("blocked while paused")

    assert vm.set_capture(True) == "Memory capture resumed."
    assert vm.create("allowed again").startswith("Created memory")


# -- export ----------------------------------------------------------------


def test_vm_export_writes_every_state_as_json(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    active = manager.create_memory("active fact", scope="global")
    deleted = manager.create_memory("deleted fact", scope="global")
    manager.delete(deleted.memory_id)
    destination = tmp_path / "exports" / "memory.json"

    message = MemoryViewModel(manager).export_to(destination)

    assert message.startswith("Exported 2 memories")
    payload = json.loads(destination.read_text(encoding="utf-8"))
    ids = {item["memory_id"] for item in payload}
    assert ids == {active.memory_id, deleted.memory_id}


def test_vm_export_failure_is_reported(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("fact", scope="global")

    message = MemoryViewModel(manager).export_to(tmp_path)

    assert message.startswith("Could not export memory")


# -- scope exclusion -------------------------------------------------------


def test_vm_exclude_and_include_scope_change_real_manager_state(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    vm = MemoryViewModel(manager)

    assert vm.exclude_scope("private").startswith("Scope 'private' excluded")
    assert "private" in manager.excluded_scopes
    assert vm.snapshot().excluded_scopes == ("private",)

    assert vm.include_scope("private").startswith("Scope 'private' included")
    assert "private" not in manager.excluded_scopes
    assert vm.snapshot().excluded_scopes == ()


def test_vm_scope_exclusion_rejects_empty_and_missing_manager(tmp_path: Path) -> None:
    vm = MemoryViewModel(_manager(tmp_path))

    assert vm.exclude_scope("  ") == "Enter a scope name."
    assert vm.include_scope("") == "Enter a scope name."
    assert MemoryViewModel(None).exclude_scope("private") == "No memory manager is connected."


def test_excluded_scope_persists_across_manager_instances(tmp_path: Path) -> None:
    db_path = tmp_path / "memory.db"
    settings = tmp_path / "memory_settings.json"
    first = MemoryManager(MemoryStore(db_path), settings_path=settings)
    first.exclude_scope("private")
    first.pause_capture()

    second = MemoryManager(MemoryStore(db_path), settings_path=settings)

    assert second.excluded_scopes == {"private"}
    assert second.capture_enabled is False
    payload = json.loads(settings.read_text(encoding="utf-8"))
    assert payload["excluded_scopes"] == ["private"]
    assert payload["capture_enabled"] is False


def test_corrupt_settings_fail_closed(tmp_path: Path) -> None:
    db_path = tmp_path / "memory.db"
    settings = tmp_path / "memory_settings.json"
    settings.write_text("{not json", encoding="utf-8")

    manager = MemoryManager(MemoryStore(db_path), settings_path=settings)

    assert manager.capture_enabled is False
    assert manager.excluded_scopes == set()
