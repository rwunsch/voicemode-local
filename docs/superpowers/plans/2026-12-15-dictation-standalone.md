# Dictation standalone (Windows, then Mac) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dictation runs on its own from sign-in, natively, with its own box, its own choice of speech server, and the voice state read from where voice runs.

**Architecture:** The helper (`voice_mode.dictation`) no longer runs under the voice host. A sign-in entry starts it (Windows Startup folder, Mac LaunchAgent). It shows words in its own native window. It reads "listening", "muted" and "paused" from the local voice and from a configured voice home (WSL over `\\wsl.localhost`). The WSL voice server writes a listening heartbeat file for that.

**Tech Stack:** Python 3.10+, ctypes (user32, gdi32), PyObjC (Cocoa, Quartz, Carbon hotkeys) on the Mac, numpy, sounddevice, `vml_supervisor`, `control_transport.py`.

**Spec:** docs/superpowers/specs/2026-12-15-dictation-standalone-design.md (builds on 2026-12-03-dictation-design.md)

**Base:** branch feat/dictation at 120b188 (Tasks 1-7 of the 2026-12-03 plan done; its Task 8 real check still open).

## Global Constraints

- No audio or words on disk, in logs or in command lines. Logs: times, lengths, result codes, error type names.
- No clipboard (except the insert step: ruling R-PASTE below). No keyboard hook for dictation. The box never takes the focus. Default off.
- Speech server: loopback addresses only, proxies off. Never OpenAI or any remote server.
- Dictation never runs through the WSL bridge. Voice and the conch queue are not changed, except the listening heartbeat file (Task 1).
- Files of the voice home are only read, never written, renamed or deleted, by the helper.
- No `wsl.exe` call at press time. A press waits at most 0.3 s for all voice-state reads together; slow or unreadable counts as free (ruling R8).
- Longest dictation 60 s. Shorter than 0.8 s or peak below 600 = nothing heard (unchanged).
- New copied files go into `patches/manifest.json` and/or `patches/manifest.windows.json`, with the INTENDED lists in `tests/test_apply_py.py` and `tests/test_native_manifest.py` (ruling R4).
- Every test that touches settings or state passes its own home folder; none reads the real `~/.voicemode` or the real Startup folder or `~/Library/LaunchAgents`.
- Commits carry no AI attribution lines (ruling R5). Nothing is pushed without the owner's go.
- Heavy runs at nice 19 with idle I/O.
- Ruling (Task 8 review, 2026-12-15): `VOICEMODE_DICTATE` is decided by `voicemode.env` only
  (one reader, `voice_pill_state.dictation_switched_on`): `dictate run`, `dictate status`,
  `status` and the control channel ignore the environment. Reason: the sign-in entry never sees a
  connector's or FELIX's environment, so an environment value can only mislead.
- Ruling R-PASTE (Robert, 2026-12-15, after his real check: SendInput typing garbles text in the
  Windows 11 Notepad unless paced at 30 ms or more): dictation pastes by default
  (`VOICEMODE_DICTATE_INSERT=paste`; `type` stays, paced at 40 ms per character). This replaces
  "No clipboard" for the insert step only: the words go on the clipboard with the three formats
  that keep them out of clipboard history and the cloud clipboard, Ctrl+V is pressed, and the
  saved clipboard is put back after 0.3 s unless something new was copied. Task 8b.

## Review Focus

1. WSL voice listening: Windows dictation does not start; after the voice server dies the block ends within 2 s (Tasks 1, 2).
2. The WSL `paused.json` is never deleted by the Windows helper (Task 2).
3. A stopped WSL, a missing voice home, or a slow `\\wsl.localhost` read never delays a press past 0.3 s and never stops dictation (Task 2, real check in Task 8).
4. Two helpers never run at once: sign-in entry, `dictate on` and an old voice host all racing (Tasks 6, 7).
5. The box never takes the focus and is click-through (Tasks 5, 11).
6. The native speech server is not started when a loopback one answers; nothing remote is ever asked (Tasks 3, 4).

---

## Windows

### Task 1: The voice server writes a listening heartbeat

**Files:** Modify `patches/voice_pill_state.py` (new `listening_beat()`, `listening_end()`, `listening_until(base)`), the recording loop patch (`patches/patch_mic_mute.py` or a new `patches/patch_listening_beat.py` with its manifest line); Test `tests/test_listening_beat.py`.

**Interfaces — Produces:** `<base>/pill/listening.json` = `{"until": <epoch float>}`; `listening_beat(base=None, now=time.time)` writes it at most every 0.5 s with `until = now + 2.0`; `listening_end(base=None)` removes it; `listening_until(base) -> float | None` (read only, never deletes).

