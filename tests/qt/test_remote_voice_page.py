"""Voice page works as a remote Core client for state and push-to-talk."""

from __future__ import annotations

from pathlib import Path

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.core.api import HOST
from orion.core.client import CoreApiClient
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.main_window import MainWindow
from orion.ui.pages.voice import VoicePage
from orion.voice.manager import VoiceManager
from orion.voice.models import VoiceSettings
from orion.voice.providers import MockSTTProvider, MockTTSProvider

TOKEN = "remote-voice-test-token"


def test_remote_voice_page_reports_state_and_runs_push_to_talk(qtbot, tmp_path: Path) -> None:
    submitted: list[str] = []
    core = OrionCore(
        token=TOKEN,
        host=HOST,
        port=0,
        services=build_default_services(db_path=tmp_path / "orion.db"),
    )
    # Deterministic providers: no microphone or model needed.
    core.services.voice_manager = VoiceManager(
        stt=MockSTTProvider(transcript="remote transcript"),
        tts=MockTTSProvider(),
        settings=VoiceSettings(mic_enabled=True, push_to_talk_enabled=True),
        message_callback=submitted.append,
    )
    core.start()
    client = CoreApiClient(f"http://{HOST}:{core.api.port}", token=TOKEN)
    provider = CoreStateProvider(client=client)
    store = SettingsStore(tmp_path / "settings.json")
    window = None
    try:
        window = MainWindow(store, Settings(), provider=provider, tray_available=lambda: False)
        qtbot.addWidget(window)
        page = window.page("voice")
        assert isinstance(page, VoicePage)

        # Mock providers are visibly labelled, never operational.
        assert page._status_pill.text() == "MOCK"
        assert page._providers_list.count() == 2
        assert "MOCK" in page._providers_list.item(0).text()

        page._start_ptt()
        assert "Listening started" in page._voice_action.text()

        page._stop_ptt()
        qtbot.waitUntil(lambda: "Transcript submitted" in page._voice_action.text(), timeout=5_000)
        assert submitted == ["remote transcript"]
    finally:
        if window is not None:
            command_centre = window.page("command_centre")
            unsubscribe = getattr(command_centre, "_push_unsubscribe", None)
            if callable(unsubscribe):
                unsubscribe()
            window.close()
        provider.stop()
        core.stop()
