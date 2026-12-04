"""Honest, versioned token-file storage for Orion Core.

On Windows the bearer token is preferably stored as a generic Windows
Credential Manager credential for the current user; the token file then holds
only the Credential Manager target. If Credential Manager is unavailable or the
write fails, the token is protected with DPAPI (``CryptProtectData`` /
``CryptUnprotectData``, UI forbidden, user scope). The stored file is opaque
binary with a small versioned prefix::

    MAGIC | VERSION | MODE | REASON_LENGTH | REASON (utf-8) | PAYLOAD

``MODE`` is ``C`` (Credential Manager), ``D`` (DPAPI) or ``P`` (plaintext). The
mode and the reason are written into the file, so a fallback is recorded
explicitly and is never mislabelled as protected. The reason records *why* a
mode was chosen; it never contains the token itself. Existing legacy files (a
raw token plus a newline) remain readable and are identified as ``plaintext``
with a legacy reason.

Both backends are user-scoped: a separate process running as the same user can
read the token; other users cannot. Same-user local access and elevated
processes remain a documented residual risk.

No function in this module logs or embeds the token in an error message, a
repr, or a returned diagnostic. Typed errors distinguish empty, corrupt and
unreadable files so callers fail closed rather than guessing.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "TokenError",
    "TokenFileCorruptError",
    "TokenFileEmptyError",
    "TokenFileInfo",
    "TokenFileUnreadableError",
    "inspect_token_file",
    "load_token",
    "save_token",
]

_MAGIC = b"ORIONTOKEN"
_VERSION = 1
_MODE_DPAPI = b"D"
_MODE_PLAINTEXT = b"P"
_MODE_CREDMAN = b"C"
_HEADER_PREFIX = _MAGIC + bytes([_VERSION])
_REASON_LIMIT = 255

# CRED_TYPE_GENERIC and CRED_PERSIST_LOCAL_MACHINE: a per-user credential that
# survives logoff and is visible to other processes of the same user. The
# target is derived from the absolute token-file path, so each Core data
# directory has an independent credential and no path is stored as a secret.
_CREDENTIAL_TYPE_GENERIC = 1
_CREDENTIAL_PERSIST_LOCAL_MACHINE = 2
_CREDENTIAL_TARGET_PREFIX = "Orion/CoreToken/"
_CREDENTIAL_USERNAME = "orion-core"
_ERROR_NOT_FOUND = 1168

# CRYPTPROTECT_UI_FORBIDDEN suppresses DPAPI prompts. CRYPTPROTECT_LOCAL_MACHINE
# is deliberately NOT set: the blob must remain user-scoped.
_CRYPTPROTECT_UI_FORBIDDEN = 0x00000001


class TokenError(RuntimeError):
    """Base class for token file failures."""


class TokenFileEmptyError(TokenError):
    """The token file exists but contains no token."""


class TokenFileCorruptError(TokenError):
    """The token file has an unknown format or cannot be decoded."""


class TokenFileUnreadableError(TokenError):
    """The token file cannot be read at all."""


@dataclass(frozen=True, slots=True)
class TokenFileInfo:
    """Non-secret description of how a token file is stored."""

    mode: str
    reason: str


class _DataBlob(ctypes.Structure):
    """Win32 ``DATA_BLOB`` used by the DPAPI functions."""

    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


class _FileTime(ctypes.Structure):
    """Win32 ``FILETIME``; declared locally so import works on every platform."""

    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _CredentialW(ctypes.Structure):
    """The subset of Win32 ``CREDENTIALW`` used by CredReadW/CredWriteW."""

    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FileTime),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def _dpapi_support() -> tuple[bool, str]:
    """Return ``(available, reason)`` without touching any token material."""
    if sys.platform != "win32" or not hasattr(ctypes, "WinDLL"):
        return False, "DPAPI is unavailable on this platform"
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        if not (hasattr(crypt32, "CryptProtectData") and hasattr(crypt32, "CryptUnprotectData")):
            raise AttributeError("DPAPI functions unavailable")
    except (OSError, AttributeError) as error:
        return False, f"DPAPI library unavailable ({type(error).__name__})"
    return True, ""


def _free_blob(kernel32: ctypes.CDLL, blob: _DataBlob) -> None:
    if blob.pbData:
        kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def _configure_protect(crypt32: ctypes.CDLL) -> None:
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL


def _configure_unprotect(crypt32: ctypes.CDLL) -> None:
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL


def _crypt_protect(data: bytes) -> bytes:
    """Protect bytes with user-scoped DPAPI. Kept separate so tests can fake it."""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    _configure_protect(crypt32)
    buffer = (ctypes.c_byte * len(data)).from_buffer_copy(data)
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    output = _DataBlob()
    try:
        success = crypt32.CryptProtectData(
            ctypes.byref(source),
            "Orion Core bearer token",
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(output),
        )
        if not success:
            raise OSError(ctypes.get_last_error(), "DPAPI protection failed")
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        _free_blob(kernel32, output)


def _crypt_unprotect(blob: bytes) -> bytes:
    """Unprotect DPAPI bytes. Kept separate so tests can fake it."""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    _configure_unprotect(crypt32)
    buffer = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    source = _DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    output = _DataBlob()
    try:
        success = crypt32.CryptUnprotectData(
            ctypes.byref(source),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(output),
        )
        if not success:
            raise OSError(ctypes.get_last_error(), "DPAPI unprotection failed")
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        _free_blob(kernel32, output)


def _credential_target(path: Path) -> str:
    """Stable per-file target name without exposing the token or path."""
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]
    return f"{_CREDENTIAL_TARGET_PREFIX}{digest}"


def _credman_support() -> tuple[bool, str]:
    """Return ``(available, reason)`` for Windows Credential Manager."""
    if sys.platform != "win32" or not hasattr(ctypes, "WinDLL"):
        return False, "Windows Credential Manager unavailable (non-Windows host)"
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        for name in ("CredWriteW", "CredReadW", "CredDeleteW", "CredFree"):
            if not hasattr(advapi32, name):
                raise AttributeError(f"{name} unavailable")
    except (OSError, AttributeError) as error:
        return False, f"Windows Credential Manager unavailable ({type(error).__name__})"
    return True, ""


def _credman_library() -> ctypes.CDLL:
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CredentialW), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CredentialW)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return advapi32


def _credman_write(target: str, token: str) -> None:
    """Store a generic credential for the current Windows user."""
    advapi32 = _credman_library()
    blob = token.encode("utf-8")
    buffer = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    credential = _CredentialW(
        Flags=0,
        Type=_CREDENTIAL_TYPE_GENERIC,
        TargetName=target,
        Comment="Orion Core bearer token",
        LastWritten=_FileTime(),
        CredentialBlobSize=len(blob),
        CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)),
        Persist=_CREDENTIAL_PERSIST_LOCAL_MACHINE,
        AttributeCount=0,
        Attributes=None,
        TargetAlias=None,
        UserName=_CREDENTIAL_USERNAME,
    )
    if not advapi32.CredWriteW(ctypes.byref(credential), 0):
        raise OSError(ctypes.get_last_error(), "Credential Manager write failed")


def _credman_read(target: str) -> bytes:
    """Read a generic credential. Never includes credential bytes in errors."""
    advapi32 = _credman_library()
    credential = ctypes.POINTER(_CredentialW)()
    if not advapi32.CredReadW(target, _CREDENTIAL_TYPE_GENERIC, 0, ctypes.byref(credential)):
        raise OSError(ctypes.get_last_error(), "Credential Manager read failed")
    try:
        value = credential.contents
        return ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize)
    finally:
        advapi32.CredFree(ctypes.cast(credential, ctypes.c_void_p))


def _credman_delete(target: str) -> None:
    """Best-effort removal of a stale credential."""
    advapi32 = _credman_library()
    if advapi32.CredDeleteW(target, _CREDENTIAL_TYPE_GENERIC, 0):
        return
    error = ctypes.get_last_error()
    if error != _ERROR_NOT_FOUND:
        raise OSError(error, "Credential Manager delete failed")


def _read_raw(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        # Include only the path and the error class, never file contents.
        raise TokenFileUnreadableError(
            f"Core token file could not be read: {path} ({type(error).__name__})"
        ) from None


def _parse_header(data: bytes, path: Path) -> tuple[str, str, bytes]:
    """Split a versioned token file into (mode, reason, payload)."""
    if not data:
        raise TokenFileEmptyError(f"Core token file is empty: {path}")
    if not data.startswith(_MAGIC):
        return "plaintext", "legacy plaintext file (no versioned header)", data
    minimum = len(_HEADER_PREFIX) + 2
    if len(data) < minimum or data[len(_MAGIC)] != _VERSION:
        raise TokenFileCorruptError(f"Core token file has an unknown version: {path}")
    offset = len(_HEADER_PREFIX)
    mode_byte = data[offset : offset + 1]
    offset += 1
    if mode_byte not in (_MODE_DPAPI, _MODE_PLAINTEXT, _MODE_CREDMAN):
        raise TokenFileCorruptError(f"Core token file has an unknown storage mode: {path}")
    reason_length = data[offset]
    offset += 1
    if offset + reason_length > len(data):
        raise TokenFileCorruptError(f"Core token file header is truncated: {path}")
    try:
        reason = data[offset : offset + reason_length].decode("utf-8")
    except UnicodeDecodeError:
        raise TokenFileCorruptError(f"Core token file header is invalid: {path}") from None
    payload = data[offset + reason_length :]
    if not payload:
        raise TokenFileEmptyError(f"Core token file has no token payload: {path}")
    mode = {
        _MODE_DPAPI: "dpapi",
        _MODE_PLAINTEXT: "plaintext",
        _MODE_CREDMAN: "credential_manager",
    }[mode_byte]
    return mode, reason, payload


def _decode_payload(mode: str, payload: bytes, path: Path) -> str:
    if mode == "plaintext":
        try:
            token = payload.decode("utf-8").strip()
        except UnicodeDecodeError:
            raise TokenFileCorruptError(f"Core token file is not valid text: {path}") from None
    elif mode == "credential_manager":
        try:
            target = payload.decode("utf-8").strip()
        except UnicodeDecodeError:
            raise TokenFileCorruptError(
                f"Core token file has an invalid Credential Manager target: {path}"
            ) from None
        if not target.startswith(_CREDENTIAL_TARGET_PREFIX):
            raise TokenFileCorruptError(
                f"Core token file has an invalid Credential Manager target: {path}"
            )
        try:
            token = _credman_read(target).decode("utf-8").strip()
        except Exception:
            raise TokenFileCorruptError(
                f"Core token could not be read from Windows Credential Manager: {path}"
            ) from None
    else:
        try:
            token = _crypt_unprotect(payload).decode("utf-8").strip()
        except Exception:
            # No exception detail or chaining: a provider failure must never
            # echo token material into logs or tracebacks.
            raise TokenFileCorruptError(f"Core token file could not be decrypted: {path}") from None
    if not token:
        raise TokenFileEmptyError(f"Core token file is empty: {path}")
    return token


def _atomic_write(path: Path, blob: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as error:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise TokenError(
            f"Core token file could not be written: {path} ({type(error).__name__})"
        ) from None


def save_token(
    path: Path,
    token: str,
    *,
    prefer_dpapi: bool = True,
    prefer_credential_manager: bool = False,
) -> str:
    """Write a token and return the *actual* storage mode.

    Modes are ``credential_manager``, ``dpapi`` or ``plaintext``. A failure is
    never fatal: the next backend is attempted and the reason recorded in the
    file header. The caller receives the actual mode, so a fallback is never
    mislabelled as protected.
    """
    if not isinstance(token, str) or not token.strip():
        raise TokenError("Core token must be a non-empty string")
    token = token.strip()
    path = Path(path)
    target = _credential_target(path)

    mode = "plaintext"
    reason = "DPAPI not requested (prefer_dpapi=False)"
    payload = token.encode("utf-8")
    fallback_note = ""

    if prefer_credential_manager:
        available, reason = _credman_support()
        if available:
            try:
                _credman_write(target, token)
            except Exception as error:
                fallback_note = f"Windows Credential Manager write failed ({type(error).__name__})"
                reason = f"{fallback_note}; DPAPI attempted"
            else:
                mode = "credential_manager"
                reason = "Windows Credential Manager (generic, current user)"
                payload = target.encode("utf-8")

    if mode != "credential_manager" and prefer_dpapi:
        available, dpapi_reason = _dpapi_support()
        if available:
            try:
                payload = _crypt_protect(token.encode("utf-8"))
            except Exception as error:
                reason = f"DPAPI protection failed ({type(error).__name__}); stored in plaintext"
                payload = token.encode("utf-8")
            else:
                mode = "dpapi"
                reason = "DPAPI user-scope protected"
                if fallback_note:
                    reason = f"{reason} ({fallback_note})"
        else:
            reason = dpapi_reason

    if mode != "credential_manager" and prefer_credential_manager:
        # Remove any older credential so a rotated token cannot stay readable
        # through a stale Credential Manager entry.
        with contextlib.suppress(Exception):
            _credman_delete(target)

    mode_byte = {
        "credential_manager": _MODE_CREDMAN,
        "dpapi": _MODE_DPAPI,
        "plaintext": _MODE_PLAINTEXT,
    }[mode]
    reason_bytes = reason.encode("utf-8")[:_REASON_LIMIT]
    blob = _HEADER_PREFIX + mode_byte + bytes([len(reason_bytes)]) + reason_bytes + payload
    _atomic_write(path, blob)
    return mode


def load_token(path: Path) -> str:
    """Read a token from a versioned or legacy plaintext file."""
    data = _read_raw(Path(path))
    mode, _reason, payload = _parse_header(data, Path(path))
    return _decode_payload(mode, payload, Path(path))


def inspect_token_file(path: Path) -> TokenFileInfo:
    """Describe the storage mode and recorded reason without returning the token."""
    mode, reason, _payload = _parse_header(_read_raw(Path(path)), Path(path))
    return TokenFileInfo(mode=mode, reason=reason)
