# Audio deadlines and the loop watchdog (FELIX #2095)

| | |
|---|---|
| Status | built, unit + pristine-8.12.0 tests green; NOT yet seen on a real hang |
| Last updated | 2026-12-31 (closing the stream off the loop) |
| Files | `patches/audio_deadline.py` (logic), `patches/patch_audio_deadline.py` (wiring), `patches/voice_pill.py` + `ui/pill/model.js` ("Not responding") |

## The field report
Mac, Copilot desktop, FELIX 0.9.1 (= v1.2.24), 2026-11-27: `converse` started 13:04:16Z and the
client gave up after 180 s; `voice_stop` (one unlink) at 13:08:20Z also timed out after 180 s;
the pill showed Speaking with no audio. So the voice server's event loop answered nothing.
**Which call hung is unknown** (no stack was taken).

## What upstream 8.12.0 does on the event loop (read in the code)
- `core.py` chimes and system audio: `player.play(..., blocking=True)` waits for the end of
  playback with **no timeout** (`audio_player.py` `wait()`). A device that stops calling back
  never ends it.
- `tools/converse.py`: `sd._terminate(); sd._initialize()` at the start of every converse.
- The control socket answers on its own threads, so its status kept saying `speaking`
  while the loop was dead. That is why the pill showed a stale Speaking.

## What we do
- **Deadlines.** Those calls run on a thread of their own. A sound is a miss when the device takes
  no audio for `VOICEMODE_AUDIO_DEADLINE_S` (default 10; 0 = off, as before); until 2026-12-30 it
  was the sound's length plus that, which cut slow playback. Starting and closing the stream may
  each take twice the setting, the device refresh once. A miss marks the process
  *wedged*: a stuck CoreAudio call cannot be cancelled from Python. That converse (and any
  later one) returns "Voice stopped: the audio device did not respond (...). The voice
  server exits now ... restart the chat (in FELIX, restart FELIX) ...", and the process exits
  with code 75 two seconds later.
- **A miss ends the turn at once** (code review of 33d87cb). upstream catches a chime's
  failure (`except Exception`) and carries on, and its TTS playback then waits on
  `asyncio.to_thread` with no deadline, so a miss alone did not end the turn. Now: once
  wedged, every later device call fails at once; the outermost wrapper runs the turn under
  `audio_deadline.guard`, which cancels it within 0.25 s of the miss and returns the message;
  and the exit is scheduled at the miss itself (after 30 s, `WEDGED_EXIT_CAP_S`), brought
  forward to 2 s once the reply has gone out.
- **Watchdog.** A loop task stamps a heartbeat every second; a thread checks it. Stuck longer
  than `VOICEMODE_LOOP_STALL_EXIT_S` (default 90, below the 180 s client timeout; 0 = off):
  every thread's stack goes to a stall file and the log, then exit 75 (without
  `logging.shutdown()`, which could block on a handler lock held by a thread stuck on stderr). `faulthandler.dump_traceback_later`
  (limit + 15 s, re-armed every 10 s, not every beat) is the backstop if the GIL itself is held. A checking thread that was itself
  away > 5 s means the machine slept, so the stamp is renewed instead.
- **Pill.** The status reply carries `loop_lag_s`. Above 10 s the pill shows **Not responding**
  ("Voice server not responding") instead of Speaking or Listening. There is no heartbeat file.

## Stall files (for diagnostics)
voice-mode logs only to stderr unless `VOICEMODE_DEBUG` is set (`config.py` basicConfig), and
a host may not keep stderr, so every dump also goes to a file of its own:

- `<VOICEMODE_BASE_DIR, else ~/.voicemode>/logs/stall/stall-<UTC yyyymmddThhmmssZ>.txt`
  (`-1`, `-2` ... when that second is taken). Reason, UTC time, pid, `loop_lag_s`, Python
  version and platform, then each thread's stack. Stacks only: no locals, tool arguments or
  message text (but they do contain file paths, e.g. the home folder). The last 5 are kept.
