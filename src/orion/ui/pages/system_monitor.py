"""System Monitor (Phase 15): real-time inventory and telemetry."""

from __future__ import annotations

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

        telemetry_card = Card("Telemetry", "Latest recorded telemetry snapshot.", self)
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
        inventory = self._vm.refresh()
        gpus = ", ".join(
            f"{gpu.name} [{gpu.vendor.value}] {gpu.memory_mb} MiB" for gpu in inventory.gpus
        )
        rows = {
            "operating system": inventory.os_version or "unknown",
            "architecture": inventory.os_arch,
            "cpu": inventory.cpu or "unknown",
            "ram": f"{inventory.ram_mb} MiB",
            "gpu(s)": gpus or "unknown",
            "python": inventory.python_version or "unknown",
        }
        for label, value in self._rows:
            value.setText(str(rows.get(label, "")))
        telemetry = self._vm.telemetry()
        latest = telemetry[-1] if telemetry else None
        if latest is not None:
            self._telemetry_lines[0].setText(f"{latest.vram_total_mb:.0f}")
            self._telemetry_lines[1].setText(f"{latest.vram_used_mb:.0f}")
            self._telemetry_lines[2].setText(f"{latest.ram_total_mb:.0f}")
            self._telemetry_lines[3].setText(f"{latest.ram_used_mb:.0f}")

        capability = self._vm.capability()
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
        self._matrix_list.clear()
        for row_item in self._capability_vm.rows():
            self._matrix_list.addItem(QListWidgetItem(row_item.display()))
