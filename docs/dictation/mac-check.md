# Dictation on a Mac: the check

Nothing of dictation has run on a Mac yet. This list finds out what works. It is made to be safe on a
Mac that is in daily use: it runs from a folder of its own, and part I puts everything back.

**Shared with your own voice setup. This changes during the check, and part I puts it back:**

| What | Changed by |
|---|---|
| `~/.voicemode/voicemode.env` | `dictate on` and `off` write `VOICEMODE_DICTATE`; the check adds one test line at a time |
| `~/.voicemode/`: `voicemode.env.lock`, `dictation.lock`, `dictation.sock`, `logs/dictation.log` | the switch and the helper make them |
| `~/.voicemode/pill/mic-mute.json` and `listening.json` | steps 36 and 37. In step 36 your own voice is muted too, for a moment |
| `~/Library/LaunchAgents/com.voicemode-local.dictation.plist` | `dictate on` writes it and starts the helper at every sign-in; `off` removes it |
| `~/.voicemode-local/config` | normally not written. Only if step 3 says that a speech model is missing, you add two lines in step 4 |
| Homebrew: `whisper-cpp`, `ffmpeg`, `portaudio`, `uv` | step 3 installs the ones that are missing. With a working voice setup that is normally none |
| System Settings: Accessibility, Microphone, perhaps Screen Recording | you allow programs by hand, and take it back by hand |
| The clipboard, the appearance, the keyboard layout | you, in some steps |

**Only looked at, not changed:** your speech server on 127.0.0.1:2022. Dictation asks it what it is. It
sends it speech only if it is faster-whisper.

**Not touched:** your own voicemode-local folder, Claude Code's settings and permissions
(`~/.claude/settings.json`), its MCP servers (`~/.claude.json`), GitHub Copilot, `~/.local/bin`.

Rules for whoever runs this, a person or an assistant:
- Run `install-mac.sh` only with `--separate`. Without it, the installer takes over the live setup.
- Do not add permission entries to Claude Code and do not change its settings. No step needs that.
- Use only the commands written here. Never run `voicemode-switch` with `start`, `stop`, `ensure`,
  `pill on` or a mode from the check's folder: that changes your own voice setup.
- Do not change voice settings during the check. Part I puts the old settings file back.
- **To stop early, at any step: do part I.**

Go from top to bottom. Write down for each number: **ok**, or what happened instead. A failed step is a
useful result: note it and go on, unless the step says stop.

You need:
- An Apple silicon Mac where voicemode-local already works, with Homebrew.
- About 2 GB of free disk space.
- Your own login on the Mac's screen, not only ssh.
- If you have them: a second screen, an iPhone or iPad with the same Apple account, a German keyboard
  layout. Skip those steps otherwise and write "skipped".

Good to know:
- "Dictate" means: click into a text field, hold **Ctrl+Shift+Space**, say a sentence, let go.
- Say only harmless sentences. The log holds no words, but the texts you dictate into may be kept.
- The clipboard is emptied and changed in this check. Save anything you need from it first.
- Use one Terminal window for all commands. In a new one, run this first:
  `. "$HOME/dictation-check/names.sh"`

## A. Prepare

1. Make the names and helper commands used below. This writes one file in a new folder.