- `logs/stall/backstop-<pid>.txt`, opened when the watchdog starts, for faulthandler's
  backstop (it can only write to a file already open). Empty unless it fired; empty ones of
  voice servers that are no longer running are removed at the next start (never another live
  server's open file; on Windows only files no process holds open can be deleted anyway),
  non-empty ones kept (last 5).

## Log lines (logger `voicemode.audio_deadline`, level ERROR, stderr)
- `audio device not responding: <reason>; the voice server will exit after this turn`
- `the voice server's event loop was stuck for <N> s (limit VOICEMODE_LOOP_STALL_EXIT_S=<L>); exiting so a fresh one can start`
- `voice server stack dump (<why>) written to <path>`, then the same text as the stall file
- faulthandler also writes `Current thread ... (most recent call first):` blocks to stderr.

## Not known yet
- Whether the host restarts an exited server. Claude Code shows the MCP as failed (reconnect
  with `/mcp`); Copilot desktop and FELIX's `scripts/launch.js` do not respawn (FELIX-voice,
  2026-11-27). Hence the message says "restart the chat".
- Whether a legitimately slow loop (a very slow Windows laptop) ever exceeds 90 s. Not
  measured; `VOICEMODE_LOOP_STALL_EXIT_S=0` turns the exit off.
- After an exit the conch is released by the kernel flock and the dead holder is skipped
  (read in `conch.py`, not run live).

## Measured: the device refresh is not "~1ms" here
- 2026-11-27 22:55Z, live, n=1: `Pa_Initialize()` in the device refresh did not return within
  10 s at load average 24, while the Windows native setup installed 115 packages. The loop was
  fine (`loop_lag_s` 0.3). The server exited as designed (stall-20261127T225508Z.txt). Whether
  it would have returned later is unknown.
