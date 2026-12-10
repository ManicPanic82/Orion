"""Persistent, streaming Resident AI conversation surface."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from orion.state.models import ComponentStatus, StatusKind
from orion.ui.viewmodels.resident_ai_vm import ResidentAIViewModel
from orion.ui.viewmodels.resident_ai_voice_vm import ResidentAIVoiceViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["ResidentAIChatPage"]


class _Signals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)
    delta = Signal(str)


class _Worker(QRunnable):
    def __init__(self, name: str, call: Callable[[], object]) -> None:
        super().__init__()
        self.name = name
        self.call = call
        self.signals = _Signals()

    def run(self) -> None:
        try:
            self.signals.completed.emit(self.name, self.call())
        except Exception as error:
            self.signals.failed.emit(self.name, f"{type(error).__name__}: {error}")


class ResidentAIChatPage(QWidget):
    """All model and Core calls run on workers; streamed deltas return via Qt signals."""

    def __init__(
        self,
        view_model: ResidentAIViewModel,
        parent: QWidget | None = None,
        *,
        voice: ResidentAIVoiceViewModel | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ResidentAIChatPage")
        self._vm = view_model
        self._voice = voice or ResidentAIVoiceViewModel()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._generation_active = False
        self._loading = False
        self._model_ready = False
        self._active_delta = None
        self._last_user_text = ""
        self._status_timer = QTimer(self)
        # Core pushes events; this is only a slow fallback while the page is
        # visible (it performs a localhost health request on each tick).
        self._status_timer.setInterval(30_000)
        self._status_timer.timeout.connect(self._refresh_status)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Resident AI", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        status_card = Card(
            "Local model", "Conversation inference stays on the configured local endpoint.", self
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self._status_pill = StatusPill("CHECKING", "degraded", status_card)
        row.addWidget(self._status_pill)
        self._model_detail = QLabel("Checking model endpoint…", status_card)
        self._model_detail.setProperty("role", "muted")
        self._model_detail.setWordWrap(True)
        row.addWidget(self._model_detail, 1)
        status_card.add_layout(row)
        outer.addWidget(status_card)

        history_card = Card(
            "Conversation", "Saved in Orion Core and restored when you return.", self
        )
        history_row = QHBoxLayout()
        self._conversation_picker = QComboBox(self)
        self._conversation_picker.setObjectName("ConversationPicker")
        self._conversation_picker.currentIndexChanged.connect(self._select_conversation)
        history_row.addWidget(self._conversation_picker, 1)
        self._new_conversation = QPushButton("New conversation", self)
        self._new_conversation.clicked.connect(self._new_chat)
        history_row.addWidget(self._new_conversation)
        history_card.add_layout(history_row)
        self._log = QTextEdit(history_card)
        self._log.setReadOnly(True)
        self._log.setPlaceholderText("Start a conversation when a model is connected.")
        self._log.setObjectName("ChatLog")
        history_card.add_widget(self._log)
        outer.addWidget(history_card, 1)

        self._error_label = QLabel("", self)
        self._error_label.setProperty("role", "muted")
        self._error_label.setWordWrap(True)
        outer.addWidget(self._error_label)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self._input = QLineEdit(self)
        self._input.setObjectName("ChatInput")
        self._input.setPlaceholderText("Ask Orion a question or describe a task.")
        self._input.returnPressed.connect(self._on_send)
        self._input.textChanged.connect(lambda _text: self._sync_send_state())
        input_row.addWidget(self._input, 1)
        self._send = QPushButton("Send", self)
        self._send.setObjectName("SendButton")
        self._send.clicked.connect(self._on_send)
        input_row.addWidget(self._send)
        self._stop = QPushButton("Stop generation", self)
        self._stop.setObjectName("StopGenerationButton")
        self._stop.setVisible(False)
        self._stop.clicked.connect(self._stop_generation)
        input_row.addWidget(self._stop)
        self._create_task = QPushButton("Create task from last message", self)
        self._create_task.setObjectName("CreateTaskButton")
        self._create_task.setEnabled(False)
        self._create_task.clicked.connect(self._create_task_from_message)
        input_row.addWidget(self._create_task)
        outer.addLayout(input_row)

        voice_row = QHBoxLayout()
        voice_row.setSpacing(8)
        self._speak_toggle = QCheckBox("Speak replies", self)
        self._speak_toggle.setObjectName("SpeakRepliesToggle")
        self._speak_toggle.setChecked(False)
        self._speak_toggle.setToolTip(
            "Read completed assistant replies aloud using the local text-to-speech voice."
        )
        self._speak_toggle.toggled.connect(self._on_speak_toggled)
        voice_row.addWidget(self._speak_toggle)
        self._stop_speaking = QPushButton("Stop speaking", self)
        self._stop_speaking.setObjectName("StopSpeakingButton")
        self._stop_speaking.clicked.connect(self._stop_speaking_clicked)
        voice_row.addWidget(self._stop_speaking)
        self._voice_status = QLabel("", self)
        self._voice_status.setObjectName("ResidentAIVoiceStatus")
        self._voice_status.setProperty("role", "muted")
        self._voice_status.setWordWrap(True)
        voice_row.addWidget(self._voice_status, 1)
        outer.addLayout(voice_row)
        self._sync_voice_state()

        self._sync_send_state()
        self._refresh_status()
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._status_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._status_timer.stop()
        super().hideEvent(event)

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True

        def load_initial():
            conversations = self._vm.conversations()
            if not conversations:
                self._vm.create_conversation()
                conversations = self._vm.conversations()
            active = conversations[0]
            identifier = self._field(active, "conversation_id")
            messages = self._vm.load_conversation(identifier)
            status = self._vm.model_status()
            return conversations, identifier, messages, status

        self._start("load", load_initial)

    def _refresh_status(self) -> None:
        self._start("status", self._vm.model_status)

    def _start(self, operation: str, call: Callable[[], object]) -> None:
        worker = _Worker(operation, call)
        if operation == "generate":
            self._active_delta = worker.signals.delta
        worker.signals.completed.connect(self._completed)
        worker.signals.failed.connect(self._failed)
        worker.signals.delta.connect(self._append_delta)
        self._pool.start(worker)

    def _completed(self, operation: str, result: object) -> None:
        if operation == "load":
            conversations, identifier, messages, status = result
            self._loading = False
            self._fill_conversations(conversations, identifier)
            self._render_messages(messages)
            self._apply_status(status)
            self._sync_send_state()
        elif operation == "status":
            self._apply_status(result)
        elif operation == "new":
            conversation, messages = result
            identifier = self._field(conversation, "conversation_id")
            self._fill_conversations((conversation,), identifier, append=True)
            self._render_messages(messages)
            self._error_label.setText("")
        elif operation.startswith("select:") or operation == "reload":
            self._render_messages(result)
        elif operation == "generate":
            self._generation_active = False
            self._stop.setVisible(False)
            self._render_messages(result)
            self._new_conversation.setEnabled(True)
            self._conversation_picker.setEnabled(True)
            self._error_label.setText("")
            self._maybe_speak(result)
            self._sync_send_state()
        elif operation == "cancel":
            self._error_label.setText("Stop requested. Waiting for generation to stop…")
        elif operation == "task":
            self._error_label.setText(result.message)
        self._sync_send_state()

    def _failed(self, operation: str, message: str) -> None:
        if operation == "speak":
            self._voice_status.setText(f"Could not speak the reply: {message}")
            return
        if operation == "load":
            self._loading = False
        if operation == "generate":
            self._generation_active = False
            self._stop.setVisible(False)
            self._new_conversation.setEnabled(True)
            self._conversation_picker.setEnabled(True)
        self._error_label.setText(message)
        self._sync_send_state()

    def _generation_delta(self, delta: str) -> None:
        signal = self._active_delta
        if signal is not None:
            signal.emit(delta)

    def _apply_status(self, status: ComponentStatus) -> None:
        self._status_pill.setText(status.label)
        self._status_pill.set_status_kind(status.kind)
        self._model_detail.setText(status.detail)
        ready = status.kind in {StatusKind.OPERATIONAL, StatusKind.MOCK}
        self._model_ready = ready
        self._send.setToolTip(
            "Mock responses are simulated." if status.kind is StatusKind.MOCK else ""
        )
        self._send.setEnabled(
            ready and not self._generation_active and self._vm.can_send(self._input.text())
        )

    def _fill_conversations(self, conversations, selected: str, *, append: bool = False) -> None:
        previous = self._conversation_picker.blockSignals(True)
        if not append:
            self._conversation_picker.clear()
        for item in conversations:
            identifier = self._field(item, "conversation_id")
            title = self._field(item, "title") or "Conversation"
            existing = [
                self._conversation_picker.itemData(i)
                for i in range(self._conversation_picker.count())
            ]
            if identifier not in existing:
                self._conversation_picker.addItem(title, identifier)
        index = self._conversation_picker.findData(selected)
        if index >= 0:
            self._conversation_picker.setCurrentIndex(index)
        self._conversation_picker.blockSignals(previous)

    def _render_messages(self, messages) -> None:
        self._log.clear()
        self._last_user_text = ""
        for message in messages:
            role = self._field(message, "role")
            content = self._field(message, "content")
            state = self._field(message, "status")
            if role == "user":
                self._last_user_text = content
            self._insert_message(role, content, state)
        self._create_task.setEnabled(bool(self._last_user_text) and not self._generation_active)

    def _insert_message(self, role: str, content: str, status: str = "") -> None:
        cursor = self._log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        heading = QTextCharFormat()
        heading.setFontWeight(700)
        cursor.insertText(("You" if role == "user" else "Orion") + ": ", heading)
        cursor.insertText(content)
        if status in {"failed", "cancelled"}:
            note = QTextCharFormat()
            note.setForeground(Qt.GlobalColor.darkYellow)
            cursor.insertText(f"\n[{status}]", note)
        cursor.insertText("\n\n")
        self._log.setTextCursor(cursor)
        self._log.ensureCursorVisible()

    def _append_delta(self, delta: str) -> None:
        cursor = self._log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(delta)
        self._log.setTextCursor(cursor)
        self._log.ensureCursorVisible()

    def _sync_send_state(self) -> None:
        self._send.setEnabled(
            not self._generation_active
            and self._vm.can_send(self._input.text())
            and self._model_ready
        )

    def _on_send(self) -> None:
        text = self._input.text().strip()
        if not self._vm.can_send(text) or not self._vm.conversation_id:
            return
        self._last_user_text = text
        self._insert_message("user", text)
        cursor = QTextCursor(self._log.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        heading = QTextCharFormat()
        heading.setFontWeight(700)
        cursor.insertText("Orion: ", heading)
        self._log.setTextCursor(cursor)
        self._input.clear()
        self._generation_active = True
        self._stop.setVisible(True)
        self._new_conversation.setEnabled(False)
        self._conversation_picker.setEnabled(False)
        self._create_task.setEnabled(False)
        self._error_label.setText("Generating response…")
        conversation_id = self._vm.conversation_id

        def generate():
            self._vm.stream_reply(text, self._generation_delta)
            return self._vm.load_conversation(conversation_id)

        self._start("generate", generate)
        self._sync_send_state()

    def _new_chat(self) -> None:
        def create():
            self._vm.create_conversation()
            return self._vm.conversations(), self._vm.messages()

        self._start("new", create)

    def _select_conversation(self, index: int) -> None:
        identifier = self._conversation_picker.itemData(index)
        if not identifier or identifier == self._vm.conversation_id or self._generation_active:
            return
        self._start(f"select:{identifier}", lambda: self._vm.load_conversation(identifier))

    def _stop_generation(self) -> None:
        self._error_label.setText("Stopping generation…")
        self._start("cancel", self._vm.cancel_generation)

    # -- spoken replies ----------------------------------------------------

    def _sync_voice_state(self) -> None:
        available = self._voice.is_available
        self._speak_toggle.setEnabled(available)
        self._stop_speaking.setEnabled(available)
        if available:
            self._voice_status.setText("Completed replies can be read aloud.")
        else:
            self._speak_toggle.setChecked(False)
            self._voice_status.setText(self._voice.unavailable_reason)

    def _on_speak_toggled(self, checked: bool) -> None:
        if not checked:
            # Turning the toggle off must also silence a reply already speaking.
            self._voice.stop()

    def _stop_speaking_clicked(self) -> None:
        # stop_speaking only sets the provider interrupt event, so it is prompt
        # enough for the GUI thread; the blocking speak() stays on a worker.
        self._voice.stop()
        self._voice_status.setText("Speech stop requested.")

    def _maybe_speak(self, messages) -> None:
        if not self._speak_toggle.isChecked() or not self._voice.is_available:
            return
        reply = self._last_assistant_reply(messages)
        if reply is None:
            return
        content, status = reply
        # A failed or cancelled turn is never spoken; only a completed reply is.
        if status not in {"", "complete"} or not content.strip():
            return
        self._voice.stop()  # one reply at a time; interrupt any previous speech
        self._start("speak", lambda: self._voice.speak(content))

    @classmethod
    def _last_assistant_reply(cls, messages) -> tuple[str, str] | None:
        items = messages if isinstance(messages, (list, tuple)) else ()
        for message in reversed(items):
            if cls._field(message, "role") != "assistant":
                continue
            return cls._field(message, "content"), cls._field(message, "status")
        return None

    def _create_task_from_message(self) -> None:
        text = self._last_user_text
        if not text:
            return
        self._start("task", lambda: self._vm.create_task(text, uuid.uuid4().hex))

    @staticmethod
    def _field(value: object, name: str) -> str:
        item = value.get(name, "") if isinstance(value, dict) else getattr(value, name, "")
        return str(item or "")

    # -- test helpers -----------------------------------------------------

    def input_box(self) -> QLineEdit:
        return self._input

    def send_button(self) -> QPushButton:
        return self._send

    def stop_button(self) -> QPushButton:
        return self._stop

    def create_task_button(self) -> QPushButton:
        return self._create_task

    def conversation_picker(self) -> QComboBox:
        return self._conversation_picker

    def speak_toggle(self) -> QCheckBox:
        return self._speak_toggle

    def stop_speaking_button(self) -> QPushButton:
        return self._stop_speaking

    def voice_status_text(self) -> str:
        return self._voice_status.text()

    def transcript_text(self) -> str:
        return self._log.toPlainText()
