# Dictation on a Mac: the check

Nothing of dictation has run on a Mac yet. This list finds out what works. Go from top to bottom.
Write down for each number: **ok**, or what happened instead. A failed step is a useful result: note
it and go on, unless the step says stop.

You need:
- An Apple silicon Mac where voicemode-local already works, with Homebrew.
- The branch `merge/dictation-v1.4.4`. If `git fetch` does not find it, ask the person who sent you
  this list.
- Your own login on the Mac's screen, not only ssh.
- If you have them: a second screen, an iPhone or iPad with the same Apple account, a German keyboard
  layout. Skip those steps otherwise and write "skipped".

Good to know:
- "Dictate" means: click into a text field, hold **Ctrl+Shift+Space**, say a sentence, let go.
- Say only harmless sentences. The log holds no words, but the texts you dictate into may be kept.
- The clipboard is emptied and changed in this check. Save anything you need from it first.
- Use one Terminal window for all commands. If you open a new one, run step 1 again.

## A. Prepare

1. Set the names used below. Change the first line if your folder is another one.

```bash
R="$HOME/git/voicemode-local"
D="$HOME/dictation-check"
L="$HOME/.voicemode/logs/dictation.log"
A="gui/$(id -u)/com.voicemode-local.dictation"
mkdir -p "$D"
```

2. Keep what is there now. Run this only once.

```bash
git -C "$R" status --short
git -C "$R" rev-parse --abbrev-ref HEAD | tee "$D/old-branch"
git -C "$R" rev-parse HEAD | tee "$D/old-commit"
mkdir -p "$HOME/.voicemode" && touch "$HOME/.voicemode/voicemode.env"
cp -p "$HOME/.voicemode/voicemode.env" "$D/before.env"
sw_vers | tee "$D/macos.txt"
```

Expected: the first command prints no changed files (lines with `M`). Otherwise stop and save them.

3. Get the branch and install it.

```bash
git -C "$R" fetch origin
git -C "$R" checkout merge/dictation-v1.4.4
git -C "$R" log -1 --oneline
"$R/install-mac.sh" --yes
```

Expected: it ends with "Installation finished". Write down the commit. Stop if it fails.

4. Keep the settings as they are after the install, and make a helper command. `again` restarts
dictation with these settings plus one line you give it.

```bash
cp -p "$HOME/.voicemode/voicemode.env" "$D/base.env"
again() {
  "$R/voicemode-switch" dictate off
  cp "$D/base.env" "$HOME/.voicemode/voicemode.env"
  printf '\n%s\n' "$1" >> "$HOME/.voicemode/voicemode.env"
  "$R/voicemode-switch" dictate on
  sleep 3
}
```

In a new Terminal window, run step 1 and the `again() {...}` part of this step, not the `cp` before it.

5. Check the parts that dictation needs.

```bash
"$R/voicemode-switch" ensure
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:2022/health
"$R/.venv/bin/python" -c 'import AppKit, Quartz, objc; print(objc.__version__)'
```

Expected: `200`, then a version number.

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

Expected: `off`, `sign-in entry: no`, `helper: not running`, `speech server: http://127.0.0.1:2022/v1`.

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
same N as `pid = N`. The log ends with `ready key=Ctrl+Shift+Space insert=paste`. Your front window
stayed in front. macOS may tell you about a new background item: that is normal.

10. Without the permission. Open TextEdit with an empty document and dictate.

Expected: the box says "Not written: allow Accessibility for python3.12" (or another program name)
for about 3 seconds, complete and readable. Nothing is written. The log line has
`result=not_allowed`. Write down the name.
If words are written instead, the permission was there already: write that down.

11. Allow it: System Settings > Privacy & Security > Accessibility.

- Is the program from step 9 in the list already? If not, press **+**. In the file window press
  Cmd+Shift+G and paste the path from step 9.
- Write down: did **+** take the file, which name does the list show, and did you have to allow
  another program (for example Terminal)?

12. Dictate into TextEdit again. The microphone question may come now.

- Write down whether macOS asked for the microphone, and for which program.
- Allow it and dictate again.
- Did it work without a restart? If not: `dictate off`, `dictate on`, and try again.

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

Expected: the box is there as fast as before and the first word is not lost. Note any delay.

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

36. Microphone muted.

```bash
"$R/voicemode-switch" mute on
```

Press the shortcut. Expected: "Microphone is paused", nothing is written. Then:

```bash
"$R/voicemode-switch" mute off
```

Dictate. Expected: it works again.

37. Voice is listening. This works without the control channel; write down whether it is on.

```bash
"$R/voicemode-switch" pill status
```

In Claude Code reconnect voicemode with `/mcp`, and start a voice conversation. While it **listens** to you, press the dictation shortcut. Expected: "Voice is
listening", nothing is written. While it **speaks**, dictate. Expected: dictation works. End the
conversation.

38. Dictation's own speech server. The helper is told to use a port where nothing answers, so it must
start its own. Make a command that shows it:

```bash
own() { pgrep -fl dictate_stt.py; lsof -nP -iTCP:22022-22041 -sTCP:LISTEN; grep native_stt "$L" | tail -4; }
again VOICEMODE_DICTATE_STT_URLS=http://127.0.0.1:9/v1
"$R/voicemode-switch" dictate status
own
```

Expected: `again` says "No speech server answers now. Dictation starts its own at the first press" and
names whisper.cpp with its path. Status says
`speech server: none answers (dictation starts its own at the first press)`. `own` shows no process
and no port.

a. Dictate a sentence of about 5 seconds, then run `own`. Expected: the box says "Listening" at once,
and the words are written. `own` shows `dictate_stt.py`, a `whisper-server` on `127.0.0.1:22022` (not
`*:22022`), and the log lines `stt_starting` and `native_stt_ready`. Write down the two times: the
difference is the start. If the box says "Speech recognition did not answer", dictate again.

