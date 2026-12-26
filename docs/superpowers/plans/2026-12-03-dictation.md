# Dictation (Windows, Pill) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hold a shortcut, speak, let go: the words appear in the Pill while speaking and are typed at the cursor.

**Architecture:** One supervised helper (`voice_mode.dictation`) owns the shortcut, microphone, recognition and typing, and answers status requests on its own owner-only control endpoint. The Pill backend asks it and adds a `dictation` object to its snapshot. Nothing passes through a file.

**Tech Stack:** Python 3.10+, ctypes (user32), numpy, sounddevice, `control_transport.py`, the Pill page.

**Spec:** docs/superpowers/specs/2026-12-03-dictation-design.md

**Scope:** Windows native with the Pill. The Mac adapter and the Orb bubble get their own plans; Task 1-3 and 5 are written to be shared by them.

## Global Constraints

- Build only after v1.3.0 and the log fix are released.
- No audio or words on disk, in logs or in command lines. Logs: times, lengths, result codes.
- Speech server: loopback addresses only, proxies off. Never OpenAI.
- `VOICEMODE_DICTATE` default `off`. `VOICEMODE_DICTATE_KEY` default `ctrl+alt+space`. `VOICEMODE_PTT_KEY` default `ctrl+space`.
- Longest dictation 60 s. Shorter than 0.8 s or peak below 600 (int16) = nothing heard.
- No clipboard. No keyboard hook for dictation. The Pill never takes the focus.
- New copied files go into `patches/manifest.json` and `patches/manifest.windows.json`; baselines stay byte-identical except listed INTENDED lines.
- Refinement of the spec's "secret token": the endpoint is owner-only (named pipe / 0600 socket), as the control socket is.

## Review Focus

1. Shortcut already taken by another program: the helper stays up, says so in status and the Pill, and works after the setting changes and it restarts (Task 4).
2. A modifier still held when the text is ready: nothing is typed as a shortcut; "Let go of all keys" after 3 s (Task 3).
3. Microphone missing or unplugged during dictation: "No microphone", and the next press works (Task 3).
4. Speech server down or slower than 60 s: "Speech recognition did not answer", no half text, next press works (Task 3).
5. Emoji, umlauts and line breaks: all typed whole; line breaks become spaces, so a chat is never sent by accident (Task 4).

---

### Task 1: Shortcut names

**Files:** Create `patches/hotkeys.py`; Test `tests/test_hotkeys.py`; Modify both manifests.

**Interfaces — Produces:** `@dataclass(frozen=True) Hotkey(mods: frozenset[str], key: str)`; `parse(text: str) -> Hotkey` (raises `ValueError` with a plain reason); `shown(hk: Hotkey, mac: bool=False) -> list[str]`; `exact(hk: Hotkey, held: set[str]) -> bool`.

- [ ] Write failing tests:
```python
assert parse("Ctrl + Alt+SPACE") == Hotkey(frozenset({"ctrl", "alt"}), "space")
assert parse("ctrl+option+space") == parse("ctrl+alt+space")
assert parse("f9") == Hotkey(frozenset(), "f9")
for bad in ("", "ctrl", "space", "shift+a", "ctrl+space+x", "ctrl+banana"):
    with pytest.raises(ValueError): parse(bad)          # letters and space need ctrl, alt or cmd
assert shown(parse("ctrl+alt+space")) == ["Ctrl", "Alt", "Space"]
assert shown(parse("ctrl+alt+space"), mac=True) == ["Ctrl", "Option", "Space"]
assert not exact(parse("ctrl+space"), {"ctrl", "shift"})
assert exact(parse("ctrl+space"), {"ctrl"})
```
- [ ] Run `pytest tests/test_hotkeys.py`: fails (no module). Implement. Passes. Commit `feat(dictation): shortcut names`.

### Task 2: Recording rules and live words (no I/O)

**Files:** Create `patches/dictation_core.py`; Test `tests/test_dictation_core.py`; Modify manifests.

**Interfaces — Produces:** `RATE=16000, MAX_S=60.0, MIN_S=0.8, SILENT_PEAK=600`; `heard(audio: np.ndarray) -> bool`; `Preview.due(samples: int, peak: int, busy: bool) -> bool` (first at 0.8 s, then every further 0.5 s, never while busy, never when silent; off for the rest of this dictation after a preview that took over 3 s); `typed(text: str) -> str` (whitespace runs to one space, control characters dropped, one space at the end, `""` stays `""`).

- [ ] Failing tests for each rule above, including `typed("a\nb\t c") == "a b c "` and `typed(" ") == ""`. Fail, implement, pass, commit.

### Task 3: The dictation turn

**Files:** Create `patches/dictation.py`; Test `tests/test_dictation.py`; Modify manifests.

**Interfaces — Consumes:** Task 2. **Produces:** `class Dictation(mic, recognise, keyboard, voice_state, show, clock)` with `press()`, `release()`, `status() -> {"state": str, "text": str, "message": str, "seq": int}`; states `idle listening writing done problem`. `mic()` is a context manager yielding int16 blocks; `recognise(audio) -> str`; `keyboard.held() -> bool`, `keyboard.type(text) -> None`; `voice_state() -> "free" | "listening" | "muted"`; `show()` opens the Pill. `speech_url(home) -> str | None`: first loopback entry of `VOICEMODE_STT_BASE_URLS`.

