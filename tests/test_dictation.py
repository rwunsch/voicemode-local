"""patches/dictation.py: the dictation turn, driven only by fakes.

No audio device, network (except a local http.server for http_recogniser) or keys. Time is a
fake clock that the fakes and the tests move; no real sleep is longer than a few milliseconds.
"""
import contextlib
import http.server
import json
import logging
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation  # noqa: E402
from dictation import (  # noqa: E402
    CLEAR_S, FINAL_TIMEOUT_S, KEYS_WAIT_S, PREVIEW_TIMEOUT_S, TAIL_S, Dictation, http_recogniser,
    speech_url,
)
from dictation_core import MAX_S, RATE, SILENT_PEAK  # noqa: E402

LOUD = SILENT_PEAK + 400
WAIT = 5.0  # real seconds a test waits for a thread before it fails
# live words see at most the 1.5 s spoken before the release; the final request has the tail too
FINAL_MIN = int(1.7 * RATE)


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.t

    def advance(self, s):
        with self.lock:
            self.t += s


def tiny_sleep(_s):
    time.sleep(0.001)


def block(seconds, peak=LOUD):
    a = np.zeros(int(seconds * RATE), dtype=np.int16)
    if len(a):
        a[len(a) // 2] = peak
    return a


class Mic:
    """Yields `script` blocks, then quiet 0.05 s blocks forever; each block moves the clock.

    `on_block(i)` runs in the worker after block i (0-based) is yielded: tests release there.
    `gate` (an Event) is waited on before the microphone opens. `fail_open` / `fail_after`
    raise OSError, as an unplugged microphone does.
    """

    def __init__(self, clock, script=(), on_block=None, gate=None, fail_open=False, fail_after=None):
        self.clock, self.script, self.on_block = clock, list(script), on_block
        self.gate, self.fail_open, self.fail_after = gate, fail_open, fail_after
        self.opened = 0

    @contextlib.contextmanager
    def __call__(self):
        if self.gate is not None:
            assert self.gate.wait(WAIT)
        self.opened += 1
        if self.fail_open:
            raise OSError("no device")
        yield self._blocks()

    def _blocks(self):
        i = 0
        while True:
            if self.fail_after is not None and i >= self.fail_after:
                raise OSError("device gone")
            if i < len(self.script):
                b = self.script[i]
            else:  # quiet blocks, paced so a test can act while the turn listens
                b = block(0.05, 0)
                time.sleep(0.001)
            self.clock.advance(len(b) / RATE)
            yield b
            if self.on_block:
                self.on_block(i)
            i += 1


class Recogniser:
    """Returns `final` for a call with `final_len` samples or more, else `preview`."""

    def __init__(self, final="hello world", preview="hello", final_len=None, fail=None):
        self.final, self.preview, self.final_len, self.fail = final, preview, final_len, fail
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, audio):
        with self.lock:
            self.calls.append(len(audio))
        if self.fail:
            raise self.fail
        if self.final_len is not None and len(audio) < self.final_len:
            return self.preview
        return self.final


class Keyboard:
    def __init__(self, held=lambda: False, fail=None, facts=None, during=None):
        self._held, self.fail, self.facts, self.during = held, fail, facts, during
        self.typed = []
        self.cancelled = 0

    def held(self):
        return self._held()

    def cancel(self):
        self.cancelled += 1

    def type(self, text):
        if self.during:
            self.during()
        if self.fail:
            raise self.fail
        self.typed.append(text)
        return self.facts


class Harness:
    def __init__(self, mic=None, recognise="default", keyboard=None, voice="free", **mic_kw):
        self.clock = Clock()
        self.history = []
        self.cond = threading.Condition()
        self.shown = 0
        self.mic = mic or Mic(self.clock, **mic_kw)
        self.recognise = Recogniser() if recognise == "default" else recognise
        self.keyboard = keyboard or Keyboard()
        self.voice = voice
        self.d = Dictation(self.mic, self.recognise, self.keyboard, lambda: self.voice, self.show,
                           self.clock, sleep=tiny_sleep, on_change=self._changed)

    def show(self):
        self.shown += 1

    def _changed(self, status):
        with self.cond:
            self.history.append(dict(status, at=self.clock()))
            self.cond.notify_all()

    def wait_for(self, pred, what):
        with self.cond:
            ok = self.cond.wait_for(lambda: any(pred(s) for s in self.history), WAIT)
        assert ok, f"never saw {what}; history {self.history}"
        return next(s for s in self.history if pred(s))

    def wait_state(self, state, after=0):
        return self.wait_for(lambda s: s["state"] == state and s["seq"] > after, state)

    def states(self):
        out = []
        for s in self.history:
            if not out or out[-1] != s["state"]:
                out.append(s["state"])
        return out


