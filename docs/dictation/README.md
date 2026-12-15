# Dictation: hold a shortcut, speak, the words are typed

> **TL;DR:** Hold Ctrl+Alt+Space, speak, let go. The words are typed where the cursor is, in any
> app. Speech recognition is local. Windows only for now, and only while voice is running. Off by
> default. Nothing is stored.

| Field        | Value |
|--------------|-------|
| Status       | In Progress: built and tested by the suites; real check by Robert pending (Task 8) |
| Created      | 2026-12-15 |
| Last Updated | 2026-12-15 |
| Project      | voicemode-local, branch feat/dictation |

Design: `docs/superpowers/specs/2026-12-03-dictation-design.md`. Plan and reports:
`docs/superpowers/plans/2026-12-03-dictation.md`, `.superpowers/sdd/2026-12-03-dictation/`.

## Why

Voice chat only talks to the assistant. Dictation puts speech into any text field: a mail, a chat,
a document, the FELIX prompt. It reuses the local speech server that voice already runs.

## What Was Done

**A turn.**
1. Hold the dictation shortcut. "Listening" shows, with the words so far.
2. Speak.
3. Let go. "Writing" shows. The words are typed at the cursor, with one space after them.

The words are typed one character at a time (Windows `SendInput`, Unicode). No clipboard is used,
so any keyboard layout and any character work.

**Pieces.**
- `patches/dictation.py`: the turn, and the helper process (`python -m voice_mode.dictation`).
- `patches/dictation_core.py`: the rules (60 s, 0.8 s, loudness, the text to type).
- `patches/dictation_windows.py`: the shortcut (`RegisterHotKey`, no keyboard hook) and the typing.
- `patches/dictation_client.py`: reads the helper's status (owner-only pipe or socket).
- `patches/hotkeys.py`: parses and checks shortcuts, shared with push-to-talk.
- The voice host starts the helper while `VOICEMODE_DICTATE` is on (`vml_profiles/claude.py`,
  kind `dictation`) and stops it when it goes off.

**Where the words show.** They show in the voice pill. The pill never takes the focus, so typing
goes to the app you were in.

| Pill | Where the words show |
|---|---|
| Classic pill, expanded or docked | The pill grows in place |
| Orb | A bubble beside the Orb |
| Minimized, the narrow strip, closed, quit, or slid out of view | A box at the bottom of the screen with the active window |

The box is click-through, never active and not in Alt+Tab. It shows only during a turn. A press
also starts the pill window when it is not running, even after you quit it. Your quit is kept:
the pill does not come back on its own later.

**Problems show as the title, for 1.5 s.**

| Message | When |
|---|---|
| Voice is listening | A voice turn is listening. Dictation does not start. A spoken reply does not block it |
| Microphone is paused | The pill's microphone is paused (Pause) or muted (Mute mic) |
| Nothing heard | Shorter than 0.8 s, too quiet, or no words came back |
| Not written: let go of all keys | Ctrl, Alt, Shift or Win was still down 3 s after the words came back (the wait starts after recognition, not at the release) |
| No microphone | The microphone did not open (it gets 3 s), or it stopped sending audio for 1 s during the turn (unplugged). The next press tries again |
| Speech recognition did not answer | The speech server failed or took more than 60 s |
| No local speech recognition | No speech server on this computer is set |
| Not written | Windows refused the typing |

A problem with the shortcut itself stays in the pill's status line as "Dictation: ...", for
example when another app already has the shortcut, or when dictation and push-to-talk use the
same keys.

## Configuration

Each setting is read from the environment first, then from `voicemode.env`
(`%USERPROFILE%\.voicemode\voicemode.env` on Windows). FELIX passes them in the environment.

| Setting | Default | What it does |
|---|---|---|
| `VOICEMODE_DICTATE` | `off` | `on` runs the dictation helper. `true` counts as `on` |
| `VOICEMODE_DICTATE_KEY` | `ctrl+alt+space` | The dictation shortcut |
| `VOICEMODE_PTT_KEY` | `ctrl+space` | The push-to-talk key. On a Mac: `VOICEMODE_PTT_MACOS_MODIFIERS` + Space, as before |

**Shortcut text.** Modifiers `ctrl`, `alt`, `shift`, `cmd` (also written `win`, `super` or
`command`; `option` is `alt`), joined with `+`, then exactly one key: a letter, a digit, `space`
or `f1` to `f24`. A letter, digit or Space needs Ctrl, Alt or Cmd/Win. An F key may stand alone. An invalid shortcut is replaced by the default, and the pill says
why ("...; using Ctrl+Alt+Space"). Quoted text in such a message is cut at 40 characters.

**Exact modifiers.** A shortcut starts only with exactly its own modifiers. Ctrl+Space does not
start with Ctrl+Shift+Space or Ctrl+Alt+Space. For dictation Windows checks this
(`RegisterHotKey`). For push-to-talk the listeners check it. The talk key seen down with any wrong
modifier set is blocked until it goes up. Letting go of the extra modifier, or pressing the
missing one, does not start a turn: press the key again. A modifier pressed during a hold does
not end it.

