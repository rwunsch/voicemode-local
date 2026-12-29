# Dictation: hold a shortcut, speak, the words are written

> **TL;DR:** Hold Ctrl+Alt+Space, speak, let go. The words are pasted where the cursor is, in any
> app. Windows only for now. It runs on its own from sign-in, with or without voice. Speech
> recognition is local. Off by default: `voicemode_native.py dictate on`. Nothing is stored.

| Field        | Value |
|--------------|-------|
| Status       | In Progress: built and tested by the Linux suites; nothing of the standalone work has run on real Windows yet. Real check by Robert pending |
| Created      | 2026-12-15 |
| Last Updated | 2026-12-15 (dictation standalone, Task 8b: paste by default) |
| Project      | voicemode-local, branch feat/dictation (not merged, not in any release) |

Design: `docs/superpowers/specs/2026-12-03-dictation-design.md`, then
`docs/superpowers/specs/2026-12-15-dictation-standalone-design.md` (standalone, the owner's
decisions D1 to D4). Plans: `docs/superpowers/plans/2026-12-03-dictation.md`,
`docs/superpowers/plans/2026-12-15-dictation-standalone.md`. Reports:
`.superpowers/sdd/2026-12-03-dictation/`, `.superpowers/sdd/2026-12-15-dictation-standalone/`.

## Why

Voice chat only talks to the assistant. Dictation puts speech into any text field: a mail, a chat,
a document, the FELIX prompt. It should work whenever you are signed in, also with no voice chat
open. On Robert's laptop voice runs in WSL and dictation runs natively on Windows, side by side.

## What Was Done

**A turn.**
1. Hold the dictation shortcut. A box at the bottom of the screen says "Listening", with the
   words so far.
2. Speak.
3. Let go. The box says "Writing". The words are pasted at the cursor, with one space after
   them. The box goes away.

**Paste, not typing (ruling R-PASTE, Robert, 2026-12-15).** Typing with `SendInput` (Unicode)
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

`VOICEMODE_DICTATE_INSERT=type` types instead, one character at a time with 40 ms after each
(about 25 characters a second). A stop during typing stops it. Any keyboard layout and any
character work either way.

**It runs on its own.** The dictation helper is its own process (`pythonw.exe -m
voice_mode.dictation`). The voice host no longer starts or stops it. It needs no voice chat, no
voice host and no pill. One helper per user: a second one finds the first one's status endpoint
and exits at once.

**Pieces.**
- `patches/dictation.py`: the turn, the speech server choice, the native fallback and the helper
  process.
- `patches/dictation_core.py`: the rules (60 s, 0.8 s, loudness, the text to type).
- `patches/dictation_windows.py`: the shortcut (`RegisterHotKey`, no keyboard hook), the paste
  and the typing.
- `patches/dictation_box_windows.py`: the helper's own box (a plain Win32 window).
- `patches/dictation_voice_home.py`: the voice state of another voice home (WSL), read only.
- `patches/dictation_client.py`: reads the helper's status (owner-only pipe or socket).
- `patches/hotkeys.py`: parses and checks shortcuts, shared with push-to-talk.
- `patches/patch_listening_beat.py` (voice side, also in WSL): the voice server writes a
  "listening" heartbeat file while it records.
- `scripts/windows/voicemode_native.py`: `dictate on|off|status` and `dictate run`.

### Start at sign-in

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
helper. It stops only a process whose command line still holds `voice_mode.dictation`, so a
stranger that got the same process number is never touched. It also stops a helper that an
older voice host started. Off twice is fine.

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
While the helper runs, its process number is in `<root>\run\dictation-helpers\<pid>.json`.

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
   `paused.json`, `mic-mute.json`.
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

### Native fallback

When no loopback server answers, the helper starts the install's own whisper.cpp, for speech
recognition only. It runs `voicemode_native.py serve --stt-only` as a child; that child holds a
lease for STT alone, so no Kokoro, no Piper, no barge trigger and no push-to-talk listener start
for it. Recording starts at once; the start runs on its own thread. A request waits up to 20 s
for the server; the final words wait within the 60 s limit. After 10 minutes with no dictation
the lease is released and the server stops. The next press starts it again. A lease of a voice
chat on the same install is never released by dictation.

