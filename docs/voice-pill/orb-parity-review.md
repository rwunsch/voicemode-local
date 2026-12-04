# Orb and classic Pill parity

This is the comparison for [PR #8](https://github.com/rwunsch/voicemode-local/pull/8#issuecomment-7242267972), before changing the approved Orb layout. “Missing” means a user of the Orb cannot reach the classic function today.

| Function | Orb today | Follow-up |
| --- | --- | --- |
| Finish the current recording with **Done** | Missing; the first action stays Pause while listening. | Use the same position for Pause, Done, Resume and Wake / Resume voice, depending on the phase. |
| **Voice off** | **End voice** stops the floor and hides the Pill. Classic keeps the Pill available when returning to text. The Orb already checks the target floor. | Use the classic label and behavior. Keep the floor check and the red destructive button. |
| Protection against clicks during a state change | Classic ignores a click for 500 ms after an action changes meaning. The Orb sends the action directly. | Protect the changing first action and any other control whose meaning changes. |
| State text | The text exists in the model but is hidden in the Orb, including **Still listening**, **Not responding** and **Voice off**. | Show a short state with the revealed controls. Keep the action and status accessible from the keyboard. |
| Active chat and queue | The active name, number waiting and ordered chat list are hidden. | Show them together behind the gear. |
| Interruption count | The switch exists, but the count is only shown in Classic. | Show the count beside the switch in Voice settings. |
| Push-to-talk shortcut | The native shortcut still works when enabled; the Orb's keyboard guide does not show it. | Show the platform's shortcut in the existing guide when available. |
| Quit | Windows can Quit via the tray, one step beyond the gear. The Mac Orb has no Quit route in the gear. | Make Quit discoverable while keeping Voice off separate. |
| Mute and recovery | Orb Mute controls only input. Classic now offers Unmute mic while muted, and the CLI/MCP can unmute without either window. Classic's older **Pause mic** pauses the turn. | Keep one input mute action in the Orb; document how to recover from either appearance. |
| Voice, language, preview, interrupt by voice and Beeps | The switches and pickers are present. The preview is unavailable during a turn. Beeps is labelled Feedback sounds. | Keep them in Voice settings. Verify language/voice selection and first-turn persistence with the real backend. |
| Docking and minimize | Orb docking restores the last edge and height; there is no need to expose the old rail and mini layouts in the Orb. | Verify dragging, multi-display behavior and keyboard focus on the native hosts. Agree on menu wording. |

Separate from function parity: use **Close** in panels (reserve **Done** for sending what was said); verify idle artwork and reduced motion; make Classic the release default while the Orb is opt-in. The Windows alpha edges still need a real WebView2 test with click-through areas and multiple display scales. The spoken Mac session remains an acceptance test.