```bash
mkdir -p -m 700 "$HOME/dictation-check"
cat > "$HOME/dictation-check/names.sh" <<'EOS'
R="$HOME/dictation-check-repo"
D="$HOME/dictation-check"
V="$HOME/.voicemode"
C="$HOME/.voicemode-local/config"
P="$HOME/Library/LaunchAgents/com.voicemode-local.dictation.plist"
L="$V/logs/dictation.log"
A="gui/$(id -u)/com.voicemode-local.dictation"

# look: is this Mac ready for the check?
look() {
  if [ -e "$D/before" ]; then echo "STOP: $D/before is there already"; fi
  if [ -e "$R" ]; then echo "STOP: $R is there already"; fi
  if [ -e "$P" ]; then echo "STOP: dictation is set up already: $P"; fi
  if launchctl print "$A" >/dev/null 2>&1; then echo "STOP: a dictation helper is loaded already"; fi
  if [ -e "$V/.voicemode.env" ] && [ ! -e "$V/voicemode.env" ]; then echo "STOP: the settings are in the old file $V/.voicemode.env"; fi
  if grep -Eq '^[[:space:]]*(export[[:space:]]+)?VOICEMODE_BASE_DIR=' "$V/voicemode.env" 2>/dev/null; then echo "STOP: VOICEMODE_BASE_DIR is in voicemode.env"; fi
  echo "looked"
}

# keep, putback, same: one file. A file that was not there gets a mark, and is removed again.
keep() {
  if [ -e "$1" ]; then cp -p "$1" "$D/before/$2"; else touch "$D/before/$2.none"; fi
}
putback() {
  if [ -e "$D/before/$2.none" ]; then rm -f "$1"
  elif [ -e "$D/before/$2" ]; then cp -p "$D/before/$2" "$1"
  else echo "NO BACKUP, not changed: $1"; fi
}
same() {
  if [ -e "$D/before/$2.none" ] && [ ! -e "$1" ]; then echo "as before (not there): $1"
  elif [ -e "$D/before/$2" ] && cmp -s "$D/before/$2" "$1"; then echo "as before: $1"
  else echo "DIFFERENT: $1"; fi
}
each() {
  "$1" "$V/voicemode.env" voicemode.env
  "$1" "$V/voicemode.env.lock" voicemode.env.lock
  "$1" "$V/dictation.lock" dictation.lock
  "$1" "$L" dictation.log
  "$1" "$V/pill/mic-mute.json" mic-mute.json
  "$1" "$V/pill/listening.json" listening.json
  "$1" "$C" config
  "$1" "$P" plist
}

# others: what the check must not touch. names: which files are there.
others() {
  cksum "$HOME/.claude/settings.json" 2>/dev/null
  readlink "$HOME/.local/bin/voicemode-switch"
  python3 -c 'import json, os, sys
path = sys.argv[1]
servers = json.load(open(path)).get("mcpServers", {}) if os.path.exists(path) else {}
entry = servers.get("voicemode", {})
print("voicemode MCP:", entry.get("command"), entry.get("args"))' "$HOME/.claude.json" 2>/dev/null || echo "STOP: the voicemode entry in ~/.claude.json could not be read"
}
names() {
  find "$V" "$HOME/.voicemode-local" "$HOME/Library/LaunchAgents" "$HOME/.local/bin" -maxdepth 2 2>/dev/null | sort
}

# settings LINE: your settings from before the check, plus this line.
settings() {
  if [ -e "$D/before/voicemode.env" ]; then cat "$D/before/voicemode.env" > "$V/voicemode.env"
  elif [ -e "$D/before/voicemode.env.none" ]; then printf '' > "$V/voicemode.env"
  else echo "NO BACKUP, nothing changed: do step 2"; return 1; fi
  printf '\n%s\n' "$1" >> "$V/voicemode.env"
}
# again LINE: restart dictation with these settings.
again() {
  "$R/voicemode-switch" dictate off
  settings "$1" || return 1
  "$R/voicemode-switch" dictate on
  sleep 3
}
# own: dictation's own speech server.
own() {
  pgrep -fl dictate_stt.py
  lsof -nP -iTCP:22022-22041 -sTCP:LISTEN
  grep native_stt "$L" | tail -4
}
EOS
. "$HOME/dictation-check/names.sh"
look
```

Expected: only `looked`. With a line that says `STOP`, stop and send it. Nothing has changed yet.

2. Back up what is there now. Run this only once.

```bash
if mkdir -m 700 "$D/before"; then
  each keep
  names > "$D/before/names.txt"
  others > "$D/before/others.txt"
  brew list --versions | sort > "$D/before/brew.txt"
  sw_vers > "$D/macos.txt"
else
  echo "STOP: step 2 was done before. The first backup is kept."
fi
each same
cat "$D/before/others.txt" "$D/macos.txt"
```

Expected: eight lines that start with `as before`, then the `voicemode MCP:` line (its command, no keys) and
the macOS version, and no `STOP`. Otherwise stop. The backup of
`voicemode.env` may hold keys: do not send the folder `before` to anybody.

Open System Settings > Privacy & Security. Write down, or photograph, the lists under Accessibility,
Microphone and Screen Recording, with what is on and off. No command can put these back for you.

3. Get the branch into its own folder and prepare it there.

```bash
brew list --versions whisper-cpp ffmpeg portaudio uv
git clone --branch merge/dictation-v1.4.4 https://github.com/rwunsch/voicemode-local.git "$R"
git -C "$R" log -1 --oneline
"$R/install-mac.sh" --separate --yes
```

The first command shows which of the four Homebrew packages you have. The install adds the missing ones,
and Homebrew may renew packages they need. If you do not want that, stop here and do part I.

