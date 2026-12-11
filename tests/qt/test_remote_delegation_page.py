"""Delegation page works as a remote Core client for recorded handoffs."""

from __future__ import annotations

from pathlib import Path

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.core.api import HOST
from orion.core.client import CoreApiClient
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.delegation.manager import DelegationManager
from orion.delegation.models import DelegationPayload
from orion.delegation.provider import MockDelegationProvider
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.main_window import MainWindow
from orion.ui.pages.delegation import DelegationPage

TOKEN = "remote-delegation-test-token"


def test_remote_delegation_page_lists_recorded_handoffs(qtbot, tmp_path: Path) -> None:
    core = OrionCore(
        token=TOKEN,
        host=HOST,
        port=0,
        services=build_default_services(db_path=tmp_path / "orion.db"),
    )
    manager = DelegationManager(provider=MockDelegationProvider())
    core.services.delegation_manager = manager
    recorded = manager.submit(
        DelegationPayload(objective="summarise", allowed_workspace=str(tmp_path))
    )
    core.start()
    client = CoreApiClient(f"http://{HOST}:{core.api.port}", token=TOKEN)
    provider = CoreStateProvider(client=client)
    store = SettingsStore(tmp_path / "settings.json")
    window = None
    try:
        window = MainWindow(store, Settings(), provider=provider, tray_available=lambda: False)
        qtbot.addWidget(window)
        page = window.page("delegation")
        assert isinstance(page, DelegationPage)

        assert page._status_pill.text() == "MOCK"
        assert page._tasks_list.count() == 1
        row = page._tasks_list.item(0).text()
        assert recorded.task_id[:8] in row
        assert "status=completed" in row
    finally:
        if window is not None:
            command_centre = window.page("command_centre")
            unsubscribe = getattr(command_centre, "_push_unsubscribe", None)
            if callable(unsubscribe):
                unsubscribe()
            window.close()
        provider.stop()
        core.stop()
