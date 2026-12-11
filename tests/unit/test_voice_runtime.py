"""STT runtime selection and audio decoding for the Windows voice adapters."""

from __future__ import annotations

import io
import math
import struct
import sys
import threading
import types
import wave

import pytest

from orion.voice import providers_windows as voice
from orion.voice.providers_real import (
    VoiceProviderCallError,
    VoiceProviderUnavailableError,
    missing_modules,
)


@pytest.fixture(autouse=True)
def _reset_runtime_cache() -> None:
    voice._runtime_name = None
    yield
    voice._runtime_name = None


def _pcm(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def _wav(samples: list[int], *, rate: int = 16_000, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(_pcm(*samples))
    return buffer.getvalue()


# -- runtime selection ----------------------------------------------------


def test_faster_whisper_is_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "_module_imports", lambda name: name == "faster_whisper")
    assert voice.stt_runtime_name() == "faster-whisper"
    assert voice.whisper_available() is True


def test_unrelated_whisper_package_is_not_accepted_as_stt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The PyPI ``whisper`` database client must not be mistaken for Whisper STT."""
    fake = types.SimpleNamespace(create=lambda **_: None, fetch=lambda **_: None)
    monkeypatch.setitem(sys.modules, "whisper", fake)
    monkeypatch.setattr(voice, "_module_imports", lambda name: name == "whisper")
    assert voice.stt_runtime_name() == ""
    assert voice.whisper_available() is False


def test_openai_whisper_with_load_model_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = types.SimpleNamespace(load_model=lambda name: None)
    monkeypatch.setitem(sys.modules, "whisper", fake)
    monkeypatch.setattr(voice, "_module_imports", lambda name: name == "whisper")
    assert voice.stt_runtime_name() == "openai-whisper"


def test_create_stt_provider_reports_the_selected_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "stt_runtime_name", lambda: "faster-whisper")
    provider = voice.create_stt_provider()
    assert provider.missing_modules == missing_modules(("faster_whisper",))
    assert provider.is_available is (missing_modules(("faster_whisper",)) == ())


# -- decoding -------------------------------------------------------------


def test_raw_pcm_decodes_to_mono_float32() -> None:
    waveform, rate = voice._decode_audio(_pcm(0, 16384, -16384, 32767))
    assert rate == 16_000
    assert waveform.shape == (4,)
    assert waveform.dtype.name == "float32"
    assert waveform[0] == pytest.approx(0.0)
    assert waveform[1] == pytest.approx(0.5, abs=1e-4)
    assert waveform[2] == pytest.approx(-0.5, abs=1e-4)
    assert waveform[3] == pytest.approx(1.0, abs=1e-4)


def test_stereo_pcm_is_downmixed() -> None:
    waveform, _ = voice._decode_audio(_wav([1000, 3000, -1000, -3000], channels=2))
    assert waveform.shape == (2,)
    assert waveform[0] == pytest.approx(2000 / 32768, abs=1e-5)
    assert waveform[1] == pytest.approx(-2000 / 32768, abs=1e-5)


def test_wav_header_is_honoured_and_resampled_to_16k() -> None:
    audio = _wav([0, 1000, 2000, 3000] * 200, rate=8_000)
    waveform, rate = voice._decode_audio(audio)
    assert rate == 16_000
    assert waveform.shape[0] == pytest.approx(1600, abs=2)
    assert float(waveform.max()) > 0.0


def test_invalid_audio_fails_closed() -> None:
    with pytest.raises(VoiceProviderCallError):
        voice._decode_audio(b"")
    with pytest.raises(VoiceProviderCallError):
        voice._decode_audio(b"RIFF-not-a-real-wav")
    # 8-bit PCM is rejected rather than decoded as noise.
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(16_000)
        handle.writeframes(bytes(64))
    with pytest.raises(VoiceProviderCallError):
        voice._decode_audio(buffer.getvalue())


def test_silence_is_rejected_before_inference() -> None:
    waveform, _ = voice._decode_audio(_pcm(*([0] * 1600)))
    with pytest.raises(VoiceProviderCallError) as raised:
        voice._reject_silence(waveform)
    assert "no speech" in str(raised.value)


# -- transcription --------------------------------------------------------


def _fake_model(segments: list[types.SimpleNamespace], language: str = "en") -> object:
    class _Model:
        def transcribe(self, _waveform: object, **_kwargs: object) -> tuple[object, object]:
            return iter(segments), types.SimpleNamespace(language=language)

    return _Model()


def test_transcription_reports_real_text_confidence_and_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "stt_runtime_name", lambda: "faster-whisper")
    segments = [
        types.SimpleNamespace(text=" hello", avg_logprob=-0.2),
        types.SimpleNamespace(text=" world ", avg_logprob=-0.4),
    ]
    monkeypatch.setattr(voice, "_faster_whisper_model", lambda _name: _fake_model(segments))

    transcript = voice._transcribe_with_whisper(_pcm(*([4000] * 1600)))
    assert transcript.text == "hello world"
    assert transcript.language == "en"
    assert transcript.confidence == pytest.approx(round(math.exp(-0.3), 3))


def test_empty_transcript_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "stt_runtime_name", lambda: "faster-whisper")
    monkeypatch.setattr(voice, "_faster_whisper_model", lambda _name: _fake_model([]))
    with pytest.raises(VoiceProviderCallError) as raised:
        voice._transcribe_with_whisper(_pcm(*([4000] * 1600)))
    assert "empty transcript" in str(raised.value)


def test_missing_runtime_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice, "stt_runtime_name", lambda: "")
    with pytest.raises(VoiceProviderUnavailableError):
        voice._transcribe_with_whisper(_pcm(*([4000] * 1600)))


def test_model_choice_is_overridable_by_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice, "stt_runtime_name", lambda: "faster-whisper")
    captured: dict[str, str] = {}

    def fake_model(name: str) -> object:
        captured["model"] = name
        return _fake_model([types.SimpleNamespace(text=" ok", avg_logprob=-0.1)])

    monkeypatch.setattr(voice, "_faster_whisper_model", fake_model)
    monkeypatch.setenv("ORION_WHISPER_MODEL", "small.en")
    transcript = voice._transcribe_with_whisper(_pcm(*([4000] * 1600)))
    assert captured["model"] == "small.en"
    assert transcript.text == "ok"


# -- text to speech -------------------------------------------------------


class _FakeEngine:
    def __init__(self) -> None:
        self.callbacks: dict[str, object] = {}
        self.said: list[str] = []
        self.stop_calls = 0
        self.rate: tuple[str, int] | None = None

    def setProperty(self, name: str, value: int) -> None:  # noqa: N802 - pyttsx3 API
        self.rate = (name, value)

    def connect(self, topic: str, callback: object) -> None:
        self.callbacks[topic] = callback

    def say(self, text: str) -> None:
        self.said.append(text)

    def runAndWait(self) -> None:  # noqa: N802 - pyttsx3 API
        callback = self.callbacks.get("started-word")
        if callable(callback):
            # Exactly how pyttsx3's SAPI driver notifies word events.
            callback(name=None, location=0, length=0)

    def stop(self) -> None:
        self.stop_calls += 1


def _fake_tts_modules(
    monkeypatch: pytest.MonkeyPatch, engine: _FakeEngine, calls: list[str]
) -> None:
    pythoncom = types.SimpleNamespace(
        CoInitialize=lambda: calls.append("init"),
        CoUninitialize=lambda: calls.append("uninit"),
    )
    pyttsx3 = types.SimpleNamespace(init=lambda: engine)
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    monkeypatch.setitem(sys.modules, "pyttsx3", pyttsx3)


def test_tts_initialises_com_and_interrupts_on_word_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """COM must be initialised per thread and the word callback must be keyword-safe."""
    engine = _FakeEngine()
    calls: list[str] = []
    _fake_tts_modules(monkeypatch, engine, calls)
    stop_event = threading.Event()
    stop_event.set()

    voice._speak_with_pyttsx3("hello", stop_event)

    assert calls == ["init", "uninit"]
    assert engine.said == ["hello"]
    assert engine.rate == ("rate", 180)
    assert engine.stop_calls >= 1


def test_tts_uninitialises_com_even_when_the_engine_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def unavailable() -> _FakeEngine:
        raise RuntimeError("no SAPI voices")

    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        types.SimpleNamespace(
            CoInitialize=lambda: calls.append("init"),
            CoUninitialize=lambda: calls.append("uninit"),
        ),
    )
    monkeypatch.setitem(sys.modules, "pyttsx3", types.SimpleNamespace(init=unavailable))

    with pytest.raises(RuntimeError):
        voice._speak_with_pyttsx3("hello", threading.Event())
    assert calls == ["init", "uninit"]


def test_module_presence_check_does_not_import_heavy_runtimes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    imported: list[str] = []
    real_import = builtins.__import__

    def spy(name, *args, **kwargs):
        if name == "definitely_not_a_real_module":
            imported.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", spy)
    monkeypatch.setattr(voice.importlib.util, "find_spec", lambda _name: object())

    # Presence alone is answered from the spec: importing faster-whisper pulls
    # CTranslate2 and its native libraries, which dominated cold startup.
    assert voice._module_imports("definitely_not_a_real_module") is True
    assert imported == []
