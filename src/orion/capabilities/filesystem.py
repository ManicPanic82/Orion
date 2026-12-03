"""Bounded filesystem capabilities for configured Orion workspaces."""

from __future__ import annotations

import contextlib
import ctypes
import difflib
import hashlib
import os
import re
import stat
import tempfile
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from orion.capabilities.models import Capability, IdempotencyClass, RiskLevel
from orion.capabilities.registry import CapabilityRegistry

MAX_PATH_CHARS = 4096
MAX_FILE_BYTES = 256 * 1024
MAX_WRITE_BYTES = 64 * 1024
MAX_TEXT_CHARS = 20_000
MAX_DIRECTORY_ENTRIES = 200
MAX_SEARCH_FILES = 300
MAX_SEARCH_DEPTH = 8
MAX_SEARCH_RESULTS = 100
MAX_SEARCH_BYTES = 10 * 1024 * 1024

# Declared output contracts. These let the executor validate real handler
# results before a task can claim verified success. `additionalProperties` is
# allowed because cancelled operations legitimately return a reduced shape; the
# always-present fields below are required and type-checked.
_PATH_OUT = {"type": "string", "minLength": 0, "maxLength": MAX_PATH_CHARS}
_LIST_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "entries": {"type": "array"},
        "omitted": {"type": "integer", "minimum": 0},
        "truncated": {"type": "boolean"},
        "cancelled": {"type": "boolean"},
    },
    "required": ["entries"],
    "additionalProperties": True,
}
_METADATA_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "path": _PATH_OUT,
        "type": {"type": "string", "enum": ["file", "directory"]},
        # size_bytes is deliberately not type-constrained: it is None for
        # directories by design, and this validator has no union type.
        "modified_utc": {"type": "string"},
        "suffix": {"type": "string"},
    },
    "required": ["path", "type"],
    "additionalProperties": True,
}
_READ_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "path": _PATH_OUT,
        "content": {"type": "string", "maxLength": MAX_TEXT_CHARS + 1},
        "bytes_read": {"type": "integer", "minimum": 0},
        "truncated": {"type": "boolean"},
        "redaction_applied": {"type": "boolean"},
        "cancelled": {"type": "boolean"},
    },
    "required": ["path"],
    "additionalProperties": True,
}
_SEARCH_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {"type": "array"},
        "scanned_files": {"type": "integer", "minimum": 0},
        "truncated": {"type": "boolean"},
    },
    "required": ["matches", "scanned_files"],
    "additionalProperties": True,
}
_WRITE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "path": _PATH_OUT,
        "created": {"type": "boolean"},
        "modified": {"type": "boolean"},
        "bytes_written": {"type": "integer", "minimum": 0},
        "recovery_status": {"type": "string"},
        "recovery_path": {"type": "string"},
        "cancelled": {"type": "boolean"},
    },
    "required": ["path"],
    "additionalProperties": True,
}
_TEXT_SUFFIXES = frozenset(
    {
        ".txt", ".md", ".rst", ".py", ".json", ".yaml", ".yml", ".toml",
        ".ini", ".cfg", ".csv", ".log", ".html", ".css", ".js", ".ts",
        ".xml", ".sql", ".ps1", ".bat", ".sh", ".properties", ".conf",
    }
)
_TEXT_NAMES = frozenset({"readme", "license", "dockerfile", ".gitignore", ".gitattributes"})
_SENSITIVE_PARTS = (
    ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".env", "secret",
    "credential", "password", "passwd", "token", "private_key", "private-key",
    "id_rsa", "id_ed25519", "keystore", "wallet",
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?im)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret)\b\s*[:=]\s*)(['\"]?)[^\s,;}\"']+",
)
_TOKEN_PATTERNS = (
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
)


def _is_sensitive(path: Path) -> bool:
    for part in path.parts:
        lower = part.casefold()
        if any(token in lower for token in _SENSITIVE_PARTS):
            return True
    return False


