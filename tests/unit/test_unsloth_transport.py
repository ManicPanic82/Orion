"""Unsloth trainer transport: process lifecycle, artifacts and honest failures.

The Unsloth executable is replaced by a small Python script so these tests are
deterministic; they never launch real GPU training.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from orion.learning.connector_real import (
    RealTrainerConnector,
    TrainerConfigError,
    TrainerResponseError,
    TrainerUnavailableError,
)
from orion.learning.models import DatasetVersion, TrainingRun
from orion.learning.unsloth_transport import (
    UnslothTrainerTransport,
    discover_unsloth_executable,
)

_FAKE_TRAINER = """
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
output = Path(args[args.index("--output-dir") + 1])
dataset = Path(args[args.index("--local-dataset") + 1])
output.mkdir(parents=True, exist_ok=True)
(output / "dataset-copy.jsonl").write_text(dataset.read_text(encoding="utf-8"), encoding="utf-8")
time.sleep(float(os.environ.get("FAKE_TRAINER_DELAY", "0")))
print("train_loss=0.25")
print("train_runtime=1.5")
(output / "adapter").mkdir(exist_ok=True)
"""


@pytest.fixture()
def fake_trainer(tmp_path: Path) -> Path:
    script = tmp_path / "fake_unsloth_trainer.py"
    script.write_text(_FAKE_TRAINER, encoding="utf-8")
    return script


@pytest.fixture()
def dataset_file(tmp_path: Path) -> Path:
    path = tmp_path / "dataset.jsonl"
    path.write_text('{"conversations": [{"role": "user", "content": "hi"}]}\n', encoding="utf-8")
    return path


def _transport(tmp_path: Path, fake_trainer: Path, **kwargs) -> UnslothTrainerTransport:
    return UnslothTrainerTransport(
        command_prefix=[sys.executable, str(fake_trainer)],
        output_root=tmp_path / "runs",
        **kwargs,
    )


def _run(run_id: str = "run-1", *, dataset_id: str = "dataset-1") -> dict:
    return TrainingRun(
        run_id=run_id,
        dataset_id=dataset_id,
        dataset_version="1",
        config={"model": "fake/model"},
    ).as_dict()


def _wait_for(
    transport: UnslothTrainerTransport, run_id: str, predicate, timeout: float = 10.0
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = transport({"op": "status", "run_id": run_id}, timeout_s=1, cancel_event=None)
        if predicate(response):
            return response
        time.sleep(0.02)
    raise AssertionError(f"trainer run did not reach the expected state: {run_id}")


def test_missing_executable_is_reported_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "orion.learning.unsloth_transport.discover_unsloth_executable", lambda: None
    )
    transport = UnslothTrainerTransport()

    assert transport.is_mock is False
    assert transport.is_available is False
    assert "Unsloth CLI was not found" in transport.unavailable_reason
    with pytest.raises(TrainerUnavailableError):
        transport({"op": "status", "run_id": "x"}, timeout_s=1, cancel_event=None)


def test_explicit_missing_executable_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(TrainerConfigError):
        UnslothTrainerTransport(executable=tmp_path / "missing-unsloth.exe")


def test_discovery_returns_a_file_or_none() -> None:
    found = discover_unsloth_executable()
    assert found is None or found.is_file()


def test_submit_status_and_metrics_come_from_the_real_process(
    tmp_path: Path, fake_trainer: Path, dataset_file: Path
) -> None:
    transport = _transport(tmp_path, fake_trainer, dataset_resolver=lambda _run: dataset_file)

    submitted = transport({"op": "submit", "run": _run()}, timeout_s=1, cancel_event=None)
    assert submitted["run_id"] == "run-1"
    assert submitted["status"] == "running"

    completed = _wait_for(transport, "run-1", lambda response: response["status"] == "completed")
    output = Path(completed["output_path"])
    assert output.is_dir()
    assert (output / "adapter").is_dir()
    assert completed["metrics"] == {"train_loss": 0.25, "train_runtime": 1.5}


def test_cancel_terminates_the_training_process(
    tmp_path: Path, fake_trainer: Path, dataset_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_TRAINER_DELAY", "30")
    transport = _transport(tmp_path, fake_trainer, dataset_resolver=lambda _run: dataset_file)
    transport({"op": "submit", "run": _run()}, timeout_s=1, cancel_event=None)

    cancelled = transport({"op": "cancel", "run_id": "run-1"}, timeout_s=1, cancel_event=None)

    assert cancelled["status"] == "cancelled"
    after = transport({"op": "status", "run_id": "run-1"}, timeout_s=1, cancel_event=None)
    assert after["status"] == "cancelled"


def test_training_dataset_is_written_as_conversations(tmp_path: Path, fake_trainer: Path) -> None:
    from orion.learning.models import DatasetExample
    from orion.learning.store import LearningStore

    store = LearningStore(tmp_path / "learning.db")
    dataset = DatasetVersion(
        examples=[DatasetExample(input={"objective": "say hi"}, output={"answer": "hi"})]
    )
    store.save_dataset(dataset)

    transport = _transport(tmp_path, fake_trainer, learning_store_path=tmp_path / "learning.db")
    transport(
        {"op": "submit", "run": _run(dataset_id=dataset.dataset_id)},
        timeout_s=1,
        cancel_event=None,
    )
    completed = _wait_for(transport, "run-1", lambda response: response["status"] == "completed")

    written = (Path(completed["output_path"]) / "dataset-copy.jsonl").read_text(encoding="utf-8")
    assert '"conversations"' in written
    assert '"role": "user"' in written
    assert "say hi" in written


def test_only_the_training_split_reaches_unsloth(tmp_path: Path, fake_trainer: Path) -> None:
    from orion.learning.models import DatasetExample
    from orion.learning.store import LearningStore

    train_example = DatasetExample(input={"objective": "visible"}, output={"answer": "v"})
    eval_example = DatasetExample(input={"objective": "held-out"}, output={"answer": "h"})
    dataset = DatasetVersion(
        examples=[train_example, eval_example],
        train_ids=[train_example.example_id],
        eval_ids=[eval_example.example_id],
    )
    store = LearningStore(tmp_path / "learning.db")
    store.save_dataset(dataset)

    transport = _transport(tmp_path, fake_trainer, learning_store_path=tmp_path / "learning.db")
    transport(
        {"op": "submit", "run": _run(dataset_id=dataset.dataset_id)},
        timeout_s=1,
        cancel_event=None,
    )
    completed = _wait_for(transport, "run-1", lambda response: response["status"] == "completed")

    written = (Path(completed["output_path"]) / "dataset-copy.jsonl").read_text(encoding="utf-8")
    assert "visible" in written
    assert "held-out" not in written


def test_missing_model_and_dataset_fail_closed(tmp_path: Path, fake_trainer: Path) -> None:
    transport = _transport(tmp_path, fake_trainer)

    run = TrainingRun(run_id="run-2", dataset_id="dataset-1").as_dict()
    with pytest.raises(TrainerConfigError, match="base model"):
        transport({"op": "submit", "run": run}, timeout_s=1, cancel_event=None)

    configured = TrainingRun(
        run_id="run-3", dataset_id="dataset-1", config={"model": "fake/model"}
    ).as_dict()
    with pytest.raises(TrainerConfigError, match="dataset"):
        transport({"op": "submit", "run": configured}, timeout_s=1, cancel_event=None)


def test_connector_drives_the_unsloth_transport_end_to_end(
    tmp_path: Path, fake_trainer: Path, dataset_file: Path
) -> None:
    transport = _transport(tmp_path, fake_trainer, dataset_resolver=lambda _run: dataset_file)
    connector = RealTrainerConnector(transport=transport)

    run = connector.submit(TrainingRun(run_id="run-3", dataset_id="d", config={"model": "m"}))
    assert run.status.value == "running"

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        run = connector.status("run-3")
        if run.status.value == "completed":
            break
        time.sleep(0.02)
    assert run.status.value == "completed"
    assert run.output_path
    assert run.metrics["train_loss"] == 0.25


def test_core_composition_uses_unsloth_when_a_model_is_named(tmp_path: Path) -> None:
    from orion.core.services import build_default_services

    services = build_default_services(
        db_path=tmp_path / "orion.db",
        unsloth_model="fake/model",
        unsloth_output_root=tmp_path / "runs",
    )

    assert isinstance(services.learning_manager.connector, RealTrainerConnector)
    assert isinstance(services.learning_manager.connector._transport, UnslothTrainerTransport)
    assert services.learning_manager.is_mock is False


def test_core_reads_the_unsloth_selection_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orion.core.service import OrionCore

    monkeypatch.setenv("ORION_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ORION_UNSLOTH_MODEL", "fake/model")
    monkeypatch.setenv("ORION_UNSLOTH_OUTPUT_DIR", str(tmp_path / "runs"))

    core = OrionCore(token="unsloth-env-test")

    connector = core.services.learning_manager.connector
    assert isinstance(connector, RealTrainerConnector)
    assert isinstance(connector._transport, UnslothTrainerTransport)


def test_workstation_settings_configure_the_embedded_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from argparse import Namespace

    from orion.app import build_provider
    from orion.config.settings import Settings

    monkeypatch.setenv("ORION_DATA_DIR", str(tmp_path))
    settings = Settings()
    settings.trainer.unsloth_model = "fake/model"
    settings.trainer.unsloth_output_root = str(tmp_path / "runs")

    provider = build_provider(Namespace(core_mode="embedded"), settings)

    connector = provider.core.services.learning_manager.connector
    assert isinstance(connector, RealTrainerConnector)
    assert isinstance(connector._transport, UnslothTrainerTransport)


def test_workstation_settings_without_a_model_leave_the_trainer_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from argparse import Namespace

    from orion.app import build_provider
    from orion.config.settings import Settings

    monkeypatch.setenv("ORION_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ORION_UNSLOTH_MODEL", raising=False)

    provider = build_provider(Namespace(core_mode="embedded"), Settings())

    assert provider.core.services.learning_manager.connector is None
    assert provider.core.services.learning_manager.trainer_available is False


@pytest.mark.parametrize("bad_run_id", ["../escape", "..\\escape", "..", ".", "a/b", "C:evil"])
def test_unsloth_transport_rejects_unsafe_run_id(tmp_path: Path, bad_run_id: str) -> None:
    dataset = tmp_path / "train.jsonl"
    dataset.write_text('{"conversations": []}\n', encoding="utf-8")
    transport = UnslothTrainerTransport(
        model="fake/model",
        command_prefix=[sys.executable, "-c", "pass"],
        output_root=tmp_path / "runs",
    )
    with pytest.raises(TrainerResponseError, match="run_id"):
        transport(
            {
                "op": "submit",
                "run": {"run_id": bad_run_id, "config": {"dataset_path": str(dataset)}},
            }
        )


def test_unsloth_transport_rejects_cmd_metacharacters_for_batch_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapper = tmp_path / "unsloth.cmd"
    wrapper.write_text("@echo off\n", encoding="utf-8")
    dataset = tmp_path / "train.jsonl"
    dataset.write_text('{"conversations": []}\n', encoding="utf-8")
    monkeypatch.setattr("orion.learning.unsloth_transport.os.name", "nt")
    transport = UnslothTrainerTransport(
        model="fake/model&calc",
        executable=wrapper,
        output_root=tmp_path / "runs",
    )
    with pytest.raises(TrainerConfigError, match="unsafe character"):
        transport(
            {
                "op": "submit",
                "run": {"run_id": "run-safe", "config": {"dataset_path": str(dataset)}},
            }
        )
