"""Standalone Orion Core process entry point.

The Core can run without any UI. This entry starts the Core, serves its
authenticated loopback API, and keeps running until a stop is requested
(SIGTERM, SIGINT, or an injected stop).

A per-installation bearer token and the selected loopback port are written to
small files in the application data directory so a Workstation in *remote*
mode can connect without putting secrets on a command line or in settings.
The token file uses the versioned helper in :mod:`orion.core.tokens`: DPAPI on
Windows where available, otherwise plaintext with the reason recorded in the
file header. Only file paths and storage modes are displayed, never the token.
Same-user processes can still read those files: this is the documented
residual local threat, not OS-grade isolation. Do not run Core elevated.

Standalone Core also owns a versioned SQLite event archive at
``<data-dir>/events.db``. It records notifications across restarts; the SQLite
task/approval stores remain authoritative. Embedded Core stays in-memory unless
a caller injects an archive explicitly.

An OS-level exclusive lock on a file in the same data directory is acquired
*before* binding the port or touching the handshake files. A second Core exits
immediately rather than stealing the port or overwriting the live token/port
state of the running instance.
"""

from __future__ import annotations

import argparse
import os
import secrets
import signal
import sys
import threading
from pathlib import Path

from orion.config.paths import ensure_data_dir
from orion.core.event_archive import EventArchive
from orion.core.service import OrionCore
from orion.core.tokens import load_token, save_token

__all__ = ["CoreInstanceLock", "main", "parse_args"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="orion-core", description="Orion Core background process."
    )
    parser.add_argument("--version", default="0.1.0")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument(
        "--token-file",
        type=Path,
        default=None,
        help="Bearer token file (default: <data-dir>/core.token). Created if absent.",
    )
    parser.add_argument(
        "--port-file",
        type=Path,
        default=None,
        help="File recording the bound loopback port (default: <data-dir>/core.port).",
    )
    return parser.parse_args(argv)


class CoreInstanceLock:
    """Non-blocking OS-level exclusive lock on a file in the Core data dir.

    Windows uses ``msvcrt`` byte-range locking; other platforms use ``flock``.
    The descriptor stays open for the lifetime of the Core, so the lock is also
    released by the OS if the process dies. ``acquire`` is idempotent for one
    object and returns ``False`` (rather than raising) when another instance
    holds the lock.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._fd: int | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def acquired(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Claim the lock, returning False if another Core already holds it."""
        if self._fd is not None:
            return True
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            # msvcrt byte-range locks are defined over real bytes; ensure the
            # file is non-empty before locking its first byte.
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"orion-core\n")
            os.lseek(descriptor, 0, os.SEEK_SET)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - exercised on POSIX runners
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            return False
        self._fd = descriptor
        return True

    def release(self) -> None:
        """Release the lock and close its descriptor. Safe to call twice."""
        descriptor, self._fd = self._fd, None
        if descriptor is None:
            return
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover - exercised on POSIX runners
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def main(argv: list[str] | None = None, *, stop_event: threading.Event | None = None) -> int:
    """Run Core until stop is requested.

    ``stop_event`` is an optional injection point for hosts/tests; a normal
    process creates its own event and installs SIGTERM/SIGINT handlers.
    """
    args = parse_args(argv)
    data_dir = ensure_data_dir()
    lock = CoreInstanceLock(data_dir / "core.lock")
    if not lock.acquire():
        # Exit before reading or writing the handshake files, so a second Core
        # cannot overwrite the token/port state of the running instance.
        print(
            f"Orion Core is already running for data directory {data_dir}. "
            "Only one Core instance may use a data directory; start another with "
            "a separate ORION_DATA_DIR.",
            file=sys.stderr,
        )
        return 1
    archive: EventArchive | None = None
    try:
        archive = EventArchive(data_dir / "events.db")
        token_file = args.token_file or data_dir / "core.token"
        port_file = args.port_file or data_dir / "core.port"
        if token_file.exists():
            # Legacy plaintext files are still readable; corrupt/empty files
            # fail closed rather than silently regenerating a bearer token.
            token = load_token(token_file)
        else:
            token = secrets.token_urlsafe(32)
            save_token(token_file, token, prefer_credential_manager=True)

        core = OrionCore(
            version=args.version,
            host=args.host,
            port=args.port,
            token=token,
            event_archive=archive,
        )
        if stop_event is None:
            stop_event = threading.Event()

            def _request_stop(*_args: object) -> None:
                stop_event.set()

            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    signal.signal(sig, _request_stop)
                except (ValueError, OSError):  # pragma: no cover - non-main-thread hosts
                    break

        core.start()
        bound_port = core.api.port
        port_file.write_text(f"{bound_port}\n", encoding="utf-8")
        try:
            # Persistent lifetime: block until a stop is requested (SIGTERM/SIGINT
            # or an injected stop). There is deliberately no idle timeout: the
            # service is resident while the platform is running.
            stop_event.wait()
        finally:
            core.stop()
            if port_file.exists() and port_file.read_text(encoding="utf-8").strip() == str(
                bound_port
            ):
                port_file.unlink()
    finally:
        if archive is not None:
            archive.close()
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
