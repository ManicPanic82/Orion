"""Memory (Phase 6): inspect, correct, delete and export the user's memories.

The page is a client of the Core-owned ``MemoryManager``. It reads real records
from the SQLite memory store and performs user-initiated corrections; it never
fabricates a record and never reports an action before the manager returned.

Restore is deliberately absent: restoring a backup overwrites the live store
and belongs behind an explicit approval, not a single-click control.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from orion.ui.viewmodels.memory_vm import (
    CATEGORY_CHOICES,
    SENSITIVITY_CHOICES,
    MemoryRow,
    MemoryViewModel,
)
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["MemoryPage"]

_EMPTY_MEMORIES = "No memories match the current filter."


class MemoryPage(QWidget):
    """Inspect and correct the persistent memory store."""

    def __init__(
        self,
        provider: Any = None,
        view_model: MemoryViewModel | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("MemoryPage")
        self._vm = view_model or MemoryViewModel.from_provider(provider)
        self._rows: dict[str, MemoryRow] = {}
        self._selected = ""
        self._capture_enabled = False
        self._loading = False

        self.setStyleSheet(
            "QScrollArea#MemoryScroll { background: transparent; border: none; } "
            "QWidget#MemoryScrollContent { background: transparent; }"
        )
        scroll = QScrollArea(self)
        scroll.setObjectName("MemoryScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(scroll)
        content.setObjectName("MemoryScrollContent")
        scroll.setWidget(content)

        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)

        outer = QVBoxLayout(content)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Memory", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Persistent memories held by Orion Core, with their category, scope and "
            "provenance. Corrections and deletions here are real. Deleted memories are "
            "not listed, and export writes every stored state to the file you choose.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)
        outer.addLayout(self._build_controls())

        self._message = QLabel("", self)
        self._message.setObjectName("ActionMessage")
        self._message.setProperty("role", "muted")
        self._message.setWordWrap(True)
        self._message.setVisible(False)
        outer.addWidget(self._message)

        status_card = Card("Memory store", "Authoritative state from Orion Core.", self)
        self._status_pill = StatusPill("UNAVAILABLE", "unavailable", status_card)
        status_card.add_header_widget(self._status_pill)
        self._status_text = QLabel("", status_card)
        self._status_text.setProperty("role", "muted")
        self._status_text.setWordWrap(True)
        status_card.add_widget(self._status_text)
        self._embedding_status_text = QLabel("", status_card)
        self._embedding_status_text.setObjectName("MemoryEmbeddingStatus")
        self._embedding_status_text.setProperty("role", "muted")
        self._embedding_status_text.setWordWrap(True)
        status_card.add_widget(self._embedding_status_text)
        outer.addWidget(status_card)

        left = QVBoxLayout()
        left.setSpacing(16)
        left.addWidget(self._build_retrieve_card())
        left.addWidget(self._build_list_card(), 1)

        right = QVBoxLayout()
        right.setSpacing(16)
        right.addWidget(self._build_detail_card())
        right.addWidget(self._build_create_card())
        right.addStretch(1)

        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addLayout(left, 3)
        columns.addLayout(right, 2)
        outer.addLayout(columns)
        self.refresh()

    # -- construction ------------------------------------------------------

    def _build_retrieve_card(self) -> Card:
        card = Card("Retrieve", "Filter by text, category or scope.", self)
        row = QHBoxLayout()
        row.setSpacing(8)
        self._search_input = QLineEdit(card)
        self._search_input.setObjectName("SearchInput")
        self._search_input.setPlaceholderText("Search content, provenance or category")
        self._search_input.returnPressed.connect(self.refresh)
        row.addWidget(self._search_input, 1)

        self._category_filter = QComboBox(card)
        self._category_filter.setObjectName("CategoryFilter")
        self._category_filter.addItem("All categories", "")
        for category in CATEGORY_CHOICES:
            self._category_filter.addItem(category, category)
        self._category_filter.currentIndexChanged.connect(lambda _index: self.refresh())
        row.addWidget(self._category_filter, 0)

        self._search_button = QPushButton("Search", card)
        self._search_button.setObjectName("SearchButton")
        self._search_button.clicked.connect(self.refresh)
        row.addWidget(self._search_button, 0)
        card.add_layout(row)

        second = QHBoxLayout()
        second.setSpacing(8)
        self._scope_filter = QLineEdit(card)
        self._scope_filter.setObjectName("ScopeFilter")
        self._scope_filter.setPlaceholderText("Scope (exact match, optional)")
        self._scope_filter.returnPressed.connect(self.refresh)
        second.addWidget(self._scope_filter, 1)

        self._include_superseded = QCheckBox("Include superseded", card)
        self._include_superseded.setObjectName("IncludeSuperseded")
        self._include_superseded.toggled.connect(lambda _checked: self.refresh())
        second.addWidget(self._include_superseded, 0)
        card.add_layout(second)
        return card

    def _build_list_card(self) -> Card:
        card = Card("Memories", "Newest first; each row shows its scope and provenance.", self)
        self._list = QListWidget(card)
        self._list.setObjectName("MemoryList")
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setMinimumHeight(180)
        self._list.currentItemChanged.connect(self._on_selected)
        card.add_widget(self._list)
        return card

    def _build_detail_card(self) -> Card:
        card = Card("Selected memory", "Editing writes to the store immediately on Save.", self)
        self._content_edit = QPlainTextEdit(card)
        self._content_edit.setObjectName("MemoryContentEdit")
        self._content_edit.setPlaceholderText("Select a memory to inspect its content.")
        self._content_edit.setFixedHeight(84)
        card.add_widget(self._content_edit)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._category_edit = QComboBox(card)
        self._category_edit.setObjectName("MemoryCategoryEdit")
        self._category_edit.addItems(CATEGORY_CHOICES)
        row.addWidget(self._category_edit, 0)

        self._sensitivity_edit = QComboBox(card)
        self._sensitivity_edit.setObjectName("MemorySensitivityEdit")
        self._sensitivity_edit.addItems(SENSITIVITY_CHOICES)
        row.addWidget(self._sensitivity_edit, 0)

        self._scope_edit = QLineEdit(card)
        self._scope_edit.setObjectName("MemoryScopeEdit")
        self._scope_edit.setPlaceholderText("Scope")
        row.addWidget(self._scope_edit, 1)
        card.add_layout(row)

        self._provenance_edit = QLineEdit(card)
        self._provenance_edit.setObjectName("MemoryProvenanceEdit")
        self._provenance_edit.setPlaceholderText("Provenance (where this memory came from)")
        card.add_widget(self._provenance_edit)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._save_button = self._action_button("Save changes", "SaveMemoryButton", actions)
        self._delete_button = self._action_button("Delete", "DeleteMemoryButton", actions)
        self._purge_button = self._action_button("Delete permanently", "PurgeMemoryButton", actions)
        actions.addStretch(1)
        card.add_layout(actions)

        self._save_button.clicked.connect(self._on_save)
        self._delete_button.clicked.connect(self._on_delete)
        self._purge_button.clicked.connect(self._on_purge)
        return card

    def _build_create_card(self) -> Card:
        card = Card("Add a memory", "Content that looks like a secret is refused by Core.", self)
        self._create_button = QPushButton("Create memory", card)
        self._create_button.setObjectName("CreateMemoryButton")
        self._create_button.clicked.connect(self._on_create)
        card.add_header_widget(self._create_button)

        self._new_content = QPlainTextEdit(card)
        self._new_content.setObjectName("NewMemoryContentEdit")
        self._new_content.setPlaceholderText("What should Orion remember?")
        self._new_content.setFixedHeight(64)
        card.add_widget(self._new_content)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._new_category = QComboBox(card)
        self._new_category.setObjectName("NewMemoryCategory")
        self._new_category.addItems(CATEGORY_CHOICES)
        row.addWidget(self._new_category, 0)

        self._new_scope = QLineEdit(card)
        self._new_scope.setObjectName("NewMemoryScope")
        self._new_scope.setText("global")
        self._new_scope.setPlaceholderText("Scope")
        row.addWidget(self._new_scope, 1)

        self._new_provenance = QLineEdit(card)
        self._new_provenance.setObjectName("NewMemoryProvenance")
        self._new_provenance.setPlaceholderText("Provenance")
        row.addWidget(self._new_provenance, 1)

        card.add_layout(row)
        return card

    def _build_controls(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self._capture_button = QPushButton("Pause capture", self)
        self._capture_button.setObjectName("CaptureToggleButton")
        self._capture_button.clicked.connect(self._on_toggle_capture)
        row.addWidget(self._capture_button, 0)

        self._export_button = QPushButton("Export…", self)
        self._export_button.setObjectName("ExportMemoryButton")
        self._export_button.clicked.connect(self._on_export)
        row.addWidget(self._export_button, 0)

        self._scope_input = QLineEdit(self)
        self._scope_input.setObjectName("ExcludedScopeInput")
        self._scope_input.setPlaceholderText("Scope to exclude")
        self._scope_input.setMaximumWidth(180)
        row.addWidget(self._scope_input, 0)
        self._exclude_button = QPushButton("Exclude scope", self)
        self._exclude_button.setObjectName("ExcludeScopeButton")
        self._exclude_button.clicked.connect(self._on_exclude_scope)
        row.addWidget(self._exclude_button, 0)
        self._include_button = QPushButton("Include scope", self)
        self._include_button.setObjectName("IncludeScopeButton")
        self._include_button.clicked.connect(self._on_include_scope)
        row.addWidget(self._include_button, 0)

        row.addStretch(1)
        self._auto_only = QCheckBox("Auto-extracted only", self)
        self._auto_only.setObjectName("AutoExtractedOnly")
        self._auto_only.toggled.connect(lambda _checked: self.refresh())
        row.addWidget(self._auto_only, 0)

        self._consolidate_button = QPushButton("Consolidate duplicates", self)
        self._consolidate_button.setObjectName("ConsolidateMemoriesButton")
        self._consolidate_button.clicked.connect(self._on_consolidate)
        row.addWidget(self._consolidate_button, 0)

        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("RefreshButton")
        self._refresh_button.clicked.connect(self.refresh)
        row.addWidget(self._refresh_button, 0)
        return row

    @staticmethod
    def _action_button(text: str, object_name: str, layout: QHBoxLayout) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.setEnabled(False)
        layout.addWidget(button, 0)
        return button

    # -- display -----------------------------------------------------------

    def refresh(self) -> None:
        self._loading = True
        try:
            snapshot = self._vm.snapshot(
                query=self._search_input.text(),
                category=str(self._category_filter.currentData() or ""),
                scope=self._scope_filter.text(),
                include_superseded=self._include_superseded.isChecked(),
                auto_only=self._auto_only.isChecked(),
            )
            self._capture_enabled = snapshot.capture_enabled
            self._apply_status(snapshot)
            self._apply_embedding_status()
            self._rows = {row.memory_id: row for row in snapshot.rows}
            self._fill_list(snapshot.rows, snapshot.error, snapshot.available)
            self._restore_selection()
        finally:
            self._loading = False
        self._update_buttons()

    def _apply_embedding_status(self) -> None:
        status = self._vm.embedding_status
        provider = str(status.get("provider", "unknown"))
        available = bool(status.get("available", False))
        detail = f"Retrieval embedder: {provider}"
        if provider == "hashed-ngram-v1":
            detail += " (local lexical-fuzzy retrieval; not a semantic model)"
        elif provider.startswith("openai-compatible-local:"):
            detail += " (configured local embedding model)"
        if not available:
            detail += " · embedding unavailable; text search remains available"
        error = str(status.get("last_error", "")).strip()
        if error:
            detail += f" · Last error: {error[:240]}"
        self._embedding_status_text.setText(detail)

    def _apply_status(self, snapshot: Any) -> None:
        if not snapshot.available:
            self._status_pill.setText("UNAVAILABLE")
            self._status_pill.set_tone("unavailable")
            self._status_text.setText(snapshot.error)
            return
        if not snapshot.capture_enabled:
            self._status_pill.setText("PAUSED")
            self._status_pill.set_tone("degraded")
        else:
            self._status_pill.setText("OPERATIONAL")
            self._status_pill.set_tone("operational")
        detail = f"Capture: {'enabled' if snapshot.capture_enabled else 'paused'}"
        detail += f" · {len(snapshot.rows)} memories listed"
        scopes = ", ".join(snapshot.excluded_scopes) if snapshot.excluded_scopes else "none"
        detail += f" · Excluded scopes: {scopes}"
        if snapshot.error:
            detail += f" · {snapshot.error}"
        self._status_text.setText(detail)

    def _fill_list(self, rows: tuple[MemoryRow, ...], error: str, available: bool) -> None:
        self._list.clear()
        if not rows:
            text = error or (_EMPTY_MEMORIES if available else "Memory is unavailable.")
            self._list.addItem(QListWidgetItem(text))
            return
        for row in rows:
            item = QListWidgetItem(row.display())
            item.setData(Qt.ItemDataRole.UserRole, row.memory_id)
            self._list.addItem(item)

    def _restore_selection(self) -> None:
        for index in range(self._list.count()):
            item = self._list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == self._selected:
                self._list.setCurrentItem(item)
                return
        self._selected = ""
        self._list.clearSelection()
        self._clear_detail()

    def _clear_detail(self) -> None:
        self._content_edit.setPlainText("")
        self._scope_edit.setText("")
        self._provenance_edit.setText("")
        self._category_edit.setCurrentIndex(0)
        self._sensitivity_edit.setCurrentIndex(0)
        self._update_buttons()

    def _on_selected(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if self._loading:
            return
        self._selected = str(current.data(Qt.ItemDataRole.UserRole)) if current is not None else ""
        row = self._rows.get(self._selected)
        if row is None:
            self._clear_detail()
            return
        self._content_edit.setPlainText(row.content)
        self._category_edit.setCurrentText(row.category)
        self._sensitivity_edit.setCurrentText(row.sensitivity)
        self._scope_edit.setText(row.scope)
        self._provenance_edit.setText(row.provenance)
        self._update_buttons()

    def _update_buttons(self) -> None:
        connected = self._vm.is_connected
        has_selection = bool(self._selected) and self._selected in self._rows
        self._save_button.setEnabled(connected and has_selection)
        self._delete_button.setEnabled(connected and has_selection)
        self._purge_button.setEnabled(connected and has_selection)
        self._create_button.setEnabled(connected)
        self._export_button.setEnabled(connected)
        self._capture_button.setEnabled(connected)
        self._capture_button.setText(
            "Resume capture" if connected and not self._capture_enabled else "Pause capture"
        )

    # -- actions -----------------------------------------------------------

    def _apply(self, message: str) -> None:
        self._message.setText(message)
        self._message.setVisible(bool(message))
        self.refresh()

    def _on_save(self) -> None:
        if not self._selected:
            return
        self._apply(
            self._vm.update(
                self._selected,
                content=self._content_edit.toPlainText(),
                category=str(self._category_edit.currentText()),
                sensitivity=str(self._sensitivity_edit.currentText()),
                scope=self._scope_edit.text(),
                provenance=self._provenance_edit.text(),
            )
        )

    def _on_delete(self) -> None:
        if self._selected:
            self._apply(self._vm.delete(self._selected, hard=False))

    def _on_purge(self) -> None:
        if not self._selected:
            return
        if not self.confirm_permanent_delete():
            return
        self._apply(self._vm.delete(self._selected, hard=True))

    def _on_create(self) -> None:
        message = self._vm.create(
            self._new_content.toPlainText(),
            category=str(self._new_category.currentText()),
            scope=self._new_scope.text(),
            provenance=self._new_provenance.text(),
        )
        if message.startswith("Created memory"):
            self._new_content.setPlainText("")
            self._new_provenance.setText("")
        self._apply(message)

    def _on_toggle_capture(self) -> None:
        self._apply(self._vm.set_capture(not self._capture_enabled))

    def _on_exclude_scope(self) -> None:
        self._apply(self._vm.exclude_scope(self._scope_input.text()))

    def _on_include_scope(self) -> None:
        self._apply(self._vm.include_scope(self._scope_input.text()))

    def _on_consolidate(self) -> None:
        message = self._vm.consolidate()
        self.refresh()
        self._message.setText(message)
        self._message.setVisible(True)

    def _on_export(self) -> None:
        destination = self.choose_export_path()
        if not destination:
            return
        self._message.setText(self._vm.export_to(destination))
        self._message.setVisible(True)

    # -- user-interaction hooks (overridable in tests) ---------------------

    def choose_export_path(self) -> str:
        path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export memory",
            "orion-memory.json",
            "JSON files (*.json);;All files (*.*)",
        )
        return str(path)

    def confirm_permanent_delete(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Delete memory permanently")
        box.setText("Permanently delete this memory?")
        box.setInformativeText("This cannot be undone. Export first if you need a copy.")
        box.setStandardButtons(QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes
