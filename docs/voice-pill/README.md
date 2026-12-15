# Voice pill: Windows window

> **TL;DR:** `pill-windows.ps1` shows `ui/pill` in a small always-on-top window that never
> takes focus, and runs `patches/voice_pill.py` inside WSL over stdin/stdout. Tested on the
> Windows desktop with a fake backend and in real voice turns (2026-11-05: two sessions, then one
> real agent, n=1 each). Off by default: turn it on with `voicemode-switch pill on`.

| Field | Value |
|---|---|
| Status | Released, off by default. WSL backend; a native Windows mode (no WSL) since 2026-11-06, started by the native launcher. Open checks are listed below |
| Last updated | 2026-11-11 (v1.1.1: the voice server starts and stops the window) |
| Measured on | Windows build 26200, PowerShell 5.1, WebView2 Runtime 156, one 1920x1080 monitor at 100% scale |

## Use

```bash
voicemode-switch pill on       # sets the flag and the control channel, opens the window under WSL
voicemode-switch pill off      # clears the flag and signals the window to close, with or without a backend
voicemode-switch pill status
```

Autostart at login, from Windows (writes `voicemode-pill.cmd` to the Startup folder):

```powershell
powershell.exe -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\<you>\git\voicemode-local\pill-windows.ps1 -InstallAutostart
# undo with -RemoveAutostart
```

The window exits at once unless `VOICEMODE_PILL=true`, so the entry is harmless when off.
The entry repeats every argument the install was given, leaving out only the autostart
switches themselves. So it keeps `-Distro`, `-Repo`, `-BackendCommand`, `-BackendExe`,
`-BackendArgs` and `-Force`, and writes `-DataDir` as a full path. It is UTF-8 without a BOM after `chcp 65001`, so non-ASCII paths survive.

The WSL window reads `VOICEMODE_PILL` from the distro's `~/.voicemode/voicemode.env` (or the old
`.voicemode.env`) by the same rules as native mode and `voice_pill_state`: `export `, quotes,
CRLF and a BOM are allowed, and the last assignment wins. An inline comment stays in the value
there, so `VOICEMODE_PILL=true # on` is off. A distro that does not answer within 60 s is
killed and counts as "could not tell", and the window starts anyway.

`pill on` waits up to 15 s and fails with exit 1 if the window exited with an error. It cannot
detect a failure after those 15 s. "Already running" only means a window holds the lock: that
window may have no backend. `pill off` then `pill on` starts clean.

Files are in `%LOCALAPPDATA%\voicemode-local`: `webview2` (two DLLs), `webview2-data`,
`ui` (copied at each start), `pill-position.txt` and `pill-window.log`.

## Who starts and stops the window (v1.1.1)

Decision (Robert, 2026-11-10): the pill opens with the first voice session and closes
with the last. This applies to every host, FELIX or not. If the user closes it with ✕, it
stays closed until voice starts again from scratch. The voice server itself starts the
window. No launcher starts it any more.

- **Start.** `voice_pill_state.enter()` (on each converse turn) calls
  `voice_mode/pill_autostart.ensure()`. It starts the window only if all of these hold:
  - `VOICEMODE_PILL` is true.
  - `VOICEMODE_PILL_AUTOSTART` is not `off`.
  - There is no `<base>/pill/closed`.
  - The pid in `<base>/pill/backend.json` is not alive, or it runs older code and is not in use
    (see "A new pill replaces an unused old one").
  - No start was tried in the last 20 s (`autostart.json`).

  Each attempt is logged in `<base>/pill/autostart.log`. The start command depends on the OS:
  - **Native Windows:** `pill-windows.ps1 -BackendExe <python> -DataDir <VOICEMODE_PILL_DATA_DIR>`.
    It is started with breakaway from the server's Job Object, and without it if the job refuses.
  - **WSL:** `Start-Process powershell.exe … pill-windows.ps1 -BackendCommand …`, so the window
    is not a child of the interop call.
  - **macOS:** `<VOICEMODE_PILL_PYTHON> voice_pill_mac.py --backend …`. It needs the pill venv
    that `voicemode-switch pill on` makes. The `--backend` interpreter is the server's own, not
    the pill venv (see `VOICEMODE_PILL_BACKEND_PYTHON` below).

  `pill-windows.ps1`, `voice_pill_mac.py` and `ui/pill` are copied into the voice_mode
  package by `patches/apply.py`.
- **Sticky close.** Quit (tray menu) and "hide the pill" write `<base>/pill/closed`. No voice turn
  shows the pill again until that marker is gone. "Show the pill" removes it, and so does a
  session's first turn while no other session is live (a fresh start).
  - **"Hide the pill"** hides the window. Its process stays, and "show the pill" brings it back.
  - **Quit** ends the process (2026-12-03). The backend writes the marker first, then exits with
    code 3, which ends the window. If the backend is restarting, the window hides and the page asks
    again until the marker is there. "Show the pill" then starts a new window.
  - With `VOICEMODE_PILL_AUTOSTART=off`, Quit only hides, because "show the pill" could not start
    a new window.
- **Quit.** The backend never quits in its first 30 s. After that, once there has been no
  live session and no push-to-talk for 20 s, it prints `{"quit": true}` and exits with code 3.
  Both windows close on code 3 and do not restart. `voice_stop` removes the session at once,
  and a dead server's session is pruned by pid.
  `voice_stop` is in `voice_barge_tool`, which upstream hides unless a tool list names it:
  `voicemode-mcp` (and the native launcher) set `converse,service,voice_barge_tool` when no
  tool setting exists. FELIX must include `voice_barge_tool` in any list it passes.
- **Settings.**
  - `VOICEMODE_PILL_DATA_DIR`: the Windows folder. Default `<VOICEMODE_NATIVE_ROOT>\pill`,
    else `<base>/pill/window`. WSL passes none and keeps `%LOCALAPPDATA%\voicemode-local`.
  - `VOICEMODE_PILL_PYTHON`: the backend interpreter on Windows and WSL; on macOS the pill
    venv python, which runs the window only.
  - `VOICEMODE_PILL_BACKEND_PYTHON`: the backend interpreter on every platform, when set. On
    macOS without it the backend runs in the server's own interpreter, because it plays the
    voice previews and the pill venv has no numpy or sounddevice. Environment only, like
    `VOICEMODE_PILL_PYTHON` (a voicemode.env value is ignored).
  - `voicemode-switch pill on|off` and `voicemode_native.py pill on|off` still open or close
    the window at once.

### A new pill replaces an unused old one (2026-12-03)

Only one pill window runs: per Windows sign-in for WSL installs, per folder for native Windows,
per home folder on a Mac. Before, a hidden old window kept the lock and a newer install's pill
never opened, with no reason given.

- **In use** means: a voice turn of that pill is on (one of its chats holds the floor, its voice
  server is speaking or listening, or it holds Pause), or the
  user has not hidden it and such a turn happened in the last 10 minutes. Idle chats do not count.
- **Who may replace.** Only a start from a voice turn or "show the pill" (`-Takeover` /
  `--takeover`). A login start or `pill on` never does. The 20 s launch spacing is unchanged. A
  pill that was just started counts as used for 10 minutes, so two installs cannot close each
  other's pills in a loop.
- **How.** The new window waits 3 s for the lock, then runs its own backend as
  `voice_pill.py --may-replace`. That finds the running backend in the window log, checks it is
  alive and is the one its own `backend.json` names, and judges it. Unused: the window sets the
  old one's stop event (Mac: SIGTERM to the window) and waits up to 10 s for the lock. The question to the
  backend has 20 s in all; then it is ended and the old pill stays. A new backend on the same base
  waits up to 10 s for the old one to be gone.
- **Not known** covers every doubt: a state file that cannot be read, or a control socket that is
  there but does not answer. On macOS a crashed voice server can leave such a socket behind; then
  the old pill stays until that file is gone or its window is ended. On Linux and WSL a refused
  connection proves that nobody listens, so it does not keep the pill. A last use recorded more
  than 5 s in the future is not known either; a running pill puts its own record right.
- **In use, or not known:** the old pill stays, and the reason goes to `<base>/pill/blocked.json`.
  `voice_pill status` and `show` say it. `show` waits up to 15 s for that answer.
  A start records "gave no answer" before it launches the window, so a question that times out or
  fails still leaves a reason. For 60 s `show` and `status` say "still opening" instead.
- **Same base, older pill kept:** `show` says that it runs an older version and why it was kept.
- **Quit, then show:** Quit ends the 20 s launch spacing, so "show the pill" starts at once
  (not if a newer start was claimed meanwhile: then wait 20 s). For
  the second it takes the old pill to end, `show` may still say it is showing: ask again.
- **Quit when the pill's backend cannot start again** (it crashed, and the restart refuses): the
  window ends, but the close is not saved, so the next voice turn opens a pill again.
