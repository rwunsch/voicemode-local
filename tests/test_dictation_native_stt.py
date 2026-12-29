"""patches/dictation.py: the native speech server as the last resort (dictation standalone, Task 4).

When no loopback speech server answers (Task 3's pick is None), the helper starts the install's
own whisper.cpp through `voicemode_native.py serve --stt-only` (a lease for STT alone, through
vml_supervisor) and releases it after 10 minutes with no dictation.

SAFETY: no real ~/.voicemode, no real service. start and stop are fakes; serve_starter runs a
tiny stand-in Python child that prints a port line. The supervisor side (the lease for STT only,
two pids, a crashed helper's lease) is in tests/test_supervisor_services.py and
tests/test_supervisor_host.py; the serve command in tests/test_voicemode_native.py.
"""
import json
import logging
import sys
import threading
import time
import urllib.error
from pathlib import Path

import numpy as np
import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation  # noqa: E402
from dictation import NO_LOCAL_STT, NativeSpeech, recogniser  # noqa: E402
from dictation_core import RATE  # noqa: E402

from test_dictation import Harness, make_turn, speech, released_after  # noqa: E402,F401
from test_dictation import made  # noqa: E402,F401 (fixture)

WAIT = 5.0
A = "http://127.0.0.1:2022/v1"
NATIVE = "http://127.0.0.1:22022/v1"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Spy:
    def __init__(self, alive=()):
        self.alive, self.calls = set(alive), []

    def __call__(self, url):
        self.calls.append(url)
        return url in self.alive


class FakeStart:
    """start() -> url; waits for `gate` when given; `fail` raises. Records the thread it ran on."""

    def __init__(self, gate=None, fail=None):
        self.gate, self.fail = gate, fail
        self.calls, self.threads, self.stops = 0, [], 0
        self.lock = threading.Lock()

    def start(self):
        with self.lock:
            self.calls += 1
        self.threads.append(threading.current_thread().name)
        if self.gate is not None:
            assert self.gate.wait(WAIT)
        if self.fail:
            raise self.fail
        return NATIVE

    def stop(self):
        with self.lock:
            self.stops += 1


def _wait(cond, what):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in ("VOICEMODE_DICTATE_VOICE_HOME", "VOICEMODE_DICTATE_STT_URLS", "VOICEMODE_STT_BASE_URLS",
                 "VOICEMODE_DICTATE_STT_COMMAND"):
        monkeypatch.delenv(name, raising=False)
    made = []

    def fake_http(url, *a, **k):
        made.append(url)
        return lambda audio: f"text from {url}"
    monkeypatch.setattr(dictation, "http_recogniser", fake_http)
    return made


AUDIO = np.zeros(RATE, dtype=np.int16)


# -- NativeSpeech ---------------------------------------------------------------------------------

def test_constants():
    assert (dictation.NATIVE_WAIT_S, dictation.NATIVE_IDLE_S) == (20.0, 600.0)


def test_url_starts_once_on_its_own_thread_for_many_callers():
    gate = threading.Event()
    fake = FakeStart(gate=gate)
    native = NativeSpeech(fake.start, fake.stop, Clock())
    got = []
    callers = [threading.Thread(target=lambda: got.append(native.url())) for _ in range(3)]
    for t in callers:
        t.start()
    _wait(lambda: fake.calls == 1, "the start")
    gate.set()
    for t in callers:
        t.join(WAIT)
    assert got == [NATIVE] * 3 and fake.calls == 1
    assert fake.threads == ["dictation-native-stt"]


def test_a_failed_start_is_no_local_speech_and_the_next_press_tries_again():
    fake = FakeStart(fail=RuntimeError("serve exited"))
    native = NativeSpeech(fake.start, fake.stop, Clock())
    with pytest.raises(dictation.NoLocalSpeech):
        native.url()
    with pytest.raises(dictation.NoLocalSpeech):   # the same press (live words): not tried again
        native.url()
    assert fake.calls == 1
    fake.fail = None
    native.press()                                 # the next press
    assert native.url() == NATIVE and fake.calls == 2


