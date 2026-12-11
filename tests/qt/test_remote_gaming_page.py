"""Gaming page works as a remote Core client for session state and episodes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.core.api import HOST
from orion.core.client import CoreApiClient
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.gaming.manager import GamingManager
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.main_window import MainWindow
from orion.ui.pages.gaming import GamingPage

TOKEN = "remote-gaming-test-token"


def test_remote_gaming_page_reports_state_and_episodes(qtbot, tmp_path: Path) -> None:
    core = OrionCore(
        token=TOKEN,
        host=HOST,
        port=0,
        services=build_default_services(db_path=tmp_path / "orion.db"),
    )
    manager = GamingManager(selected_window="Test Game")
    manager.start_capture()
    manager.set_foreground("Test Game")
    manager.session = SimpleNamespace(
        is_mock=False,
        is_available=True,
        unavailable_reason="",
        last_error="",
        is_action_allowed=lambda: True,
        delivered_actions=lambda: [],
    )
    episode = manager.create_episode(task_id="task-1")
    manager.finish_episode(episode.episode_id, {"score": 7}, reward=2.0)
    core.services.gaming_manager = manager

    core.start()
    client = CoreApiClient(f"http://{HOST}:{core.api.port}", token=TOKEN)
    provider = CoreStateProvider(client=client)
    store = SettingsStore(tmp_path / "settings.json")
    window = None
    try:
        window = MainWindow(store, Settings(), provider=provider, tray_available=lambda: False)
        qtbot.addWidget(window)
        page = window.page("gaming")
        assert isinstance(page, GamingPage)

        assert page._status_pill.text() == "OPERATIONAL"
        state_rows = [
            page._state_list.item(index).text() for index in range(page._state_list.count())
        ]
        assert any("Test Game" in row for row in state_rows)
        assert any("ACTIVE" in row.upper() for row in state_rows)

        assert page._episodes_list.count() == 1
        episode_row = page._episodes_list.item(0).text()
        assert episode.episode_id[:8] in episode_row
        assert "reward=2" in episode_row
        assert "score=7" in episode_row
    finally:
        if window is not None:
            command_centre = window.page("command_centre")
            unsubscribe = getattr(command_centre, "_push_unsubscribe", None)
            if callable(unsubscribe):
                unsubscribe()
            window.close()
        provider.stop()
        core.stop()
