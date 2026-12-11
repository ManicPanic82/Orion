"""Wake-word detection behind a small, optional interface.

No wake-word model is bundled. The openWakeWord adapter is user-configured with
model files and reports unavailable when the package or the files are missing.
An always-on microphone stream is not attached on this workstation because it
exposes no input device; ``VoiceManager.feed_wake_word`` is the integration
point for a capture backend that does.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "OpenWakeWordDetector",
    "WakeWordDetector",
    "WakeWordUnavailableError",
    "create_wake_word_detector",
]


class WakeWordUnavailableError(RuntimeError):
    """No local wake-word runtime is installed or configured."""


class WakeWordDetector(Protocol):
    """Consumes 16-bit 16 kHz PCM frames and reports a detected wake word."""

    name: str

    def feed(self, pcm: bytes) -> bool: ...

    def reset(self) -> None: ...


class OpenWakeWordDetector:
    """openWakeWord adapter; model files are supplied by the user.

    Frames should be int16 mono at 16 kHz, ideally multiples of 80 ms. The
    model is loaded lazily so constructing the detector never imports a heavy
    native stack on the GUI thread.
    """

    name = "openwakeword"

    def __init__(
        self,
        model_paths: tuple[str, ...],
        *,
        threshold: float = 0.5,
        model_factory: Any = None,
    ) -> None:
        if not model_paths:
            raise WakeWordUnavailableError("no wake-word model files are configured")
        self._model_paths = tuple(str(path) for path in model_paths)
        self._threshold = float(threshold)
        self._model_factory = model_factory
        self._model: Any = None

    @staticmethod
    def is_available(model_paths: tuple[str, ...] = ()) -> bool:
        """True when openWakeWord and every configured model file exist."""
        if not model_paths:
            return False
        if importlib.util.find_spec("openwakeword") is None:
            return False
        return all(Path(path).is_file() for path in model_paths)

    @property
    def model(self) -> Any:
        if self._model is None:
            factory = self._model_factory
            if factory is None:
                try:
                    from openwakeword.model import Model
                except Exception as exc:
                    raise WakeWordUnavailableError("openwakeword is not installed") from exc
                factory = Model
            self._model = factory(wakeword_models=list(self._model_paths))
        return self._model

    def feed(self, pcm: bytes) -> bool:
        if not pcm:
            return False
        import numpy as np

        audio = np.frombuffer(pcm, dtype=np.int16)
        if audio.size == 0:
            return False
        predictions = self.model.predict(audio)
        return any(float(score) >= self._threshold for score in predictions.values())

    def reset(self) -> None:
        reset = getattr(self._model, "reset", None) if self._model is not None else None
        if callable(reset):
            reset()


def create_wake_word_detector(
    *,
    model_paths: tuple[str, ...] = (),
    threshold: float = 0.5,
    model_factory: Any = None,
) -> OpenWakeWordDetector | None:
    """Build the detector when configured, otherwise report none."""
    if not model_paths:
        return None
    try:
        return OpenWakeWordDetector(model_paths, threshold=threshold, model_factory=model_factory)
    except WakeWordUnavailableError:
        return None
