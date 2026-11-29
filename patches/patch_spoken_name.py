#!/usr/bin/env python3
"""Say a voice session's name before its message when another session spoke last (per chat).

Robert, 2026-11-29 (docs/voice-pill/per-chat-interface.md): a session's name is spoken at the
start of its first spoken turn, and again whenever a different session spoke the previous turn.
voice_pill_state.name_prefix decides ("<name>: " or ""), from <base>/pill/last_speaker.json,
which every voice server shares; mark_spoken records the speaker after a spoken turn.

The seam
========
converse speaks through two module functions: text_to_speech_with_failover (a message, its
replay, and push-to-talk's cuttable call, which looks it up by name at call time) and
synthesize_turn_with_failover (the turns[] pipeline). Both are rebound, right after their
definitions, to wrappers that put the name before the text sent to TTS: one request, in the
turn's own voice, no extra round trip and no gap. Only the wrapper's argument changes: the
caller's ``message`` variable, which converse passes to the exchanges log (log_tts), the
statistics and the transcription, stays as it was, so the name is never stored as something
the assistant said. With VOICEMODE_SAVE_CONVERSATION_TEXT=false the event log keeps only the
length (now including the name) and the exchanges log nothing, as before. With per chat off
(VOICEMODE_VOICE_PER_CHAT=false) name_prefix is "" and mark_spoken writes nothing.

Needs patch_voice_pill.py first (converse imports voice_pill_state there). Anchors verified
against voice-mode 9.2.0 (2026-11-29). Idempotent; fails loudly on drift; keeps line endings.

Usage: patch_spoken_name.py <path-to-converse.py>
"""
import sys
from pathlib import Path

MARKER = "voicemode-local spoken name"
PILL_IMPORT = "from voice_mode import voice_pill_state  # voicemode-local voice pill\n"
DEFS = ("\nasync def text_to_speech_with_failover(\n", "\nasync def synthesize_turn_with_failover(\n")
ANCHOR = ("\n\n\n# ---------------------------------------------------------------------------\n"
          "# VM-1772: multi-utterance turns[] support (speak-only, P1)\n")
BLOCK = f'''# {MARKER}: the session's name before its message on its first spoken turn and
# whenever another session spoke last (voice_pill_state.name_prefix), in the same request and
# voice. Only the text sent to TTS changes; the caller's message, which the exchanges log
# stores, stays as it was. Per chat off (VOICEMODE_VOICE_PER_CHAT=false): nothing changes.
def _vml_named(message):
    try:
        if isinstance(message, str) and message.strip():
            return voice_pill_state.name_prefix(os.getpid()) + message
    except Exception:
        logger.warning("spoken name: could not read the session's name", exc_info=True)
    return message


def _vml_spoke(message, result):
    try:
        if isinstance(message, str) and message.strip() and result and result[0]:
            voice_pill_state.mark_spoken(os.getpid())
    except Exception:
        logger.warning("spoken name: could not record the last speaker", exc_info=True)


_vml_tts_unnamed = text_to_speech_with_failover
_vml_synth_unnamed = synthesize_turn_with_failover


async def text_to_speech_with_failover(message, *args, **kwargs):
    """text_to_speech_with_failover, with the session's name first when it is due ({MARKER})."""
    result = await _vml_tts_unnamed(_vml_named(message), *args, **kwargs)
    _vml_spoke(message, result)
    return result


async def synthesize_turn_with_failover(message, *args, **kwargs):
    """synthesize_turn_with_failover, with the session's name first when it is due ({MARKER})."""
    result = await _vml_synth_unnamed(_vml_named(message), *args, **kwargs)
    _vml_spoke(message, result)
    return result'''


def _read(target: Path):
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched: {target}")
        return 0
    checks = [("voice pill import", src.count(PILL_IMPORT)), ("turns[] section", src.count(ANCHOR))]
    checks += [(d.strip(), src.count(d)) for d in DEFS]
    for name, count in checks:
        if count != 1:
            print(f"ANCHOR DRIFT: '{name}' matched {count} times (expected 1) in {target}. "
                  "patch_voice_pill.py must run first; else update patches/patch_spoken_name.py.",
                  file=sys.stderr)
            return 1
    at = src.index(ANCHOR)
    if not all(src.index(d) < at for d in DEFS):
        print(f"ANCHOR DRIFT: the TTS functions are not above the turns[] section in {target}. "
              "Update patches/patch_spoken_name.py.", file=sys.stderr)
        return 1
    out = src[:at] + "\n\n\n" + BLOCK + src[at:]
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (spoken name): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: patch_spoken_name.py <path-to-converse.py>", file=sys.stderr)
        sys.exit(2)
    sys.exit(apply(Path(sys.argv[1])))
