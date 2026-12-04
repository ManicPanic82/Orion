"""Token files are versioned, honest about DPAPI fallback, and token-free in errors."""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest

from orion.core import tokens
from orion.core.tokens import (
    TokenError,
    TokenFileCorruptError,
    TokenFileEmptyError,
    TokenFileUnreadableError,
)


def _random_token() -> str:
    return secrets.token_urlsafe(32)


@pytest.fixture()
def fake_dpapi(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bytes]]:
    """Deterministic stand-in for CryptProtectData/UnprotectData."""
    calls: list[tuple[str, bytes]] = []

    def available() -> tuple[bool, str]:
        return True, ""

    def protect(data: bytes) -> bytes:
        calls.append(("protect", data))
        return b"OPAQUE:" + data[::-1]

    def unprotect(blob: bytes) -> bytes:
        calls.append(("unprotect", blob))
        assert blob.startswith(b"OPAQUE:")
        return blob[len(b"OPAQUE:") :][::-1]

    monkeypatch.setattr(tokens, "_dpapi_support", available)
    monkeypatch.setattr(tokens, "_crypt_protect", protect)
    monkeypatch.setattr(tokens, "_crypt_unprotect", unprotect)
    return calls


def test_dpapi_round_trip_reports_actual_mode(tmp_path: Path, fake_dpapi: object) -> None:
    token = _random_token()
    path = tmp_path / "core.token"

    assert tokens.save_token(path, token) == "dpapi"
    assert tokens.load_token(path) == token
    assert tokens.load_token(path) == token  # a second process would read the same bytes
    assert token.encode("utf-8") not in path.read_bytes()
    info = tokens.inspect_token_file(path)
    assert info.mode == "dpapi"
    assert info.reason == "DPAPI user-scope protected"


def test_plaintext_fallback_records_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _random_token()
    path = tmp_path / "core.token"
    reason = "DPAPI library unavailable (OSError)"
    monkeypatch.setattr(tokens, "_dpapi_support", lambda: (False, reason))

    def must_not_protect(_data: bytes) -> bytes:
        raise AssertionError("DPAPI must not be called when it is unavailable")

    monkeypatch.setattr(tokens, "_crypt_protect", must_not_protect)

    assert tokens.save_token(path, token) == "plaintext"
    assert tokens.load_token(path) == token
    info = tokens.inspect_token_file(path)
    assert info.mode == "plaintext"
    assert info.reason == reason
    # Plaintext is honest, not a mislabelled "protected" file.
    assert token.encode("utf-8") in path.read_bytes()


def test_dpapi_failure_falls_back_without_echoing_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "fallback-secret-value-1234"
    path = tmp_path / "core.token"

    def failing_protect(_data: bytes) -> bytes:
        raise RuntimeError(f"DPAPI failed for {token}")

    monkeypatch.setattr(tokens, "_dpapi_support", lambda: (True, ""))
    monkeypatch.setattr(tokens, "_crypt_protect", failing_protect)

    assert tokens.save_token(path, token) == "plaintext"
    info = tokens.inspect_token_file(path)
    assert info.mode == "plaintext"
    assert "DPAPI protection failed (RuntimeError)" in info.reason
    assert token not in info.reason


def test_opt_out_is_recorded(tmp_path: Path, fake_dpapi: object) -> None:
    token = _random_token()
    path = tmp_path / "core.token"

    assert tokens.save_token(path, token, prefer_dpapi=False) == "plaintext"
    assert "prefer_dpapi=False" in tokens.inspect_token_file(path).reason
    assert tokens.load_token(path) == token


@pytest.mark.parametrize("content", [b"", b"   \n"])
def test_empty_files_are_typed(tmp_path: Path, content: bytes) -> None:
    token = "empty-file-secret"
    path = tmp_path / "core.token"
    path.write_bytes(content)

    with pytest.raises(TokenFileEmptyError) as raised:
        tokens.load_token(path)
    assert token not in str(raised.value)
    assert token not in repr(raised.value)