def _redact(text: str) -> str:
    result = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", text)
    for pattern in _TOKEN_PATTERNS:
        result = pattern.sub("[REDACTED]", result)
    return result


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def is_reparse_point(path: Path) -> bool:
    """Public configuration hook to reject a redirected default workspace."""
    return _is_reparse(path)


def _inside(path: Path, root: Path) -> bool:
    try:
        path_text = os.path.normcase(str(path))
        root_text = os.path.normcase(str(root))
        return os.path.commonpath((path_text, root_text)) == root_text
    except ValueError:
        return False


def _to_plain_path(value: str) -> Path:
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value)


class WorkspaceAccessError(ValueError):
    """A path or filesystem object is outside the safe workspace contract."""


class WorkspaceCapabilities:
    """Read and controlled-write operations limited to canonical workspace roots."""

    def __init__(self, allowed_roots: tuple[str | Path, ...]) -> None:
        if not allowed_roots or len(allowed_roots) > 32:
            raise ValueError("one to 32 filesystem workspace roots are required")
        roots: list[Path] = []
        for raw in allowed_roots:
            path = Path(raw)
            if not path.is_absolute() or ".." in path.parts:
                raise ValueError(f"workspace root must be an absolute normalized path: {raw!r}")
            try:
                root = path.resolve(strict=True)
            except (OSError, RuntimeError) as error:
                raise ValueError(f"workspace root is unavailable: {raw!r}") from error
            if not root.is_dir():
                raise ValueError(f"workspace root is not a directory: {raw!r}")
            if root not in roots:
                roots.append(root)
        self.roots = tuple(roots)
        self._write_locks = tuple(threading.RLock() for _ in range(64))

    def _resolve(self, raw: object) -> tuple[Path, Path]:
        if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH_CHARS or "\x00" in raw:
            raise WorkspaceAccessError("path must be non-empty bounded text")
        supplied = Path(raw)
        if ".." in supplied.parts:
            raise WorkspaceAccessError("parent traversal segments are not allowed")
        candidates = (
            (supplied,)
            if supplied.is_absolute()
            else tuple(root / supplied for root in self.roots)
        )
        for candidate in candidates:
            try:
                resolved = candidate.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            root = next((allowed for allowed in self.roots if _inside(resolved, allowed)), None)
            if root is None:
                continue
            # Refuse links/junctions at every existing component. Final-handle
            # checks below close the check/open race for the object itself.
            relative = (
                candidate.relative_to(root)
                if _inside(candidate, root)
                else resolved.relative_to(root)
            )
            cursor = root
            if _is_reparse(cursor):
                raise WorkspaceAccessError("workspace root cannot be a reparse point")
            for part in relative.parts:
                cursor = cursor / part
                if _is_reparse(cursor):
                    raise WorkspaceAccessError("symbolic links and junctions are not followed")
            return resolved, root
        raise WorkspaceAccessError("path is missing or outside configured workspaces")

    @staticmethod
    @contextlib.contextmanager
    def _guard(path: Path, root: Path, *, directory: bool = False) -> Iterator[Path]:
        """Hold a no-delete-share Windows handle and verify its final target."""
        if os.name != "nt":  # pragma: no cover - Windows is the target platform
            final = path.resolve(strict=True)
            if not _inside(final, root):
                raise WorkspaceAccessError("resolved path is outside configured workspaces")
            yield final
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        create_file.restype = ctypes.c_void_p
        get_final = kernel32.GetFinalPathNameByHandleW
        get_final.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        get_final.restype = ctypes.c_uint32
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        handles: list[int] = []
        flags = 0x02000000 if directory else 0  # FILE_FLAG_BACKUP_SEMANTICS
        native_path = str(path)
        if not native_path.startswith("\\\\?\\"):
            native_path = "\\\\?\\" + native_path
        share_mode = 0x00000003 if directory else 0x00000001
        handle = create_file(native_path, 0x80000000, share_mode, None, 3, flags, None)
        if handle == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_last_error(), "workspace object could not be opened safely")
        handles.append(handle)
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = get_final(handle, buffer, len(buffer), 0)
            if not length or length >= len(buffer):
                raise OSError(ctypes.get_last_error(), "could not verify opened workspace path")
            final = _to_plain_path(buffer.value)
            if not _inside(final, root):
                raise WorkspaceAccessError("opened object resolves outside configured workspaces")
            yield final
        finally:
            for opened in reversed(handles):
                close_handle(opened)

    def _relative(self, path: Path, root: Path) -> str:
        return path.relative_to(root).as_posix() or "."

    def _target(self, raw: object) -> tuple[Path, Path, Path]:
        """Resolve a not-yet-created target through its already-validated parent."""
        if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH_CHARS or "\x00" in raw:
            raise WorkspaceAccessError("path must be non-empty bounded text")
        supplied = Path(raw)
        if ".." in supplied.parts or not supplied.name or supplied.name in {".", ".."}:
            raise WorkspaceAccessError("target path is invalid")
        parent_raw = str(supplied.parent) if supplied.is_absolute() else str(supplied.parent)
        if parent_raw in {"", "."}:
            parent_raw = "."
        parent, root = self._resolve(parent_raw)
        relative_target = parent.relative_to(root) / supplied.name
        if _is_sensitive(relative_target):
            raise WorkspaceAccessError("sensitive paths are not available to file capabilities")
        target = parent / supplied.name
        if _is_reparse(target):
            raise WorkspaceAccessError("symbolic links and junctions are not followed")
        return target, root, parent

    def _content_bytes(self, raw: object) -> bytes:
        if not isinstance(raw, str):
            raise WorkspaceAccessError("content must be text")
        if len(raw) > MAX_TEXT_CHARS or not raw:
            raise WorkspaceAccessError(f"content must contain 1 to {MAX_TEXT_CHARS} characters")
        try:
            data = raw.encode("utf-8", errors="strict")
        except UnicodeEncodeError as error:
            raise WorkspaceAccessError("content is not valid UTF-8 text") from error
        if len(data) > MAX_WRITE_BYTES:
            raise WorkspaceAccessError(f"content exceeds {MAX_WRITE_BYTES} byte write limit")
        if "\x00" in raw:
            raise WorkspaceAccessError("binary content is not supported")
        return data

    def _prepare_create_file(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        target, _root, _parent = self._target(arguments.get("path"))
        if not _is_text_suffix(target):
            raise WorkspaceAccessError("file type is not supported for text operations")
        data = self._content_bytes(arguments.get("content"))
        if target.exists():
            raise WorkspaceAccessError("target already exists; create never overwrites")
        preview = (
            f"Create text file: {target.name} ({len(data)} UTF-8 bytes)\n"
            + "\n".join("+ " + line for line in arguments["content"].splitlines())
        )
        return arguments, preview[:12000]

    def _prepare_replace_file(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        target, root, _parent = self._target(arguments.get("path"))
        self._require_text_file(target, target.relative_to(root))
        proposed = arguments.get("content")
        self._content_bytes(proposed)
        if not target.exists():
            raise WorkspaceAccessError("modification target does not exist")
        with self._guard(target, root) as final:
            if not stat.S_ISREG(final.stat().st_mode):
                raise WorkspaceAccessError("modification target is not a regular file")
            if final.stat().st_size > MAX_FILE_BYTES:
                raise WorkspaceAccessError(f"file exceeds {MAX_FILE_BYTES} byte read limit")
            previous = _read_bounded(final, None)
        if previous is None:
            raise WorkspaceAccessError("could not read modification target")
        old_text = _decode_text(previous)
        current_hash = hashlib.sha256(previous).hexdigest()
        normalized = dict(arguments)
        normalized["expected_sha256"] = current_hash
        diff = difflib.unified_diff(
            old_text.splitlines(),
            proposed.splitlines(),
            fromfile=f"a/{target.name}",
            tofile=f"b/{target.name}",
            lineterm="",
        )
        preview = "\n".join(list(diff)[:300])
        if len(preview) > 11000:
            preview = preview[:11000] + "\nâ€¦ preview truncated â€¦"
        return normalized, preview or f"No text changes proposed for {target.name}."

    def _prepare_create_directory(
        self, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], str]:
        target, _root, _parent = self._target(arguments.get("path"))
        if target.exists():
            raise WorkspaceAccessError("target already exists; directory creation is non-recursive")
        return arguments, f"Create one directory: {target.name}"

    def create_text_file(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        target, root, parent = self._target(arguments["path"])
        self._require_text_file(target, target.relative_to(root))
        data = self._content_bytes(arguments["content"])
        if target.exists():
            raise WorkspaceAccessError("target already exists; create never overwrites")
        if cancel_event is not None and cancel_event.is_set():
            return {"path": self._relative(target, root), "cancelled": True, "created": False}
        with self._guard(parent, root, directory=True) as final_parent:
            if (final_parent / target.name).exists() or _is_reparse(final_parent / target.name):
                raise WorkspaceAccessError("target already exists or became a reparse point")
            temp_path = _write_temporary(final_parent, data, cancel_event)
            if temp_path is None:
                return {"path": self._relative(target, root), "cancelled": True, "created": False}
            try:
                if cancel_event is not None and cancel_event.is_set():
                    return {"path": self._relative(target, root), "cancelled": True,
                            "created": False}
                # Hard-link publication is atomic and fails if a target appeared;
                # the temporary and destination are guaranteed to share a directory.
                os.link(temp_path, final_parent / target.name)
            except FileExistsError as error:
                raise WorkspaceAccessError(
                    "target already exists; create never overwrites"
                ) from error
            finally:
                with contextlib.suppress(OSError):
                    temp_path.unlink()
        return {
            "path": self._relative(target, root), "created": True,
            "bytes_written": len(data), "recovery_status": "not_required",
        }

    def replace_text_file(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        target, _root, _parent = self._target(arguments["path"])
        lock_index = hash(os.path.normcase(str(target))) % len(self._write_locks)
        with self._write_locks[lock_index]:
            return self._replace_text_file_locked(arguments, cancel_event=cancel_event)

    def _replace_text_file_locked(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        target, root, parent = self._target(arguments["path"])
        self._require_text_file(target, target.relative_to(root))
        data = self._content_bytes(arguments["content"])
        expected = arguments["expected_sha256"]
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise WorkspaceAccessError("a validated target digest is required")
        if cancel_event is not None and cancel_event.is_set():
            return {"path": self._relative(target, root), "cancelled": True, "modified": False}
        original = _read_workspace_file(target, root)
        if hashlib.sha256(original).hexdigest() != expected:
            raise WorkspaceAccessError(
                "modification target changed after review; create a new plan"
            )
        with self._guard(parent, root, directory=True) as final_parent:
            final_target = final_parent / target.name
            if _is_reparse(final_target) or not final_target.is_file():
                raise WorkspaceAccessError("modification target is missing or redirected")
            current = _read_workspace_file(final_target, root)
            if hashlib.sha256(current).hexdigest() != expected:
                raise WorkspaceAccessError(
                    "modification target changed after review; create a new plan"
                )
            temp_path = _write_temporary(final_parent, data, cancel_event)
            if temp_path is None:
                return {"path": self._relative(target, root), "cancelled": True, "modified": False}
            backup = final_parent / f".orion-recovery-{uuid.uuid4().hex}.txt"
            try:
                if cancel_event is not None and cancel_event.is_set():
                    return {"path": self._relative(target, root), "cancelled": True,
                            "modified": False}
                latest = _read_workspace_file(final_target, root)
                if hashlib.sha256(latest).hexdigest() != expected:
                    raise WorkspaceAccessError(
                        "modification target changed before replacement; create a new plan"
                    )
                _replace_with_backup(final_target, temp_path, backup)
            finally:
                with contextlib.suppress(OSError):
                    temp_path.unlink()
        return {
            "path": self._relative(target, root), "modified": True,
            "bytes_written": len(data), "recovery_status": "backup_created",
            "recovery_path": self._relative(backup, root),
        }

    def create_directory(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        target, root, parent = self._target(arguments["path"])
        if target.exists():
            raise WorkspaceAccessError("target already exists; directory creation is non-recursive")
        if cancel_event is not None and cancel_event.is_set():
            return {"path": self._relative(target, root), "cancelled": True, "created": False}
        with self._guard(parent, root, directory=True) as final_parent:
            destination = final_parent / target.name
            if destination.exists() or _is_reparse(destination):
                raise WorkspaceAccessError("target already exists or became a reparse point")
            if cancel_event is not None and cancel_event.is_set():
                return {"path": self._relative(target, root), "cancelled": True, "created": False}
            destination.mkdir()
        return {"path": self._relative(target, root), "created": True}

    def list_directory(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        path, root = self._resolve(arguments["path"])
        if _is_sensitive(path.relative_to(root)):
            raise WorkspaceAccessError("sensitive paths are not available to file capabilities")
        entries: list[dict[str, Any]] = []
        omitted = 0
        with self._guard(path, root, directory=True) as final:
            if not final.is_dir():
                raise WorkspaceAccessError("requested path is not a directory")
            with os.scandir(final) as iterator:
                for index, entry in enumerate(iterator):
                    if cancel_event is not None and cancel_event.is_set():
                        return {"entries": entries, "omitted": omitted, "cancelled": True}
                    if index >= MAX_DIRECTORY_ENTRIES:
                        omitted += 1
                        continue
                    item_path = path / entry.name
                    if _is_sensitive(Path(entry.name)) or _is_reparse(item_path):
                        omitted += 1
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        omitted += 1
                        continue
                    is_dir = stat.S_ISDIR(info.st_mode)
                    if not (is_dir or stat.S_ISREG(info.st_mode)):
                        omitted += 1
                        continue
                    entries.append(
                        {
                            "name": entry.name,
                            "path": self._relative(item_path, root),
                            "type": "directory" if is_dir else "file",
                            "size_bytes": None if is_dir else info.st_size,
                            "modified_utc": _utc_timestamp(info.st_mtime),
                        }
                    )
        entries.sort(key=lambda item: (item["type"] != "directory", str(item["name"]).casefold()))
        return {"entries": entries, "omitted": omitted, "truncated": omitted > 0}

    def file_metadata(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        del cancel_event
        path, root = self._resolve(arguments["path"])
        relative = path.relative_to(root)
        if _is_sensitive(relative):
            raise WorkspaceAccessError("sensitive paths are not available to file capabilities")
        with self._guard(path, root, directory=path.is_dir()) as final:
            info = final.stat()
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise WorkspaceAccessError("unsupported filesystem object")
            return {
                "path": self._relative(path, root),
                "type": "directory" if stat.S_ISDIR(info.st_mode) else "file",
                "size_bytes": None if stat.S_ISDIR(info.st_mode) else info.st_size,
                "modified_utc": _utc_timestamp(info.st_mtime),
                "suffix": "" if stat.S_ISDIR(info.st_mode) else path.suffix.lower(),
            }

    def read_text(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        path, root = self._resolve(arguments["path"])
        relative = path.relative_to(root)
        self._require_text_file(path, relative)
        if cancel_event is not None and cancel_event.is_set():
            return {"path": self._relative(path, root), "cancelled": True}
        with self._guard(path, root) as final:
            info = final.stat()
            if not stat.S_ISREG(info.st_mode):
                raise WorkspaceAccessError("requested path is not a regular file")
            if info.st_size > MAX_FILE_BYTES:
                raise WorkspaceAccessError(f"file exceeds {MAX_FILE_BYTES} byte read limit")
            data = _read_bounded(final, cancel_event)
        if data is None:
            return {"path": self._relative(path, root), "cancelled": True}
        text = _decode_text(data)
        text = _redact(text)
        return {
            "path": self._relative(path, root),
            "content": text[:MAX_TEXT_CHARS],
            "bytes_read": len(data),
            "truncated": len(text) > MAX_TEXT_CHARS,
            "redaction_applied": text != _decode_text(data),
        }

    def search_text(
        self, arguments: dict[str, Any], *, cancel_event: threading.Event | None = None
    ) -> dict[str, Any]:
        query = arguments["query"]
        if not query.strip():
            raise WorkspaceAccessError("search query must contain non-whitespace text")
        start, root = self._resolve(arguments["path"])
        if _is_sensitive(start.relative_to(root)):
            raise WorkspaceAccessError("sensitive paths are not available to file capabilities")
        max_results = arguments.get("max_results", 50)
        case_sensitive = arguments.get("case_sensitive", False)
        needle = query if case_sensitive else query.casefold()
        matches: list[dict[str, Any]] = []
        scanned = 0
        total_bytes = 0
        truncated = False
        pending: list[tuple[Path, int]] = [(start, 0)]
        while pending:
            directory, depth = pending.pop()
            if cancel_event is not None and cancel_event.is_set():
                return {"matches": matches, "scanned_files": scanned, "truncated": truncated,
                        "cancelled": True}
            with self._guard(directory, root, directory=True) as final:
                if not final.is_dir():
                    raise WorkspaceAccessError("search path is not a directory")
                with os.scandir(final) as iterator:
                    children = sorted(iterator, key=lambda entry: entry.name.casefold())
            for entry in children:
                if cancel_event is not None and cancel_event.is_set():
                    return {"matches": matches, "scanned_files": scanned, "truncated": truncated,
                            "cancelled": True}
                candidate = directory / entry.name
                if _is_sensitive(Path(entry.name)) or _is_reparse(candidate):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if depth < min(int(arguments.get("max_depth", 5)), MAX_SEARCH_DEPTH):
                        pending.append((candidate, depth + 1))
                    else:
                        truncated = True
                    continue
                if not stat.S_ISREG(info.st_mode) or not _is_text_suffix(candidate):
                    continue
                if scanned >= MAX_SEARCH_FILES or total_bytes + info.st_size > MAX_SEARCH_BYTES:
                    truncated = True
                    break
                try:
                    with self._guard(candidate, root) as final_file:
                        if final_file.stat().st_size > MAX_FILE_BYTES:
                            continue
                        data = _read_bounded(final_file, cancel_event)
                    if data is None:
                        return {"matches": matches, "scanned_files": scanned,
                                "truncated": truncated, "cancelled": True}
                    text = _decode_text(data)
                except (OSError, UnicodeError, WorkspaceAccessError):
                    continue
                scanned += 1
                total_bytes += len(data)
                for line_no, line in enumerate(text.splitlines(), start=1):
                    haystack = line if case_sensitive else line.casefold()
                    if needle in haystack:
                        matches.append(
                            {
                                "path": self._relative(candidate, root),
                                "line": line_no,
                                "snippet": _redact(line[:300])[:300],
                            }
                        )
                        if len(matches) >= max_results:
                            truncated = True
                            break
                if len(matches) >= max_results or scanned >= MAX_SEARCH_FILES:
                    truncated = True
                    break
        return {"matches": matches, "scanned_files": scanned, "truncated": truncated}

    def register(self, registry: CapabilityRegistry) -> None:
        path_schema = {
            "type": "object",
            "properties": {"path": {"type": "string", "minLength": 1, "maxLength": MAX_PATH_CHARS}},
            "required": ["path"],
            "additionalProperties": False,
        }
        common = {
            "risk": RiskLevel.MEDIUM,
            "idempotency": IdempotencyClass.READ_ONLY,
            "required_scopes": ["files.read"],
            "resource_fields": ["path"],
            "timeout_s": 20.0,
            "supports_cancellation": True,
        }
        registry.register(Capability(
            capability_id="fs.list_directory", name="List workspace directory",
            description=(
                "List bounded names and metadata in an allowed Orion workspace directory."
            ),
            input_schema=path_schema, output_schema=_LIST_OUTPUT_SCHEMA,
            handler=self.list_directory, **common,
        ))
        registry.register(Capability(
            capability_id="fs.file_metadata", name="Inspect workspace file metadata",
            description="Inspect metadata for one regular file or directory in a workspace.",
            input_schema=path_schema, output_schema=_METADATA_OUTPUT_SCHEMA,
            handler=self.file_metadata, **common,
        ))
        registry.register(Capability(
            capability_id="fs.read_text", name="Read workspace text file",
            description="Read a bounded, supported text file under an allowed workspace.",
            input_schema=path_schema, output_schema=_READ_OUTPUT_SCHEMA,
            handler=self.read_text, **common,
        ))
        search_schema = {
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": MAX_PATH_CHARS},
                "query": {"type": "string", "minLength": 1, "maxLength": 512},
                "case_sensitive": {"type": "boolean"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_RESULTS},
                "max_depth": {"type": "integer", "minimum": 0, "maximum": MAX_SEARCH_DEPTH},
            },
            "required": ["path", "query"],
            "additionalProperties": False,
        }
        registry.register(Capability(
            capability_id="fs.search_text", name="Search workspace text",
            description=(
                "Search a bounded number of supported text files in an allowed workspace."
            ),
            input_schema=search_schema, output_schema=_SEARCH_OUTPUT_SCHEMA,
            handler=self.search_text, **common,
        ))
        write_common = {
            "risk": RiskLevel.HIGH,
            "idempotency": IdempotencyClass.NON_IDEMPOTENT,
            "required_scopes": ["files.write"],
            "resource_fields": ["path"],
            "timeout_s": 20.0,
            "supports_cancellation": True,
        }
        content_schema = {
            "type": "string", "minLength": 1, "maxLength": MAX_TEXT_CHARS,
        }
        create_schema = {
            "type": "object",
            "properties": {"path": path_schema["properties"]["path"],
                           "content": content_schema},
            "required": ["path", "content"], "additionalProperties": False,
        }
        replace_schema = {
            "type": "object",
            "properties": {
                "path": path_schema["properties"]["path"],
                "content": content_schema,
                # The trusted plan preparer always overwrites this value with
                # the digest read from the validated workspace target.
                "expected_sha256": {
                    "type": "string", "minLength": 64, "maxLength": 64,
                },
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        }
        directory_schema = {
            "type": "object", "properties": {"path": path_schema["properties"]["path"]},
            "required": ["path"], "additionalProperties": False,
        }
        registry.register(Capability(
            capability_id="fs.create_text_file", version="1",
            name="Create workspace text file",
            description=(
                "Create a supported UTF-8 text file without overwriting an existing file."
            ),
            input_schema=create_schema, output_schema=_WRITE_OUTPUT_SCHEMA,
            handler=self.create_text_file,
            plan_preparer=self._prepare_create_file, **write_common,
        ))
        registry.register(Capability(
            capability_id="fs.replace_text_file", version="1",
            name="Replace workspace text file",
            description=("Replace a supported UTF-8 text file only if its reviewed content "
                         "digest is unchanged; a recovery backup is retained."),
            input_schema=replace_schema, output_schema=_WRITE_OUTPUT_SCHEMA,
            handler=self.replace_text_file,
            plan_preparer=self._prepare_replace_file, **write_common,
        ))
        registry.register(Capability(
            capability_id="fs.create_directory", version="1",
            name="Create workspace directory",
            description="Create one new directory under an existing allowed workspace parent.",
            input_schema=directory_schema, output_schema=_WRITE_OUTPUT_SCHEMA,
            handler=self.create_directory,
            plan_preparer=self._prepare_create_directory, **write_common,
        ))

    def _require_text_file(self, path: Path, relative: Path) -> None:
        if _is_sensitive(relative):
            raise WorkspaceAccessError("sensitive paths are not available to file capabilities")
        if not _is_text_suffix(path):
            raise WorkspaceAccessError("file type is not supported for text operations")


def _is_text_suffix(path: Path) -> bool:
    return path.suffix.lower() in _TEXT_SUFFIXES or path.name.casefold() in _TEXT_NAMES


def _decode_text(data: bytes) -> str:
    if b"\x00" in data:
        raise WorkspaceAccessError("binary files are not supported")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise WorkspaceAccessError("file is not valid UTF-8 text") from error


def _read_bounded(path: Path, cancel_event: threading.Event | None) -> bytes | None:
    chunks: list[bytes] = []
    remaining = MAX_FILE_BYTES + 1
    with path.open("rb") as handle:
        while remaining:
            if cancel_event is not None and cancel_event.is_set():
                return None
            chunk = handle.read(min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    data = b"".join(chunks)
    if len(data) > MAX_FILE_BYTES:
        raise WorkspaceAccessError(f"file exceeds {MAX_FILE_BYTES} byte read limit")
    return data


def _read_workspace_file(path: Path, root: Path) -> bytes:
    """Read one supported bounded file while the verified Windows handle is held."""
    with WorkspaceCapabilities._guard(path, root) as final:
        info = final.stat()
        if not stat.S_ISREG(info.st_mode):
            raise WorkspaceAccessError("requested path is not a regular file")
        if info.st_size > MAX_FILE_BYTES:
            raise WorkspaceAccessError(f"file exceeds {MAX_FILE_BYTES} byte read limit")
        data = _read_bounded(final, None)
    if data is None:
        raise WorkspaceAccessError("could not read workspace file")
    _decode_text(data)
    return data


def _write_temporary(
    parent: Path, data: bytes, cancel_event: threading.Event | None
) -> Path | None:
    """Write and flush a private sibling file before publishing it atomically."""
    descriptor, name = tempfile.mkstemp(prefix=".orion-pending-", suffix=".txt", dir=parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            view = memoryview(data)
            while view:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                written = handle.write(view[:64 * 1024])
                if not written:
                    raise OSError("temporary workspace write made no progress")
                view = view[written:]
            handle.flush()
            os.fsync(handle.fileno())
        return temporary
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
    finally:
        if cancel_event is not None and cancel_event.is_set():
            with contextlib.suppress(OSError):
                temporary.unlink()


def _replace_with_backup(target: Path, replacement: Path, backup: Path) -> None:
    """Atomically replace on Windows while preserving the old file for recovery."""
    if backup.exists():
        raise WorkspaceAccessError("recovery backup path unexpectedly exists")
    if os.name == "nt":
        replace_file = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace_file.argtypes = [
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
        ]
        replace_file.restype = ctypes.c_int
        if not replace_file(str(target), str(replacement), str(backup), 0, None, None):
            raise OSError(ctypes.get_last_error(), "atomic workspace replacement failed")
        return
    # Portable fallback: retain a restorable backup and roll it back if the
    # second rename fails. Windows uses ReplaceFileW for a single atomic swap.
    os.replace(target, backup)
    try:
        os.replace(replacement, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.replace(backup, target)
        raise


def _utc_timestamp(value: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(value, UTC).isoformat()
