#!/usr/bin/env python3
"""The wait for buffered TTS playback has a time limit (2026-12-30).

``core.py::_wait_for_player_with_control`` loops on ``player.playback_complete``, which only
the output stream's callbacks set. A device that stops calling back hung converse for ever
and kept the voice floor. The logic is in voice_mode/audio_deadline.py (PlaybackLimit,
abandon); this script wires it in:

core.py
  - the wait ends after the audio's own length plus VOICEMODE_AUDIO_DEADLINE_S (default 10;
    0 = no limit, as before), not counting time paused or held. The player is then closed on
    a thread of its own, because the close can hang too, and one warning is logged.
  - the metrics carry ``playback_unfinished``. The request counts as answered, so it is not
    sent to another endpoint or voice; tts_chunks does not speak the remaining parts.
tools/converse.py
  - such a turn ends with a message, without listening, and releases the floor even with
    hold_conch=true.

The process is not marked wedged: the device may be back at the next call. If it is not, the
device refresh at the start of that converse has a deadline of its own (patch_audio_deadline).

Needs audio_deadline.py. Its anchors are upstream text the hold, barge and orb patches leave
alone. Idempotent; exits 1 without writing on drift; keeps CRLF.
Verified against voice-mode 9.2.0.

Usage: patch_playback_wait.py <voice_mode/core.py | tools/converse.py>
"""
import sys
from pathlib import Path

MARKER = "voicemode-local playback wait"

CORE = [
    ("wait loop start",
     "    while not player.playback_complete.is_set():\n"
     "        # VM-1739: skip_forward aborts the buffered player exactly like stop;\n",
     f"    # {MARKER}: at most the audio's own length plus a margin.\n"
     "    from . import audio_deadline as _vml_deadline\n"
     "    vml_limit = _vml_deadline.PlaybackLimit(getattr(player, \"vml_length_s\", None))\n"
     "    while not player.playback_complete.is_set():\n"
     "        # VM-1739: skip_forward aborts the buffered player exactly like stop;\n"),
    ("wait loop end",
     "            player.stop()\n"
     "            return True\n"
     "        await asyncio.sleep(_CONTROL_POLL_INTERVAL)\n",
     "            player.stop()\n"
     "            return True\n"
     "        if vml_limit.expired(counting=not (snap.is_paused or getattr(snap, \"is_holding\", False))):\n"
     "            player.vml_unfinished = True\n"
     "            logger.warning(\n"
     "                f\"TTS playback did not finish within {vml_limit.limit:.1f} s: the audio device \"\n"
     "                \"stopped responding; closing it and ending the turn\")\n"
     "            _vml_deadline.abandon(player)\n"
     "            return False\n"
     "        await asyncio.sleep(_CONTROL_POLL_INTERVAL)\n"),
    ("call site",
     "                        if await _wait_for_player_with_control(player):\n"
     "                            metrics['control_stopped'] = True\n",
     f"                        player.vml_length_s = len(samples_with_buffer) / audio.frame_rate  # {MARKER}\n"
     "                        if await _wait_for_player_with_control(player):\n"
     "                            metrics['control_stopped'] = True\n"
     "                        if getattr(player, \"vml_unfinished\", False):\n"
     "                            metrics['playback_unfinished'] = True\n"),
    ("success log",
     "                        logger.info(\"✓ TTS played successfully\")\n",
     "                        if not metrics.get('playback_unfinished'):\n"
     "                            logger.info(\"✓ TTS played successfully\")\n"),
]

CONVERSE = [
    ("turn end",
     "                # If speak-only mode, return success after TTS\n"
     "                if not wait_for_response:\n",
     f"                # {MARKER}: the device stopped before the reply was heard. End the turn\n"
     "                # here, and do not keep the floor for a turn that may have said nothing.\n"
     "                if tts_metrics and tts_metrics.get('playback_unfinished'):\n"
     "                    from .. import audio_deadline as _vml_deadline\n"
     "                    spoke_this_turn = False\n"
     "                    return _vml_deadline.UNFINISHED_MESSAGE\n"
     "\n"
     "                # If speak-only mode, return success after TTS\n"
     "                if not wait_for_response:\n"),
]

TARGETS = {"core.py": CORE, "converse.py": CONVERSE}


def apply(target: Path) -> int:
    raw = target.read_bytes().decode("utf-8")
    if MARKER in raw:
        print(f"  already patched (playback wait): {target}")
        return 0
    src = raw.replace("\r\n", "\n")
    for name, old, new in TARGETS[target.name]:
        if src.count(old) != 1:
            print(f"ANCHOR DRIFT: '{name}' matched {src.count(old)} times (expected 1) in {target}. "
                  "Update patches/patch_playback_wait.py.", file=sys.stderr)
            return 1
        src = src.replace(old, new)
    compile(src, str(target), "exec")
    target.write_bytes((src.replace("\n", "\r\n") if "\r\n" in raw else src).encode("utf-8"))
    print(f"  patched (playback wait): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or Path(sys.argv[1]).name not in TARGETS:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        sys.exit(2)
    sys.exit(apply(Path(sys.argv[1])))