@pytest.fixture
def made():
    harnesses = []

    def make(**kw):
        h = Harness(**kw)
        harnesses.append(h)
        return h
    yield make
    for h in harnesses:
        h.d.close()


def speech(seconds=1.5):
    return [block(0.1) for _ in range(int(seconds / 0.1))]


def released_after(n, h_ref):
    return lambda i: h_ref[0].d.release() if i == n - 1 else None


def make_turn(made, seconds=1.5, **kw):
    ref = []
    h = made(script=speech(seconds), on_block=released_after(int(seconds / 0.1), ref), **kw)
    ref.append(h)
    return h


# -- the normal turn ---------------------------------------------------------------------------

def test_constants():
    assert (TAIL_S, KEYS_WAIT_S, CLEAR_S, FINAL_TIMEOUT_S, PREVIEW_TIMEOUT_S) == (0.3, 3.0, 1.5, 60.0, 10.0)
    assert dictation.RELEASE_WAIT_S == 60.0


def test_normal_turn_listens_writes_types_once_and_clears(made):
    h = make_turn(made)
    assert h.d.status() == {"state": "idle", "text": "", "message": "", "seq": 0}
    h.d.press()
    done = h.wait_state("done")
    assert done["text"] == "hello world" and done["message"] == ""
    assert h.keyboard.typed == ["hello world "]
    assert h.shown == 1 and h.mic.opened == 1
    assert h.states()[:3] == ["listening", "writing", "done"]
    # the final request got the whole recording plus the 0.3 s tail
    assert h.recognise.calls[-1] >= int((1.5 + TAIL_S) * RATE) - 1
    h.clock.advance(CLEAR_S)
    idle = h.wait_state("idle", after=done["seq"])
    assert idle["text"] == "" and idle["message"] == ""
    assert idle["at"] - done["at"] >= CLEAR_S
    assert h.d.status()["state"] == "idle"


def test_seq_goes_up_by_one_on_every_change(made):
    h = make_turn(made)
    h.d.press()
    done = h.wait_state("done")
    h.clock.advance(CLEAR_S)
    h.wait_state("idle", after=done["seq"])
    seqs = [s["seq"] for s in h.history]
    assert seqs == list(range(1, len(seqs) + 1))
    assert h.d.status()["seq"] == seqs[-1]


def test_text_is_not_cleared_before_clear_s(made):
    h = make_turn(made)
    h.d.press()
    h.wait_state("done")
    h.clock.advance(CLEAR_S - 0.1)
    time.sleep(0.05)
    assert h.d.status()["state"] == "done" and h.d.status()["text"] == "hello world"


# -- voice chat and paused microphone -------------------------------------------------------

@pytest.mark.parametrize("voice,message", [("listening", "Voice is listening"),
                                           ("muted", "Microphone is paused")])
def test_voice_state_blocks_without_opening_the_microphone(made, voice, message):
    h = made(voice=voice)
    h.d.press()
    s = h.wait_state("problem")
    assert s["message"] == message and s["text"] == ""
    assert h.mic.opened == 0 and h.keyboard.typed == [] and h.recognise.calls == []
    assert h.shown == 1
    assert "listening" not in h.states()
    h.clock.advance(CLEAR_S)
    assert h.wait_state("idle", after=s["seq"])["message"] == ""


# -- silence -------------------------------------------------------------------------------

def test_silence_is_nothing_heard(made):
    ref = []
    h = made(script=[block(0.1, SILENT_PEAK - 1) for _ in range(20)], on_block=released_after(20, ref))
    ref.append(h)
    h.d.press()
    s = h.wait_state("problem")
    assert s["message"] == "Nothing heard"
    assert h.keyboard.typed == [] and h.recognise.calls == []


