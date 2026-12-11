"""The Settings startup control must reflect the registry, not assume success."""

from __future__ import annotations

import json
from types import SimpleNamespace

from helpers import FakeRegistry
from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.mock.state_provider import MockStateProvider
from orion.startup import VALUE_NAME, StartupController, StartupRegistration
from orion.ui.main_window import MainWindow, apply_persisted_voice
from orion.ui.pages.settings_page import SettingsPage

COMMAND = r'"C:\Program Files\Orion\pythonw.exe" -m orion --minimised'


def _window(qtbot, store: SettingsStore, registry: FakeRegistry, settings: Settings | None = None):
    settings = settings or Settings()
    startup = StartupController(StartupRegistration(registry, COMMAND), settings, store)
    window = MainWindow(
        store,
        settings,
        provider=MockStateProvider(),
        startup=startup,
        tray_available=lambda: False,
    )
    qtbot.addWidget(window)
    return window


def test_checkbox_starts_unchecked_and_explains_the_state(qtbot, store: SettingsStore) -> None:
    window = _window(qtbot, store, FakeRegistry())
    page = window.page("settings")

    assert page.startup_checkbox().isChecked() is False
    assert "Not registered" in page.startup_note()


def test_enabling_registers_the_exact_command(qtbot, store: SettingsStore) -> None:
    registry = FakeRegistry()
    window = _window(qtbot, store, registry)
    page = window.page("settings")

    page.startup_checkbox().setChecked(True)

    assert registry.values[VALUE_NAME] == COMMAND
    assert "starts in the notification area" in page.startup_note()

    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["startup"]["enabled"] is True


def test_disabling_removes_the_entry(qtbot, store: SettingsStore) -> None:
    registry = FakeRegistry({VALUE_NAME: COMMAND})
    settings = Settings()
    settings.startup.enabled = True
    window = _window(qtbot, store, registry, settings)
    page = window.page("settings")
    assert page.startup_checkbox().isChecked() is True

    page.startup_checkbox().setChecked(False)

    assert VALUE_NAME not in registry.values
    assert "Not registered" in page.startup_note()


def test_failure_reverts_the_checkbox_and_reports_the_error(qtbot, store: SettingsStore) -> None:
    registry = FakeRegistry()
    registry.fail_on_write = "policy blocked the write"
    window = _window(qtbot, store, registry)
    page = window.page("settings")

    page.startup_checkbox().setChecked(True)

    assert page.startup_checkbox().isChecked() is False
    assert window.settings.startup.enabled is False
    assert "policy blocked the write" in page._startup_error.text()


def test_foreign_entry_is_reported_not_deleted(qtbot, store: SettingsStore) -> None:
    registry = FakeRegistry({VALUE_NAME: r'"C:\Other\app.exe"'})
    settings = Settings()
    settings.startup.enabled = True
    window = _window(qtbot, store, registry, settings)
    page = window.page("settings")

    page.startup_checkbox().setChecked(False)

    assert registry.values[VALUE_NAME] == r'"C:\Other\app.exe"'
    assert "left untouched" in page._startup_error.text()


class _FakeVoiceManager:
    def __init__(self) -> None:
        self.voices = ("af_sarah", "am_adam", "am_michael")
        self.selected: list[str] = []
        self.hotkeys: list[str] = []
        self.hotkey_stops = 0
        self.speeds: list[float] = []
        self.spoken: list[str] = []

    def available_tts_voices(self) -> tuple[str, ...]:
        return self.voices

    def set_tts_voice(self, voice: str) -> bool:
        self.selected.append(voice)
        return True

    def configure_hotkey(self, spec: str) -> bool:
        self.hotkeys.append(spec)
        return True

    def stop_hotkey(self) -> None:
        self.hotkey_stops += 1

    def set_tts_speed(self, speed: float) -> bool:
        self.speeds.append(speed)
        return True

    def speak(self, text: str) -> bool:
        self.spoken.append(text)
        return True


class _ProviderWithVoice(MockStateProvider):
    def __init__(self, voice_manager: _FakeVoiceManager) -> None:
        super().__init__()
        self.services = SimpleNamespace(voice_manager=voice_manager)


def test_voice_picker_lists_and_persists_the_selected_voice(qtbot, store: SettingsStore) -> None:
    voice_manager = _FakeVoiceManager()
    page = SettingsPage(
        store,
        Settings(),
        provider=_ProviderWithVoice(voice_manager),
    )
    qtbot.addWidget(page)

    combo = page.voice_combo()
    assert combo is not None
    assert [combo.itemText(i) for i in range(combo.count())] == list(voice_manager.voices)

    combo.setCurrentText("am_adam")

    assert voice_manager.selected[-1] == "am_adam"
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["voice"]["tts_voice"] == "am_adam"
    assert "applied" in page.voice_status_text().lower()


