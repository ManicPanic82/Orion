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
- Provider: `RealTTSProvider`, `is_mock=False`, `is_available=True`,
  `health=True`, two installed SAPI voices (David, Zira).
- `_speak_with_pyttsx3` initialises COM (`pythoncom.CoInitialize`) on the
  speaking thread. Agent replies are spoken from worker threads; without this
  SAPI never delivers its stream/word events and `runAndWait()` blocks forever.
- The `started-word` callback accepts pyttsx3's keyword arguments
  (`name`/`location`/`length`) and calls `engine.stop()` as soon as the stop
  event is set, so `stop_speaking()` interrupts within one word.
- COM is always uninitialised in a `finally` block, including when the engine
  cannot be created.

### Live validation (2026-12-06)

```powershell
$env:PYTHONPATH = "src"
.\\.venv\\Scripts\\python.exe C:\\Users\\Richard\\AppData\\Local\\Temp\\opencode\\orion_voice_tts_live_check.py
```

Observed on this workstation (GTX 1660 machine, default SAPI voice):

```text
provider=RealTTSProvider mock=False available=True
case=natural ok=True finished=True seconds=2.75 tts_state=idle last_error=None
case=interrupted ok=True finished=True stop_call_seconds=0.000 total_seconds=0.50 tts_state=interrupted last_error=None
```

The natural case spoke a short sentence to completion. The interrupt case
started a long utterance, waited 0.5 s, called `VoiceManager.stop_speaking()`
and the speaking thread finished immediately with state `interrupted`. Before
the fix this same check left the speaking thread alive after a 10 s join and
`stop()` returned without ending speech.

### Limits

- Speech output is opt-in: the Resident AI page has a "Speak replies" toggle
  (default off) that reads each completed assistant reply aloud on a worker
  thread, plus a "Stop speaking" control that calls `VoiceManager.stop_speaking`.
  Failed and cancelled turns are never spoken. The toggle is disabled with a
  visible reason when no voice service is reachable (including remote mode), when
  TTS is unavailable, or when the TTS provider is a labelled mock.
- Interruption granularity is one SAPI word event. A long pause between words
  delays the stop slightly; there is no OS-level audio-device flush.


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
- This workstation exposes **no audio input device** (`sounddevice` reports
  `default_input_device = -1` and no device with input channels). The
  push-to-talk state machine and in-memory buffering are therefore exercised
  with provider-supplied audio, not with a live microphone. No capture source
  is currently attached to `VoiceManager`, so a real microphone press will not
  produce audio until a capture backend is added and tested on hardware with an
  input device. Do not describe push-to-talk as producing live transcripts on
  this machine.

