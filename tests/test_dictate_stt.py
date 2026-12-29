"""scripts/dictate_stt.py: the Mac dictation helper's own speech recognition server.

The contract of `voicemode_native.py serve --stt-only`, checked through the helper's own
dictation.serve_starter: {"stt": port} once the server answers, released when stdin closes.

SAFETY: a stand-in for whisper-server (a small Python HTTP server) on free ports of its own, a
temporary home. No real speech server, never port 2022 or 22022-22041. What this cannot prove: how
the real whisper-server and faster-whisper behave on a Mac, and that launchd gives the PATH assumed.
"""
import importlib.util
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

if os.name == "nt":
    pytest.skip("the Mac's speech server starter: Mac and Linux only", allow_module_level=True)

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts/dictate_stt.py"
sys.path.insert(0, str(REPO / "patches"))
import dictation  # noqa: E402

spec = importlib.util.spec_from_file_location("vml_test_dictate_stt", SCRIPT)
stt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stt)

LAUNCHD_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
WAIT = 10.0

# Stands in for whisper-server and faster-whisper-start.sh: notes its pid, arguments and offline
# setting, prints "words", and serves /health (503 for the first $FAKE_LOADING requests).
FAKE = r'''#!@PYTHON@
import http.server, json, os, signal, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"pid": os.getpid(), "args": args, "offline": os.environ.get("HF_HUB_OFFLINE")}) + "\n")
print("secret words", flush=True)
print("voicemode-local: secret_words: x", file=sys.stderr, flush=True)
if os.environ.get("FAKE_EXIT"):
    time.sleep(float(os.environ["FAKE_EXIT"]))
    sys.exit(3)
if os.environ.get("FAKE_STUBBORN"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
left = [int(os.environ.get("FAKE_LOADING", "0"))]
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code = 200 if self.path == "/health" and left[0] <= 0 else 503
        left[0] -= 1
        self.send_response(code)
        self.end_headers()
    def log_message(self, *a):
        pass
host, port = args[args.index("--host") + 1], int(args[args.index("--port") + 1])
http.server.ThreadingHTTPServer((host, port), Health).serve_forever()
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(cond, what):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def free_ports(n):
    held = [socket.socket() for _ in range(n)]
    try:
        for s in held:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in held]
    finally:
        for s in held:
            s.close()


class Box:
    """A temporary home with whisper.cpp set up, and the script with ports and limits of its own."""

    def __init__(self, tmp, monkeypatch):
        self.home, self.bin, self.log = tmp / "home", tmp / "bin", tmp / "log"
        self.config = self.home / ".voicemode-local/config"
        self.config.parent.mkdir(parents=True)
        self.bin.mkdir()
        self.model = tmp / "model with space.bin"
        self.model.write_bytes(b"m")
        self.server = self.bin / "whisper-server"
        self.server.write_text(FAKE.replace("@PYTHON@", sys.executable))
        self.server.chmod(0o755)
        self.config.write_text(f"WHISPER_CPP_MODEL={self.model}\n")
        self.ports = free_ports(2)
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        monkeypatch.setenv("PATH", LAUNCHD_PATH)
        self.limits = {}

    def command(self, *args, lie=False):
        code = ("import importlib.util, sys\n"
                f"spec = importlib.util.spec_from_file_location('d', {str(SCRIPT)!r})\n"
                "d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)\n"
                f"d.PORTS = {self.ports!r}\nd.EXTRA_PATH = ({str(self.bin)!r},)\n"
                + "".join(f"d.{k} = {v!r}\n" for k, v in self.limits.items())
                + ("d.port_free = lambda port: True\n" if lie else "")
                + "sys.exit(d.main(sys.argv[1:]))")
        return [sys.executable, "-c", code, *args]

    def started(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def popen(self):
        return subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)


@pytest.fixture
def box(tmp_path, monkeypatch):
    b = Box(tmp_path, monkeypatch)
    yield b
    for entry in b.started():       # nothing outlives a failed test
        try:
            os.kill(entry["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass


# -- the limits and the ports -------------------------------------------------------------------

def test_it_ends_by_itself_before_the_helper_would_kill_it():
    """serve_starter kills this script at its own limits; a killed script would leave the server."""
    assert stt.START_LIMIT_S + 2 * stt.STOP_WAIT_S < dictation.NATIVE_START_LIMIT_S
    assert 2 * stt.STOP_WAIT_S < dictation.NATIVE_STOP_WAIT_S


def test_its_ports_are_those_of_windows_and_never_voice_modes():
    assert list(stt.PORTS) == list(range(22022, 22042))
    assert not {2022, 2023, 8880, 8881, 8882, 9000} & set(stt.PORTS)


# -- which server: the choice of `voicemode-switch ensure` ----------------------------------------

def test_whisper_cpp_on_loopback_with_no_convert(box, monkeypatch):
    """--convert is left out: it writes each request's audio into a file."""
    monkeypatch.setattr(stt, "EXTRA_PATH", (str(box.bin),))     # launchd's PATH does not have it
    command, name = stt.engine(box.home)
    assert command(22022) == [str(box.server), "--host", "127.0.0.1", "--port", "22022", "-m", str(box.model),
                              "-l", "auto", "--inference-path", "/v1/audio/transcriptions"]
    assert name == f"whisper.cpp, {box.server}"


def test_homebrew_is_looked_at_beside_the_path():
    assert stt.EXTRA_PATH == ("/opt/homebrew/bin", "/usr/local/bin")
    assert stt.search_path({"PATH": LAUNCHD_PATH}) == LAUNCHD_PATH + ":/opt/homebrew/bin:/usr/local/bin"
    assert stt.search_path({"PATH": "/usr/local/bin:/bin"}) == "/usr/local/bin:/bin:/opt/homebrew/bin"
    assert stt.search_path({}) == "/opt/homebrew/bin:/usr/local/bin"


def _venv(folder):
    python = folder / "bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    return folder


def test_faster_whisper_stays_on_loopback_whatever_the_config_says(box, tmp_path):
    venv = _venv(tmp_path / "fw")
    box.config.write_text(f"WHISPER_CPP_MODEL={box.model}\nSTT_ENGINE=docker\nSTT_ENGINE=faster-whisper\n"
                          f"FASTER_WHISPER_VENV={venv}\nFASTER_WHISPER_HOST=0.0.0.0\nFASTER_WHISPER_MODEL=base\n")
    command, name = stt.engine(box.home)
    assert command(22023) == [str(REPO / "scripts/faster-whisper-start.sh"), str(venv), "--host", "127.0.0.1",
                              "--port", "22023", "--model", "base"]
    assert name == "faster-whisper, if its model base is already downloaded"


def test_faster_whispers_defaults_are_the_switchs(box):
    venv = _venv(box.home / ".voicemode-local/faster-whisper-venv")
    box.config.write_text("STT_ENGINE=faster-whisper\n")
    assert stt.engine(box.home)[0](22022)[1:] == [str(venv), "--host", "127.0.0.1", "--port", "22022",
                                                  "--model", "small"]


def test_a_model_folder_needs_no_download(box, tmp_path):
    venv = _venv(tmp_path / "fw")
    box.config.write_text(f"STT_ENGINE=faster-whisper\nFASTER_WHISPER_VENV={venv}\nFASTER_WHISPER_MODEL={tmp_path}\n")
    assert stt.engine(box.home)[1] == f"faster-whisper, model {tmp_path}"


@pytest.mark.parametrize("config, why", [
    (None, "WHISPER_CPP_MODEL"),
    ("KOKORO_ONNX=true\n", "WHISPER_CPP_MODEL"),
    ("WHISPER_CPP_MODEL=/nonexistent/model.bin\n", "/nonexistent/model.bin"),
    ("STT_ENGINE=faster-whisper\nFASTER_WHISPER_VENV=/nonexistent/venv\n", "/nonexistent/venv"),
    ("WHISPER_CPP_MODEL=@MODEL@\n", "whisper-server"),
])
def test_no_engine_or_model_is_said_and_starts_nothing(box, config, why):
    box.server.unlink()
    if config is None:
        box.config.unlink()
    else:
        box.config.write_text(config.replace("@MODEL@", str(box.model)))
    done = subprocess.run(box.command("--check"), capture_output=True, text=True, timeout=WAIT)
    assert done.returncode == 3 and why in done.stdout
    done = subprocess.run(box.command(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=WAIT)
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr.startswith("voicemode-local: stt_unavailable:")
    start, stop = dictation.serve_starter(box.command())        # the helper: "No local speech recognition"
    with pytest.raises(RuntimeError, match="native_stt_failed"):
        start()
    stop()


def test_check_names_the_engine_and_starts_nothing(box):
    done = subprocess.run(box.command("--check"), capture_output=True, text=True, timeout=WAIT)
    assert (done.returncode, done.stdout) == (0, f"whisper.cpp, {box.server}\n")
    assert not box.started()


# -- the contract, through the helper's own serve_starter ---------------------------------------

def test_it_starts_answers_and_is_released(box, monkeypatch, caplog):
    monkeypatch.setenv("FAKE_LOADING", "2")                     # a model still loading answers 503
    start, stop = dictation.serve_starter(box.command())
    with caplog.at_level(logging.INFO, logger="voice_mode.dictation"):
        url = start()
        assert url == f"http://127.0.0.1:{box.ports[0]}/v1"
        assert dictation.http_probe(url)
        [server] = box.started()
        assert server["offline"] == "1"                         # a model that is not there is never fetched
        stop()
        assert not alive(server["pid"])
        wait_for(lambda: "native_stt: stt_released" in caplog.text, "the codes in the log")
    assert "native_stt: stt_starting" in caplog.text
    assert "secret" not in caplog.text                          # the server's output goes nowhere


def test_a_taken_port_is_left_alone(box):
    with socket.socket() as other:
        other.bind(("127.0.0.1", box.ports[0]))
        other.listen()
        start, stop = dictation.serve_starter(box.command())
        assert start() == f"http://127.0.0.1:{box.ports[1]}/v1"
        stop()


def test_no_free_port_is_a_failure(box):
    with socket.socket() as other:
        other.bind(("127.0.0.1", box.ports[0]))
        other.listen()
        box.ports = box.ports[:1]
        done = subprocess.run(box.command(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=WAIT)
    assert done.returncode == 1 and "stt_no_port" in done.stderr and not box.started()


def test_a_helper_that_dies_while_the_model_loads_leaves_no_server(box, monkeypatch):
    monkeypatch.setenv("FAKE_LOADING", "100000")
    proc = box.popen()
    wait_for(box.started, "the server")
    proc.stdin.close()
    proc.stdout.close()                                         # the helper is gone: nobody reads
    proc.stderr.close()
    proc.wait(WAIT)
    assert not alive(box.started()[0]["pid"])


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_ends_the_server_too(box, sig):
    proc = box.popen()
    assert json.loads(proc.stdout.readline()) == {"stt": box.ports[0]}
    proc.send_signal(sig)
    proc.communicate(timeout=WAIT)
    assert not alive(box.started()[0]["pid"])


def test_a_server_that_ignores_the_stop_is_killed(box, monkeypatch):
    monkeypatch.setenv("FAKE_STUBBORN", "1")
    box.limits["STOP_WAIT_S"] = 0.3
    start, stop = dictation.serve_starter(box.command())
    start()
    stop()
    assert not alive(box.started()[0]["pid"])


def test_a_server_that_exits_is_a_failure(box, monkeypatch):
    monkeypatch.setenv("FAKE_EXIT", "0")
    proc = box.popen()
    assert proc.wait(WAIT) == 1                                 # stdin still open: nobody released it
    out, err = proc.communicate()
    assert out == "" and "stt_ended: exit code 3" in err and len(box.started()) == 1


def test_an_answer_from_another_server_is_not_taken_for_its_own(box, monkeypatch):
    """Another program took the port just after the look: it answers, and the own server ends."""
    import http.server
    import threading

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass
    other = http.server.ThreadingHTTPServer(("127.0.0.1", box.ports[0]), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("FAKE_EXIT", "1.2")                  # ends after the first look, before the second
        box.limits["LOOK_S"] = 1.0
        proc = subprocess.Popen(box.command(lie=True), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        assert proc.wait(WAIT) == 1
        out, err = proc.communicate()
        assert out == "" and "stt_ended" in err
    finally:
        other.shutdown()
        other.server_close()


def test_a_server_that_never_answers_ends_at_the_limit(box, monkeypatch):
    monkeypatch.setenv("FAKE_LOADING", "100000")
    box.limits["START_LIMIT_S"] = 1.0
    start, stop = dictation.serve_starter(box.command())
    with pytest.raises(RuntimeError, match="native_stt_failed exit"):
        start()
    stop()
    wait_for(lambda: not alive(box.started()[0]["pid"]), "the server's end")


def test_a_server_that_dies_later_ends_the_script(box):
    """The next request is refused, and the helper starts a new one at the next press."""
    proc = box.popen()
    proc.stdout.readline()
    os.kill(box.started()[0]["pid"], signal.SIGKILL)
    assert proc.wait(WAIT) == 1
    assert "stt_ended" in proc.communicate()[1]


def test_the_helper_starts_releases_when_idle_and_starts_again(box, monkeypatch):
    """The whole way from the environment: native_from_env, a press, idle, a press again."""
    monkeypatch.setenv(dictation.NATIVE_COMMAND_SETTING, json.dumps(box.command()))
    native = dictation.native_from_env()
    native.press()
    assert native.url() == f"http://127.0.0.1:{box.ports[0]}/v1"
    native._last -= dictation.NATIVE_IDLE_S
    assert native.idle_check() is True
    assert not alive(box.started()[0]["pid"])
    native.press()
    native.url()
    native.close()                                              # the helper ends
    assert len(box.started()) == 2 and not alive(box.started()[1]["pid"])