- **Autostart off only in the voice server's environment (WSL):** the pill's backend reads
  `voicemode.env`, not that environment, so there Quit ends the process and "show the pill" cannot
  start it. Write `VOICEMODE_PILL_AUTOSTART=off` into `voicemode.env` instead.
- **Same base, updated files.** `backend.json` now holds `code` (a fingerprint of the pill's
  files), `code_at` (their newest change) and `turn_at` (the last turn, written every 10 s). A
  voice turn replaces the pill if its code differs, ours was installed later, and it is unused. The
  server's approval lasts 60 s and never excuses a turn going on when the window asks.
- **Older versions (before this) record no turn times.** One hidden with Quit and with no turn on
  is replaced. One that still shows cannot be judged, so it stays: hide it there, then show the
  pill here. v1.0.0 (no log line) and v1.1.0 (no `backend.json`) are always left.
- **Not tested.** The Mac part has only been tested with fakes, never on a Mac. The WSL window's
  fixed lock names were not used in a test, because a live pill holds them; the same code was
  tested in native mode with its own names, and with no window on screen.

Validated live on WSL (2026-11-11, n=1 each step, real converse turns after `/mcp` reconnect):
- The turn started the window: launch 11:35:21, backend up 11:35:28.
- ✕ wrote the marker, and the next turn did not reopen the window. That turn came from the
  same session; a second session's turn is covered by unit tests only.
- `voice_stop` at about 11:37:48, then the backend exited with code 3 at 11:38:07 and the window
  stopped with code 0. The marker and `backend.json` were removed.
- A fresh start reopened the window: launch 11:38:49, backend up 11:38:56, about 7 s.

Validated natively on Windows (2026-11-11, n=1 each). Setup: the native runtime's Python,
running a patched copy of its `voice_mode` from `C:\Temp\vml-autostart`, with private base and
data folders. `ensure()` was called directly, not through a converse turn.
- **Plain start.** The starting process exited at once, and the window kept running. The
  backend was up after 3.5 s. With no session, it exited with code 3 at about 30 s (the start
  grace), the window stopped with code 0, and `backend.json` was removed.
- **Inside a Job Object with `BREAKAWAY_OK` and `KILL_ON_JOB_CLOSE`.** Breakaway worked: the
  backend was still alive 3 s after the job closed, and it later quit with code 3.
- **Inside a strict job (`KILL_ON_JOB_CLOSE`, no breakaway).** `autostart.log` shows `breakaway
  refused ([WinError 5] Access is denied); starting inside the job`. The window started, and
  then died with the job, as designed. It is started again on the next turn of a server
  outside that job.

Whether the Copilot app or FELIX hosts use such a job is FELIX-voice's measurement. Not yet
run: a native converse turn through Claude Code, and macOS.

## How it works

- **WebView2 without the WPF control.** The page is hosted through `CoreWebView2Controller`
  on a WPF window's HWND. That allows loading it before the window is first shown. Corners
  come from a window region, because WebView2 does not render in a layered window.
- **C# through `Add-Type`.** Backend output arrives on a background thread, where a
  PowerShell delegate has no runspace. An idle wrapper runs no timers.
- **Package pin.** Microsoft.Web.WebView2 1.0.4314.35 from nuget.org, SHA-256
  `90778deb...44edc4`. nuget.org's catalog SHA-512 for it matched the downloaded bytes.
- **Dragging** polls the cursor while the left button is down, instead of the system move
  loop, because the mouse capture belongs to another process.
- **Restarts** back off 1, 2, 4, 8, 16, then 30 s, resetting after a 30 s run.
- **Exit code 1 with no output means no restart.** That is what a second instance does, and
  what `wsl.exe` returns for a missing venv. If no backend has ever produced output, the
  window exits and logs why. If one has, it stays up and the page shows Disconnected. Exit 1
  after output is treated as a crash and restarted, on the expectation that `wsl --terminate`
  may look like that (not measured).
- **A command with no backend to take it is not kept.** While the backend restarts, or after
  its pipe broke, the window logs it and posts `{"window":{"dropped":"<cmd>"}}` to the page,
  so the page can show Disconnected at once. It is never replayed: a late Stop could land on
  a turn it was not meant for.
