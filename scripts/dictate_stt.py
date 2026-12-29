#!/usr/bin/env python3
"""The dictation helper's own speech recognition server on a Mac.

    dictate_stt.py            start it, print {"stt": <port>} once it answers, stop it when stdin closes
    dictate_stt.py --check    name what would be started, or say why nothing can be (exit 3)

A Mac's counterpart of `voicemode_native.py serve --stt-only`: `voicemode-switch dictate on` puts
this command into the sign-in entry as VOICEMODE_DICTATE_STT_COMMAND, and the helper runs it at a
press that finds no local speech server (patches/dictation.py, NativeSpeech and serve_starter).

- Which server: the choice of `voicemode-switch ensure`, from ~/.voicemode-local/config.
  STT_ENGINE=faster-whisper starts that; else whisper.cpp when WHISPER_CPP_MODEL is a file and
  whisper-server is found. Docker is never started. Speech recognition only, no speech output.
- launchd's PATH has no Homebrew: its folders are looked at as well (EXTRA_PATH).
- Loopback only, on the first free port of PORTS (the native Windows install's range), never
  2022: voice mode can start its own server there at any time. No pid file is shared with it.
- It is a child in the foreground and ends with this script: when stdin closes (the helper released
  it or died), at a signal, or when it does not answer within START_LIMIT_S.
- No audio or words on disk, in logs or in command lines: whisper-server runs without --convert
  (which writes each request's audio into a file in the server's current folder, and leaves it there
  when ffmpeg fails; dictation sends WAV, which needs no conversion), and the server's output is
  dropped. This script says codes only.
- Nothing is downloaded: faster-whisper gets HF_HUB_OFFLINE=1. Whether its model is there is not
  looked at, so --check says "if ... is already downloaded".

Standard library only.
"""
import contextlib
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

LOOPBACK = "127.0.0.1"
PORTS = range(22022, 22042)
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
START_LIMIT_S = 75.0   # with the stop below the helper's own 90 s (NATIVE_START_LIMIT_S)
STOP_WAIT_S = 5.0      # twice this stays below the helper's 15 s (NATIVE_STOP_WAIT_S)
LOOK_S = 0.2
SCRIPTS = Path(__file__).resolve().parent


class Unavailable(Exception):
    """No engine or no model: the message says what is missing."""


def read_config(home, key, default=""):
    """KEY=VALUE as lib/compute.sh vm_read_config reads it: the last line wins, empty = default."""
    try:
        text = (Path(home) / ".voicemode-local/config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default
    values = [line[len(key) + 1:] for line in text.split("\n") if line.startswith(key + "=")]
    return values[-1] if values and values[-1] else default


def search_path(environ):
    """PATH with Homebrew's folders after it."""
    have = [p for p in environ.get("PATH", "").split(os.pathsep) if p]
    return os.pathsep.join(have + [p for p in EXTRA_PATH if p not in have])


def engine(home):
    """(command(port) -> the server's command line, its name). Unavailable when there is none."""
    config = Path(home) / ".voicemode-local/config"
    if read_config(home, "STT_ENGINE", "docker") == "faster-whisper":
        venv = read_config(home, "FASTER_WHISPER_VENV", str(Path(home) / ".voicemode-local/faster-whisper-venv"))
        model = read_config(home, "FASTER_WHISPER_MODEL", "small")
        if not os.access(Path(venv) / "bin/python", os.X_OK):
            raise Unavailable(f"faster-whisper is not installed in {venv}")
        name = f"model {model}" if os.path.isdir(model) else f"if its model {model} is already downloaded"
        return (lambda port: [str(SCRIPTS / "faster-whisper-start.sh"), venv, "--host", LOOPBACK,
                              "--port", str(port), "--model", model]), f"faster-whisper, {name}"
    model = read_config(home, "WHISPER_CPP_MODEL")
    if not model:
        raise Unavailable(f"no WHISPER_CPP_MODEL in {config}")
    if not os.path.isfile(model):
        raise Unavailable(f"the speech model {model} is not there")
    program = shutil.which("whisper-server", path=search_path(os.environ))
    if program is None:
        raise Unavailable("whisper-server is not installed (Homebrew: whisper-cpp)")
    return (lambda port: [program, "--host", LOOPBACK, "--port", str(port), "-m", model, "-l", "auto",
                          "--inference-path", "/v1/audio/transcriptions"]), f"whisper.cpp, {program}"


def port_free(port):
    """Nobody listens there and it can be bound, as vml_supervisor.procs.port_free looks."""
    with contextlib.closing(socket.socket()) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((LOOPBACK, port)) == 0:
            return False
    with contextlib.closing(socket.socket()) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((LOOPBACK, port))
        except OSError:
            return False
    return True


def answers(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{LOOPBACK}:{port}/health", timeout=1) as reply:
            return reply.status == 200
    except Exception:  # noqa: BLE001 - refused, slow, 503 while the model loads: not yet
        return False


def say(code, detail):
    """For the helper's log, which keeps the code only. The helper may be gone."""
    with contextlib.suppress(OSError, ValueError):
        print(f"voicemode-local: {code}: {detail}", file=sys.stderr, flush=True)


def stop(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            server.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                server.wait(STOP_WAIT_S)


def released():
    """Wait LOOK_S; True once stdin is closed."""
    ready, _, _ = select.select([0], [], [], LOOK_S)
    return bool(ready) and not os.read(0, 4096)


def serve(home):
    signalled = []   # looked at below: a handler that raised could cut the stop short
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: signalled.append(True))
    try:
        command, name = engine(home)
    except Unavailable as exc:
        say("stt_unavailable", exc)
        return 1
    port = next((p for p in PORTS if port_free(p)), None)
    if port is None:
        say("stt_no_port", f"{PORTS[0]}-{PORTS[-1]} are taken")
        return 1
    env = {**os.environ, "PATH": search_path(os.environ), "HF_HUB_OFFLINE": "1"}
    say("stt_starting", f"{name}, port {port}")
    try:
        server = subprocess.Popen(command(port), env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        say("stt_start_failed", type(exc).__name__)
        return 1
    code, detail = "stt_released", "the helper let it go"
    try:
        limit, answered, ready = time.monotonic() + START_LIMIT_S, False, False
        while not signalled and not released():
            if server.poll() is not None:
                code, detail = "stt_ended", f"exit code {server.returncode}"
                return 1
            if ready:
                continue
            if not answered and answers(port):
                # Said one look later, when the server still runs: if another program took the port,
                # that one answered, and ours ends because it cannot have it.
                answered = True
            elif answered:
                ready = True
                print(json.dumps({"stt": port}), flush=True)
            elif time.monotonic() >= limit:
                code, detail = "stt_start_timeout", f"no answer in {START_LIMIT_S:g} s"
                return 1
        return 0
    except BrokenPipeError:   # the helper went away while its port line was written
        return 1
    finally:
        stop(server)
        say(code, detail)


def main(argv):
    home = Path.home()
    if argv == ["--check"]:
        try:
            print(engine(home)[1])
            return 0
        except Unavailable as exc:
            print(exc)
            return 3
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    return serve(home)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
