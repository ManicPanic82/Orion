"""System Monitor (Phase 15): real-time inventory and telemetry."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.hardware.manager import HardwareManager
from orion.ui.viewmodels.capability_vm import CapabilityMatrixViewModel
from orion.ui.viewmodels.system_monitor_vm import SystemMonitorViewModel
from orion.ui.widgets.card import Card

__all__ = ["SystemMonitorPage"]


class _Signals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _Worker(QRunnable):
    """Run slow hardware collection off the GUI thread."""

    def __init__(self, name: str, call: Callable[[], object]) -> None:
        super().__init__()
        self.name = name
        self.call = call
        self.signals = _Signals()

    def run(self) -> None:
        try:
            result = self.call()
        except Exception as error:
            self._emit(self.signals.failed, self.name, f"{type(error).__name__}: {error}")
        else:
            self._emit(self.signals.completed, self.name, result)

    @staticmethod
    def _emit(signal, *args: object) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:
            # The page was destroyed while the collection was still running
            # (for example during application teardown); there is no receiver
            # left to update, so dropping the result is the correct outcome.
            return


class SystemMonitorPage(QWidget):
    """Shows the real hardware inventory from the Hardware Manager."""

    def __init__(
        self,
        hardware_manager: HardwareManager | None,
        parent: QWidget | None = None,
        services: object | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("SystemMonitorPage")
        self._vm = SystemMonitorViewModel(hardware_manager or HardwareManager())
        self._capability_vm = CapabilityMatrixViewModel(services)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._inventory_worker: _Worker | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("System Monitor", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        card = Card("Hardware Inventory", "Real measurements via PowerShell collection.", self)
        inventory_card_body = card.body_layout()
        self._rows: list[tuple[str, QLabel]] = []
        for row_label in ("Operating System", "Architecture", "CPU", "RAM", "GPU(s)", "Python"):
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(QLabel(f"{row_label}:", self))
            value = QLabel("", self)
            value.setProperty("role", "muted")
            value.setWordWrap(True)
            row.addWidget(value, 1)
            inventory_card_body.addLayout(row)
            self._rows.append((row_label.lower(), value))
        outer.addWidget(card)

        telemetry_card = Card(
            "Telemetry", "Latest measured RAM and per-device GPU memory usage.", self
        )
        self._telemetry_lines: list[QLabel] = []
        for row_label in (
            "VRAM total (MiB)",
            "VRAM used (MiB)",
            "RAM total (MiB)",
            "RAM used (MiB)",
        ):
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(QLabel(f"{row_label}:", self))
            value = QLabel("", self)
            value.setProperty("role", "muted")
            row.addWidget(value, 1)
            telemetry_card.add_layout(row)
            self._telemetry_lines.append(value)
        outer.addWidget(telemetry_card)

        forecast_card = Card(
            "Resource forecast",
            (
                "Short-horizon estimates from measured samples. "
                "Unknown means there is not enough telemetry."
            ),
            self,
        )
        self._forecast_label = QLabel("Waiting for measured resource samples.", forecast_card)
        self._forecast_label.setObjectName("ResourceForecastSummary")
        self._forecast_label.setProperty("role", "muted")
        self._forecast_label.setWordWrap(True)
        forecast_card.add_widget(self._forecast_label)
        outer.addWidget(forecast_card)

        capability_card = Card(
            "Capability validation",
            "Observations only. Presence is not compatibility or measured support.",
            self,
        )
        self._capability_label = QLabel("", capability_card)
        self._capability_label.setObjectName("CapabilitySummary")
        self._capability_label.setProperty("role", "muted")
        self._capability_label.setWordWrap(True)
        capability_card.add_widget(self._capability_label)
        outer.addWidget(capability_card)

        matrix_card = Card(
            "Capability matrix",
            "Actual wiring from Core; REAL, MOCK, UNAVAILABLE and deterministic states differ.",
            self,
        )
        self._matrix_list = QListWidget(matrix_card)
        self._matrix_list.setObjectName("CapabilityMatrix")
        matrix_card.add_widget(self._matrix_list)
        outer.addWidget(matrix_card)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("Secondary")
        self._refresh_button.clicked.connect(self.refresh)
        row.addWidget(self._refresh_button, 0)
        outer.addLayout(row)

        self.refresh()

    def refresh(self) -> None:
        """Refresh the fast matrix synchronously; collect hardware in a worker."""
        self._refresh_matrix()
        self._refresh_inventory()

    def _refresh_matrix(self) -> None:
        self._matrix_list.clear()
        for row_item in self._capability_vm.rows():
            self._matrix_list.addItem(QListWidgetItem(row_item.display()))

    def _refresh_inventory(self) -> None:
        # One collection at a time; the PowerShell query takes seconds.
        if self._inventory_worker is not None:
            return
        worker = _Worker("inventory", self._collect_hardware)
        worker.signals.completed.connect(self._inventory_ready)
        worker.signals.failed.connect(self._inventory_failed)
        self._inventory_worker = worker
        self._pool.start(worker)

    def _collect_hardware(self) -> tuple[object, object]:
        """Collect inventory once, then build the capability report from it.

        Both the PowerShell inventory query and the capability probe can take
        seconds; running them here keeps them off the GUI thread and reuses the
        cached inventory instead of querying the hardware twice.
        """
        inventory = self._vm.refresh()
        return inventory, self._vm.capability()

    def _render_capability(self, capability: object) -> None:
        validation = capability.validation
        modules = ", ".join(
            f"{name}={'yes' if present else 'no'}"
            for name, present in sorted(capability.modules.items())
        )
        self._capability_label.setText(
            f"Device discovery: {capability.backend.device_discovery}\n"
            f"Modules found: {modules or 'none checked'}\n"
            f"GTX 980 Maxwell: {validation.gtx_980_maxwell}; "
            f"GTX 1660 training: {validation.gtx_1660_training_connector}\n"
            f"Inference benchmarks: {validation.inference_benchmarks}; "
            f"Sustained operation: {validation.sustained_operation}\n"
            f"Probe: {capability.backend.reason[:200]}"
        )

    def _inventory_ready(self, _operation: str, result: object) -> None:
        self._inventory_worker = None
        inventory, capability = result
        self._render_capability(capability)
        gpus = ", ".join(
            f"{gpu.name} [{gpu.vendor.value}] {gpu.memory_mb} MiB"
            for gpu in getattr(inventory, "gpus", ())
        )
        rows = {
            "operating system": getattr(inventory, "os_version", "") or "unknown",
            "architecture": getattr(inventory, "os_arch", ""),
            "cpu": getattr(inventory, "cpu", "") or "unknown",
            "ram": f"{getattr(inventory, 'ram_mb', 0)} MiB",
            "gpu(s)": gpus or "unknown",
            "python": getattr(inventory, "python_version", "") or "unknown",
        }
        for label, value in self._rows:
            value.setText(str(rows.get(label, "")))
        telemetry = self._vm.telemetry()
        gpu_samples = [snapshot for snapshot in telemetry if snapshot.gpu is not None]
        ram_samples = [snapshot for snapshot in telemetry if snapshot.gpu is None]
        self._telemetry_lines[0].setText(
            "; ".join(
                f"{snapshot.gpu.name}: {snapshot.vram_total_mb:.0f}"
                for snapshot in gpu_samples
            ) or "unavailable"
        )
        self._telemetry_lines[1].setText(
            "; ".join(
                f"{snapshot.gpu.name}: {snapshot.vram_used_mb:.0f}"
                for snapshot in gpu_samples
            ) or "unavailable"
        )
        ram = ram_samples[-1] if ram_samples else (telemetry[-1] if telemetry else None)
        if ram is not None and ram.ram_total_mb > 0:
            self._telemetry_lines[2].setText(f"{ram.ram_total_mb:.0f}")
            self._telemetry_lines[3].setText(f"{ram.ram_used_mb:.0f}")
        else:
            self._telemetry_lines[2].setText("unavailable")
            self._telemetry_lines[3].setText("unavailable")

        forecast_rows = self._vm.forecasts()
        if forecast_rows:
            lines = []
            for name, forecast in forecast_rows:
                if forecast.status == "unknown":
                    detail = f"unknown ({forecast.samples_used} samples)"
                else:
                    details = []
                    if forecast.ram_headroom_mb is not None:
                        details.append(f"RAM headroom {forecast.ram_headroom_mb:.0f} MiB")
                    if forecast.vram_headroom_mb is not None:
                        details.append(f"VRAM headroom {forecast.vram_headroom_mb:.0f} MiB")
                    detail = (
                        f"{forecast.status.upper()} · {forecast.horizon_seconds:.0f}s · "
                        f"{forecast.samples_used} samples · " + ", ".join(details)
                    )
                lines.append(f"{name}: {detail}")
            self._forecast_label.setText("\n".join(lines))
        else:
            self._forecast_label.setText("Forecast unavailable: no telemetry provider.")

    def _inventory_failed(self, _operation: str, message: str) -> None:
        self._inventory_worker = None
        self._capability_label.setText(f"Hardware capability unavailable: {message[:200]}")
        self._forecast_label.setText("Forecast unavailable: hardware telemetry collection failed.")
        for label, value in self._rows:
            if label == "gpu(s)":
                value.setText(f"inventory failed: {message[:200]}")