b. Voice mode's server starts beside it:

```bash
"$R/voicemode-switch" stop
"$R/voicemode-switch" ensure
sleep 10; lsof -nP -iTCP:2022 -sTCP:LISTEN; own
```

Expected: one `whisper-server` on port 2022 and still one on 22022.

c. Released. Do not dictate for 11 minutes, then run `own`. Expected: no process, no port, and the log
ends with `native_stt_idle_release` and `native_stt: stt_released`. Dictate once more. Expected: it
starts again and the words are written.

d. Released with the helper:

```bash
"$R/voicemode-switch" dictate off; own
```

Expected: no process and no port.

e. No model. This changes the config for a moment and puts it back.

```bash
C="$HOME/.voicemode-local/config"; cp -p "$C" "$D/config"
printf 'STT_ENGINE=docker\nWHISPER_CPP_MODEL=/nonexistent.bin\n' >> "$C"
again VOICEMODE_DICTATE_STT_URLS=http://127.0.0.1:9/v1
```

Expected: `again` says "dictation cannot start one" and names the missing model. Dictate. Expected:
"No local speech recognition". Then:

```bash
cp -p "$D/config" "$C"
again ""
```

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
cp "$D/base.env" "$HOME/.voicemode/voicemode.env"
printf '\nVOICEMODE_DICTATE=off\n' >> "$HOME/.voicemode/voicemode.env"
launchctl kickstart "$A"; sleep 3
tail -1 "$L"
"$R/voicemode-switch" dictate status
```

Expected: `dictation: switched_off, exiting`, and status says `off` and `helper: not running`. Then run
`again ""`.

43. **Restart the Mac** (not only sign out) and sign in. Do not open Terminal or Claude Code first.
Dictate into TextEdit.

Expected: the box comes up, with no new permission question, and the words are written: dictation has
started its own speech server. The first time after a restart it may be slow. If the box says "Speech
recognition did not answer", dictate again and write down how often it took. "No local speech
recognition" is a fault.

Then open Terminal, run step 1, the `again` part of step 4 and the `own() {...}` line of step 38, and:

```bash
"$R/voicemode-switch" dictate status
own
```

Expected: the helper is running. If voice mode has not started, status says `none answers (dictation
starts its own at the first press)`, and `own` shows `dictate_stt.py`, port 22022, and `stt_starting` and
`native_stt_ready` with times after the restart. Do not dictate for 11 minutes, then run `own` again.
Expected: no process, no port, and `native_stt: stt_released` in the log. Then run
`"$R/voicemode-switch" ensure` for the next steps.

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

b. Without the PyObjC parts. It ends after 30 seconds. Dictate into TextEdit meanwhile.

```bash
VOICEMODE_DICTATE_INSERT=type "$R/.venv/bin/python" -c 'import sys; from voice_mode import dictation; sys.modules["AppKit"] = None; sys.modules["Foundation"] = None; dictation.main(["--log", sys.argv[1]])' "$D/nobox.log" &
H=$!; sleep 30; kill -TERM $H; wait $H; cat "$D/nobox.log"
```

Expected: no box, the words are written, and the log has `box_failed ModuleNotFoundError`, then `ready`.

c. The box with the other event loop, which takes over if the Mac's own one fails. Dictate meanwhile.

```bash
"$R/.venv/bin/python" -c 'import sys; from voice_mode import dictation, dictation_box_macos as b; make = b.Box.__init__; b.Box.__init__ = lambda s: (make(s), setattr(s, "_carbon", b._carbon_step()))[0]; dictation.main(["--log", sys.argv[1]])' "$D/carbon.log" &
H=$!; sleep 30; kill -TERM $H; wait $H; cat "$D/carbon.log"
```

Expected: the shortcut works and the box shows as before.

47. The log holds no words.

```bash
cp "$L" "$D/dictation.log"; tail -60 "$L"
```

Expected: only codes, times, lengths and counts. Look for a sentence you dictated: it must not be there.

Not checked here: what happens to the permissions when the Python version changes. Expect to allow
the new one again.

## I. Undo everything

48. Switch dictation off. This removes the sign-in entry and stops the helper.

```bash
"$R/voicemode-switch" dictate off
"$R/voicemode-switch" mute off
ls "$HOME/Library/LaunchAgents" | grep voicemode-local.dictation
pgrep -fl voice_mode.dictation
```

Expected: the last two commands print nothing.

49. Put the old version back.

```bash
O="$(cat "$D/old-branch")"; [ "$O" != HEAD ] || O="$(cat "$D/old-commit")"
git -C "$R" checkout "$O"
git -C "$R" rev-parse HEAD; cat "$D/old-commit"
"$R/install-mac.sh" --yes
```

Expected: both commits are the same, and the install ends without an error.

50. Put your settings back, after the install.

```bash
cp -p "$D/before.env" "$HOME/.voicemode/voicemode.env"
rm -f "$HOME/.voicemode/dictation.lock" "$L"
```

In Claude Code, reconnect voicemode with `/mcp`.

51. Permissions, in System Settings > Privacy & Security: remove the program from step 9 under
Accessibility with **-**, and switch it off under Microphone. Do the same for Terminal if step 46 was
the first time it got them, and for Screen Recording if step 20 asked. Do not use `tccutil reset`
without a program name: it resets the permission for every program.

52. Set the appearance and the keyboard layout back.

53. Send the notes and the files in `~/dictation-check` (look at the screenshots first; leave out
`before.env` and `base.env`, which may hold keys). Then delete the folder:

```bash
rm -r "$D"
```

The PyObjC packages from step 3, if they were missing, stay in the project's `.venv`. They do no harm.
