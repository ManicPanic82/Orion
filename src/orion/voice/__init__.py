"""Voice subsystem for Orion."""

from orion.voice.manager import VoiceManager
from orion.voice.models import AudioRetention, MicState, Transcription, TTSState, VoiceSettings
from orion.voice.providers import MockSTTProvider, MockTTSProvider, STTProvider, TTSProvider
from orion.voice.providers_real import (
    RealSTTProvider,
    RealTTSProvider,
    VoiceProviderCallError,
    VoiceProviderError,
    VoiceProviderUnavailableError,
)

__all__ = [
    "AudioRetention",
    "MicState",
    "MockSTTProvider",
    "MockTTSProvider",
    "RealSTTProvider",
    "RealTTSProvider",
    "STTProvider",
    "TTSProvider",
    "TTSState",
    "Transcription",
    "VoiceManager",
    "VoiceSettings",
    "VoiceProviderCallError",
    "VoiceProviderError",
    "VoiceProviderUnavailableError",
]
# Aliases
VoiceEngine = VoiceManager