def test_empty_recognition_is_nothing_heard(made):
    h = make_turn(made, recognise=Recogniser(final="  ", preview=""))
    h.d.press()
    assert h.wait_state("problem")["message"] == "Nothing heard"
    assert h.keyboard.typed == []


# -- modifiers still held ------------------------------------------------------------------

def test_modifier_held_for_3_s_writes_nothing(made):
    clock_ref = []

    def held():
        clock_ref[0].advance(0.5)
        return True
    h = make_turn(made, keyboard=Keyboard(held=held))
    clock_ref.append(h.clock)
    start = h.clock()
    h.d.press()
    s = h.wait_state("problem")
    assert s["message"] == "Not written: let go of all keys"
    assert h.keyboard.typed == []
    assert h.clock() - start >= KEYS_WAIT_S


def test_modifier_let_go_within_3_s_writes(made):
    calls = []

    def held():
        calls.append(1)
        clock_ref[0].advance(0.5)
        return len(calls) < 4  # held for about 1.5 s
    clock_ref = []
    h = make_turn(made, keyboard=Keyboard(held=held))
    clock_ref.append(h.clock)
    h.d.press()
    assert h.wait_state("done")["text"] == "hello world"
    assert h.keyboard.typed == ["hello world "]


# -- microphone and recogniser failures; the next turn works --------------------------------

def next_turn_works(h):
    """Swap in a working microphone and recogniser and run one more turn."""
    last = h.history[-1]["seq"]
    h.clock.advance(CLEAR_S)
    h.wait_state("idle", after=last)
    h.mic.fail_open, h.mic.fail_after = False, None
    h.recognise.fail = None
    h.mic.script = speech(1.5)
    h.mic.on_block = lambda i: h.d.release() if i == 14 else None
    before = h.history[-1]["seq"]
    h.d.press()
    assert h.wait_state("done", after=before)["text"] == "hello world"
    assert h.keyboard.typed[-1] == "hello world "


def test_no_microphone_at_open(made):
    h = made(fail_open=True)
    h.d.press()
    assert h.wait_state("problem")["message"] == "No microphone"
    assert h.keyboard.typed == [] and h.recognise.calls == []
    next_turn_works(h)


def test_microphone_unplugged_during_dictation(made):
    h = made(script=speech(1.5), fail_after=8)
    h.d.press()
    assert h.wait_state("problem")["message"] == "No microphone"
    assert h.keyboard.typed == []
    next_turn_works(h)


def test_recogniser_error(made):
    h = make_turn(made, recognise=Recogniser(fail=ConnectionRefusedError("refused")))
    h.d.press()
    assert h.wait_state("problem")["message"] == "Speech recognition did not answer"
    assert h.keyboard.typed == []
    next_turn_works(h)


def test_recogniser_slower_than_60_s(made):
    gate = threading.Event()
    clock_ref = []

    class Slow(Recogniser):
        def __call__(self, audio):
            if len(audio) < FINAL_MIN:  # a live-words request: answer at once
                return "hello"
            with self.lock:
                self.calls.append(len(audio))
                first = len(self.calls) == 1
            if first:
                clock_ref[0].advance(FINAL_TIMEOUT_S + 1)
                gate.wait(WAIT)
                return "too late"
            return self.final
    h = make_turn(made, recognise=Slow())
    clock_ref.append(h.clock)
    try:
        h.d.press()
        s = h.wait_state("problem")
        assert s["message"] == "Speech recognition did not answer"
        assert h.keyboard.typed == []
    finally:
        gate.set()
    time.sleep(0.05)
    assert h.keyboard.typed == []  # the late answer is never typed
    assert all(st["text"] != "too late" for st in h.history)
    next_turn_works(h)


def test_typing_refused_says_not_written(made):
    h = make_turn(made, keyboard=Keyboard(fail=OSError("blocked")))
    h.d.press()
    assert h.wait_state("problem")["message"] == "Not written"


def test_close_cancels_a_typing_in_progress(made):
    """A stop during paced typing stops it (Keyboard.cancel), and the turn ends as closed."""
    h = None

    def close_now():
        h.d.close()
    h = make_turn(made, keyboard=Keyboard(during=close_now, facts={"insert": "type", "stopped": True}))
    h.d.press()
    h.wait_state("idle", after=1)
    assert h.keyboard.cancelled >= 1
    assert all(s["state"] != "done" for s in h.history)


