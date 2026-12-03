"""Which device a speech program says it runs on: "card", "processor" or "unknown". Never a guess.

Whisper: whisper-server reports its device only in its start output, so its backend line is read
from that start's own file (output.py). No such line, a line not seen in a real run, or two
answers: unknown. Kokoro: the server's GET /health.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple

from .output import FOLDER
from .services import LOOPBACK, local_get

READ = 262144   # bytes from the start of the file: the line is written while the model loads
_WHISPER_LINE = re.compile(r"whisper_backend_init_gpu: (?:using (\S+) backend|no GPU found)\s*")
# "using X backend" is printed before the backend is started; a failure is a line of its own.
_WHISPER_FAILED = re.compile(r"whisper_backend_init_gpu: .*fail.*\s*")
_PROVIDERS = {"CUDAExecutionProvider": "card", "DmlExecutionProvider": "card",
              "CPUExecutionProvider": "processor"}

# The pinned builds (scripts/windows/dependencies.json) whose real output was seen to hold these
# lines, by SHA-256. tests/test_supervisor_devices.py fails when a pin is not listed here.
WHISPER_LINES_CHECKED = {
    "whisper": "6ba69e3482d7826214f90a6a9c84ca07782aec1e1d0c6a7c30c994fd5d816ccb",
    "whisper_cuda": "afef0b881c500958921c3f5523b50e59ee2ec9b6f5cbd25b324c51ed308a957a",
}


class Device(NamedTuple):
    device: str               # "card", "processor" or "unknown"
    name: str | None = None   # the backend or provider, as the program names it
    detail: str = ""          # its own words, or why it is unknown


def whisper_device(path) -> Device:
    """The device named in one whisper-server start's output file."""
    if path is None:
        return Device("unknown", None, "no output file is recorded")
    try:
        with open(path, "rb") as handle:
            lines = handle.read(READ).decode("utf-8", "replace").splitlines(keepends=True)
    except OSError as error:
        return Device("unknown", None, str(error))
    failed = next((line for line in lines if _WHISPER_FAILED.fullmatch(line)), None)
    if failed is not None:
        return Device("unknown", None, failed.strip())
    # A line without its end may still be being written.
    found = {m.group(0).strip(): m.group(1) for line in lines if line.endswith("\n")
             and (m := _WHISPER_LINE.fullmatch(line))}
    if not found:
        return Device("unknown", None, "the program has not named its backend")
    if len(found) > 1:
        return Device("unknown", None, "; ".join(found))
    line, name = next(iter(found.items()))
    return Device("card" if name else "processor", name, line)


def whisper_service_device(entry) -> Device:
    """The device of the whisper service recorded in state.json. A record from before each start had
    its own file names a shared log, which may hold another start's line: unknown."""
    log = entry.get("log") if isinstance(entry, dict) else None
    if not isinstance(log, str) or Path(log).parent.name != FOLDER:
        return Device("unknown", None, "this start has no output file of its own; restart the voice services")
    return whisper_device(log)


def speech_device(port) -> Device:
    """The device the Kokoro server on this loopback port reports in /health."""
    try:
        with local_get(f"http://{LOOPBACK}:{port}/health") as response:
            body = json.load(response)
    except (OSError, ValueError) as error:
        return Device("unknown", None, str(error))
    provider = body.get("provider") if isinstance(body, dict) else None
    if not isinstance(provider, str):
        return Device("unknown", None, "the server names no provider")
    reason = body.get("fallback_reason")
    return Device(_PROVIDERS.get(provider, "unknown"), provider, f"{provider} ({reason})" if reason else provider)
