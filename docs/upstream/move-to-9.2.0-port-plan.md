# voice-mode 8.12.0 → 9.2.0 port plan, refreshed against main 8359c41 (v1.2.28), 2026-11-29

Source: a research agent's run, read-only. It applied every manifest step per target, past failures, to a pristine 9.2.0 wheel. Its runs and diffs are in `runs/` and `tools/` here. The main session re-checked the resolver seeding finding (**re-checked**).

## Results
- **Apply:** POSIX 40/49 targets apply, 9 fail. Windows 41/52 apply, 11 fail. These are the same failures as the 2026-11-28 assessment. The new patches (turn_stats, pill_done, audio_recover, audio_deadline on core and control_socket) apply on both lists.
- **Runner check:** on 8.12.0 the runner applies 49/49 and 52/52, so it does not invent failures.
- **Import:** both patched 9.2.0 trees import (n=7 modules each).
- **Suite:** against 8.12.0, 3299 passed with 0 failed. Against 9.2.0, 45 failed and 170 errored (n=3375). Most errors come from fixtures that apply the whole manifest.

## Steps that apply cleanly but are wrong
1. **control_transport (Windows).** The 9.2.0 `unix_sockets_available()` gate runs before our pipe code (`control_socket.py:104-111`, used at 341, 610, 689, 731). The control channel would never start on native Windows. The suite catches it (3 failures in `test_control_transport_patch.py`); `apply.py` does not.
2. **voice_fallback.** The resolver refuses a voice it can't place twice: at `converse.py:3303-3307` ("❌ Error", before the conch) and at `simple_failover.py:257-267` (`attempted_endpoints: []`). So `unknown_everywhere()` never fires.
3. **conch_wakers' conch.py edit.** It would override 9.2.0's grant timing, which VM-2078 depends on.
4. **echo_labels.** A no-op: 9.2.0 has no `(voicemode):` text.

## New finding: 9.2.0 refuses Piper and German voices (**re-checked**)
Every non-OpenAI TTS endpoint is seeded with the 67 KNOWN_KOKORO_VOICES (`provider_discovery.py:34-48, 173`). `_discover_endpoints` has no caller anywhere in the package. The agent's probe with this machine's three TTS URLs: dm_martin, p_de_thorsten and p_de_eva are refused; am_puck, af_sky, bm_daniel and jf_alpha resolve (n=8). This needs a resolver patch for local voices. It is also an upstream bug to report.

## Other 9.x changes
- **Barge-in:** `mouth/hold.py:335` belongs to the separate mouth daemon; converse doesn't use it.
- **Silero:** `listen/silero.py` and `listen/detector.py:127` exist, but not in converse's recording loop.
- **PTT and turn stats:** nothing upstream.
- **heard log:** the new `heard_*.jsonl` writes every reply's text, with no setting to turn it off. That matters for FELIX #2107's numbers-only request.
- **Windows:** `heard.py:37` imports `fcntl` unconditionally. I expect a warning on every reply (inferred, not run).
- **FELIX's three patches:** all apply. `patch_load_scipy_early` is obsolete (VM-2254, `converse.py:1475`). simpleaudio is no longer a dependency, so the playback fallback is ffplay, which FELIX doesn't ship (inferred).

## Per-step classes
| Step | Class | 9.2.0 evidence |
|---|---|---|
| turns_playback_stop | OBSOLETE | #555, `converse.py:831` |
| load_scipy_early | OBSOLETE | VM-2254, `converse.py:1475` |
| conch_wakers (+copy) | OBSOLETE | VM-2078 |
| windows_tempfile | OBSOLETE | #587, `core.py:37` |
| simple_failover | PORT-SMALL: keep only the TTS timeout | #538, #552; `simple_failover.py:220` |
| session_name + native_client_folder | PORT-SMALL | #556, `converse.py:3120` |
| voice_language | PORT-SMALL | VM-2442, `converse.py:3151` |
| control_transport | PORT-SMALL, currently broken | the #588 gate |
| audio_deadline (converse) | PORT-SMALL | VM-2597's `except Exception` at `converse.py:3445` would swallow `DeadlineMissed` |
| conch_fairness | PORT-MEDIUM | VM-2045 `release(spoke=)`, `converse.py:4419` |
| voice_fallback + a new resolver patch | PORT-MEDIUM, currently broken | `converse.py:3303`, `provider_discovery.py:417` |
| echo_labels | Robert decides | VM-2442 removed the echo instruction |
| heard fcntl (Windows) | PORT-SMALL, new | `heard.py:37` |
| 17 others | UNCHANGED | |

## Batches
Each batch ends with both manifests applying to pristine 9.2.0 and the full suite green against 9.2.0.
- **B0:** 9.2.0 test sources; sort the 215 failing tests by step.
- **B1:** delete the obsolete patches; tell FELIX it can drop its scipy patch.
- **B2:** control_transport, the resolver (local voices), voice_fallback at resolution time.
- **B3:** session_name, voice_language, audio_deadline (re-raise `DeadlineMissed`), the TTS timeout.
- **B4:** conch_fairness with `spoke=`.
- **B5:** Windows: heard fcntl, plus a real Windows run of the transport tests.
- **B6:** docs (`conch_mode` is gone), then a live end-to-end check, then one release.
