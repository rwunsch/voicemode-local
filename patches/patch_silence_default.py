#!/usr/bin/env python3
"""A pause of 1.2 s ends the turn by default, not 1.0 s (config.py; Robert, 2026-12-03).

VOICEMODE_SILENCE_THRESHOLD_MS unset now means 1200 (upstream: 1000). A set value and the
voice_sensitivity override still win; old behaviour via VOICEMODE_SILENCE_THRESHOLD_MS=1000.
The template written to a new voicemode.env names the same default (its line is a comment).

Idempotent (marker). On drift prints ANCHOR DRIFT, exits 1 and leaves the file untouched.
Keeps CRLF. Anchors verified against voice-mode 9.2.0.

Usage: patch_silence_default.py <path to config.py>
"""
import sys
from pathlib import Path

MARKER = "VML: SILENCE DEFAULT"
PAIRS = [
    ("# Silence threshold in milliseconds before stopping (default: 1000)\n"
     "# VOICEMODE_SILENCE_THRESHOLD_MS=1000\n",
     "# Silence threshold in milliseconds before stopping (default: 1200)\n"
     "# VOICEMODE_SILENCE_THRESHOLD_MS=1200\n"),
    ('SILENCE_THRESHOLD_MS = int(os.getenv("VOICEMODE_SILENCE_THRESHOLD_MS", "1000"))  '
     "# Stop after 1000ms (1 second) of silence\n",
     'SILENCE_THRESHOLD_MS = int(os.getenv("VOICEMODE_SILENCE_THRESHOLD_MS", "1200"))  '
     f"# {MARKER}: stop after 1200ms of silence\n"),
]


def apply(target):
    raw = target.read_bytes()
    ending = "\r\n" if b"\r\n" in raw else "\n"
    source = raw.decode("utf-8").replace("\r\n", "\n")
    if MARKER in source:
        return 0
    for old, _new in PAIRS:
        if source.count(old) != 1:
            print(f"[patch_silence_default] ANCHOR DRIFT in {target}: an anchor was found "
                  f"{source.count(old)} times, not 1: {old.splitlines()[0].strip()!r}", file=sys.stderr)
            return 1
    for old, new in PAIRS:
        source = source.replace(old, new)
    compile(source, str(target), "exec")
    target.write_bytes(source.replace("\n", ending).encode("utf-8"))
    print(f"  patched (silence default): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: patch_silence_default.py <path to config.py>", file=sys.stderr)
        sys.exit(2)
    sys.exit(apply(Path(sys.argv[1])))
