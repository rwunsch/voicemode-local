# Kokoro ONNX consolidation: assessment (2026-11-29)

Source: a read-only research agent (code read in the repo, the voice-mode 9.2.0 wheel, and FELIX's vendored setup). Two claims re-checked by the main session are marked **re-checked**. Nothing was benchmarked; the latencies are numbers already recorded in the repo docs.

## Facts
- WSL here already runs only kokoro-onnx: GPU on 8880, CPU fallback on 8882. Native Mac, native Windows and FELIX (ports 18880-18899) are ONNX-only already.
- Docker stays either way for now: the compose file also runs Docker Whisper, and `STT_ENGINE` defaults to `docker` (voicemode-switch:657). Piper's Docker profile is there too.
- Code that exists only for the Docker Kokoro:
  - compose: the kokoro service, `docker-compose.hybrid.yml`, and the kokoro block in the gpu file;
  - voicemode-switch: about 8 blocks, including `cmd_compute` at 1626-1722, which has no test;
  - lib/tts.sh at 34-62;
  - install.sh: 4 blocks;
  - install.ps1: 2 blocks for its WSL modes;
  - about 15-17 tests, and the compute-modes docs.
- Gap: Linux or WSL without a GPU defaults to the Docker CPU Kokoro. Moving it to ONNX needs installer wiring.

## Parity: kokoro-onnx vs Kokoro-FastAPI
voice-mode sends only `model`, `input`, `voice`, `response_format` and `speed` (core.py:291-306).

| Item | Result |
|---|---|
| Formats | ONNX gives pcm and wav only; anything else gets WAV (kokoro-onnx-server.py:289, **re-checked**) |
| Streaming | No chunked streaming; our 300-character parts reduce the effect |
| Voice blending | Not supported (`a+b` returns 404) |
| Voices | 54 + dm_martin; no v0 voices, no af_jadzia |
| Voice listing | Only a `data` key, which upstream's discovery does not read (provider_discovery.py:331-334, **re-checked**) |
| GPU latency for 55 / 270 / 980 characters (n=5, 2026-11-17) | Docker 0.75 / 6.5 / 15.9 s, ONNX 1.35 / 4.6 / 19.4 s |
| CPU speed | ONNX 1.3-1.6x faster (2 runs, 2026-09-12) |
| Memory | ONNX 1.07 GB, Docker 1.50 GB |
| Disk | ONNX 482 MB, Docker 4.85 GB (CPU image) / 18 GB (GPU image) |
| Load from several sessions | Never measured, for either engine |

## Upstream 9.2.0
- `voicemode kokoro install` builds Kokoro-FastAPI (the ai-cora fork) from source.
- `service start` refuses to start if 8880 is already taken.
- Discovery is URL-based: `:8880` means kokoro.
- There is no ONNX option; #261 and #262 were closed. Swapping Docker for ONNX adds no voice_mode patch, so no drift (inferred).
- Risk: an enabled upstream kokoro unit racing for 8880 at boot.

## Options
- **A. Keep both:** costs nothing now, but keeps three Kokoro variants and the 8880 port arbitration, which has already caused two incidents.
- **B (recommended). ONNX by default everywhere, Docker Kokoro as an explicit opt-in:**
  - remove hybrid mode, the "ONNX alongside on 8882" mode, and the Docker fallback after a failed GPU install (about 120-150 lines plus tests and docs);
  - first add the `voices` key, decide on the format handling, and document no blending, no v0 voices and ja/zh as experimental;
  - measure load from several sessions on CPU.
- **C. Remove the Docker Kokoro entirely** (about 350-400 lines): needs Robert's go. Docker Whisper stays until speech recognition is native everywhere.
