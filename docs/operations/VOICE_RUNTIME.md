# Voice runtime requirements

Orion's default voice providers are real, non-mock adapters in
`orion.voice.providers_windows`. They fail closed rather than fabricating a
transcript or spoken response.

## Install the voice extras

```powershell
.\\.venv\\Scripts\\python.exe -m pip install -e ".[voice]"
```

## TTS (working)

Two real engines are supported; the factory picks the best available one and
never substitutes a mock.

### Kokoro neural TTS (preferred when installed)

- Runtime: `kokoro-onnx` 0.6.1 on ONNX Runtime CPU (the `Kokoro-82M` model, 24 kHz output).
- Adapter: `RealTTSProvider` with `_speak_with_kokoro`; playback uses
  `sounddevice.OutputStream` in 100 ms blocks so an interrupt lands within ~100 ms.
- Model files live outside the repository, by default in
  `%APPDATA%\Orion\models\tts` (or under `ORION_DATA_DIR`):
  `kokoro-v1.0.onnx` and `voices-v1.0.bin`.
- Install: `.\\.venv\\Scripts\\python.exe -m pip install kokoro-onnx`
  (pulls `phonemizer`, `espeakng-loader` and uses the installed `onnxruntime`).

Configuration:

| Variable | Default | Notes |
| --- | --- | --- |
| `ORION_KOKORO_MODEL` | `<data-dir>\models\tts\kokoro-v1.0.onnx` | ONNX weights |
| `ORION_KOKORO_VOICES` | `<data-dir>\models\tts\voices-v1.0.bin` | 54 bundled voices |
| `ORION_TTS_VOICE` | `af_sarah` | default voice (e.g. `af_heart`, `am_adam`, `am_michael`) |
| `ORION_TTS_SPEED` | `1.0` | `0.5`–`2.0` |

The Settings page lists every voice in the installed archive and persists the
choice as `voice.tts_voice` in `settings.json`; the saved choice is applied to
the voice service at startup and takes precedence over the environment
defaults. Speaking speed (0.5–2.0) is editable there too (`voice.tts_speed`)
and a **Test voice** button speaks a sample on a worker thread. Playback is
chunked by sentence and, for long sentences, at clause boundaries (≤160
characters), with a bounded synthesis lookahead so the next chunk is generated
while the current one is spoken.

Measured on this workstation (i7-6700K, CPU-only ONNX Runtime): model load
~1.9 s; the fp32 export runs at RTF ~0.41–0.47 (about 2x faster than realtime);
the int8 export runs at RTF ~3.6–3.8 because this CPU lacks VNNI. Use the fp32
model here. There is no audio input device, but output devices are available.
A three-sentence reply reached first audio in ~3.3 s including cold model load
and finished in ~10.7 s.

### Windows SAPI fallback

- Runtime: `pyttsx3` 2.99 with Windows SAPI voices (David/Zira/Mark on this
  machine). Used only when the Kokoro package, weights, voices or
  `sounddevice` are unavailable; it is a real provider, not a mock.
- Both engines report their name through `engine_name`, shown in the
  Capability Matrix.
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


## Global push-to-talk hotkey

- `orion.voice.hotkey.GlobalHotkey` registers one system-wide hotkey with the
  Win32 `RegisterHotKey` API on a dedicated message-loop thread. Press and
  release callbacks run on that thread; `RegisterHotKey` only reports the
  press, so the listener polls the key state until release.
- `VoiceManager.configure_hotkey("ctrl+shift+space")` wires press to
  `push_to_talk_start` and release to STT submission; `stop_hotkey()` always
  unregisters.
- Configure it in Settings → Voice ("Global push-to-talk hotkey"); an empty
  value disables it. The saved value is registered at startup.
- Requires Windows; elsewhere registration reports unavailable instead of
  pretending to listen.

## Microphone capture, device selection and device loss

`orion.voice.providers_windows.SoundDeviceMicCapture` is the live capture
backend: `sounddevice` at 16 kHz mono int16, with energy endpointing on the
audio callback.

- `SoundDeviceMicCapture.list_input_devices()` enumerates input-capable
  devices with `index`, `name`, `channels`, `default_samplerate` and
  `is_default`. It returns an empty list when the runtime or devices are
  unavailable.
- Select a device by index or name: `SoundDeviceMicCapture(device="USB Mic")`
  or the `ORION_MIC_DEVICE` environment variable (`2` or a device name). With no
  selection the OS default input device is used.
- `is_available()` is false when no input device exists; `start()` raises a
  typed `VoiceProviderUnavailableError` carrying the device error instead of
  pretending to listen.
- Callback status flags (overflow/underflow) and stream-stop failures are kept
  in `last_error`. `restart()` reopens the selected device after loss, and
  `stop()` always releases the stream even when the device has disappeared.

These paths are exercised with an injected fake `sounddevice` module
(`tests/unit/test_voice_vad.py`). This workstation still exposes no physical
input device, so live microphone capture remains unvalidated.

## Endpointing and barge-in

- `orion.voice.vad.SilenceDetector` ends an utterance after 800 ms of silence
  following at least 150 ms of speech (energy based, no model). The audio
  callback dispatches the endpoint on a separate thread, which finishes the
  capture and submits the transcript.
- Starting push-to-talk while Orion is speaking stops the speech immediately
  (barge-in). Both behaviours can be disabled through `VoiceSettings`
  (`vad_enabled`, `barge_in_enabled`).
- This workstation exposes no microphone, so endpointing is validated with
  synthetic PCM and a fake capture stream rather than live speech.

## STT (working, CPU)

- Runtime detection uses `find_spec` only: importing faster-whisper pulls
  CTranslate2 and its native libraries, which took minutes of CPU on a cold
  start. The runtime is imported on the first transcription instead.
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