A failed start says "No local speech recognition", and the next press tries again. A start still
running after 20 s says "Speech recognition did not answer"; the next press finds it ready.

### The box

The helper draws its own box: a plain Win32 window inside the helper process. The words never
leave the process.
- Bottom centre of the work area (above the taskbar) of the monitor with the active window, 640
  logical pixels wide (never wider than the screen), 24 px above the bottom, 40 to 240 px high
  depending on the words.
- Light or dark as Windows apps are set (read when the box comes up).
- It never takes the focus, clicks pass through it, and it is not in Alt+Tab or the taskbar.
- It shows during a turn only: "Listening" or "Writing" with the last 230 characters, or a
  problem as its title for 1.5 s. When the words are typed it hides at once.
- Its window title is "Listening", "Writing" or the problem, never the words.
- It stays where it came up during a turn, even if the focus moves to another monitor.

The pill no longer shows dictation (see Behaviour Changes). Its dictation view stays in the code
behind `VOICEMODE_PILL_DICTATION`, off by default.

**Problems show as the box title, for 1.5 s.**

| Message | When |
|---|---|
| Voice is listening | A voice turn is listening, here or in the voice home. Dictation does not start. A spoken reply does not block it |
| Microphone is paused | The voice microphone is paused (Pause) or muted (Mute mic), here or in the voice home |
| Nothing heard | Shorter than 0.8 s, too quiet, or no words came back |
| Not written: let go of all keys | Ctrl, Alt, Shift or Win was still down 3 s after the words came back (the wait starts after recognition, not at the release) |
| No microphone | The microphone did not open (it gets 3 s), or it stopped sending audio for 1 s during the turn (unplugged). The next press tries again |
| Speech recognition did not answer | The speech server failed or took more than 60 s; the native one was still starting after 20 s; or no listed server answers and there is no native one |
| No local speech recognition | The native one could not start; or no speech server is listed at all, no voice home is set and there is no native one |
| Not written | Windows refused the paste or the typing, or another program held the clipboard for 0.2 s (10 tries) |

## Configuration

Each setting is read from the environment first, then from `voicemode.env`
(`%USERPROFILE%\.voicemode\voicemode.env` on Windows). The sign-in entry starts with your
normal user environment, so put settings in `voicemode.env`. One exception: `VOICEMODE_DICTATE`
counts only in `voicemode.env`.

| Setting | Default | What it does |
|---|---|---|
| `VOICEMODE_DICTATE` | `off` | Written by `dictate on|off`. `dictate run` (the sign-in entry) starts nothing unless it is `on` (`true` counts as `on`). Read from `voicemode.env` only; the environment is ignored |
| `VOICEMODE_DICTATE_KEY` | `ctrl+alt+space`, on a Mac `ctrl+shift+space` | The dictation shortcut |
| `VOICEMODE_DICTATE_INSERT` | `paste` | `paste`: through the clipboard, put back after (see above). `type`: typed, 40 ms per character. Anything else is `paste`, and `dictate status` says why |
| `VOICEMODE_DICTATE_VOICE_HOME` | unset | The voice's base folder (the one holding `pill\`), for example `\\wsl.localhost\<distro>\home\<you>\.voicemode`. Filled once by `dictate on`. Unset: the local voice state only |
| `VOICEMODE_DICTATE_STT_URLS` | unset | Speech servers for dictation only, comma separated, loopback only. Set: replaces the `VOICEMODE_STT_BASE_URLS` lists |
| `VOICEMODE_STT_BASE_URLS` | as voice | Its loopback entries are candidates, local first, then the voice home's |
| `VOICEMODE_PTT_KEY` | `ctrl+space` | The push-to-talk key, also read from the voice home. On a Mac: `VOICEMODE_PTT_MACOS_MODIFIERS` + Space, as before |
| `VOICEMODE_PILL_DICTATION` | `false` | `true` (also `1`, `yes`, `on`): the pill shows the helper's words again, as before standalone. Only where the pill and the helper share one base folder (native voice on Windows) |
| `VOICEMODE_STARTUP_DIR` | Windows' Startup folder | Environment only: another folder for the sign-in entry (tests) |

