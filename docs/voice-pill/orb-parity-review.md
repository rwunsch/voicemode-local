# Orb and classic Pill parity

The acceptance criteria from [PR #8](https://github.com/rwunsch/voicemode-local/pull/8)
("the Orb keeps every function and lesson of the classic pill"), item by item, as built on
branch `feat/orb-parity` (2026-11-29). The automated guard is
`tests/pill_orb_parity.test.mjs`: it derives every classic control, phase and view-model field
from the code and fails when one has no Orb equivalent.

## Words: one name per meaning

| Item | Done | Test |
| --- | --- | --- |
| Panel buttons say **Close**, not Done | yes | `pill_orb_page.test.mjs` "the gear menu" |
| **Voice off**, not End voice, with Voice off's behaviour (no hiding); `end_voice` removed | yes | `test_voice_pill.py::test_end_voice_is_gone_and_does_nothing`, `pill_orb_model.test.mjs` "the Orb's stop is Voice off" |
| **Wake** / **Resume voice**, not Start voice | yes | `pill_orb_model.test.mjs` "left button follows the phase" |
| **Beeps**, not Feedback sounds | yes | `pill_orb_page.test.mjs` "the gear menu" (no old word in the Orb's markup) |
| **Pause** and one **Mute mic** / **Unmute mic**, the same words and command in the Orb and the classic panel (the classic Pause mic was renamed to it, 2026-11-29) | yes | `pill_orb_model.test.mjs` "one Mute", `pill_model.test.mjs` "the panel's mic button is the Orb's Mute", parity test |
| Existing words: Dock / Undock, Minimize to system tray | yes | `pill_orb_model.test.mjs` "Quit, Dock and the tray" |

## Functions that must stay reachable in the Orb

| Item | Where in the Orb | Test |
| --- | --- | --- |
| Done while listening (FELIX #2094) | strip, left button | parity test, `pill_orb_page.test.mjs` "Done and Voice off" |
| State text: Still listening, Not responding, Voice off: continuing in text | status line under the strip; the first two open the strip | `pill_orb_page.test.mjs` "still listening and not responding" |
| Session name, +N waiting, the queue | status line; Voice settings, Chats | `pill_orb_model.test.mjs` "queue, waiting count" |
| N interruptions today | Voice settings, under Interrupt by voice | same |
| Push-to-talk hint | Keyboard controls help | `pill_orb_page.test.mjs` "the gear menu" |
| Mute mic / Unmute mic (classic panel) | Mute mic / Unmute mic, the same control | parity test |
| Quit | gear, Quit pill (Windows and Mac); Windows tray menu too | `pill_orb_page.test.mjs` "the gear menu" |
| Language, voice, Preview, Interrupt by voice, Beeps | Voice settings | parity test |
| Appearance switch | Voice settings, Appearance: Orb / Classic | `pill_orb_page.test.mjs` "Appearance" |

## Lessons, each with a test

| Lesson | How | Test |
| --- | --- | --- |
| The 500 ms guard (v1.2.26) on every button whose meaning changes | `createGuard` on the left button, Mute and Voice off | `pill_orb_page.test.mjs` "the guard drops a click", "Mute"; `pill_orb_model.test.mjs` "the click guard" |
| A late Done or Voice off never hits the next session | the click carries the floor pid; `voice_pill.py` drops it if the floor moved | `test_voice_pill.py::test_a_late_voice_off_never_hits_the_next_session`, `::test_a_late_done_never_hits_the_next_session` |
| No late voice push by the page (#1901) | the pickers send only a value the page did not render itself, only with the panel open | `pill_orb_page.test.mjs` "no late voice push" |
| Holds still with OS animations off | reduced-motion rules stop the frames, the halo and the fades | `pill_orb_page.test.mjs` "animations off" (and headless Chrome, reduce, n=1) |
| Idle shows the art dimmed, not a grey disc | the still at 55 %, desaturated | `pill_orb_page.test.mjs` "idle" |
| Windows PowerShell 5.1 compiles the helper, warnings as errors | `-CompileOnly`; the `(ushort)` cast stays | `test_pill_windows_native_windows.py` (Windows), `test_orb_hosts.py` |

## Not the same in the Orb, by design

- The classic window's width-resize edges: the Orb's surfaces have fixed sizes.
- The classic mini, rail and tab forms: the Orb is docked at the edge instead.

## Still to check on real machines

Windows: the edges with DWM, the click-through corners, 125 % and 150 % scaling, a second
display, the classic look with the glass. Mac: Escape returning the keyboard, docking on a
second display, the switch between looks. Both: a spoken session.
