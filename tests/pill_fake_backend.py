"""Test-only stand-in for patches/voice_pill.py, for driving pill-windows.ps1 by hand.

Usage: pill_fake_backend.py <dir>

Each second it emits <dir>/state.json merged over a default snapshot, and appends
every line received on stdin to <dir>/commands.log. Voice, language, barge, beeps and pause/resume
commands take effect in what it emits, so those controls hold when clicked. <dir>/startup_exit, if present,
holds an exit code to use at once, before printing anything (a refused second instance
exits 1 this way). <dir>/go_silent, if present, makes it stop writing after its next line while
staying alive. <dir>/exit_now does the same after output has started, and is deleted
first. It touches no voice-mode state, opens no mic and plays no audio. Runs on Linux and on
Windows (stdin is read by a thread there).
"""
import json
import os
import queue
import select
import sys
import threading
import time
from pathlib import Path

DEFAULT = {"visible": True, "phase": "listening", "floor": {"pid": 1, "label": "fake"},
           "sessions": [{"pid": 1, "label": "fake", "state": "talking", "position": None},
                        {"pid": 2, "label": "other", "state": "waiting", "position": 1}],
           "voice": "af_sky", "language": "English",
           "barge": {"enabled": False, "available": True, "count": 2}, "beeps": False,
           "platform": "windows", "ui": {}}


def apply_command(line: bytes, live: dict, paused: dict) -> None:
    try:
        msg = json.loads(line)
    except ValueError:
        return
    if not isinstance(msg, dict):
        return
    cmd = msg.get("cmd")
    if cmd == "set_voice":
        live["voice"] = msg.get("voice")
    elif cmd == "set_language":
        live["language"] = msg.get("language")
    elif cmd == "set_beeps":
        live["beeps"] = bool(msg.get("on"))
    elif cmd == "set_barge":
        live["barge"] = {**DEFAULT["barge"], "enabled": bool(msg.get("on"))}
    elif cmd == "set_mic_muted":
        live["mic_muted"] = bool(msg.get("on"))
    elif cmd == "pause" and "phase" not in paused:
        paused["phase"] = live.get("phase")
        live["phase"] = "paused"
    elif cmd == "resume" and "phase" in paused:
        phase = paused.pop("phase")
        if phase is None:
            live.pop("phase", None)
        else:
            live["phase"] = phase
    elif cmd in ("stop", "done"):
        # As voice_pill.py: a click naming another floor pid than the current one is dropped.
        floor = live.get("floor", DEFAULT["floor"])
        if "pid" in msg and (not floor or msg["pid"] != floor.get("pid")):
            return
        paused.clear()
        live["phase"] = "stopped" if cmd == "stop" else "working"   # Voice off keeps the pill shown
    elif cmd == "save_ui" and isinstance(msg.get("ui"), dict):
        live["ui"] = msg["ui"]
    elif cmd == "interrupt_playback":
        paused.clear()
        live.update(phase="mic-muted" if live.get("mic_muted") else "listening", playback_id=None)


_chunks = None


def read_stdin(timeout: float):
    """Bytes from stdin, b"" at EOF, None when nothing came within timeout. Windows' select
    takes only sockets, so there a thread reads stdin into a queue."""
    global _chunks
    if sys.platform != "win32":
        ready, _, _ = select.select([0], [], [], timeout)
        return os.read(0, 65536) if ready else None
    if _chunks is None:
        _chunks = queue.Queue()

        def pump():
            while True:
                data = os.read(0, 65536)
                _chunks.put(data)
                if not data:
                    return

        threading.Thread(target=pump, daemon=True).start()
    try:
        return _chunks.get(timeout=timeout)
    except queue.Empty:
        return None


def main(folder: str) -> int:
    d = Path(folder)
    d.mkdir(parents=True, exist_ok=True)
    gate = d / "startup_exit"
    if gate.exists():
        print("fake backend: refusing to start", file=sys.stderr)
        return int(gate.read_text().strip() or 1)
    with (d / "runs.log").open("a") as f:
        f.write(f"{time.time():.1f} pid={os.getpid()}\n")
    buf = b""
    live = {}
    paused = {}
    while True:
        try:
            state = json.loads((d / "state.json").read_text())
        except (OSError, ValueError):
            state = {}
        print(json.dumps({**DEFAULT, **state, **live}), flush=True)
        if (d / "go_silent").exists():  # alive but writes nothing more: the hang the watchdog is for
            while True:
                time.sleep(3600)
        stop = d / "exit_now"
        if stop.exists():
            code = int(stop.read_text().strip() or 1)
            stop.unlink()
            return code
        chunk = read_stdin(1.0)
        if chunk is not None:
            if not chunk:
                with (d / "runs.log").open("a") as f:
                    f.write(f"{time.time():.1f} stdin EOF\n")
                return 0
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                with (d / "commands.log").open("ab") as f:
                    f.write(line + b"\n")
                apply_command(line, live, paused)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
