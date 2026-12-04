# Spectrum 2 Orb Pill

The Orb starts docked at the screen edge and stays on top. The first appearance shows
the horizontal controls briefly. Then hover or explicit keyboard focus reveals
the controls, and the native window shrinks to the Orb when they fade. The compact,
strip and settings frames share the same screen anchor. Mute, Pause/Resume when
relevant, and the red Voice off action are on the strip. The Settings gear opens Voice settings,
docking, a keyboard guide and **Quit Pill**; a click outside dismisses the menu.
After undocking, drag the Orb itself to move it;
a click still acts on the conversation. Redock restores the last dock position.
To choose a new one, drag the floating Orb to the left or right screen edge
and drop it at the desired height. On Windows, the Settings menu also offers the system tray.
The classic appearance remains available
through the existing `VOICEMODE_PILL_APPEARANCE=classic` setting.

The row below the strip shows the current voice status and the chat name from VoiceMode's
session state. The chat name opens a separate chooser for registered VoiceMode
sessions and current queue entries. The **Voice-Chats** chooser stays available
when empty and explains how to connect a chat. A selection made during a turn is shown as
**Danach** and can be cancelled until the handoff starts. The chooser only calls a
chat **Aktiv** after VoiceMode confirms it has the channel. An idle chat needs
a supported session waker to take the channel; waiting chats can take it directly.

Automatic end-of-speech stays the default. **Jetzt senden** only appears when the
server supports the action and reports a long recording (`VOICEMODE_PILL_STILL_LISTENING_S`,
30 seconds by default). It sends that recording for transcription and keeps the conversation
going. It is disabled once sent. Classic retains its existing Done control.

The Orb uses fixed artwork and softened color layers from the approved 18
November exports, including the light blue cloud for listening. Asset
preparation crops the original art to transparent circles for the 48 pt
surface, leaving out the mockup chrome and demo halo. The blue artwork comes
from the approved preview, whose cloud renderer is based
on [orb-ui's MIT-licensed Cloud theme](https://github.com/exprmntl/orb-ui/blob/f3b96072c14b6f814f0edd20f5fd73063963d773/src/themes/cloud/CloudTheme.tsx).
The material turns clockwise inside the fixed circle while a voice session is
active, including between turns. A softer color layer drifts inside the face.
Both move with CSS transforms and opacity; the Pill does not swap image frames
at runtime. Voice Pause holds the current position. The blue listener and warm
speaker crossfade. The outer halo follows measured audio levels only. Reduced
motion keeps the face still.
The mute shade blends over the face and the blue listening state
does not appear while input is blocked.

To prepare the assets again, pass the approved still and FELIX PNG frame
directory to `scripts/build-pill-orb-art.py`, plus `--listening-frames` with the
original blue PNG frame directory. It requires Pillow at build time only.

Mute is stored per VoiceMode install. It does not Pause output or mute other apps.
The recorder waits without opening an input while muted, closes a recording if it
notices a mute, and discards any take that crossed a mute toggle before transcription.
The separate voice-interrupt detector also keeps its input closed while muted.
Mute survives closing the Pill and ending a session. The classic Pill offers
**Unmute mic** whenever mute is on. Without either window, use
`voicemode-switch mute status|on|off` or the `voice_mute` MCP tool. A damaged or
unreadable mute file keeps the microphone closed and is reported by `status`.
Ending voice hides the Pill for that floor until its next turn; it does not dismiss
an unrelated conversation if the active floor changed before the click arrived.

On macOS, `./install-mac.sh --yes --pill` sets up the local voice services and enables
the Pill. The real Orb appears when a voice session starts. `Preview voice` uses
the selected local voice between turns; it is disabled during an active turn.

Spectrum Web Components 1.12.6 run from a checked-in local bundle so no browser
network access or Node installation is needed at runtime. To regenerate the bundle
and its notices: `cd scripts/pill-spectrum && npm ci && npm run build`.
