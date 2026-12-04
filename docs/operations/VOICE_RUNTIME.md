# Voice runtime requirements

Orion's default voice providers are real, non-mock adapters in
`orion.voice.providers_windows`. They fail closed rather than fabricating a
transcript or spoken response.

## Install the voice extras

```powershell
.\\.venv\\Scripts\\python.exe -m pip install -e ".[voice]"
```

## TTS (working)
- Runtime: `pyttsx3` 2.99 with Windows SAPI voices.
- Verified with two installed voices on this workstation.
- Provider: `RealTTSProvider`, `is_mock=False`, `is_available=True`.

## STT (working, CPU)

- Runtime: `faster-whisper` 1.2.1 (CTranslate2 4.9.2) on CPU with `int8`.
- Adapter: `RealSTTProvider` with `_transcribe_with_whisper`.
- Default model: `tiny.en` (downloaded on first use from Hugging Face).
- Audio contract: 16-bit PCM, mono or stereo, raw or WAV. Raw capture is
  assumed to be 16 kHz mono; WAV headers are honoured and non-16 kHz audio is
  linearly resampled to 16 kHz before inference.
- Silence is rejected before inference (int16 peak below ~0.3% of full scale),
  so an empty push-to-talk press never produces invented words.
- Confidence is `exp(mean avg_logprob)` clipped to `[0, 1]`, not a fabricated
  `1.0`. Clean `tiny.en` speech typically scores ~0.6-0.9, so the default
  0.7 confirmation threshold may ask for confirmation. Raise accuracy with
  `ORION_WHISPER_MODEL=base.en` if needed.

Environment overrides:

| Variable | Default | Notes |
| --- | --- | --- |
| `ORION_WHISPER_MODEL` | `tiny.en` | `small.en`, `base.en`, ... |
| `ORION_WHISPER_DEVICE` | `cpu` | `cuda` requires a matching CTranslate2/CUDA stack |
| `ORION_WHISPER_COMPUTE_TYPE` | `int8` (`cpu`) / `float16` (`cuda`) | CTranslate2 compute type |

### Live validation (2026-12-04)

```powershell
$env:PYTHONPATH = "src"
.\\.venv\\Scripts\\python.exe C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion_stt_provider_check.py
```

Observed on this workstation (SAPI-synthesized 22.05 kHz WAV, resampled by the
adapter):

```text
stt_runtime='faster-whisper'
provider_available=True missing=() reason=''
transcribe_seconds=1.91
transcript='A Ryan voice input is working correctly.'
confidence=0.65 language=en
silence_error=VoiceProviderCallError: no speech detected in recorded audio
silence_failed_closed=True
word_hits=5/6
```

`tiny.en` misheard "Orion" as "A Ryan"; the rest of the phrase was correct and
the confidence correctly fell below the confirmation threshold. Use a larger
model when accuracy matters more than latency.

### Notes and limits

- The unrelated PyPI package named `whisper` (a Graphite time-series database
  client, version 1.1.10) is installed in this virtual environment but is **not**
  an STT engine. The adapter only accepts an OpenAI-Whisper style module that
  exposes `load_model`, so the Graphite package is rejected instead of being
  reported as working STT.
- The first transcription downloads the CTranslate2 model and the Silero VAD
  model, so it requires network access. Later runs work offline from the
  Hugging Face cache.
- The model is cached per process and inference is serialized by a lock;
  push-to-talk is not designed for concurrent utterances.
- `av` must stay below 16: faster-whisper 1.2.x calls
  `av.open(..., metadata_errors=...)`, which av 16+ removed.
- Audio is never written to disk by the adapter (`AudioRetention.NONE`).
