#!/usr/bin/env python3
"""Leave a listening heartbeat while the VoiceMode recorder listens (dictation standalone).

A step of its own, after patch_echo_in_chat: anchored on voice-mode 9.2.0 as the manifest
leaves tools/converse.py before this step. Each recorded chunk calls
voice_pill_state.listening_beat() (writes <base>/pill/listening.json = {"until": now + 2.0},
at most every 0.5 s); the recorder's own finally removes it. A dictation helper on Windows
reads the file when voice mode runs in WSL. Idempotent by MARKER; CRLF kept; on anchor drift it
writes nothing and exits 1.
"""
import sys
from pathlib import Path

MARKER = "voicemode-local listening beat"

EDITS = [
    ("a chunk arrived",
     "                        last_audio_time = time.monotonic()\n\n"
     "                        # Flatten for consistency\n",
     "                        last_audio_time = time.monotonic()\n"
     f"                        voice_pill_state.listening_beat()  # {MARKER}\n\n"
     "                        # Flatten for consistency\n"),
    ("the recorder ends",
     "    finally:\n        control_state.set_listening(False)\n",
     "    finally:\n        control_state.set_listening(False)\n"
     f"        voice_pill_state.listening_end()  # {MARKER}\n"),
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