**The same keys.** When `VOICEMODE_DICTATE_KEY` and the push-to-talk key are the same keys, the
helper registers nothing. The pill says "Dictation and push-to-talk both use <keys>: set
VOICEMODE_DICTATE_KEY to other keys". This check is off when `VOICEMODE_PTT_ENABLED` is
`false`, `0`, `no` or `off`. Unset counts as on, because the WSL push-to-talk listener runs from
the Windows Startup folder whatever that setting says.

**Where the push-to-talk key is read.**
- Native Windows: the voice host passes it in the listener's environment.
- WSL relay listener (`ptt-listener-windows.ps1` from the Windows Startup folder): `-TalkKey`,
  then its environment, then `-SettingsPath`. Without `-SettingsPath` it reads
  `<WSL home>\.voicemode\voicemode.env`.
- Linux and macOS listeners: the environment, then `voicemode.env`.

A changed shortcut takes effect when the helper or listener starts again. For dictation:
`dictate off`, then `dictate on`.

**Switch.** No restart:

```powershell
& <python> <repo>\scripts\windows\voicemode_native.py dictate on|off|status
```

`on` and `off` write `VOICEMODE_DICTATE=on|off` to `voicemode.env`. While voice runs, the helper
starts or stops at once. A value set in the environment wins over the file; the command says so.

**Speech server.** The first loopback entry of `VOICEMODE_STT_BASE_URLS` (`127.0.0.1`, `::1` or
`localhost`); remote entries before it are skipped. Used with proxies off. Never OpenAI or any
other remote server.

## What Is Stored

Nothing. No audio and no words go to disk, to logs or to command lines.
- The audio stays in memory. It goes to the local speech server as a WAV built in memory.
- The words go only to the typing and to the pill's status, in memory.
- The helper's log (`<root>\run\dictation.log`, root as in `docs/windows-native/README.md`) has one line per turn:
  result code, times, lengths and counts. Errors are logged by their type name only.
- The window host's log says only "dictation box shown" or "dictation box hidden", and on a
  failure a line with the error's type name ("dictation box: could not start: ..."). No words.

Checked by reading `patches/dictation.py`, `dictation_windows.py`, `dictation_client.py` and the
pill code (2026-12-15), and by tests that look for dictated words in logs and files. The speech
server is not part of dictation. The pinned whisper-server (CPU build, voice host's arguments)
wrote none of the recognised words to its output in one run (n=1, 2026-12-15).

## Gotchas and Limits

- **Administrator apps.** Windows does not let a normal program type into an app run as
  administrator. Nothing is typed there. "Not written" may show, or nothing at all.
- **60 seconds** is the longest dictation. Then recording stops, and the words are typed when you
  let go.
- **Shorter than 0.8 s, or too quiet** (peak below 600 of 32767): "Nothing heard".
- **Characters.** Control characters are dropped and line breaks become spaces. Format
  characters that carry meaning are typed: ZWJ, ZWNJ, LRM/RLM, the soft hyphen, emoji tag
  characters and variation selectors. An emoji outside the BMP goes to Windows in one call.
- **Only while voice is running.** The helper runs under the voice host. Starting speech
  recognition from the dictation shortcut when voice is not running is roadmap issue #10.
- **Not yet:** dictation with voice hosted in WSL, and dictation on Mac or Linux. On a Mac the
  defaults would collide (Ctrl+Option+Space is the Mac talk key), so the Mac plan needs another
  default.
- **"dictate off" during a held shortcut** stops the helper process. Whether a half turn can
  still type is not yet checked on real Windows (real check below).

## Behaviour Changes

- behaviour change: with VOICEMODE_DICTATE=on the pill process stays up (hidden) while the
  dictation helper runs, old behaviour via VOICEMODE_DICTATE=off.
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
- behaviour change: dictation does not start when VOICEMODE_DICTATE_KEY equals the talk key and
  says so in the pill, old behaviour via VOICEMODE_DICTATE_KEY set to other keys.
- behaviour change: dictation takes the talk key's keys when VOICEMODE_PTT_ENABLED is off, old
  behaviour via VOICEMODE_PTT_ENABLED unset or true.
- behaviour change: the WSL relay push-to-talk listener reads VOICEMODE_PTT_KEY from WSL
  ~/.voicemode/voicemode.env when neither -TalkKey nor its environment sets it, old behaviour via
  removing VOICEMODE_PTT_KEY from that file (or -TalkKey ctrl+space).
- behaviour change: shortcut text quoted in problem and log lines is cut at 40 characters
  ("..."), old behaviour: none.

## Verification

- Linux suite and `node --test tests/*.test.mjs` in the worktree.
- Real check on Windows by Robert: `.superpowers/sdd/2026-12-03-dictation/real-check.md`.

## Next Steps

- [ ] Real check on Windows (Robert), including the Defender check in the VM.
- [ ] Release only with Robert's go.
- [ ] Roadmap issue #10: the dictation shortcut starts speech recognition when voice is not running.
