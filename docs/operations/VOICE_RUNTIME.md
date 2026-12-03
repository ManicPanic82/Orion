# Voice runtime requirements

Orion's default voice providers are real, non-mock adapters in
`orion.voice.providers_windows`. They fail closed rather than fabricating a
transcript or spoken response.

## TTS (working)
- Runtime: `pyttsx3` with Windows SAPI voices.
- Verified with two installed voices on this workstation.
- Provider: `RealTTSProvider`, `is_mock=False`, `is_available=True`.

## STT (unavailable until a runtime is installed)
- Current adapter: `RealSTTProvider` with a Whisper transcribe function.
- Exact runtime requirement: an importable `whisper` module that depends on a
  working CUDA/PyTorch stack. On this workstation the `whisper` module is
  present in `.venv` but its import fails because it cannot resolve its `libc`
  dependency, so the provider reports `is_available=False`.
- To make STT operational, install a Whisper-compatible runtime in the same
  interpreter as Orion (for example `openai-whisper` with matching PyTorch)
  and verify:
  ```powershell
  .\.venv\Scripts\python.exe -c "import whisper; print('whisper ready')"
  ```
- Until then the Voice page correctly reports STT as `UNAVAILABLE`; text
  operation continues normally.
