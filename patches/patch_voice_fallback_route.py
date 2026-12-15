#!/usr/bin/env python3
"""Patch voice_mode: the voice-fallback stand-in is sent to local servers only (simple_failover.py).

_resolve_tts_endpoints is wrapped: while voice_fallback.with_fallback sends a stand-in voice,
the failover tries local servers only, none that timed out or refused this turn
(voice_fallback.restrict_endpoints; never the cloud, where with
VOICEMODE_TTS_VOICE_SUBSTITUTION on OpenAI would speak any voice). Every other request gets
the endpoints unchanged. simple_tts_failover looks _resolve_tts_endpoints up when it runs, so
the module-level rebinding reaches every caller in the file.

A separate step since 2026-12-15 (change control, tests/test_apply_py.py): it was first written
into patch_voice_fallback.py's wrapper, which changed that existing step's output. The block is
inserted just before patch_voice_fallback.py's wrapper rebinds simple_tts_failover, so this
step runs right after that one (manifest.json and manifest.windows.json).

Needs patch_voice_fallback.py applied first (its wrapper is the anchor) and voice_fallback.py
copied into the package. Idempotent (marker); on drift prints ANCHOR DRIFT, exits 1 and leaves
the file untouched. Keeps CRLF. Anchors verified against voice-mode 9.2.0.

Usage: patch_voice_fallback_route.py <path to simple_failover.py>
"""
import sys
from pathlib import Path

MARKER = "VOICE FALLBACK ROUTE (voicemode-local)"
# Upstream's resolver, and patch_voice_fallback.py's wrapper (the insertion point).
ANCHORS = ("def _resolve_tts_endpoints(", "_vml_simple_tts_failover_one_voice = simple_tts_failover\n")
INSERT_BEFORE = ANCHORS[1]
BLOCK = f'''_vml_resolve_tts_endpoints_unrestricted = _resolve_tts_endpoints


def _resolve_tts_endpoints(*args, **kwargs):
    # {MARKER}: while a stand-in is sent, local servers only, none that timed out
    # or refused this turn (voice_fallback.restrict_endpoints). Any other request: unchanged.
    resolved = _vml_resolve_tts_endpoints_unrestricted(*args, **kwargs)
    from .voice_fallback import restrict_endpoints
    return (restrict_endpoints(resolved[0], is_local_provider),) + tuple(resolved[1:])


'''


def apply(target: Path) -> int:
    raw = target.read_bytes()
    crlf = b"\r\n" in raw
    src = raw.decode("utf-8").replace("\r\n", "\n")
    if MARKER in src:
        print(f"  already patched (voice fallback route): {target}")
        return 0
    for anchor in ANCHORS:
        if src.count(anchor) != 1:
            print(f"ANCHOR DRIFT: {anchor.strip()!r} matched {src.count(anchor)} times (expected 1) "
                  f"in {target}. patch_voice_fallback.py must run first; otherwise upstream "
                  f"changed -- update patch_voice_fallback_route.py.", file=sys.stderr)
            return 1
    out = src.replace(INSERT_BEFORE, BLOCK + INSERT_BEFORE)
    compile(out, str(target), "exec")
    target.write_bytes((out.replace("\n", "\r\n") if crlf else out).encode("utf-8"))
    print(f"  patched (voice fallback route): {target}")
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = Path(argv[1])
    if target.name != "simple_failover.py":
        print(f"ERROR: patch_voice_fallback_route.py patches simple_failover.py, not {target.name}",
              file=sys.stderr)
        return 2
    return apply(target)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
