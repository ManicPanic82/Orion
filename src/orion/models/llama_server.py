"""Lifecycle management for a llama.cpp server owned by Orion Core.

Orion starts the configured ``llama-server`` executable when Core starts and
stops it when Core stops. The rules mirror the rest of the runtime boundaries:

* The configuration is user-supplied (``providers.json``), absolute and
  validated. Model output can never change it.
* The process is launched with an argument list - never a shell.
* An already-running healthy server at the endpoint is adopted, not duplicated,
  and is never killed by Orion.
* Startup is bounded. A failed start terminates the process and reports the
  exit code plus a bounded log tail, never a fabricated success.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "LlamaServerConfig",
    "LlamaServerConfigurationError",
    "LlamaServerError",
    "LlamaServerRuntime",
    "LlamaServerStartError",
]

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_TERMINATION_GRACE_S = 10.0
_POLL_INTERVAL_S = 0.5
_PROBE_TIMEOUT_S = 2.0
_LOG_TAIL_CHARS = 2000
_SUPERVISOR_INTERVAL_S = 2.0
_RESTART_BACKOFF_S = 2.0
_RESTART_BACKOFF_MAX_S = 60.0
_MAX_RESTARTS = 5
_STABLE_PERIOD_S = 600.0


class LlamaServerError(RuntimeError):
    """Base typed error for the managed llama.cpp server."""


class LlamaServerConfigurationError(LlamaServerError):
    """The requested server configuration is unusable."""


class LlamaServerStartError(LlamaServerError):
    """The server could not be started or never became healthy."""


class _Process(Protocol):
    pid: int

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


@dataclass(frozen=True, slots=True)
class LlamaServerConfig:
    """Validated, non-secret settings for one managed llama-server process."""

    executable: Path
    model_path: Path
    port: int = 8080
    device: str = ""
    context: int = 8192
    extra_args: tuple[str, ...] = ()
    startup_timeout_s: float = 300.0
    log_path: Path | None = None
    host: str = "127.0.0.1"
    alias: str = ""
    auto_restart: bool = True

    def validate(self) -> None:
        if self.host not in {"127.0.0.1", "localhost", "::1"}:
            raise LlamaServerConfigurationError("llama-server host must be loopback")
        if not self.executable.is_absolute() or not self.executable.is_file():
            raise LlamaServerConfigurationError(
                f"llama-server executable must be an absolute existing file: {self.executable}"
            )
        if not self.model_path.is_absolute() or not self.model_path.is_file():
            raise LlamaServerConfigurationError(
                f"llama-server model must be an absolute existing file: {self.model_path}"
            )
        if isinstance(self.port, bool) or not 1 <= int(self.port) <= 65535:
            raise LlamaServerConfigurationError("llama-server port must be between 1 and 65535")
        if not 0 <= int(self.context) <= 1_048_576:
            raise LlamaServerConfigurationError("llama-server context is out of range")
        if not 1 <= float(self.startup_timeout_s) <= 3600:
            raise LlamaServerConfigurationError(
                "llama-server startup timeout must be between 1 and 3600 seconds"
            )
        if self.log_path is not None and not self.log_path.is_absolute():
            raise LlamaServerConfigurationError("llama-server log path must be absolute")
        if any(not isinstance(arg, str) or not arg.strip() for arg in self.extra_args):
            raise LlamaServerConfigurationError(
                "llama-server extra arguments must be non-empty strings"
            )
        if any(ord(char) < 32 for char in self.alias):
            raise LlamaServerConfigurationError("llama-server alias must be printable text")

    @property
    def endpoint(self) -> str:
        return f"http://{self.host}:{self.port}/v1"

    @property
    def health_url(self) -> str:
        return f"http://{self.host}:{self.port}/health"

    def build_argv(self) -> list[str]:
        """Return the exact argument list; it never passes through a shell."""
        argv = [
            str(self.executable),
            "--model",
            str(self.model_path),
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--no-ui",
        ]
        if self.device:
            argv += ["--device", self.device]
        if self.context:
            argv += ["--ctx-size", str(self.context)]
        if self.alias:
            # The host verifies the configured model id against /v1/models.
            argv += ["--alias", self.alias]
        argv += list(self.extra_args)
        return argv


def _http_healthy(url: str) -> bool:
    """True only when the endpoint answers 2xx (llama-server returns 503 while loading)."""
    try:
        with urllib.request.urlopen(url, timeout=_PROBE_TIMEOUT_S) as response:  # noqa: S310 - loopback
            return 200 <= int(response.status) < 300
    except Exception:
        return False


class LlamaServerRuntime:
    """Supervise one llama-server process; only ever stop a process we started."""

    def __init__(
        self,
        config: LlamaServerConfig,
        *,
        spawn: Callable[[LlamaServerConfig, Any], _Process] | None = None,
        probe: Callable[[str], bool] | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._spawn = spawn or self._default_spawn
        self._probe = probe or _http_healthy
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._process: _Process | None = None
        self._log_handle: Any = None
        self._adopted = False
        self._state = "stopped"
        self._last_error: str | None = None
        self._supervisor: threading.Thread | None = None
        self._supervisor_stop = threading.Event()
        self._restarts = 0
        self._started_at: float | None = None

    # -- queries -----------------------------------------------------------

    @property
    def config(self) -> LlamaServerConfig:
        return self._config

    @property
    def endpoint(self) -> str:
        return self._config.endpoint

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "pid": getattr(self._process, "pid", None) if self._process else None,
                "endpoint": self.endpoint,
                "owned": self._process is not None,
                "adopted": self._adopted,
                "restarts": self._restarts,
                "auto_restart": self._config.auto_restart,
                "last_error": self._last_error,
            }

    def health(self) -> bool:
        return self._probe(self._config.health_url)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> dict[str, Any]:
        """Adopt a healthy server or start one and wait, bounded, until healthy.

        When ``auto_restart`` is enabled a supervisor thread watches the owned
        process and restarts it (bounded, with backoff) if it exits.
        """
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self.status()
            if self._supervisor is not None and self._supervisor.is_alive():
                return self.status()
            self._process = None
            self._adopted = False
            self._last_error = None
            self._restarts = 0
            self._supervisor_stop.clear()
            if self._probe(self._config.health_url):
                self._adopted = True
                self._state = "external"
                return self.status()
            self._start_owned_locked()
            if self._config.auto_restart:
                self._supervisor = threading.Thread(
                    target=self._supervise,
                    name="orion-llama-server-supervisor",
                    daemon=True,
                )
                self._supervisor.start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        """Stop the process Orion started; an adopted external server keeps running."""
        self._supervisor_stop.set()
        supervisor = self._supervisor
        self._supervisor = None
        if supervisor is not None and supervisor is not threading.current_thread():
            supervisor.join(timeout=_TERMINATION_GRACE_S)
        with self._lock:
            process = self._process
            self._process = None
            self._adopted = False
            if process is None:
                self._state = "stopped"
                self._close_log()
                return self.status()
            self._state = "stopping"
            self._terminate(process)
            self._close_log()
            self._state = "stopped"
            return self.status()

    # -- internals ---------------------------------------------------------

    def _start_owned_locked(self) -> None:
        """Spawn and wait for health; the caller holds the lock."""
        self._config.validate()
        self._state = "starting"
        log = self._open_log()
        try:
            process = self._spawn(self._config, log)
        except Exception as exc:
            self._close_log()
            self._state = "failed"
            self._last_error = f"llama-server could not be launched ({type(exc).__name__})"
            raise LlamaServerStartError(self._last_error) from exc
        self._process = process
        self._log_handle = log
        try:
            self._wait_until_ready(process)
        except LlamaServerError as exc:
            self._last_error = str(exc)
            self._terminate(process)
            self._process = None
            self._close_log()
            self._state = "failed"
            raise
        self._state = "running"
        self._started_at = self._clock()

    def _supervise(self) -> None:
        """Restart an owned process that exits, with backoff and a hard cap.

        Every attempt is bounded by the startup timeout and aborts promptly
        when ``stop()`` requests shutdown.
        """
        backoff = _RESTART_BACKOFF_S
        while not self._supervisor_stop.wait(_SUPERVISOR_INTERVAL_S):
            with self._lock:
                if self._supervisor_stop.is_set():
                    return
                process = self._process
                if process is None:
                    return
                code = process.poll()
                if code is None:
                    if (
                        self._started_at is not None
                        and self._clock() - self._started_at >= _STABLE_PERIOD_S
                    ):
                        self._restarts = 0
                        self._started_at = self._clock()
                    continue
                self._process = None
                self._close_log()
                if self._restarts >= _MAX_RESTARTS:
                    self._state = "failed"
                    self._last_error = (
                        f"llama-server exited with code {code}; restart limit reached"
                    )
                    return
                self._restarts += 1
                self._state = "restarting"
                self._last_error = f"llama-server exited with code {code}; restarting"
            if self._supervisor_stop.wait(backoff):
                return
            backoff = min(backoff * 2, _RESTART_BACKOFF_MAX_S)
            with self._lock:
                if self._supervisor_stop.is_set():
                    return
                try:
                    self._start_owned_locked()
                except LlamaServerError as exc:
                    self._last_error = str(exc)
                    if self._restarts >= _MAX_RESTARTS:
                        self._state = "failed"
                        return
                    self._state = "restarting"
                    continue
                self._last_error = None
                backoff = _RESTART_BACKOFF_S

    def _wait_until_ready(self, process: _Process) -> None:
        deadline = self._clock() + float(self._config.startup_timeout_s)
        while self._clock() < deadline:
            if self._supervisor_stop.is_set():
                raise LlamaServerStartError("llama-server startup was cancelled")
            code = process.poll()
            if code is not None:
                raise LlamaServerStartError(
                    f"llama-server exited with code {code} before becoming ready{self._log_tail()}"
                )
            if self._probe(self._config.health_url):
                return
            self._sleep(_POLL_INTERVAL_S)
        raise LlamaServerStartError(
            f"llama-server did not become healthy within "
            f"{float(self._config.startup_timeout_s):.0f}s{self._log_tail()}"
        )

    def _terminate(self, process: _Process) -> bool:
        """Terminate, then kill; return True only when exit was confirmed."""
        with contextlib.suppress(Exception):
            process.terminate()
        try:
            process.wait(timeout=_TERMINATION_GRACE_S)
            return True
        except subprocess.TimeoutExpired:
            pass
        except Exception:
            return False
        with contextlib.suppress(Exception):
            process.kill()
        try:
            process.wait(timeout=_TERMINATION_GRACE_S)
            return True
        except (subprocess.TimeoutExpired, Exception):
            self._last_error = "llama-server did not exit after terminate and kill"
            return False

    def _open_log(self) -> Any:
        if self._config.log_path is None:
            return subprocess.DEVNULL
        self._config.log_path.parent.mkdir(parents=True, exist_ok=True)
        return open(self._config.log_path, "w", encoding="utf-8", errors="replace")  # noqa: SIM115

    def _close_log(self) -> None:
        handle, self._log_handle = self._log_handle, None
        if handle is not None and handle is not subprocess.DEVNULL:
            with contextlib.suppress(Exception):
                handle.close()

    def _log_tail(self) -> str:
        path = self._config.log_path
        if path is None:
            return ""
        with contextlib.suppress(OSError):
            text = path.read_text(encoding="utf-8", errors="replace")
            tail = text[-_LOG_TAIL_CHARS:].strip()
            if tail:
                return f": {tail}"
        return ""

    def _default_spawn(self, config: LlamaServerConfig, log: Any) -> _Process:
        creationflags = 0
        if os.name == "nt":
            creationflags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
        return subprocess.Popen(  # noqa: S603 - validated absolute executable, no shell
            config.build_argv(),
            cwd=str(config.executable.parent),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=dict(os.environ),
            creationflags=creationflags,
        )
