#!/usr/bin/env python3
"""Patch voice_mode/heard.py: a switch for the heard log's text, and no fcntl needed.

Why
===
voice-mode 9.x writes every heard and spoken text to
$VOICEMODE_BASE_DIR/logs/conversations/heard_YYYY-MM-DD.jsonl (converse at the end of each
turn, the mouth, listen). FELIX needs a way to keep conversation text off the disk, and
heard.py imports fcntl unconditionally, which native Windows Python does not have.

What it changes
===============
1. VOICEMODE_SAVE_CONVERSATION_TEXT (default true: upstream's behaviour). When it is false,
   0, no or off, heard.append still checks its arguments as before, then returns the record
   it would have written, with seq 0, and writes nothing: no folder, lock or log file. Its
   callers (converse, the mouth, listen's Sink, which reads int(rec["seq"])) carry on. The
   setting is read on every call, so a change applies without a restart.
2. fcntl is imported if it exists. Without it (native Windows) the two locks (the log's
   heard.lock and the cursor's <session>.lock) use msvcrt.locking on the first byte;
   without msvcrt as well, they are skipped (a single writer is then unprotected, as a
   lock-free append would be).
heard.py stays standard-library only: the ride-along hook runs it as a script under any
python3.

Idempotent (marker). On drift prints ANCHOR DRIFT, exits 1 and leaves the file untouched.
Keeps CRLF. Anchors verified against voice-mode 9.2.0.

Usage: patch_heard_text_switch.py <path to heard.py>
"""
import sys
from pathlib import Path

MARKER = "VML: SAVE CONVERSATION TEXT"

IMPORT_OLD = "import fcntl\n"
IMPORT_NEW = (
    "try:  # " + MARKER + ": native Windows has no fcntl\n"
    "    import fcntl\n"
    "except ImportError:\n"
    "    fcntl = None\n"
    "try:\n"
    "    import msvcrt\n"
    "except ImportError:\n"
    "    msvcrt = None\n"
)

HELPERS_ANCHOR = 'LOCK_NAME = "heard.lock"\n'
HELPERS = HELPERS_ANCHOR + '''

def save_conversation_text() -> bool:
    """False when VOICEMODE_SAVE_CONVERSATION_TEXT is false, 0, no or off (voicemode-local).

    Read on every call, so a change applies without a restart."""
    raw = os.environ.get("VOICEMODE_SAVE_CONVERSATION_TEXT", "")
    return raw.strip().lower() not in ("false", "0", "no", "off")


def _lock_fd(fd: int, blocking: bool = True) -> None:
    """Exclusive lock: flock, else msvcrt on the first byte, else none (see the patch).

    A held lock raises OSError(EAGAIN) when not blocking, as flock's LOCK_NB does."""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return
    if msvcrt is None:
        return
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as e:
            if not blocking:
                raise OSError(errno.EAGAIN, f"heard: lock busy ({e})") from e
            time.sleep(0.01)


def _unlock_fd(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


'''

OFF_ANCHOR = (
    "    d = directory or log_dir()\n"
    "    d.mkdir(parents=True, exist_ok=True)\n"
    "    lock_fd = os.open(str(d / LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)\n"
)
OFF_NEW = (
    "    if not save_conversation_text():  # " + MARKER + ": nothing on disk\n"
    "        return _clean({\n"
    "            \"ts\": _now_iso(),\n"
    "            \"seq\": 0,\n"
    "            \"kind\": kind,\n"
    "            \"event\": event,\n"
    "            \"text\": text,\n"
    "            \"source\": source,\n"
    "            \"device\": device,\n"
    "            \"session\": session,\n"
    "            \"agent\": agent,\n"
    "            \"final\": final,\n"
    "            **extra,\n"
    "            \"v\": SCHEMA,\n"
    "        })\n"
) + OFF_ANCHOR

# (name, old, new, expected count)
EDITS = [
    ("import fcntl", IMPORT_OLD, IMPORT_NEW, 1),
    ("lock name", HELPERS_ANCHOR, HELPERS, 1),
    ("append off", OFF_ANCHOR, OFF_NEW, 1),
    ("append lock", "        fcntl.flock(lock_fd, fcntl.LOCK_EX)\n", "        _lock_fd(lock_fd)\n", 1),
    ("append unlock", "        fcntl.flock(lock_fd, fcntl.LOCK_UN)\n", "        _unlock_fd(lock_fd)\n", 1),
    ("session lock", "                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n",
     "                _lock_fd(self.fd, blocking=False)\n", 1),
    ("session unlock", "                fcntl.flock(self.fd, fcntl.LOCK_UN)\n",
     "                _unlock_fd(self.fd)\n", 1),
]


def _read(target: Path):
    """The file as LF text, and whether it used CRLF. UTF-8 whatever the locale."""
    text = target.read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(target: Path, text: str, crlf: bool) -> None:
    target.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def apply(target: Path) -> int:
    src, crlf = _read(target)
    if MARKER in src:
        print(f"  already patched (save conversation text): {target}")
        return 0
    for name, old, _new, expected in EDITS:
        if src.count(old) != expected:
            print(f"ANCHOR DRIFT: '{name}' matched {src.count(old)} times (expected {expected}) "
                  f"in {target}. Upstream heard.py changed -- update patch_heard_text_switch.py.",
                  file=sys.stderr)
            return 1
    out = src
    for _name, old, new, expected in EDITS:
        out = out.replace(old, new, expected)
    if "fcntl.flock(" in out.replace("        fcntl.flock(fd, fcntl.LOCK_", ""):
        print(f"ANCHOR DRIFT: an fcntl.flock call is left unguarded in {target}", file=sys.stderr)
        return 1
    compile(out, str(target), "exec")
    _write(target, out, crlf)
    print(f"  patched (save conversation text): {target}")
    return 0


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = Path(argv[1])
    if target.name != "heard.py":
        print(f"ERROR: patch_heard_text_switch.py patches heard.py, not {target.name}", file=sys.stderr)
        return 2
    return apply(target)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
