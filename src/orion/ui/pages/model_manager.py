"""Model Manager (Phase 3): model profiles and runtime state."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.core.composition import routing_benchmark_is_fresh
from orion.models.llama_server import LlamaServerRuntime
from orion.models.manager import ModelManager
from orion.state.models import StatusKind
from orion.ui.viewmodels.model_manager_vm import ModelManagerViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["ModelManagerPage"]


class _Signals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _Worker(QRunnable):
    """Run a blocking model/server operation off the UI thread."""

    def __init__(self, operation: str, call: Callable[[], object]) -> None:
        super().__init__()
        self.operation = operation
        self.call = call
        self.signals = _Signals()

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
        *,
        conversation_manager: object | None = None,
        settings: Settings | None = None,
        settings_store: SettingsStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ModelManagerPage")
        self._vm = ModelManagerViewModel(model_manager or ModelManager())
        self._llama_server = llama_server
        self._conversation_manager = conversation_manager
        self._settings = settings
        self._settings_store = settings_store
        self._routing_checkbox: QCheckBox | None = None
        self._routing_status: QLabel | None = None
        if self._conversation_manager is not None and self._settings is not None:
            self._conversation_manager.routing_enabled = self._settings.ui.auto_model_routing
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        # At most one blocking operation (load, unload, server start/stop) at a
        # time; its wrapper is kept alive until the signal completes.
        self._worker: _Worker | None = None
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

        if self._conversation_manager is not None and self._settings is not None:
            routing_card = Card(
                "Automatic model routing",
                "Choose a model using task type and live per-device resource measurements. "
                "Only profiles with explicit routing metadata are considered.",
                self,
            )
            self._routing_checkbox = QCheckBox("Enable automatic model routing", routing_card)
            self._routing_checkbox.setObjectName("AutoModelRouting")
            self._routing_checkbox.setChecked(self._settings.ui.auto_model_routing)
            self._routing_checkbox.toggled.connect(self._set_auto_routing)
            routing_card.add_widget(self._routing_checkbox)
            self._routing_status = QLabel("", routing_card)
            self._routing_status.setObjectName("RoutingDecision")
            self._routing_status.setWordWrap(True)
            self._routing_status.setProperty("role", "muted")
            routing_card.add_widget(self._routing_status)
            outer.addWidget(routing_card)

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
        self._refresh_routing_status()
        self._refresh_server()
        self._list.clear()
        for profile in self._vm.profiles():
            base = profile.base_model.identity or "<unnamed base model>"
            metadata = getattr(profile, "metadata", {}) or {}
            routing = metadata.get("routing") if isinstance(metadata, dict) else None
            if not isinstance(routing, dict):
                routing_detail = "Routing: not configured"
            elif not routing_benchmark_is_fresh(routing):
                routing_detail = "Routing: benchmark evidence missing or stale"
            else:
                device = str(routing.get("device", "unknown")).upper()
                gpu = str(routing.get("gpu_uuid", "") or "not applicable")
                memory = routing.get("estimated_vram_mb", "unknown")
                routing_detail = (
                    f"Routing: benchmark-backed · {device} · GPU {gpu} · "
                    f"estimated VRAM {memory} MiB"
                )
            item = QListWidgetItem(
                f"{profile.profile_id or profile.name}\n"
                f"  Base: {base} · Adapter: {profile.adapter.requirement.value}"
                + (
                    f" · quantisation: {profile.quantisation}"
                    if profile.quantisation != "none"
                    else ""
                )
                + f"\n  {routing_detail}"
            )
            item.setData(Qt.ItemDataRole.UserRole, profile.profile_id or profile.name)
            self._list.addItem(item)

    def _set_auto_routing(self, enabled: bool) -> None:
        if self._settings is None or self._conversation_manager is None:
            return
        previous = self._settings.ui.auto_model_routing
        self._settings.ui.auto_model_routing = bool(enabled)
        try:
            if self._settings_store is not None:
                self._settings_store.save(self._settings)
            self._conversation_manager.routing_enabled = bool(enabled)
        except Exception as error:
            self._settings.ui.auto_model_routing = previous
            self._conversation_manager.routing_enabled = previous
            if self._routing_checkbox is not None:
                self._routing_checkbox.blockSignals(True)
                self._routing_checkbox.setChecked(previous)
                self._routing_checkbox.blockSignals(False)
            self._last_error_label.setText(f"Could not save routing preference: {error}")
        self._refresh_routing_status()

    def _refresh_routing_status(self) -> None:
        if self._routing_status is None:
            return
        enabled = bool(getattr(self._conversation_manager, "routing_enabled", False))
        manager = self._vm._manager
        decision = getattr(manager, "last_routing_decision", None)
        if not enabled:
            self._routing_status.setText("Automatic routing is off. The active model is retained.")
        elif decision is None:
            self._routing_status.setText(
                "Automatic routing is on. No routing decision has been recorded yet."
            )
        else:
            selected = decision.selected_profile_id or "no replacement"
            lines = [f"Last decision: {selected}. {decision.reason}"]
            for profile_id, reasons in decision.rejected.items():
                lines.append(f"{profile_id}: {'; '.join(reasons)}")
            self._routing_status.setText("\n".join(lines))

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
        # Model cold-loads can take minutes; never on the GUI thread.
        self._run(
            "load",
            lambda: self._vm.load_profile(profile_id),
            message="Loading model (a cold start can take minutes)…",
        )

    def _unload(self) -> None:
        self._run("unload", self._vm.unload, message="Unloading model…")

    def _run(self, operation: str, call: Callable[[], object], *, message: str = "") -> None:
        if self._worker is not None:
            return
        worker = _Worker(operation, call)
        worker.signals.completed.connect(self._operation_done)
        worker.signals.failed.connect(self._operation_failed)
        self._worker = worker
        self._last_error_label.setText(message or f"{operation} in progress…")
        self._sync_controls()
        self._pool.start(worker)

    def _operation_done(self, _operation: str, _result: object) -> None:
        self._worker = None
        self._last_error_label.setText("")
        self.refresh()

    def _operation_failed(self, _operation: str, message: str) -> None:
        self._worker = None
        self._last_error_label.setText(message)
        self.refresh()

    def _sync_controls(self) -> None:
        busy = self._worker is not None
        self._load_button.setEnabled(not busy)
        self._unload_button.setEnabled(not busy)
        if self._llama_server is not None:
            self._refresh_server()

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
        busy = self._worker is not None
        if self._server_start is not None:
            self._server_start.setEnabled(not busy and not status.get("owned"))
        if self._server_stop is not None:
            self._server_stop.setEnabled(
                not busy and bool(status.get("owned") or status.get("adopted"))
            )

    def _start_server(self) -> None:
        if self._llama_server is not None:
            self._run("start server", self._llama_server.start, message="Starting model server…")

    def _stop_server(self) -> None:
        if self._llama_server is not None:
            self._run("stop server", self._llama_server.stop, message="Stopping model server…")