def test_a_start_still_running_after_the_wait_is_a_timeout_not_a_second_start():
    gate = threading.Event()
    fake = FakeStart(gate=gate)
    native = NativeSpeech(fake.start, fake.stop, Clock(), wait_s=0.05)
    with pytest.raises(TimeoutError):
        native.url()
    gate.set()
    _wait(lambda: native.url() == NATIVE, "the late start")
    assert fake.calls == 1


def test_no_turn_for_600_s_stops_once_and_a_press_after_starts_again():
    clock = Clock()
    fake = FakeStart()
    native = NativeSpeech(fake.start, fake.stop, clock)
    assert native.url() == NATIVE
    clock.t += 599.0
    assert native.idle_check() is False and fake.stops == 0
    clock.t += 1.0
    assert native.idle_check() is True and fake.stops == 1
    clock.t += 1000.0
    assert native.idle_check() is False and fake.stops == 1
    assert native.url() == NATIVE and fake.calls == 2


def test_a_turn_keeps_it_running():
    clock = Clock()
    fake = FakeStart()
    native = NativeSpeech(fake.start, fake.stop, clock)
    native.url()
    clock.t += 500.0
    native.url()
    clock.t += 500.0
    assert native.idle_check() is False and fake.stops == 0


def test_idle_never_stops_what_was_not_started_and_close_stops_once():
    fake = FakeStart()
    native = NativeSpeech(fake.start, fake.stop, Clock())
    native.idle_check()
    native.close()
    assert fake.stops == 0
    with pytest.raises(dictation.NoLocalSpeech):   # closed is closed: the helper is ending
        native.url()
    assert fake.calls == 0
    native = NativeSpeech(fake.start, fake.stop, Clock())
    native.url()
    native.close()
    native.close()
    assert fake.stops == 1


def test_close_during_a_start_stops_what_the_start_brings_up():
    gate = threading.Event()
    fake = FakeStart(gate=gate)
    native = NativeSpeech(fake.start, fake.stop, Clock())
    native.begin()
    _wait(lambda: fake.calls == 1, "the start")
    native.close()
    gate.set()
    _wait(lambda: fake.stops >= 1, "the stop after the late start")


# -- the recogniser: Task 3 first, the native server only when none answers ---------------------

