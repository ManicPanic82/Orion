# Phase 9 Handoff — Voice Subsystem

Phase: 9

## Scope

Implemented voice subsystem:
- Push-to-talk capture lifecycle.
- Mock STT/TTS providers.
- Transcription confirmation.
- Spoken response and interrupt.
- Quiet hours and mic privacy.
- Failure isolation from text path.

## Validation

- `.\.venv\Scripts\python.exe -m pytest` → 219 passed.
- `.\.venv\Scripts\python.exe -m ruff check .` → all checks passed.

## Integration update (2026-11-27)

- Added the Voice page with a Qt-free `VoiceViewModel`. It reports the real mic,
  push-to-talk, TTS, confirmation and provider-health state; it never displays
  transcripts or spoken text. Missing services show `UNAVAILABLE` with a reason.
- Core composition now wires a `VoiceManager` with labelled mock STT/TTS by
  default. `RealSTTProvider`/`RealTTSProvider` are availability-checked
  boundaries requiring injected callables; no audio engine was installed.
- The page shows `MOCK` in the default build, verified in a live Windows window.

Verification: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_phase_uis_viewmodels.py tests/qt/test_phase_uis_pages.py tests/unit/test_voice.py` → all passed;
full suite → **619 passed**; ruff clean. Real microphone, STT/TTS engine and
interrupt latency remain unvalidated. See ADR-012.