# Spectrum 2 Orb Pill

The Orb starts docked at the screen edge and stays on top. The first appearance shows
the horizontal controls briefly. Then hover or explicit keyboard focus reveals
the controls, and the native window shrinks to the Orb when they fade. The compact,
strip and panel frames share the same screen anchor. The strip has the classic pill's
left button (Pause, Done, Resume, Wake, Resume voice), Mute mic, the red Voice off and
the gear, with the state in words under them. The gear opens Voice settings, Dock/Undock,
the system tray (Windows), Keyboard controls and Quit pill; a click outside dismisses the
menu. After undocking, drag the Orb itself to move it; a click still acts on the
conversation. Dock restores the last dock position. To choose a new one, drag the
floating Orb to the left or right edge of any display and drop it at the desired height.
The classic pill is the default look; the Orb is opt-in. Appearance: Orb / Classic in either
look's settings switches it, and `VOICEMODE_PILL_APPEARANCE` pins it (README, "The Orb and the classic pill").

The Orb uses the approved 18 November FELIX exports: the still and the recorded
motion frames. The asset preparation crops the Orb itself to transparent
circles and rescales the frames for the 40 pt surface. It does not retint the
art or include the underlying reference screenshot, mockup chrome or demo halo.
The pill draws its own outer halo from measured audio levels. The warm face
uses the approved still until a reply produces a measured signal, and stays
still when reduced motion is requested. The blue listener and warm speaker
crossfade. The mute shade blends over the face and the blue listening state
does not appear while input is blocked.

If the Orb speaks for 3 s (`ORB_LEVEL_SILENCE_S`) without a measured level, the pill
backend logs one warning per playback: the face then stays still for the whole reply.
The usual causes are `patch_voice_orb` not applied to the voice-mode install, or the
MCP server not restarted after `apply.sh`. The warning names the playback id only, no text.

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
Voice off works as in the classic pill: the turn ends, voice continues in text, and the
Pill stays shown. It names the session it was aimed at, so it does not end an unrelated
conversation if the floor changed before the click arrived.

On macOS, `./install-mac.sh --yes --pill` sets up the local voice services and enables
the Pill. The real Orb appears when a voice session starts. `Preview voice` uses
the selected local voice between turns; it is disabled during an active turn.

Spectrum Web Components 1.12.6 run from a checked-in local bundle so no browser
network access or Node installation is needed at runtime. To regenerate the bundle
and its notices: `cd scripts/pill-spectrum && npm ci && npm run build`.
