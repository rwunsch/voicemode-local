"""The voice server's listening heartbeat (dictation standalone, Task 1).

While the recording loop listens, the voice server writes <base>/pill/listening.json =
{"until": now + 2.0} at most every 0.5 s and removes it when the loop ends. A dictation helper
on another side of the WSL boundary reads it to know the microphone is taken. Nothing here
touches the real ~/.voicemode: every test passes its own base or home.
"""
import ast
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import types
import typing
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ROOT / "patches"


@pytest.fixture()
def st(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("VOICEMODE_BASE_DIR", raising=False)
    spec = importlib.util.spec_from_file_location("vps_beat", PATCHES / "voice_pill_state.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _writes(st, monkeypatch):
    calls = []
    real = st._write_json
    monkeypatch.setattr(st, "_write_json", lambda p, o: (calls.append(o), real(p, o))[1])
    return calls


def test_ten_beats_within_04s_write_once_then_a_beat_06s_later_writes_again(st, tmp_path, monkeypatch):
    calls, clock = _writes(st, monkeypatch), Clock()
    for i in range(10):
        clock.t = 1000.0 + i * 0.04
        st.listening_beat(tmp_path / "pill", now=clock)
    assert len(calls) == 1
    clock.t = 1000.0 + 0.36 + 0.6
    st.listening_beat(tmp_path / "pill", now=clock)
    assert len(calls) == 2


def test_until_is_now_plus_2_and_the_file_holds_only_until(st, tmp_path):
    st.listening_beat(tmp_path / "pill", now=Clock(1234.5))
    data = json.loads((tmp_path / "pill" / "listening.json").read_text(encoding="utf-8"))
    assert data == {"until": 1236.5}


def test_default_base_is_the_pill_folder_of_the_voice_home(st, tmp_path):
    st.listening_beat(now=Clock(50.0))
    assert (tmp_path / "home" / ".voicemode" / "pill" / "listening.json").is_file()


def test_listening_end_removes_it_and_a_missing_file_is_fine(st, tmp_path):
    base = tmp_path / "pill"
    st.listening_end(base)  # nothing there yet
    st.listening_beat(base, now=Clock())
    assert (base / "listening.json").exists()
    st.listening_end(base)
    assert not (base / "listening.json").exists()
    st.listening_end(base)


def test_a_beat_after_the_end_writes_at_once(st, tmp_path):
    base, clock = tmp_path / "pill", Clock()
    st.listening_beat(base, now=clock)
    st.listening_end(base)
    clock.t += 0.01
    st.listening_beat(base, now=clock)
    assert (base / "listening.json").exists()


def test_listening_until_reads_without_deleting(st, tmp_path):
    base = tmp_path / "pill"
    assert st.listening_until(base) is None
    st.listening_beat(base, now=Clock(10.0))
    assert st.listening_until(base) == 12.0
    # a stale file is reported as it is and left alone: only the voice server deletes it
    assert st.listening_until(base) == 12.0 and (base / "listening.json").exists()


@pytest.mark.parametrize("content", ["not json", "[1]", '{"until": "x"}', '{"until": true}', '{}'])
def test_listening_until_unreadable_or_wrong_shape_is_none_and_kept(st, tmp_path, content):
    base = tmp_path / "pill"
    base.mkdir()
    (base / "listening.json").write_text(content)
    assert st.listening_until(base) is None
    assert (base / "listening.json").exists()


def test_an_unwritable_folder_never_raises_and_logs_nothing_per_chunk(st, tmp_path, monkeypatch, caplog):
    def boom(path, obj):
        raise PermissionError("no")

    monkeypatch.setattr(st, "_write_json", boom)
    clock = Clock()
    caplog.set_level(logging.DEBUG)
    for i in range(200):
        clock.t = 1000.0 + i * 0.03
        st.listening_beat(tmp_path / "pill", now=clock)
    st.listening_end(tmp_path / "pill")
    assert len(caplog.records) <= 1  # at most one warning for the whole run, none per chunk


def test_the_attempt_is_throttled_even_when_it_fails(st, tmp_path, monkeypatch):
    attempts = []

    def boom(path, obj):
        attempts.append(1)
        raise OSError("disk")

    monkeypatch.setattr(st, "_write_json", boom)
    clock = Clock()
    for i in range(10):
        clock.t = 1000.0 + i * 0.04
        st.listening_beat(tmp_path / "pill", now=clock)
    assert len(attempts) == 1


# -- the patched recording loop ---------------------------------------------

@pytest.fixture(scope="module")
def patched(tmp_path_factory):
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    pkg = tmp_path_factory.mktemp("beat") / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    names = {"control_channel.py": "control_channel.py", "control_socket.py": "control_socket.py",
             "core.py": "core.py", "simple_failover.py": "simple_failover.py",
             "streaming.py": "streaming.py", "audio_player.py": "audio_player.py",
             "server.py": "server.py", "tools/converse.py": "converse.py",
             "conch_notify.py": "conch_notify.py", "conch_queue.py": "conch_queue.py",
             "conch.py": "conch.py", "config.py": "config.py",
             "tools/configuration_management.py": "configuration_management.py",
             "conversation_logger.py": "conversation_logger.py",
             "provider_discovery.py": "provider_discovery.py",
             "voice_profiles.py": "voice_profiles.py", "heard.py": "heard.py"}
    for rel, name in names.items():
        shutil.copyfile(Path(raw) / name, pkg / rel)
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(pkg)],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
    assert r.returncode == 0, r.stdout + r.stderr
    return pkg / "tools" / "converse.py"


def test_the_patch_is_idempotent_and_exits_1_on_drift(patched, tmp_path):
    again = tmp_path / "c.py"
    shutil.copyfile(patched, again)
    assert subprocess.run([sys.executable, str(PATCHES / "patch_listening_beat.py"), str(again)],
                          capture_output=True).returncode == 0
    assert again.read_bytes() == patched.read_bytes()
    drift = tmp_path / "d.py"
    drift.write_text("print(1)\n")
    r = subprocess.run([sys.executable, str(PATCHES / "patch_listening_beat.py"), str(drift)],
                       capture_output=True, text=True)
    assert r.returncode == 1 and drift.read_text() == "print(1)\n"


class _FakeStream:
    def __init__(self, callback=None, blocksize=None, **_):
        self.callback, self.blocksize = callback, blocksize

    def __enter__(self):
        for _ in range(3):
            self.callback(np.ones((self.blocksize, 1), dtype=np.int16), self.blocksize, None, None)
        return self

    def __exit__(self, *a):
        return False


class _Spy:
    """Stands in for voice_pill_state in the lifted loop: records beat/end, no files."""

    def __init__(self):
        self.events = []

    def mic_muted(self, *a, **k):
        return False

    def is_paused(self, *a, **k):
        return False

    def mic_mute_state(self, *a, **k):
        return (False, 0)

    def listening_beat(self, *a, **k):
        self.events.append("beat")

    def listening_end(self, *a, **k):
        self.events.append("end")

    def __getattr__(self, name):  # anything else the loop may ask for
        return lambda *a, **k: False


def _loop_ns(patched, spy, monkeypatch, is_speech):
    """The patched recorder (both functions), lifted out of converse.py and run against stubs:
    only its collaborators are fake. The relative imports it makes inside resolve to stubs."""
    import scipy.signal  # noqa: F401  (the loop imports it lazily; keep it out of any timing)
    for name, attrs in {
        "voice_mode": {}, "voice_mode.tools": {},
        "voice_mode.turn_stats": {"no_vad": lambda: _TS(), "start": lambda *a, **k: _TS(),
                                  "finish": lambda *a, **k: None},
        "voice_mode.voice_sensitivity": {"resolve": lambda *a, **k: (2, 1000)},
    }.items():
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        if name == "voice_mode.tools":
            mod.__path__ = []
        monkeypatch.setitem(sys.modules, name, mod)
    sys.modules["voice_mode"].turn_stats = sys.modules["voice_mode.turn_stats"]
    sys.modules["voice_mode"].__path__ = []
    tree = ast.parse(patched.read_text(encoding="utf-8"))
    wanted = ("record_audio_with_silence_detection", "record_audio_with_silence_detection_inner")
    mod = ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted],
                     type_ignores=[])
    state = types.SimpleNamespace(
        snapshot=lambda: types.SimpleNamespace(is_stopped=False, pending_transport=None,
                                               is_skip_forward=False),
        set_listening=lambda on: None, pill_level=lambda *a, **k: None)
    ns = {"__name__": "voice_mode.tools.converse", "__package__": "voice_mode.tools",
          "voice_pill_state": spy, "logger": logging.getLogger("beat-test"),
          "Optional": typing.Optional, "Tuple": typing.Tuple, "np": np, "threading": threading,
          "time": time, "os": os, "sys": sys, "queue": __import__("queue"),
          "get_control_state": lambda: state, "COMMAND_SKIP_BACK": "skip_back",
          "VAD_AVAILABLE": True, "DISABLE_SILENCE_DETECTION": False, "VAD_DEBUG": False, "DEBUG": False,
          "VAD_AGGRESSIVENESS": 2, "SAMPLE_RATE": 24000, "CHANNELS": 1, "VAD_CHUNK_DURATION_MS": 30,
          "SILENCE_THRESHOLD_MS": 1000, "MIN_RECORDING_DURATION": 0.5,
          "INITIAL_SILENCE_GRACE_PERIOD": 0.5,
          "sd": types.SimpleNamespace(InputStream=_FakeStream, PortAudioError=OSError),
          "webrtcvad": types.SimpleNamespace(Vad=lambda _: types.SimpleNamespace(is_speech=is_speech)),
          "signal": __import__("scipy.signal", fromlist=["signal"]),
          "_voice_pill_discard": threading.Event(), "_voice_barge_pending": threading.Event(),
          "_vml_fallback_record": lambda *a, **k: np.array([], dtype=np.int16)}
    exec(compile(mod, "converse.py", "exec"), ns)
    return ns


