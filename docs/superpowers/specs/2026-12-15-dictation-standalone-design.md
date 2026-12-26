# Dictation standalone, native on each OS: design (owner's decisions 2026-12-15)

Builds on `docs/superpowers/specs/2026-12-03-dictation-design.md` (approved 2026-12-03). That
design still holds where this one does not change it.

## Intent
Dictation should work whenever the person is signed in, without a voice chat or a native voice
host. It runs natively on the OS where the keyboard and the apps are. Voice mode stays where it
runs. On the owner's laptop voice is in WSL and dictation is native Windows, side by side.

## Decided by the owner (2026-12-15)
- **Where things run.** Voice mode stays where it runs. On the owner's Windows laptop voice is
  hosted in WSL, and Windows and WSL chats share one conch queue. That stays. Dictation runs
  natively on the OS only, never through the WSL bridge, and is tested natively.
- **Platforms.** Windows and macOS first. Linux maybe later. Plus the owner's own setup: Windows
  and WSL in parallel (voice in WSL, dictation native Windows).
- **D1 Start.** The helper starts on its own at sign-in. Windows: a `.cmd` in the Startup folder,
  as the push-to-talk listener does. Mac: a LaunchAgent. It is switched with
  `voicemode_native.py dictate on|off|status` on Windows and an equivalent on the Mac. It no
  longer depends on native voice running.
- **D2 Speech recognition.** First a local loopback speech server that already answers (for
  example the WSL whisper at 127.0.0.1:2022 seen from Windows, or the local one on a Mac). Else a
  native local one. Never cloud, never OpenAI. Proxies off.
- **D3 Where the words show.** In the helper's own box at the bottom of the screen, a native
  window. Showing them inside the pill comes later.
- **D4 Voice state.** The helper reads the voice state where voice runs. In the owner's setup
  that is the WSL `~/.voicemode` state, read from Windows over
  `\\wsl.localhost\<distro>\home\<user>\.voicemode`. So it still does not type while voice
  listens or the mic is muted or paused. With no voice state reachable, dictation simply works.