Expected: it ends with "Separate copy ready". It makes a venv with a Python of its own in
`~/dictation-check-repo`. Write down the commit. If it says "Unknown option: --separate", the
branch is too old: stop, and ask the person who sent you this list. **Do not run it without the option.**

Then check that it changed nothing else:

```bash
each same
others | diff "$D/before/others.txt" - && echo "others as before"
brew list --versions | sort | diff "$D/before/brew.txt" - && echo "brew as before"
```

Expected: only `as before` lines. With a new Homebrew package, `diff` shows it: write it down.

4. Only if step 3 said "Dictation cannot start a speech server yet": add the two lines it printed to
the shared config. Put the path it printed after `M=`. Otherwise skip this step.

```bash
M="PUT THE PATH HERE"
if [ -s "$M" ]; then
  mkdir -p "$HOME/.voicemode-local"
  printf '\nSTT_ENGINE=whisper-cpp\nWHISPER_CPP_MODEL=%s\n' "$M" >> "$C"
else
  echo "STOP: no file at $M. Nothing was written."
fi
```

Expected: no output. With `STOP`, correct the path and run it again.

5. Check the parts that dictation needs.

```bash
"$R/.venv/bin/python" "$R/scripts/dictate_stt.py" --check
curl -s -w ' %{http_code}\n' http://127.0.0.1:2022/health
"$R/.venv/bin/python" -c 'import AppKit, Quartz, objc; print(objc.__version__)'
```

Expected: the name of a speech program, then a line that ends with `200`, then a version number. Write down
whether the second line has `faster-whisper` in it. If not, it is whisper.cpp, and dictation must not use it: with
voice mode's settings it writes speech into a file. Dictation then starts its own server. `000` instead of
`200` means that your own voice setup does not run now. Start a voice conversation as you usually do and try
again, because step 38 needs it. If it stays `000`, go on.

The command `again` restarts dictation with your settings from step 2 plus one line you give it.

## B. The Mac's functions, without the helper

6. The clipboard. This empties it.

```bash
PYTHONPATH="$R/patches" "$R/.venv/bin/python" - <<'PY'
import threading
import AppKit
import dictation_macos as d
m = d._Mac()
print("main thread:", m.is_main_thread())
print("program:", m.program_path())
def look():
    print("other thread is main:", m.is_main_thread())
    count, taken = m.write_items([[(d.TEXT_TYPE, b"probe")]])
    print("taken:", taken, " count stays:", count == m.change_count())
    print("text read back:", any(data == b"probe" for item in m.read_items() for _, data in item))
    p = AppKit.NSPasteboard.generalPasteboard()
    p.clearContents()
    print("empty, raw:", repr(p.pasteboardItems()), " read:", m.read_items())
    b = getattr(p, "accessBehavior", None)
    print("accessBehavior:", b() if b else "not on this macOS")
t = threading.Thread(target=look)
t.start()
t.join()
print("always deny:", getattr(AppKit, "NSPasteboardAccessBehaviorAlwaysDeny", "no such name"), " ours:", d._ALWAYS_DENY)
print("this Mac only:", getattr(AppKit, "NSPasteboardContentsCurrentHostOnly", "no such name"), " ours:", d._THIS_MAC_ONLY)
PY
```

Expected: `main thread: True`, `other thread is main: False`, `taken: True`, `count stays: True`,
`text read back: True`, `read: []`, and each "ours" equal to the Mac's number where it has the
name. No question from macOS. Copy the whole output into your notes. **`count stays: False` or
`read: None` is an important fault.**

7. The shortcut in a program with no window. The command ends after 40 seconds.

```bash
cat > "$D/hold.py" <<'PY'
import sys, threading
import dictation_macos as d
from hotkeys import parse
if "shared" in sys.argv:
    d._EXCLUSIVE = 0
print("register:", d.register(parse("ctrl+shift+space")) or "ok", flush=True)
threading.Timer(40, d.stop).start()
d.loop(lambda: print("press", flush=True), lambda: print("release", flush=True))
PY
PYTHONPATH="$R/patches" "$R/.venv/bin/python" "$D/hold.py"
```

While it runs:
- Press and let go of Ctrl+Shift+Space: `press`, then `release` when you let go.
- Hold it and let go of Ctrl first, then the rest: one `press`, one `release`. Note when the
  `release` came.
- Press Ctrl+Space, Ctrl+Shift+Option+Space and Ctrl+Shift+Cmd+Space: no line.

