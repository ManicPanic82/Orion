"""One Orion Core per data directory: the OS-level lock must be exclusive."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from orion.config.paths import DATA_DIR_ENV_VAR
from orion.core.__main__ import CoreInstanceLock

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_lock_is_exclusive_until_released(tmp_path: Path) -> None:
    path = tmp_path / "core.lock"
    first = CoreInstanceLock(path)
    assert first.acquire() is True
    assert first.acquired is True
    assert path.exists()

    second = CoreInstanceLock(path)
    assert second.acquire() is False
    assert second.acquired is False

    first.release()
    assert first.acquired is False

    assert second.acquire() is True
    second.release()


def test_acquire_and_release_are_idempotent(tmp_path: Path) -> None:
    lock = CoreInstanceLock(tmp_path / "core.lock")
    assert lock.acquire() is True
    assert lock.acquire() is True
    lock.release()
    lock.release()
    assert lock.acquired is False


def test_second_core_exits_before_touching_handshake_files(tmp_path: Path) -> None:
    lock = CoreInstanceLock(tmp_path / "core.lock")
    assert lock.acquire() is True
    try:
        env = os.environ.copy()
        env[DATA_DIR_ENV_VAR] = str(tmp_path)
        env["PYTHONPATH"] = str(REPO_ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-m", "orion.core"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    finally:
        lock.release()

    assert result.returncode == 1, result.stderr
    assert "already running" in result.stderr
    # The second process must not overwrite the running Core's handshake state.
    assert not (tmp_path / "core.port").exists()
    assert not (tmp_path / "core.token").exists()
