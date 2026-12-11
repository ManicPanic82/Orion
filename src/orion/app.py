"""Application bootstrap for Orion Workstation.

Kept deliberately small: parse arguments, resolve settings and startup
registration, construct the Qt application and the main window, enforce a single
instance, and run the event loop. Nothing here performs inference, automation, or
network access in Phase 1.

Ordering matters. The single-instance check runs *before* the window is built, so a
second launch never flashes a duplicate tray icon or writes settings it does not own.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from orion import APP_NAME, ORG_NAME, __version__
from orion.config.paths import DATA_DIR_ENV_VAR, app_data_dir
from orion.config.settings import Settings
from orion.config.store import LoadResult, SettingsStore
from orion.core.client import CoreApiClient
from orion.core.tokens import TokenError, load_token
from orion.single_instance import SingleInstanceGuard
from orion.startup import (
    StartupController,
    StartupRegistration,
    WinRegApprovalBackend,
    WinRegBackend,
    resolve_launch_command,
)
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.main_window import MainWindow
from orion.ui.theme import build_stylesheet

__all__ = ["create_application", "main", "parse_args"]

log = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="orion-workstation",
        description=(
            "Orion Workstation: local-first Operations Centre with the resident agent "
            "connected through Orion Core."
        ),
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "Override the application data directory. Intended for testing and "
            "isolated runs; defaults to %APPDATA%\\Orion."
        ),
    )
    parser.add_argument(
        "--minimised",
        action="store_true",
        help=(
            "Start in the notification area without showing the window. Used by the "
            "Windows login autostart entry."
        ),
    )
    parser.add_argument(
        "--log-level",
        default="WARNING",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Console log verbosity (default: WARNING).",
    )
    parser.add_argument(
        "--core-mode",
        choices=["embedded", "remote"],
        default="embedded",
        help=(
            "embedded (default) runs Orion Core in this process; remote connects "
            "to a separately running 'python -m orion.core' process."
        ),
    )
    parser.add_argument(
        "--core-url",
        default=None,
        metavar="URL",
        help="Loopback Core API URL in remote mode (default: http://127.0.0.1:<core.port-file>).",
    )
    parser.add_argument(
        "--core-token-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="Bearer token file written by Orion Core (default: <data-dir>/core.token).",
    )
    parser.add_argument(
        "--core-port-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="File holding Core's bound port (default: <data-dir>/core.port).",
    )
    return parser.parse_args(argv)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def prepare_application(args: argparse.Namespace) -> QApplication:
    """Apply the run-time environment and return a configured ``QApplication``.

    This is the only part of startup that must happen before the single-instance
    check, because the guard's activation channel needs a Qt application object.
    """
    if args.data_dir is not None:
        os.environ[DATA_DIR_ENV_VAR] = str(args.data_dir)

    _configure_logging(args.log_level)

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(ORG_NAME)
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet())

    log.debug("application data directory: %s", app_data_dir())
    return app


def _read_endpoint_file(path: Path, label: str) -> str:
    """Read a Core handshake file; fail closed when it is missing or empty."""
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise RuntimeError(
            f"remote Core mode requires {label} at {path} ({type(error).__name__}); "
            "start 'python -m orion.core' first or use --core-mode embedded."
        ) from error
    if not value:
        raise RuntimeError(f"{label} at {path} is empty; refusing to connect unauthenticated.")
    return value


def build_provider(args: argparse.Namespace, settings: Settings | None = None) -> CoreStateProvider:
    """Compose the UI state provider for the requested Core mode."""
    if args.core_mode == "embedded":
        trainer = settings.trainer if settings is not None else None
        return CoreStateProvider(
            unsloth_model=trainer.unsloth_model if trainer is not None else None,
            unsloth_executable=trainer.unsloth_executable if trainer is not None else None,
            unsloth_output_root=trainer.unsloth_output_root if trainer is not None else None,
        )
    data_dir = app_data_dir()
    token_file = args.core_token_file or data_dir / "core.token"
    port_file = args.core_port_file or data_dir / "core.port"
    try:
        # Use the same versioned/DPAPI-aware helper as standalone Core. The
        # typed error never contains the token itself.
        token = load_token(token_file)
    except TokenError as error:
        raise RuntimeError(
            f"remote Core mode cannot read the Core token file at {token_file} "
            f"({type(error).__name__}); start 'python -m orion.core' first or use "
            "--core-mode embedded."
        ) from None
    if args.core_url:
        url = args.core_url
    else:
        port_text = _read_endpoint_file(port_file, "Core port file")
        try:
            port = int(port_text)
        except ValueError as error:
            raise RuntimeError(f"Core port file at {port_file} is not an integer") from error
        url = f"http://127.0.0.1:{port}"
    client = CoreApiClient(url, token=token)
    return CoreStateProvider(client=client)


def load_settings() -> tuple[SettingsStore, Settings, LoadResult]:
    store = SettingsStore()
    loaded = store.load()
    for problem in loaded.problems:
        log.warning("settings: %s", problem)
    return store, loaded.settings, loaded


def build_startup(store: SettingsStore, settings: Settings) -> StartupController:
    command = resolve_launch_command()
    log.info("login launch command: %s", command)
    return StartupController(
        StartupRegistration(WinRegBackend(), command, approval=WinRegApprovalBackend()),
        settings,
        store,
    )


def create_main_window(
    store: SettingsStore,
    settings: Settings,
    startup: StartupController | None = None,
    provider: CoreStateProvider | None = None,
) -> MainWindow:
    window = MainWindow(store=store, settings=settings, provider=provider, startup=startup)
    # The UI is a client of Core, not its owner: start the composed services at
    # bootstrap and stop them when the Qt application is about to exit.
    window.start_provider()
    app = QApplication.instance()
    if app is not None:
        app.setQuitOnLastWindowClosed(not window.tray_installed)
        app.aboutToQuit.connect(window.stop_provider)
    return window


def create_application(
    argv: list[str] | None = None,
) -> tuple[QApplication, MainWindow, SettingsStore, StartupController]:
    """Construct the Qt application and main window without entering the event loop.

    Exposed separately from :func:`main` so smoke tests and Qt tests can drive the
    real window without spawning a second process. It deliberately does *not* enforce
    single-instance exclusivity; that belongs to :func:`main`.
    """
    args = parse_args(argv)
    app = prepare_application(args)
    store, settings, _loaded = load_settings()
    startup = build_startup(store, settings)
    window = create_main_window(store, settings, startup, provider=build_provider(args, settings))
    return app, window, store, startup


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    app = prepare_application(args)

    guard = SingleInstanceGuard()
    if not guard.acquire():
        if not guard.notify_existing():
            log.warning("another Orion instance is running but did not respond")
        return 0

    store, settings, _loaded = load_settings()
    startup = build_startup(store, settings)
    window = create_main_window(store, settings, startup, provider=build_provider(args, settings))

    def _restore_window() -> None:
        log.info("activation requested by another launch; restoring the window")
        window.restore_from_tray()

    guard.activate_requested.connect(_restore_window)

    if args.minimised and window.tray_installed:
        log.info("starting minimised to the notification area")
    else:
        window.show()
        window.prompt_startup_if_needed()

    try:
        return app.exec()
    finally:
        guard.close()