- **R-PASTE Paste, not typing (2026-12-15, after the owner's check on Windows).** Typing with
  `SendInput` KEYEVENTF_UNICODE garbles text in the Windows 11 Notepad (11.2609.11.0) unless each
  character is paced: no gap garbled, one call for all delivered nothing, 10 ms garbled, 20 ms
  lost one letter, 30 ms and 50 ms clean (n=1 per row). The owner: "pasting works better and
  faster". The words are pasted by default (`VOICEMODE_DICTATE_INSERT=paste`): the clipboard is
  saved, the words put on it with the formats that keep them out of clipboard history and the
  cloud clipboard, Ctrl+V pressed, the old clipboard put back 0.3 s later unless something new was
  copied. Typing stays as `VOICEMODE_DICTATE_INSERT=type`, paced at 40 ms per character. This
  replaces the anti-goal "No clipboard" for the insert step only.

## Goals
- Hold the shortcut, speak, let go: the words are written (pasted, R-PASTE) at the cursor. No
  voice host needed.
- Starts at sign-in once switched on. `dictate off` stops it and removes the sign-in entry.
- Windows first, then Mac, with the same turn logic and the same messages.
- The owner's split setup works: native Windows dictation, WSL voice, WSL speech server.

## Non-goals (for now)
- Linux desktop.
- Words inside the pill or the Orb (the pill's dictation view stays in the code, not wired).
- A lighter "dictation only" install. Windows uses the native runtime from `setup`.
- Dictation through the WSL bridge, or a WSL-hosted helper.
- Starting a voice chat from the dictation shortcut.

## Anti-goals (unchanged from 2026-12-03)
- No audio or words on disk, in logs or on command lines. No cloud speech.
- No clipboard, except the insert step (R-PASTE above: the words for about 0.3 s, kept out of
  history and the cloud clipboard, the old clipboard put back). No keyboard hook for dictation:
  only the registered shortcut is delivered.
- Never takes the focus. Default off.

## What already exists (checked 2026-12-15, reading the code at 120b188)
BUILT = the code exists. WIRED = something calls it. ENABLED = a setting or install turns it on.

| Piece | Built | Wired | Enabled | What this means for the work |
|---|---|---|---|---|
| Turn logic (`dictation.py` `Dictation`, `dictation_core.py`, `hotkeys.py`) | yes, platform-neutral | Windows only: `main()` returns "not supported" off win32 | `VOICEMODE_DICTATE=on` | Reused as is on both OSes |
| Status endpoint (`dictation_client.py`) | yes, pipe and POSIX socket | yes | with the helper | One known gap before a Mac port: the POSIX stale-socket check takes any `OSError` as stale (Task 5 minor 3) |
| Windows keys and typing (`dictation_windows.py`) | yes | yes | with the helper | Reused as is |
| Starting the helper | only as a voice-host helper (`vml_profiles/claude.py`, kind `dictation`) | only by the native voice host | only while a voice connector holds a lease | Standalone start is not built. `dictate on` today says "starts with the next voice connector" |
| `voicemode_native.py dictate on\|off\|status` | yes | yes | needs the native runtime (`can_inspect`) | Change what on and off do |
| Startup-folder autostart | for the pill only: `pill-windows.ps1 -InstallAutostart/-RemoveAutostart/-StartupDir` writes `voicemode-pill.cmd` | yes | by hand | The push-to-talk `voicemode-ptt.cmd` on the owner's laptop was written by hand; no repo code writes it. Copy the pill's pattern |
| The box at the bottom of the screen | yes, as a WebView2 second window inside `pill-windows.ps1` (click-through, no activate, not in Alt+Tab) | only through the pill backend's snapshot | with the pill process | Does not run without a pill backend on the same OS. In the owner's setup the pill backend runs in WSL and cannot reach the Windows helper's pipe. A standalone box is not built. The window flags can be copied |
| Voice state, same OS | yes (`voice_state_reader`: control pipe or socket, `paused.json`, `mic-mute.json`) | yes | yes | Kept for native voice |
| Voice state from another home (WSL) | no | no | no | New. Two traps below |
| "Voice is listening" as a file | upstream writes `state.json` with a phase for survey turns only (`converse.py` `_emit_converse_state`) | not for a normal converse (the owner's file was last written 2026-12-08, n=1) | — | A heartbeat file written by the voice server is needed |
| Speech server choice | first loopback entry of `VOICEMODE_STT_BASE_URLS` in the local `voicemode.env` | yes | yes | No check that it answers, no WSL candidate, no native fallback |
| Native whisper.cpp service | yes (`vml_supervisor` service `stt`) | only through voice leases | with native voice | Can be leased for dictation |
| WSL home discovery | in PowerShell only (`ptt-listener-windows.ps1` `Get-WslHome`, `wsl.exe` + `wslpath`) | in the listener | yes | Do the same once, at `dictate on`, not at every press |
| Mac keys, typing, box, main | no | no | no | New. The Mac push-to-talk listener uses pynput (an event tap); dictation must not, so nothing there is reusable for keys |
| Mac pill dictation view | no (`voice_pill_mac.py` has no dictation code) | — | — | Not needed (D3) |
| Mac LaunchAgent | no (`docs/voice-pill/README.md`: "A LaunchAgent is not written") | — | — | New |
| Mac switch | `voicemode-switch` has no `dictate` | — | — | New |

**Trap 1 (read in code, not run).** `voice_pill_state.is_paused()` deletes `paused.json` when its
owner process is not alive. A WSL pid is never alive as seen from Windows. Called on a WSL file
from Windows, it would delete the WSL pill's pause. The remote reader must only read.

**Trap 2 (read in code, not run).** The "listening" signal comes only from the control socket.
In WSL that is an AF_UNIX socket that Windows cannot connect to. No file carries it for a normal
converse.

## Approaches considered

| | Trade-off |
|---|---|
| **A. A standalone helper per OS, its own sign-in entry, its own box, voice state read from a configured voice home (picked)** | Matches D1 to D4. One more sign-in entry per OS. The box is a second look to maintain (accepted in D3) |
| B. Keep the helper under the native voice host and start a "dictation-only" host | No new start path. But it ties dictation to the native voice setup and its leases, against D1 |
| C. A WSL helper fed keys from Windows over the relay | Reuses the WSL voice. Rejected by the owner: dictation never goes through the WSL bridge |

**The box.** Picked: a native window inside the helper process. Windows: a plain Win32 window
through ctypes, the pill box's flags (`WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT |
WS_EX_LAYERED`, top-most, shown with `SW_SHOWNOACTIVATE`), text drawn with GDI. Mac: a
non-activating `NSPanel` through PyObjC, in an accessory app (no Dock icon). The words never
leave the process. Rejected: the pill's WebView2 box (needs a pill backend on the same OS),
a PowerShell WPF child (words cross a pipe, one more process), tkinter (no reliable
non-activating window on the Mac).

**"Voice is listening" from WSL.** Picked: the voice server writes a small heartbeat file while
it records: `<base>/pill/listening.json` with `{"until": <epoch seconds>}`, renewed at most every
0.5 s with `until` = now + 2 s, removed when the recording ends. No words. A crash leaves it
stale for at most 2 s. Rejected: treating a held conch as listening (it also blocks during a
spoken reply, against the 2026-12-03 design); asking the WSL push-to-talk relay over TCP (status
through the WSL bridge, and the relay may not run).

## How (my calls)
- **One helper per user.** The status endpoint already makes a second helper exit. The voice
  host no longer starts the helper. `VOICEMODE_DICTATE` in a voice connector's environment
  starts nothing. FELIX must call `dictate on` (tell FELIX-voice).
- **Windows start.** `dictate on` writes `VOICEMODE_DICTATE=on`, writes
  `voicemode-dictation.cmd` to the Startup folder, and starts the helper now. The `.cmd` runs the
  install's stable Python (`stable_python(root)`, which outlives runtime rebuilds) with
  `voicemode_native.py dictate run`, hidden. `dictate run` finds the active runtime and runs its
  `pythonw.exe -m voice_mode.dictation`, output to `<root>\run\dictation.log`. `dictate off`
  writes off, removes the `.cmd`, and stops the running helper. `status` says: setting, sign-in
  entry, running or not, the speech server in use, the voice home.
- **Mac start.** `voicemode-switch dictate on|off|status`, same meaning. On writes
  `~/Library/LaunchAgents/com.voicemode-local.dictation.plist` (RunAtLoad, KeepAlive off) and
  loads it with `launchctl bootstrap gui/<uid>`; off boots it out and removes it.
- **Voice home.** `VOICEMODE_DICTATE_VOICE_HOME`: the voice's base folder (the one that holds
  `pill/`). On Windows, `dictate on` fills it once when WSL is there and its `~/.voicemode`
  exists (the `wslpath` way the listener uses), and prints it. Unset: the local base only. The
  helper reads, per press, within the existing 0.3 s: the local voice state as today, and from
  the voice home `pill/listening.json`, `pill/mic-mute.json` and `pill/paused.json`, read only.
  Any "listening" blocks with "Voice is listening". Muted or a present `paused.json` blocks with
  "Microphone is paused". Unreachable or slow counts as free (ruling R8).
- **The talk key from the voice home.** The same-keys check also reads `VOICEMODE_PTT_KEY` from
  the voice home's `voicemode.env`, since the WSL relay listener reads it there.
- **Speech server.** Candidates, in order, loopback only: `VOICEMODE_DICTATE_STT_URLS` if set,
  else the loopback entries of `VOICEMODE_STT_BASE_URLS` from the local settings, then from the
  voice home's `voicemode.env`. The first that answers a health check within 0.5 s wins; the
  choice is kept 30 s. None answers: the native one.
- **Native speech server fallback.** Windows: the helper leases only the `stt` service from
  `vml_supervisor` at the first press that needs it. Recording starts at once; recognition waits
  for the server within the 60 s limit. The lease is released after 10 minutes with no
  dictation. Mac: the local whisper that `voicemode-switch ensure` starts; if none answers,
  "No local speech recognition".
- **The box** shows during a turn only: "Listening" with the words so far, "Writing", or the
  problem for 1.5 s. It sits at the bottom centre of the screen with the active window, 640
  logical pixels wide, light or dark as the system is.
- **Mac permissions.** Microphone and Accessibility (for typing). The shortcut uses Carbon
  `RegisterEventHotKey`, which needs neither Input Monitoring nor an event tap. A missing
  permission shows in the box at the press, by name.

## Left to the builder
- The heartbeat's write spot in the voice server (the recording loop that `patch_mic_mute.py`
  already patches is the obvious one), as long as it is throttled and removed at the end.
- GDI and PyObjC drawing details, DPI handling, colours.
- How `dictate off` finds the running helper (a pid record checked with `procs.owned`, or the
  status endpoint returning its pid).
- Whether reading `\\wsl.localhost` starts a stopped WSL distro. If it does (to be checked on
  real Windows), gate the read on a cheap sign that WSL runs, never on `wsl.exe` at press time.
- The Mac Python: the main venv already has pyobjc-core through pynput; check that Cocoa and
  Quartz are there, else add them pinned to the same pyobjc release (`install-mac.sh` does this
  already for AVFoundation).

## Unknown, to test while building
- Whether `\\wsl.localhost` reads start WSL, and how slow the first read is.
- Whether the WSL speech server at 127.0.0.1:2022 answers from Windows on the owner's laptop
  (NAT with localhost forwarding; the faster-whisper server binds 0.0.0.0 by default).
- Which program the Mac gives Microphone and Accessibility to when launchd starts the helper.
- A stale `paused.json` in WSL (its pill crashed) blocks Windows dictation until WSL clears it.

## Open question for the owner
- **The Mac default shortcut.** The 2026-12-03 design set `ctrl+alt+space` on the Mac too. That
  is the Mac talk key (Ctrl+Option+Space), so dictation would refuse it by default. Proposal:
  `ctrl+shift+space` on the Mac only. Windows keeps `ctrl+alt+space`.