- **A Stop with no turn running ends only the next turn, and only soon** (v1.2.26, FELIX
  #2094). With no conch holder (between turns, or the turn ended as you clicked), Stop
  cannot cut anything, so it leaves `stop/<pid>` for the last session; its next `converse`
  returns "Voice was stopped from the pill ... call converse again, which resumes voice."
  The file now holds the time it was pressed, and that turn honours it only if it begins
  within `VOICEMODE_PILL_STOP_WINDOW_S` seconds (default 30, Robert 2026-11-27; 0 = only a
  Stop during the turn). 30 s covers a Stop pressed while the assistant writes its next
  reply (3-20 s); before, the file never expired and cancelled a turn asked for minutes
  later (field report: 122 ms "stopped" about 2 min after the last turn). An empty file from
  an older version is aged by its mtime. Behaviour change; old (no expiry) has no setting.
- **Still listening** (FELIX #2107, 2026-11-28): after `VOICEMODE_PILL_STILL_LISTENING_S`
  seconds of listening (default 30; 0 = off) the status line says "Still listening. Press ↵
  Done when you have finished". It is text only: a sound would be recorded and could keep the
  turn open. The snapshot field is `still_listening`. See `docs/turn-stats/README.md`, which also
  covers the per-turn numbers on `RECORDING_END`.
- **Push-to-talk** (2026-11-07): while the key is down the pill shows **Holding…** (phase
  `holding`, from the `holding` field patch_ptt_instant adds to the server's status reply,
  above Speaking and Listening, green like Listening). The keys hint reads `tap: stop, hold:
  talk` on every platform: key down cuts the reply and opens the mic, a release within 0.8 s
  stops (back to text), a later one sends what you said.
- **The button layout since v1.2.26** (Robert 2026-11-27, FELIX #2094, adversarial UX
  review). Two spots in a fixed place. The left one changes with the phase; the right one is
  always **Voice off** (■, sends `stop`), so it never jumps under a pointer aimed at Pause as a
  reply ends. A click on a button whose meaning changed in the last 500 ms is ignored.

  | Phase | Left (primary) | Right |
  |---|---|---|
  | speaking, holding | ⏸ Pause | ■ Voice off |
  | listening | **↵ Done**: sends `done` = "send what you said now" | ■ Voice off |
  | paused | ⏯ Resume | ■ Voice off |
  | between turns, someone to wake | Wake (sunrise) | – |
  | between turns, nobody to wake | – | ■ Voice off |
  | stopped (voice off) | Resume voice (sunrise) if the session can be woken, else nothing; the status line says "Voice off: continuing in text. Ask for voice to resume" | – |
  | not responding | – (status line: "Voice server not responding: it will stop itself. Then restart the chat") | – |

  Done: the backend forwards `done` as `skip_forward` (which ends the recording and
  transcribes it, upstream VM-1754) only while the server's status says listening and not
  speaking; skip_forward is sticky, so a late Done must not skip the next reply. The server
  decides that in one exchange (`vml_done`, `patches/patch_pill_done.py`, under the control
  state's lock; Talos on FELIX #2104); a voice server without it gets the old status-then-send
  check, which has a short window. Done also ends the fixed-length fallback recording
  (`docs/audio-recover/README.md`). Stefan's case:
  his recording never ended in a noisy room, he reached for the only button (Stop = voice off).
  The compact pill shows the two as 32 px icons; expanded or docked, only the labelled buttons
  show (no second set of icons). **Hover hints** go to the status line, because a Mac panel
  that never takes focus shows no native tooltip and a tooltip would be cut off by the small
  window: the Mac wrapper reports the pointer (`pillHover`), elsewhere `mouseover` does; the
  `title` stays for Windows and Linux. The push-to-talk hint reads "tap: voice off, hold: talk".
  **Mute mic** / **Unmute mic**: the expanded panel has a third button between the left one
  and Voice off (compact stays at two), the Orb's Mute under the same words and command
  (`set_mic_muted`): it keeps the microphone closed, discards what it caught, and replies still
  play (a phone call, someone walking in). **Behaviour change (2026-11-29, Robert's review:
  "keep Pause and one clearly named Mute"):** this button was **Pause mic**, shown only while
  listening, which sent `pause` for that turn; it is now the persistent Mute, shown in every
  connected state. Pause itself is unchanged. There is no setting for the old button.
  **Minimize only, Quit is in the menu** (Robert 2026-11-27, Stefan's "discoverable resume
  path"): the pill has one window button, `_`, which minimizes to the tray (Windows) or menu
  bar (Mac). The ✕ is gone: it had come to do the same as `_` (Robert: "remove the X and keep
  minimize"). The icon's menu has "Show pill" (`{"cmd":"restore"}`) and "Quit pill (say 'show the pill' to get it back)" (`{"cmd":"quit"}`, which the page turns into `dismiss` +
  hidden; since 2026-12-03 the backend then ends the pill); the icon's hover says where it is. Windows: right-click the tray icon (a
  `ContextMenuStrip` on the `NotifyIcon`; a left click restores). Opened by Robert on
  WSL/Windows 2026-11-27 (n=1: "Show pill" and "Quit pill" shown). Mac: **any click** on the
  menu-bar dot opens the menu (`statusItem.setMenu_`, the Mac convention, AppKit does the
  clicking). The first build restored on a click and opened the menu on right-click or
  Control-click via `sendActionOn_`; on Robert's Mac the right-click gave no menu, so Quit
  could not be reached. Retested by FELIX-MAC 2026-11-27 on macOS 26.7.1 (n=1): click opens the menu, Show and Quit work.
  Quit keeps the pill away until voice restarts from scratch or someone says "show the pill"; the first
  label, "until the next voice session", was wrong while other sessions run (FELIX-MAC).
  **Minimized does not outlive the window** (FELIX #2177, 2026-12-15): a pill window that
  starts is shown, even if the last one was minimized when it closed (the backend clears
  `minimized` in `ui.json` at start; before, the next voice start came up as the menu-bar dot or
  tray icon only). "Show the pill" with a pill running writes `<base>/pill/show_request`; the
  snapshot carries it as `show_at`, and the page restores a minimized pill on a new value (not
  on the first one it sees). Tested in unit tests only; not yet seen on a real Mac or Windows.

- **Wake and the button layout, before v1.2.26** (2026-11-07, Robert's decision: a play and a
  stop button together make no sense, and Skip is dropped). The pill has one main button in
  the leftmost spot that switches state, and Pause beside it:

  | State | Main button (spot 1) | Spot 2 |
  |---|---|---|
  | between turns (idle, between turns, stopped), a last voice session exists, wake enabled | **Wake**: a line-art sunrise (half sun on a horizon with short rays, inline SVG), title `Wake <label>` | hidden |
  | a voice turn is running | **Stop** (square) | Pause (pause icon) |
  | paused | Stop | Resume, shown as the play/pause icon (not a plain play) |

  With no session to wake the main button stays Stop (disabled without a floor). There is no
  Skip button; the backend `interrupt` command still works for other callers (push-to-talk).
  Wake sends `{"cmd":"wake"}` (the old `{"cmd":"play"}` still works); the backend calls
  `session_wake.wake(<claude pid>, "wake")`, which asks that Claude Code session, through its
  own session socket, to call converse with `message="Listening."` and
  `wait_for_response=true`. The woken session therefore SPEAKS "Listening." and then
  listens (a silent wake was measured on the Mac 2026-11-07, n=1, beeps on). While the wake is
  pending the state text shows `Waking <label>... listen for "Listening."` (until the
  session's registry status turns `busy` or 5 s pass), then `Woke <label>`, or
  `Can't wake <label>: <why>` (busy, waiting for a permission answer, rate limited, ...). If
  the status has not turned `busy` within 5 s it shows `No answer from <label>`. Like an
  idle push-to-talk hold, Wake only wakes: talk after you hear "Listening.", which took 6 s
  and 11 s to arrive when measured live 2026-11-07 (n=2). (The pill shows its own Wake
  wakes only; a push-to-talk wake is not shown.) The last voice session is
  the newest live conch holder in voice-mode's events log, then the pill's own session
  records; its voice-server pid is mapped up its parents to the claude pid. Hidden when
  `VOICEMODE_SESSION_WAKE=off`. Same rules and caveats as the push-to-talk wake
  (docs/windows-push-to-talk): undocumented protocol, idle sessions only, one per 5 s,
  logged to `~/.voicemode/logs/session-wake.log`, Windows named pipe UNVERIFIED.
- **Stopping** needs no backend: the window waits on a `Local\VoiceModePillStop` event, which
  `pill off` sets through `powershell.exe`. The flag is also read when a backend exits and
  before each retry.

## Windows native (no WSL)

The voice server (since v1.1.1; before that the native launcher,
`scripts/windows/voicemode_native.py`, see `docs/windows-native/README.md`) starts the same
window in native mode when `VOICEMODE_PILL=true`:

```
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File pill-windows.ps1 ^
  -BackendExe <runtime>\.venv\Scripts\python.exe -BackendArgs "-m voice_mode.voice_pill --stdio" ^
  -DataDir <native root>\pill
```

- **When.** Native mode is chosen when `-BackendExe` is given, or when there is no `-Distro`
  and the script is not on a `\\wsl` path. Every WSL start today passes neither, so it stays
  WSL. Passing both `-Distro` and `-BackendExe` is refused.
- **Backend.** Started directly: `-BackendExe` with `-BackendArgs`, one Windows command line.
  No `wsl.exe`, no `python3` lookup. Its working folder is `-DataDir`, so no project
  `.voicemode.env` near the caller is read. Same JSON lines on stdin and stdout, same EOF
  shutdown, same restart rules as WSL.
- **On or off.** `VOICEMODE_PILL` from the window's environment first, then
  `%USERPROFILE%\.voicemode\voicemode.env`, read in the window's own process as UTF-8 (BOM and
  CRLF fine; the last line wins). That is the order and file of `voice_pill_state.setting`,
  which the launcher uses too. `VOICEMODE_BASE_DIR` does not move that file, as on WSL.
- **One pill per install.** Its files (log, position, page copy, WebView2 DLLs,
  `webview2-data`) go to `-DataDir`, required natively. Its mutex and stop event are
  `Local\VoiceModePillWindow-<12 hex>` and `Local\VoiceModePillStop-<12 hex>`, from SHA-256 of
  the folder's full long path (`GetFullPath`, 8.3 names expanded, trailing slashes dropped,
  lowercased, UTF-8), so any spelling of the folder gives the same names. `pill_stop_event(root)` in
  the launcher gives the same stop name; set that event to close the window.
  `pill-windows.ps1 -DataDir <dir> -BackendExe x -PrintNames` prints both names.
- **WSL unchanged.** WSL mode keeps `%LOCALAPPDATA%\voicemode-local` and the two fixed names,
  which `voicemode-switch pill off` relies on.
- **Hidden start.** The launcher starts the window with `CREATE_NO_WINDOW`. It still shows,
  and it does not take focus (measured, below).

## What was checked

Done 2026-11-05 by hand, n=1 unless stated. FB = fake backend (`tests/pill_fake_backend.py`);
RB = real `voice_pill.py` under a fake HOME with a registered dummy session.

| Check | Result |
|---|---|
| WebView2 from PowerShell 5.1 (go/no-go) | Works, including first-run download |
| Wrong checksum | Exit 1, package deleted, no DLL unpacked |
| Foreground unchanged on show, hide, click, drag, dropdown | Same terminal window throughout, read before and after (FB) |
| Not activating, not in taskbar or Alt-Tab | Style bits `0x08000088` (NOACTIVATE, TOOLWINDOW, TOPMOST) read back. Alt-Tab list not looked at |
| Always on top | Another window placed over it: `WindowFromPoint` still returned the pill |
| Drag | Moves during the drag, position saved (FB) |
| Position restored after restart | Same rectangle (n=3 restarts, FB and RB) |
| Hide and show on `visible` | Correct both ways (FB, RB) |
| Dismiss | Stays hidden while `visible` stays true; returns on false then true (FB) |
| Disconnected when the backend dies | Shown; returns on restart (FB) |
| Backoff | 1, 2, 4, 8, 16, 30, 30 s from the log, then recovery (FB) |
| Exit 1 before any output ever (missing venv) | Window exits with code 1, `pill on` reports it with exit 1 (n=2) |
| Exit 1 before output, after earlier output | Stays up, no restart in 30 s, page text read as "Disconnected" through UI Automation (FB) |
| Exit 1 after output | Restarted (FB) |
| Second window | Exits at once |
| Pause released on window close, and on hard kill | `paused.json` gone in both (RB, n=1 each) |
| Backend and WebView2 gone after close and hard kill | No processes left (n=7 closes, n=2 hard kills; a third hard kill checked the backend only) |
| `pill off` closes the window | With a backend (n=1), with a refused backend (n=1), during a backoff wait (n=1), all through the event, fake HOME |
| Flag cleared during a backoff wait, no event | Window exits at the retry, no new backend (FB) |
| `pill on` with a healthy window, and with one already up | "Voice pill on", and "already running" (n=1 each, fake HOME) |

CPU, all window processes together over 20 s on 20 logical CPUs (FB, n=1 unless stated):

| State | % of machine | % of one core |
|---|---|---|
| Visible, idle | 0.10, 0.12 (n=2) | 2.0, 2.3 |
| Hidden | 0.12 | 2.4 |
| Listening | 0.09 | 1.7 |
| Speaking | 0.11 | 2.2 |

The orb first had a pulse animation, removed on 2026-11-05 because audio runs during those
states: listening cost 10.4 and 17.1% of one core with it (n=2), and speaking 14.8% (n=1). State
now shows by colour only. Whether the old or new cost affects stutter was not measured.

## Open: needs Robert's voice

- [ ] Pill appears on a real `converse`
- [ ] States change correctly in a real turn
- [ ] Pause, Resume and Stop work in a real turn; Wake shows the sunrise between turns and the woken session says "Listening."
- [ ] Closing the window while paused releases Pause in a real turn
- [ ] No new stutter under a voice turn (`voicemode-perf`)

## Known issues

- After Stop (or the old Interrupt), the player's stop call was seen blocking for about 6 s and once 36 s, under load 12 to 20 (2026-11-05, n=2). A silent test of the same call returned in about 0.1 s, n=3. Cause unknown; whether sound continued is not recorded.
- No Windows push-to-talk wake test on a real Windows Claude Code yet. A stopped session gets going again when you ask it in its terminal. An agent stayed quiet after Stop, n=1, headless.
- The Interrupt by voice toggle fix has not been retested with a real click.
- The pill's patches install even with the pill off. A turn then does a few extra file operations and leaves one small file per voice session in `~/.voicemode/pill/sessions/`, which nothing removes while the pill is off (final review, read in the code).
- `pill off` leaves `~/.voicemode/pill/beeps.json` in place, and it still decides beeps: delete it to go back to `VOICEMODE_AUDIO_FEEDBACK`. It also leaves `VOICEMODE_CONTROL_CHANNEL_ENABLED=true`, which push-to-talk uses too.
- If every voice turn hangs while Paused and no window is visible, run `voicemode-switch pill off`: it ends the backend, which releases the Pause.
- To pick up a later pill build, rebuild the venv from pristine voice-mode: the patch skips files it has already marked.

## Checked natively (2026-11-06)

`tests/test_pill_windows_native_windows.py`, run by `tests/run_windows_transport_tests.sh`,
on this laptop: 9 tests, all passed in each of 3 runs. Each start uses the launcher's own
command and a process with no window.

- The window shows in 2.6 to 3.9 s (n=6 timed starts). The pill never became the foreground
  window. In one run (n=3) the foreground was a real window, the same before and after; in
  another (n=3) Windows reported no foreground window before or after, so that run only shows
  the pill did not take it.
- Its files land in `-DataDir`; nothing new appears in `%LOCALAPPDATA%\voicemode-local`.
- A second start on the same folder exits 0. A start on another folder runs alongside, and
  each stops only by its own stop event.
- The stop event closes it with exit 0, and the backend sees stdin EOF.
- A backend that exits 3 after output was restarted. Since v1.1.1, code 3 means "no voice
  session left" and closes the window instead; another non-zero code after output still
  restarts. One that exits 1 before any output ends the window with exit 1.
- `VOICEMODE_PILL`: false in the file exits; true in a CRLF file with a BOM runs; false in
  the environment beats true in the file.
- The real backend (`voice_mode.voice_pill --stdio` in the native runtime) starts, takes its
  lock in a private base dir and is ended by EOF, without a restart.

Fix round 1 (2026-11-06) made the focus test count only starts with a real foreground
window (at least 3), and added name checks for relative and 8.3 paths.

Not checked natively: a real voice session shown in the native pill, an elevated voice
server, more than one monitor, and the native switch (task 8).

## Not tested

- `wsl --terminate` and recovery: it would have ended every WSL session on this machine.
- A real login through the Startup folder. The generated `.cmd` was run from a temp folder.
- More than one monitor, a monitor being unplugged, and scales other than 100%.
- Fullscreen apps: the pill stays on top of them, and nothing handles that yet.

## Known limits

- An unhandled Python exception before the first snapshot also exits 1, so it is not retried.
  It appears in `pill-window.log`. Run `pill off`, then `pill on`, to restart.
- Native Windows (not WSL): run voice-mode and the pill at the same level. If the voice
  server runs elevated (as administrator) and the pill does not, the pill refuses its control
  pipe, because it cannot inspect the elevated server's process. The pill then shows no
  speaking or listening state and its Pause and Stop do not reach the turn. The
  backend logs the reason once, as `voice control channel refused: ... most likely the voice
  server runs elevated`. Inferred from Windows' token rules and covered by a unit test; not
  yet run with a real elevated server.
- Paths: the pill's own files (the `pill` folder, barge pre-roll, interruptions, the Mac
  window position) follow `VOICEMODE_BASE_DIR`, taken from the environment, else from
  `~/.voicemode/voicemode.env`, else `~/.voicemode`. Project `.voicemode.env` files, which
  upstream finds by walking up from its working folder, are not followed: the backend has
  no session working folder. The conch, its queue and `voicemode.env` are
  read from the home folder's `.voicemode`, where upstream keeps them whatever the base dir
  (`conch.py:133`, `config.py:33`). The control socket follows upstream's `config.py:697`.
- Settings: `VOICEMODE_PILL` and `VOICEMODE_AUDIO_FEEDBACK` come from the environment first,
  then `voicemode.env`. `VOICEMODE_VOICE_BARGE` is the other way round, because the pill's
  own toggle writes it to `voicemode.env`: the file wins when it has the key, and the
  environment is only the default.
- The barge toggle runs `VOICEMODE_BARGE_CONTROL_COMMAND` with `on` or `off` appended, when
  set: a JSON list of strings or one executable path. Otherwise it runs
  `voicemode-switch barge`. That setting is read from the process environment only, never
  from `voicemode.env`, because upstream's `update_config` tool lets a model write that file.
  The voice server copies `voicemode.env` into its own environment on start and on
  `config_reload`, so the command is also refused, with one warning, whenever any env file
  upstream loads (global or project) holds the key.
- For FELIX: there the toggle changes a FELIX preference, not `voicemode.env`, so the pill
  cannot read the new state from the file. FELIX's barge control command will also need a
  `status` mode that the pill can ask.
- A restart attempt boots WSL. After `wsl --shutdown`, a running window starts it again within
  30 s. Use `voicemode-switch pill off` first.

# Voice pill: Mac window

> **TL;DR:** `patches/voice_pill_mac.py` shows the same `ui/pill` page in a frameless,
> always-on-top pywebview window, with the same backend (`voice_pill.py`) and the same
> message protocol as Windows. Tested by Robert with a real mouse through `FELIX-MAC` on the fake backend (2026-11-05,
> n=1 session per build). Real voice turns and an installed launch are untested on the Mac.

| Field | Value |
|---|---|
| Status | Released, off by default. No Mac installer yet: see the README's macOS steps |
| Measured on | Only the pure logic (`tests/test_voice_pill_mac.py`, on Linux). `FELIX-MAC` confirmed on 2026-11-04 (n=1, macOS 26.7.1, Apple silicon) that pywebview 6.2.1 with pyobjc 13.0 opens a frameless on-top window |

## Use (macOS)

```bash
voicemode-switch pill on       # makes ~/.voicemode/pill-venv (pinned; needs Python 3.10+, picks the newest found), sets the flag, opens the window
voicemode-switch pill off      # clears the flag, stops the window and backend
voicemode-switch pill status
```

Since v1.1.1 the voice server starts the window on a voice turn when `VOICEMODE_PILL=true`
and the venv exists. `voicemode-mcp` no longer does. See "Who starts and stops the window"
above. Log: `~/.voicemode/logs/pill-window.log`.
Position: `~/.voicemode/pill/window-position.txt`.

The pill venv holds pywebview 6.2.1 and the six pyobjc packages it needs, pinned to 13.0
(`PILL_MAC_PINS` in `voicemode-switch`; bottle, proxy_tools and typing_extensions come unpinned
as pywebview's own dependencies). The main venv gains nothing. The backend is stdlib only and runs under the same interpreter.

## Differences from Windows

- **Minimized goes to the tray on Windows and the menu bar on Mac.** The icon follows the
  phase, and a click restores the pill. It is not a taskbar button, because a taskbar window has
  to take focus to come back, and push-to-talk only fires while a terminal has focus. Windows 11
  may put a new tray icon in the overflow `^` until it is pinned.
- **Docked floats, on both platforms.** It sits on the screen edge at its own height, always on
  top, and takes no screen space. It starts as a slim rail (76 px: status, Stop or Wake, Pause);
  `‹` opens the full panel, and `›` there goes back to the rail. Dragging moves it up and down the edge only. `›` slides it off
  the edge, leaving a small `‹` tab at the same height; the tab cannot be dragged. Width comes
  from dragging the side edges (320 to 640, default 350), which is not available while docked. Position,
  width and dock height share one file: `x y width dock_y`, with `-` for not set.
- **Focus and Dock.** Windows blocks activation with a style bit. pywebview 6.2.1 asks for the
  Regular policy when its Cocoa module loads and activates itself when its loop starts, and with
  an Accessory switch afterwards Robert still saw a Python icon in the Dock and clicks still took
  focus (2026-11-05, n=1 session, `69303d6`). So `quiet_app()` sets `LSUIElement` in the bundle info and installs an
  `NSApplication` subclass that forces Accessory and ignores activation, before pywebview loads.
  `FELIX-MAC` measured `LSUIElement` on its own at `69303d6`: no Dock icon in 4 of 4 launches (one
  control run without it showed the icon), a small fading tile at 0.4 s in 3 of 3, and the 5 px hop gone in 3 of 3.
  `use_panel()` gives pywebview a non-activating `NSPanel` that never becomes key, and the web view
  accepts first clicks. It is shown with `orderFrontRegardless`, never pywebview's `show()`.
- **Width limits.** The window is not resizable as far as AppKit knows: its own edge resize
  once took the frame to 885x100, past the limit (FELIX-MAC, n=1). Only our edges change the width.
- **Back from the tab.** The window is sized and shown off screen in one main-thread step, then
  slides in. It used to sit at its final position for about 30 ms first, which Robert saw as a flash.
- **Hover.** With the panel never key, Robert saw no hover and no resize cursor at `909a3dc` (n=1
  session). A tracking area that works while the app is inactive reports the pointer to the page's
  `pillHover`, which sets a `.hover` class, and the wrapper sets the resize cursor at the edges.
  The edge shows a small grip on hover, on both platforms, in case the cursor is not honoured.
- **Menu bar icon.** A ball in the Windows tray's colours, with a white outline. Robert prefers
  the ball to a white symbol; the outline answers the pale teal he could not find on his blue bar.
- **Full-screen apps.** The Mac pill joins all Spaces. As a panel it also shows over full-screen
  apps (Robert, n=1), which he says does no harm.
- **Page and bridge (found by the first Mac run, 2026-11-05).** The page's CSP stays strict, so
  nothing may use `eval`. pywebview's `evaluate_js` wraps every call in `eval()` and builds its
  `js_api` functions with `new Function`, so neither works. Instead: page to Python goes through
  our own `WKScriptMessageHandler` named `pill` (`window.webkit.messageHandlers.pill.postMessage`),
  and Python to page through `WKWebView.evaluateJavaScript` called directly, on the main thread,
  with the line JSON-encoded as a string literal. The bridge script is a `WKUserScript`, which
  WebKit exempts from the page CSP. The window is created without a URL; once pywebview's blank
  page has loaded, the wrapper installs the handler and script and loads the page itself.
- **Loaded from a file, not over HTTP.** At pywebview 6.2.1 a plain path (even with
  `http_server=False`) makes `start()` open an HTTP server on `127.0.0.1:<random port>`
  (`is_local_url` in `webview/util.py`; checked in the source), which breaks "no network
  listener". Only a `file://` URL avoids it, so the wrapper passes `Path.as_uri()` and loads it
  with `loadFileURL:allowingReadAccessToURL:` (relative CSS and JS then resolve from the folder).
  Covered by a pure test; the Mac run confirms there is no listener (`lsof -i -P | grep python`).
- **Main thread only.** AppKit aborts (SIGTRAP, exit 133) on any call off the main thread. pywebview
  fires `shown` and `loaded` on worker threads, so their bodies run through `AppHelper.callAfter`,
  and reads from other threads (screen, window frame) go through `run_on_main`.
- **Files outside the repo.** WebKit caches and crash reports land under the real home directory
  whatever `HOME` is set to, so a test run with a fake `HOME` still writes there.
- **Dragging** polls `NSEvent.mouseLocation` while the left button is down, as on Windows.
- **Corners** come from the page: the window is transparent.
- **Primary screen only.** Placement and clamping use the main display. Display changes are not watched.
- **Beeps switch, both platforms:** on or off for the whole machine, next turn onward with no restart. Stored in `~/.voicemode/pill/beeps.json`; until first used it shows `VOICEMODE_AUDIO_FEEDBACK`. Off wins over an agent's `chime_enabled=true`; On does not override a caller's explicit false.
- **Barge-in stays hidden:** the backend reports `available: false` without `parec`, which macOS lacks, so the page hides it. Nothing is Mac-specific. (If someone installs PulseAudio's `parec`, it will appear; untested.)
- **Stop:** `pill off` kills the window, whose death closes the backend's stdin and ends it. A plain `kill` of the window is the same.
- **Key press:** `ptt_listener_macos.py` calls `touch_ptt()` on every hotkey press (best effort), so the two-minute rule applies here too.

## Checklist for FELIX-MAC

Setup: `git pull` on `feature/voice-pill`, run `patches/apply.sh`, `voicemode-switch pill on`.
Do not touch the local changes to `piper-proxy.py` and `voices/piper-voices.json`.
Screenshots stay on the Mac, cropped to the pill. Robert does what needs ears or macOS permissions.

Without voice, use the fake backend (`tests/pill_fake_backend.py <dir>`); run the window by hand in a terminal:
`~/.voicemode/pill-venv/bin/python patches/voice_pill_mac.py --force --backend "python3 $PWD/tests/pill_fake_backend.py /tmp/pillfb"`.
Edit `/tmp/pillfb/state.json` to change what the pill shows (for example `{"phase":"speaking"}`; also `"platform": "macos"`).
`--force` skips the VOICEMODE_PILL flag. Stop it with Ctrl-C.

Window and focus (fake backend):
- [ ] Opening the pill does not take focus from the frontmost app (read the frontmost app before and after, for example with `osascript -e 'tell application "System Events" to name of first process whose frontmost is true'`). A flicker is acceptable if it ends back on the same app; say so if you saw one
- [ ] No Dock icon, and no "python" in the menu bar
- [ ] A real click on the pill from another app: the other app stays frontmost and keeps the keyboard (type into it straight after), and the click still acts on the first press
- [ ] Voice picker: a real click opens it and a choice lands, with the pill never key. Hover colours still show
- [ ] Menu bar ball: easy to find on the bar, changes colour with the phase
- [ ] Width: the grip shows at each edge, dragging changes the width, `pill-window.log` has a `resize` line
- [ ] Clicking Pause, Stop or Wake, the dropdown and the expand button: the frontmost app does not change. **Expected to be the weak spot**: a click on any window can activate its app. If it changes, report it; the fallback is a small Swift `NSPanel` (non-activating)
- [ ] Always on top: another window dragged over it
- [ ] Above a full-screen app, and visible on a second Space (untested so far). If the window never gets that behaviour, check whether pywebview fires `shown` for a `hidden=True` window (the collection behaviour is set in that handler; look for "window behaviour not set" or its absence in `pill-window.log`)
- [ ] The page renders from `file://` (the page's CSP says `'self'`): text and buttons present, no blank window; no listening socket (`lsof -nP -iTCP -sTCP:LISTEN | grep -i python` shows nothing from the pill)
- [ ] Buttons reach the backend (Pause creates `~/.voicemode/pill/paused.json`), and snapshots reach the page (label changes with `state.json`) with the strict CSP
- [ ] Docked: floats on the edge at its own height, moves only up and down; `›` slides away to the tab, and the tab brings it back
- [ ] Side edges resize the width and it is remembered
- [ ] Transparent window with rounded corners, no square white edge; dark and light appearance
- [ ] Hide and show: snapshot `visible` false then true (`state.json`)
- [ ] Dismiss stays hidden while `visible` stays true; returns on false then true
- [ ] Modes: pill, expanded (window grows to the card height), minimized (tray on Windows, menu bar on Mac; a click brings it back), docked, tab
- [ ] Drag moves it, position survives a restart, and a position off screen is pulled back
- [ ] Disconnected when the backend dies (`echo 2 > /tmp/pillfb/exit_now`); backoff 1, 2, 4, 8, 16, 30 s in `pill-window.log`
- [ ] Exit 1 before any output (`echo 1 > /tmp/pillfb/startup_exit`): the window exits with code 1
- [ ] A second `pill on`: "already running", one window
- [ ] `pill off` closes the window and the backend, no python process left (`pgrep -fl voice_pill`)
- [ ] Closing while paused (real backend): `~/.voicemode/pill/paused.json` is gone

Backend on macOS (real `voice_pill.py`):
- [ ] A live voice session stays registered: `ps -o lstart= -p <pid>` works in `voice_pill_state.py` (check the session shows in the pill's queue after a minute, not pruned)
- [ ] A dead session is pruned (kill a session, it leaves the queue within a few seconds)
- [ ] CPU of the window processes while idle, speaking and hidden (Activity Monitor or `top`), as in the Windows table

Needs Robert (voice, ears, permissions):
- [ ] Pill appears on a real `converse`; states follow the turn
- [ ] Kokoro through `streaming.py` shows Speaking (Task 2)
- [ ] Pause, Resume and Stop work in a real turn; Wake shows the sunrise between turns and the woken session says "Listening."
- [ ] The hotkey press makes the pill appear (two-minute rule); Input Monitoring permission as for PTT
- [ ] No new stutter (`voicemode-perf`)
- [ ] Autostart at login: not provided on macOS; `voicemode-mcp` starts the window with the first session. (A LaunchAgent is not written.)

## Not tested / known limits

- Everything above, until `FELIX-MAC` runs it.
- Snapshots are sent with `evaluateJavaScript` to a window that may be ordered out; WebKit may throttle it. If the page is stale after being hidden, that is why.
- Display changes and more than one monitor.


## What the pill offers (v1.1.3)

- **German** is listed only where a German voice can speak. In order:
  1. `VOICEMODE_PILL_LANGUAGES` decides when set (e.g. `English` or `English,German`).
  2. Otherwise a German voice in `VOICEMODE_VOICES` / `VOICEMODE_TTS_VOICE`, or Piper (`:8881`)
     in `VOICEMODE_TTS_BASE_URLS`.
  3. Otherwise the German Kokoro model (`models/kokoro-de-martin/`) next to the install.
  4. If only the English model is found, German is hidden. If nothing is found, it stays.
  A session that is already in German keeps German listed, so the menu shows its real value.
- **`VOICEMODE_PILL_LANGUAGES`** also limits the language menu and its voices to the languages it
  lists, not only German. The value is a comma-separated list of language names as the pill
  shows them, compared case-insensitively with spaces around names ignored: `English`,
  `German`, `Spanish`, `French`, `Italian`, `Japanese`, `Portuguese`, `Chinese`, `Hindi`,
  `Dutch`, `Polish`, `Russian`, `Korean`. Examples: `English`; `English,German`; `english, french`.
  A name the pill does not know is ignored. Unset or blank: every language the local TTS
  servers offer. A session already speaking an unlisted language keeps that one entry, so the
  menu shows its real value. (Tested: English, case, spaces, an unknown name; 2026-11-17.)
- **Experimental voices are hidden** (see "Languages and quality" below): a language whose voices
  the server marks experimental is offered only when `VOICEMODE_PILL_LANGUAGES` names it.
- **Push-to-talk keys** are shown only where a listener runs. `VOICEMODE_PTT_ENABLED` decides
  when it says yes or no. Unset: on a Mac, while `voicemode-mcp`'s listener lives
  (`~/.voicemode/run/ptt-listener.pid`); on Windows and Linux, shown.
- **Saved voice and language choices** now carry the process's start time, so a new server that
  reuses an old pid does not inherit them. A choice saved before v1.1.3 has no start time and
  is dropped once.
- `VOICEMODE_PILL` is read case-insensitively everywhere (`true`, `True`, `TRUE`).

## Languages and quality (2026-11-17)

`kokoro-onnx-server.py` answers `GET /v1/audio/voices` with `"quality": "good"` or
`"experimental"` per voice (plus a short dated `quality_note` for experimental ones). The
server phonemises every language with espeak-ng only (kokoro-onnx 0.6.1 has no misaki), which
cannot do Japanese or Chinese well. The pill hides experimental voices by default.

| Language | Status | Evidence (round trip: speak a sentence, transcribe it back with the language set) | Source |
|---|---|---|---|
| English, Spanish, French, Italian, Portuguese, German | good | 98-100 % of characters matched (n=1 each; Spanish and French also on our server, n=1) | FELIX-voice (kokoro-onnx 0.4.9, whisper.cpp base), 2026-11-17; ours |
| Hindi | good, weakly judged | Every word matched what the recogniser wrote; it wrote Urdu script (its choice). Judged only by whether the recogniser's words matched; no native speaker listened. n=1 | FELIX-voice; ours, 2026-11-17 |
| Japanese | experimental | 15.5 s of audio for a 5 s sentence, nonsense transcript (n=1); ours: 10.3 s for about 3 s of speech, gibberish (n=1). Docker Kokoro-FastAPI v0.2.0 also broken, 17.4 s (n=1, default request; its lang_code option not tried) | FELIX-voice; ours, 2026-11-17 |
| Chinese | experimental | Fragments with wrong words (n=1 on each machine). Docker Kokoro-FastAPI v0.2.0: 15.1 s of nonsense (n=1) | FELIX-voice; ours, 2026-11-17 |

The marks come from n=1 round trips, not a larger sample. Piper voices are good by default.

**Opt-in rule.** A language named in `VOICEMODE_PILL_LANGUAGES` (for example `English,Japanese`)
is shown with its experimental voices. Unset or blank: experimental voices are hidden. A server
that gives no quality (Kokoro-FastAPI answers `{"voices": [ids]}`) is classed by the voice id's
first letter: `j` and `z` are experimental. An unknown quality value counts as good.

## Controls, speaker colour and voice preview (2026-11-17)

From one tester's feedback (FE, 2026-11-16, n=1), approved by Robert. Kept close to the
existing look; no redesign.

- **Labelled controls.** The expanded panel opens with a *Voice controls* group: **Pause /
  Resume** and **Stop** (or **Wake** between turns), words beside the icons, aria labels, and
  `aria-pressed` on Pause while paused. Pause stays in place, disabled, between turns, so it is
  always where it was. Same commands as the top-row buttons (`pause`, `resume`, `stop`, `wake`).
- **Who is speaking.** The dot's colour comes from `model.js` `indicatorFor`: violet while the
  assistant speaks, teal while it listens to you, grey for holding and between turns, a hollow
  ring when paused. The state text beside it always says the same in words, and the dot has an
  aria label naming the floor session. Colours are CSS tokens (`--speak`, `--listen`,
  `--neutral`, `--muted`, `--interrupt`); `tests/test_pill_markup.py` holds each to 3:1
  against the background in light and dark.
- **Interrupted.** When `barge.count` rises between two snapshots, the dot turns amber and the
  state reads *Interrupted* for 1.5 s (`interruptFlash`). The first snapshot after a reconnect
  never flashes; a count that drops (a new day) does not either.
- **Voice preview.** *▶ Preview* beside the voice list sends `{"cmd":"preview_voice","voice":id}`.
  The backend asks the first local server in `VOICEMODE_TTS_BASE_URLS` that lists the voice
  for one fixed sentence in its language (English when there is none for it) as WAV, and plays
  it in a child process (`voice_pill.py --play-wav`: numpy + sounddevice, as voice-mode
  plays), so the backend itself stays stdlib only. Answers come back as window lines
  `{"window":{"preview": state}}`: `loading`, `playing`, `done`, `stopped`, `busy`
  (`reason`: `turn` or `preview`), `error`, `unavailable` (with `detail`).
  - Never during a voice turn: refused while the server reports speaking, listening or holding,
    while paused, or while a session holds the floor; checked again once the sample is made;
    and cut as soon as a snapshot shows a turn starting. The button rests during a turn.
  - One at a time. Without numpy or sounddevice beside the backend (or a frozen backend), the
    answer is `unavailable` with what is missing.
  - The voice list still applies a voice when you pick it; Preview plays the voice shown. To try
    voices, pick one and press Preview; the choice takes effect only at the session's next turn.

Not checked yet: the look on a real Windows or Mac window, and sound from the child on a real
machine (the tests use a fake player and fake TTS servers).

## Which voice a turn speaks with (2026-11-18)

From a FELIX-MAC run (FELIX #1840, v1.2.19, 2026-11-18, n=1 each). Read at every converse
call, no restart; both settings come from the environment, else voicemode.env.

- **The pill's last choice is remembered.** The pill starts with a chat's first converse, so
  a choice made in it arrives after that call already resolved its voice (Mac, as FELIX-MAC
  reported it from its logs, not re-checked here: autostart
  17:41:33, first speech with am_puck 76 ms later, the page's set_voice/set_language at
  17:41:48, after that speech ended). The backend now writes every voice/language it applies
  to `<pill dir>/last_choice.json`, and a session with no override of its own yet uses it,
  for the voice, the language note and the speech-recognition language
  (`patch_stt_language.py`) alike. A machine with no such file behaves as before. The file is
  machine-wide: a new session in any project starts with the last choice.
  **Behaviour change:** a new session's first turn uses the voice last chosen in the pill;
  old behaviour via `VOICEMODE_PILL_REMEMBER_LAST=false`.
- **The voice follows the language of the text.** The pill's voice replaces the caller's when
  the caller passed no voice or a voice of the same language
  (`voice_languages.language_from_id`), and also when either language is unknown. The
  languages are compared first; the install's default voice is a voice like any other. A
  caller voice of another language is kept, the install's default included: Spanish text with `em_alex` is spoken by
  `em_alex` even with the pill on `dm_martin`, and the turn's result tells the agent
  ("Spoken with your voice em_alex (Spanish), not the pill's dm_martin (German) ..."). The
  pill's language stays the default and the "write in ..." hint.
  To speak a language other than the pill's, the agent must pass a voice of that language on
  every such call: a call with no voice always speaks with the pill's voice.
  **Behaviour change:** the pill's voice no longer replaces a caller voice of another
  language; old behaviour (replace always) via `VOICEMODE_PILL_VOICE_FOLLOWS_LANGUAGE=false`.
  (2026-11-19, Talos on FELIX #1910, second round: with a German pin, English text passed with
  the English install default `am_puck` was read by `dm_martin`, because the default was
  replaced before the languages were compared.)
  **Behaviour change:** an install-default voice of another language than the pill's pinned
  voice is now kept; old behaviour: it was replaced by the pin. There is no separate switch;
  `VOICEMODE_PILL_VOICE_FOLLOWS_LANGUAGE=false` replaces every voice, as before.
  Trade-off: a model that habitually passes the install default while writing in the pill's
  language now gets the default voice; agents should pass no voice unless the user asks for
  one (FELIX's skill says so).
- **One choice in force, everywhere (2026-11-19, Talos on FELIX #1910).** The window, a
  voice-only or language-only change in the pill, the voice, the "write in ..." hint and the
  speech-recognition language all read the same choice (`voice_pill_state.pill_choice`): the
  session's override, else the remembered last choice. Before, in a new chat with a remembered
  choice and no override yet, the window showed the session's own voice, and a voice-only
  change dropped the remembered language (a language-only change dropped the voice).
  In a turn whose caller voice of another language was kept (Spanish `ef_dora` over a
  remembered German), the window shows the pill's choice (German, `dm_martin`), as the hint
  and Whisper use it, not the voice that spoke; the snapshot has no field for that voice.
  **Behaviour change:** without an override, the window shows the remembered voice and
  language, and a partial change keeps the other half of it; old behaviour via
  `VOICEMODE_PILL_REMEMBER_LAST=false`, which also stops remembering for the voice.

Not checked on a real Mac or Windows run yet; the tests use fake state folders.

## The Orb and the classic pill

Two looks over the same backend and the same controls: the **Orb** (a quiet orb at the screen
edge whose controls appear on hover) and the **classic** pill.

The classic pill is the default. The Orb is available as an option: turn it on with
**Appearance: Orb** in the classic pill's settings, or pin it with
`VOICEMODE_PILL_APPEARANCE=orb` in `~/.voicemode/voicemode.env`.

Which look shows, first match wins:

1. `VOICEMODE_PILL_APPEARANCE=orb` or `=classic`, in the environment or
   `~/.voicemode/voicemode.env`. It pins the look: the switch below is shown locked, with
   "Set by VOICEMODE_PILL_APPEARANCE". Any other value counts as unset. FELIX can pin the
   classic pill with `VOICEMODE_PILL_APPEARANCE=classic`.
2. The person's choice: **Appearance: Orb / Classic**, in the Orb's Voice settings (behind the
   gear) and in the expanded classic pill beside Interrupt by voice and Beeps. It switches at
   once, with no restart, and is kept with the pill's other UI state (`ui.json`, `save_ui`).
3. Otherwise the classic pill.

Switching resizes the native window to the new look's frame: on Windows the classic pill gets
its rounded region back and the Orb loses it (see Windows below); on the Mac the window frame
follows.

### Using the Orb

- **The orb** shows who is speaking: violet, magenta and orange while the assistant speaks,
  blue while it listens; a halo around it rises with the measured microphone or speaker level
  and falls in pauses (no audio or words reach the pill). Idle shows the artwork dimmed. With
  the operating system's animations off (Windows "Show animations", macOS "Reduce motion") it
  holds still, the halo shows as a steady ring while it speaks or listens, and every control
  stays usable.
- **How the halo moves** (v1.4.4): the backend sends the level about every 250 ms (a 40 ms RMS
  sample of the audio being played or recorded). The page maps it in dB, from -50 dBFS (0, so
  room noise stays down) to -20 dBFS (full), and eases towards it every display frame: up with a
  50 ms time constant, down with 300 ms, so a syllable shows at once and a pause brings it back
  to rest within about a second. Only transform and opacity change (`ORB_HALO` in model.js).
- **Hover or click the orb** to show the strip. While it offers **Interrupt speech and listen**,
  a click interrupts that playback only; a click that lands after speech ended is ignored.
- **The strip**: the same left button as the classic pill (**Pause** while speaking, **Done**
  while listening, **Resume**, **Wake**, **Resume voice**), **Mute mic** / **Unmute mic**,
  **Voice off** and the gear. Under them, in words: the session, its state and "+N waiting".
  "Still listening, press Done" and "Voice server not responding" open the strip by themselves.
- **The gear**: **Voice settings**, **Dock** / **Undock**, **Minimize to system tray**
  (Windows), **Keyboard controls**, **Quit pill**.
- **Voice settings**: language; the voice of the session that is speaking ("Voice for
  <session>"), with voices other chats use marked by that chat's name; **Another voice** (a
  free voice of the language, when the backend gives each chat its own voice: see
  `per-chat-interface.md`); **Preview**; **Interrupt by voice** with today's count; **Beeps**;
  **Appearance**; the chats and their places in the queue. Panels close with **Close**.
- **Quit**: gear, then **Quit pill**, on Windows and the Mac. It hides the pill until voice
  starts again, as the tray icon's Quit does. On Windows the tray icon's menu has Quit too,
  after **Minimize to system tray**.
- **Keyboard controls** (gear): the help opens once the window really has the keyboard (Windows
  may refuse it to a window that never activates; that is logged). Tab moves, Enter or Space
  uses a control, Escape returns to your app (on the Mac the app that had the keyboard is
  activated again). The help lists the push-to-talk keys.
- **Mute** closes the microphone only; replies still play. It is kept per install, across
  sessions and a closed pill. **A muted listen gives up the voice floor** (Robert, 2026-11-29):
  while a turn waits to listen only because of mute, it releases the conch (upstream's
  `Conch.release`, which grants the next waiter), so other sessions can speak; once unmuted it
  takes the floor back through upstream's queue (`ConchQueue.register` + `Conch.try_acquire`, as
  converse waits) before the mic opens. Muted longer than upstream's pause bound
  (`VOICEMODE_CONTROL_PAUSE_TIMEOUT`, 300 s; 0 = no bound) ends the turn as a control stop with
  "Microphone muted in the voice pill."; a floor not back within `VOICEMODE_CONCH_TIMEOUT`
  (300 s) ends it with a note saying so. Pause keeps the floor, as before. Tested against
  upstream's real conch and queue with a second process (`tests/test_mic_mute_floor.py`); not
  yet run live with two voice sessions. Without the Orb: **Mute mic** / **Unmute mic** in the classic panel (Unmute mic also in the compact pill while muted),
  `voicemode-switch mute off`, or the `voice_mute` tool.
- **Docking**: the Orb sits at the screen edge. **Undock** lets you drag it; dropping it at the
  side edge of any display docks it there again, at that height.
- The Orb has no mini, rail or tab form; those are the classic pill's.

Clicks keep the classic pill's lessons: a button whose meaning changed in the last 500 ms
ignores a click (Pause turning into Done as a reply ends); Voice off and Done carry the
session they were aimed at and are dropped if another session holds the floor by then; the
voice and language menus send only a person's choice, never a value the page itself showed
(#1901).

### Windows: smooth edges

A window region (`SetWindowRgn`) is a 1-bit mask: it left a white ring and jagged edges (PR #8,
on a Windows VM). The Orb's modes use no region; DWM blends the page's own anti-aliased edge
(`DwmExtendFrameIntoClientArea` with -1 margins, a transparent WPF background and composition
target, a transparent WebView2). `AllowsTransparency` stays off: that makes a layered window,
where WebView2 renders badly. Without a region the transparent pixels would take clicks, so the
window is sized to the drawn shape: the page draws each surface edge to edge (strip 328x90,
menu 328x340, settings 328x650, the orb's 56 px square; the same sizes on the Mac,
`tests/test_orb_hosts.py`). Left over: the corners outside a shape's rounded edge, a few pixels.
The other choice, `WS_EX_TRANSPARENT` toggled from a cursor timer, passes clicks to other apps
only together with `WS_EX_LAYERED`, the layered path again.

Not run on a real Windows or Mac display yet: the edges, the click-through corners, other DPI
scales, a second display, Escape on the Mac. `-CompileOnly` compiles the C# helper with
Windows PowerShell 5.1, warnings as errors (`tests/test_pill_windows_native_windows.py`).

## Per-chat voices and names (2026-11-29)

Decided by Robert; the contract with the pill window is `per-chat-interface.md` beside this file.
`VOICEMODE_VOICE_PER_CHAT` (environment, else voicemode.env; default true; false/0/no/off = one
voice for all and no spoken names, as before).

The classic pill's voice select acts on the session holding the floor (with its pid, below). It
has no Another voice button and does not mark voices other chats use: the snapshot's
`voice_choices` and the `random_voice` command are there for the Orb, which shows them.

**Which voice a session speaks, per chat** (Robert, 2026-11-29: "The own session's voice, and
the selector in the pill should change to that voice. If I switch the voice while the session
talks or I answer to it ... I can switch the session's voice to another voice or language."),
first match wins:
1. A voice chosen in the pill for that session (or with `voice_session_voice`). It is made while
   the session has the floor, so it changes that session only, and the session then speaks it
   even though it passes its own voice, when that voice is of the pick's language. Any pick, a
   language switch or a voice-only one, gives way for one turn to a voice of another language
   the session passes (the voice follows the language of the text, FELIX #1910): a German pick
   never reads the Spanish text a session passes `em_alex` for, and the turn's result says so.
2. The voice the session passes itself, other than the install's default (STACK `af_heart`,
   FORUM `am_echo` ...). The pill's remembered last pick never replaces it.
3. A session that passes no voice, or the install's default: the remembered last pick if it is
   the first live session (#1901), else a random free voice (below).

The pill shows each session's actual voice: its override, else the voice it passes, else the one
it was given. `floor.voice`, `sessions[i].voice` and the top-level `voice` all carry it, so the
Orb's "Voice for <session>" list and classic's voice select change to that voice when the
session takes the floor. The session file records the voice the session passed (`own_voice`,
written every turn); the pill backend reads it to know a session does not follow the last pick.
Per chat off: one voice for all, as before (the last pick replaces a caller voice of its
language). Tests: `tests/test_per_chat_pill.py` "voice precedence per chat".

**How a session gets its voice** (`voice_pill_state.assign_voice`, at the session's first turn,
before its voice is resolved):
- The first live session keeps the default voice, or the pill's remembered last pick.
- **An explicit caller voice wins** (Robert, 2026-11-29): a session that passes a voice other
  than the install's default (STACK `af_heart`, FORUM `am_echo` ...) keeps it; no random voice is
  assigned and no question is asked. converse passes `TTS_VOICES[0]` when the caller gave none,
  so no voice and the default voice cannot be told apart; both are treated as "no voice".
- Every other new session (another session is live) gets a random voice of its language that
  no other live session uses (each one's override, else the voice of its last turn, else the
  install's default; also the override of a live process not registered yet). Its language is
  that of its choice in force (override, else the last pick), else of the default voice. The voices come from the local TTS servers in `VOICEMODE_TTS_BASE_URLS` only
  (127.0.0.1 / localhost, `/audio/voices`, kept 60 s): never a cloud voice.
- Only voices the pill would show are picked (`voice_pill_state.speakable`, the pill's own
  filter, moved there so the voice server uses it too): no dm_martin without the German Kokoro
  model, no experimental Japanese or Chinese voice unless `VOICEMODE_PILL_LANGUAGES` names its
  language, only the languages that setting lists when it is set. The same holds for the Orb's
  Another voice (`random_voice`) and for `voice_session_voice` "random" and its free-voice list; a voice
  id named explicitly is checked against every installed voice and refused when it cannot speak
  here (dm_martin without its model); an experimental one stays allowed.
- Choosing German in the language menu moves a non-German voice to a German one that can speak
  here (`voice_pill.german_pick`, 2026-12-15; it was always dm_martin): the servers' first German
  voice, else dm_martin where the German Kokoro model is found, else the first Piper voice (Piper
  in the chain or configured), else dm_martin as before when nothing tells either way.
- A language with one installed voice gets that voice. With every voice taken, a random one of
  the language (two sessions then share a voice). No local voice of the language: nothing is
  assigned, as before.
- The pick is kept as the session's override, marked `assigned: random`. A voice the user
  chooses (pill or `voice_session_voice`) overwrites it and is kept. A directory lock
  (`<pill dir>/voice_pick.lock`, waits at most 1 s) keeps two sessions starting together off the
  same free voice: under it a first turn decides whether it is the first live session, picks and
  registers (the servers' voice list is fetched before it). Before 2026-11-29 registering came
  after the lock: in a review probe (B and C given voices before registering, a pool of three
  with one in use) they got the same voice 19 times in 40; after, 0 in 40 (three runs).
- The voice follows the language, as before, for a session that passes no voice of its own: a
  caller voice of the session's language is replaced by the session's voice; one of another
  language is kept for that turn.
- **A pick in the pill changes only its chat** (review, 2026-11-29). A pick is also written as
  the machine's last choice (a new chat's first turn takes it, #1901), and a live session with no
  override of its own follows the last choice; so before the last choice is written, every other
  live session without an override is kept on what it speaks now (an override marked
  `assigned: kept`). A session that passes its own voice is not followed by the last choice, so
  it is left alone, and a `kept` override never beats the voice it passes. Per chat off: one
  voice for all, as before.
- **A late pick is dropped**: the voice and language menus and Another voice send the pid of
  the session the menu showed (`model.aimedAt`); the backend drops `set_voice`, `set_language`
  and `random_voice` aimed at another session than the floor, as for Voice off and Done. A
  message without a pid (an older page) still applies. When the floor moves to another chat
  while the Orb's voice or language list is open, both lists close (classic lets go of a focused
  select the same way), and the pid they send is moved on only after that, so a pick landing
  late names the old chat and is dropped.
- **A late Voice off or Done is dropped too** (Robert, 2026-11-30): Voice off and Done send the
  same pid, in classic and in the Orb (`model.commandFor`), and the backend drops `stop` and
  `done` aimed at another session than the floor, so a click landing after the floor moved never
  ends the next chat's turn. Without a pid (an older page, FELIX's own) they act as before.

**The one-time question.** The first converse result after a random assignment carries one line
naming the voice and asking the model to ask the user whether it is good or another random one
should be picked (`voice_session_voice`). Once per session (a marker in `<pill dir>/voice_asked/`
holding the session's start, like the barge notice); not for a one-voice language, not when per
chat is off, not after the user chose.

**The spoken name** (`patches/patch_spoken_name.py`). The session's name (the pill's label: the
resolved session name) is said before its message, in its own voice, on its first spoken turn and
whenever another session spoke last. `<pill dir>/last_speaker.json` holds the last speaker (pid
and start), shared by every voice server; it is written after a spoken turn. The seam:
`text_to_speech_with_failover` and `synthesize_turn_with_failover` are rebound to wrappers that
put "<name>: " before the text sent to TTS, so it is one request with no extra round trip. The
caller's `message`, which converse passes to the exchanges log, the statistics and the
transcription, is not changed: the name is never stored as something the assistant said. With
`VOICEMODE_SAVE_CONVERSATION_TEXT=false`, the event log's TTS_START carries the length (now with
the name) and nothing else, as before. Upstream's own `logger.info` of the first 50/100
characters of the TTS text (not covered by that switch, see `docs/conversation-text/README.md`)
now begins with the name.

**Tools** (in `voice_barge_tool`, so `VOICEMODE_TOOLS_ENABLED` needs no change):
- `voice_session_name(name="")`: writes `~/.voicemode/session_names/<id>.txt` under
  `CLAUDE_CODE_SESSION_ID`, else `COPILOT_AGENT_SESSION_ID`; "" removes it. An id with a path in
  it is refused. `patches/patch_session_label_override.py` reads it under the Copilot id, ranked
  above the Copilot chat title; a name set at launch or by the user for the Claude session ranks
  above it, and the tool says so.
- `voice_session_voice(action)`: "status" (voice, language, other free voices), "random" (another
  free voice of the language, no question) or a voice id (installed and of the language).

**Pill** (`voice_pill.py`): `sessions[i].voice` / `.language`, `floor.voice` / `.language`,
`voice_per_chat`, `voice_choices` (the floor's language, each id with `in_use_by`), and the command
`{"cmd": "random_voice"}` (when nothing changes, e.g. no other voice is free, it answers
`{"window": {"another_voice": "none", "detail": ...}}` and the window shows why; see
`per-chat-interface.md`). The pill's random pick is not written as the remembered last choice, but
it counts as the user's pick for that chat, as does `voice_session_voice` "random": it beats a
voice the chat passes later.

Tests: `tests/test_per_chat_voice.py`, `test_per_chat_tools.py`, `test_per_chat_pill.py`,
`test_per_chat_patches.py` (fake voice lists and sleeping child processes as other sessions).
Not checked yet: a real multi-session run with sound, on any platform.
