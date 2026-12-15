#!/usr/bin/env python3
"""Gate the existing VoiceMode recorder on the user's persistent input-only mute.

A step of its own (not an edit of patch_voice_pill.py, whose output is byte-identical to the
baseline). Anchored on voice-mode 9.2.0 as the manifest leaves tools/converse.py before this
step: it runs after patch_local_voice_discovery, on top of every earlier step's text.
Idempotent by MARKER; on anchor drift it writes nothing and exits 1.

A muted listen gives up the voice floor (Robert, 2026-11-29): converse hands its turn's Conch to
voice_pill_state.set_turn_conch; wait_for_mic releases it while the listen waits only because of
mute and takes it back through upstream's queue before listening. A mute past upstream's pause
bound (VOICEMODE_CONTROL_PAUSE_TIMEOUT), a floor that does not come back within
VOICEMODE_CONCH_TIMEOUT, or the pill's Voice off (its stop file: the muted wait holds no conch, so
the pill cannot use the control socket; Talos on FELIX #2219) ends the turn as a control stop with
mute_stop_note()'s note.
"""
import sys
from pathlib import Path

MARKER = "voicemode-local mic mute"
WAIT = "    await voice_pill_state.wait_while_paused(until=lambda: control_state.snapshot().is_stopped)\n"
STOP = '        return ListenResult(outcome="stopped", control=control_state.snapshot(), timings=timings)\n'

EDITS = [
    ("stop result explains persistent mute",
     '    result = f"[control: stop] {detail}"\n',
     '    result = f"[control: stop] {detail}"\n'
     '    _vml_mute_note = voice_pill_state.mute_stop_note()  # muted, or the floor did not come back\n'
     '    if _vml_mute_note:\n'
     '        result += " | " + _vml_mute_note\n'),
    ("this turn's conch, for a muted listen to give up",
     "        voice_via=voice_via,\n"
     "    )\n"
     "    # VM-1967: set when this call commits to the blocking poll loop (below),\n",
     "        voice_via=voice_via,\n"
     "    )\n"
     f"    voice_pill_state.set_turn_conch(conch)  # {MARKER}: a muted listen gives up this floor\n"
     "    # VM-1967: set when this call commits to the blocking poll loop (below),\n"),
    ("fixed recording entry",
     '    """Record audio from microphone"""\n',
     '    """Record audio from microphone"""\n'
     f"    if voice_pill_state.mic_muted():  # {MARKER}\n"
     "        _voice_pill_discard.set()\n"
     "        return np.array([], dtype=np.int16)\n"),
    ("fixed recording poll",
     "        while sd.get_stream().active:\n"
     "            if voice_pill_state.is_paused():\n",
     "        while sd.get_stream().active:\n"
     "            if voice_pill_state.mic_muted():\n"
     '                logger.info("Recording discarded: microphone muted in the voice pill")\n'
     "                sd.stop()\n"
     "                _voice_pill_discard.set()\n"
     "                return np.array([])\n"
     "            if voice_pill_state.is_paused():\n"),
    ("VAD recording entry",
     "    _voice_pill_discard.clear()\n    control_state.set_listening(True)\n",
     "    _voice_pill_discard.clear()\n"
     "    if voice_pill_state.mic_muted():\n"
     "        _voice_pill_discard.set()\n"
     "        return np.array([], dtype=np.int16), False\n"
     "    control_state.set_listening(True)\n"),
    ("VAD recording poll",
     '                    if voice_pill_state.is_paused():\n'
     '                        logger.info("Recording ended by Pause -- discarding it")\n',
     '                    if voice_pill_state.mic_muted():\n'
     '                        logger.info("Recording discarded: microphone muted in the voice pill")\n'
     '                        if "_vml_ts" in locals():\n'
     '                            _vml_ts.end("pause")\n'
     '                        _voice_pill_discard.set()\n'
     '                        break\n'
     '                    if voice_pill_state.is_paused():\n'
     '                        logger.info("Recording ended by Pause -- discarding it")\n'),
    ("listen start",
     "    # voicemode-local voice pill: Pause keeps the mic closed. A stop during the wait ends this.\n"
     + WAIT + "    if control_state.snapshot().is_stopped:\n" + STOP,
     "    # Input mute must not pause the speaker. Stop can still leave this wait. While muted the\n"
     "    # voice floor goes to the other sessions and comes back before listening; a mute past\n"
     "    # upstream's pause bound, or a floor that does not come back, ends the turn (stop).\n"
     "    if await voice_pill_state.wait_for_mic(until=lambda: control_state.snapshot().is_stopped) in (\n"
     '            "timeout", "no_floor", "voice_off"):\n'
     '        control_state.request_stop(message="voicemode-local mic mute")\n'
     "    if control_state.snapshot().is_stopped:\n" + STOP +
     "    capture_mute_state = voice_pill_state.mic_mute_state()\n"),
    ("discard mute transitions with the existing relisten",
     "    if _voice_pill_discard.is_set() or voice_pill_state.is_paused():\n",
     "    if (_voice_pill_discard.is_set() or voice_pill_state.is_paused() or "
     "capture_mute_state != voice_pill_state.mic_mute_state() or capture_mute_state[0]):\n"),
    ("discard on a mute during the finished cue",
     "    if len(audio_data) == 0:\n"
     "        # VM-1754: under skip_forward",
     "    if capture_mute_state != voice_pill_state.mic_mute_state():\n"
     "        return await listen_and_transcribe(\n"
     "            control_state, listen_duration_max=listen_duration_max,\n"
     "            listen_duration_min=listen_duration_min, disable_silence_detection=disable_silence_detection,\n"
     "            vad_aggressiveness=vad_aggressiveness, chime_enabled=chime_enabled,\n"
     "            chime_leading_silence=chime_leading_silence, chime_trailing_silence=chime_trailing_silence,\n"
     "            transport=transport, event_logger=event_logger, pre_listen_pause=pre_listen_pause)\n"
     "\n"
     "    if len(audio_data) == 0:\n"
     "        # VM-1754: under skip_forward"),
]


def apply(target):
    source = target.read_bytes().decode("utf-8")
    if MARKER in source:
        print(f"  already patched: {target}")
        return 0
    newline = "\r\n" if "\r\n" in source else "\n"
    text = source.replace("\r\n", "\n")
    for label, old, new in EDITS:
        count = text.count(old)
        if count != 1:
            print(f"ANCHOR DRIFT (mic mute): {label!r} matched {count} times (expected 1) in {target}. "
                  "No changes written.", file=sys.stderr)
            return 1
        text = text.replace(old, new, 1)
    target.write_bytes(text.replace("\n", newline).encode("utf-8"))
    print(f"  patched (mic mute): {target}")
    return 0


if __name__ == "__main__":
    sys.exit(apply(Path(sys.argv[1])))