Expected: `register: ok` and the lines above. No permission question.

## C. Switch it on, permissions

8. Before the first `on`:

```bash
"$R/voicemode-switch" dictate status
```

Expected: `off`, `sign-in entry: no`, `helper: not running`, and by step 5's second line:
- whisper.cpp: `speech server: http://127.0.0.1:2022/v1 is not used: it can write your speech to a file
  (dictation can start its own after: voicemode-switch dictate on)`.
- `faster-whisper`: `speech server: http://127.0.0.1:2022/v1`.
- `000`: `speech server: none answers (dictation can start its own after: voicemode-switch dictate on)`.

9. Switch it on.

```bash
"$R/voicemode-switch" dictate on
sleep 3
"$R/voicemode-switch" dictate status
plutil -p "$HOME/Library/LaunchAgents/com.voicemode-local.dictation.plist"
launchctl print "$A" | grep -E 'pid|state|last exit'
tail -5 "$L"
```

Expected: "The dictation helper started (process N)" within a few seconds (write down how long), and
the program to allow with its path. If it warns that the helper ended or does not answer, run the
command it prints and copy the output into your notes. Status says `on`, `sign-in entry: yes`, `helper: running (process N)` with the
same N as `pid = N`. Unless step 5 showed `faster-whisper`, `on` also says "Dictation starts its own at the
first press" with the name of the speech program, and status says the same. The log ends with `ready key=Ctrl+Shift+Space insert=paste`. Your front window
stayed in front. macOS may tell you about a new background item: that is normal.

10. Without the permission. Open TextEdit with an empty document and dictate.

Expected: the box says "Not written: allow Accessibility for python3.12" (or another program name)
for about 3 seconds, complete and readable. Nothing is written. The log line has
`result=not_allowed`. Write down the name.
If words are written instead, the permission was there already: write that down.

11. Allow it: System Settings > Privacy & Security > Accessibility.

- The program is the one in the check's own folder, `~/dictation-check-repo/.python/`. An entry with the same
  name can belong to your push-to-talk: leave that one alone.
- Is the program from step 9 in the list already? If not, press **+**. In the file window press
  Cmd+Shift+G and paste the path from step 9.
- Write down: did **+** take the file, which name does the list show, and did you have to allow
  another program (for example Terminal)?

12. Dictate into TextEdit again. The microphone question may come now.

- Write down whether macOS asked for the microphone, and for which program.
- Allow it and dictate again.
- Did it work without a restart? If not: `dictate off`, `dictate on`, and try again.

If the box says "Speech recognition did not answer", dictation's own server was still starting: dictate again.

Expected: the words are in TextEdit with one space after them. The log line has `result=typed
insert=paste restored=yes`.

```bash
tail -5 "$L"
```

If the box says "Nothing heard" or "No microphone" and there was no question, look at System
Settings > Privacy & Security > Microphone and write down what is listed. If you cannot get words
at all, do the steps that need none, then part I.

13. Without the microphone. If the program is in the Microphone list, switch it off there, dictate,
and write down the exact message in the box. Expected: "Nothing heard: allow Microphone for python3.12"
(or another program name). Switch it on again, then run `dictate off` and
`dictate on`.

## D. The box

14. Dictate a long sentence into TextEdit and watch.

Expected: "Listening" at once at the press. The words follow while you speak. "Writing" when you
let go. Then the box is gone. It sits at the bottom centre, just above the Dock.

15. The focus. Click into the middle of a word in TextEdit and dictate.

Expected: the text cursor stays there all the time, TextEdit stays in front, and the words go in at
that place. To prove it, run this, click into TextEdit within 5 seconds, then hold the shortcut:

```bash
sleep 5; for i in 1 2 3 4 5 6 7 8; do lsappinfo info -only name "$(lsappinfo front)"; sleep 1; done
```

Expected: TextEdit in every line.

16. No icon. While the box shows: nothing new in the Dock, in the menu bar or in Cmd+Tab.

17. Clicks. Put a window behind the box's place. While the box shows, click through it.

Expected: the click reaches the window behind. The box's text cannot be selected.

18. Spaces. Dictate on another Space (desktop), and into a full-screen program.

Expected: the box shows there too.

19. Two screens. Click into a window on the second screen and dictate. Then the same on the first.

Expected: the box is on the screen with the window you clicked into.

