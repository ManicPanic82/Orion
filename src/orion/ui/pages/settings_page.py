"""Settings destination: storage facts, Core connection, lifecycle, login startup.

Only controls with real effects appear here: the login autostart toggle reflects
the registry rather than assuming it worked. Connection and persistence rows
report facts the running application actually knows; when no provider is supplied
or a provider does not report Core mode, nothing is presented as connected.
"""

from __future__ import annotations

import contextlib
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from orion import PHASE_LABEL, __version__
from orion.config.paths import app_data_dir
from orion.config.settings import SCHEMA_VERSION, Settings, SettingsError
from orion.config.store import SettingsStore
from orion.startup import StartupController, StartupStatus
from orion.ui.viewmodels.service_lookup import (
    VOICE_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)
from orion.ui.widgets.card import Card
from orion.ui.widgets.mock_badge import MockBadge

__all__ = ["SettingsPage"]


class _VoiceTestSignals(QObject):
    """Marshals a worker's test-voice result back onto the GUI thread."""

    finished = Signal(str)


def _provider_facts(provider: object | None) -> tuple[str, str, str, bool]:
    """Derive display facts from the injected provider, never from intentions.

    The provider is duck-typed because tests and remote clients share the same
    presentation contract. Missing attributes are reported as *not reported*,
    never as an operational state.
    """
    if provider is None:
        return (
            "No state provider reported; assistant state is unavailable.",
            "Not reported",
            "Not reported",
            True,
        )

    mode = getattr(provider, "mode", None)
    is_mock = getattr(provider, "is_mock", None)
    if mode == "embedded":
        connection = "Orion Core in this process (embedded); no network hop."
    elif mode == "remote":
        connection = "Orion Core client configured over the authenticated loopback API (remote)."
    else:
        connection = "Mock state provider — no Orion Core connection."
    mode_text = mode if mode in ("embedded", "remote") else "Not reported by this provider"

    if is_mock is True:
        inference = "Deterministic mock — no model inference; the assistant is not model-driven."
    elif is_mock is False:
        inference = "Provider reports real model inference."
    else:
        inference = "Not reported by this provider"
    # Preserve the mock marker unless the provider explicitly says it is real.
    show_mock_badge = is_mock is not False
    return connection, mode_text, inference, show_mock_badge