def test_a_keyboard_without_cancel_is_fine_at_close(made):
    class Plain:
        def held(self):
            return False

        def type(self, text):
            pass
    h = made(keyboard=Plain())
    h.d.close()


def test_the_insert_facts_are_logged_without_words(made, caplog):
    caplog.set_level(logging.INFO)
    h = make_turn(made, keyboard=Keyboard(facts={"insert": "paste", "restored": "changed",
                                                 "lost_formats": 2, "save_s": 0.125,
                                                 "saved_bytes": 4096, "other": "x"}))
    h.d.press()
    h.wait_state("done")
    _wait_log(caplog, "result=typed")
    line = next(r.getMessage() for r in caplog.records if "result=typed" in r.getMessage())
    assert "insert=paste" in line and "restored=changed" in line and "lost_formats=2" in line
    assert "save_s=0.12" in line or "save_s=0.13" in line
    assert "saved_bytes=4096" in line
    assert "other" not in line


def test_a_refused_paste_logs_its_restore(made, caplog):
    caplog.set_level(logging.INFO)
    error = OSError(5, "refused")
    error.facts = {"insert": "paste", "restored": "yes", "lost_formats": 0}
    h = make_turn(made, keyboard=Keyboard(fail=error))
    h.d.press()
    assert h.wait_state("problem")["message"] == "Not written"
    _wait_log(caplog, "result=type_failed")
    line = next(r.getMessage() for r in caplog.records if "result=type_failed" in r.getMessage())
    assert "restored=yes" in line and "error=OSError" in line


def _wait_log(caplog, what):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if any(what in r.getMessage() for r in caplog.records):
            return
        time.sleep(0.01)
    raise AssertionError(f"no log line with {what}")


# -- 60 s ----------------------------------------------------------------------------------

def test_stops_by_itself_after_60_s_and_writes(made):
    h = made(script=[block(0.5) for _ in range(int(MAX_S / 0.5) + 20)])
    h.d.press()
    h.wait_state("writing")
    h.d.release()             # the user lets go after the limit
    done = h.wait_state("done")
    assert done["text"] == "hello world"
    assert h.keyboard.typed == ["hello world "]
    assert h.recognise.calls[-1] == int(MAX_S * RATE)


def test_at_60_s_the_wait_for_the_release_is_bounded(made):
    h = made(script=[block(0.5) for _ in range(int(MAX_S / 0.5) + 20)])
    h.d.press()
    h.wait_state("writing")
    time.sleep(0.05)
    assert h.d.status()["state"] == "writing"
    h.clock.advance(dictation.RELEASE_WAIT_S)   # no release comes
    assert h.wait_state("done")["text"] == "hello world"
    assert h.keyboard.typed == ["hello world "]


# -- one turn only -------------------------------------------------------------------------

def test_release_before_the_microphone_opens_ends_the_turn(made):
    gate = threading.Event()
    h = made(gate=gate)
    h.d.press()
    h.d.press()      # double press: ignored
    h.d.release()    # before the microphone is open
    h.d.press()      # still the same turn
    gate.set()
    s = h.wait_state("problem")
    assert s["message"] == "Nothing heard"
    assert h.mic.opened == 1 and h.shown == 1
    assert h.keyboard.typed == []


def test_release_without_a_turn_is_ignored(made):
    h = made()
    h.d.release()
    time.sleep(0.02)
    assert h.d.status() == {"state": "idle", "text": "", "message": "", "seq": 0}
    assert h.mic.opened == 0


def test_press_while_writing_is_ignored(made):
    gate, entered = threading.Event(), threading.Event()

    class Held(Recogniser):
        def __call__(self, audio):
            if len(audio) >= FINAL_MIN:
                entered.set()
                gate.wait(WAIT)
            return super().__call__(audio)
    h = make_turn(made, recognise=Held())
    h.d.press()
    assert entered.wait(WAIT)
    assert h.d.status()["state"] == "writing"
    h.d.press()
    h.d.release()
    gate.set()
    h.wait_state("done")
    time.sleep(0.02)
    assert h.mic.opened == 1 and h.shown == 1
    assert h.keyboard.typed == ["hello world "]


