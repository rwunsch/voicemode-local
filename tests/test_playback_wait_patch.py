"""patches/patch_playback_wait.py on voice-mode 9.2.0: the wait for buffered TTS playback ends.

Upstream loops on ``player.playback_complete`` with no time limit, and only the output
stream's callbacks set it. A device that stops calling back hung converse for ever, with the
voice floor held. The patched package runs in a child process with a stub sounddevice, so no
real audio device is touched.
"""
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
SCRIPT = PATCHES / "patch_playback_wait.py"
MARKER = "voicemode-local playback wait"
TARGETS = ("core.py", "tools/converse.py")


def _pkg_src() -> Path:
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    pkg = Path(raw).parent / "pkg" / "voice_mode"
    if not (pkg / "core.py").is_file():
        pytest.fail(f"no pristine package beside VM_SRC: {pkg}")
    return pkg


@pytest.fixture(scope="module", params=["posix", "windows"])
def tree(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(f"vm-{request.param}")
    shutil.copytree(_pkg_src(), root / "voice_mode")
    cmd = [sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(root / "voice_mode")]
    if request.param == "windows":
        cmd.append("--native-windows")
    out = subprocess.run(cmd, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    return root


# A sounddevice whose output stream plays (calls back) or never does, and whose stop() may hang.
STUB = '''
import asyncio, logging, sys, threading, time, types
import numpy as np
logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")

class CallbackStop(Exception):
    pass

class Out:
    plays = False
    stop_hangs = False
    stop_takes = 0     # seconds a stop() needs, when it does return
    pace = 0.005       # seconds per callback
    dies_after = None  # callbacks until the device goes silent
    calls = []
    def __init__(self, samplerate, channels, callback, blocksize, dtype, finished_callback):
        self.args = (channels, callback, blocksize, finished_callback)
    def start(self):
        Out.calls.append("start")
        if Out.plays:
            threading.Thread(target=self._run, daemon=True).start()
    def _run(self):
        channels, callback, size, finished = self.args
        try:
            done = 0
            while Out.dies_after is None or done < Out.dies_after:
                callback(np.zeros((size, channels), dtype=np.float32), size, None, None)
                done += 1
                time.sleep(Out.pace)
        except CallbackStop:
            finished()
    def stop(self):
        Out.calls.append("stop:" + threading.current_thread().name)
        if Out.stop_hangs:
            time.sleep(3600)
        time.sleep(Out.stop_takes)
    def close(self):
        Out.calls.append("close")

sd = types.SimpleNamespace(OutputStream=Out, CallbackStop=CallbackStop, default=types.SimpleNamespace(),
                           _terminate=lambda: None, _initialize=lambda: None)
import voice_mode._sounddevice as _s
_s.load = lambda: sd
import voice_mode.audio_player as audio_player
audio_player.sd = sd
import voice_mode.core as core
from voice_mode import audio_deadline, control_channel
# 0 is the exit handler leaving a stuck close behind as the probe ends, not a wedged server
audio_deadline._exit_now = lambda code=75: code and print("EXIT", code)
state = control_channel.get_control_state()

def player(seconds):
    p = core.NonBlockingAudioPlayer()
    samples = np.zeros(int(24000 * seconds), dtype=np.float32)
    p.play(samples, 24000)
    return p

async def wait(p, limit=20):
    t0 = time.monotonic()
    stopped = await asyncio.wait_for(core._wait_for_player_with_control(p), limit)
    return stopped, bool(getattr(p, "vml_unfinished", False)), time.monotonic() - t0
'''


def _run(root: Path, tmp_path: Path, body: str, slack="0.4", real_exit=False, **env) -> subprocess.CompletedProcess:
    script = tmp_path / "probe.py"
    stub = STUB.replace("audio_deadline._exit_now =", "_unused =") if real_exit else STUB
    script.write_text(stub + textwrap.dedent(body), encoding="utf-8")
    e = {k: v for k, v in os.environ.items() if not k.startswith("VOICEMODE_")}
    e.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONPATH=str(root),
             VOICEMODE_BASE_DIR=str(tmp_path / ".voicemode"),
             VOICEMODE_SKIP_STARTUP_CHECKS="true", VOICEMODE_AUDIO_DEADLINE_S=slack)
    e.update(env)
    return subprocess.run([sys.executable, "-X", "utf8", str(script)], capture_output=True,
                          text=True, env=e, timeout=90, cwd=str(tmp_path))


def _ok(out):
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout


def test_a_silent_device_ends_the_wait_even_if_closing_hangs(tree, tmp_path):
    out = _run(tree, tmp_path, """
        Out.stop_hangs = True
        stopped, unfinished, took = asyncio.run(wait(player(0.3)))
        print("RESULT", stopped, unfinished, 0.3 < took < 3, Out.calls, audio_deadline.wedged)
        """)
    assert "RESULT False True True ['start', 'stop:vml-audio-abandon'] None" in _ok(out), out.stdout + out.stderr
    assert out.stderr.count("WARNING") == 1 and "playback did not finish" in out.stderr


def test_a_silent_device_is_closed_when_it_lets_us(tree, tmp_path):
    out = _run(tree, tmp_path, """
        asyncio.run(wait(player(0.1)))
        time.sleep(0.3)
        print("RESULT", Out.calls)
        """)
    assert "RESULT ['start', 'stop:vml-audio-abandon', 'close']" in _ok(out)


def test_normal_playback_is_unchanged(tree, tmp_path):
    out = _run(tree, tmp_path, """
        Out.plays = True
        stopped, unfinished, took = asyncio.run(wait(player(0.5)))
        print("RESULT", stopped, unfinished, Out.calls)
        """)
    assert "RESULT False False ['start', 'stop:vml-audio-close', 'close']" in _ok(out)
    assert "did not finish" not in out.stderr


def test_a_stop_still_cuts_at_once(tree, tmp_path):
    out = _run(tree, tmp_path, """
        async def go():
            p = player(30)
            asyncio.get_running_loop().call_later(0.2, state.request_stop)
            return await wait(p)
        stopped, unfinished, took = asyncio.run(go())
        print("RESULT", stopped, unfinished, took < 2)
        """)
    assert "RESULT True False True" in _ok(out)


def test_deadline_setting_0_waits_without_a_limit_as_before(tree, tmp_path):
    out = _run(tree, tmp_path, """
        try:
            asyncio.run(wait(player(0.1), limit=1.5))
        except asyncio.TimeoutError:
            print("RESULT still waiting")
        """, slack="0")
    assert "RESULT still waiting" in _ok(out)


# The whole way: a real converse call, its TTS request answered by a local HTTP server.
CONVERSE = '''
import http.server, io, json, os, wave
posts = []

class Tts(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        self._send(json.dumps({"voices": ["af_sky"], "data": []}).encode(), "application/json")
    def do_POST(self):
        posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"])
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
            w.writeframes(bytes(2 * 4800))
        self._send(buf.getvalue(), "audio/wav")

import voice_mode.config as config
from voice_mode.tools import converse as cv
cv.sd = sd
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tts)
threading.Thread(target=server.serve_forever, daemon=True).start()
import voice_mode.simple_failover as sf
url = f"http://127.0.0.1:{server.server_address[1]}/v1"
sf.TTS_BASE_URLS = [url]
config.TTS_BASE_URLS = [url]

listened = []
upstream_listen = cv.listen_and_transcribe
async def listen(*a, **k):
    listened.append(1)
    raise RuntimeError("converse went on to listen")
cv.listen_and_transcribe = listen

async def turn(**kw):
    return await asyncio.wait_for(cv._converse_core(
        message="One sentence that is long enough to be a part. " * 4, voice="af_sky",
        audio_format="wav", **kw), 30)
'''


@pytest.mark.parametrize("wait_for_response", [True, False])
def test_converse_ends_the_turn_and_gives_up_the_floor(tree, tmp_path, wait_for_response):
    out = _run(tree, tmp_path, CONVERSE + textwrap.dedent(f"""
        Out.stop_hangs = True
        result = asyncio.run(turn(wait_for_response={wait_for_response}, hold_conch=True))
        from voice_mode.conch import Conch
        print("RESULT", result.replace(chr(10), " "))
        print("POSTS", len(posts), "LISTENED", len(listened), "HOLDER", Conch.get_holder())
        """), VOICEMODE_STREAMING_ENABLED="false", VOICEMODE_TTS_CHUNK_CHARS="60")
    text = _ok(out)
    assert "playback did not finish" in text, text + out.stderr
    assert "spoken successfully" not in text and "EXIT" not in text
    # The remaining parts are not requested, nothing is sent again, the mic stays closed.
    assert "POSTS 1 LISTENED 0 HOLDER None" in text, text + out.stderr
    assert "TTS played successfully" not in out.stderr
    assert out.stderr.count("WARNING TTS playback did not finish") == 1


def test_converse_with_a_working_device_is_unchanged(tree, tmp_path):
    out = _run(tree, tmp_path, CONVERSE + textwrap.dedent("""
        Out.plays = True
        print("RESULT", asyncio.run(turn(wait_for_response=False)))
        print("POSTS", len(posts), posts)
        """), VOICEMODE_STREAMING_ENABLED="false", VOICEMODE_TTS_CHUNK_CHARS="60",
        VOICEMODE_VOICE_PER_CHAT="false")   # no spoken session name in front: exactly 4 parts
    text = _ok(out)
    assert "Message spoken successfully" in text and "POSTS 4" in text, text + out.stderr
    assert "TTS played successfully" in out.stderr


# turns=[...]: say turns play on a worker thread, a call with an ask turn on the event loop.
TURNS = CONVERSE + '''
def silent_after_the_first():
    """The device plays the first turn and is silent from the second on."""
    first = Out.start
    def start(self):
        Out.plays = len([c for c in Out.calls if c == "start"]) < 1
        first(self)
    Out.start = start

async def turns(items, **kw):
    return await asyncio.wait_for(cv._converse_core(message="", turns=items, voice="af_sky",
                                                    audio_format="wav", hold_conch=True, **kw), 30)
'''
ENDING = """
from voice_mode.conch import Conch
time.sleep(0.5)
print("RESULT", " ".join(result.split()))
print("LISTENED", len(listened), "HOLDER", Conch.get_holder(), "SPEAKING", state.is_speaking)
print("STOPS", [c for c in Out.calls if c.startswith("stop")])
"""


def test_say_turns_end_when_the_device_goes_silent(tree, tmp_path):
    out = _run(tree, tmp_path, TURNS + textwrap.dedent("""
        silent_after_the_first()
        real_stop = Out.stop
        def stop(self):
            real_stop(self)
            if not Out.plays:
                time.sleep(3600)
        Out.stop = stop
        result = asyncio.run(turns([{"say": f"Turn {i}."} for i in range(6)]))
        """) + ENDING + "print('POSTS', len(posts) < 6)\n", VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert "playback did not finish" in text and "turn 2 of 6" in text, text + out.stderr
    assert "LISTENED 0 HOLDER None" in text and "vml-audio-abandon" in text and "POSTS True" in text
    assert "Spoke" not in text and "EXIT" not in text
    assert out.stderr.count("WARNING TTS playback did not finish") == 1


def test_a_survey_ends_when_the_device_goes_silent(tree, tmp_path):
    out = _run(tree, tmp_path, TURNS + textwrap.dedent("""
        silent_after_the_first()
        real_stop = Out.stop
        def stop(self):
            real_stop(self)
            if not Out.plays:
                time.sleep(3600)
        Out.stop = stop
        result = asyncio.run(turns([{"say": "One."}, {"ask": "Two?"}, {"ask": "Three?"}]))
        survey = json.loads(result)["survey"]
        print("SURVEY", survey["completed"], survey["stopped_at"]["turn"], survey["stopped_at"]["phase"],
              survey["stopped_at"]["reason"], [t["status"] for t in survey["turns"]])
        """) + ENDING, VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert ("SURVEY False 1 speaking playback_unfinished "
            "['spoken', 'not_reached', 'not_reached']") in text, text + out.stderr
    assert "playback did not finish" in text and "LISTENED 0 HOLDER None SPEAKING False" in text
    assert "STOPS ['stop:vml-audio-close', 'stop:vml-audio-abandon']" in text and "EXIT" not in text
    assert out.stderr.count("WARNING TTS playback did not finish") == 1


def test_a_survey_replay_that_goes_silent_ends_the_survey(tree, tmp_path):
    out = _run(tree, tmp_path, TURNS + textwrap.dedent("""
        silent_after_the_first()
        async def repeat(*a, **k):
            listened.append(1)
            return cv.ListenResult(outcome="answered", text="repeat")
        cv.listen_and_transcribe = repeat
        result = asyncio.run(turns([{"ask": "One?"}, {"ask": "Two?"}]))
        survey = json.loads(result)["survey"]
        print("SURVEY", survey["stopped_at"]["phase"], survey["stopped_at"]["reason"],
              [(t["status"], t["reply"]) for t in survey["turns"]])
        """) + ENDING, VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert ("SURVEY listening playback_unfinished "
            "[('not_reached', None), ('not_reached', None)]") in text, text + out.stderr
    assert "LISTENED 1 HOLDER None" in text


# The three waits, each called as converse does: "ok", or "unfinished" when it gave up.
WAITS = CONVERSE + '''
samples = np.zeros(24000, dtype=np.float32)   # 1 s, 12 callbacks
async def message():
    p = core.NonBlockingAudioPlayer()
    p.play(samples, 24000)
    await core._wait_for_player_with_control(p)
    if getattr(p, "vml_unfinished", False):
        raise audio_deadline.PlaybackUnfinished()
async def say():
    await asyncio.to_thread(cv._play_samples_blocking, samples, 24000)
async def ask():
    await cv._play_samples_controllable(samples, 24000, state)

def outcome(wait):
    t0 = time.monotonic()
    try:
        asyncio.run(asyncio.wait_for(wait(), 20))
        end = "ok"
    except audio_deadline.PlaybackUnfinished:
        end = "unfinished"
    print("RESULT", end, round(time.monotonic() - t0, 1))
    return time.monotonic() - t0
'''
each_wait = pytest.mark.parametrize("wait", ["message", "say", "ask"])


@each_wait
def test_a_slow_device_finishes(tree, tmp_path, wait):
    """Total time far over length plus margin (1 s + 1.5 s), but it keeps playing."""
    out = _run(tree, tmp_path, WAITS + textwrap.dedent(f"""
        Out.plays, Out.pace = True, 0.4
        print("LATE", outcome({wait}) > 3.5)
        """), slack="1.5")
    text = _ok(out)
    assert "RESULT ok" in text and "LATE True" in text, text + out.stderr
    assert "did not finish" not in out.stderr


@each_wait
def test_a_device_that_dies_midway_is_given_up_on(tree, tmp_path, wait):
    out = _run(tree, tmp_path, WAITS + textwrap.dedent(f"""
        Out.plays, Out.dies_after = True, 5
        print("SOON", outcome({wait}) < 6)
        """))
    text = _ok(out)
    assert "RESULT unfinished" in text and "SOON True" in text, text + out.stderr
    assert out.stderr.count("WARNING TTS playback did not finish") == 1


@each_wait
def test_a_pause_does_not_keep_a_dead_device_waiting(tree, tmp_path, wait):
    """The callback player ignores Pause, so a paused state says nothing about the device."""
    out = _run(tree, tmp_path, WAITS + textwrap.dedent(f"""
        state.request_pause()
        print("SOON", outcome({wait}) < 6, state.snapshot().is_paused)
        """))
    text = _ok(out)
    assert "RESULT unfinished" in text and "SOON True True" in text, text + out.stderr


@pytest.mark.parametrize("stuck", [True, False])
def test_the_next_device_refresh_waits_for_no_stuck_close(tree, tmp_path, stuck):
    out = _run(tree, tmp_path, CONVERSE + textwrap.dedent(f"""
        refreshed = []
        sd._terminate = lambda: refreshed.append(1)
        Out.stop_hangs = {stuck}
        first = asyncio.run(turn(wait_for_response=False))
        time.sleep(0.3)
        Out.plays = True
        audio_deadline.EXIT_DELAY_S = 0.05
        second = asyncio.run(turn(wait_for_response=False))
        time.sleep(0.5)
        print("FIRST", first)
        print("SECOND", second)
        print("REFRESHED", len(refreshed))
        """), VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert "FIRST Voice playback did not finish" in text, text + out.stderr
    if stuck:
        assert "SECOND Voice stopped" in text and "REFRESHED 1" in text and "EXIT 75" in text, text + out.stderr
    else:
        assert "Message spoken successfully" in text and "REFRESHED 2" in text and "EXIT" not in text, text + out.stderr


@pytest.mark.parametrize("ask", [False, True])
def test_turns_with_a_working_device_are_unchanged(tree, tmp_path, ask):
    out = _run(tree, tmp_path, TURNS + textwrap.dedent(f"""
        Out.plays = True
        async def answer(*a, **k):
            return cv.ListenResult(outcome="answered", text="blue")
        cv.listen_and_transcribe = answer
        result = asyncio.run(turns([{{"say": "One."}}, {{"{'ask' if ask else 'say'}": "Two?"}}]))
        """) + ENDING, VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert ('"completed": true' in text and '"blue"' in text) if ask else "Spoke 2/2 turns" in text, text + out.stderr
    assert "vml-audio-abandon" not in text and "did not finish" not in out.stderr


@pytest.mark.parametrize("dead", [False, True])
def test_a_slow_chime_is_not_cut_and_a_dead_device_still_is(tree, tmp_path, dead):
    out = _run(tree, tmp_path, f"""
        Out.plays, Out.pace, Out.dies_after = True, 0.25, {3 if dead else None}
        t0 = time.monotonic()
        played = asyncio.run(core.play_chime_start(leading_silence=1.0))
        print("RESULT", played, bool(audio_deadline.wedged), time.monotonic() - t0 > 2.5)
        """, slack="0.6")
    text = _ok(out)
    assert ("RESULT False True" if dead else "RESULT True False True") in text, text + out.stderr


@pytest.mark.parametrize("record", ["record_audio(1)", "record_audio_with_silence_detection(1)"])
@pytest.mark.parametrize("stuck", [True, False])
def test_microphone_recovery_does_not_restart_audio_under_a_stuck_close(tree, tmp_path, record, stuck):
    out = _run(tree, tmp_path, CONVERSE + textwrap.dedent(f"""
        refreshed = []
        sd._terminate = lambda: refreshed.append(1)
        def broken(*a, **k):
            if refreshed:
                raise RuntimeError("no microphone")   # not recoverable: ends the retry
            raise RuntimeError("device unavailable")
        sd.rec = sd.InputStream = sd.get_stream = broken
        sd.query_devices = lambda *a, **k: {{"name": "mic"}}
        Out.stop_hangs = {stuck}
        audio_deadline.abandon(player(1))
        time.sleep(0.3)
        try:
            cv.{record}
        except Exception as e:
            print("RAISED", e)
        print("RESULT", len(refreshed), audio_deadline.wedged)
        """))
    text = _ok(out)
    want = "RESULT 0 closing the stream" if stuck else "RESULT 1 None"
    assert want in text, text + out.stderr


# -- Stop, skip, hold and barge-in while the device is stalled: the close may never return ------
# The deadline is long here (5 s), so only the control command can end the wait.
STALL = WAITS + '''
end = None
async def message():
    global end
    p = core.NonBlockingAudioPlayer()
    p.play(samples, 24000)
    end = await core._wait_for_player_with_control(p)
async def ask():
    global end
    end = await cv._play_samples_controllable(samples, 24000, state)
async def say():
    stop = threading.Event()
    try:
        await asyncio.to_thread(cv._play_samples_blocking, samples, 24000, stop_event=stop)
    except asyncio.CancelledError:   # as _speak_turns_pipeline does
        stop.set()
        raise

async def alive(coro, until=lambda: False):
    """coro's result, and the longest time the event loop did not turn meanwhile (or until)."""
    task, last, gap = asyncio.ensure_future(coro), time.monotonic(), 0.0
    while not task.done():
        await asyncio.wait({task}, timeout=0.02)
        now = time.monotonic()
        last, gap = now, gap if until() else max(gap, now - last)
    return task.result(), gap

def stops():
    return [c for c in Out.calls if c.startswith("stop")]
'''
OUTCOMES = {"message": dict.fromkeys(("stop", "skip_forward", "hold_start", "barge_in"), "True"),
            "ask": {"stop": "stopped", "skip_forward": "skip_forward", "hold_start": "skip_forward",
                    "barge_in": "skip_forward"}}


@pytest.mark.parametrize("command", ["stop", "skip_forward", "hold_start", "barge_in"])
@pytest.mark.parametrize("wait", ["message", "ask"])
@pytest.mark.parametrize("hangs", [True, False])
def test_a_cut_does_not_wait_for_a_stuck_close(tree, tmp_path, wait, command, hangs):
    out = _run(tree, tmp_path, STALL + textwrap.dedent(f"""
        Out.stop_hangs = {hangs}
        async def go():
            asyncio.get_running_loop().call_later(0.3, state.request_{command})
            t0 = time.monotonic()
            _, gap = await alive({wait}())
            return time.monotonic() - t0 - 0.3, gap
        took, gap = asyncio.run(go())
        print("RESULT", end, stops(), took < 0.6, gap < 0.5, audio_deadline.wedged, state.is_speaking)
        print("CLOSED", Out.calls.count("close"))
        """), slack="5")
    text = _ok(out)
    assert f"RESULT {OUTCOMES[wait][command]} ['stop:vml-audio-close'] True True None False" in text, text + out.stderr
    assert ("CLOSED 0" if hangs else "CLOSED 1") in text


@pytest.mark.parametrize("hangs", [True, False])
def test_converse_reports_a_stop_during_the_stall_as_stopped(tree, tmp_path, hangs):
    out = _run(tree, tmp_path, STALL + textwrap.dedent(f"""
        Out.stop_hangs = {hangs}
        async def press():
            while not state.is_speaking:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.2)
            state.request_stop()
            return time.monotonic()
        async def go():
            pressed = asyncio.ensure_future(press())
            result, gap = await alive(turn(wait_for_response=True))
            return result, gap, time.monotonic() - await pressed
        result, gap, took = asyncio.run(go())
        from voice_mode.conch import Conch
        print("RESULT", result.replace(chr(10), " "))
        print("AFTER", took < 2, gap < 1.5, len(listened), Conch.get_holder(), audio_deadline.wedged, len(stops()))
        """), slack="5", VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert "RESULT [control: stop]" in text and "AFTER True True 0 None None 1" in text, text + out.stderr
    assert "PyDub" not in out.stderr


def test_a_survey_stopped_during_the_stall_says_stop(tree, tmp_path):
    out = _run(tree, tmp_path, TURNS + textwrap.dedent("""
        Out.stop_hangs = True
        async def go():
            asyncio.get_running_loop().call_later(1.5, state.request_stop)
            return await turns([{"say": "One."}, {"ask": "Two?"}])
        result = asyncio.run(go())
        print("SURVEY", json.loads(result)["survey"]["stopped_at"])
        """) + ENDING, slack="5", VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert "'turn': 0, 'phase': 'speaking', 'reason': 'stop'}" in text, text + out.stderr
    assert "SPEAKING False" in text and "STOPS ['stop:vml-audio-close']" in text


@pytest.mark.parametrize("wait", ["message", "say", "ask"])
def test_the_close_after_normal_playback_is_bounded(tree, tmp_path, wait):
    out = _run(tree, tmp_path, STALL + textwrap.dedent(f"""
        Out.plays, Out.stop_hangs = True, True
        t0 = time.monotonic()
        _, gap = asyncio.run(alive({wait}()))   # also returns: no executor thread is left inside
        print("RESULT", end, time.monotonic() - t0 < 4, gap < 0.5, len(stops()), audio_deadline.wedged)
        """), slack="1")
    want = {"message": "False", "say": "None", "ask": "played"}[wait]
    assert f"RESULT {want} True True 1 None" in _ok(out), out.stdout + out.stderr
    assert out.stderr.count("WARNING") == 1


@pytest.mark.parametrize("wait", ["message", "ask"])
def test_a_stop_during_a_stuck_close_after_playback_is_heard(tree, tmp_path, wait):
    out = _run(tree, tmp_path, STALL + textwrap.dedent(f"""
        Out.plays, Out.stop_hangs = True, True
        async def go():
            asyncio.get_running_loop().call_later(0.8, state.request_stop)
            return await alive({wait}())
        t0 = time.monotonic()
        asyncio.run(go())
        print("RESULT", end, time.monotonic() - t0 < 3, len(stops()))
        """), slack="10")
    want = {"message": "True", "ask": "stopped"}[wait]
    assert f"RESULT {want} True 1" in _ok(out), out.stdout + out.stderr


@pytest.mark.parametrize("wait", ["message", "say", "ask"])
def test_a_cancelled_wait_closes_the_stream_off_the_loop(tree, tmp_path, wait):
    out = _run(tree, tmp_path, STALL + textwrap.dedent(f"""
        Out.stop_hangs = True
        async def tts():
            await {"core.text_to_speech('Hi.', {'tts': __import__('openai').AsyncOpenAI(api_key='x', base_url=url)}, 'tts-1', 'af_sky', url, audio_format='wav')"
                   if wait == "message" else wait + "()"}
        async def go():
            task = asyncio.ensure_future(tts())
            while "start" not in Out.calls:
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)
            task.cancel()
            await asyncio.wait({{task}})
            return task.cancelled()
        t0 = time.monotonic()
        cancelled = asyncio.run(go())
        time.sleep(0.2)
        print("RESULT", cancelled, stops(), time.monotonic() - t0 < 8)
        """), slack="5", VOICEMODE_STREAMING_ENABLED="false")
    assert "RESULT True ['stop:vml-audio-abandon'] True" in _ok(out), out.stdout + out.stderr


@pytest.mark.parametrize("stuck", [True, False])
@pytest.mark.parametrize("opens", ["message", "say", "ask", "chime", "listen"])
def test_nothing_opens_a_stream_while_a_close_is_unfinished(tree, tmp_path, opens, stuck):
    """A slow close (0.6 s) is waited for, off the loop; one that never ends wedges the process."""
    out = _run(tree, tmp_path, STALL + textwrap.dedent(f"""
        Out.plays, Out.stop_hangs, Out.stop_takes = True, {stuck}, 0.6
        async def chime():
            await audio_deadline.play(core.NonBlockingAudioPlayer(), samples, 24000)
        async def listen():
            await upstream_listen(state, listen_duration_max=1, listen_duration_min=0, disable_silence_detection=False,
                vad_aggressiveness=None, chime_enabled=False, chime_leading_silence=0,
                chime_trailing_silence=0, transport="local")
        client = __import__("openai").AsyncOpenAI(api_key="x", base_url=url)
        async def message():
            await core.text_to_speech("Hi.", {{"tts": client}}, "tts-1", "af_sky", url, audio_format="wav")
        cv.record_audio_with_silence_detection = lambda *a: (Out.calls.append("start"), (np.zeros(0), False))[1]
        async def go():
            old = player(1)
            await audio_deadline.cut(old)      # returns before the close is done
            Out.stop_hangs = False
            print("BEFORE", Out.calls)
            return await alive({opens}(), until=lambda: "close" in Out.calls)
        try:
            _, gap = asyncio.run(go())
            print("GAP", gap < 0.5)
        except audio_deadline.DeadlineMissed as e:
            print("REFUSED", e)
        print("ORDER", [c.split(":")[0] for c in Out.calls][:4])
        """), slack="1", VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert "BEFORE ['start', 'stop:vml-audio-close']" in text, text + out.stderr
    if stuck:
        assert "REFUSED closing the stream" in text and "ORDER ['start', 'stop']" in text, text + out.stderr
    else:
        assert "GAP True" in text and "ORDER ['start', 'stop', 'close', 'start']" in text, text + out.stderr


def test_a_merely_slow_close_does_not_end_the_server(tree, tmp_path):
    out = _run(tree, tmp_path, STALL + textwrap.dedent("""
        Out.stop_takes = 1.0
        async def go():
            asyncio.get_running_loop().call_later(0.6, state.request_stop)
            print("FIRST", await turn(wait_for_response=False))
            Out.plays = True
            print("SECOND", await turn(wait_for_response=False))
        asyncio.run(go())
        """), slack="3", VOICEMODE_STREAMING_ENABLED="false")
    text = _ok(out)
    assert "FIRST [control: stop]" in text and "SECOND ✓ Message spoken successfully" in text, text + out.stderr
    assert "EXIT" not in text


def test_a_stop_that_fails_is_still_a_stop(tree, tmp_path):
    out = _run(tree, tmp_path, STALL + textwrap.dedent("""
        def broken(self):
            Out.calls.append("stop")
            raise RuntimeError("PortAudio error")
        Out.stop = broken
        async def go(wait):
            asyncio.get_running_loop().call_later(0.2, state.request_stop)
            await wait()
            print("RESULT", end, len(stops()))
            state.reset()
        asyncio.run(go(message))
        asyncio.run(go(ask))
        """), slack="5")
    text = _ok(out)
    assert "RESULT True 1" in text and "RESULT stopped 2" in text, text + out.stderr


def test_deadline_setting_0_stops_on_the_loop_as_before(tree, tmp_path):
    out = _run(tree, tmp_path, STALL + textwrap.dedent("""
        async def go():
            asyncio.get_running_loop().call_later(0.2, state.request_stop)
            await message()
        asyncio.run(go())
        print("RESULT", end, Out.calls)
        """), slack="0")
    assert "RESULT True ['start', 'stop:MainThread', 'close']" in _ok(out), out.stdout + out.stderr


# -- the server exits (the client closed stdin) while a close is unfinished ---------------------
# sounddevice's own exit handler calls Pa_Terminate, which deadlocks with a running Pa_StopStream.
EXITING = """
import atexit
closing = []
def stop(self):
    closing.append(1)
    time.sleep({takes})
    closing.pop()
Out.stop = stop
def pa_terminate():   # registered before any stream is opened, as sounddevice does at import
    print("TERMINATE", "during a close" if closing else "clean", flush=True)
    if closing:
        time.sleep(20)   # the deadlock
atexit.register(pa_terminate)
async def chime():
    await audio_deadline.play(core.NonBlockingAudioPlayer(), samples, 24000)
async def request():
    await core.text_to_speech("Hi.", {{"tts": __import__("openai").AsyncOpenAI(api_key="x", base_url=url)}},
                              "tts-1", "af_sky", url, audio_format="wav")
async def go():
    task = asyncio.ensure_future({how}())
    while "start" not in Out.calls:
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.2)
    if "{how}" == "message":
        state.request_stop()   # not cancelled: a Stop whose close outlives the turn
    else:
        task.cancel()
    await asyncio.wait({{task}})
asyncio.run(go())
print("LEAVING", time.time(), flush=True)
"""


@pytest.mark.parametrize("takes", [1, 3600], ids=["slow", "stuck"])
@pytest.mark.parametrize("how", ["request", "chime", "message"])
def test_the_server_exits_promptly_while_a_close_is_unfinished(tree, tmp_path, how, takes):
    out = _run(tree, tmp_path, STALL + EXITING.format(how=how, takes=takes),
               slack="10", real_exit=True, VOICEMODE_STREAMING_ENABLED="false")
    took = time.time() - float(_ok(out).split("LEAVING ")[1].split()[0])
    assert took < 7, out.stdout + out.stderr
    assert "during a close" not in out.stdout
    assert ("TERMINATE clean" in out.stdout) == (takes == 1)   # stuck: the hard exit skips it


# -- the patch script ----------------------------------------------------------

def _patch(path):
    return subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True)


def test_markers_and_idempotence(tree):
    for rel in TARGETS:
        path = tree / "voice_mode" / rel
        before = path.read_bytes()
        assert MARKER in before.decode("utf-8")
        assert _patch(path).returncode == 0
        assert path.read_bytes() == before


@pytest.mark.parametrize("rel", TARGETS)
def test_pristine_files_take_it_and_keep_crlf(tmp_path, rel):
    """A tree without the hold patches works too; only patch_audio_deadline must come first."""
    path = tmp_path / Path(rel).name
    path.write_bytes((_pkg_src() / rel).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert subprocess.run([sys.executable, str(PATCHES / "patch_audio_deadline.py"), str(path)]).returncode == 0
    r = _patch(path)
    assert r.returncode == 0, r.stderr
    data = path.read_bytes()
    assert MARKER.encode() in data and b"\n" not in data.replace(b"\r\n", b"")


@pytest.mark.parametrize("rel", TARGETS)
def test_changed_voice_mode_is_refused_and_not_written(tmp_path, rel):
    path = tmp_path / Path(rel).name
    path.write_text("print('not voice-mode')\n")
    r = _patch(path)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert path.read_text() == "print('not voice-mode')\n"
