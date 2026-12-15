#!/usr/bin/env python3
"""Patch voice_mode: an uninstalled voice is spoken with an installed one (voice_fallback.py).

simple_failover.py: simple_tts_failover and simple_tts_synthesize (whatever they are by then,
tts_chunks' wrapper included) are wrapped at the end of the file by voice_fallback.with_fallback:
when every local endpoint rejected the voice as unknown, the request is sent once more with an
installed voice of the same language; since 2026-12-15 also when a local server failed (down,
5xx, timeout: voice_fallback.local_failure). Any other failure returns today's result.
_resolve_tts_endpoints is wrapped too: while the stand-in is sent, the failover tries local
servers only, none that timed out or refused this turn (voice_fallback.restrict_endpoints).

tools/converse.py: _converse_core is wrapped at the end of the file so the converse result
says "Voice X is not installed here; spoke with Y." when that happened. converse() looks
_converse_core up when it runs, so every return path gets the note.

voice_profiles.py (voice-mode 9.x): resolve_voice is wrapped at the end of the file. 9.x
resolves the voice before any endpoint is tried, and converse returns "Error: Unresolvable
voice" before the conch, so the wrapper above never saw a voice no endpoint has. Now a refused
bare voice id that names its language resolves to an installed local voice of that language
(via "voice-fallback"), with the same note; anything else is refused as before. Every caller
looks resolve_voice up at call time or imports it from this module, so all get the wrapper.

Why, and the rules for choosing the voice (local only, never OpenAI): voice_fallback.py.
Needs voice_languages.py and voice_fallback.py copied into the package first (manifest steps
before this one). Idempotent; on drift prints ANCHOR DRIFT, exits 1 and leaves the file
untouched. simple_failover.py and converse.py verified against voice-mode 8.12.0 and 9.2.0,
voice_profiles.py against 9.2.0.

Usage: patch_voice_fallback.py <simple_failover.py | tools/converse.py | voice_profiles.py>
"""
import sys
from pathlib import Path

MARKER = "VOICE FALLBACK (voicemode-local)"

FAILOVER_ANCHORS = ("async def simple_tts_failover(\n", "async def simple_tts_synthesize(\n",
                    "def _resolve_tts_endpoints(")
FAILOVER_WRAPPER = '''

# VOICE FALLBACK (voicemode-local): when every local TTS server rejected the voice as unknown,
# speak once more with an installed voice of the same language (never an OpenAI voice), and
# keep today's result for any other failure. See voice_mode/voice_fallback.py.
_vml_resolve_tts_endpoints_unrestricted = _resolve_tts_endpoints


def _resolve_tts_endpoints(*args, **kwargs):
    # While a stand-in is sent: local servers only, none that timed out or refused this turn
    # (voice_fallback.restrict_endpoints). Any other request: unchanged.
    resolved = _vml_resolve_tts_endpoints_unrestricted(*args, **kwargs)
    from .voice_fallback import restrict_endpoints
    return (restrict_endpoints(resolved[0], is_local_provider),) + tuple(resolved[1:])


_vml_simple_tts_failover_one_voice = simple_tts_failover
_vml_simple_tts_synthesize_one_voice = simple_tts_synthesize


def _vml_voice_fallback_applies(voice) -> bool:
    try:
        from .voice_profiles import is_clone_voice
        return not is_clone_voice(voice)   # a clone voice has its own endpoint: no stand-in
    except Exception:
        return True


def _vml_voice_fallback_options() -> Dict[str, Any]:
    from .config import TTS_VOICES
    return {"base_urls": list(TTS_BASE_URLS or []), "configured": list(TTS_VOICES or []),
            "is_local": is_local_provider}


async def simple_tts_failover(
    text: str,
    voice: str,
    model: Optional[str] = None,
    **kwargs
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    if not _vml_voice_fallback_applies(voice):
        return await _vml_simple_tts_failover_one_voice(text, voice, model, **kwargs)
    from .voice_fallback import with_fallback
    return await with_fallback(_vml_simple_tts_failover_one_voice, text, voice, model, kwargs,
                               **_vml_voice_fallback_options())


async def simple_tts_synthesize(
    text: str,
    voice: str,
    model: Optional[str] = None,
    **kwargs
):
    if not _vml_voice_fallback_applies(voice):
        return await _vml_simple_tts_synthesize_one_voice(text, voice, model, **kwargs)
    from .voice_fallback import with_fallback
    return await with_fallback(_vml_simple_tts_synthesize_one_voice, text, voice, model, kwargs,
                               **_vml_voice_fallback_options())
'''