def test_a_new_press_during_the_done_display_starts_a_turn_and_is_not_cleared(made):
    h = make_turn(made)
    h.d.press()
    first = h.wait_state("done")
    h.mic.script = speech(1.5)
    h.mic.on_block = lambda i: None   # this turn stays listening
    h.d.press()
    h.wait_state("listening", after=first["seq"])
    h.clock.advance(CLEAR_S + 0.1)    # the first turn's clear time passes
    time.sleep(0.05)
    assert h.d.status()["state"] == "listening"
    h.d.release()
    assert h.wait_state("done", after=first["seq"])
    assert h.mic.opened == 2


def test_close_during_listening_types_nothing(made):
    ref = []
    h = made(script=speech(1.5), on_block=lambda i: ref[0].d.close() if i == 14 else None)
    ref.append(h)
    h.d.press()
    h.wait_for(lambda s: s["state"] != "listening" and s["state"] != "writing", "the end")
    time.sleep(0.05)
    assert h.keyboard.typed == []
    assert h.recognise.calls == [] or all(n < FINAL_MIN for n in h.recognise.calls)
    h.d.press()      # closed: no new turn
    time.sleep(0.02)
    assert h.mic.opened == 1


# -- live words ----------------------------------------------------------------------------

def test_live_words_update_while_listening(made):
    shown = threading.Event()
    ref = []

    def on_block(i):
        if i == 14:
            assert shown.wait(WAIT)
            ref[0].d.release()

    rec = Recogniser(preview="hello", final="hello world", final_len=FINAL_MIN)
    h = made(script=speech(1.5), on_block=on_block, recognise=rec)
    ref.append(h)
    h.d.press()
    h.wait_for(lambda s: s["state"] == "listening" and s["text"] == "hello", "live words")
    shown.set()
    assert h.wait_state("done")["text"] == "hello world"


def test_late_live_words_never_replace_the_final_text(made):
    preview_in, preview_go, preview_out = threading.Event(), threading.Event(), threading.Event()
    ref = []

    class Late(Recogniser):
        def __call__(self, audio):
            if len(audio) < FINAL_MIN and not preview_in.is_set():
                preview_in.set()
                preview_go.wait(WAIT)
                preview_out.set()
                return "LATE"
            return super().__call__(audio)

    def on_block(i):
        if i == 14:
            assert preview_in.wait(WAIT)   # a live-words request is in flight
            ref[0].d.release()

    h = made(script=speech(1.5), on_block=on_block, recognise=Late())
    ref.append(h)
    h.d.press()
    done = h.wait_state("done")
    assert done["text"] == "hello world"
    preview_go.set()
    assert preview_out.wait(WAIT)
    time.sleep(0.05)
    assert h.d.status()["text"] == "hello world"
    assert all(s["text"] != "LATE" for s in h.history)


def test_no_live_words_request_starts_after_the_release(made):
    ref = []

    def on_block(i):
        if i == 9:
            ref[0].d.release()
        elif i >= 10:
            time.sleep(0.02)   # room for a live-words request in the tail, if one would start

    # quiet until the release, loud just after it: only the tail could make live words due
    h = made(script=[block(0.1, 0) for _ in range(10)] + [block(0.1)], on_block=on_block)
    ref.append(h)
    h.d.press()
    assert h.wait_state("done")["text"] == "hello world"
    assert len(h.recognise.calls) == 1   # the final request only


# -- speech_url and the recogniser ---------------------------------------------------------

def test_speech_url_skips_remote_entries(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS",
                       "https://api.openai.com/v1, http://127.0.0.1:2022/v1,http://localhost:2023/v1")
    assert speech_url(tmp_path) == "http://127.0.0.1:2022/v1"
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", "https://example.com/v1,http://[::1]:2022/v1")
    assert speech_url(tmp_path) == "http://[::1]:2022/v1"
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", "http://LOCALHOST:2022/v1")
    assert speech_url(tmp_path) == "http://LOCALHOST:2022/v1"