- 2026-11-28 00:03 CET, `sd._terminate(); sd._initialize()` in a separate process at nice 19,
  load 6.9-7.0, WSLg: n=50, median 699 ms, p95 911 ms, max 2070 ms. Upstream's comment says
  "~1ms". So at load 7 the 10 s deadline has about 5x headroom over the worst run; at load 24 it
  had none. Not measured: the distribution under load 15-25 (needs a deliberate load, and
  Robert's CPU is often busy). Hypothesis only: host CPU load starves the WSL audio bridge.

## The buffered TTS wait (2026-12-30, `patches/patch_playback_wait.py`)
`core.py::_wait_for_player_with_control` looped on `player.playback_complete` with no limit; only
the output stream's callbacks set it. A device that stopped calling back hung converse and kept
the voice floor (reproduced with a stub `OutputStream`; not seen on a real device).

- **Progress, not total time.** Every device callback takes one block (2048 samples, 85 ms at
  24 kHz) from `player.audio_queue`. converse gives up once the queue has not moved for
  `VOICEMODE_AUDIO_DEADLINE_S` (default 10; 0 = no limit). A slow device that keeps playing is
  never cut, however late it is; a first version limited the total time and cut such playback
  (found in review). One poll counts at most 1 s (machine sleep).
- Pause does not matter: this player ignores it, so a paused state says nothing about the device.
- On giving up: one WARNING (`TTS playback did not finish: the audio device took no audio for
  <N> s; ...`), the player is
  stopped and closed on a thread nobody waits for, the remaining parts of a long reply are not
  sent, and converse returns "Voice playback did not finish ..." without listening. The floor is
  released, also with `hold_conch=true`.
- **`turns=[...]`** has the same rule in both of its waits, `_play_samples_blocking` (only say
  turns, on a worker thread) and `_play_samples_controllable` (with an ask turn, on the loop, also
  for a replayed question). Later turns are neither generated nor spoken. Say turns return the
  same message with the turn it stopped in. A survey keeps the replies it has: `stopped_at` has
  reason `playback_unfinished` and a `message`, and the turn that was cut is `not_reached`, so the
  agent may ask it again.
- Unlike the calls above, the process is **not** marked wedged at once: the device may be
  back. If that close is still running at the device refresh of the next converse, and for
  `VOICEMODE_AUDIO_DEADLINE_S` more, it is marked wedged there and exits as described, without calling `sd._terminate()`, which would close the
  same stream from a second thread. The microphone recovery in the recording code (two more
  `sd._terminate()` calls) checks the same.

## Closing the stream (2026-12-31, same files)
Up to v1.4.6 a stop, skip, hold or barge-in called `player.stop()` on the event loop, before the
progress check. On a stalled device that call may never return, so a Stop pressed during a stall
froze the server until the loop watchdog (90 s). Reproduced with a stub whose `stop()` never
returns; not seen on a real device. Now every close on these paths has a thread of its own:

| Call site | Close | Waited for |
|---|---|---|
| one message, ask turn, replayed question: stop, skip, hold, barge-in | `audio_deadline.cut` | 0.2 s (`CUT_WAIT_S`), then the turn goes on; the outcome is the same |
| the same three, normal end of playback | `finish` | `VOICEMODE_AUDIO_DEADLINE_S`; a stop, skip or hold ends the wait |
| say turns, normal end (worker thread) | `finish_blocking` | the same; a cancel ends the wait |
| cancelled (ESC): message, say turn, ask turn; `finally` | `release` | not at all |
| device went silent | `abandon` | not at all |
| chimes, system audio, cached replay | on the thread that plays them (`play`) | as before; when cancelled, the sound is cut there |

- **One owner.** From then on only that thread touches the player's stream (`vml_closing`).
- **Nothing races it.** Before a stream is opened (TTS request, say turn, ask turn, chime,
  recording) and before `sd._terminate()`, `settle_closes` (`refuse_if_close_stuck` on worker
  threads) waits for unfinished closes, for up to `VOICEMODE_AUDIO_DEADLINE_S`, off the loop. So a
  slow close only delays the next call; one that is still stuck then marks the process wedged.
  After a skip or hold on a dead device the turn therefore ends with "Voice stopped", not a recording.
- **Leaving.** sounddevice calls `Pa_Terminate` in its exit handler, which deadlocks with a close
  still running (the client closed stdin mid-sentence). Our handler runs before it, waits up to 3 s
  (`EXIT_WAIT_S`) for unfinished closes, and ends the process with code 0 if one is still stuck.
- `VOICEMODE_AUDIO_DEADLINE_S=0`: the closes run where they did, with no limit.

## Not covered (known gap)
- **A silent spell longer than the deadline:** a device that takes no audio for more than 10 s and
  would then have recovered is given up on. Raise `VOICEMODE_AUDIO_DEADLINE_S` there.
- **Opening on the loop:** `player.play()` for one message and for ask turns still opens and starts
  the stream on the event loop. One that hangs there is caught only by the loop watchdog.
- **The recording stream's close** runs on the recording thread with no limit of its own.
- **Streaming TTS playback** (`voice_mode/streaming.py`): `stream.start()`, `stream.write()`
  and `stream.stop()` run on the event loop with no per-call deadline; this patch does not touch
  that file. A device that hangs there is caught only by the loop watchdog (stall file, exit
  after `VOICEMODE_LOOP_STALL_EXIT_S`, default 90 s), and the pill shows "Not responding" after
  10 s. Buffered playback (streaming off) is limited as described above. FELIX runs
  streaming off whenever barge-in may listen (FELIX-voice, 2026-11-27, read not measured here).
  Named by FELIX-voice on rereading; left for a later release.

## Behaviour changes
- behaviour change: a stop, skip, hold or barge-in no longer waits more than 0.2 s for the audio device to close, and cancelling a call (ESC) now cuts a message, chime or replay that is playing instead of letting it play out, old behaviour via `VOICEMODE_AUDIO_DEADLINE_S=0`
- behaviour change: buffered TTS playback (one message or `turns=[...]`) ends the turn once the audio device has taken no audio for 10 s, with "Voice playback did not finish", instead of waiting for ever, old behaviour via `VOICEMODE_AUDIO_DEADLINE_S=0` (which also turns off the deadlines on chimes and the device refresh)
- behaviour change: a stuck audio call or event loop ends the voice server (exit 75), old behaviour via `VOICEMODE_AUDIO_DEADLINE_S=0` and `VOICEMODE_LOOP_STALL_EXIT_S=0`
