"""patches/dictation.py: choosing a loopback speech server that answers (Task 3).

SAFETY: no real ~/.voicemode and no real server. Probes are spies, or a local http.server on an
ephemeral loopback port.
"""
import http.server
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation  # noqa: E402
import dictation_voice_home as vh  # noqa: E402
from dictation import candidates, http_probe, pick, recogniser  # noqa: E402
from dictation_core import RATE  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def settings(**values):
    return lambda name, default=None: values.get(name, default)


class Spy:
    def __init__(self, alive=(), slow=None):
        self.alive, self.calls, self.slow = set(alive), [], slow or {}

    def __call__(self, url):
        self.calls.append(url)
        time.sleep(self.slow.get(url, 0))
        return url in self.alive


A, B = "http://127.0.0.1:2022/v1", "http://localhost:2023/v1"


# -- candidates -------------------------------------------------------------------------------

def test_candidates_dictate_urls_win_and_are_loopback_only(monkeypatch):
    s = settings(VOICEMODE_DICTATE_STT_URLS=f"https://api.openai.com/v1, {B}",
                 VOICEMODE_STT_BASE_URLS=A)
    assert candidates(s, None) == [B]


def test_candidates_local_then_home_without_duplicates_or_remote(monkeypatch):
    s = settings(VOICEMODE_STT_BASE_URLS=f"https://api.openai.com/v1,{A},http://10.0.0.5:2022/v1")
    monkeypatch.setattr(vh, "home_setting",
                        lambda home, name: f"{A}/,{B},http://0.0.0.0:2022/v1,http://[::1]:9/v1")
    assert candidates(s, Path("/nowhere")) == [A, B, "http://[::1]:9/v1"]


def test_candidates_without_a_home_reads_no_home(monkeypatch):
    def boom(*_a):
        raise AssertionError("read a home")
    monkeypatch.setattr(vh, "home_setting", boom)
    assert candidates(settings(VOICEMODE_STT_BASE_URLS=A), None) == [A]


@pytest.mark.parametrize("url,ok", [
    ("http://127.0.0.1:2022/v1", True), ("http://127.5.6.7/v1", True), ("http://[::1]:1", True),
    ("http://LOCALHOST:1", True), ("http://0.0.0.0:2022/v1", False),
    ("http://172.20.1.2:2022/v1", False), ("http://127.0.0.1@evil.example/v1", False),
    ("http://localhost.evil.example/v1", False), ("ftp://127.0.0.1/x", False), ("", False),
])
def test_loopback_means_loopback(url, ok):
    assert dictation._loopback(url) is ok


# -- pick -------------------------------------------------------------------------------------

def test_remote_first_entry_is_never_probed():
    spy = Spy(alive=[A])
    assert pick(candidates(settings(VOICEMODE_STT_BASE_URLS=f"https://api.openai.com/v1,{A}"),
                           None), spy, Clock(), cache={}) == A
    assert spy.calls == [A]


def test_first_dead_second_alive_kept_30_s_then_probed_again():
    clock, cache, spy = Clock(), {}, Spy(alive=[B])
    assert pick([A, B], spy, clock, cache=cache) == B
    n = len(spy.calls)
    clock.t += 29.9
    assert pick([A, B], spy, clock, cache=cache) == B
    assert len(spy.calls) == n                      # kept: no probe
    clock.t += 0.2
    assert pick([A, B], spy, clock, cache=cache) == B
    assert len(spy.calls) > n                       # after 30 s: probed again


def test_none_alive_is_none_and_not_kept():
    clock, cache, spy = Clock(), {}, Spy()
    assert pick([A, B], spy, clock, cache=cache) is None
    spy.alive.add(A)
    assert pick([A, B], spy, clock, cache=cache) == A   # next press looks again


def test_order_is_kept_when_the_first_answers_late_but_in_time():
    spy = Spy(alive=[A, B], slow={A: 0.2})
    assert pick([A, B], spy, Clock(), cache={}) == A


def test_slow_answer_after_1_s_is_not_picked_and_pick_is_quick():
    spy = Spy(alive=[A], slow={A: 1.0})
    t = time.monotonic()
    assert pick([A], spy, Clock(), cache={}) is None
    assert time.monotonic() - t < 0.6


def test_a_slow_first_does_not_hold_back_a_later_alive_past_the_budget():
    spy = Spy(alive=[A, B], slow={A: 1.0})
    t = time.monotonic()
    assert pick([A, B], spy, Clock(), cache={}) == B
    assert time.monotonic() - t < 0.6