- [ ] Failing tests with fakes, one each:
  - normal turn: states listening, writing, done; typed once; `text` cleared from status 1.5 s after done.
  - `voice_state` listening → "Voice is listening", muted → "Microphone is paused"; microphone not opened.
  - silence → "Nothing heard", `keyboard.type` not called.
  - modifier held for 3 s → "Not written: let go of all keys".
  - microphone error, recogniser error and timeout: the messages in Review Focus 3 and 4; the next turn works.
  - 60 s: stops by itself and writes.
  - release during start, double press, press during writing: one turn only.
  - late preview after release never replaces the final text.
  - `speech_url` with a remote first entry returns the loopback one; with none returns None and the turn says "No local speech recognition".
  - no log line and no file under the base folder contains a marker word that was dictated.
- [ ] Fail, implement, pass, commit `feat(dictation): the dictation turn`.

### Task 4: Windows keys and typing

**Files:** Create `patches/dictation_windows.py`; Test `tests/test_dictation_windows.py` (pure parts anywhere; real parts on Windows Python, as the transport tests do); Modify `patches/manifest.windows.json`.

**Interfaces — Consumes:** `Hotkey`, `Dictation`. **Produces:** `register(hk) -> str` ("" or the reason), `loop(on_press, on_release)`, `Keyboard.held/type`, `units(text) -> list[int]` (UTF-16 units).

- [ ] Failing tests: `units("ä😀") == [0xE4, 0xD83D, 0xDE00]`; INPUT size 40 on 64-bit; `ERROR_HOTKEY_ALREADY_REGISTERED` (1409) → "Ctrl+Alt+Space is used by another program"; a blocked SendInput raises `OSError`; registering a free combination twice from two processes: second gets the reason (Windows).
- [ ] Fail, implement (RegisterHotKey with MOD_NOREPEAT; release found with GetAsyncKeyState every 20 ms; KEYEVENTF_UNICODE), pass, commit.

### Task 5: Endpoint, main program, supervisor

**Files:** Modify `patches/dictation.py` (`main`), `vml_profiles/claude.py:helper_specs`, `scripts/windows/voicemode_native.py`, `patches/patch_env_allowlist.py`; Create `patches/dictation_client.py`; Test `tests/test_dictation_endpoint.py`, `tests/test_voicemode_native.py`.

**Interfaces — Produces:** endpoint at `voicemode_base()/"dictation.sock"` through `control_transport`; `dictation_client.status(home=None) -> dict` (`{}` when absent, within 0.3 s); helper kind `dictation`, `platforms=("win32",)`, `needs_mode=False`.

- [ ] Failing tests: status round trip; another user's endpoint refused (Windows); `VOICEMODE_DICTATE` unset → helper not started, `on` → started, `off` → stopped; invalid key → status `problem` with the reason and the default in use; two helpers: the second exits.
- [ ] Fail, implement, pass, commit.

### Task 6: The Pill shows it (look A), and the box when it is not visible (look B)

**Files:** Modify `patches/voice_pill.py` (`gather`, `build_snapshot`, `run_stdio`), `patches/pill_autostart.py`, `ui/pill/index.html|app.js|model.js|pill.css`; Test `tests/test_voice_pill.py`, `tests/pill_model.test.mjs`, `tests/test_pill_autostart.py`.

**Interfaces — Consumes:** `dictation_client.status`. **Produces:** snapshot key `dictation: null | {state, text, message}`; `pill_autostart.start_for_dictation(base) -> tuple[str, str]`, which never changes the closed marker; model `dictationView(s) -> {place: "pill"|"box"|null, title, text}`; a second window of the Pill process (`?view=dictation`, same page and colours, 640 px wide, bottom centre of the screen with the active window, click-through, never active, not in Alt+Tab). Modify `pill-windows.ps1`.

- [ ] Failing tests: snapshot interval 0.1 s while a dictation runs; `closed` is NOT changed by a dictation; place is `pill` when the Pill is visible as pill, expanded or docked, `box` when closed, minimized, tab or rail, null when idle; minimized during a dictation: the words move to the box; the box never shows together with the grown Pill; expanded, docked, tucked and size unchanged in `ui.json`; the backend stays up (hidden) while the dictation helper runs; after Quit it stays away until the next dictation; view titles exactly "Listening", "Writing" and the problem message; text shows the last 230 characters; page text is set with `textContent`; no command in the Windows window log carries text.
- [ ] Fail, implement, pass; screenshots light and dark of listening, writing and problem, in both places; commit.

### Task 7: Talk key setting and the shortcut bug

**Files:** Modify `ptt-listener-windows.ps1` (~480), `patches/ptt_listener_macos.py`, `patches/ptt_listener_linux.py`, `vml_profiles/claude.py`, `ui/pill/model.js:104`; Test the three listener tests and `pill_model.test.mjs`.

**Interfaces — Consumes:** `hotkeys.parse/exact/shown`.

- [ ] Failing tests: Ctrl+Shift+Space and Ctrl+Alt+Space do not trigger Ctrl+Space (Windows replay); `VOICEMODE_PTT_KEY=f9`; invalid → Ctrl+Space plus a reason in the log; `VOICEMODE_PTT_MACOS_MODIFIERS` still works and the new setting wins; the Pill shows the real keys; talk and dictation set to the same keys → dictation reports it and does not start.
- [ ] Fail, implement, pass, commit.

### Task 8: Docs, real check, release gate

**Files:** Create `docs/dictation/README.md`; Modify `CLAUDE.md`, `docs/felix-integration/README.md`.

- [ ] Docs: settings, what is stored (nothing), limits (admin apps, 60 s, WSL not yet).
- [ ] Full suite green; independent review; Defender check in the VM (with Robert's yes); real dictation by Robert with the Pill open, minimized, slid out of view and quit, German and English, in FELIX and one other app.
- [ ] Release only with Robert's go.