- [ ] Failing tests:
  - 10 beats within 0.4 s write the file once; a beat 0.6 s later writes again.
  - `until` is now + 2.0; the file holds only `until`.
  - `listening_end` removes it; a missing file is fine.
  - the patched recording loop calls the beat each chunk and the end in its `finally` (patch test, as the mic-mute patch tests do).
  - an unwritable folder: the beat logs nothing per chunk and never raises.
- [ ] Fail, implement, pass, commit `feat(dictation): the voice server writes a listening heartbeat`.

### Task 2: Voice state from the voice home, read only

**Files:** Modify `patches/dictation.py` (`voice_state_reader`, `same_as_talk`); Create `patches/dictation_voice_home.py`; Test `tests/test_dictation_voice_home.py`; Modify manifests.

**Interfaces — Consumes:** Task 1's file. **Produces:** `voice_home(setting) -> Path | None` from `VOICEMODE_DICTATE_VOICE_HOME`; `remote_state(home, now) -> "listening" | "muted" | "free"`: `pill/listening.json` with `until > now` = listening; `pill/mic-mute.json` `on` true, or unreadable = muted; `pill/paused.json` present = muted; else free. `voice_state_reader(..., homes=[...])`: local state first (unchanged), then each home; all within one 0.3 s bound. `same_as_talk` also reads `VOICEMODE_PTT_KEY` from the home's `voicemode.env`.

- [ ] Failing tests:
  - each file case above, with a fake clock; `until` in the past = free.
  - a `paused.json` whose owner pid does not exist here is still present after the read (the trap).
  - a home path that does not exist = free, no error; a read that sleeps 1 s = free within 0.35 s.
  - unset `VOICEMODE_DICTATE_VOICE_HOME` reads no remote file (a spy on `open`).
  - talk key `ctrl+alt+space` only in the home's `voicemode.env` = the same-keys message.
- [ ] Fail, implement, pass, commit.

### Task 3: Choose a loopback speech server that answers

**Files:** Modify `patches/dictation.py` (`speech_url`, `recogniser`); Test `tests/test_dictation_speech.py`.

**Interfaces — Produces:** `candidates(setting, home) -> list[str]`: `VOICEMODE_DICTATE_STT_URLS`, else loopback entries of `VOICEMODE_STT_BASE_URLS` locally, then in the home's `voicemode.env`; duplicates dropped; remote entries dropped. `pick(candidates, probe, clock) -> str | None`: first whose `probe(url)` is true within 0.5 s; kept 30 s. `probe` = GET `<url without /v1>/health` with proxies off, any 2xx.

- [ ] Failing tests:
  - a remote first entry is never probed (the probe is a spy).
  - the first dead, the second alive = the second; kept for 30 s, probed again after.
  - none alive = None (Task 4 takes over).
  - a server that answers only after 1 s = not picked, and `pick` returns within 0.6 s.
  - `HTTP_PROXY` set in the environment is not used (a fake proxy handler sees nothing).
- [ ] Fail, implement, pass, commit.

### Task 4: Native whisper fallback, leased on demand

**Files:** Modify `patches/dictation.py` (recogniser), `scripts/windows/voicemode_native.py` (a `dictate run` helper that builds an `stt`-only profile); Test `tests/test_dictation_native_stt.py`, `tests/test_voicemode_native.py`.

**Interfaces — Consumes:** Task 3. `vml_supervisor.services.ensure_services(profile, pid)` and `release(profile, pid)` with a profile whose `services == ("stt",)`. **Produces:** `NativeSpeech(start, stop, clock)` with `url() -> str` (starts once, waits up to 20 s), `idle_check()` (releases after 600 s with no turn).

- [ ] Failing tests (fakes for start and stop):
  - Task 3 found a server: native start not called.
  - none found: recording starts at once; the start runs on its own thread; the final request waits for it within the 60 s limit.
  - start fails: "No local speech recognition", the next press tries again.
  - no turn for 600 s: stop called once; a press after that starts again.
  - the helper's own lease only: a voice connector's lease on the same install is not released (supervisor test with two pids).
- [ ] Fail, implement, pass, commit.

### Task 5: The helper's own box (Windows)

**Files:** Create `patches/dictation_box_windows.py`; Modify `patches/dictation.py` (`run`: `show` and `on_change` drive the box; `pill_shower` no longer used); Test `tests/test_dictation_box_windows.py` (pure parts anywhere; window on Windows Python, as the transport tests do); Modify `patches/manifest.windows.json`.