def test_a_raising_probe_counts_as_dead():
    def probe(url):
        if url == A:
            raise RuntimeError("x")
        return True
    assert pick([A, B], probe, Clock(), cache={}) == B


# -- the real probe ---------------------------------------------------------------------------

class _Health(http.server.BaseHTTPRequestHandler):
    status, seen = 200, []

    def do_GET(self):
        _Health.seen.append(self.path)
        self.send_response(_Health.status)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_a):
        pass


@pytest.fixture
def health():
    _Health.status, _Health.seen = 200, []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("suffix", ["/v1", "/v1/", ""])
def test_probe_gets_health_without_v1(health, suffix):
    assert http_probe(f"http://127.0.0.1:{health}{suffix}") is True
    assert _Health.seen == ["/health"]


@pytest.mark.parametrize("status,ok", [(200, True), (204, True), (404, False), (503, False)])
def test_probe_counts_only_2xx(health, status, ok):
    _Health.status = status
    assert http_probe(f"http://127.0.0.1:{health}/v1") is ok


def test_probe_nothing_listening_is_false():
    assert http_probe("http://127.0.0.1:9/v1") is False


def test_probe_ignores_proxy_environment(health, monkeypatch):
    seen = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        for name in ("HTTP_PROXY", "http_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{srv.server_address[1]}")
        assert http_probe(f"http://127.0.0.1:{health}/v1") is True
        assert _Health.seen == ["/health"] and seen == []
    finally:
        srv.shutdown()
        srv.server_close()


# -- the recogniser uses pick, and a failure forgets the pick ----------------------------------

