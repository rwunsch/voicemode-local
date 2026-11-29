#!/usr/bin/env python3
"""Patch voice_mode/simple_failover.py: make the hardcoded 30s TTS timeout configurable.

VOICEMODE_TTS_TIMEOUT, VOICEMODE_TTS_TIMEOUT_LOCAL; defaults unchanged. Verified against
voice-mode 8.12.0 and 9.2.0.

This script used to make two more edits, both retired 2026-11-29 for the move to voice-mode
9.2.0, which ships them upstream (docs/upstream/9.2.0-batches.md, B1):
1. no silent OpenAI voice swap: upstream #538 (simple_failover.py `_prepare_tts_endpoint`
   raises UnmappedProviderVoiceError unless VOICEMODE_TTS_VOICE_SUBSTITUTION is on);
2. a configurable STT timeout: upstream #552 (`_stt_timeout`, VOICEMODE_STT_TIMEOUT[_LOCAL]).

Usage: patch_simple_failover.py [<path-to-simple_failover.py>]
"""
import sys
from pathlib import Path


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    """Write UTF-8 in the file's own line endings."""
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


MARKER_TTS_TIMEOUT = "TTS TIMEOUT KNOB (voicemode-local)"

# Anchor: the helper goes immediately before the function that builds every TTS client.
TT_ANCHOR = "def _prepare_tts_endpoint(base_url, voice, model, clone_profile):\n"

TT_HELPER = '''# TTS TIMEOUT KNOB (voicemode-local): upstream builds every TTS client with a hardcoded
# 30s timeout, and local endpoints get no SDK retries. A local Kokoro under CPU load can
# need longer for one long sentence (Windows, 2026-11-13, n=1: 12.4s of audio took 40.9s),
# so the request times out and the turn is lost. Streaming is off while barge-in may
# listen, so the whole sentence is generated before playback starts.
# Defaults are unchanged (30s everywhere); a deployment opts in with:
#   VOICEMODE_TTS_TIMEOUT        seconds, all TTS endpoints (default 30)
#   VOICEMODE_TTS_TIMEOUT_LOCAL  seconds, local endpoints only (default: as above)
# A value that is not a number is logged and the default is used.
def _tts_timeout(base_url: str) -> float:
    import logging
    import os

    def _num(name: str, fallback: float) -> float:
        raw = os.getenv(name)
        if raw is None or not raw.strip():
            return fallback
        try:
            value = float(raw)
        except ValueError:
            value = -1.0
        if value <= 0:
            logging.getLogger("voicemode").warning(
                "%s=%r is not a positive number of seconds; using %ss", name, raw, fallback)
            return fallback
        return value

    default = _num("VOICEMODE_TTS_TIMEOUT", 30.0)
    if is_local_provider(base_url):
        return _num("VOICEMODE_TTS_TIMEOUT_LOCAL", default)
    return default


'''

TT_OLD = "        timeout=30.0,  # Reasonable timeout\n"
TT_NEW = "        timeout=_tts_timeout(base_url),  # voicemode-local: see _tts_timeout\n"


def apply_tts_timeout_knob(target: Path) -> int:
    """Make the TTS client's 30s timeout configurable."""
    src, crlf = _read(target)
    if MARKER_TTS_TIMEOUT in src:
        print(f"  already patched (tts timeout knob): {target}")
        return 0
    for name, marker in (("tts helper anchor", TT_ANCHOR), ("tts timeout literal", TT_OLD)):
        if src.count(marker) != 1:
            print(f"ANCHOR DRIFT: {name} matched {src.count(marker)} times "
                  f"(expected 1) in {target}. Upstream simple_failover.py "
                  f"changed -- update patch_simple_failover.py.", file=sys.stderr)
            return 1
    out = src.replace(TT_ANCHOR, TT_HELPER + TT_ANCHOR, 1).replace(TT_OLD, TT_NEW, 1)
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (tts timeout knob): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
    else:
        import voice_mode
        target = Path(voice_mode.__file__).parent / "simple_failover.py"
    sys.exit(apply_tts_timeout_knob(target))
