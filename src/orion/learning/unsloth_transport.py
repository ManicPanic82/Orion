"""Unsloth trainer transport for Orion Evolution.

This adapter implements the transport contract consumed by
:class:`orion.learning.connector_real.RealTrainerConnector`. It drives the
locally installed Unsloth CLI (``unsloth train``) as a background process and
translates its process lifecycle into the strict response shapes the connector
validates.

Nothing here fabricates a training result: a run is ``running`` while the
process lives, ``completed`` only after a zero exit status, and ``failed`` with
the real exit code otherwise. Metrics are parsed from the actual trainer log and
may legitimately be empty.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orion.learning.connector_real import (
    TrainerConfigError,
    TrainerResponseError,
    TrainerUnavailableError,
)

__all__ = ["UnslothTrainerTransport", "discover_unsloth_executable"]

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_DEFAULT_TERMINATION_GRACE_S = 10.0
_MAX_LOG_TAIL_CHARS = 2_000
_METRIC_SCAN_CHARS = 40_000
_METRIC_NAMES = frozenset(
    {
        "accuracy",
        "epoch",
        "eval_loss",
        "loss",
        "train_loss",
        "train_runtime",
        "train_samples_per_second",
    }
)
_METRIC_RE = re.compile(
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(?P<value>[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)"
)

# TrainingRun.config keys that map onto documented ``unsloth train`` options.
_CONFIG_FLAGS: dict[str, str] = {
    "batch_size": "--batch-size",
    "learning_rate": "--learning-rate",
    "lora_alpha": "--lora-alpha",
    "lora_dropout": "--lora-dropout",
    "lora_r": "--lora-r",
    "max_seq_length": "--max-seq-length",
    "max_steps": "--max-steps",
    "num_epochs": "--num-epochs",
    "save_steps": "--save-steps",
    "seed": "--random-seed",
    "target_modules": "--target-modules",
    "warmup_steps": "--warmup-steps",
    "weight_decay": "--weight-decay",
}
_CONFIG_BOOL_FLAGS: dict[str, str] = {
    "load_in_4bit": "--load-in-4bit",
    "packing": "--packing",
    "train_on_completions": "--train-on-completions",
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def discover_unsloth_executable() -> Path | None:
    """Find a local Unsloth CLI without importing the Unsloth package."""
    candidates: list[Path] = []
    configured = os.environ.get("ORION_UNSLOTH_EXE", "").strip()
    if configured:
        candidates.append(Path(configured))
    home = Path.home() / ".unsloth" / "studio" / "bin"
    candidates.extend(home / name for name in ("unsloth.exe", "unsloth.cmd", "unsloth"))
    found = shutil.which("unsloth")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


@dataclass(slots=True)
class _Job:
    process: subprocess.Popen[bytes]
    run_dir: Path
    log_path: Path
    log_handle: Any
    started_at: str = field(default_factory=_utc_now)
    cancelled: bool = False


class UnslothTrainerTransport:
    """Transport callable that runs ``unsloth train`` as a managed subprocess.

    ``model`` names the base model when a run's config does not. A dataset is
    resolved from ``run.config['dataset_path']``, an injected
    ``dataset_resolver``, or the durable Orion learning store.
    """

    is_mock = False

    def __init__(
        self,
        *,
        model: str = "",
        executable: str | Path | None = None,
        output_root: str | Path | None = None,
        dataset_resolver: Callable[[Mapping[str, Any]], str | Path | None] | None = None,
        learning_store_path: str | Path | None = None,
        extra_args: Sequence[str] = (),
        command_prefix: Sequence[str] | None = None,
        termination_grace_s: float = _DEFAULT_TERMINATION_GRACE_S,
    ) -> None:
        if dataset_resolver is not None and not callable(dataset_resolver):
            raise TrainerConfigError("dataset_resolver must be callable or None")
        if termination_grace_s <= 0:
            raise TrainerConfigError("termination_grace_s must be positive")
        self._model = str(model or "").strip()
        self._output_root = Path(output_root) if output_root is not None else None
        self._dataset_resolver = dataset_resolver
        self._learning_store_path = (
            Path(learning_store_path) if learning_store_path is not None else None
        )
        self._extra_args = tuple(str(arg) for arg in extra_args)
        self._command_prefix = tuple(str(part) for part in command_prefix or ())
        self._termination_grace_s = float(termination_grace_s)
        self._jobs: dict[str, _Job] = {}
        self._lock = threading.RLock()

        self._executable: Path | None = None
        if executable is not None:
            path = Path(executable)
            if not path.is_file():
                raise TrainerConfigError(f"unsloth executable does not exist: {path}")
            self._executable = path
        elif not self._command_prefix:
            self._executable = discover_unsloth_executable()

    # -- availability -----------------------------------------------------

    @property
    def is_available(self) -> bool:
        return bool(self._command_prefix) or self._executable is not None

    @property
    def unavailable_reason(self) -> str:
        if self.is_available:
            return ""
        return "the Unsloth CLI was not found; install Unsloth Studio or set ORION_UNSLOTH_EXE"

    def _require_available(self) -> None:
        if not self.is_available:
            raise TrainerUnavailableError(
                "unsloth trainer is unavailable", reason=self.unavailable_reason
            )

    # -- transport contract ------------------------------------------------

    def __call__(
        self,
        request: Mapping[str, Any],
        *,
        timeout_s: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self._require_available()
        if not isinstance(request, Mapping):
            raise TrainerResponseError("trainer request must be a mapping")
        operation = str(request.get("op", "") or "")
        if operation == "submit":
            return self._submit(request)
        if operation in {"status", "cancel"}:
            run_id = str(request.get("run_id", "") or "")
            return self._status(run_id, cancel=operation == "cancel")
        raise TrainerResponseError(
            "unsupported trainer operation", details={"operation": operation}
        )

    # -- operations --------------------------------------------------------

    def _submit(self, request: Mapping[str, Any]) -> dict[str, Any]:
        run = request.get("run")
        if not isinstance(run, Mapping):
            raise TrainerResponseError("submit request has no run mapping")
        run_id = str(run.get("run_id", "") or "")
        if not run_id:
            raise TrainerResponseError("submit request run has no run_id")
        with self._lock:
            existing = self._jobs.get(run_id)
            if existing is not None and existing.process.poll() is None:
                raise TrainerResponseError(
                    "trainer run is already active", details={"run_id": run_id}
                )

        run_dir = self._run_dir(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        model = self._resolve_model(run)
        dataset_path = self._resolve_dataset(run, run_dir)
        command = self._build_command(run, model, dataset_path, run_dir)

        log_path = run_dir / "trainer.log"
        log_handle = open(log_path, "w", encoding="utf-8", errors="replace")  # noqa: SIM115
        creationflags = 0
        if os.name == "nt":
            creationflags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
        try:
            process = subprocess.Popen(  # noqa: S603 - explicit local executable, no shell
                command,
                cwd=str(run_dir),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                env=dict(os.environ),
                creationflags=creationflags,
            )
        except OSError as error:
            log_handle.close()
            raise TrainerUnavailableError(
                f"unsloth could not be started ({type(error).__name__})",
                reason=str(error),
            ) from error

        job = _Job(process=process, run_dir=run_dir, log_path=log_path, log_handle=log_handle)
        with self._lock:
            self._jobs[run_id] = job
        return {"run_id": run_id, "status": "running", "started_at": job.started_at}

    def _status(self, run_id: str, *, cancel: bool) -> dict[str, Any]:
        if not run_id:
            raise TrainerResponseError("trainer operation requires a run_id")
        with self._lock:
            job = self._jobs.get(run_id)
        if job is None:
            raise TrainerResponseError(
                "trainer run is not tracked by this transport",
                details={"reason_code": "unknown_run"},
            )

        code = job.process.poll()
        if cancel and code is None:
            job.cancelled = True
            self._terminate(job)
            code = job.process.poll()
            if code is None:  # pragma: no cover - terminate/kill is bounded
                raise TrainerResponseError("unsloth process did not exit after termination")
            self._close_log(job)
            return {
                "run_id": run_id,
                "status": "cancelled",
                "finished_at": _utc_now(),
            }

        if code is None:
            return {"run_id": run_id, "status": "running", "started_at": job.started_at}

        self._close_log(job)
        if job.cancelled:
            return {
                "run_id": run_id,
                "status": "cancelled",
                "finished_at": _utc_now(),
            }
        if code == 0:
            return {
                "run_id": run_id,
                "status": "completed",
                "output_path": str(job.run_dir),
                "finished_at": _utc_now(),
                "metrics": self._parse_metrics(job.log_path),
            }
        tail = self._log_tail(job.log_path)
        return {
            "run_id": run_id,
            "status": "failed",
            "finished_at": _utc_now(),
            "error": (f"unsloth exited with code {code}" + (f": {tail}" if tail else ""))[:1_800],
        }

    def _terminate(self, job: _Job) -> None:
        process = job.process
        if os.name == "nt":
            # A training run may spawn dataloader children; terminate the tree.
            subprocess.run(  # noqa: S603, S607 - standard Windows utility
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:  # pragma: no cover - Windows is the supported platform
            process.terminate()
        try:
            process.wait(timeout=self._termination_grace_s)
        except subprocess.TimeoutExpired:
            process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=self._termination_grace_s)

    # -- command and artifact resolution ----------------------------------

    def _run_dir(self, run_id: str) -> Path:
        if (
            not run_id
            or run_id in {".", ".."}
            or any(sep in run_id for sep in ("/", "\\", ":", "\x00"))
        ):
            raise TrainerResponseError(
                "invalid run_id for unsloth output directory", details={"run_id": run_id}
            )
        if self._output_root is None:
            from orion.config.paths import app_data_dir

            root = app_data_dir() / "unsloth_runs"
        else:
            root = self._output_root
        resolved_root = root.resolve()
        candidate = (root / run_id).resolve()
        if candidate.parent != resolved_root:
            raise TrainerResponseError(
                "run_id escapes unsloth output root", details={"run_id": run_id}
            )
        return root / run_id

    def _resolve_model(self, run: Mapping[str, Any]) -> str:
        config = run.get("config")
        config = config if isinstance(config, Mapping) else {}
        for key in ("model", "base_model", "model_name"):
            value = config.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        if self._model:
            return self._model
        raise TrainerConfigError(
            "no base model is configured for Unsloth training",
            details={
                "hint": "set LearningManager config['model'] or UnslothTrainerTransport(model=...)"
            },
        )

    def _resolve_dataset(self, run: Mapping[str, Any], run_dir: Path) -> Path:
        config = run.get("config")
        config = config if isinstance(config, Mapping) else {}

        explicit = config.get("dataset_path")
        if isinstance(explicit, str) and explicit.strip():
            path = Path(explicit)
            if not path.is_file():
                raise TrainerConfigError(f"dataset_path does not exist: {path}")
            return path

        if self._dataset_resolver is not None:
            resolved = self._dataset_resolver(run)
            if resolved:
                path = Path(resolved)
                if not path.is_file():
                    raise TrainerConfigError(f"resolved dataset does not exist: {path}")
                return path

        if self._learning_store_path is not None:
            path = self._write_dataset_from_store(run, run_dir)
            if path is not None:
                return path

        raise TrainerConfigError(
            "no dataset is available for Unsloth training",
            details={
                "hint": (
                    "inject dataset_resolver, set run.config['dataset_path'], "
                    "or configure a durable learning store"
                )
            },
        )

    def _write_dataset_from_store(self, run: Mapping[str, Any], run_dir: Path) -> Path | None:
        from orion.learning.store import LearningStore

        dataset_id = str(run.get("dataset_id", "") or "")
        try:
            state = LearningStore(self._learning_store_path).load()
        except Exception as error:  # noqa: BLE001 - reported as a configuration failure
            raise TrainerConfigError(
                f"learning store could not be read: {type(error).__name__}"
            ) from error
        dataset = state.datasets.get(dataset_id)
        if dataset is None:
            return None
        path = run_dir / "dataset.jsonl"
        path.write_text(_dataset_as_conversations(dataset), encoding="utf-8")
        return path

    def _build_command(
        self, run: Mapping[str, Any], model: str, dataset_path: Path, run_dir: Path
    ) -> list[str]:
        if self._command_prefix:
            command = list(self._command_prefix)
        else:
            assert self._executable is not None
            executable = str(self._executable)
            if os.name == "nt" and self._executable.suffix.lower() in {".cmd", ".bat"}:
                command = ["cmd", "/c", executable, "train"]
            else:
                command = [executable, "train"]
        command.extend(
            [
                "--model",
                model,
                "--local-dataset",
                str(dataset_path),
                "--format-type",
                "conversational",
                "--output-dir",
                str(run_dir),
            ]
        )
        config = run.get("config")
        config = config if isinstance(config, Mapping) else {}
        for key, flag in _CONFIG_FLAGS.items():
            value = config.get(key)
            if isinstance(value, (bool, dict, list)) or value is None:
                continue
            command.extend([flag, str(value)])
        for key, flag in _CONFIG_BOOL_FLAGS.items():
            value = config.get(key)
            if isinstance(value, bool):
                command.append(flag if value else f"--no-{flag[2:]}")
        command.extend(self._extra_args)
        if (
            not self._command_prefix
            and os.name == "nt"
            and self._executable is not None
            and self._executable.suffix.lower() in {".cmd", ".bat"}
        ):
            _cmd_meta = set('&|^%<>\r\n"')
            for arg in command[4:]:
                if any(ch in _cmd_meta for ch in arg):
                    raise TrainerConfigError(
                        "unsafe character in unsloth argument for Windows batch wrapper"
                    )
        return command

    # -- log helpers -------------------------------------------------------

    @staticmethod
    def _close_log(job: _Job) -> None:
        if not job.log_handle.closed:
            job.log_handle.close()

    @staticmethod
    def _log_tail(path: Path) -> str:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-_MAX_LOG_TAIL_CHARS:].strip()

    @staticmethod
    def _parse_metrics(path: Path) -> dict[str, Any]:
        """Extract only recognised, finite metrics from the real trainer log."""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[-_METRIC_SCAN_CHARS:]
        except OSError:
            return {}
        metrics: dict[str, Any] = {}
        for match in _METRIC_RE.finditer(text):
            name = match.group("name")
            if name not in _METRIC_NAMES:
                continue
            try:
                value = float(match.group("value"))
            except ValueError:
                continue
            if math.isfinite(value):
                metrics[name] = value
        return metrics


def _dataset_as_conversations(dataset: Any) -> str:
    """Render an Orion dataset as Unsloth 'conversational' JSONL rows.

    Only the training split is emitted when the dataset declares one: held-out
    evaluation examples must never leak into fine-tuning.
    """
    train_ids = set(getattr(dataset, "train_ids", ()) or ())
    lines: list[str] = []
    for example in dataset.examples:
        if train_ids and example.example_id not in train_ids:
            continue
        row = {
            "conversations": [
                {"role": "user", "content": json.dumps(example.input, sort_keys=True)},
                {"role": "assistant", "content": json.dumps(example.output, sort_keys=True)},
            ]
        }
        lines.append(json.dumps(row))
    return "\n".join(lines)
