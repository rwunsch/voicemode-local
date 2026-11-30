#!/usr/bin/env python3
"""voicemode.env is written as UTF-8 and read whatever encoding wrote it (config.py).

Why
===
Upstream's config.load_voicemode_env writes the default template with open(path, 'w') and
reads every config file with open(path, 'r'), both in the locale encoding. The template holds
"~2x realtime" with a multiplication sign (U+00D7). On Windows a process outside UTF-8 mode
writes it as cp1252 byte 0xD7, and every later process in UTF-8 mode (our voice server runs
with PYTHONUTF8=1) dies at import with UnicodeDecodeError, before MCP initialize. Found on a
Windows VM on 2026-11-30 (FELIX-voice, reproduced 3/3; PYTHONUTF8=0 wrote 0xD7 at offset
8020, PYTHONUTF8=1 wrote C3 97, n=1 each). The same code is in 8.12.0.

What it changes
===============
* The default template is written with encoding="utf-8".
* Each config file is read as UTF-8 (a BOM allowed). If that fails, it is read in the
  system's ANSI code page (locale.getencoding(), Python 3.11+), else cp1252, with undecodable
  bytes replaced, and one line on stderr names the file. The file is not rewritten.
* Line endings are read as before (universal newlines).

Idempotent (marker). On drift prints ANCHOR DRIFT, exits 1 and leaves the file untouched.
Keeps CRLF. Anchors verified against voice-mode 9.2.0 (and present in 8.12.0).

Usage: patch_env_file_encoding.py <path to config.py>
"""
import sys
from pathlib import Path

MARKER = "VML: ENV FILE ENCODING"

HELPER = '''def _vml_env_text(path):
    """%s: a voicemode.env's text, UTF-8 (BOM allowed) or, failing that, the code page a
    process outside UTF-8 mode wrote it in; the file is named on stderr then."""
    import locale
    import sys
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    encoding = getattr(locale, "getencoding", lambda: "cp1252")() or "cp1252"
    if encoding.lower().replace("-", "") in ("utf8", "utf8sig"):
        encoding = "cp1252"
    try:
        text = raw.decode(encoding, errors="replace")
    except LookupError:
        encoding, text = "cp1252", raw.decode("cp1252", errors="replace")
    print(f"voicemode-local: {path} is not UTF-8; read it as {encoding}", file=sys.stderr)
    return text


''' % MARKER

PAIRS = [
    ("def load_voicemode_env():\n",
     HELPER + "def load_voicemode_env():\n"),
    ("        with open(default_path, 'w') as f:\n"
     "            f.write(default_config)\n",
     "        with open(default_path, 'w', encoding='utf-8') as f:  # " + MARKER + "\n"
     "            f.write(default_config)\n"),
    ("            with open(config_path, 'r') as f:\n"
     "                lines = f.readlines()\n",
     "            import io  # " + MARKER + ": any encoding that wrote it\n"
     "            with io.StringIO(_vml_env_text(config_path), newline=None) as f:\n"
     "                lines = f.readlines()\n"),
]


def _read(target):
    raw = target.read_bytes()
    ending = "\r\n" if b"\r\n" in raw else "\n"
    return raw.decode("utf-8").replace("\r\n", "\n"), ending


def apply(target):
    source, ending = _read(target)
    if MARKER in source:
        return 0
    for old, _new in PAIRS:
        if source.count(old) != 1:
            print(f"[patch_env_file_encoding] ANCHOR DRIFT in {target}: an anchor was found "
                  f"{source.count(old)} times, not 1: {old.splitlines()[0].strip()!r}", file=sys.stderr)
            return 1
    for old, new in PAIRS:
        source = source.replace(old, new)
    compile(source, str(target), "exec")
    target.write_bytes(source.replace("\n", ending).encode("utf-8"))
    print(f"  patched (env file encoding): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: patch_env_file_encoding.py <path to config.py>", file=sys.stderr)
        sys.exit(2)
    sys.exit(apply(Path(sys.argv[1])))
