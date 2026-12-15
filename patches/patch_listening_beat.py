#!/usr/bin/env python3
"""Leave a listening heartbeat while the VoiceMode recorder listens (dictation standalone).

A step of its own, after patch_echo_in_chat: anchored on voice-mode 9.2.0 as the manifest
leaves tools/converse.py before this step. The outer recorder wrapper, right after
set_listening(True), starts a daemon thread (voice_pill_state.start_listening_beat) that writes
<base>/pill/listening.json = {"until": now + 2.0} every 0.5 s, so every recording path is covered:
the VAD loop and the fixed-length fallback. The wrapper's finally stops the thread and removes
the file. A dictation helper on Windows
reads the file when voice mode runs in WSL. Idempotent by MARKER; CRLF kept; on anchor drift it
writes nothing and exits 1.
"""
import sys
from pathlib import Path

MARKER = "voicemode-local listening beat"

EDITS = [
    ("the recorder starts listening",
     "    control_state.set_listening(True)\n    try:\n"
     "        return record_audio_with_silence_detection_inner(",
     "    control_state.set_listening(True)\n"
     f"    _vml_beat = voice_pill_state.start_listening_beat()  # {MARKER}\n"
     "    try:\n"
     "        return record_audio_with_silence_detection_inner("),
    ("the recorder ends",
     "    finally:\n        control_state.set_listening(False)\n",
     "    finally:\n        control_state.set_listening(False)\n"
     "        _vml_beat.stop()  # joins the beat thread, then removes the file\n"),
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
            print(f"ANCHOR DRIFT (listening beat): {label!r} matched {count} times (expected 1) in "
                  f"{target}. No changes written.", file=sys.stderr)
            return 1
        text = text.replace(old, new, 1)
    target.write_bytes(text.replace("\n", newline).encode("utf-8"))
    print(f"  patched (listening beat): {target}")
    return 0


if __name__ == "__main__":
    sys.exit(apply(Path(sys.argv[1])))
