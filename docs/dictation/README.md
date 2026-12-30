# Dictation: hold a shortcut, speak, the words are written

> **TL;DR:** Hold Ctrl+Alt+Space (on a Mac Ctrl+Shift+Space), speak, let go. The words are pasted
> where the cursor is, in any app. For Windows and Mac. **Nothing has run on a Mac yet.** It runs on
> its own from sign-in, with or without voice. Speech recognition is local. Off by default:
> `voicemode_native.py dictate on`, on a Mac `voicemode-switch dictate on`. Nothing is stored.
> When no local speech server runs that it may use, for example after a restart, dictation starts its own.
> On a Mac it does not use voice mode's whisper.cpp, which writes the audio into a file.

| Field        | Value |
|--------------|-------|
| Status       | In Progress: built and tested by the Linux suites. On the owner's Windows laptop the helper was started on 2026-12-15 and the typing was checked (see "Paste, not typing"); the full check there and the Windows test runner are open. Nothing has run on a Mac. Real checks pending (Mac: [mac-check.md](mac-check.md)) |
| Created      | 2026-12-15 |
| Last Updated | 2026-12-29 (the Mac starts its own speech server) |
| Project      | voicemode-local, branch merge/dictation-v1.4.4 (not in any release) |

Design: `docs/superpowers/specs/2026-12-03-dictation-design.md`, then
`docs/superpowers/specs/2026-12-15-dictation-standalone-design.md` (standalone, the owner's
decisions D1 to D4). Plans: `docs/superpowers/plans/2026-12-03-dictation.md`,
`docs/superpowers/plans/2026-12-15-dictation-standalone.md`. Reports:
`.superpowers/sdd/2026-12-03-dictation/`, `.superpowers/sdd/2026-12-15-dictation-standalone/`.

## Why

Voice chat only talks to the assistant. Dictation puts speech into any text field: a mail, a chat,
a document, the FELIX prompt. It should work whenever you are signed in, also with no voice chat
open. On Robert's laptop voice runs in WSL and dictation runs natively on Windows, side by side.

Unless a part says otherwise, this page describes both systems. "Start at sign-in (Windows)" and "Voice home"
are about Windows; the Mac's differences are under "On a Mac".

## What Was Done

**A turn.**
1. Hold the dictation shortcut. A box at the bottom of the screen says "Listening", with the
   words so far.
2. Speak.
3. Let go. The box says "Writing". The words are pasted at the cursor, with one space after
   them. The box goes away.

**Paste, not typing (ruling R-PASTE, Robert, 2026-12-15).** This part is about Windows; the Mac's
paste is under "On a Mac". Typing with `SendInput` (Unicode)
garbles text in the Windows 11 Notepad unless each character is paced. Robert's check on his
laptop (Notepad 11.2609.11.0, n=1 per row): no gap garbled; all in one call, nothing arrived;
10 ms garbled; 20 ms lost one letter; 30 ms and 50 ms clean. So the words are pasted:
1. The helper saves what the clipboard holds, puts the words on it as Unicode text, with the
   three formats that keep them out of clipboard history (Win+V) and off the cloud clipboard
   (`ExcludeClipboardContentFromMonitorProcessing`, `CanIncludeInClipboardHistory` = 0,
   `CanUploadToCloudClipboard` = 0; Microsoft Learn, "Clipboard Formats").
2. It presses Ctrl+V (one `SendInput` call: Ctrl down, V down, V up, Ctrl up).
3. 0.3 s later it puts the saved clipboard back, also kept out of history, unless something new
   was copied meanwhile (`GetClipboardSequenceNumber` changed): that is left alone. An empty
   clipboard comes back empty.

If the clipboard holds something and none of it can be saved, nothing is pasted and it stays as it
is: "Not written: the clipboard cannot be saved". Copy something else, or use
`VOICEMODE_DICTATE_INSERT=type`.

`VOICEMODE_DICTATE_INSERT=type` types instead, one character at a time with 40 ms after each
(about 25 characters a second). A stop during typing stops it. Any keyboard layout and any
character work either way.

**It runs on its own.** The dictation helper is its own process (`pythonw.exe -m
voice_mode.dictation`, on a Mac the venv's Python). The voice host no longer starts or stops it. It needs no voice chat, no
voice host and no pill. One helper per user: a second one finds the first one's status endpoint
and exits at once.

**Pieces.**
- `patches/dictation.py`: the turn, the speech server choice, the native fallback and the helper
  process.
- `patches/dictation_core.py`: the rules (60 s, 0.8 s, loudness, the text to type).
- `patches/dictation_windows.py`: the shortcut (`RegisterHotKey`, no keyboard hook), the paste
  and the typing.
- `patches/dictation_box_windows.py`: the helper's own box (a plain Win32 window).
- `patches/dictation_macos.py`: the Mac's shortcut (Carbon's `RegisterEventHotKey`, no event tap: no
  other key reaches the helper), the paste, the typing and the Accessibility check.
- `patches/dictation_box_macos.py`: the box on a Mac (an AppKit panel).
- `patches/dictation_voice_home.py`: the voice state of another voice home (WSL), read only.
- `patches/dictation_client.py`: reads the helper's status (owner-only pipe or socket); on Windows
  also asks it to stop.
- `patches/hotkeys.py`: parses and checks shortcuts, shared with push-to-talk.
- `patches/patch_listening_beat.py` (voice side, also in WSL): the voice server writes a
  "listening" heartbeat file while it records.
- `scripts/windows/voicemode_native.py`: `dictate on|off|status` and `dictate run`.
- `voicemode-switch`: `dictate on|off|status` on a Mac.
- `scripts/dictate_stt.py`: the Mac helper's own speech server, when none runs that dictation may use.

### Start at sign-in (Windows)