20. Light and dark. Set System Settings > Appearance to Light, then to Dark. Each time hide private
windows, run this, and hold the shortcut while it waits:

```bash
sleep 8; screencapture -x "$D/box-$(date +%H%M%S).png"
```

Expected: colours fit the setting, round corners, a thin border, no text cut off, a single line in
the middle of the box's height. If the picture shows no windows, macOS wants Screen Recording for
Terminal; take a photo of the screen instead.

21. Idle. Leave the Mac alone for 10 minutes, with nothing dictated. Then dictate.

Expected: the box is there as fast as before and the first word is not lost. Note any delay. The words may come
later than usual: dictation's own speech server has stopped and starts again.

## E. The clipboard

22. Text. Copy a word, dictate, then press Cmd+V.

Expected: the copied word is pasted, not the dictation.

23. Other things. Do the same with a picture, with three files copied in Finder, and with cells from
Numbers or Excel.

Expected: the same thing comes back each time. Log: `restored=yes`. Write down any `restored=partial`
or `lost_formats` above 0.

24. An empty clipboard.

```bash
"$R/.venv/bin/python" -c 'import AppKit; AppKit.NSPasteboard.generalPasteboard().clearContents()'
```

Then dictate. Expected: the words are written, and Cmd+V afterwards pastes nothing.

25. Does macOS ask or warn that a program reads the clipboard? Write down the text and when it came. If
System Settings > Privacy & Security has a list for pasting from other apps with our program in it,
set it to deny and dictate. Expected: "Not written: the Mac did not let the clipboard be read. Set
VOICEMODE_DICTATE_INSERT=type" for about 5 seconds, complete, on two lines; the clipboard is
unchanged; the log has `result=clipboard_unreadable`. Set it back.

26. Clipboard history. If your macOS has one (in Spotlight) or you use a clipboard manager, dictate and
look there. Expected: the dictated words are not listed.

27. Another device. Copy a word on the Mac and paste it on the iPhone: that works. Dictate on the Mac.
Then paste on the iPhone.

Expected: neither the dictated words nor the word you copied on the Mac arrive.

28. Programs. Dictate into Terminal, a browser field, Slack or VS Code, and one mail or office program.
Write down each result. Then dictate the same sentence five times into one of them. Expected: five
complete sentences.

29. German keyboard. Switch the keyboard layout to German and dictate. Expected: words are pasted.

## F. Typing instead of pasting

30. Switch to typing.

```bash
again VOICEMODE_DICTATE_INSERT=type
tail -1 "$L"
```

Expected: `ready ... insert=type`.

31. Copy a word. Dictate a sentence of at least 60 characters into TextEdit, Terminal, a browser, and
Slack or VS Code.

Expected: every character is there, and Cmd+V still pastes the copied word. Write down each program
where letters are missing. **Terminal and Slack or VS Code matter most.**

## G. Other keys, other programs, voice

32. Same keys as push-to-talk.

```bash
again VOICEMODE_DICTATE_KEY=ctrl+alt+space
"$R/voicemode-switch" dictate status
```

Expected: `helper problem: Dictation and push-to-talk both use Ctrl+Option+Space: set
VOICEMODE_DICTATE_KEY to other keys`. If your settings have another push-to-talk key or have it
switched off, there is no problem line: write that down.

33. A key that a Mac does not have, then a letter.

```bash
again VOICEMODE_DICTATE_KEY=f21
"$R/voicemode-switch" dictate status
again VOICEMODE_DICTATE_KEY=ctrl+shift+z
```

Expected: `helper problem: F21 is not a key on a Mac`. After the last line, dictate by holding
Ctrl+Shift+Z. On a German keyboard it is the key labelled Y.

34. A shortcut that another program holds. Do it twice: once as written, once with the word `shared`
after `hold.py"`.

```bash
"$R/voicemode-switch" dictate off
PYTHONPATH="$R/patches" "$R/.venv/bin/python" "$D/hold.py" & sleep 2
again ""
"$R/voicemode-switch" dictate status
```

Expected the first time: `helper problem: Ctrl+Shift+Space is used by another program`. The second
time macOS may allow both programs: press the shortcut and write down who reacts. Wait 40 seconds
after each time, until `hold.py` has ended.

35. Settings back to normal.

```bash
again ""
"$R/voicemode-switch" dictate status
```

Expected: running, no problem line. Dictate once.

36. Microphone muted. This also mutes your own voice conversations until `mute off`.

```bash
"$R/voicemode-switch" mute on
```