def test_speech_url_reads_voicemode_env(monkeypatch, tmp_path):
    monkeypatch.delenv("VOICEMODE_STT_BASE_URLS", raising=False)
    (tmp_path / "voicemode.env").write_text(
        'VOICEMODE_STT_BASE_URLS="https://api.openai.com/v1,http://127.0.0.1:2022/v1"\n', encoding="utf-8")
    assert speech_url(tmp_path) == "http://127.0.0.1:2022/v1"


def test_speech_url_none_without_a_local_entry(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", "https://api.openai.com/v1,http://10.0.0.5:2022/v1")
    assert speech_url(tmp_path) is None
    monkeypatch.delenv("VOICEMODE_STT_BASE_URLS")
    assert speech_url(tmp_path) is None


def test_no_local_speech_recognition(made):
    h = made(recognise=None)
    h.d.press()
    s = h.wait_state("problem")
    assert s["message"] == "No local speech recognition"
    assert h.mic.opened == 0 and h.shown == 1


class _Server(http.server.BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Server.seen.append((self.path, self.headers["Content-Type"], body))
        out = json.dumps({"text": "  hallo \n  wörld "}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_a):
        pass


@pytest.fixture
def server():
    _Server.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("suffix", ["/v1", "/v1/", ""])
def test_http_recogniser_posts_a_wav(server, monkeypatch, suffix):
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")   # proxies must be off
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    rec = http_recogniser(f"http://127.0.0.1:{server}{suffix}")
    assert rec(block(1.0)) == "hallo wörld"
    path, ctype, body = _Server.seen[-1]
    assert path == "/v1/audio/transcriptions"
    assert ctype.startswith("multipart/form-data; boundary=")
    assert b'name="response_format"\r\n\r\njson\r\n' in body
    assert b"RIFF" in body and b"WAVE" in body
    assert len(body) > int(1.0 * RATE) * 2


def test_http_recogniser_refuses_a_remote_url():
    with pytest.raises(ValueError):
        http_recogniser("https://api.openai.com/v1")


# -- nothing dictated is logged or stored --------------------------------------------------

def test_no_dictated_word_in_logs_or_files(made, monkeypatch, tmp_path, caplog):
    marker = "zanzibarquokka"
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(base))
    caplog.set_level(logging.DEBUG)
    h = make_turn(made, recognise=Recogniser(final=f"{marker} one", preview=marker,
                                             final_len=FINAL_MIN))
    h.d.press()
    assert h.wait_state("done")["text"] == f"{marker} one"
    # failures too: their exception text holds the word
    h2 = make_turn(made, recognise=Recogniser(fail=RuntimeError(marker)))
    h2.d.press()
    h2.wait_state("problem")
    h3 = make_turn(made, keyboard=Keyboard(fail=OSError(marker)))
    h3.d.press()
    h3.wait_state("problem")
    assert any(r.name == "voice_mode.dictation" for r in caplog.records)
    assert marker not in caplog.text
    for f in base.rglob("*"):
        if f.is_file():
            assert marker.encode() not in f.read_bytes(), f


def test_show_failure_is_swallowed(made, caplog):
    h = make_turn(made)

    def boom():
        raise RuntimeError("secret words")
    h.d._show = boom
    caplog.set_level(logging.DEBUG)
    h.d.press()
    assert h.wait_state("done")["text"] == "hello world"
    assert "secret words" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_module_logger_name():
    assert dictation.log.name == "voice_mode.dictation"


# -- fix round 1 ---------------------------------------------------------------------------

def test_at_60_s_waits_for_the_release_then_writes(made):
    let_go = threading.Event()
    clock_ref = []

    def held():
        clock_ref[0].advance(0.1)
        return not let_go.is_set()
    h = made(script=[block(0.5) for _ in range(int(MAX_S / 0.5) + 20)], keyboard=Keyboard(held=held))
    clock_ref.append(h.clock)
    h.d.press()
    h.wait_state("writing")
    time.sleep(0.15)          # the user still holds the keys well after the limit
    assert h.d.status()["state"] == "writing"
    let_go.set()
    h.d.release()
    done = h.wait_state("done")
    assert done["text"] == "hello world"
    assert h.keyboard.typed == ["hello world "]
    assert all(s["message"] != "Not written: let go of all keys" for s in h.history)


def test_close_during_the_final_request_types_nothing_and_says_closed(made, caplog):
    gate, entered = threading.Event(), threading.Event()

    class Held(Recogniser):
        def __call__(self, audio):
            if len(audio) >= FINAL_MIN:
                entered.set()
                gate.wait(WAIT)
            return super().__call__(audio)
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    h = make_turn(made, recognise=Held())
    try:
        h.d.press()
        assert entered.wait(WAIT)
        h.d.close()
        h.wait_state("idle")
    finally:
        gate.set()
    time.sleep(0.05)
    assert h.keyboard.typed == []
    assert all(s["message"] != "Speech recognition did not answer" for s in h.history)
    assert "result=closed" in caplog.text and "stt_failed" not in caplog.text


def test_close_after_recognition_with_no_key_held_types_nothing(made, caplog):
    ref = []

    def held():
        ref[0].d.close()      # shutdown lands right after the final request returned
        return False
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    h = make_turn(made, keyboard=Keyboard(held=held))
    ref.append(h)
    h.d.press()
    h.wait_state("idle")
    time.sleep(0.05)
    assert h.keyboard.typed == []
    assert "result=closed" in caplog.text


def test_live_words_error_is_logged_by_name_only_and_the_turn_finishes(made, caplog, capfd, monkeypatch):
    marker = "quokkawombat"
    uncaught = []   # in the helper, an uncaught thread error is printed to stderr (the log file)
    monkeypatch.setattr(threading, "excepthook", lambda args: uncaught.append(args.exc_type))
    raised = threading.Event()
    ref = []

    def on_block(i):
        if i == 14:
            assert raised.wait(WAIT)    # a live-words answer has hit the error
            ref[0].d.release()
    h = made(script=speech(1.5), on_block=on_block)
    ref.append(h)

    def boom(turn, text):
        raised.set()
        raise RuntimeError(marker)
    h.d._live = boom
    caplog.set_level(logging.DEBUG)
    h.d.press()
    assert h.wait_state("done")["text"] == "hello world"
    assert raised.is_set()
    time.sleep(0.05)
    assert uncaught == []
    out, err = capfd.readouterr()
    assert marker not in out and marker not in err
    assert marker not in caplog.text
    assert "RuntimeError" in caplog.text


# -- a stop while a paste waits to put the clipboard back (final review B-M1) ---------------------

def test_join_waits_for_the_turn_that_is_writing(made):
    writing, go = threading.Event(), threading.Event()

    def during():
        writing.set()
        assert go.wait(WAIT)
    h = make_turn(made, keyboard=Keyboard(during=during))
    assert h.d.join(0.01) is True                   # no turn yet
    h.d.press()
    assert writing.wait(WAIT)
    h.d.close()
    assert h.d.join(0.01) is False
    go.set()
    assert h.d.join(WAIT) is True
    assert h.keyboard.typed == ["hello world "]


# -- a microphone that gives only zeros (final review B-M2) ---------------------------------------

class PermissionKeyboard(Keyboard):
    """A keyboard that, as on a Mac, can name the microphone permission."""

    def mic_silent(self):
        return "Nothing heard: allow Microphone for python3.12"


def _zeros(made, seconds, peak, keyboard):
    ref = []
    n = int(seconds / 0.1)
    h = made(script=[block(0.1, peak) for _ in range(n)], on_block=released_after(n, ref), keyboard=keyboard)
    ref.append(h)
    h.d.press()
    return h, h.wait_state("problem")["message"]


def test_only_zeros_name_the_microphone_permission_where_the_keyboard_can(made, caplog):
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    h, message = _zeros(made, 1.0, 0, PermissionKeyboard())
    assert message == "Nothing heard: allow Microphone for python3.12"
    assert h.recognise.calls == []
    _wait_log(caplog, "result=mic_silent")


@pytest.mark.parametrize("seconds,peak,keyboard", [
    (1.0, 1, PermissionKeyboard),       # a quiet room is not a missing permission
    (0.3, 0, PermissionKeyboard),       # 0.6 s with the tail: shorter than 0.8 s
    (1.0, 0, Keyboard)])                # Windows
def test_other_silence_stays_nothing_heard(made, seconds, peak, keyboard):
    assert _zeros(made, seconds, peak, keyboard())[1] == "Nothing heard"