def test_a_server_that_answers_means_the_native_one_is_never_started(env, monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    fake = FakeStart()
    rec = recogniser(tmp_path, probe=Spy(alive=[A]), cache={},
                     native=NativeSpeech(fake.start, fake.stop, Clock()))
    rec.prepare()
    assert rec(AUDIO) == f"text from {A}"
    time.sleep(0.05)
    assert fake.calls == 0 and env == [A]


def test_none_answering_uses_the_native_server(env, monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    fake = FakeStart()
    spy = Spy()
    rec = recogniser(tmp_path, probe=spy, cache={}, native=NativeSpeech(fake.start, fake.stop, Clock()))
    assert rec(AUDIO) == f"text from {NATIVE}"
    assert fake.calls == 1 and env == [NATIVE]
    n = len(spy.calls)
    rec(AUDIO)                                      # within 30 s: no probing again each request
    assert len(spy.calls) == n


def test_prepare_starts_the_native_server_at_the_press_on_its_own_thread(env, monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    gate = threading.Event()
    fake = FakeStart(gate=gate)
    rec = recogniser(tmp_path, probe=Spy(), cache={}, native=NativeSpeech(fake.start, fake.stop, Clock()))
    began = time.monotonic()
    rec.prepare()
    assert time.monotonic() - began < 0.1           # returns at once, the probe too is on a thread
    _wait(lambda: fake.calls == 1, "the native start")
    gate.set()


def test_a_configured_native_install_makes_dictation_work_with_no_other_server(env, monkeypatch, tmp_path):
    """Task 3 gave None ("no_local_stt") with no candidate and no voice home. With the native
    command in the environment there is a recogniser: the native server."""
    monkeypatch.setenv("VOICEMODE_DICTATE_STT_COMMAND", json.dumps(["python", "voicemode_native.py", "serve"]))
    assert callable(recogniser(tmp_path, probe=Spy(), cache={}))
    monkeypatch.delenv("VOICEMODE_DICTATE_STT_COMMAND")
    assert recogniser(tmp_path, probe=Spy(), cache={}) is None


@pytest.mark.parametrize("value", ["", "not json", "[]", '"python"', "[1, 2]"])
def test_a_bad_native_command_is_no_native_server(env, monkeypatch, value):
    monkeypatch.setenv("VOICEMODE_DICTATE_STT_COMMAND", value)
    assert dictation.native_from_env() is None


def test_the_native_command_is_read_from_the_environment_only(env, monkeypatch, tmp_path):
    """A settings file must not name a program to run."""
    (tmp_path / ".voicemode").mkdir(exist_ok=True)
    (tmp_path / ".voicemode" / "voicemode.env").write_text(
        'VOICEMODE_DICTATE_STT_COMMAND=["python", "x"]\n', encoding="utf-8")
    (tmp_path / "voicemode.env").write_text('VOICEMODE_DICTATE_STT_COMMAND=["python", "x"]\n', encoding="utf-8")
    assert dictation.native_from_env() is None


# -- the turn ---------------------------------------------------------------------------------

def _native_turn(made, env, monkeypatch, tmp_path, fake):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    rec = recogniser(tmp_path, probe=Spy(), cache={}, native=NativeSpeech(fake.start, fake.stop, Clock()))
    return make_turn(made, recognise=rec)


def test_none_found_recording_starts_at_once_and_the_final_request_waits_for_the_start(
        made, env, monkeypatch, tmp_path):
    gate = threading.Event()
    fake = FakeStart(gate=gate)
    h = _native_turn(made, env, monkeypatch, tmp_path, fake)
    h.d.press()
    h.wait_state("listening")
    _wait(lambda: fake.calls == 1, "the native start")
    assert h.mic.opened == 1                        # recording did not wait for the start
    assert fake.threads == ["dictation-native-stt"]
    h.wait_state("writing")
    time.sleep(0.1)
    assert h.keyboard.typed == []                   # the final request is waiting for the server
    gate.set()
    done = h.wait_state("done")
    assert done["text"] == f"text from {NATIVE}" and fake.calls == 1


def test_a_failed_native_start_says_no_local_speech_recognition(made, env, monkeypatch, tmp_path):
    fake = FakeStart(fail=RuntimeError("serve exited"))
    h = _native_turn(made, env, monkeypatch, tmp_path, fake)
    h.d.press()
    problem = h.wait_state("problem")
    assert problem["message"] == NO_LOCAL_STT and h.keyboard.typed == []
    assert fake.calls == 1                          # live words did not retry it in the same press


# -- serve_starter: the real start and stop, against a stand-in child ----------------------------

CHILD = r"""
import json, sys
sys.stdout.write(json.dumps({"stt": int(sys.argv[1])}) + "\n"); sys.stdout.flush()
sys.stderr.write("voicemode-local: host_started: host 4242\n"); sys.stderr.flush()
sys.stdin.read()
open(sys.argv[2], "w").write("released")
"""


def test_serve_starter_returns_the_loopback_url_and_stop_ends_the_lease_holder(tmp_path, caplog):
    done = tmp_path / "released"
    start, stop = dictation.serve_starter([sys.executable, "-c", CHILD, "22023", str(done)])
    with caplog.at_level(logging.INFO, logger="voice_mode.dictation"):
        assert start() == "http://127.0.0.1:22023/v1"
        stop()
    assert done.read_text() == "released"           # stdin closed: serve releases its lease
    _wait(lambda: "native_stt: host_started" in caplog.text, "the code in the log")
    assert "host 4242" not in caplog.text           # codes only, never the detail


def test_serve_starter_a_child_that_exits_without_a_port_is_a_failure(tmp_path):
    start, stop = dictation.serve_starter([sys.executable, "-c", "import sys; sys.exit(3)"])
    with pytest.raises(RuntimeError, match="native_stt_failed"):
        start()
    stop()


def test_serve_starter_a_child_that_never_answers_is_stopped_after_the_limit(tmp_path):
    start, stop = dictation.serve_starter([sys.executable, "-c", "import time; time.sleep(30)"],
                                          timeout=0.3)
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="native_stt_failed"):
        start()
    assert time.monotonic() - began < 5


@pytest.mark.parametrize("line", ['{"stt": "x"}', '{"tts": 1}', "nope", '{"stt": 99999}'])
def test_serve_starter_refuses_a_bad_port_line(line):
    child = f"print({line!r}, flush=True); import sys; sys.stdin.read()"
    start, stop = dictation.serve_starter([sys.executable, "-c", child], timeout=WAIT)
    with pytest.raises(RuntimeError, match="native_stt_failed"):
        start()
    stop()


# -- run(): the idle look and the release at the end ----------------------------------------------

def test_run_looks_for_idle_and_releases_at_the_end(monkeypatch, tmp_path):
    from test_dictation_endpoint import FakeKeys, SpyDictation, _no_mic, posix  # noqa: F401
    if not hasattr(__import__("socket"), "AF_UNIX"):
        pytest.skip("AF_UNIX socket")
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(dictation, "IDLE_LOOK_S", 0.05)
    looks, closed = [], []

    def recognise(audio):
        return ""
    recognise.idle_check = lambda: looks.append(1) or False
    recognise.close = lambda: closed.append(1)
    stop, ready = threading.Event(), threading.Event()
    keys = FakeKeys()
    t = threading.Thread(target=dictation.run, args=(keys,), kwargs=dict(
        base=tmp_path, mic=_no_mic, recognise=recognise, voice_state=lambda: "free", stop=stop,
        ready=ready.set, dictation=SpyDictation()), daemon=True)
    t.start()
    assert ready.wait(WAIT)
    _wait(lambda: len(looks) >= 2, "two idle looks")
    stop.set()
    t.join(WAIT)
    assert closed == [1]


def test_run_stops_the_keys_and_the_endpoint_before_the_speech_server_release(monkeypatch, tmp_path):
    """Review of Task 4: the release can wait NATIVE_STOP_WAIT_S twice; the shortcut and the
    endpoint go first, so a stop does not keep them for that long."""
    from test_dictation_endpoint import FakeKeys, SpyDictation, _no_mic  # noqa: F401
    if not hasattr(__import__("socket"), "AF_UNIX"):
        pytest.skip("AF_UNIX socket")
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path))
    order = []
    real_close = dictation.Endpoint.close

    def endpoint_close(self, *args, **kwargs):
        order.append("endpoint")
        return real_close(self, *args, **kwargs)
    monkeypatch.setattr(dictation.Endpoint, "close", endpoint_close)

    class Keys(FakeKeys):
        def stop(self):
            order.append("keys")
            super().stop()

    def recognise(audio):
        return ""
    recognise.idle_check = lambda: False
    recognise.close = lambda: order.append("speech")
    stop, ready = threading.Event(), threading.Event()
    t = threading.Thread(target=dictation.run, args=(Keys(),), kwargs=dict(
        base=tmp_path, mic=_no_mic, recognise=recognise, voice_state=lambda: "free", stop=stop,
        ready=ready.set, dictation=SpyDictation()), daemon=True)
    t.start()
    assert ready.wait(WAIT)
    stop.set()
    t.join(WAIT)
    assert order == ["keys", "endpoint", "speech"]