Press the shortcut. Expected: "Microphone is paused", nothing is written. Then:

```bash
"$R/voicemode-switch" mute off
```

Dictate. Expected: it works again.

37. Voice is listening. Your own voice version does not tell dictation yet that it listens. So this command
says it, for 20 seconds, the way the new version does. Your voice setup is not involved. Press the dictation
shortcut meanwhile.

```bash
mkdir -p "$V/pill"
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  printf '{"until": %s}' "$(($(date +%s) + 3))" > "$V/pill/listening.json"; sleep 1
done
rm -f "$V/pill/listening.json"
```

Expected: "Voice is listening", nothing is written. Five seconds after the command has ended, dictate. Expected: it
works again.

Then, if you like, start a voice conversation in Claude Code as you usually do. Change nothing in Claude Code for
it. While it **speaks**, dictate. Expected: dictation works. End the conversation. Not checked here: the
new voice version together with dictation, because that needs a change in Claude Code's MCP servers.

38. Dictation's own speech server. First the helper is told to use a port where nothing answers, so it must
start its own. The command `own` shows it:

```bash
again VOICEMODE_DICTATE_STT_URLS=http://127.0.0.1:9/v1
"$R/voicemode-switch" dictate status
own
```

Expected: `again` says "No speech server answers now. Dictation starts its own at the first press" and
names whisper.cpp with its path. Status says `speech server: none answers (dictation starts its own at the
first press: whisper.cpp, ...)`. `own` shows no process
and no port.

a. Dictate a sentence of about 5 seconds, then run `own`. Expected: the box says "Listening" at once,
and the words are written. `own` shows `dictate_stt.py`, a `whisper-server` on `127.0.0.1:22022` (not
`*:22022`), and the log lines `stt_starting` and `native_stt_ready`. Write down the two times: the
difference is the start. If the box says "Speech recognition did not answer", dictate again.

b. Voice mode's server beside it, with your normal settings. Do not start or stop voice mode's:

```bash
again ""
"$R/voicemode-switch" dictate status
```

Dictate once. Then:

```bash
curl -s -w ' %{http_code}\n' http://127.0.0.1:2022/health
lsof -nP -iTCP:2022 -sTCP:LISTEN; own
```

Expected with whisper.cpp on port 2022: `again` and status say that `http://127.0.0.1:2022/v1` is not used because
it can write your speech to a file. The words are written. Both servers are there: voice mode's on 2022, dictation's
on 22022. **No new server on 22022 is an important fault:** then the speech went to voice mode's.
Expected with `faster-whisper` there: status names it, and nothing is on 22022. With `000`: as in a.

c. Released. Only if b showed dictation's own server; otherwise first run the `again` line from the start of this
step and dictate once. Do not dictate for 11 minutes, then run `own`. Expected: no process, no port, and the log
ends with `native_stt_idle_release` and `native_stt: stt_released`. Dictate once more. Expected: it
starts again and the words are written.

d. Released with the helper:

```bash
"$R/voicemode-switch" dictate off; own
```

Expected: no process and no port.

e. No model. This asks with an empty home folder, so your config is not touched.

```bash
HOME="$D/nohome" "$R/.venv/bin/python" "$R/scripts/dictate_stt.py" --check
again ""
```

Expected: `no WHISPER_CPP_MODEL in` and a path in `nohome`. Step 46d shows what the box says then. After
`again`, dictation runs normally.

## H. Stopping, starting, signing in

39. "Already running" and quick restarts.

```bash
"$R/voicemode-switch" dictate on
for i in 1 2 3; do "$R/voicemode-switch" dictate off; "$R/voicemode-switch" dictate on; done
```

Expected: the first command says "already running" and how to restart. Then each `off` says "Stopped
the dictation helper (process N)" and each `on` says "started". No error from launchctl.

40. Stop during a dictation. Run this, click into TextEdit within 5 seconds, hold the shortcut and keep
holding it.

```bash
sleep 10; time "$R/voicemode-switch" dictate off
pgrep -fl voice_mode.dictation
```

Expected: the box is gone at once, nothing is written, `off` takes a few seconds at most, and
`pgrep` prints nothing. The shortcut does nothing now.

41. End it from outside.

```bash
"$R/voicemode-switch" dictate on
launchctl kill TERM "$A"; sleep 2
"$R/voicemode-switch" dictate status
tail -2 "$L"
"$R/voicemode-switch" dictate on
```

