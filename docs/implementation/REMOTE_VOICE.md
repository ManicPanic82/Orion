# Remote voice access

The Voice page now works when the Workstation is a remote client of a separate
Orion Core. Previously the destination was replaced by `UnavailablePage` in
remote mode.

## Core API endpoints

Authenticated loopback endpoints, matching the rest of the Core API:

| Method | Path | Purpose |
|---|---|---|
| GET | `/voice/state` | Mic/listening/speaking state, settings, STT/TTS provider descriptors, health, TTS voices |
| POST | `/voice/push-to-talk/start` | Begin listening; returns `started` and the manager's last error |
| POST | `/voice/push-to-talk/stop` | Stop listening and return the transcript (not yet submitted) |
| POST | `/voice/submit-transcription` | Submit a transcript through the manager's message callback |
| POST | `/voice/stop-speaking` | Interrupt TTS |

Provider descriptors carry `is_mock`, `is_available`, `unavailable_reason` and
`last_error`, so a remote client can render exactly the same MOCK/UNAVAILABLE
labels as an embedded one. No audio, transcript text beyond the returned
transcription, or spoken text is invented by the adapter.

## Workstation adapter

`orion.ui.remote_voice.RemoteVoiceManager` implements the voice-manager surface
`VoiceViewModel` uses (`health`, `settings`, `stt`, `tts`, `is_mock`,
`is_listening`, `is_speaking`, `mic_enabled`, `last_error`,
`push_to_talk_start/stop`, `submit_transcription`, `stop_speaking`). The state is
fetched once per page refresh and cached for the property reads.

`MainWindow` builds the real page with `VoiceViewModel(RemoteVoiceServices(...))`
for remote providers instead of an unavailable placeholder.

## Evidence

- `tests/unit/test_core_api_client.py` covers the API round-trip: state, mock
  provider descriptors, PTT start/stop, transcript submission and validation.
- `tests/qt/test_remote_voice_page.py` starts a real Core with deterministic mock
  voice providers, builds a remote `MainWindow`, renders the Voice page, runs
  push-to-talk start/stop and verifies the transcript reached Core's callback.
- Embedded behaviour remains covered by the existing voice page/view-model tests.

## Limits

Capture runs inside Core, so microphone availability is Core's environment, not
the Workstation's. Audio-device thread affinity and hardware capture remain
validated only on the machine that owns the microphone.