@pytest.mark.parametrize(
    "content",
    [
        tokens._MAGIC + b"\x09" + b"P\x00" + b"abc",  # unknown version
        tokens._HEADER_PREFIX + b"X\x00" + b"abc",  # unknown mode
        tokens._HEADER_PREFIX + b"P\x05abc",  # truncated reason
    ],
)
def test_corrupt_files_are_typed(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "core.token"
    path.write_bytes(content)

    with pytest.raises(TokenFileCorruptError):
        tokens.load_token(path)


def test_header_with_no_payload_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "core.token"
    path.write_bytes(tokens._HEADER_PREFIX + b"P\x00")

    with pytest.raises(TokenFileEmptyError):
        tokens.load_token(path)


def test_unreadable_file_is_typed(tmp_path: Path) -> None:
    token = "unreadable-secret"
    path = tmp_path / "core.token"
    path.mkdir()  # a directory cannot be read as a token file

    with pytest.raises(TokenFileUnreadableError) as raised:
        tokens.load_token(path)
    assert token not in str(raised.value)
    assert "could not be read" in str(raised.value)


def test_legacy_plaintext_file_is_readable_without_rewrite(tmp_path: Path) -> None:
    token = _random_token()
    path = tmp_path / "core.token"
    path.write_text(token + "\n", encoding="utf-8")

    assert tokens.load_token(path) == token
    info = tokens.inspect_token_file(path)
    assert info.mode == "plaintext"
    assert "legacy" in info.reason
    assert path.read_text(encoding="utf-8") == token + "\n"


def test_undecryptable_payload_fails_closed_without_token_in_error(
    tmp_path: Path, fake_dpapi: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "undecryptable-secret-9876"
    path = tmp_path / "core.token"
    tokens.save_token(path, token)

    def bad_unprotect(_blob: bytes) -> bytes:
        raise RuntimeError(f"cannot decrypt {token}")

    monkeypatch.setattr(tokens, "_crypt_unprotect", bad_unprotect)

    with pytest.raises(TokenFileCorruptError) as raised:
        tokens.load_token(path)
    assert token not in str(raised.value)
    assert token not in repr(raised.value)
    assert raised.value.__cause__ is None


def test_save_rejects_an_empty_token(tmp_path: Path) -> None:
    with pytest.raises(TokenError):
        tokens.save_token(tmp_path / "core.token", "   ")


# -- Windows Credential Manager -------------------------------------------


@pytest.fixture()
def fake_credman(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Deterministic stand-in for CredWriteW/CredReadW/CredDeleteW."""
    store: dict[str, bytes] = {}

    def available() -> tuple[bool, str]:
        return True, ""

    def write(target: str, token: str) -> None:
        store[target] = token.encode("utf-8")

    def read(target: str) -> bytes:
        if target not in store:
            raise OSError(1168, "credential not found")
        return store[target]

    def delete(target: str) -> None:
        store.pop(target, None)

    monkeypatch.setattr(tokens, "_credman_support", available)
    monkeypatch.setattr(tokens, "_credman_write", write)
    monkeypatch.setattr(tokens, "_credman_read", read)
    monkeypatch.setattr(tokens, "_credman_delete", delete)
    return store


def test_credential_manager_round_trip_reports_actual_mode(
    tmp_path: Path, fake_credman: dict[str, bytes]
) -> None:
    token = _random_token()
    path = tmp_path / "core.token"

    assert tokens.save_token(path, token, prefer_credential_manager=True) == ("credential_manager")
    # The token lives in Credential Manager, not in the file.
    assert token.encode("utf-8") not in path.read_bytes()
    assert set(fake_credman) == {tokens._credential_target(path)}
    assert tokens.load_token(path) == token

    info = tokens.inspect_token_file(path)
    assert info.mode == "credential_manager"
    assert "Credential Manager" in info.reason
    assert token not in info.reason


def test_credential_manager_failure_falls_back_to_dpapi(
    tmp_path: Path,
    fake_dpapi: object,
    fake_credman: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = _random_token()
    path = tmp_path / "core.token"

    def denied(_target: str, _token: str) -> None:
        raise RuntimeError("access denied")

    monkeypatch.setattr(tokens, "_credman_write", denied)

    assert tokens.save_token(path, token, prefer_credential_manager=True) == "dpapi"
    info = tokens.inspect_token_file(path)
    assert info.mode == "dpapi"
    assert "Credential Manager write failed (RuntimeError)" in info.reason
    assert fake_credman == {}
    assert tokens.load_token(path) == token


def test_missing_credential_entry_fails_closed(
    tmp_path: Path, fake_credman: dict[str, bytes]
) -> None:
    path = tmp_path / "core.token"
    tokens.save_token(path, _random_token(), prefer_credential_manager=True)
    fake_credman.clear()

    with pytest.raises(TokenFileCorruptError) as raised:
        tokens.load_token(path)
    assert "Credential Manager" in str(raised.value)


def test_remote_workstation_builds_client_with_the_loaded_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_dpapi: object
) -> None:
    from orion import app

    token = _random_token()
    path = tmp_path / "core.token"
    tokens.save_token(path, token)
    captured: dict[str, str] = {}

    class FakeClient:
        def __init__(self, url: str, *, token: str) -> None:
            captured["url"] = url
            captured["token"] = token

    monkeypatch.setattr(app, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "CoreApiClient", FakeClient)
    monkeypatch.setattr(app, "CoreStateProvider", lambda *, client: client)
    args = app.parse_args(
        [
            "--core-mode",
            "remote",
            "--core-url",
            "http://127.0.0.1:9",
            "--core-token-file",
            str(path),
        ]
    )

    provider = app.build_provider(args)

    assert provider is not None
    assert captured["token"] == token
    assert captured["url"] == "http://127.0.0.1:9"