Expected: `helper: not running`, the log ends with `dictation: stopped`, and the last `on` starts it
again.

42. Switched off by hand.

```bash
launchctl kill TERM "$A"; sleep 2
settings VOICEMODE_DICTATE=off
launchctl kickstart "$A"; sleep 3
tail -1 "$L"
"$R/voicemode-switch" dictate status
```

Expected: `dictation: switched_off, exiting`, and status says `off` and `helper: not running`. Then run
`again ""`.

43. **Restart the Mac** (not only sign out) and sign in. Save your work first: this ends all your programs. If you
do not want that now, write "skipped". Do not open Terminal or Claude Code first.
Dictate into TextEdit.

Expected: the box comes up, with no new permission question, and the words are written: dictation has
started its own speech server. The first time after a restart it may be slow. If the box says "Speech
recognition did not answer", dictate again and write down how often it took. "No local speech
recognition" is a fault.

Then open Terminal, and:

```bash
. "$HOME/dictation-check/names.sh"
"$R/voicemode-switch" dictate status
own
```

Expected: the helper is running. If voice mode has not started, status says `none answers (dictation
starts its own at the first press: ...)`, and `own` shows `dictate_stt.py`, port 22022, and `stt_starting` and
`native_stt_ready` with times after the restart. Do not dictate for 11 minutes, then run `own` again.
Expected: no process, no port, and `native_stt: stt_released` in the log.
The next steps work without your own speech server. Voice mode starts it when you next use it.

44. Login Items. In System Settings > General > Login Items, find the background entry and write down
its name. Switch it off. Then:

```bash
"$R/voicemode-switch" dictate off
"$R/voicemode-switch" dictate on
```

Write down the message. We expect "did not start" with a hint to Login Items, but do not know it.
Switch the entry on again and run `again ""`. Expected: started.

45. Only if Remote Login is on: from another computer, over ssh, run `dictate off` and `dictate on`. Write
down the message. An error is expected. Then run `again ""` on the Mac itself.

46. A slow stop, and running without the window. For this **Terminal** needs Accessibility and Microphone,
because Terminal starts the helper here. Write down whether Terminal had them before. First stop
the normal helper and keep the setting on:

```bash
launchctl bootout "$A"; sleep 3
```

a. The slow stop. A stand-in for a speech server takes 10 seconds to end. After you start this, hold
the shortcut and keep holding it for 15 seconds.

```bash
export VOICEMODE_DICTATE_STT_URLS=http://127.0.0.1:9/v1
printf '%s\n' "echo '{\"stt\": 9}'" 'cat >/dev/null' 'sleep 10' > "$D/slow.sh"
export VOICEMODE_DICTATE_STT_COMMAND="[\"/bin/sh\",\"$D/slow.sh\"]"
"$R/.venv/bin/python" -m voice_mode.dictation --log "$D/slow.log" &
H=$!; sleep 12; kill -TERM $H; date; wait $H; date
unset VOICEMODE_DICTATE_STT_URLS VOICEMODE_DICTATE_STT_COMMAND
```

Expected: the box is gone at the first time shown. The second time is about 10 seconds later. Between
them there is no box left on the screen. `"$D/slow.log"` has `native_stt_ready`. This checks the
box, not the Mac's speech.

b. Without the PyObjC parts. It ends after 30 seconds. Dictate into TextEdit meanwhile. The first line gives this
helper its own speech server, as the sign-in entry does. It is for c too.

```bash
export VOICEMODE_DICTATE_STT_COMMAND="[\"$R/.venv/bin/python\",\"$R/scripts/dictate_stt.py\"]"
VOICEMODE_DICTATE_INSERT=type "$R/.venv/bin/python" -c 'import sys; from voice_mode import dictation; sys.modules["AppKit"] = None; sys.modules["Foundation"] = None; dictation.main(["--log", sys.argv[1]])' "$D/nobox.log" &
H=$!; sleep 30; kill -TERM $H; wait $H; cat "$D/nobox.log"
```

Expected: no box, the words are written, and the log has `box_failed ModuleNotFoundError`, then `ready`.

c. The box with the other event loop, which takes over if the Mac's own one fails. Dictate meanwhile.

```bash
"$R/.venv/bin/python" -c 'import sys; from voice_mode import dictation, dictation_box_macos as b; make = b.Box.__init__; b.Box.__init__ = lambda s: (make(s), setattr(s, "_carbon", b._carbon_step()))[0]; dictation.main(["--log", sys.argv[1]])' "$D/carbon.log" &
H=$!; sleep 30; kill -TERM $H; wait $H; cat "$D/carbon.log"
unset VOICEMODE_DICTATE_STT_COMMAND
```

