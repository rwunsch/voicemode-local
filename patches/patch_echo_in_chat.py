#!/usr/bin/env python3
"""Patch voice_mode/tools/converse.py: converse's description asks the agent to write each
spoken turn into the chat, with configurable names (owner's decision, 2026-12-07).

Why
===
Some clients collapse MCP tool calls, so a voice conversation leaves no readable trace in the
chat. Upstream 8.12.0's converse description asked the agent to echo every turn as
`> **ASSISTANT (voicemode):** <message>` and `> **USER (voicemode):** <reply>`; 9.2.0 removed
that (VM-2442). 8.12.0 had it in the description only, never in the result text, and so does
this patch.

What it changes
===============
A decorator, applied before @mcp.tool() registers converse, adds one paragraph to the tool's
docstring, right before its "Resources:" line (at the end if that line is gone):

  Echo each turn in the chat, verbatim: `> **Claude (voicemode):** <message>` before calling,
  and `> **User (voicemode):** <reply>` after a reply.

Settings, read once when voice-mode starts (the description is built at import; a change needs
a reconnect, /mcp in Claude Code), each from the environment, else ~/.voicemode/voicemode.env
(voice_pill_state.setting; the environment alone if that module cannot be loaded):
  VOICEMODE_ECHO_IN_CHAT          false, 0, no or off (any case, quotes ignored): no paragraph,
                                  the description is upstream's to the byte. Default on.
  VOICEMODE_ECHO_ASSISTANT_LABEL  the agent's name in the line, default Claude
  VOICEMODE_ECHO_USER_LABEL       the user's name in the line, default User
A label: * and ` removed, any whitespace (tab, no-break space ...) collapsed to single spaces,
matching surrounding quotes stripped (also from the environment), at most 40 characters; empty
after that is the default.
Independent of VOICEMODE_SAVE_CONVERSATION_TEXT, which is about text stored on disk.

Idempotent (marker); on drift prints ANCHOR DRIFT, exits 1 and leaves the file untouched.
Keeps CRLF. Anchors verified against voice-mode 9.2.0.

Usage: patch_echo_in_chat.py <path-to-tools/converse.py>
"""
import sys
from pathlib import Path

MARKER = "ECHO IN CHAT (voicemode-local)"

HELPER = '''# ECHO IN CHAT (voicemode-local): converse's description asks the agent to write each spoken
# turn into the chat (upstream 8.12.0 did; 9.2.0 dropped it, VM-2442). VOICEMODE_ECHO_IN_CHAT=false
# turns it off; VOICEMODE_ECHO_ASSISTANT_LABEL / VOICEMODE_ECHO_USER_LABEL (default Claude / User)
# name the speakers. Read when the tool is registered: a change needs a reconnect.
def _vml_echo_in_chat(fn):
    import os
    import re

    def setting(name):
        try:
            from voice_mode import voice_pill_state
            return voice_pill_state.setting(name)
        except Exception:  # noqa: BLE001 - a broken reader must not stop the server starting
            return os.environ.get(name)

    def label(name, default):
        value = re.sub(r"[*`]", "", str(setting(name) or ""))
        value = re.sub(r"\\s+", " ", value).strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\\"'":
            value = value[1:-1].strip()
        return value[:40].strip() or default

    switch = str(setting("VOICEMODE_ECHO_IN_CHAT") or "").strip().strip("\\"'").strip().lower()
    if switch in ("false", "0", "no", "off") or not fn.__doc__:
        return fn
    assistant = label("VOICEMODE_ECHO_ASSISTANT_LABEL", "Claude")
    user = label("VOICEMODE_ECHO_USER_LABEL", "User")
    line = (f"Echo each turn in the chat, verbatim: `> **{assistant} (voicemode):** <message>` "
            f"before calling, and `> **{user} (voicemode):** <reply>` after a reply.")
    doc = fn.__doc__
    at = doc.find("\\nResources:")
    if at < 0:
        fn.__doc__ = doc.rstrip() + "\\n\\n" + line + "\\n"
    else:
        fn.__doc__ = doc[:at + 1] + line + "\\n" + doc[at:]
    return fn


'''

OLD = "@mcp.tool()\nasync def converse(\n"
NEW = "@mcp.tool()\n@_vml_echo_in_chat\nasync def converse(\n"


def _read(target: Path):
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched (echo in chat): {target}")
        return 0
    if src.count(OLD) != 1:
        print(f"ANCHOR DRIFT: {OLD.strip()!r} matched {src.count(OLD)} times (expected 1) in "
              f"{target}. Upstream converse.py changed -- update patch_echo_in_chat.py.", file=sys.stderr)
        return 1
    src = src.replace(OLD, HELPER + NEW, 1)
    compile(src, str(target), "exec")
    _write(target, src, crlf)
    print(f"  patched (echo in chat): {target}")
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = Path(argv[1])
    if target.name != "converse.py":
        print(f"ERROR: patch_echo_in_chat.py patches converse.py, not {target.name}", file=sys.stderr)
        return 2
    return apply(target)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