`VOICEMODE_DICTATE_STT_COMMAND` (the native fallback's command) is set by `dictate run` in the
helper's environment. It is read from the environment only, never from a file, because a file
must not name a program to run.

**Shortcut text.** Modifiers `ctrl`, `alt`, `shift`, `cmd` (also written `win`, `super` or
`command`; `option` is `alt`), joined with `+`, then exactly one key: a letter, a digit, `space`
or `f1` to `f24`. A letter, digit or Space needs Ctrl, Alt or Cmd/Win. An F key may stand alone.
An invalid shortcut is replaced by the default, and `dictate status` says why
("...; using Ctrl+Alt+Space"). Quoted text in such a message is cut at 40 characters.

**Exact modifiers.** A shortcut starts only with exactly its own modifiers. Ctrl+Space does not
start with Ctrl+Shift+Space or Ctrl+Alt+Space. For dictation Windows checks this
(`RegisterHotKey`). For push-to-talk the listeners check it. The talk key seen down with any wrong
modifier set is blocked until it goes up. Letting go of the extra modifier, or pressing the
missing one, does not start a turn: press the key again. A modifier pressed during a hold does
not end it.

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
- The audio stays in memory. It goes to the local speech server as a WAV built in memory.
- The words go to the helper's own box, in memory, and to the clipboard for about 0.3 s while
  they are pasted (kept out of clipboard history and the cloud clipboard), then the old clipboard
  comes back. With `VOICEMODE_DICTATE_INSERT=type` they never touch the clipboard.
- The helper's log is `<root>\run\dictation.log` (root as in `docs/windows-native/README.md`). One
  line per turn: result code, times, lengths and counts, and how the words went in
  (`insert=paste|type`, `restored=yes|changed|busy|failed`, `lost_formats=<n>`, and for a paste
  `saved_bytes=<n>` and `save_s=<s>`: the clipboard's size and how long saving it took). Errors are logged
  by their type name only. Nothing of the clipboard's contents is logged. When the helper ends,
  `dictate run` adds one line with its exit code; an error that escapes the helper is logged by
  its type name ("dictation: crashed <type>") and the helper exits 1. The box logs "dictation box: shown" or "hidden", never words.
- The command lines (`dictate run`, the helper, `serve --stt-only`) hold no setting values and no
  words.
- The WSL heartbeat file holds only `until`.

Checked by reading the code and by tests that look for dictated words in logs and files
(2026-12-15). The speech server is not part of dictation. The pinned whisper-server (CPU build,
voice host's arguments) wrote none of the recognised words to its output in one run (n=1,
2026-12-15).

## Gotchas and Limits

- **Not yet run on real Windows.** Everything of the standalone work (heartbeat, voice home,
  speech server choice, native fallback, box, sign-in entry, `dictate on|off|status|run`) is
  tested on Linux only, with fakes for the Windows parts. The box was drawn once on this laptop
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
- **Not yet:** dictation on Mac (Tasks 9 to 13 of the standalone plan; Mac default key
  ctrl+shift+space) and on Linux.
- **"dictate off" during a held shortcut** stops the helper process. Whether a half turn can
  still type is not yet checked on real Windows.

## Behaviour Changes

Dictation was never released: none of this is in v1.4.4 or earlier (checked 2026-12-15:
`git ls-tree main patches/` and `v1.4.4` hold no dictation file). The changes below are against
the earlier branch state (the 2026-12-03 plan, helper started by the voice host).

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
- Real check on Windows by Robert: the script at the end of
  `.superpowers/sdd/2026-12-15-dictation-standalone/task-8-report.md`.

## Next Steps

- [ ] Windows transport runner green.
- [ ] Real check on Windows (Robert): voice in WSL, dictation native, German and English,
      Defender.
- [ ] Release only with Robert's go.
- [ ] Mac: Tasks 9 to 13 of the standalone plan.