Expected: the shortcut works and the box shows as before.

d. No model. The speech program gets an empty home folder, so it finds none. Dictate meanwhile.

```bash
export VOICEMODE_DICTATE_STT_URLS=http://127.0.0.1:9/v1
export VOICEMODE_DICTATE_STT_COMMAND="[\"/usr/bin/env\",\"HOME=$D/nohome\",\"$R/.venv/bin/python\",\"$R/scripts/dictate_stt.py\"]"
"$R/.venv/bin/python" -m voice_mode.dictation --log "$D/nomodel.log" &
H=$!; sleep 30; kill -TERM $H; wait $H; cat "$D/nomodel.log"
unset VOICEMODE_DICTATE_STT_URLS VOICEMODE_DICTATE_STT_COMMAND
```

Expected: the box says "No local speech recognition", nothing is written, and the log has `stt_unavailable`.

47. The log holds no words.

```bash
cp "$L" "$D/dictation.log"; tail -60 "$L"
```

Expected: only codes, times, lengths and counts. Look for a sentence you dictated: it must not be there.

Not checked here: what happens to the permissions when the Python version changes. Expect to allow
the new one again.

## I. Put everything back

48. Switch dictation off. This removes the sign-in entry and stops the helper, also one that step 46 started.

```bash
. "$HOME/dictation-check/names.sh"
unset VOICEMODE_DICTATE_STT_URLS VOICEMODE_DICTATE_STT_COMMAND
"$R/voicemode-switch" dictate off
launchctl print "$A" >/dev/null 2>&1 && echo "STILL LOADED"
pkill -f '[v]oice_mode(\.| import )dictation'
sleep 12
pgrep -fl '[v]oice_mode(\.| import )dictation'
pgrep -fl '[d]ictate_stt.py'
```

Expected: after the lines of `dictate off`, nothing more is printed. If "STILL LOADED" comes, run `launchctl bootout "$A"`.
If you stopped before step 3 was done, the `voicemode-switch` line says "no such file": that is fine.

49. Put your files back. Files that were not there before are removed.

```bash
each putback
rm -f "$V/dictation.sock"
each same
others | diff "$D/before/others.txt" - && echo "others as before"
```

Expected: only `as before` lines. `diff` also shows a change that you made yourself meanwhile. Your own voice needs
no restart and no `/mcp`. If you closed Claude Code for step 43, open it as usual.

50. Homebrew. This shows what is different from before.

```bash
brew list --versions | sort | diff "$D/before/brew.txt" -
```

Expected: nothing, then there is nothing to do. A name only on a `>` line is new. Remove all new ones with one
command, with their names in place of `NAME`:

`HOMEBREW_NO_AUTOREMOVE=1 brew uninstall NAME`

Keep the first word: without it Homebrew may also remove other packages that it thinks nobody needs. Do not
remove what you installed yourself meanwhile. A name on a `<`
and a `>` line was renewed: that cannot be turned back, and it stays.

51. Permissions, in System Settings > Privacy & Security. Compare with your list from step 2.

- Remove only what was not there before, with **-**: under Accessibility and Microphone the program from
  step 9, and Terminal if step 46 was the first time it got them. The same for Screen Recording if
  step 20 asked. Where there is no **-**, switch it off.
- Your push-to-talk may have an entry with the same name, for example python3.12. If you cannot tell the two
  apart, leave both. The check's program is deleted in step 53, so its entry then allows nothing.
- Do not use `tccutil reset`: it can take the permission from other programs too.

52. Set the appearance and the keyboard layout back.

53. Send the notes and the files in `~/dictation-check`, but **not** the folder `before`, and look at the
screenshots first. When steps 49 and 50 were fine, delete both folders:

```bash
rm -rf "$HOME/dictation-check-repo"
names | diff "$D/before/names.txt" -
```

Expected: no line with `dictation`, `voicemode.env` or `config`. Other lines are files your own voice made
meanwhile. If an empty folder is new (`~/.voicemode/pill` or `~/Library/LaunchAgents`), remove it with `rmdir`. Then:

```bash
rm -rf "$HOME/dictation-check"
```

What stays: packages in uv's download cache (`~/.cache/uv`), and renewed Homebrew packages if step 50 showed any.
Neither changes how your voice setup works.