CONVERSE_ANCHORS = ("async def _converse_core(\n",)
CONVERSE_WRAPPER = '''

# VOICE FALLBACK (voicemode-local): a turn whose voice was not installed and was spoken with
# another says so in the converse result. See voice_mode/voice_fallback.py.
_vml_converse_core_without_voice_notes = _converse_core


async def _converse_core(*args, **kwargs):
    from ..voice_fallback import notes_scope, suffix
    with notes_scope() as notes:
        result = await _vml_converse_core_without_voice_notes(*args, **kwargs)
    return result + suffix(notes) if isinstance(result, str) else result
'''

PROFILES_ANCHORS = ("def resolve_voice(expr: str) -> VoiceResolution:\n",
                    "class Unresolvable(VoiceResolutionError):\n")
PROFILES_WRAPPER = '''

# VOICE FALLBACK (voicemode-local): a voice id that names its language (dm_martin: German) but
# that no configured endpoint has resolves to an installed local voice of that language, never
# an OpenAI voice, and the converse result says so. Anything else is refused as before. See
# voice_mode/voice_fallback.py.
_vml_resolve_voice_without_fallback = resolve_voice


def _vml_voice_fallback_resolution(expr: str) -> Optional[VoiceResolution]:
    try:
        from .config import TTS_BASE_URLS, TTS_VOICES
        from .provider_discovery import is_local_provider
        from .voice_fallback import resolution_fallback
        used = resolution_fallback(expr, base_urls=list(TTS_BASE_URLS or []),
                                   configured=list(TTS_VOICES or []), is_local=is_local_provider)
    except Exception:  # never let the fallback turn a refusal into a crash
        logger.warning("voice fallback: could not choose a voice", exc_info=True)
        return None
    if not used:
        return None
    return VoiceResolution(requested=expr, resolved=used, kind="provider", via="voice-fallback", profile=None)


def resolve_voice(expr: str) -> VoiceResolution:
    try:
        return _vml_resolve_voice_without_fallback(expr)
    except Unresolvable:
        stand_in = _vml_voice_fallback_resolution(expr)
        if stand_in is None:
            raise
        return stand_in


resolve_voice.__doc__ = _vml_resolve_voice_without_fallback.__doc__
'''

TARGETS = {"simple_failover.py": (FAILOVER_ANCHORS, FAILOVER_WRAPPER),
           "converse.py": (CONVERSE_ANCHORS, CONVERSE_WRAPPER),
           "voice_profiles.py": (PROFILES_ANCHORS, PROFILES_WRAPPER)}


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    anchors, wrapper = TARGETS[target.name]
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched (voice fallback): {target}")
        return 0
    for anchor in anchors:
        if src.count(anchor) != 1:
            print(f"ANCHOR DRIFT: {anchor.strip()!r} matched {src.count(anchor)} times (expected 1) "
                  f"in {target}. Upstream changed -- update patch_voice_fallback.py.", file=sys.stderr)
            return 1
    out = src.rstrip("\n") + "\n" + wrapper
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (voice fallback): {target}")
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = Path(argv[1])
    if target.name not in TARGETS:
        print(f"ERROR: patch_voice_fallback.py patches simple_failover.py, converse.py and "
              f"voice_profiles.py, not {target.name}", file=sys.stderr)
        return 2
    return apply(target)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
