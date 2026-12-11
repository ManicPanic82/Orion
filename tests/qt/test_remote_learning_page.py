"""Experience & Learning works as a remote Core client for state and runs."""

from __future__ import annotations

from pathlib import Path

import pytest

from orion.config.settings import Settings
from orion.config.store import SettingsStore
from orion.core.api import HOST
from orion.core.client import CoreApiClient
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.experience.models import OutcomeClass, PrivacyState, QualityState
from orion.learning.connector import MockTrainerConnector
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.main_window import MainWindow
from orion.ui.pages.experience_learning import ExperienceLearningPage
from orion.ui.remote_learning import RemoteLearningGateway, RemoteLearningUnsupported

TOKEN = "remote-learning-test-token"


def test_remote_learning_page_reads_state_and_controls_runs(qtbot, tmp_path: Path) -> None:
    core = OrionCore(
        token=TOKEN,
        host=HOST,
        port=0,
        services=build_default_services(db_path=tmp_path / "orion.db"),
    )
    core.start()
    client = CoreApiClient(f"http://{HOST}:{core.api.port}", token=TOKEN)
    provider = CoreStateProvider(client=client)
    store = SettingsStore(tmp_path / "settings.json")
    window = None
    try:
        window = MainWindow(store, Settings(), provider=provider, tray_available=lambda: False)
        qtbot.addWidget(window)
        page = window.page("experience_learning")
        assert isinstance(page, ExperienceLearningPage)

        # Unconfigured trainer: honest unavailable state, no implicit mock.
        assert "UNAVAILABLE" in page.trainer_notice_text()
        assert page.remote_notice_text().startswith("Remote Core:")
        assert page.submit_training_button().isEnabled() is False

        # An explicitly injected mock trainer makes runs visible remotely.
        core.services.learning_manager.connector = MockTrainerConnector()
        recorder = core.services.experience_recorder
        for index in range(2):
            experience = recorder.capture_experience(
                objective_id=f"objective-{index}",
                task_id=f"task-{index}",
                outcome=OutcomeClass.SUCCESS,
            )
            recorder.review_privacy(experience.experience_id, PrivacyState.APPROVED)
            recorder.review_quality(experience.experience_id, QualityState.APPROVED)
        dataset = core.services.learning_manager.build_dataset(recorder.list_experiences())
        run = core.services.learning_manager.submit_training(dataset)

        page.refresh()
        assert page._experiences_list.count() == 2
        assert page._datasets_list.count() == 1
        assert page._runs_list.count() == 1

        refreshed = page._vm.refresh_run(run.run_id)
        assert refreshed["status"] == "completed"
        cancelled = page._vm.cancel_run(run.run_id)
        assert cancelled["status"] == "cancelled"
    finally:
        if window is not None:
            command_centre = window.page("command_centre")
            unsubscribe = getattr(command_centre, "_push_unsubscribe", None)
            if callable(unsubscribe):
                unsubscribe()
            window.close()
        provider.stop()
        core.stop()


def test_remote_learning_adapter_refuses_unexposed_mutations() -> None:
    class _Client:
        pass

    gateway = RemoteLearningGateway(_Client())

    with pytest.raises(RemoteLearningUnsupported):
        gateway.build_dataset([])
    with pytest.raises(RemoteLearningUnsupported):
        gateway.submit_training(None)
    with pytest.raises(RemoteLearningUnsupported):
        gateway.evaluate_candidate("candidate")
    with pytest.raises(RemoteLearningUnsupported):
        gateway.promote_candidate("candidate")