**Interfaces — Consumes:** `Dictation.status()`, `on_change`. **Produces:** `view(status) -> {"show": bool, "title": str, "text": str}` (pure; text = last 230 characters); `Box()` with `update(view)` and `close()`, own thread and message loop; styles `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST`, `SW_SHOWNOACTIVATE`; bottom centre of the monitor with the foreground window, 640 logical px wide, per-monitor DPI.

- [ ] Failing tests:
  - `view` titles exactly "Listening", "Writing" and the problem message; idle = hidden; 1.5 s after done = hidden.
  - the extended style has all five bits; `ShowWindow` is called with 4 (Windows).
  - after `update`, `GetForegroundWindow()` is unchanged (Windows; a test window owns the focus).
  - the window text set with `SetWindowTextW` is the title only; no words in any log line (marker word test, as Task 3 of the 2026-12-03 plan).
  - `close()` ends the thread within 1 s.
- [ ] Fail, implement, pass; screenshots light and dark of listening, writing and a problem; commit.

### Task 6: The helper runs on its own

**Files:** Modify `patches/dictation.py` (`main`: per-platform modules; logs to `<root>\run\dictation.log` when given `--log`), `vml_profiles/claude.py` (drop `dictation` from `helper_specs` and `MODE_SETTINGS`), `scripts/windows/voicemode_native.py` (new command `dictate run`; `voice_mode_settings` still turns the control channel on for dictation, so a native voice's listening stays visible); Test `tests/test_voicemode_native.py`, `tests/test_vml_profile_claude.py`, `tests/test_dictation_endpoint.py`.

**Interfaces — Produces:** `voicemode_native.py dictate run`: finds the active runtime (`active.json`), runs its `pythonw.exe -m voice_mode.dictation --log <root>\run\dictation.log`, exits with the helper's code; no lease is taken.

- [ ] Failing tests:
  - the voice host's helper list has no `dictation`, with `VOICEMODE_DICTATE=on` in the environment.
  - `dictate run` with no runtime: one line naming `setup`, exit 1.
  - `dictate run` command line holds no setting values and no words (argv check).
  - a second `dictate run` while one runs exits 0 at once (endpoint taken).
  - the helper starts with no voice host, no lease and no pill (state files under a test root).
- [ ] Fail, implement, pass, commit.

### Task 7: Sign-in entry and the switch (Windows)

**Files:** Modify `scripts/windows/voicemode_native.py` (`switch` for dictation, `switch_status`); Test `tests/test_voicemode_native.py`.

**Interfaces — Produces:** `dictate on`: writes `VOICEMODE_DICTATE=on`; writes `voicemode-dictation.cmd` (the pill's format: `chcp 65001`, UTF-8 without BOM, `start "" /min`, stable Python `pythonw.exe` + `voicemode_native.py dictate run`); fills `VOICEMODE_DICTATE_VOICE_HOME` once when WSL and its `.voicemode` are found (`wsl.exe -e sh -c 'wslpath -w "$HOME"'`, 10 s bound) and prints it; starts the helper now, detached, outside any job. `dictate off`: writes off, removes the `.cmd`, stops the running helper (checked with `procs.owned`). `dictate status`: on/off; sign-in entry yes/no; running (pid) or not; speech server in use or "none answers"; voice home or "none". The Startup folder can be replaced in tests (`VOICEMODE_STARTUP_DIR` or a parameter).

- [ ] Failing tests:
  - on, then the `.cmd` exists with the exact text; off removes it; off twice is fine.
  - a path with a non-ASCII user name survives in the `.cmd`.
  - on while a helper runs: no second one (status endpoint fake).
  - off stops only a process whose command line holds `voice_mode.dictation` (a stranger with the same pid is not touched).
  - no WSL: the voice home is not written; WSL found: written once, not overwritten when already set.
  - the environment wins over the file: the note is printed, as today.
- [ ] Fail, implement, pass, commit.

### Task 8: Pill unwired, docs, real check on Windows

**Files:** Modify `patches/voice_pill.py` (stop asking `dictation_client`; code kept behind `VOICEMODE_PILL_DICTATION=false` default), `docs/dictation/README.md`, `CLAUDE.md` dictation section, `docs/felix-integration/README.md` (FELIX calls `dictate on`; the environment alone starts nothing); Test `tests/test_voice_pill.py`.

- [ ] Failing test: with a dictation helper answering, the snapshot has no `dictation` key and the pill is not started by a press.
- [ ] Docs: the start at sign-in, the voice home, the speech server order, the native fallback, the box, limits (stale WSL `paused.json`, admin apps).
- [ ] Full Linux suite, node tests, Windows transport runner green.
- [ ] Real check by the owner on the laptop (voice in WSL, dictation native): sign in with `dictate on`; dictate with WSL voice idle, listening, speaking, muted and paused; WSL shut down (`wsl --shutdown`): dictation still works and does not start WSL by itself; speech from WSL 2022 and, with WSL down, from the native fallback; box never takes the focus; Defender. German and English.
- [ ] Release only with the owner's go.

## Mac

### Task 9: POSIX endpoint and platform entry

**Files:** Modify `patches/dictation_client.py` (stale-socket check), `patches/dictation.py` (`main` on darwin loads `dictation_macos`); Test `tests/test_dictation_endpoint.py`.

- [ ] Failing tests: only `ECONNREFUSED` makes the old socket stale and replaceable; `EACCES` or a timeout keeps it and the new helper exits; `main` on darwin imports `dictation_macos` (fake module).
- [ ] Fail, implement, pass, commit.

### Task 10: Mac keys and typing

**Files:** Create `patches/dictation_macos.py`; Test `tests/test_dictation_macos.py` (pure parts on Linux; real parts on a Mac through FELIX-voice); Modify `patches/manifest.json` (Mac copy).

**Interfaces — Produces:** the `dictation_windows` interface: `register(hk) -> str`, `loop(on_press, on_release)`, `stop()`, `Keyboard.held()/type(text)`. Carbon `RegisterEventHotKey` (pressed and released events, no event tap); `held()` from `CGEventSourceFlagsState`; `type()` posts `CGEventKeyboardSetUnicodeString` in pieces of at most 20 UTF-16 units; `permissions() -> list[str]` ("Accessibility") from `AXIsProcessTrusted`.

- [ ] Failing tests:
  - pieces: a 45-unit text gives 20, 20, 5; a surrogate pair is never split.
  - modifier names map to Carbon masks (cmd, alt, ctrl, shift); a taken shortcut (`eventHotKeyExistsErr`) = "<keys> is used by another program".
  - no Accessibility: `type` is not called and the turn says "Not written: allow Accessibility for <program>".
  - the Mac default key comes from the owner's answer (spec, open question); until then the test is marked xfail with that reason.
- [ ] Fail, implement, pass, commit.

### Task 11: The helper's own box (Mac)

**Files:** Create `patches/dictation_box_macos.py`; Modify `patches/dictation.py` (darwin run: AppKit main thread, helper threads post to it); Test `tests/test_dictation_box_macos.py`.

**Interfaces — Consumes:** Task 5's `view()`. **Produces:** `Box()` with `update(view)` and `close()`: `NSPanel` with `NSWindowStyleMaskNonactivatingPanel`, `ignoresMouseEvents`, level floating, `canJoinAllSpaces`; app policy accessory; bottom centre of the screen with the key window.

- [ ] Failing tests: policy is accessory before the first window; `update` never calls `activateIgnoringOtherApps` or `makeKeyWindow` (spies); on a Mac, the frontmost app is unchanged after `update` (FELIX-voice).
- [ ] Fail, implement, pass; screenshots light and dark; commit.

### Task 12: LaunchAgent and `voicemode-switch dictate`

**Files:** Modify `voicemode-switch` (`dictate on|off|status`), `install-mac.sh` (pyobjc Cocoa and Quartz pinned to the installed pyobjc-core, only if missing); Test `tests/test_voicemode_switch_dictate.py`.

**Interfaces — Produces:** `~/Library/LaunchAgents/com.voicemode-local.dictation.plist` (`ProgramArguments`: the venv Python, `-m voice_mode.dictation --log ~/.voicemode/logs/dictation.log`; `RunAtLoad` true; `KeepAlive` false); `launchctl bootstrap gui/<uid>` on on, `bootout` on off. Status as on Windows. The LaunchAgents folder can be replaced in tests.

**Changed 2026-12-29 (owner):** the plist also has `EnvironmentVariables` with exactly one name, `VOICEMODE_DICTATE_STT_COMMAND`: the helper starts its own speech server (`scripts/dictate_stt.py`) when none answers.

- [ ] Failing tests: the plist's exact keys; no setting values in `ProgramArguments`; on twice keeps one agent; off removes the file and calls bootout; `launchctl` is a fake on Linux.
- [ ] Fail, implement, pass, commit.

### Task 13: Mac docs and real check

**Files:** Modify `docs/dictation/README.md`.

- [ ] Docs: Mac settings, permissions (which program gets them under launchd), the default key.
- [ ] Real check through FELIX-voice on FELIX-MAC: sign in with `dictate on`; Microphone and Accessibility prompts; voice listening and muted on the same Mac block dictation; box never takes the focus; Terminal and one other app.
- [ ] Release only with the owner's go.
