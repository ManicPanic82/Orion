"""Qt tests for the Memory page (Phase 6).

Pages are constructed offscreen against a real ``MemoryManager`` over a
temporary SQLite store. Assertions cover honest availability, real reads and
writes, capture state and export; nothing treats an absent store as healthy.
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
)

from orion.config.settings import Settings
from orion.core.services import build_default_services
from orion.memory import MemoryManager, MemoryStore
from orion.mock.state_provider import MockStateProvider
from orion.navigation import destination
from orion.ui.main_window import MainWindow
from orion.ui.pages.memory import MemoryPage
from orion.ui.widgets.status_pill import StatusPill


def _manager(tmp_path: Path) -> MemoryManager:
    return MemoryManager(MemoryStore(tmp_path / "memory.db"))


def _pill(page: MemoryPage) -> StatusPill:
    pill = page.findChild(StatusPill)
    assert pill is not None
    return pill


def _items(page: MemoryPage, object_name: str) -> list[str]:
    widget = page.findChild(QListWidget, object_name)
    assert widget is not None, f"missing list {object_name}"
    return [widget.item(i).text() for i in range(widget.count())]


def _button(page: MemoryPage, object_name: str) -> QPushButton:
    button = page.findChild(QPushButton, object_name)
    assert button is not None, f"missing button {object_name}"
    return button


def _editor(page: MemoryPage, object_name: str) -> QPlainTextEdit:
    editor = page.findChild(QPlainTextEdit, object_name)
    assert editor is not None, f"missing editor {object_name}"
    return editor


def _select(page: MemoryPage, needle: str) -> None:
    """Select the memory list row whose text contains ``needle``."""
    widget = page.findChild(QListWidget, "MemoryList")
    assert widget is not None
    for index in range(widget.count()):
        if needle in widget.item(index).text():
            widget.setCurrentRow(index)
            return
    raise AssertionError(f"no memory row containing {needle!r}")


def _message(page: MemoryPage) -> str:
    label = page.findChild(QLabel, "ActionMessage")
    assert label is not None
    return label.text()


# -- availability ----------------------------------------------------------


def test_memory_page_without_store_is_honestly_unavailable(qtbot) -> None:
    page = MemoryPage()
    qtbot.addWidget(page)

    assert page.objectName() == "MemoryPage"
    assert _pill(page).text() == "UNAVAILABLE"
    assert _pill(page).tone() == "unavailable"
    assert "not connected" in "\n".join(_items(page, "MemoryList"))
    assert _button(page, "CreateMemoryButton").isEnabled() is False
    assert _button(page, "ExportMemoryButton").isEnabled() is False
    assert _button(page, "CaptureToggleButton").isEnabled() is False
    assert _button(page, "RefreshButton") is not None


def test_memory_page_reads_a_real_store(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory(
        "Orion targets Windows x64",
        category="decision",
        scope="project:orion",
        provenance="README.md",
    )
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    assert _pill(page).text() == "OPERATIONAL"
    assert _pill(page).tone() == "operational"
    rows = "\n".join(_items(page, "MemoryList"))
    assert "Orion targets Windows x64" in rows
    assert "scope=project:orion" in rows
    assert "provenance=README.md" in rows



def test_memory_page_discloses_active_retrieval_embedder(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    status = page.findChild(QLabel, "MemoryEmbeddingStatus")
    assert status is not None
    assert "hashed-ngram-v1" in status.text()
    assert "not a semantic model" in status.text()


def test_memory_page_accepts_a_provider_with_services(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("provider fact", scope="global")

    page = MemoryPage(_Provider(manager))
    qtbot.addWidget(page)

    assert _pill(page).text() == "OPERATIONAL"
    assert "provider fact" in "\n".join(_items(page, "MemoryList"))


class _Provider:
    """Minimal provider exposing a CoreServices-like ``services`` object."""

    def __init__(self, manager: MemoryManager) -> None:
        self.services = type("Services", (), {"memory_manager": manager})()


# -- writes ----------------------------------------------------------------


def test_memory_page_creates_and_lists_a_real_record(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    content = _editor(page, "NewMemoryContentEdit")
    content.setPlainText("Orion remembers this")
    _button(page, "CreateMemoryButton").click()

    assert "Orion remembers this" in "\n".join(_items(page, "MemoryList"))
    assert content.toPlainText() == ""
    assert _message(page).startswith("Created memory")
    assert len(manager.search("Orion remembers")) == 1


def test_memory_page_refuses_secret_like_content_without_echoing_it(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    _editor(page, "NewMemoryContentEdit").setPlainText("password: hunter2")
    _button(page, "CreateMemoryButton").click()

    message = _message(page)
    assert "not created" in message
    assert "hunter2" not in message
    assert manager.search("") == []


def test_memory_page_selects_and_saves_corrections(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    record = manager.create_memory("first draft", category="fact", scope="global")
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    page.findChild(QListWidget, "MemoryList").setCurrentRow(0)
    editor = _editor(page, "MemoryContentEdit")
    assert editor.toPlainText() == "first draft"
    assert _button(page, "SaveMemoryButton").isEnabled() is True

    editor.setPlainText("corrected fact")
    _button(page, "SaveMemoryButton").click()

    assert manager.get(record.memory_id).content == "corrected fact"
    assert "corrected fact" in "\n".join(_items(page, "MemoryList"))
    assert _message(page).startswith("Updated memory")


def test_memory_page_soft_delete_and_permanent_delete(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    first = manager.create_memory("soft target", scope="global")
    second = manager.create_memory("permanent target", scope="global")
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    _select(page, "soft target")
    _button(page, "DeleteMemoryButton").click()

    assert manager.get(first.memory_id).state.value == "deleted"
    remaining = "\n".join(_items(page, "MemoryList"))
    assert "soft target" not in remaining
    assert "permanent target" in remaining

    _select(page, "permanent target")
    page.confirm_permanent_delete = lambda: False
    _button(page, "PurgeMemoryButton").click()
    assert manager.get(second.memory_id) is not None

    _select(page, "permanent target")
    page.confirm_permanent_delete = lambda: True
    _button(page, "PurgeMemoryButton").click()
    assert manager.get(second.memory_id) is None
    assert _message(page).startswith("Permanently deleted memory")


def test_memory_page_capture_toggle_changes_state_and_pill(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    assert _pill(page).text() == "OPERATIONAL"

    _button(page, "CaptureToggleButton").click()
    assert manager.capture_enabled is False
    assert _pill(page).text() == "PAUSED"
    assert _pill(page).tone() == "degraded"
    assert _button(page, "CaptureToggleButton").text() == "Resume capture"

    _button(page, "CaptureToggleButton").click()
    assert manager.capture_enabled is True
    assert _pill(page).text() == "OPERATIONAL"


def test_memory_page_excludes_and_includes_a_scope(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    page = MemoryPage(manager)
    qtbot.addWidget(page)
    scope_input = page.findChild(QLineEdit, "ExcludedScopeInput")
    assert scope_input is not None

    scope_input.setText("private")
    _button(page, "ExcludeScopeButton").click()

    assert manager.excluded_scopes == {"private"}
    assert "private" in _message(page)
    assert page._vm.snapshot().excluded_scopes == ("private",)

    _button(page, "IncludeScopeButton").click()

    assert manager.excluded_scopes == set()
    assert _message(page).startswith("Scope 'private' included")
    assert page._vm.snapshot().excluded_scopes == ()


def test_memory_page_exports_to_the_path_the_user_chose(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("export me", scope="global")
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    destination = tmp_path / "exports" / "memory.json"
    page.choose_export_path = lambda: str(destination)
    _button(page, "ExportMemoryButton").click()

    assert destination.exists()
    payload = json.loads(destination.read_text(encoding="utf-8"))
    assert [item["content"] for item in payload] == ["export me"]
    assert _message(page).startswith("Exported 1 memories")


def test_memory_page_search_filters_the_list(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory("alpha fact", scope="global")
    manager.create_memory("beta fact", scope="global")
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    line = page.findChild(QLineEdit, "SearchInput")
    assert line is not None
    line.setText("alpha")
    line.returnPressed.emit()

    rows = "\n".join(_items(page, "MemoryList"))
    assert "alpha fact" in rows
    assert "beta fact" not in rows


# -- navigation ------------------------------------------------------------


def test_memory_destination_is_implemented() -> None:
    dest = destination("memory")

    assert dest.implemented is True
    assert dest.phase == "Phase 6"
    assert dest.label == "Memory"


def test_main_window_builds_the_memory_page_with_services(qtbot, store, data_dir: Path) -> None:
    provider = MockStateProvider()
    provider.services = build_default_services(db_path=data_dir / "orion.db")
    window = MainWindow(store, Settings(), provider=provider)
    qtbot.addWidget(window)

    assert isinstance(window.page("memory"), MemoryPage)
    assert _pill(window.page("memory")).text() in {"OPERATIONAL", "PAUSED"}


def test_main_window_memory_page_without_services_is_unavailable(qtbot, store) -> None:
    window = MainWindow(store, Settings(), provider=MockStateProvider())
    qtbot.addWidget(window)

    page = window.page("memory")
    assert page.objectName() == "UnavailablePage"

def test_auto_extracted_review_filter_and_consolidation(qtbot, tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.create_memory(
        "The workstation uses a GTX 1660 graphics card.", source="auto_chat"
    )
    manager.create_memory(
        "The workstation uses a GTX 1660 graphics card!", source="auto_chat"
    )
    manager.create_memory("Manual memory about coffee.")
    page = MemoryPage(manager)
    qtbot.addWidget(page)

    assert len(_items(page, "MemoryList")) == 3

    review_only = page.findChild(QCheckBox, "AutoExtractedOnly")
    assert review_only is not None
    review_only.setChecked(True)

    assert len(_items(page, "MemoryList")) == 2

    _button(page, "ConsolidateMemoriesButton").click()

    assert "Consolidated 1" in _message(page)
