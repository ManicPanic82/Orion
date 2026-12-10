"""Qt-free view model for speaking Resident AI replies through Core's voice stack.

The page only decides *when* to speak a completed reply. Everything else -
whether TTS is enabled, whether it is quiet hours, whether sensitive content may
be spoken - is policy owned by :class:`orion.voice.manager.VoiceManager`, so this
view model forwards to ``speak``/``stop_speaking`` instead of duplicating it.

Availability is reported honestly: no services (remote mode included), no voice
manager, no TTS provider, a labelled mock provider or an unavailable provider all
disable speaking with a visible reason. It never presents a mock as real.
"""

from __future__ import annotations

import contextlib
from typing import Any

from orion.ui.viewmodels.service_lookup import (
    VOICE_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)

__all__ = ["ResidentAIVoiceViewModel"]

_MAX_REASON = 160


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    """Guarded attribute read: provider properties may raise when unwired."""
    if obj is None:
        return default
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _reason(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text[:_MAX_REASON] if len(text) > _MAX_REASON else text


class ResidentAIVoiceViewModel:
    """Speaks completed assistant replies through the Core voice manager."""

    def __init__(self, services: Any = None, *, unavailable_hint: str = "") -> None:
        self._services = services
        self._manager = service_from_services(services, VOICE_SERVICE_NAMES)
        self._hint = unavailable_hint

    @classmethod
    def from_provider(cls, provider: Any) -> ResidentAIVoiceViewModel:
        services = services_from_provider(provider)
        hint = ""
        if services is None and _attr(provider, "mode") == "remote":
            hint = "Remote mode cannot reach the local voice service. Replies cannot be spoken."
        return cls(services, unavailable_hint=hint)

    @property
    def is_available(self) -> bool:
        return self._availability()[0]

    @property
    def unavailable_reason(self) -> str:
        return self._availability()[1]

    def speak(self, text: str, *, sensitive: bool = False) -> bool:
        """Block until speech ends; callers must run this off the GUI thread."""
        if not self.is_available or not text.strip():
            return False
        try:
            return bool(self._manager.speak(text, sensitive=sensitive))
        except Exception:
            return False

    def stop(self) -> None:
        """Interrupt active speech promptly; safe from the GUI thread."""
        manager = self._manager
        if manager is None:
            return
        with contextlib.suppress(Exception):
            manager.stop_speaking()

    @property
    def is_speaking(self) -> bool:
        return bool(_attr(self._manager, "is_speaking", False))

    # -- internals ---------------------------------------------------------

    def _availability(self) -> tuple[bool, str]:
        if self._hint:
            return False, self._hint
        manager = self._manager
        if manager is None:
            if self._services is None:
                return False, "No Core services are connected. Replies cannot be spoken."
            return (
                False,
                "Core services do not expose a voice manager. Replies cannot be spoken.",
            )
        tts = _attr(manager, "tts")
        if tts is None:
            return False, "No text-to-speech provider is configured. Replies cannot be spoken."
        if bool(_attr(tts, "is_mock", False)):
            return (
                False,
                "The text-to-speech provider is a labelled mock; replies are not spoken.",
            )
        if _attr(tts, "is_available") is False:
            detail = _reason(_attr(tts, "unavailable_reason"))
            return (
                False,
                f"Text-to-speech is unavailable: {detail}"
                if detail
                else "Text-to-speech is unavailable. Replies cannot be spoken.",
            )
        return True, ""
