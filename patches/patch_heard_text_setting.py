#!/usr/bin/env python3
"""Patch voice_mode/heard.py: read VOICEMODE_SAVE_CONVERSATION_TEXT as conversation_text does.

Why
===
patch_heard_text_switch.py gave heard.py its switch, read from os.environ only, with
surrounding quotes kept. conversation_text.enabled(), which switches the exchanges log, the
event texts and the transcriptions, reads the environment first, then ~/.voicemode/voicemode.env,
on every write, and ignores quotes. So `VOICEMODE_SAVE_CONVERSATION_TEXT=false` in voicemode.env
(what `voicemode-switch` and upstream's update_config write) kept those off but still wrote
every heard and spoken text to the heard log (review, 2026-11-29).

What it changes
===============
save_conversation_text() reads the setting the same way: the environment when it has the key,
else ~/.voicemode/voicemode.env (else ~/.voicemode/.voicemode.env, upstream's old name), read on
every call; comments and `export` skipped, a BOM and CRLF allowed, surrounding quotes dropped,
the last assignment wins; then false, 0, no or off (any case, quotes and spaces ignored) is off,
anything else on. The parser is embedded, not imported: heard.py stays standard-library only
and fast to start, since the ride-along hook runs it as a script under any python3.
tests/test_heard_text_setting_patch.py compares it with conversation_text.enabled() on one table.

Runs after patch_heard_text_switch.py (its anchor is that patch's function). Idempotent
(marker). On drift prints ANCHOR DRIFT, exits 1 and leaves the file untouched. Keeps CRLF.
Anchors verified against voice-mode 9.2.0 with patch_heard_text_switch.py applied.

Usage: patch_heard_text_setting.py <path to heard.py>
"""
import sys
from pathlib import Path

MARKER = "VML: HEARD TEXT SETTING"

OLD = '''def save_conversation_text() -> bool:
    """False when VOICEMODE_SAVE_CONVERSATION_TEXT is false, 0, no or off (voicemode-local).

    Read on every call, so a change applies without a restart."""
    raw = os.environ.get("VOICEMODE_SAVE_CONVERSATION_TEXT", "")
    return raw.strip().lower() not in ("false", "0", "no", "off")
'''

NEW = '''def _vml_env_file_setting(name: str):
    """name from ~/.voicemode/voicemode.env (else .voicemode.env), or None (VML: HEARD TEXT SETTING).

    voice_pill_state._parse_env's rules: comments and `export` skipped, BOM and CRLF allowed,
    surrounding quotes dropped, the last assignment wins."""
    home = Path.home() / ".voicemode"
    for path in (home / "voicemode.env", home / ".voicemode.env"):
        try:
            text = path.read_bytes().decode("utf-8-sig", errors="replace")
        except OSError:
            continue
        found = None
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            if key != name:
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\\"'":
                value = value[1:-1]
            found = value
        return found
    return None


def save_conversation_text() -> bool:
    """False when VOICEMODE_SAVE_CONVERSATION_TEXT is false, 0, no or off (voicemode-local).

    Read as conversation_text.enabled() reads it, on every call (so a change applies without a
    restart): the environment when it has the key, else voicemode.env; quotes are ignored."""
    name = "VOICEMODE_SAVE_CONVERSATION_TEXT"
    raw = os.environ[name] if name in os.environ else _vml_env_file_setting(name)
    if raw is None:
        return True
    return str(raw).strip().strip("\\"'").strip().lower() not in ("false", "0", "no", "off")
'''


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched (heard text setting): {target}")
        return 0
    if src.count(OLD) != 1:
        print(f"ANCHOR DRIFT: 'save_conversation_text' matched {src.count(OLD)} times (expected 1) "
              f"in {target}. Run patch_heard_text_switch.py first, or upstream heard.py changed -- "
              f"update patch_heard_text_setting.py.", file=sys.stderr)
        return 1
    out = src.replace(OLD, NEW, 1)
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (heard text setting): {target}")
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = Path(argv[1])
    if target.name != "heard.py":
        print(f"ERROR: patch_heard_text_setting.py patches heard.py, not {target.name}", file=sys.stderr)
        return 2
    return apply(target)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
