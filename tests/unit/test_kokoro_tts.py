"""Unit tests for the Kokoro neural TTS adapter and its SAPI fallback."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import numpy as np
import pytest

from orion.voice import providers_windows as voice


@pytest.fixture(autouse=True)
def _clean_kokoro_state(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ORION_KOKORO_MODEL",
        "ORION_KOKORO_VOICES",
        "ORION_TTS_VOICE",
        "ORION_TTS_SPEED",
    ):
        monkeypatch.delenv(name, raising=False)
    voice._kokoro_cache.clear()
    voice._kokoro_voice_cache.clear()


def test_kokoro_model_paths_default_to_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORION_DATA_DIR", str(tmp_path))
    model, voices = voice.kokoro_model_paths()
    assert model == tmp_path / "models" / "tts" / "kokoro-v1.0.onnx"
    assert voices == tmp_path / "models" / "tts" / "voices-v1.0.bin"


def test_kokoro_model_paths_honour_explicit_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORION_KOKORO_MODEL", str(tmp_path / "custom.onnx"))
    monkeypatch.setenv("ORION_KOKORO_VOICES", str(tmp_path / "custom.bin"))
    assert voice.kokoro_model_paths() == (tmp_path / "custom.onnx", tmp_path / "custom.bin")


def test_kokoro_available_requires_package_and_model_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORION_KOKORO_MODEL", str(tmp_path / "m.onnx"))
    monkeypatch.setenv("ORION_KOKORO_VOICES", str(tmp_path / "v.bin"))
    monkeypatch.setattr(voice, "_module_imports", lambda _name: True)

    assert voice.kokoro_available() is False
    (tmp_path / "m.onnx").write_bytes(b"model")
    (tmp_path / "v.bin").write_bytes(b"voices")
    assert voice.kokoro_available() is True

    monkeypatch.setattr(voice, "_module_imports", lambda _name: False)
    assert voice.kokoro_available() is False


def test_create_tts_provider_prefers_kokoro_and_falls_back_to_sapi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "kokoro_available", lambda: True)
    assert voice.create_tts_provider().engine_name == "Kokoro neural TTS"

    monkeypatch.setattr(voice, "kokoro_available", lambda: False)
    assert voice.create_tts_provider().engine_name == "Windows SAPI (pyttsx3)"


def test_play_samples_stops_between_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[int] = []
    stop = threading.Event()

    class _Stream:
        def __enter__(self) -> _Stream:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def write(self, block: np.ndarray) -> None:
            written.append(len(block))
            stop.set()

    class _FakeSoundDevice:
        @staticmethod
        def OutputStream(**_kwargs: object) -> _Stream:
            return _Stream()

    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSoundDevice)
    voice._play_samples(np.zeros(24_000, dtype=np.float32), 24_000, stop)
    assert written == [2_400]


def test_split_sentences_keeps_sentences_and_bounds_length() -> None:
    assert voice.split_sentences("One. Two! Three?") == ["One.", "Two!", "Three?"]
    long = voice.split_sentences("word " * 200)
    assert len(long) > 1
    assert all(len(chunk) <= voice._MAX_SENTENCE_CHARS for chunk in long)


def test_speak_synthesises_sentences_in_order_and_plays_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synthesized: list[str] = []

    class _Engine:
        def create(self, text: str, **kwargs: object) -> tuple[np.ndarray, int]:
            synthesized.append(text)
            assert kwargs["voice"] == "am_adam"
            assert kwargs["speed"] == 1.25
            return np.zeros(10, dtype=np.float32), 24_000

    played: list[tuple[int, int]] = []
    tts = voice.KokoroTTS(
        voice="am_adam",
        speed=1.25,
        engine_factory=lambda _model, _voices: _Engine(),
        player=lambda samples, rate, _stop: played.append((len(samples), rate)),
    )
    tts.speak("First sentence. Second sentence!", threading.Event())

    assert synthesized == ["First sentence.", "Second sentence!"]
    assert played == [(10, 24_000), (10, 24_000)]


def test_speak_stops_playback_and_synthesis_after_interrupt() -> None:
    synthesized: list[str] = []
    played: list[str] = []

    class _Engine:
        def create(self, text: str, **_kwargs: object) -> tuple[np.ndarray, int]:
            synthesized.append(text)
            return np.zeros(10, dtype=np.float32), 24_000

    def player(_samples: np.ndarray, _rate: int, stop: threading.Event) -> None:
        played.append("block")
        stop.set()

    tts = voice.KokoroTTS(
        engine_factory=lambda _model, _voices: _Engine(),
        player=player,
    )
    tts.speak("First sentence. Second sentence. Third sentence.", threading.Event())

    assert played == ["block"]


def test_available_voices_reads_the_archive_without_loading_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "voices.npz"
    np.savez(archive, af_sarah=np.zeros(2), am_adam=np.zeros(2))
    voices_file = tmp_path / "voices.bin"
    archive.rename(voices_file)
    monkeypatch.setenv("ORION_KOKORO_MODEL", str(tmp_path / "unused.onnx"))
    monkeypatch.setenv("ORION_KOKORO_VOICES", str(voices_file))

    assert voice.KokoroTTS().available_voices() == ("af_sarah", "am_adam")

def test_long_sentences_are_split_into_clause_chunks() -> None:
    text = ("word, " * 60).strip() + "."
    chunks = voice.split_sentences(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= voice._MAX_SENTENCE_CHARS for chunk in chunks)


def test_speed_is_configurable_and_clamped() -> None:
    tts = voice.KokoroTTS(speed=2.0)
    assert tts.speed == 2.0
    tts.set_speed(5.0)
    assert tts.speed == 2.0
    tts.set_speed(0.1)
    assert tts.speed == 0.5
