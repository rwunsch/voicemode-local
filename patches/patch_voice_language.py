#!/usr/bin/env python3
"""Tell the LLM, in the converse tool description, which voices are language-locked.

The gap
=======
Most local voices are tied to one language. ``dm_martin`` (German Kokoro
fine-tune, docs/german-kokoro/) and Piper's ``p_de_*`` voices phonemize every
input as German, so English text sent to them comes out garbled. The
stock Kokoro voices (``af_*``, ``bm_*`` ...) do the same for English. Nothing in
upstream's tool description says so, so an agent that keeps the German voice
while the conversation drifts to English produces something unintelligible.
This happened on 2026-10-19.

The CLAUDE.md rule in this repo only reaches Claude Code sessions that run
inside this checkout. The tool description reaches every MCP client (Claude Code
anywhere, Copilot CLI, VS Code).

The fix
=======
voice-mode 9.2.0 (VM-2442) cut the converse tool description: each parameter's text
lives once in ``_PARAM_DESCRIPTIONS`` and both signatures (the MCP wrapper and
``_converse_core``) take it through ``_param(name)``. A short LANGUAGE-LOCKED VOICES note is
appended to the "voice" entry (``tools/converse.py:3151-3152``), so both registrations
carry it, on the parameter the agent is choosing when it matters.

Anchors verified against voice-mode 9.2.0 (2026-11-29). On 8.12.0 (the note sat after the
persona bullet of the docstring) it reports drift: this branch is for 9.2.0.
Idempotent; fails loudly on drift.

Usage: patch_voice_language.py [<path-to-converse.py>]
"""
import sys
from pathlib import Path

MARKER = "LANGUAGE-LOCKED VOICES"

ANCHOR = (
    "    \"voice\": (\"TTS voice (lowercase, with its prefix: bm_daniel, af_sky) or an absolute \"\n"
    "              \".wav path to clone. Omit for the default; voice://voices lists them.\"),\n"
)
NOTE = (
    "    \"voice\": (\"TTS voice (lowercase, with its prefix: bm_daniel, af_sky) or an absolute \"\n"
    "              \".wav path to clone. Omit for the default; voice://voices lists them.\"\n"
    "              \" LANGUAGE-LOCKED VOICES: a voice speaks only its own language. dm_martin \"\n"
    "              \"and p_de_* are German: write EVERY message for them in German, even if the \"\n"
    "              \"user speaks English. af_*/am_*/bf_*/bm_* are English. If the conversation \"\n"
    "              \"changes language, change the voice too.\"),\n"
)
EXPECTED = 1


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    """Write UTF-8 in the file's own line endings."""
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched (voice language): {target}")
        return 0
    count = src.count(ANCHOR)
    if count != EXPECTED:
        print(
            f"ANCHOR DRIFT: the \"voice\" parameter description matched {count} times (expected {EXPECTED}) in "
            f"{target}. Upstream converse.py changed — update patches/patch_voice_language.py.",
            file=sys.stderr,
        )
        return 1
    out = src.replace(ANCHOR, NOTE)
    compile(out, str(target), "exec")  # syntax safety net before writing
    _write(target, out, crlf)
    print(f"  patched (voice language): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
    else:
        import voice_mode
        target = Path(voice_mode.__file__).parent / "tools" / "converse.py"
    sys.exit(apply(target))
