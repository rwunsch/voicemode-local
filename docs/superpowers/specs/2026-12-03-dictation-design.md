# Dictation into any text box: design (approved by Robert, 2026-12-03)

## Why
Speak instead of type, in FELIX or any other app, without a separate tool. Two throwaway tests
worked on 2026-12-03: Windows laptop (n=8 dictations in the live-words test) and Mac (n=2, reported by FELIX-MAC).

## What the user sees (decided by Robert)
1. Hold the dictation shortcut: "Listening" appears. Where, see the table.
2. While speaking: the words appear.

   | Pill or Orb | Words appear |
   |---|---|
   | Visible | Look A: the Pill grows in place; the Orb gets a bubble beside it |
   | Minimized (tray, Mac menu bar) or quit | Look B: a box at the bottom of the screen; the Pill stays minimized (Robert, 2026-12-03) |
   | Slid out of view, or the narrow strip at the edge | Look B (my call: the text does not fit there) |

3. Let go: "Writing", then the final text is typed where the cursor is.
4. The box disappears; the Pill or Orb is as it was before.
- Talk and dictation shortcuts are both configurable.

## Goals
- Windows (native) and Mac. Words recognised by the local speech server only. Any language it knows.
- Works with no voice chat running, as long as the voice services are up.
- Too little sound: nothing is typed and "Nothing heard" is shown.

## Non-goals (for now)
Correcting text by AI, a word list, a history, press-to-start, typing phrase by phrase, Linux desktop,
Claude Code in WSL (needs a Windows-side helper; a later step).

## Anti-goals
- No audio or words on disk or in logs, also not between the helper and the Pill. No cloud speech.
- No watching of other keys: only the registered shortcut is delivered by the system.
- Never takes the keyboard away from the app the user is in.

## Approaches
| | Trade-off |
|---|---|
| **A. A small helper in voicemode, words shown in the Pill (picked)** | one look and one set of settings; needs a connection between helper and Pill |
| B. A separate program with its own window (as in the tests) | quickest; a second look to maintain, not part of the Pill or Orb |
| C. Ask users to install Handy | nothing to build; second tool and model, no Pill |

## How (my calls, unless marked)
- **Helper**: one Python process beside the voice services, started by the supervisor. Windows
  RegisterHotKey, Mac RegisterEventHotKey; SendInput / CGEvent to type. The typed text does not use the clipboard.
- **Live words**: the recording so far is recognised again while speaking, at most one request at a time.
- **To the Pill**: over a local connection with a secret token, kept in memory only.
- **Settings**: `VOICEMODE_DICTATE=off|on`, `VOICEMODE_DICTATE_KEY`, `VOICEMODE_PTT_KEY`
  (`modifier+...+key`; exact match). An invalid or taken shortcut is named in the Pill and `status`.
  Changing a shortcut needs a helper restart. The old Mac modifier setting keeps working.
- **Default off** in voicemode; FELIX switches it on.
- **Voice chat listening**: dictation does not start and shows "Voice is listening". A spoken reply is not stopped.
- **The muted Pill microphone** also blocks dictation and says so.
- **Longest dictation**: 60 seconds, then it writes what it has.
- **Mac permissions**: Microphone and Accessibility; the Pill says which one is missing.
- **Password fields**: the text goes where the cursor is; the system may refuse. We do not work around it.

## Order
1. Windows with the Pill. 2. Mac with the Pill. 3. The Orb bubble, in the Orb release. After v1.3.0 and the log fix.

## Unknown, to test while building
- Windows Defender's reaction (not active on the test laptop).
- Which program the Mac gives the two permissions to when FELIX starts the helper.
- Apps running as administrator on Windows: typing into them is expected to fail.
- Load of live words on a slow computer. If updates get slow, only the final text is shown.

## Default shortcuts (decided by Robert, 2026-12-03)
Windows `ctrl+alt+space`, Mac `ctrl+alt+space` (alt = Option). Handy on Robert's laptop uses left Ctrl+Alt+Space;
Robert changes it there. A shortcut another program has registered is reported, never taken over.
