#!/usr/bin/env python3
"""The session-label override of a Copilot chat ranks above the chat's title (per chat).

The gap
=======
patch_session_name's resolver reads the session-label file
``~/.voicemode/session_names/<id>.txt`` (its step 3) only under CLAUDE_CODE_SESSION_ID. The
voice_session_name tool (voice_barge_tool.py, docs/voice-pill/per-chat-interface.md) writes that
file under CLAUDE_CODE_SESSION_ID, else COPILOT_AGENT_SESSION_ID, so in a Copilot chat its name
was never read, and the chat title (step 4) named the session.

The fix
=======
A new step just before the Copilot title: the label file under COPILOT_AGENT_SESSION_ID. An id
that is a path (``../x``, ``a/b``, ``.``) is not followed; an empty file falls through. The
order is then: VOICEMODE_SESSION_NAME > the Claude session's user-set name > the label file
(Claude id) > the label file (Copilot id) > the Copilot chat title > the folder > "converse".

Runs after patch_session_name.py, whose Copilot step it anchors on. Idempotent; fails loudly on
drift; keeps the file's line endings.

Usage: patch_session_label_override.py [<path-to-converse.py>]
"""
import sys
from pathlib import Path

MARKER = "voicemode-local session label override"
HELPER_DEF = "\ndef _vml_session_name() -> str:"
ANCHOR = "        try:  # voicemode-local copilot chat name\n"
REPLACEMENT = (
    f"        _lsid = _os.getenv(\"COPILOT_AGENT_SESSION_ID\") or \"\"  # {MARKER}\n"
    "        if _lsid and _Path(_lsid).name == _lsid and _lsid not in (\".\", \"..\"):\n"
    "            try:\n"
    "                _lab = (_Path(_os.path.expanduser(\"~/.voicemode\")) / \"session_names\"\n"
    "                        / f\"{_lsid}.txt\").read_text(encoding=\"utf-8\").strip()\n"
    "                if _lab:\n"
    "                    return _lab[:64]\n"
    "            except (OSError, ValueError):\n"
    "                pass\n"
    + ANCHOR
)


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched: {target}")
        return 0
    count = src.count(ANCHOR)
    if HELPER_DEF not in src or count != 1:
        print(f"ANCHOR DRIFT: 'copilot chat name step' matched {count} times (expected 1) in "
              f"{target}. patch_session_name.py must run first; else update "
              "patches/patch_session_label_override.py.", file=sys.stderr)
        return 1
    out = src.replace(ANCHOR, REPLACEMENT, 1)
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (session label override): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
    else:
        import voice_mode
        target = Path(voice_mode.__file__).parent / "tools" / "converse.py"
    sys.exit(apply(target))
