"""Qt-free view model for the Voice page (Phase 9).

State comes from a duck-typed voice manager on Core services. The page shows
microphone/settings state and provider health only: it never fabricates a
transcript, spoken text or a health result. A mock provider is labelled MOCK;
a missing or unhealthy provider is reported as UNAVAILABLE with the reason.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from orion.ui.viewmodels.service_lookup import (
    VOICE_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)

__all__ = ["VoiceRow", "VoiceSnapshot", "VoiceViewModel"]

_MAX_TEXT = 160
_MOCK = "MOCK"
_UNAVAILABLE = "UNAVAILABLE"
_OPERATIONAL = "OPERATIONAL"


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    """Bound a duck-typed value to one readable line (never a prompt payload)."""
    if value is None:
        return ""
    raw = getattr(value, "value", value)
    text = " ".join(str(raw).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    """A guarded attribute read: provider properties may raise when unwired."""
    if obj is None:
        return default
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _flag(value: Any) -> str:
    return "yes" if bool(value) else "no"


@dataclass(frozen=True, slots=True)
class VoiceRow:
    """One bounded voice state or provider line."""

    label: str
    state: str
    detail: str = ""

    def display(self) -> str:
        line = f"{self.label}: {self.state or '-'}"
        return f"{line}\n  {self.detail}" if self.detail else line


@dataclass(frozen=True, slots=True)
class VoiceSnapshot:
    """Voice state the page may render, with an explicit status."""

    status: str
    reason: str
    rows: tuple[VoiceRow, ...]
    providers: tuple[VoiceRow, ...]


class VoiceViewModel:
    """Reads state from a duck-typed voice manager, never from a simulation."""

    def __init__(self, services: Any = None) -> None:
        self._services = services
        self._manager = service_from_services(services, VOICE_SERVICE_NAMES)

    @classmethod
    def from_provider(cls, provider: Any) -> VoiceViewModel:
        return cls(services_from_provider(provider))

    @property
    def is_connected(self) -> bool:
        return self._manager is not None

    def start_push_to_talk(self) -> bool:
        manager = self._manager
        if manager is None:
            return False
        try:
            return bool(manager.push_to_talk_start())
        except Exception:
            return False

    def stop_push_to_talk(self) -> str | None:
        manager = self._manager
        if manager is None:
            return None
        try:
            transcript = manager.push_to_talk_stop()
            if transcript is None:
                return None
            text = _text(getattr(transcript, "text", ""), 2000)
            manager.submit_transcription(transcript)
            return text
        except Exception:
            return None

    def stop_speaking(self) -> None:
        manager = self._manager
        if manager is None:
            return
        with contextlib.suppress(Exception):
            manager.stop_speaking()

    def snapshot(self) -> VoiceSnapshot:
        if not self.is_connected:
            if self._services is None:
                reason = "No Core services are connected. Voice state is unavailable."
            else:
                reason = (
                    "Core services do not expose a voice manager. "
                    "Microphone state and speech providers are unavailable."
                )
            return VoiceSnapshot(_UNAVAILABLE, reason, (), ())

        try:
            health = self._manager.health()
        except Exception as exc:
            reason = f"Voice health could not be read: {_text(exc)}"
            return VoiceSnapshot(_UNAVAILABLE, reason, (), ())
        if not isinstance(health, Mapping):
            return VoiceSnapshot(
                _UNAVAILABLE,
                "Voice health did not return usable provider data.",
                (),
                (),
            )

        settings = _attr(self._manager, "settings")
        rows = self._state_rows(self._manager, settings)
        providers, unavailable, has_mock = self._provider_rows(health)
        if bool(_attr(self._manager, "is_mock", False)):
            has_mock = True

        if unavailable:
            return VoiceSnapshot(_UNAVAILABLE, " ".join(unavailable), rows, providers)
        if has_mock:
            return VoiceSnapshot(
                _MOCK,
                "Voice providers are labelled MOCK. No transcript or spoken text is shown.",
                rows,
                providers,
            )
        return VoiceSnapshot(_OPERATIONAL, "", rows, providers)

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _state_rows(manager: Any, settings: Any) -> tuple[VoiceRow, ...]:
        mic = _attr(manager, "mic_enabled", _attr(settings, "mic_enabled"))
        listening = _attr(manager, "is_listening")
        speaking = _attr(manager, "is_speaking")
        start = _text(_attr(settings, "quiet_hours_start"), 40)
        end = _text(_attr(settings, "quiet_hours_end"), 40)
        quiet = (
            f"start={start or 'not set'}, end={end or 'not set'}"
            if (start or end)
            else "not configured"
        )
        last_error = _text(_attr(manager, "last_error"))
        rows = [
            VoiceRow("Mic enabled", "unknown" if mic is None else _flag(mic)),
            VoiceRow("Listening", "unknown" if listening is None else _flag(listening)),
            VoiceRow("Speaking", "unknown" if speaking is None else _flag(speaking)),
            VoiceRow("Push-to-talk", _flag(_attr(settings, "push_to_talk_enabled", False))),
            VoiceRow("TTS enabled", _flag(_attr(settings, "tts_enabled", False))),
            VoiceRow(
                "Confirm low confidence", _flag(_attr(settings, "confirm_low_confidence", False))
            ),
            VoiceRow(
                "Confidence threshold",
                _text(_attr(settings, "confidence_threshold"), 40) or "not reported",
            ),
            VoiceRow("Quiet hours", quiet),
        ]
        if last_error:
            rows.append(VoiceRow("Last error", last_error))
        return tuple(rows)

    def _provider_rows(
        self, health: Mapping[Any, Any]
    ) -> tuple[tuple[VoiceRow, ...], list[str], bool]:
        rows: list[VoiceRow] = []
        unavailable: list[str] = []
        has_mock = False
        for label, key in (("STT", "stt"), ("TTS", "tts")):
            provider = _attr(self._manager, key.lower())
            if provider is None:
                rows.append(VoiceRow(label, _UNAVAILABLE, "provider is not configured"))
                unavailable.append(f"{label} provider is not configured.")
                continue

            is_mock = bool(_attr(provider, "is_mock", False))
            available = _attr(provider, "is_available")
            reason = _text(_attr(provider, "unavailable_reason"), 120)
            last_error = _text(_attr(provider, "last_error"), 120)
            healthy = health.get(key.lower())
            health_text = (
                "ok" if healthy is True else ("unhealthy" if healthy is False else "not reported")
            )
            detail = f"health={health_text}"
            if reason:
                detail += f"; {reason}"
            if last_error:
                detail += f"; last_error={last_error}"

            if available is False or (reason and available is not True) or healthy is False:
                rows.append(VoiceRow(label, _UNAVAILABLE, detail))
                unavailable.append(f"{label} provider is unavailable: {reason or detail}.")
            elif is_mock:
                rows.append(VoiceRow(label, _MOCK, detail))
                has_mock = True
            else:
                rows.append(VoiceRow(label, _OPERATIONAL, detail))
        return tuple(rows), unavailable, has_mock