```powershell
& <python> <repo>\scripts\windows\voicemode_native.py dictate on
& <python> <repo>\scripts\windows\voicemode_native.py dictate status
& <python> <repo>\scripts\windows\voicemode_native.py dictate off
```

`<python>` is the one the installer's summary prints, as for `pill on`. It needs the native setup
(`install.ps1 -Mode windows-native`): `dictate on` without it writes nothing and names `setup`.

`dictate on` does four things, and says each one:
1. Writes `VOICEMODE_DICTATE=on` to `%USERPROFILE%\.voicemode\voicemode.env`.
2. Writes the sign-in entry `voicemode-dictation.cmd` to your Startup folder. It runs the
   install's stable `pythonw.exe` (which outlives runtime rebuilds) with
   `voicemode_native.py dictate run --root <root>`, minimized. UTF-8, so a path with non-ASCII
   letters works.
3. Fills `VOICEMODE_DICTATE_VOICE_HOME` once (see "Voice home" below).
4. Starts the helper now, hidden and outside every job, unless one already answers.

`dictate off` writes `VOICEMODE_DICTATE=off`, removes the sign-in entry and stops the running
helper. An entry that names another install folder stays (it starts nothing while dictation is off). It stops only a process whose command line still holds `voice_mode.dictation`, so a
stranger that got the same process number is never touched. It also stops a helper that an
older voice host started. Off twice is fine.

It asks the helper to stop first, over the status pipe (only your own user can open it). The helper
then ends as at a normal stop: a paste in progress puts the old clipboard back. One that does not
answer within 1 s, does not know the request (an older version) or has not ended after 5 s is ended hard.

`dictate status` prints:

```
on
sign-in entry: yes (C:\Users\<you>\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\voicemode-dictation.cmd)
helper: running (process 12345)
speech server: http://127.0.0.1:2022/v1
voice home: \\wsl.localhost\Ubuntu-22.04\home\<you>\.voicemode
```

A line `helper problem: <message>` follows the helper line when the helper cannot use its
shortcut (for example another app has it, or push-to-talk uses the same keys). This is now the
only place that shows such a problem; the pill no longer does. With no speech server answering,
the line says `none answers (the native one starts at the first press)`.

`dictate run` is what the sign-in entry runs. It finds the active runtime (`active.json`) and runs
its helper until it ends. It takes no lease and starts no voice host, no service and no pill.
Without a runtime it writes one line naming `setup` to `<root>\run\dictation.log` and exits 1.
While the helper runs, its process number and its runtime are in
`<root>\run\dictation-helpers\<pid>.json`.

**A helper that dies is started again** by `dictate run`: 3 s later (`dictate off` ends that
pause), at most 3 times in 10 minutes, never after a normal end (exit code 0) or `dictate off`. Each end and restart is a line in
`<root>\run\dictation.log`, with the exit code. After the third restart it stays off until
`dictate on` or the next sign-in. Why helpers ended without a trace before is not known.

**Update and uninstall while the helper runs.** Setup keeps the runtime the helper uses and says
that the helper must be restarted (`dictate off`, `dictate on`). `install.ps1 -Uninstall` runs
`dictate off` first, so `VOICEMODE_DICTATE=off` is written, also for another install of the same
user. `-RemoveData` deletes nothing while a helper is recorded.

**`VOICEMODE_DICTATE` off means no helper.** `dictate run` reads it first, as `dictate status`
does, from `voicemode.env` only (ruling below). Off (or unset) = it writes one line to
`<root>\run\dictation.log` ("dictation is off ...; nothing started"), starts nothing and exits 0.
So setting it to `off` by hand stops dictation from the next sign-in, even with the entry still
in the Startup folder. It does not stop a helper that is running now: `dictate off` does that.

