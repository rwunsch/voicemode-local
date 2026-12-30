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
audio_deadline._exit_now = lambda code=75: print("EXIT", code)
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


def _run(root: Path, tmp_path: Path, body: str, slack="0.4", **env) -> subprocess.CompletedProcess:
    script = tmp_path / "probe.py"
    script.write_text(STUB + textwrap.dedent(body), encoding="utf-8")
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
    assert "RESULT False False ['start', 'stop:MainThread', 'close']" in _ok(out)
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
    assert "STOPS ['stop:MainThread', 'stop:vml-audio-abandon']" in text and "EXIT" not in text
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