def test_a_failed_transcription_drops_the_pick_so_the_next_press_probes(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", f"{A},{B}")
    monkeypatch.delenv("VOICEMODE_DICTATE_VOICE_HOME", raising=False)
    spy = Spy(alive=[A])
    made, fail = [], [True]

    def fake_http(url, *a, **k):
        made.append(url)

        def rec(audio):
            if fail[0]:
                raise OSError("down")
            return "ok"
        return rec
    monkeypatch.setattr(dictation, "http_recogniser", fake_http)
    rec = recogniser(tmp_path, probe=spy, cache={})
    audio = np.zeros(RATE, dtype=np.int16)
    with pytest.raises(OSError):
        rec(audio)
    spy.alive = {B}                       # A went down, B is up
    fail[0] = False
    assert rec(audio) == "ok"
    assert made == [A, B]                 # re-probed after the failure, and picked B
    n = len(spy.calls)
    rec(audio)
    assert len(spy.calls) == n            # kept again


def test_no_server_alive_raises_so_the_turn_says_it_did_not_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    rec = recogniser(tmp_path, probe=Spy(), cache={})
    with pytest.raises(ConnectionError):
        rec(np.zeros(RATE, dtype=np.int16))


def test_recogniser_is_none_without_candidates_and_without_a_voice_home(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", "https://api.openai.com/v1")
    monkeypatch.delenv("VOICEMODE_DICTATE_VOICE_HOME", raising=False)
    assert recogniser(tmp_path, probe=Spy(), cache={}) is None


# -- fix round 1 -------------------------------------------------------------------------------

def test_transcription_redirect_is_a_failure_and_the_target_sees_nothing(monkeypatch):
    seen = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append("GET")
            self.send_response(200); self.end_headers()

        def do_POST(self):
            seen.append("POST")
            self.send_response(200); self.end_headers()

        def log_message(self, *_a):
            pass
    target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_address[1]}/x")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_a):
            pass
    red = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    for srv in (target, red):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", f"http://127.0.0.1:{red.server_address[1]}/v1")
        monkeypatch.delenv("VOICEMODE_DICTATE_VOICE_HOME", raising=False)
        cache = {}
        rec = recogniser(Path("/nonexistent-home"), probe=lambda u: True, cache=cache)
        with pytest.raises(Exception):
            rec(np.zeros(RATE, dtype=np.int16))
        assert seen == []
        assert not cache            # the failure dropped the pick
    finally:
        for srv in (target, red):
            srv.shutdown(); srv.server_close()


def test_home_unreachable_at_start_is_found_on_a_later_pick_miss(monkeypatch, tmp_path):
    monkeypatch.delenv("VOICEMODE_STT_BASE_URLS", raising=False)
    monkeypatch.setenv("VOICEMODE_DICTATE_VOICE_HOME", str(tmp_path / "wsl"))
    reads = []
    state = {"up": False}

    def home_setting(home, name):
        reads.append(name)
        return A if state["up"] else None
    monkeypatch.setattr(vh, "home_setting", home_setting)
    clock = Clock()
    made = []
    monkeypatch.setattr(dictation, "http_recogniser",
                        lambda url, *a, **k: (made.append(url), lambda audio: "ok")[1])
    rec = recogniser(tmp_path, probe=Spy(alive=[A]), cache={}, clock=clock)
    assert rec is not None                       # a home is configured: it may appear later
    audio = np.zeros(RATE, dtype=np.int16)
    with pytest.raises(ConnectionError):
        rec(audio)
    state["up"] = True
    n = len(reads)
    with pytest.raises(ConnectionError):         # inside 30 s: no new home read
        rec(audio)
    assert len(reads) == n
    clock.t += 30.1
    assert rec(audio) == "ok" and made == [A]


def test_pick_and_forget_race_never_raises():
    cache, errors = {}, []
    stop = threading.Event()

    def hammer():
        try:
            while not stop.is_set():
                dictation.forget(cache)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    t = threading.Thread(target=hammer)
    t.start()
    try:
        for _ in range(300):
            pick([A], lambda u: True, time.monotonic, cache=cache)
            dictation.kept(cache, time.monotonic)
    finally:
        stop.set(); t.join()
    assert errors == []


# -- a Mac: only a server that keeps the audio in memory (review of Task 14) ----------------------

FASTER = b'{"status": "ok", "engine": "faster-whisper", "model": "small"}'
WHISPER_CPP = b'{"status":"ok"}'


@pytest.fixture
def server():
    """A speech server whose /health body can be set; `asked` holds the transcription requests."""
    class Server(http.server.BaseHTTPRequestHandler):
        body, asked = WHISPER_CPP, []

        def _send(self, body):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(self.body)

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.asked.append(self.path)
            self._send(b'{"text": "hello"}')

        def log_message(self, *_a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Server.url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    yield Server
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("body, reused", [
    (FASTER, True), (WHISPER_CPP, False), (b"", False), (b"not json", False), (b"[]", False),
    (b'{"engine": "whisper.cpp"}', False), (b'{"engine": null}', False)])
def test_on_a_mac_only_faster_whisper_is_reused(server, body, reused):
    """whisper.cpp as voice mode starts it (--convert) writes the audio into a file."""
    server.body = body
    s = settings(VOICEMODE_STT_BASE_URLS=server.url)
    assert dictation.speech_probe(s, mac=True)(server.url) is reused
    assert dictation.speech_probe(s, mac=False)(server.url) is True         # Windows, Linux: as before


def test_on_a_mac_a_server_the_user_named_for_dictation_is_used(server):
    s = settings(VOICEMODE_DICTATE_STT_URLS=f"http://127.0.0.1:9/v1, {server.url}/", VOICEMODE_STT_BASE_URLS=A)
    assert dictation.speech_probe(s, mac=True)(server.url) is True


def test_on_a_mac_only_the_named_server_is_exempt(server):
    """The list the helper holds can be 30 s older than the setting."""
    s = settings(VOICEMODE_DICTATE_STT_URLS="http://127.0.0.1:9/v1")
    assert dictation.speech_probe(s, mac=True)(server.url) is False


def test_the_platform_decides_by_default(server, monkeypatch):
    s = settings(VOICEMODE_STT_BASE_URLS=server.url)
    for name, reused in (("darwin", False), ("linux", True), ("win32", True)):
        monkeypatch.setattr(dictation, "sys", SimpleNamespace(platform=name))   # not the real sys
        assert dictation.speech_probe(s)(server.url) is reused


@pytest.mark.parametrize("platform, body, own", [
    ("darwin", WHISPER_CPP, True), ("darwin", FASTER, False), ("linux", WHISPER_CPP, False)])
def test_the_recogniser_sends_a_mac_no_audio_to_voice_modes_whisper_cpp(server, monkeypatch, tmp_path,
                                                                        platform, body, own):
    for name in ("VOICEMODE_DICTATE_STT_URLS", "VOICEMODE_DICTATE_VOICE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", server.url)
    server.body = body
    started = []

    class Native:
        def url(self):
            started.append(1)
            raise dictation.NoLocalSpeech("stand-in")
        idle_check = close = press = begin = lambda self: None
    rec = recogniser(tmp_path, cache={}, native=Native())
    monkeypatch.setattr(dictation, "sys", SimpleNamespace(platform=platform))
    audio = np.zeros(RATE, dtype=np.int16)
    if own:
        with pytest.raises(dictation.NoLocalSpeech):
            rec(audio)
    else:
        assert rec(audio) == "hello"
    assert (bool(started), bool(server.asked)) == (own, not own)