# -- live words while the native server starts (review of Task 4) -------------------------------

def test_a_preview_never_waits_for_a_native_start_still_running(env, monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    gate = threading.Event()
    fake = FakeStart(gate=gate)
    rec = recogniser(tmp_path, probe=Spy(), cache={}, native=NativeSpeech(fake.start, fake.stop, Clock()))
    rec.prepare()
    _wait(lambda: fake.calls == 1, "the native start")
    began = time.monotonic()
    with pytest.raises(dictation.NativeStarting):
        rec.live_words(AUDIO)
    assert time.monotonic() - began < 0.5           # no wait for the start
    assert fake.calls == 1 and env == []            # no second start, no request
    gate.set()
    _wait(lambda: rec.live_words(AUDIO) == f"text from {NATIVE}" if _ready(rec) else False, "the ready server")
    assert fake.calls == 1


def _ready(rec):
    try:
        rec.live_words(AUDIO)
        return True
    except dictation.NativeStarting:
        return False


def test_live_words_use_the_recognisers_preview_and_a_starting_server_is_skipped(made, caplog):
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    finals, previews = [], []

    def recognise(audio):
        finals.append(len(audio))
        return "hello world"

    asked = threading.Event()

    def preview(audio):
        previews.append(len(audio))
        asked.set()
        raise dictation.NativeStarting("still starting")
    recognise.live_words = preview
    ref = []

    def on_block(i):
        if i == 14:
            assert asked.wait(WAIT)
            ref[0].d.release()
    h = made(script=speech(1.5), on_block=on_block, recognise=recognise)
    ref.append(h)
    h.d.press()
    done = h.wait_state("done")
    assert done["text"] == "hello world"
    assert previews and len(finals) == 1            # live words asked live_words, never the final path
    _wait(lambda: any("dictation turn:" in r.getMessage() for r in caplog.records), "the turn line")
    line = [r.getMessage() for r in caplog.records if "dictation turn:" in r.getMessage()][-1]
    assert "previews=0" in line                     # a skipped preview is not counted


# -- the native speech server dies after it was ready (final review A-I1) ------------------------

def _refused():
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def _dying(env, monkeypatch, tmp_path, error):
    """A recogniser on a native server whose requests raise error() while dead[0] is set."""
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", A)
    dead = [False]

    def http(url, *a, **k):
        def ask(audio):
            if dead[0]:
                raise error()
            return f"text from {url}"
        return ask
    monkeypatch.setattr(dictation, "http_recogniser", http)
    fake = FakeStart()
    rec = recogniser(tmp_path, probe=Spy(), cache={}, native=NativeSpeech(fake.start, fake.stop, Clock()))
    rec.prepare()
    assert rec(AUDIO) == f"text from {NATIVE}"
    return rec, fake, dead


@pytest.mark.parametrize("error", [_refused, lambda: ConnectionResetError(104, "reset")])
def test_a_native_server_that_died_is_released_and_the_next_press_starts_it_again(env, monkeypatch, tmp_path,
                                                                                 error):
    rec, fake, dead = _dying(env, monkeypatch, tmp_path, error)
    dead[0] = True
    with pytest.raises((urllib.error.URLError, ConnectionError)):
        rec(AUDIO)
    _wait(lambda: fake.stops == 1, "the old child's release")
    assert fake.calls == 1                          # not started again by the same press
    with pytest.raises(dictation.NoLocalSpeech):
        rec(AUDIO)
    assert fake.calls == 1
    dead[0] = False
    rec.prepare()                                   # the next press
    _wait(lambda: fake.calls == 2, "the second start")
    assert rec(AUDIO) == f"text from {NATIVE}"
    assert (fake.calls, fake.stops) == (2, 1)


@pytest.mark.parametrize("error", [lambda: urllib.error.HTTPError(NATIVE, 500, "busy", {}, None),
                                   lambda: TimeoutError("slow"),
                                   lambda: urllib.error.URLError(TimeoutError("slow")),
                                   lambda: ValueError("no JSON")])
def test_a_native_server_that_answers_badly_or_slowly_is_kept(env, monkeypatch, tmp_path, error):
    rec, fake, dead = _dying(env, monkeypatch, tmp_path, error)
    dead[0] = True
    with pytest.raises(Exception):
        rec(AUDIO)
    dead[0] = False
    rec.prepare()
    assert rec(AUDIO) == f"text from {NATIVE}"
    assert (fake.calls, fake.stops) == (1, 0)


def test_a_late_failure_of_an_earlier_native_url_leaves_the_new_one_alone():
    fake = FakeStart()
    native = NativeSpeech(fake.start, fake.stop, Clock())
    assert native.url() == NATIVE
    assert native.lost("http://127.0.0.1:22023/v1") is False
    assert native.url() == NATIVE and (fake.calls, fake.stops) == (1, 0)


def test_losing_the_native_server_does_not_wait_for_its_release():
    gate = threading.Event()
    fake = FakeStart()
    native = NativeSpeech(fake.start, lambda: gate.wait(WAIT), Clock())
    native.url()
    began = time.monotonic()
    assert native.lost(NATIVE) is True
    assert time.monotonic() - began < 0.5
    gate.set()
