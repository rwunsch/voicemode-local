# Spectrum 2 Orb Pill

The Orb starts docked at the screen edge and stays on top. The first appearance shows
the horizontal controls briefly. Then hover or explicit keyboard focus reveals
the controls, and the native window shrinks to the Orb when they fade. The compact,
strip and settings frames share the same screen anchor. Mute, Pause/Resume and
the red End voice action are on the strip. The Settings gear opens Voice settings,
docking and a keyboard guide; a click outside dismisses the menu.
After undocking, drag the Orb itself to move it;
a click still acts on the conversation. Redock restores the last dock position.
To choose a new one, drag the floating Orb to the left or right screen edge
and drop it at the desired height. On Windows, the Settings menu also offers the system tray.
The classic appearance remains available
through the existing `VOICEMODE_PILL_APPEARANCE=classic` setting.

The Orb uses the approved 18 November FELIX exports: the still and the recorded
motion frames. The asset preparation crops the Orb itself to transparent
circles and rescales the frames for the 40 pt surface. It does not retint the
art or include the underlying reference screenshot, mockup chrome or demo halo.
The pill draws its own outer halo from measured audio levels. The warm face
uses the approved still until a reply produces a measured signal, and stays
still when reduced motion is requested. The blue listener and warm speaker
crossfade. The mute shade blends over the face and the blue listening state
does not appear while input is blocked.

To prepare the assets again, pass the approved still and PNG frame directory
to `scripts/build-pill-orb-art.py`. It requires Pillow at build time only.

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
