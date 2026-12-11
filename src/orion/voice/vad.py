"""Lightweight energy-based voice activity detection for utterance endpointing.

No model is loaded: 16-bit PCM frames are measured against a peak threshold.
The detector only reports *when* an utterance ended; what happens next (stop the
stream, transcribe, submit) is the caller's decision.
"""

from __future__ import annotations

import struct

__all__ = ["SilenceDetector"]


class SilenceDetector:
    """Detect the end of an utterance from 16-bit mono PCM chunks.

    Speech starts when a chunk's peak exceeds ``speech_threshold`` of full
    scale. After at least ``min_speech_ms`` of speech, the utterance ends once
    ``silence_ms`` of continuous silence follows. With no speech at all it ends
    after ``max_utterance_ms`` so an open microphone cannot record forever.
    """

    def __init__(
        self,
        *,
        silence_ms: int = 800,
        min_speech_ms: int = 150,
        max_utterance_ms: int = 30_000,
        speech_threshold: float = 0.01,
        sample_rate: int = 16_000,
    ) -> None:
        self._silence_samples_limit = max(1, int(sample_rate * silence_ms / 1000))
        self._min_speech_samples = max(1, int(sample_rate * min_speech_ms / 1000))
        self._max_samples_limit = max(1, int(sample_rate * max_utterance_ms / 1000))
        self._threshold = max(1.0, float(speech_threshold) * 32767)
        self.reset()

    def reset(self) -> None:
        self._speech_samples = 0
        self._silence_samples = 0
        self._total_samples = 0

    @property
    def speech_seen(self) -> bool:
        return self._speech_samples > 0

    def feed(self, chunk: bytes) -> bool:
        """Consume PCM and return True when the utterance should end."""
        if not chunk:
            return False
        usable = len(chunk) - (len(chunk) % 2)
        if usable <= 0:
            return False
        samples = struct.unpack(f"<{usable // 2}h", chunk[:usable])
        peak = max(abs(sample) for sample in samples)
        self._total_samples += len(samples)
        if peak >= self._threshold:
            self._speech_samples += len(samples)
            self._silence_samples = 0
        else:
            self._silence_samples += len(samples)
        if (
            self._speech_samples >= self._min_speech_samples
            and self._silence_samples >= self._silence_samples_limit
        ):
            return True
        return not self.speech_seen and self._total_samples >= self._max_samples_limit
