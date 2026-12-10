"""Model Manager (Phase 3): model profiles and runtime state."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.models.llama_server import LlamaServerRuntime
from orion.models.manager import ModelManager
from orion.state.models import StatusKind
from orion.ui.viewmodels.model_manager_vm import ModelManagerViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["ModelManagerPage"]


class _ServerSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _ServerWorker(QRunnable):
    """Run a blocking server start/stop off the UI thread."""

    def __init__(self, operation: str, call: Callable[[], object]) -> None:
        super().__init__()
        self.operation = operation
        self.call = call
        self.signals = _ServerSignals()

    def run(self) -> None:
        try:
            self.signals.completed.emit(self.operation, self.call())
        except Exception as error:
            self.signals.failed.emit(self.operation, f"{type(error).__name__}: {error}")


class ModelManagerPage(QWidget):
    """Shows the Model Manager's runtime status and registered profiles."""

    def __init__(
        self,
        model_manager: ModelManager | None,
        parent: QWidget | None = None,
        llama_server: LlamaServerRuntime | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ModelManagerPage")
        self._vm = ModelManagerViewModel(model_manager or ModelManager())
        self._llama_server = llama_server
        self._server_pool = QThreadPool(self)
        self._server_pool.setMaxThreadCount(1)
        # At most one server operation runs at a time; keep its wrapper alive.
        self._server_worker: _ServerWorker | None = None
        self._server_pill: StatusPill | None = None
        self._server_detail: QLabel | None = None
        self._server_start: QPushButton | None = None
        self._server_stop: QPushButton | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Model Manager", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        status_card = Card("Runtime status", "Model Manager state and active profile.", self)
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._status_pill = StatusPill("DEGRADED", "degraded", status_card)
        status_row.addWidget(self._status_pill)
        status_row.addStretch(1)
        self._active_profile_label = QLabel("No profile active.", status_card)
        self._active_profile_label.setProperty("role", "muted")
        status_row.addWidget(self._active_profile_label, 1)
        status_card.add_layout(status_row)
        outer.addWidget(status_card)

        if llama_server is not None:
            server_card = Card(
                "Model server", "llama.cpp server process managed by Orion Core.", self
            )
            server_row = QHBoxLayout()
            server_row.setSpacing(8)
            self._server_pill = StatusPill("STOPPED", "unavailable", server_card)
            server_row.addWidget(self._server_pill)
            self._server_detail = QLabel("", server_card)
            self._server_detail.setProperty("role", "muted")
            self._server_detail.setWordWrap(True)
            server_row.addWidget(self._server_detail, 1)
            self._server_start = QPushButton("Start server", server_card)
            self._server_start.setObjectName("ModelServerStart")
            self._server_start.clicked.connect(self._start_server)
            server_row.addWidget(self._server_start)
            self._server_stop = QPushButton("Stop server", server_card)
            self._server_stop.setObjectName("ModelServerStop")
            self._server_stop.clicked.connect(self._stop_server)
            server_row.addWidget(self._server_stop)
            server_card.add_layout(server_row)
            outer.addWidget(server_card)

        profiles_card = Card(
            "Registered profiles", "Model profiles and their base/adapter configuration.", self
        )
        self._list = QListWidget(profiles_card)
        profiles_card.add_widget(self._list)
        outer.addWidget(profiles_card)

        button_row = QHBoxLayout()
        self._load_button = QPushButton("Load selected", self)
        self._load_button.clicked.connect(self._load_selected)
        button_row.addWidget(self._load_button)
        self._unload_button = QPushButton("Unload", self)
        self._unload_button.clicked.connect(self._unload)
        button_row.addWidget(self._unload_button)
        button_row.addStretch(1)
        outer.addLayout(button_row)

        self._last_error_label = QLabel("", self)
        self._last_error_label.setProperty("role", "muted")
        self._last_error_label.setWordWrap(True)
        outer.addWidget(self._last_error_label)

        self.refresh()

    def refresh(self) -> None:
        status = self._vm.status()
        kind = StatusKind.OPERATIONAL if self._vm.is_ready else StatusKind.DEGRADED
        text = status.state.value.upper()
        if status.is_mock:
            kind = StatusKind.MOCK
            text = f"{text} (mock)"
        self._status_pill.set_status_kind(kind)
        self._status_pill.setText(text)
        self._active_profile_label.setText(
            f"Active profile: {status.active_profile_id}"
            if status.active_profile_id
            else "No active profile"
        )
        self._last_error_label.setText(status.last_error or "")
        self._refresh_server()
        self._list.clear()
        for profile in self._vm.profiles():
            base = profile.base_model.identity or "<unnamed base model>"
            item = QListWidgetItem(
                f"{profile.profile_id or profile.name}\n"
                f"  Base: {base} · Adapter: {profile.adapter.requirement.value}"
                + (
                    f" · quantisation: {profile.quantisation}"
                    if profile.quantisation != "none"
                    else ""
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, profile.profile_id or profile.name)
            self._list.addItem(item)

    def _selected_profile_id(self) -> str | None:
        item = self._list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value is not None else None

    def _load_selected(self) -> None:
        profile_id = self._selected_profile_id()
        if not profile_id:
            self._last_error_label.setText("Select a profile first.")
            return
        try:
            self._vm.load_profile(profile_id)
            self._last_error_label.setText("")
        except Exception as exc:  # pragma: no cover - UI error path
            self._last_error_label.setText(str(exc))
        self.refresh()

    def _unload(self) -> None:
        try:
            self._vm.unload()
            self._last_error_label.setText("")
        except Exception as exc:  # pragma: no cover - UI error path
            self._last_error_label.setText(str(exc))
        self.refresh()

    # -- managed llama.cpp server ------------------------------------------

    def _refresh_server(self) -> None:
        if self._llama_server is None or self._server_pill is None:
            return
        status = self._llama_server.status()
        state = str(status.get("state", "unknown"))
        healthy = state in {"running", "external"}
        self._server_pill.set_status_kind(
            StatusKind.OPERATIONAL if healthy else StatusKind.DEGRADED
        )
        self._server_pill.setText(state.upper())
        parts = [f"Endpoint: {status.get('endpoint')}"]
        if status.get("pid"):
            parts.append(f"pid {status['pid']}")
        if status.get("adopted"):
            parts.append("adopted external server")
        if status.get("restarts"):
            parts.append(f"restarts {status['restarts']}")
        if status.get("auto_restart"):
            parts.append("auto-restart on")
        if status.get("last_error"):
            parts.append(str(status["last_error"]))
        self._server_detail.setText(" · ".join(parts))
        busy = self._server_worker is not None
        if self._server_start is not None:
            self._server_start.setEnabled(not busy and not status.get("owned"))
        if self._server_stop is not None:
            self._server_stop.setEnabled(
                not busy and bool(status.get("owned") or status.get("adopted"))
            )

    def _start_server(self) -> None:
        if self._llama_server is not None:
            self._run_server_operation("start", self._llama_server.start)

    def _stop_server(self) -> None:
        if self._llama_server is not None:
            self._run_server_operation("stop", self._llama_server.stop)

    def _run_server_operation(self, operation: str, call: Callable[[], object]) -> None:
        if self._server_worker is not None:
            return
        worker = _ServerWorker(operation, call)
        worker.signals.completed.connect(self._server_operation_done)
        worker.signals.failed.connect(self._server_operation_failed)
        self._server_worker = worker
        if self._server_detail is not None:
            self._server_detail.setText(f"{operation.capitalize()} in progress…")
        if self._server_start is not None:
            self._server_start.setEnabled(False)
        if self._server_stop is not None:
            self._server_stop.setEnabled(False)
        self._server_pool.start(worker)

    def _server_operation_done(self, _operation: str, _result: object) -> None:
        self._server_worker = None
        self._last_error_label.setText("")
        self.refresh()

    def _server_operation_failed(self, _operation: str, message: str) -> None:
        self._server_worker = None
        self._last_error_label.setText(message)
        self.refresh()
