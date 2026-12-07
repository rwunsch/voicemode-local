"""One raw output file per service start: run_dir/output/<kind>-<UTC time>.log.

Holds only what the started program itself writes, so what it says belongs to exactly that start.
The last KEEP files of a kind are kept; empty and older ones are deleted before the new start. The caller
holds the service lock. state.json's "log" names the file of the recorded process.
"""
from __future__ import annotations

import contextlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path

FOLDER = "output"   # in run_dir
KEEP = 3            # files per kind, the new one included


def fresh(run_dir, kind: str) -> Path:
    """A new empty file for one start of kind (the user's only, on POSIX). Raises OSError when it
    cannot be made. An old file that cannot be deleted (Windows: still open) is left for next time."""
    folder = Path(run_dir) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    name = re.compile(re.escape(kind) + r"-\d{8}-\d{6}-\d{6}\.log")
    old = sorted(p for p in folder.iterdir() if name.fullmatch(p.name))
    for path in old:   # a launch that failed wrote nothing: it must not push out a crash's output
        with contextlib.suppress(OSError):
            if path.stat().st_size == 0:
                path.unlink()
    old = [p for p in old if p.exists()]
    for path in old[:max(0, len(old) - (KEEP - 1))]:
        with contextlib.suppress(OSError):
            path.unlink()
    while True:
        path = folder / f"{kind}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}.log"
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            continue   # the same microsecond
        return path
