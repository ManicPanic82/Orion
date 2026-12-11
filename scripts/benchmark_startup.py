"""Measure Workstation startup cost offscreen, without showing a window.

Usage: .\\.venv\\Scripts\\python.exe scripts\\benchmark_startup.py

Each measurement constructs a fresh MainWindow against an isolated data
directory. The reported number is wall-clock construction time; it includes
page construction and any hardware collection those pages start eagerly.
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_DATA_DIR = tempfile.mkdtemp(prefix="orion-benchmark-")
os.environ["ORION_DATA_DIR"] = _DATA_DIR

from PySide6.QtWidgets import QApplication  # noqa: E402

from orion.config.settings import Settings  # noqa: E402
from orion.config.store import SettingsStore  # noqa: E402
from orion.mock.state_provider import MockStateProvider  # noqa: E402
from orion.ui.core_state_provider import CoreStateProvider  # noqa: E402
from orion.ui.main_window import MainWindow  # noqa: E402


def measure(label: str, factory: Callable[[], object], index: int) -> float:
    app = QApplication.instance() or QApplication([])
    store = SettingsStore(Path(_DATA_DIR) / f"{label}-{index}.json")
    started = time.perf_counter()
    window = MainWindow(store, Settings(), provider=factory(), tray_available=lambda: False)
    elapsed = time.perf_counter() - started
    # Let eager hardware workers finish before the window is destroyed.
    monitor = window._pages.get("system_monitor")
    pool = getattr(monitor, "_pool", None)
    if pool is not None:
        pool.waitForDone(120_000)
    app.processEvents()
    window.close()
    print(f"{label:24s} {elapsed * 1000:9.1f} ms")
    return elapsed


def main() -> int:
    measure("warmup", MockStateProvider, 0)
    measure("mock-provider", MockStateProvider, 1)
    measure("core-provider", CoreStateProvider, 1)
    measure("mock-provider-again", MockStateProvider, 2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
