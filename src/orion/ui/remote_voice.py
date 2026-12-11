"""Remote voice adapter for the Workstation client.

The Voice page is written against a duck-typed voice manager. In remote mode
this adapter forwards state and push-to-talk operations over the authenticated
loopback Core API, so the page behaves the same without in-process services.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orion.voice.models import Transcription

__all__ = [
    "RemoteVoiceManager",
    "RemoteVoiceProvider",
    "RemoteVoiceServices",
    "RemoteVoiceSettings",
]


@dataclass(frozen=True, slots=True)
class RemoteVoiceProvider:
    is_mock: bool = False
    is_available: bool | None = None
    unavailable_reason: str = ""
    last_error: str = ""


@dataclass(frozen=True, slots=True)
class RemoteVoiceSettings:
    push_to_talk_enabled: bool = False
    mic_enabled: bool = False
    tts_enabled: bool = False
    tts_voice: str = ""
    confirm_low_confidence: bool = False
    confidence_threshold: float = 0.0
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteVoiceServices:
    """Core-services-shaped wrapper consumed by ``VoiceViewModel``."""

    voice_manager: RemoteVoiceManager


def _provider(payload: object) -> RemoteVoiceProvider | None:
    if not isinstance(payload, dict):
        return None
    return RemoteVoiceProvider(
        is_mock=bool(payload.get("is_mock", False)),
        is_available=payload.get("is_available"),
        unavailable_reason=str(payload.get("unavailable_reason", "") or ""),
        last_error=str(payload.get("last_error", "") or ""),
    )


class RemoteVoiceManager:
    """Voice-manager-shaped client over :class:`CoreApiClient`."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._state: dict[str, Any] = {}

    # -- state -------------------------------------------------------------

    def _refresh(self) -> dict[str, Any]:
        try:
            self._state = dict(self._client.voice_state())
        except Exception:  # noqa: BLE001 - the page reports unavailable separately
            self._state = {
                "available": False,
                "reason": "Voice state could not be read from Orion Core.",
            }
        return self._state

    def health(self) -> dict[str, bool]:
        return dict(self._refresh().get("health") or {})

    @property
    def settings(self) -> RemoteVoiceSettings:
        raw = (self._state or self._refresh()).get("settings") or {}
        return RemoteVoiceSettings(
            push_to_talk_enabled=bool(raw.get("push_to_talk_enabled", False)),
            mic_enabled=bool(raw.get("mic_enabled", False)),
            tts_enabled=bool(raw.get("tts_enabled", False)),
            tts_voice=str(raw.get("tts_voice", "") or ""),
            confirm_low_confidence=bool(raw.get("confirm_low_confidence", False)),
            confidence_threshold=float(raw.get("confidence_threshold", 0.0) or 0.0),
            quiet_hours_start=raw.get("quiet_hours_start"),
            quiet_hours_end=raw.get("quiet_hours_end"),
        )

    @property
    def stt(self) -> RemoteVoiceProvider | None:
        return _provider(((self._state or self._refresh()).get("providers") or {}).get("stt"))

    @property
    def tts(self) -> RemoteVoiceProvider | None:
        return _provider(((self._state or self._refresh()).get("providers") or {}).get("tts"))

    @property
    def is_mock(self) -> bool:
        state = self._state or self._refresh()
        providers = state.get("providers") or {}
        return any(bool((item or {}).get("is_mock")) for item in providers.values())

    @property
    def mic_enabled(self) -> bool:
        return bool((self._state or self._refresh()).get("mic_enabled", False))

    @property
    def is_listening(self) -> bool:
        return bool((self._state or self._refresh()).get("listening", False))

    @property
    def is_speaking(self) -> bool:
        return bool((self._state or self._refresh()).get("speaking", False))

    @property
    def last_error(self) -> str:
        return str((self._state or self._refresh()).get("last_error", "") or "")

    # -- actions -----------------------------------------------------------

    def push_to_talk_start(self) -> bool:
        payload = self._client.voice_push_to_talk_start()
        self._state = {}
        return bool(payload.get("started", False))

    def push_to_talk_stop(self) -> Transcription | None:
        payload = self._client.voice_push_to_talk_stop()
        self._state = {}
        transcript = payload.get("transcript")
        return Transcription(**transcript) if isinstance(transcript, dict) else None

    def submit_transcription(self, transcript: Transcription, *, confirmed: bool = True) -> bool:
        payload = self._client.voice_submit_transcription(transcript.as_dict())
        self._state = {}
        return bool(payload.get("submitted", False))

    def stop_speaking(self) -> None:
        self._client.voice_stop_speaking()
        self._state = {}

    def available_tts_voices(self) -> tuple[str, ...]:
        voices = (self._state or self._refresh()).get("tts_voices") or ()
        return tuple(str(voice) for voice in voices)