class SettingsPage(QWidget):
    """Read-only diagnostics plus the startup control."""

    def __init__(
        self,
        store: SettingsStore,
        settings: Settings,
        startup: StartupController | None = None,
        parent: QWidget | None = None,
        *,
        provider: object | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsPage")
        self._store = store
        self._settings = settings
        self._startup = startup
        self._provider = provider
        self._startup_checkbox: QCheckBox | None = None
        self._startup_note: QLabel | None = None
        self._startup_error: QLabel | None = None
        self._connection_status: QLabel | None = None
        self._connection_mode: QLabel | None = None
        self._inference_status: QLabel | None = None
        self._mock_badge: MockBadge | None = None
        self._voice_combo: QComboBox | None = None
        self._voice_status: QLabel | None = None
        self._hotkey_input: QLineEdit | None = None
        self._speed_input: QDoubleSpinBox | None = None
        self._test_voice_button: QPushButton | None = None
        self._voice_test_signals = _VoiceTestSignals(self)
        self._voice_test_signals.finished.connect(self._on_voice_test_finished)
        self._trainer_model: QLineEdit | None = None
        self._trainer_executable: QLineEdit | None = None
        self._trainer_output_root: QLineEdit | None = None
        self._trainer_status: QLabel | None = None
        self._save_trainer: QPushButton | None = None

        # The diagnostics cards exceed a small desktop window. A scroll area
        # keeps them at their natural height instead of letting Qt squash the
        # labels into unreadable slivers.
        self.setStyleSheet(
            "QScrollArea#SettingsScroll { background: transparent; border: none; } "
            "QWidget#SettingsScrollContent { background: transparent; }"
        )
        scroll = QScrollArea(self)
        scroll.setObjectName("SettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(scroll)
        content.setObjectName("SettingsScrollContent")
        scroll.setWidget(content)

        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)

        outer = QVBoxLayout(content)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Settings", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Interface preferences live in a versioned JSON document; assistant state "
            "lives in the Core SQLite database. The rows below report what this "
            "window is actually connected to, not planned functionality.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        connection, mode, inference, show_mock_badge = _provider_facts(provider)
        runtime = Card("Core and assistant", None, self)
        runtime.add_widget(
            self._value_row("Core connection", connection, runtime, value_name="CoreConnection")
        )
        runtime.add_widget(self._value_row("Core mode", mode, runtime, value_name="CoreMode"))
        runtime.add_widget(
            self._value_row("Inference", inference, runtime, value_name="InferenceStatus")
        )
        outer.addWidget(runtime)
        self._connection_status = runtime.findChild(QLabel, "CoreConnection")
        self._connection_mode = runtime.findChild(QLabel, "CoreMode")
        self._inference_status = runtime.findChild(QLabel, "InferenceStatus")

        storage = Card("Storage", None, self)
        storage.add_widget(
            self._value_row(
                "Settings file",
                f"Versioned JSON, schema {SCHEMA_VERSION} — {store.path}",
                storage,
            )
        )
        storage.add_widget(
            self._value_row(
                "Assistant state",
                "SQLite — tasks, memory, experiences, permissions, learning "
                f"(configured at {app_data_dir() / 'orion.db'})",
                storage,
            )
        )
        storage.add_widget(self._value_row("Data directory", str(app_data_dir()), storage))
        outer.addWidget(storage)

        lifecycle = Card("Window and lifecycle", None, self)
        lifecycle_body = QLabel(
            "Closing the window minimises Orion to the notification area, and the "
            "process keeps running. If Windows reports no notification area, closing "
            "exits instead, so Orion can never become unreachable. Quit from the tray "
            "menu, or press Ctrl+Q while the window is open. Launching Orion again "
            "always brings the window back.",
            lifecycle,
        )
        lifecycle_body.setWordWrap(True)
        lifecycle.add_widget(lifecycle_body)
        outer.addWidget(lifecycle)

        if provider is not None:
            voice_manager = service_from_services(
                services_from_provider(provider), VOICE_SERVICE_NAMES
            )
            if voice_manager is not None:
                outer.addWidget(self._build_voice_card(voice_manager))

        outer.addWidget(self._build_trainer_card())

        if startup is not None:
            outer.addWidget(self._build_startup_card(startup))

        about = Card("About", None, self)
        badge = MockBadge(about)
        badge.setVisible(show_mock_badge)
        about.add_header_widget(badge)
        self._mock_badge = badge
        about.add_widget(self._value_row("Version", __version__, about))
        about.add_widget(self._value_row("Stage", PHASE_LABEL, about))
        note_text = inference
        if show_mock_badge:
            note_text += (
                " Every simulated subsystem is labelled on its page; none is presented as real."
            )
        else:
            note_text += (
                " Optional subsystems report their own state on their pages; none is "
                "fabricated here."
            )
        note = QLabel(note_text, about)
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        about.add_widget(note)
        outer.addWidget(about)

        outer.addStretch(1)

    # -- voice ------------------------------------------------------------

    def _build_voice_card(self, voice_manager: object) -> Card:
        card = Card("Voice", None, self)

        row = QWidget(card)
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(2)
        name = QLabel("Text-to-speech voice", row)
        name.setProperty("role", "muted")
        row_layout.addWidget(name)

        lister = getattr(voice_manager, "available_tts_voices", None)
        voices = tuple(lister()) if callable(lister) else ()
        combo = QComboBox(row)
        combo.setObjectName("TtsVoiceCombo")
        if voices:
            combo.addItems(list(voices))
            current = self._settings.voice.tts_voice
            index = combo.findText(current)
            if index >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(False)
        else:
            combo.addItem(self._settings.voice.tts_voice)
            combo.setEnabled(False)
        combo.currentTextChanged.connect(lambda voice: self._on_voice_changed(voice_manager, voice))
        row_layout.addWidget(combo)
        card.add_widget(row)
        self._voice_combo = combo

        hotkey_row = QWidget(card)
        hotkey_layout = QVBoxLayout(hotkey_row)
        hotkey_layout.setContentsMargins(0, 0, 0, 0)
        hotkey_layout.setSpacing(2)
        hotkey_name = QLabel("Global push-to-talk hotkey (empty disables)", hotkey_row)
        hotkey_name.setProperty("role", "muted")
        hotkey_layout.addWidget(hotkey_name)
        hotkey = QLineEdit(hotkey_row)
        hotkey.setObjectName("PushToTalkHotkeyInput")
        hotkey.setPlaceholderText("ctrl+shift+space")
        hotkey.setText(self._settings.voice.push_to_talk_hotkey)
        hotkey.editingFinished.connect(lambda: self._on_hotkey_changed(voice_manager))
        hotkey_layout.addWidget(hotkey)
        card.add_widget(hotkey_row)
        self._hotkey_input = hotkey

        speed_row = QWidget(card)
        speed_layout = QVBoxLayout(speed_row)
        speed_layout.setContentsMargins(0, 0, 0, 0)
        speed_layout.setSpacing(2)
        speed_name = QLabel("Speaking speed", speed_row)
        speed_name.setProperty("role", "muted")
        speed_layout.addWidget(speed_name)
        speed = QDoubleSpinBox(speed_row)
        speed.setObjectName("TtsSpeedInput")
        speed.setRange(0.5, 2.0)
        speed.setSingleStep(0.05)
        speed.setDecimals(2)
        speed.setValue(float(self._settings.voice.tts_speed))
        speed.valueChanged.connect(lambda value: self._on_speed_changed(voice_manager, value))
        speed_layout.addWidget(speed)
        card.add_widget(speed_row)
        self._speed_input = speed

        test = QPushButton("Test voice", card)
        test.setObjectName("TestVoiceButton")
        test.clicked.connect(lambda: self._on_test_voice(voice_manager))
        card.add_widget(test)
        self._test_voice_button = test

        status = QLabel(
            f"{len(voices)} voices available." if voices else "No voice list is available.",
            card,
        )
        status.setObjectName("TtsVoiceStatus")
        status.setProperty("role", "muted")
        status.setWordWrap(True)
        card.add_widget(status)
        self._voice_status = status
        return card

    def _on_voice_changed(self, voice_manager: object, voice: str) -> None:
        if not voice:
            return
        self._settings.voice.tts_voice = voice
        try:
            self._store.save(self._settings)
        except SettingsError as exc:
            if self._voice_status is not None:
                self._voice_status.setText(f"Could not save the voice preference: {exc}")
            return
        applied = True
        setter = getattr(voice_manager, "set_tts_voice", None)
        if callable(setter):
            try:
                applied = bool(setter(voice))
            except Exception:
                applied = False
        if self._voice_status is not None:
            self._voice_status.setText(
                "Voice saved and applied."
                if applied
                else "Voice saved; it will apply to the next spoken reply."
            )

    def _on_hotkey_changed(self, voice_manager: object) -> None:
        if self._hotkey_input is None:
            return
        spec = self._hotkey_input.text().strip()
        self._settings.voice.push_to_talk_hotkey = spec
        try:
            self._store.save(self._settings)
        except SettingsError as exc:
            if self._voice_status is not None:
                self._voice_status.setText(f"Could not save the hotkey preference: {exc}")
            return
        if not spec:
            stopper = getattr(voice_manager, "stop_hotkey", None)
            if callable(stopper):
                with contextlib.suppress(Exception):
                    stopper()
            if self._voice_status is not None:
                self._voice_status.setText("Hotkey disabled.")
            return
        configure = getattr(voice_manager, "configure_hotkey", None)
        registered = False
        if callable(configure):
            try:
                registered = bool(configure(spec))
            except Exception:
                registered = False
        if self._voice_status is not None:
            self._voice_status.setText(
                "Hotkey saved and registered."
                if registered
                else "Hotkey saved, but it could not be registered (it may be in use)."
            )

    def _on_speed_changed(self, voice_manager: object, value: float) -> None:
        self._settings.voice.tts_speed = float(value)
        try:
            self._store.save(self._settings)
        except SettingsError as exc:
            if self._voice_status is not None:
                self._voice_status.setText(f"Could not save the speaking speed: {exc}")
            return
        setter = getattr(voice_manager, "set_tts_speed", None)
        applied = True
        if callable(setter):
            try:
                applied = bool(setter(float(value)))
            except Exception:
                applied = False
        if self._voice_status is not None:
            self._voice_status.setText(
                f"Speaking speed set to {float(value):.2f}x."
                if applied
                else "Speaking speed saved; it will apply to the next reply."
            )

    def _on_test_voice(self, voice_manager: object) -> None:
        speak = getattr(voice_manager, "speak", None)
        if not callable(speak):
            if self._voice_status is not None:
                self._voice_status.setText("No text-to-speech provider is available.")
            return
        if self._test_voice_button is not None:
            self._test_voice_button.setEnabled(False)
        if self._voice_status is not None:
            self._voice_status.setText("Speaking a test phrase…")
        signals = self._voice_test_signals

        def run() -> None:
            try:
                ok = bool(speak("Hello. I am Orion, and this is my voice."))
                message = "Test phrase finished." if ok else "The test phrase could not be spoken."
            except Exception as exc:
                message = f"The test phrase failed: {exc}"
            signals.finished.emit(message)

        threading.Thread(target=run, name="orion-voice-test", daemon=True).start()

    def _on_voice_test_finished(self, message: str) -> None:
        if self._test_voice_button is not None:
            self._test_voice_button.setEnabled(True)
        if self._voice_status is not None:
            self._voice_status.setText(message)

    # -- trainer ----------------------------------------------------------

    def _build_trainer_card(self) -> Card:
        card = Card(
            "Trainer",
            "Optional Unsloth CLI configuration for the embedded Orion Core.",
            self,
        )
        self._trainer_model = self._trainer_field(
            card,
            "Base model (Hugging Face id or local path)",
            "TrainerModelInput",
            self._settings.trainer.unsloth_model,
            "unsloth/Qwen2.5-0.5B-Instruct",
        )
        self._trainer_executable = self._trainer_field(
            card,
            "Unsloth executable (blank = auto-discover)",
            "TrainerExecutableInput",
            self._settings.trainer.unsloth_executable,
            r"C:\Users\<you>\.unsloth\studio\bin\unsloth.exe",
        )
        self._trainer_output_root = self._trainer_field(
            card,
            "Run output directory (blank = <data-dir>\\unsloth_runs)",
            "TrainerOutputInput",
            self._settings.trainer.unsloth_output_root,
            r"C:\OrionTraining\runs",
        )

        save = QPushButton("Save trainer configuration", card)
        save.setObjectName("SaveTrainerButton")
        save.clicked.connect(self._on_save_trainer)
        card.add_widget(save)
        self._save_trainer = save

        status = QLabel("", card)
        status.setObjectName("TrainerStatus")
        status.setProperty("role", "muted")
        status.setWordWrap(True)
        card.add_widget(status)
        self._trainer_status = status
        self._render_trainer_status()
        return card

    def _trainer_field(
        self,
        card: Card,
        label: str,
        object_name: str,
        value: str,
        placeholder: str,
    ) -> QLineEdit:
        row = QWidget(card)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        name = QLabel(label, row)
        name.setProperty("role", "muted")
        layout.addWidget(name)
        edit = QLineEdit(row)
        edit.setObjectName(object_name)
        edit.setText(value)
        edit.setPlaceholderText(placeholder)
        layout.addWidget(edit)
        card.add_widget(row)
        return edit

    def _render_trainer_status(self) -> None:
        if self._trainer_status is None:
            return
        configured = bool(self._settings.trainer.unsloth_model)
        self._trainer_status.setText(
            f"Trainer configured for {self._settings.trainer.unsloth_model}."
            if configured
            else "Trainer not configured; the learning page reports UNAVAILABLE."
        )

    def _on_save_trainer(self) -> None:
        self._settings.trainer.unsloth_model = (
            self._trainer_model.text().strip() if self._trainer_model is not None else ""
        )
        self._settings.trainer.unsloth_executable = (
            self._trainer_executable.text().strip() if self._trainer_executable is not None else ""
        )
        self._settings.trainer.unsloth_output_root = (
            self._trainer_output_root.text().strip()
            if self._trainer_output_root is not None
            else ""
        )
        try:
            self._store.save(self._settings)
        except SettingsError as exc:
            if self._trainer_status is not None:
                self._trainer_status.setText(f"Could not save the trainer configuration: {exc}")
            return
        if self._trainer_status is not None:
            self._trainer_status.setText(
                "Saved. Restart Orion to apply the trainer configuration."
                if self._settings.trainer.unsloth_model
                else "Saved. Trainer disabled (no base model configured)."
            )

    # -- startup ----------------------------------------------------------

    def _build_startup_card(self, startup: StartupController) -> Card:
        card = Card("Startup", None, self)

        checkbox = QCheckBox("Start Orion when I sign in", card)
        checkbox.setChecked(startup.status().desired)
        checkbox.toggled.connect(self._on_startup_toggled)
        card.add_widget(checkbox)
        self._startup_checkbox = checkbox

        command = QLabel(startup.registration.command, card)
        command.setProperty("role", "mono")
        command.setWordWrap(True)
        command.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.add_widget(command)

        note = QLabel("", card)
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        card.add_widget(note)
        self._startup_note = note

        error = QLabel("", card)
        error.setProperty("role", "muted")
        error.setProperty("tone", "danger")
        error.setWordWrap(True)
        error.setVisible(False)
        card.add_widget(error)
        self._startup_error = error

        self.refresh_startup()
        return card

    def _on_startup_toggled(self, checked: bool) -> None:
        if self._startup is None:
            return
        status = self._startup.set_enabled(checked)
        if status.desired != checked and self._startup_checkbox is not None:
            checkbox = self._startup_checkbox
            checkbox.blockSignals(True)
            checkbox.setChecked(status.desired)
            checkbox.blockSignals(False)
        self._render_startup(status)

    def refresh_startup(self) -> None:
        if self._startup is None:
            return
        self._render_startup(self._startup.status())

    def _render_startup(self, status: StartupStatus) -> None:
        if (
            self._startup_checkbox is not None
            and self._startup_checkbox.isChecked() != status.desired
        ):
            self._startup_checkbox.blockSignals(True)
            self._startup_checkbox.setChecked(status.desired)
            self._startup_checkbox.blockSignals(False)

        if self._startup_note is not None:
            self._startup_note.setText(status.note)

        if self._startup_error is not None:
            self._startup_error.setText(status.error or "")
            self._startup_error.setVisible(bool(status.error))

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _value_row(
        label: str, value: str, parent: QWidget, *, value_name: str | None = None
    ) -> QWidget:
        row = QWidget(parent)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        name = QLabel(label, row)
        name.setProperty("role", "muted")
        layout.addWidget(name)

        text = QLabel(value, row)
        if value_name is not None:
            text.setObjectName(value_name)
        text.setProperty("role", "mono")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        return row

    # -- test helpers -----------------------------------------------------

    def startup_checkbox(self) -> QCheckBox | None:
        return self._startup_checkbox

    def voice_combo(self) -> QComboBox | None:
        return self._voice_combo

    def hotkey_input(self) -> QLineEdit | None:
        return self._hotkey_input

    def speed_input(self) -> QDoubleSpinBox | None:
        return self._speed_input

    def test_voice_button(self) -> QPushButton | None:
        return self._test_voice_button

    def voice_status_text(self) -> str:
        return self._voice_status.text() if self._voice_status is not None else ""

    def trainer_inputs(self) -> tuple[QLineEdit | None, QLineEdit | None, QLineEdit | None]:
        return (self._trainer_model, self._trainer_executable, self._trainer_output_root)

    def trainer_status_text(self) -> str:
        return self._trainer_status.text() if self._trainer_status is not None else ""

    def save_trainer_button(self) -> QPushButton | None:
        return self._save_trainer

    def startup_note(self) -> str:
        return self._startup_note.text() if self._startup_note is not None else ""

    def connection_summary(self) -> str:
        """Visible Core/inference facts, for diagnostics and tests."""
        return "\n".join(
            label.text()
            for label in (self._connection_status, self._connection_mode, self._inference_status)
            if label is not None
        )

    def mock_badge_visible(self) -> bool:
        """Whether the MOCK marker is explicitly shown on this page."""
        return self._mock_badge is not None and not self._mock_badge.isHidden()