def test_saved_voice_is_applied_to_the_voice_manager_at_startup() -> None:
    settings = Settings()
    settings.voice.tts_voice = "am_michael"
    voice_manager = _FakeVoiceManager()

    assert apply_persisted_voice(_ProviderWithVoice(voice_manager), settings) is True
    assert voice_manager.selected == ["am_michael"]


def test_hotkey_input_registers_and_disables_the_global_hotkey(qtbot, store: SettingsStore) -> None:
    voice_manager = _FakeVoiceManager()
    page = SettingsPage(store, Settings(), provider=_ProviderWithVoice(voice_manager))
    qtbot.addWidget(page)

    field = page.hotkey_input()
    assert field is not None and field.text() == ""

    field.setText("ctrl+shift+space")
    field.editingFinished.emit()

    assert voice_manager.hotkeys == ["ctrl+shift+space"]
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["voice"]["push_to_talk_hotkey"] == "ctrl+shift+space"

    field.setText("")
    field.editingFinished.emit()
    assert voice_manager.hotkey_stops == 1


def test_saved_hotkey_is_registered_at_startup() -> None:
    settings = Settings()
    settings.voice.push_to_talk_hotkey = "ctrl+shift+space"
    voice_manager = _FakeVoiceManager()

    apply_persisted_voice(_ProviderWithVoice(voice_manager), settings)

    assert voice_manager.hotkeys == ["ctrl+shift+space"]


def test_speed_input_updates_the_voice_manager_and_persists(qtbot, store: SettingsStore) -> None:
    voice_manager = _FakeVoiceManager()
    page = SettingsPage(store, Settings(), provider=_ProviderWithVoice(voice_manager))
    qtbot.addWidget(page)

    spin = page.speed_input()
    assert spin is not None
    spin.setValue(1.25)

    assert voice_manager.speeds[-1] == 1.25
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["voice"]["tts_speed"] == 1.25


def test_test_voice_button_speaks_a_sample(qtbot, store: SettingsStore) -> None:
    voice_manager = _FakeVoiceManager()
    page = SettingsPage(store, Settings(), provider=_ProviderWithVoice(voice_manager))
    qtbot.addWidget(page)

    page.test_voice_button().click()

    qtbot.waitUntil(lambda: bool(voice_manager.spoken), timeout=5_000)
    qtbot.waitUntil(lambda: "finished" in page.voice_status_text().lower(), timeout=5_000)


# -- trainer configuration --------------------------------------------------


def test_trainer_card_shows_the_unconfigured_state(qtbot, store: SettingsStore) -> None:
    page = SettingsPage(store, Settings())
    qtbot.addWidget(page)

    inputs = page.trainer_inputs()
    assert all(field is not None and field.text() == "" for field in inputs)
    assert "UNAVAILABLE" in page.trainer_status_text()
    assert page.save_trainer_button() is not None


def test_trainer_configuration_is_saved_and_reloaded(qtbot, store: SettingsStore) -> None:
    page = SettingsPage(store, Settings())
    qtbot.addWidget(page)
    model, executable, output_root = page.trainer_inputs()
    assert model is not None and executable is not None and output_root is not None
    model.setText("unsloth/Qwen2.5-0.5B-Instruct")
    executable.setText(r"C:\Unsloth\unsloth.exe")
    output_root.setText(r"C:\OrionTraining\runs")

    page.save_trainer_button().click()

    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["trainer"] == {
        "unsloth_model": "unsloth/Qwen2.5-0.5B-Instruct",
        "unsloth_executable": r"C:\Unsloth\unsloth.exe",
        "unsloth_output_root": r"C:\OrionTraining\runs",
    }
    assert "Restart Orion" in page.trainer_status_text()

    reloaded = SettingsStore(store.path).load().settings
    assert reloaded.trainer.unsloth_model == "unsloth/Qwen2.5-0.5B-Instruct"
    assert reloaded.trainer.unsloth_output_root == r"C:\OrionTraining\runs"


def test_trainer_card_reports_a_configured_model(qtbot, store: SettingsStore) -> None:
    settings = Settings()
    settings.trainer.unsloth_model = "unsloth/Qwen2.5-0.5B-Instruct"
    page = SettingsPage(store, settings)
    qtbot.addWidget(page)

    assert "unsloth/Qwen2.5-0.5B-Instruct" in page.trainer_status_text()