class _TS:
    def __getattr__(self, name):
        return lambda *a, **k: None


def test_the_patched_loop_beats_each_chunk_and_ends_in_its_finally(patched):
    src = patched.read_text(encoding="utf-8")
    tree = ast.parse(src)
    inner = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                 and n.name == "record_audio_with_silence_detection")
    outer_src = ast.get_source_segment(src, inner)
    assert "voice_pill_state.listening_end()" in outer_src
    # the end sits in a finally clause
    fin = [n for n in ast.walk(inner) if isinstance(n, ast.Try) and n.finalbody]
    assert any("listening_end" in ast.unparse(f) for t in fin for f in t.finalbody)
    loop = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                and n.name == "record_audio_with_silence_detection_inner")
    text = ast.get_source_segment(src, loop)
    beat_at = text.index("voice_pill_state.listening_beat()")
    assert text.index("last_audio_time = time.monotonic()", text.index("A real chunk arrived")) < beat_at
    assert beat_at < text.index("chunks.append(chunk_flat)")


def test_the_patched_loop_beats_per_chunk_and_ends_after_the_last_one(patched, monkeypatch):
    spy, seen = _Spy(), []

    def is_speech(_b, _r):
        seen.append(list(spy.events))
        return False

    ns = _loop_ns(patched, spy, monkeypatch, is_speech)
    ns["record_audio_with_silence_detection"](0.2)
    assert spy.events[:3] == ["beat", "beat", "beat"]  # one per chunk, before it is processed
    assert seen[0] == ["beat"] and seen[1] == ["beat", "beat"]
    assert spy.events[-1] == "end" and spy.events.count("end") == 1


def test_the_end_runs_when_the_loop_raises(patched, monkeypatch):
    spy = _Spy()

    def is_speech(_b, _r):
        raise KeyboardInterrupt("the loop is cut short")

    ns = _loop_ns(patched, spy, monkeypatch, is_speech)
    with pytest.raises(KeyboardInterrupt):
        ns["record_audio_with_silence_detection"](0.2)
    assert spy.events[-1] == "end" and spy.events.count("end") == 1
