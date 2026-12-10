"""Managed llama.cpp server lifecycle (no real process is spawned)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from orion.models.llama_server import (
    LlamaServerConfig,
    LlamaServerConfigurationError,
    LlamaServerRuntime,
    LlamaServerStartError,
)


def _config(tmp_path: Path, **overrides) -> LlamaServerConfig:
    executable = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    executable.write_bytes(b"stub")
    model.write_bytes(b"stub")
    values = {
        "executable": executable,
        "model_path": model,
        "port": 8093,
        "device": "CUDA1",
        "context": 4096,
        "startup_timeout_s": 5.0,
        "log_path": tmp_path / "server.log",
        "alias": "qwen-test",
    }
    values.update(overrides)
    return LlamaServerConfig(**values)


class _FakeProcess:
    def __init__(
        self,
        *,
        exit_code: int | None = None,
        exits_on_terminate: bool = True,
        exits_on_kill: bool = True,
    ) -> None:
        self.pid = 4321
        self.exit_code = exit_code
        self.exits_on_terminate = exits_on_terminate
        self.exits_on_kill = exits_on_kill
        self.terminated = 0
        self.killed = 0

    def poll(self) -> int | None:
        return self.exit_code

    def terminate(self) -> None:
        self.terminated += 1
        if self.exits_on_terminate:
            self.exit_code = 0

    def kill(self) -> None:
        self.killed += 1
        if self.exits_on_kill:
            self.exit_code = 0

    def wait(self, timeout: float | None = None) -> int:
        if self.exit_code is not None:
            return self.exit_code
        raise subprocess.TimeoutExpired(cmd="llama-server", timeout=timeout or 0)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_start_adopts_a_healthy_external_server(tmp_path: Path) -> None:
    spawned: list[LlamaServerConfig] = []
    runtime = LlamaServerRuntime(
        _config(tmp_path),
        probe=lambda _url: True,
        spawn=lambda config, _log: spawned.append(config) or _FakeProcess(),
    )

    status = runtime.start()

    assert status["state"] == "external"
    assert status["adopted"] is True
    assert status["owned"] is False
    assert spawned == []
    # Stopping dissolves the adoption; the external server is never killed.
    assert runtime.stop()["state"] == "stopped"


def test_start_launches_with_an_argument_list_and_waits_for_health(tmp_path: Path) -> None:
    config = _config(tmp_path)
    clock = _FakeClock()
    process = _FakeProcess()
    calls: list[list[str]] = []
    probes = iter([False, False, False, True])

    def spawn(cfg: LlamaServerConfig, log) -> _FakeProcess:  # noqa: ANN001 - test stub
        assert not log.closed
        calls.append(cfg.build_argv())
        return process

    runtime = LlamaServerRuntime(
        config,
        spawn=spawn,
        probe=lambda _url: next(probes, True),
        sleep=clock.sleep,
        clock=clock.clock,
    )

    assert runtime.start()["state"] == "running"
    assert len(calls) == 1
    argv = calls[0]
    assert argv[0] == str(config.executable)
    assert argv[argv.index("--model") + 1] == str(config.model_path)
    assert argv[argv.index("--device") + 1] == "CUDA1"
    assert argv[argv.index("--port") + 1] == "8093"
    assert argv[argv.index("--ctx-size") + 1] == "4096"
    assert argv[argv.index("--alias") + 1] == "qwen-test"
    assert "--no-ui" in argv

    # Starting again while running is a no-op, never a second process.
    assert runtime.start()["state"] == "running"
    assert len(calls) == 1

    runtime.stop()
    assert process.terminated == 1
    assert runtime.status()["state"] == "stopped"


def test_start_reports_early_exit_with_a_bounded_log_tail(tmp_path: Path) -> None:
    config = _config(tmp_path)

    def spawn(_config: LlamaServerConfig, log) -> _FakeProcess:  # noqa: ANN001 - test stub
        log.write("error: failed to load model\n")
        log.flush()
        return _FakeProcess(exit_code=3)

    runtime = LlamaServerRuntime(
        config,
        probe=lambda _url: False,
        spawn=spawn,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )

    with pytest.raises(LlamaServerStartError) as raised:
        runtime.start()

    assert "code 3" in str(raised.value)
    assert "failed to load model" in str(raised.value)
    status = runtime.status()
    assert status["state"] == "failed"
    assert "code 3" in str(status["last_error"])


def test_start_times_out_terminates_and_reports(tmp_path: Path) -> None:
    clock = _FakeClock()
    process = _FakeProcess()
    runtime = LlamaServerRuntime(
        _config(tmp_path, startup_timeout_s=2.0),
        probe=lambda _url: False,
        spawn=lambda _config, _log: process,
        sleep=clock.sleep,
        clock=clock.clock,
    )

    with pytest.raises(LlamaServerStartError) as raised:
        runtime.start()

    assert "did not become healthy" in str(raised.value)
    assert process.terminated == 1
    assert runtime.status()["state"] == "failed"


def test_stop_kills_when_terminate_does_not_exit(tmp_path: Path) -> None:
    clock = _FakeClock()
    process = _FakeProcess(exits_on_terminate=False)
    probes = iter([False, True])
    runtime = LlamaServerRuntime(
        _config(tmp_path),
        probe=lambda _url: next(probes, True),
        spawn=lambda _config, _log: process,
        sleep=clock.sleep,
        clock=clock.clock,
    )

    runtime.start()
    runtime.stop()

    assert process.terminated == 1
    assert process.killed == 1


def test_config_rejects_relative_or_missing_files(tmp_path: Path) -> None:
    with pytest.raises(LlamaServerConfigurationError):
        LlamaServerConfig(
            executable=Path("llama-server.exe"), model_path=tmp_path / "model.gguf"
        ).validate()
    with pytest.raises(LlamaServerConfigurationError):
        LlamaServerConfig(
            executable=tmp_path / "missing.exe", model_path=tmp_path / "model.gguf"
        ).validate()
    with pytest.raises(LlamaServerConfigurationError):
        _config(tmp_path, host="0.0.0.0").validate()
    with pytest.raises(LlamaServerConfigurationError):
        _config(tmp_path, extra_args=(" ",)).validate()


def test_argv_never_contains_a_shell() -> None:
    argv = LlamaServerConfig(
        executable=Path(r"C:\tools\llama-server.exe"),
        model_path=Path(r"C:\models\m.gguf"),
    ).build_argv()
    assert isinstance(argv, list)
    assert all(isinstance(part, str) for part in argv)
    assert not any(part in {"cmd", "cmd.exe", "powershell", "powershell.exe"} for part in argv)
