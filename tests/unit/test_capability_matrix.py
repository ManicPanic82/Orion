"""Capability matrix names the real runtime instead of a generic label."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from orion.ui.viewmodels import capability_vm


def _rows(services: object) -> dict[str, capability_vm.CapabilityRow]:
    return {row.name: row for row in capability_vm.CapabilityMatrixViewModel(services).rows()}


def test_missing_services_reports_unavailable_core() -> None:
    rows = _rows(None)
    assert rows["Core"].status == "UNAVAILABLE"


def test_voice_stt_detail_names_faster_whisper(monkeypatch: pytest.MonkeyPatch) -> None:
    from orion.voice import providers_windows

    monkeypatch.setattr(providers_windows, "stt_runtime_name", lambda: "faster-whisper")
    services = SimpleNamespace(
        voice_manager=SimpleNamespace(
            stt=SimpleNamespace(is_available=True),
            tts=SimpleNamespace(is_available=False),
        )
    )
    rows = _rows(services)
    assert rows["Voice STT"].status == "REAL"
    assert "faster-whisper" in rows["Voice STT"].detail
    assert rows["Voice TTS"].status == "UNAVAILABLE"


def test_voice_stt_unavailable_does_not_claim_a_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    from orion.voice import providers_windows

    monkeypatch.setattr(providers_windows, "stt_runtime_name", lambda: "")
    services = SimpleNamespace(
        voice_manager=SimpleNamespace(
            stt=SimpleNamespace(is_available=False),
            tts=SimpleNamespace(is_available=False),
        )
    )
    rows = _rows(services)
    assert rows["Voice STT"].status == "UNAVAILABLE"
    assert "importable" in rows["Voice STT"].detail


def test_automation_row_reports_configured_scope() -> None:
    services = SimpleNamespace(automation_service=object())
    rows = _rows(services)
    assert rows["Automation"].status == "REAL"
    assert "Approved roots" in rows["Automation"].detail


def test_mock_voice_providers_are_never_reported_real() -> None:
    services = SimpleNamespace(
        voice_manager=SimpleNamespace(
            stt=SimpleNamespace(is_available=True, is_mock=True),
            tts=SimpleNamespace(is_available=True, is_mock=True),
        )
    )
    rows = _rows(services)
    assert rows["Voice STT"].status == "MOCK"
    assert rows["Voice TTS"].status == "MOCK"
    assert "mock" in rows["Voice STT"].detail.lower()


def test_mock_delegation_and_gaming_are_never_reported_real() -> None:
    services = SimpleNamespace(
        delegation_manager=SimpleNamespace(
            provider=SimpleNamespace(is_available=True, is_mock=True)
        ),
        gaming_manager=SimpleNamespace(
            session=SimpleNamespace(is_mock=True, selected_window="Some Game")
        ),
    )
    rows = _rows(services)
    assert rows["Delegation"].status == "MOCK"
    assert rows["Gaming"].status == "MOCK"


def test_learning_row_distinguishes_mock_real_and_unavailable() -> None:
    mock = _rows(
        SimpleNamespace(learning_manager=SimpleNamespace(connector=SimpleNamespace(is_mock=True)))
    )
    assert mock["Learning"].status == "MOCK"

    real = _rows(
        SimpleNamespace(
            learning_manager=SimpleNamespace(
                connector=SimpleNamespace(is_mock=False, is_available=True)
            )
        )
    )
    assert real["Learning"].status == "REAL"

    unavailable = _rows(SimpleNamespace(learning_manager=SimpleNamespace(connector=None)))
    assert unavailable["Learning"].status == "UNAVAILABLE"