**Ruling (Task 8 review, 2026-12-15): `VOICEMODE_DICTATE` is decided by `voicemode.env` only.**
The environment is ignored for it everywhere: `dictate run`, `dictate status`, the control
channel a native voice turns on for dictation, and `status`. Reason: the sign-in entry never sees
a connector's or FELIX's environment, so an environment value could only mislead. `dictate on`
and `dictate off` say so when the variable is set in the environment ("dictation ignores it:
only voicemode.env (dictate on/off) counts"), instead of the other switches' "the environment
wins" note.

### On a Mac

**Not run on a Mac yet.** This part comes from the code and from tests with stand-ins for the Mac's
functions. The steps for a real check are in [mac-check.md](mac-check.md). They run from a separate folder
(`install-mac.sh --separate`) and put the shared files back.

**Switch it on and off.** It needs `./install-mac.sh` of this version first.

```bash
voicemode-switch dictate on
voicemode-switch dictate status
voicemode-switch dictate off
```

- `dictate on` writes `VOICEMODE_DICTATE=on` to `~/.voicemode/voicemode.env`, writes the sign-in entry
  `~/Library/LaunchAgents/com.voicemode-local.dictation.plist`, starts the helper, and names the
  program to allow (see "Permissions"). Without the setup it writes nothing and names
  `install-mac.sh`.
- `dictate on` says "started" only when the helper answers. If its process ends at once or does not
  answer within several seconds, it warns and prints the command to run by hand, which shows the error.
- **Speech after a restart.** Nothing starts voice mode's speech server at sign-in. The first press
  starts dictation's own (see "Native fallback"). `dictate on` says so when no speech server runs that
  dictation may use. If dictation cannot start one, it says what is missing.
- After an update `install-mac.sh` prints the two restart commands when the helper is loaded.
- `dictate off` writes `off`, removes the sign-in entry and stops the helper. It waits until the
  helper has ended, 25 s or a little more at most.
- `dictate status` prints the same lines as on Windows. The speech server line starts with the address
  of the one dictation uses, `none answers`, or, for voice mode's whisper.cpp,
  `<address> is not used: it can write your speech to a file`. The last two end with one of these:
  - `(dictation starts its own at the first press: <engine>)`, also while its own runs. For
    faster-whisper the engine reads "if its model ... is already downloaded": that is not checked.
  - `(dictation can start its own after: voicemode-switch dictate on)`: there is no sign-in entry, or
    one from an older version.
  - `, and dictation cannot start one: <what is missing>`.
- **Restart it** after changing a setting: `dictate off`, then `dictate on`. A second `dictate on`
  alone does not restart it. It says "already running" and shows these two commands.
- Setting `VOICEMODE_DICTATE=off` by hand: the helper ends at once at the next sign-in. A running
  helper goes on until `dictate off`.
- If the helper ends, nothing starts it again before the next sign-in or `dictate on`.
- The log is `~/.voicemode/logs/dictation.log`. An error before the log opens is written nowhere.

**Shortcut.** Ctrl+Shift+Space. Ctrl+Option+Space is the Mac's push-to-talk key. Set
`VOICEMODE_DICTATE_KEY` for another one. A letter means the key at that place on a US keyboard: `z`
is the key labelled Y on a German one. F21 to F24 do not exist on a Mac.

**Permissions** (System Settings > Privacy & Security):

| Permission | Needed for | Without it |
|---|---|---|
| Accessibility | Pasting and typing | The box says "Not written: allow Accessibility for <program>" at the press; nothing is recorded |
| Microphone | Hearing you | Expected, not checked: the Mac gives only zeros, and the box says "Nothing heard: allow Microphone for <program>" |

- The program should be the Python behind the venv, for example `python3.12`, because the sign-in
  entry starts it directly. `dictate on` prints its name and full path. That macOS really uses this
  program is an assumption.
- Started by hand from a terminal, macOS may ask for the terminal app instead.
- The helper does not open the Accessibility question itself. If the program is not in the list, add
  it with **+**.
- Allow the microphone if macOS asks at the first dictation. Whether it asks for a program that is
  not an app is not known.
- A new Python version may need both permissions again.
- The shortcut itself should need no permission.

**Paste and the clipboard.**
1. The helper saves everything on the clipboard and puts the words on it. They carry the
   `nspasteboard.org` marks that ask clipboard managers not to record them.
2. It presses Cmd+V.
3. 0.3 s later it puts the old clipboard back, unless something new was copied meanwhile.

- **"This Mac only" after a paste.** The words are not offered to your other Apple devices
  (Universal Clipboard). The old clipboard is put back the same way: after a dictation, what you had
  copied before no longer pastes on your iPhone or iPad. Copy it again for that. It also carries the
  marks, so a clipboard manager does not record it a second time.
- If the clipboard cannot be read, nothing is pasted and it stays as it is. The box names
  `VOICEMODE_DICTATE_INSERT=type`.
- If you copy something just before Cmd+V, nothing is pasted and your copy stays. A copy made in the
  instant between the last look and the write is lost: a Mac has no clipboard lock.
- Cmd+V is the US V key: right on QWERTY, QWERTZ and AZERTY, not on Dvorak. Use `type` there.

**Typing (`VOICEMODE_DICTATE_INSERT=type`).** The clipboard is not used. The words go in pieces of at
most 20 characters (an emoji counts as two or more), 40 ms after each. Limit: a program that reads
only the first character of a piece, or the key code, writes too little or nothing, and the helper
cannot notice. Terminal and Electron apps are not checked yet.

**Messages.** A message of up to 40 characters stays 1.5 s. A longer one stays 0.06 s per character, at
most 8 s, and wraps in the box.

**Voice on the same Mac.** A press while voice listens says "Voice is listening". The helper reads
`~/.voicemode/pill/listening.json`, which the voice server writes while it records (see "Voice home"),
so the control channel is not needed. The voice server must be of this version too: reconnect it after
the update. Pause and mute block dictation as well.

**Speech.** With voice mode's usual engine on a Mac, whisper.cpp, dictation always uses a server of its
own: voice mode's writes the audio into a file (see "Speech server order" and "Native fallback").

### Voice home (voice in WSL, dictation on Windows)

Dictation does not start while voice is listening, or while the voice microphone is muted or
paused. With voice in WSL, the helper reads that state from the WSL voice's folder, over
`\\wsl.localhost`. That folder is `VOICEMODE_DICTATE_VOICE_HOME`.

`dictate on` fills it once: only when it is unset, and only when `wsl.exe -e sh -c 'wslpath -w
"$HOME"'` answers within 10 s with a home that holds a `.voicemode` folder. It never overwrites a
value you set. Without WSL it says "Voice home: none" and dictation reads the local state only.
`wsl.exe` is called at `dictate on` only, never at a press.

At each press, within one 0.3 s limit for all reads together:
1. The local voice state first (native voice on Windows, as before): its control pipe,
   `paused.json`, `mic-mute.json`. On a Mac also the own `listening.json`, by the rule below.
2. Then the voice home, read only:

| File in `<voice home>\pill\` | Counts as | Message |
|---|---|---|
| `listening.json` with `until` in the next 10 s | listening | Voice is listening |
| `listening.json` with `until` past, or more than 10 s ahead (clock skew) | free | |
| `mic-mute.json` on, or there but unreadable or broken | muted | Microphone is paused |
| `paused.json` there (or there but its stat fails for another reason than "not found") | paused | Microphone is paused |
| the `pill` folder cannot be reached, or the read takes longer than 0.3 s | free | |

The WSL voice server writes `listening.json` (`{"until": <epoch seconds>}`) while it records:
renewed every 0.5 s with `until` = now + 2 s, removed when the recording ends. A crash leaves
it at most 2 s. A spoken reply writes nothing, so it does not block dictation. This needs this
branch applied in WSL too (`apply.sh`, then reconnect voice-mode).

The helper never writes, renames or deletes a file in the voice home. In particular it never
removes the WSL pill's `paused.json`, even though the WSL process that wrote it is not visible
from Windows.

The helper also reads `VOICEMODE_PTT_KEY` from the voice home's `voicemode.env`, once at start
with a 1 s limit, because the WSL push-to-talk listener reads its key there. If that read was too
slow, it tries again every 15 s, never at a press. A clash found later gives up the shortcut with
the same-keys message; restart the helper (`dictate off`, `dictate on`) after changing a key.

### Speech server order

Loopback only (`127.0.0.0/8`, `::1`, `localhost`), proxies off, redirects refused. Never OpenAI
or any remote server. Remote entries are dropped from every list.

1. `VOICEMODE_DICTATE_STT_URLS`, if set.
2. Else the loopback entries of the local `VOICEMODE_STT_BASE_URLS`, then those in the voice
   home's `voicemode.env` (for example the WSL whisper at `127.0.0.1:2022`, seen from Windows).
3. The first in list order that answers `GET <url without /v1>/health` with 2xx within 0.5 s
   wins. All are probed at once; a later entry that answers sooner does not beat an earlier one
   that also answers within the 0.5 s. The choice is kept 30 s. A failed transcription drops it, so the next press
   probes again.
4. None answers: the native one (below).

**On a Mac** a server counts in step 3 only if its `/health` says `"engine": "faster-whisper"`, or if
`VOICEMODE_DICTATE_STT_URLS` names it. Reason: voice mode starts whisper.cpp with `--convert`. That
writes the audio of each request into a file in the folder the server was started in, and removes it
afterwards, but not when ffmpeg fails (read in whisper.cpp's `examples/server/server.cpp`, master,
2026-12-29; the file was not seen on a Mac). faster-whisper reads the WAV in memory. A server you name in
`VOICEMODE_DICTATE_STT_URLS` is used whatever it is, also voice mode's: then this can happen.

### Native fallback

**On Windows.** When no loopback server answers, the helper starts the install's own whisper.cpp, for speech
recognition only. It runs `voicemode_native.py serve --stt-only` as a child; that child holds a
lease for STT alone, so no Kokoro, no Piper, no barge trigger and no push-to-talk listener start
for it. If that server dies, the request fails, the old child is released, and the next press
starts it again. Recording starts at once; the start runs on its own thread. A request waits up to 20 s
for the server; the final words wait within the 60 s limit. After 10 minutes with no dictation
the lease is released and the server stops. The next press starts it again. A lease of a voice
chat on the same install is never released by dictation.

**On a Mac.** The same rules: started at the first press that finds no server it may use (see
"On a Mac" above), recording does not wait, released after 10 minutes with no dictation and when the helper ends. Not run on a Mac yet.
- The child is `scripts/dictate_stt.py`. It starts what `voicemode-switch ensure` would, from
  `~/.voicemode-local/config`: faster-whisper with `STT_ENGINE=faster-whisper`, else whisper.cpp with
  `WHISPER_CPP_MODEL`. Never Docker, no speech output, and nothing is downloaded: a faster-whisper
  model that is not on the Mac yet is a failed start.
- It listens on `127.0.0.1`, on the first free port of 22022 to 22041, whatever `FASTER_WHISPER_HOST`
  says. Port 2022 stays free for voice mode. Beside voice mode's whisper.cpp two models are in memory
  while dictation's own runs. When voice mode's faster-whisper comes up later, dictation uses that one
  within 30 s, and its own stops after 10 minutes without use.
- The sign-in entry holds the command, as `VOICEMODE_DICTATE_STT_COMMAND` under
  `EnvironmentVariables`. It names two files, no setting and no words. A helper started by hand does
  not have it.
- At sign-in the Mac's PATH has no Homebrew, so the script also looks in `/opt/homebrew/bin` and
  `/usr/local/bin` for `whisper-server`. Another place is not found; `dictate on` then says so.
- The log has `native_stt: stt_starting` and `native_stt_ready` when it starts, and
  `native_stt_idle_release` and `native_stt: stt_released` when it is let go. The server's own output
  is dropped.

A failed start says "No local speech recognition", and the next press tries again. A start still
running after 20 s says "Speech recognition did not answer"; the next press finds it ready.

### The box

The helper draws its own box: a plain Win32 window, on a Mac an AppKit panel, inside the helper
process. The words never leave the process.
- Bottom centre of the work area (above the taskbar or the Dock) of the monitor with the active
  window, 640 logical pixels wide (never wider than the screen), 24 px above the bottom, 40 to 240 px high
  depending on the words.
- Light or dark as Windows apps or the Mac are set (read when the box comes up).
- It never takes the focus, clicks pass through it, and it is not in Alt+Tab or the taskbar. On a
  Mac: not in Cmd+Tab, the Dock or the menu bar, and it shows on every Space.
- It shows during a turn only: "Listening" or "Writing" with the last 230 characters, or a
  problem as its title for 1.5 s, longer for a message of more than 40 characters (0.06 s per
  character, at most 8 s; nearly all of them are the Mac's). When the words are written it hides at once.
- On Windows its window title is "Listening", "Writing" or the problem, never the words.
- It stays where it came up during a turn, even if the focus moves to another monitor.

The pill no longer shows dictation (see Behaviour Changes). Its dictation view stays in the code
behind `VOICEMODE_PILL_DICTATION`, off by default.

**Problems show as the box title.**

| Message | When |
|---|---|
| Voice is listening | A voice turn is listening, here or in the voice home. Dictation does not start. A spoken reply does not block it |
| Microphone is paused | The voice microphone is paused (Pause) or muted (Mute mic), here or in the voice home |
| Nothing heard | Shorter than 0.8 s, too quiet, or no words came back |
| Nothing heard: allow Microphone for <program> | Mac only: 0.8 s or more with not one sample above zero, as when the permission is missing |
| Not written: let go of all keys | Ctrl, Alt (Option), Shift or Win (Cmd) was still down 3 s after the words came back (the wait starts after recognition, not at the release) |
| No microphone | The microphone did not open (it gets 3 s), or it stopped sending audio for 1 s during the turn (unplugged). The next press tries again |
| Speech recognition did not answer | The speech server failed or took more than 60 s; the native one was still starting after 20 s; or no listed server answers (on a Mac: none that dictation may use) and there is no native one |
| No local speech recognition | The native one could not start; or no speech server is listed at all, no voice home is set and there is no native one |
| Not written | Windows refused the paste or the typing, or another program held the clipboard for 0.2 s (10 tries). On a Mac: the key events could not be made, or the clipboard did not take the words |
| Not written: allow Accessibility for <program> | Mac only: the permission is missing. Said at the press, before you speak, and looked at again before writing |
| Not written: the Mac did not let the clipboard be read. Set VOICEMODE_DICTATE_INSERT=type | Mac only: nothing was pasted, the clipboard is untouched |
| Not written: the clipboard cannot be saved | Windows only: the clipboard holds something and none of it can be saved; nothing was pasted, the clipboard is untouched |
| Not written: the clipboard changed meanwhile | Mac only: something was copied just before the paste; it stays on the clipboard |

## Configuration

Each setting is read from the environment first, then from `voicemode.env`
(`%USERPROFILE%\.voicemode\voicemode.env` on Windows, `~/.voicemode/voicemode.env` on a Mac). The
sign-in entry starts with your normal user environment, on a Mac without your shell's variables, so put settings in `voicemode.env`. One exception: `VOICEMODE_DICTATE`
counts only in `voicemode.env`.

| Setting | Default | What it does |
|---|---|---|
| `VOICEMODE_DICTATE` | `off` | Written by `dictate on|off`. `dictate run` (the sign-in entry; on a Mac the helper itself) starts nothing unless it is `on` (`true` counts as `on`). Read from `voicemode.env` only; the environment is ignored |
| `VOICEMODE_DICTATE_KEY` | `ctrl+alt+space`, on a Mac `ctrl+shift+space` | The dictation shortcut |
| `VOICEMODE_DICTATE_INSERT` | `paste` | `paste`: through the clipboard, put back after (see above). `type`: typed, 40 ms per character (on a Mac per piece of up to 20). Anything else is `paste`, and `dictate status` says why |
| `VOICEMODE_DICTATE_VOICE_HOME` | unset | The voice's base folder (the one holding `pill\`), for example `\\wsl.localhost\<distro>\home\<you>\.voicemode`. Filled once by `dictate on`. Unset: the local voice state only |
| `VOICEMODE_DICTATE_STT_URLS` | unset | Speech servers for dictation only, comma separated, loopback only. Set: replaces the `VOICEMODE_STT_BASE_URLS` lists. On a Mac these are used whatever the engine: name voice mode's whisper.cpp only if a file with your speech is fine for you |
| `VOICEMODE_STT_BASE_URLS` | as voice | Its loopback entries are candidates, local first, then the voice home's |
| `VOICEMODE_PTT_KEY` | `ctrl+space` | The push-to-talk key, also read from the voice home. On a Mac: `VOICEMODE_PTT_MACOS_MODIFIERS` + Space, as before |
| `VOICEMODE_PILL_DICTATION` | `false` | `true` (also `1`, `yes`, `on`): the pill shows the helper's words again, as before standalone. Only where the pill and the helper share one base folder (native voice on Windows) |
| `VOICEMODE_STARTUP_DIR` | Windows' Startup folder | Environment only: another folder for the sign-in entry (tests) |
| `VOICEMODE_LAUNCH_AGENTS_DIR` | `~/Library/LaunchAgents` | Mac, environment only: another folder for the sign-in entry (tests) |

`VOICEMODE_DICTATE_STT_COMMAND` (the native fallback's command) is set by `dictate run` in the
helper's environment, on a Mac by the sign-in entry. It is read from the environment only, never from a file, because a file
must not name a program to run.

**Shortcut text.** Modifiers `ctrl`, `alt`, `shift`, `cmd` (also written `win`, `super` or
`command`; `option` is `alt`), joined with `+`, then exactly one key: a letter, a digit, `space`
or `f1` to `f24`. A letter, digit or Space needs Ctrl, Alt or Cmd/Win. An F key may stand alone.
An invalid shortcut is replaced by the default, and `dictate status` says why
("...; using Ctrl+Alt+Space"). Quoted text in such a message is cut at 40 characters.

**Exact modifiers.** A shortcut starts only with exactly its own modifiers. Ctrl+Space does not
start with Ctrl+Shift+Space or Ctrl+Alt+Space. For dictation the system checks this
(`RegisterHotKey`, on a Mac `RegisterEventHotKey`). For push-to-talk the listeners check it. The talk key seen down with any wrong
modifier set is blocked until it goes up. Letting go of the extra modifier, or pressing the
missing one, does not start a turn: press the key again. A modifier pressed during a hold does
not end it.

**AltGr counts as Ctrl+Alt on Windows.** On keyboards with AltGr (German, for example), AltGr+Space
is the same as Ctrl+Alt+Space and can start dictation. If that happens, set `VOICEMODE_DICTATE_KEY`
to keys without Ctrl+Alt, for example `ctrl+shift+space`. Not checked on real Windows.

**The same keys.** When `VOICEMODE_DICTATE_KEY` and the push-to-talk key (local, or in the voice
home's `voicemode.env`) are the same keys, the helper registers nothing. `dictate status` says
"Dictation and push-to-talk both use <keys>: set VOICEMODE_DICTATE_KEY to other keys". This
check is off when the local `VOICEMODE_PTT_ENABLED` is `false`, `0`, `no` or `off`; then the
voice home's key is ignored too. Unset counts as on, because the WSL push-to-talk listener runs
from the Windows Startup folder whatever that setting says.

**Where the push-to-talk key is read.**
- Native Windows: the voice host passes it in the listener's environment.
- WSL relay listener (`ptt-listener-windows.ps1` from the Windows Startup folder): `-TalkKey`,
  then its environment, then `-SettingsPath`. Without `-SettingsPath` it reads
  `<WSL home>\.voicemode\voicemode.env`.
- Linux and macOS listeners: the environment, then `voicemode.env`.

A changed shortcut or setting takes effect when the helper starts again: `dictate off`, then
`dictate on`.

## What Is Stored

Nothing. No audio and no words go to disk, to logs or to command lines.
- The audio stays in memory. It goes to the local speech server as a WAV built in memory. On a Mac
  voice mode's whisper.cpp does not get it unless you name it (see "Speech server order").
- The words go to the helper's own box, in memory, and to the clipboard for about 0.3 s while
  they are pasted (kept out of clipboard history and the cloud clipboard), then the old clipboard
  comes back. On a Mac the words are marked for clipboard managers and kept off your other devices;
  whether macOS's own clipboard history respects the marks is not checked. With
  `VOICEMODE_DICTATE_INSERT=type` they never touch the clipboard.
- The helper's log is `<root>\run\dictation.log` (root as in `docs/windows-native/README.md`), on a Mac
  `~/.voicemode/logs/dictation.log`. One
  line per turn: result code, times, lengths and counts, and how the words went in
  (`insert=paste|type`, `restored=yes|changed|busy|failed`, on a Mac also `partial`, `lost_formats=<n>`, and for a paste
  `saved_bytes=<n>` and `save_s=<s>`: the clipboard's size and how long saving it took). Errors are logged
  by their type name only. Nothing of the clipboard's contents is logged. When the helper ends,
  `dictate run` adds one line with its exit code; an error that escapes the helper is logged by
  its type name ("dictation: crashed <type>") and the helper exits 1. The box logs "dictation box: shown" or "hidden", never words.
- The command lines (`dictate run`, the helper, `serve --stt-only`, `dictate_stt.py`) hold no setting
  values and no words. The speech server's own names its port and model.
- The WSL heartbeat file holds only `until`.

Checked by reading the code and by tests that look for dictated words in logs and files
(2026-12-15). The speech server is not part of dictation. The pinned whisper-server (CPU build,
voice host's arguments) wrote none of the recognised words to its output in one run (n=1,
2026-12-15).

## Gotchas and Limits

- **Not yet run on a Mac.** All Mac parts are tested on Linux only, with stand-ins. The Mac function
  names, their arguments and the constants were written from memory. See
  [mac-check.md](mac-check.md).
- **Other programs and the Mac's box.** A program allowed under Accessibility may be able to read the
  words in the box, as in any window (assumption).
- **Not fully checked on real Windows.** The helper was started on the owner's laptop on 2026-12-15
  with voice in WSL (session note). The standalone work (heartbeat, voice home, speech server choice,
  native fallback, box, sign-in entry, `dictate on|off|status|run`) and the final review's fixes are
  tested on Linux, with fakes for the Windows parts. The box was drawn once on this laptop
  by a throwaway script for screenshots (96 DPI, one monitor, the focus unchanged, n=6). The
  Windows-only tests run in the Windows transport runner, not yet run for this work.
- **Administrator apps.** Windows does not let a normal program paste or type into an app run as
  administrator. Nothing is written there. "Not written" may show, or nothing at all. The
  clipboard is put back either way. An error that escapes the helper or a turn's thread is
  logged by its type name only.
- **The clipboard while pasting.** What cannot be saved is lost when the clipboard is put back:
  GDI handles (`CF_BITMAP`, metafiles, palettes, the `CF_GDIOBJ*` range; Windows also offers a bitmap as `CF_DIB`, which
  is saved, so a copied picture survives), programs' private handle formats, and data whose
  program does not hand it over. The count is in the log (`lost_formats`). Data a program renders
  only when asked (delayed rendering) is asked for at the paste; a hung program can slow that.
  **A large clipboard is read in full at every dictation**, with no cap yet: a big Excel range
  offers many formats, several rendered by Excel only when asked, so the paste waits for all of
  them. `saved_bytes` and `save_s` in the log measure it before any cap is set. **Excel's copy
  state is lost:** after the restore Excel no longer owns the clipboard, so its copy marquee is
  gone and what Excel offers only while it is the copy source (not yet checked which Paste
  Special options) is too; the data itself is back as a plain copy. Something copied in the 0.3 s between the paste and the restore wins; the old clipboard is
  then not put back. An app that reads the clipboard later than 0.3 s after Ctrl+V would paste
  the old clipboard: not seen yet, 0.3 s is the spike's value (n=1).
- **Apps where Ctrl+V does not paste**: vim- or emacs-style editors (in a terminal, Ctrl+V is
  block select or quoted insert), some terminals and remote sessions. Set
  `VOICEMODE_DICTATE_INSERT=type` there (40 ms per character), then `dictate off` and
  `dictate on`.
- **The chosen speech server is kept for 30 s without asking again.** If another program takes over its
  port in that time, the next dictation goes to that program. On a Mac this can be voice mode's whisper.cpp in
  place of faster-whisper, and that one can write the audio into a file (see "On a Mac" above). A failed
  transcription ends the 30 s.
- **Clipboard owner.** The helper has no window, so the clipboard is opened with no owner.
  Microsoft's `OpenClipboard` page says `SetClipboardData` then fails; Robert's spike with no owner
  worked (n=1), and a failure is "Not written", not lost text. The Windows clipboard test checks it.
- **A stale WSL `paused.json`** (the WSL pill crashed while paused) blocks Windows dictation with
  "Microphone is paused" until WSL clears it (unpause in the WSL pill, or start it again). The
  helper must not delete it (a WSL process is never visible from Windows).
- **A broken WSL `mic-mute.json`**, or a `paused.json` whose stat fails, also counts as paused:
  privacy first. Cost: blocked presses until the share answers again.
- **A stopped WSL.** Unknown whether reading `\\wsl.localhost` starts a stopped WSL, and how slow
  the first read is. A read that does not answer in 0.3 s counts as free, so dictation goes on.
  To be seen in the real check.
- **Custom `VOICEMODE_BASE_DIR` in WSL** is not covered: `VOICEMODE_DICTATE_VOICE_HOME` must be
  the WSL voice's base folder, and `dictate on` only finds `~/.voicemode`. Set the value by hand
  otherwise.
- **Voice mode's own speech on a Mac** still goes through that file: its whisper.cpp on port 2022 runs
  with `--convert` (see "Speech server order"). Dictation does not change how voice mode starts it.
- **A hard kill of `dictate_stt.py` on a Mac** (`kill -9`) leaves its speech server running, on a port from
  22022 to 22041, until sign-out or until you end it by hand. The next press starts another one. A helper
  that dies, a normal stop and a failed start all end it.
- **The native fallback's start time** is not measured. Budget: speaking time plus 20 s. On a
  CPU build the first press after a long pause may say "Speech recognition did not answer".
- **An older voice host** (started before this change) ignores the "STT only" lease and starts
  TTS and the helpers too, until it ends.
- **After voice leaves** while dictation still holds its STT lease, a service voice started keeps
  running until the dictation lease goes (up to 10 minutes with no dictation).
- **`dictate on` racing the sign-in start:** a second helper may start, finds the endpoint taken
  and exits. Only one serves.
- **A helper started by hand** (`python -m voice_mode.dictation`) has no record: `dictate off`
  says it still answers and does not stop it.
- **The pill and the helper's box at once:** only with `VOICEMODE_PILL_DICTATION=true` and native
  voice on Windows; then both show the words.
- **60 seconds** is the longest dictation. Then recording stops, and the words are written when
  you let go.
- **Shorter than 0.8 s, or too quiet** (peak below 600 of 32767): "Nothing heard".
- **Characters.** Control characters are dropped and line breaks become spaces. Format
  characters that carry meaning are typed: ZWJ, ZWNJ, LRM/RLM, the soft hyphen, emoji tag
  characters and variation selectors. An emoji outside the BMP goes to Windows in one call.
- **Not yet:** dictation on Linux.
- **A hard end within 0.3 s after a paste loses the old clipboard;** the dictated words stay on it.
  On Windows that is `dictate off` with a helper that does not answer or an older one, and the Task
  Manager. A normal stop (`dictate off`, a signal) waits up to 1 s for the paste, so the old
  clipboard comes back.
- **"dictate off" during a held shortcut** stops the helper process. Whether a half turn can
  still type is not yet checked on real Windows.

## Behaviour Changes

Dictation was never released: none of this is in v1.4.4 or earlier (checked 2026-12-15:
`git ls-tree main patches/` and `v1.4.4` hold no dictation file). The changes below are against
the earlier branch state (the 2026-12-03 plan, helper started by the voice host).

**Stopping on Windows (2026-12-30):**
- behaviour change: `dictate off` (and so `install.ps1 -Uninstall`) asks the helper to stop and waits
  up to 5 s before it ends it hard. Old behaviour: none.
- behaviour change: `dictate run` waits 3 s before it starts a helper that died again. Old
  behaviour: none.

**Fixes of the final review (2026-12-29):**
- behaviour change: `dictate run` starts a helper that died again, at most 3 times in 10 minutes.
  Old behaviour: none.
- behaviour change: with a clipboard of which nothing can be saved, nothing is pasted (before: the
  words were pasted and the clipboard was lost). Old behaviour via `VOICEMODE_DICTATE_INSERT=type`,
  which never touches the clipboard.
- behaviour change: `install.ps1 -Uninstall` switches dictation off and removes its sign-in entry;
  `-RemoveData` refuses while a dictation helper is recorded. Old behaviour: none.
- behaviour change: `dictate off` leaves a sign-in entry that names another install folder. Old
  behaviour: none.
- behaviour change: on a Mac voice listening blocks dictation without the control channel. Old
  behaviour: none.
- behaviour change: on a Mac `dictate on` takes longer when the helper does not answer, and then
  warns instead of saying "started". Old behaviour: none.

**Dictation on a Mac (2026-12-29):**
- behaviour change: when no local speech server runs that dictation may use, dictation on a Mac starts
  its own and stops it after 10 minutes without dictation. Before: "Speech recognition did not answer".
  Old behaviour: none.
- behaviour change: dictation on a Mac no longer uses voice mode's whisper.cpp on port 2022. Old
  behaviour via `VOICEMODE_DICTATE_STT_URLS=http://127.0.0.1:2022/v1`.
  A sign-in entry written before this gets the command at the next `dictate on`.
- behaviour change: dictation also runs on a Mac, off by default, with Ctrl+Shift+Space;
  `voicemode-switch dictate on` writes a LaunchAgent and starts the helper. Old behaviour via
  `voicemode-switch dictate off`.
- behaviour change: after a paste on a Mac the old clipboard is back on this Mac only, no longer
  offered to your other Apple devices. Old behaviour via `VOICEMODE_DICTATE_INSERT=type`.
- behaviour change: a problem message of more than 40 characters stays longer than 1.5 s (0.06 s per
  character, at most 8 s). One of Windows' messages is longer: "Not written: the clipboard cannot be
  saved" stays 2.5 s. Old behaviour: none.
- behaviour change: `python -m voice_mode.dictation` started by hand on a Mac ends at once unless
  `voicemode.env` has `VOICEMODE_DICTATE=on`. Old behaviour: none.
- behaviour change: `install-mac.sh` installs the PyObjC packages Cocoa and Quartz when one is
  missing. Old behaviour: none.

**Dictation standalone (2026-12-15):**
- behaviour change: dictation pastes the words (clipboard, restored afterwards, kept out of
  clipboard history and cloud clipboard) instead of typing them; old behaviour via
  VOICEMODE_DICTATE_INSERT=type (now paced at 40 ms per character).
- behaviour change: the voice host no longer starts or stops the dictation helper;
  `VOICEMODE_DICTATE=on` in a voice connector's environment or `voicemode.env` starts nothing.
  `dictate on` writes a sign-in entry and starts the helper on its own, with or without voice.
  Old behaviour: none (no setting).
- behaviour change: `dictate on` writes `voicemode-dictation.cmd` to the Startup folder, may
  write `VOICEMODE_DICTATE_VOICE_HOME` once, and starts the helper at once; `dictate off` removes
  the entry and stops the helper (also one an older voice host started); `dictate status` prints
  the entry, the helper, its problem, the speech server and the voice home. Old behaviour: none.
- behaviour change: the pill no longer shows dictation, no longer asks the helper, and a running
  helper no longer keeps the pill process up. Old behaviour via `VOICEMODE_PILL_DICTATION=true`
  (the pill shows the words again where it shares the helper's base folder; a press still does
  not start the pill window).
- behaviour change: a dictation press no longer starts or shows the voice pill; the helper shows
  the words in its own box at the bottom of the screen. Old behaviour: none.
- behaviour change: the helper's own problems (shortcut taken, same keys as push-to-talk) show in
  `dictate status` only, no longer in the pill. Old behaviour via `VOICEMODE_PILL_DICTATION=true`
  with native voice.
- behaviour change: with `VOICEMODE_DICTATE_VOICE_HOME` set, dictation does not start while that
  home's voice is listening, muted or paused, and a push-to-talk key in that home's
  `voicemode.env` counts as the same keys. Old behaviour via leaving it unset.
- behaviour change: the voice server writes `pill/listening.json` while it records (at most every
  0.5 s). Old behaviour: none.
- behaviour change: a dead first `VOICEMODE_STT_BASE_URLS` entry no longer blocks dictation; the
  next answering loopback entry is used, and `VOICEMODE_DICTATE_STT_URLS` and the voice home's
  list are also considered. Old behaviour: none.
- behaviour change: with no loopback server answering, the helper starts the native whisper.cpp
  for itself instead of saying "No local speech recognition". Old behaviour: none on the native
  install (`dictate run` always sets the command).
- behaviour change: with only a dictation lease live, the Windows voice host runs STT alone and no
  trigger or listener. Old behaviour: none (every lease was a voice connector's).
- behaviour change: a voice home's talk key that could not be read at helper start is read again
  every 15 s. Old behaviour: none.
- behaviour change: `dictate run` (what the sign-in entry runs) starts nothing and exits 0 while
  `VOICEMODE_DICTATE` is off or unset in `voicemode.env`. Old behaviour via
  `VOICEMODE_DICTATE=on` in `voicemode.env`.
- behaviour change: `VOICEMODE_DICTATE` in the environment is ignored (dictate run, dictate
  status, status, the control channel for dictation); only `voicemode.env` counts, and `dictate
  on|off` say so instead of "the environment wins". Old behaviour: none.

**Earlier on this branch (2026-12-03 plan), still in force:**
- behaviour change: push-to-talk starts only when exactly the talk key's modifiers are held
  (Ctrl+Shift+Space, Ctrl+Alt+Space, Ctrl+Win+Space no longer talk) on Windows, Linux and macOS;
  no setting restores the old loose match.
- behaviour change: push-to-talk no longer starts when a wrong modifier is let go or added while
  the talk key is down; the talk key must be pressed again, old behaviour: none.
- behaviour change: the push-to-talk key is VOICEMODE_PTT_KEY (default ctrl+space; on a Mac
  VOICEMODE_PTT_MACOS_MODIFIERS+space as before), old behaviour via VOICEMODE_PTT_KEY unset.
- behaviour change: the macOS listener also reads VOICEMODE_PTT_MACOS_MODIFIERS from
  voicemode.env (before: environment only), old behaviour via setting it in the environment
  instead.
- behaviour change: the macOS intercept passes on Control-Option-Shift-Space (and other
  extra-modifier combinations) instead of swallowing them, old behaviour: none.
- behaviour change: the Mac pill shows "Ctrl" instead of "Control", old behaviour: none.
- behaviour change: dictation does not start when VOICEMODE_DICTATE_KEY equals the talk key, old
  behaviour via VOICEMODE_DICTATE_KEY set to other keys.
- behaviour change: dictation takes the talk key's keys when VOICEMODE_PTT_ENABLED is off, old
  behaviour via VOICEMODE_PTT_ENABLED unset or true.
- behaviour change: the WSL relay push-to-talk listener reads VOICEMODE_PTT_KEY from WSL
  ~/.voicemode/voicemode.env when neither -TalkKey nor its environment sets it, old behaviour via
  removing VOICEMODE_PTT_KEY from that file (or -TalkKey ctrl+space).
- behaviour change: shortcut text quoted in problem and log lines is cut at 40 characters
  ("..."), old behaviour: none.

## Verification

- Linux suite and `node --test tests/*.test.mjs` in the worktree (numbers in the task reports).
- Windows transport runner (`tests/run_windows_transport_tests.sh`): the box, the endpoint, the
  native serve, the real clipboard round trip (`tests/test_dictation_clipboard_windows.py`, no
  key sent). Not yet run for the standalone work.
- Real check on a Mac: [mac-check.md](mac-check.md). Not done yet.
- Real check on Windows by Robert: the script at the end of
  `.superpowers/sdd/2026-12-15-dictation-standalone/task-8-report.md`.

## Next Steps

- [ ] Windows transport runner green.
- [ ] Real check on Windows (Robert): voice in WSL, dictation native, German and English,
      Defender.
- [ ] Release only with Robert's go.
- [ ] Real check on a Mac: [mac-check.md](mac-check.md).
