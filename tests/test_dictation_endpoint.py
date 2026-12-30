"""The dictation helper's endpoint, main program and wiring (Task 5), driven by fakes.

SAFETY: nothing here opens the real microphone, calls SendInput or registers a real shortcut.
Keys are a fake with the dictation_windows interface (register, loop, stop, Keyboard); the
microphone is a fake sounddevice module. The base folder is a fresh temp folder (a short path,
because an AF_UNIX path may hold about 100 bytes), never ~/.voicemode.
The real named pipe and the real RegisterHotKey are in tests/test_dictation_endpoint_windows.py.
"""
import errno
import json
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation  # noqa: E402
import dictation_client  # noqa: E402
import dictation_windows as dw  # noqa: E402
from hotkeys import parse  # noqa: E402

posix = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX socket")
WAIT = 5.0


@pytest.fixture
def base(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="vd"))
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(d))
    monkeypatch.setenv("HOME", str(d))
    monkeypatch.setenv("USERPROFILE", str(d))
    for key in ("VOICEMODE_DICTATE", "VOICEMODE_DICTATE_KEY", "VOICEMODE_STT_BASE_URLS",
                "VOICEMODE_CONTROL_SOCKET", "VOICEMODE_PTT_KEY", "VOICEMODE_PTT_MACOS_MODIFIERS",
                "VOICEMODE_PTT_ENABLED", "VOICEMODE_DICTATE_INSERT"):
        monkeypatch.delenv(key, raising=False)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _wait(cond, what):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


# -- the endpoint --------------------------------------------------------------------

def test_the_endpoint_is_dictation_sock_in_the_base_folder(base):
    assert dictation_client.socket_path() == base / "dictation.sock"
    assert dictation_client.socket_path(base / "x") == base / "x" / "dictation.sock"


@posix
def test_status_round_trip(base):
    answer = {"state": "listening", "text": "", "message": "", "seq": 3, "key": "Ctrl+Alt+Space"}
    ep = dictation.Endpoint(dictation_client.socket_path(base), lambda: dict(answer))
    ep.start()
    try:
        assert dictation_client.status(base) == answer
        assert dictation_client.status() == answer          # VOICEMODE_BASE_DIR
    finally:
        ep.close()
    assert dictation_client.status(base) == {}
    assert not dictation_client.socket_path(base).exists()  # removed on close


@posix
def test_the_socket_is_owner_only(base):
    ep = dictation.Endpoint(dictation_client.socket_path(base), dict)
    ep.start()
    try:
        mode = stat.S_IMODE(os.stat(dictation_client.socket_path(base)).st_mode)
        assert mode == 0o600
    finally:
        ep.close()


@posix
def test_an_unknown_command_is_answered_unknown(base):
    ep = dictation.Endpoint(dictation_client.socket_path(base), lambda: {"state": "idle"})
    ep.start()
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect(str(dictation_client.socket_path(base)))
        s.sendall(b'{"cmd": "type", "text": "x"}\n')
        assert json.loads(s.makefile("rb").readline()) == {"error": "unknown"}
        s.close()
    finally:
        ep.close()


def test_no_endpoint_is_an_empty_answer_at_once(base):
    began = time.monotonic()
    assert dictation_client.status(base) == {}
    assert time.monotonic() - began < 0.3


@posix
def test_a_server_that_never_answers_costs_at_most_0_3_s(base):
    path = dictation_client.socket_path(base)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(4)
    held = []
    threading.Thread(target=lambda: held.append(srv.accept()), daemon=True).start()
    try:
        began = time.monotonic()
        assert dictation_client.status(base) == {}
        assert time.monotonic() - began < 0.45
    finally:
        srv.close()


@posix
def test_a_stale_socket_file_is_replaced(base):
    path = dictation_client.socket_path(base)
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))
    dead.close()                                       # the file stays, nobody listens
    ep = dictation.Endpoint(path, lambda: {"state": "idle"})
    ep.start()
    try:
        assert dictation_client.status(base) == {"state": "idle"}
    finally:
        ep.close()


def _dead_socket(path):
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))
    dead.close()
    return os.stat(path).st_ino


# Task 9: only a refused connection proves nobody serves the old file. A helper that is slow,
# or one that may not be reached, keeps it. The failures are injected at connect().
NOT_REFUSED = [PermissionError(errno.EACCES, "denied"), socket.timeout("timed out"),
               BlockingIOError(errno.EAGAIN, "try again"), OSError(errno.EPROTOTYPE, "wrong type")]


def _connect_fails(monkeypatch, error):
    def connect(path, timeout):
        raise error
    monkeypatch.setattr(dictation_client, "connect", connect)


@posix
@pytest.mark.parametrize("error", NOT_REFUSED, ids=lambda e: type(e).__name__)
def test_a_socket_that_did_not_refuse_is_kept(base, monkeypatch, error):
    path = dictation_client.socket_path(base)
    ino = _dead_socket(path)
    _connect_fails(monkeypatch, error)
    ep = dictation.Endpoint(path, dict)
    try:
        with pytest.raises(PermissionError):
            ep.start()
    finally:
        ep.close()
    assert os.stat(path).st_ino == ino


@posix
@pytest.mark.parametrize("error", NOT_REFUSED, ids=lambda e: type(e).__name__)
def test_the_new_helper_exits_when_the_old_socket_did_not_refuse(base, monkeypatch, caplog, error):
    path = dictation_client.socket_path(base)
    ino = _dead_socket(path)
    _connect_fails(monkeypatch, error)
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    keys = FakeKeys()
    stop = threading.Event()
    stop.set()                                         # a helper that wrongly starts still ends
    assert dictation.run(keys, base=base, mic=_no_mic, recognise=None,
                         voice_state=lambda: "free", stop=stop) == 0
    assert keys.registered == []
    assert "already_running" in caplog.text
    assert os.stat(path).st_ino == ino


@posix
@pytest.mark.parametrize("error,name", [(PermissionError(errno.EACCES, "denied"), "EACCES"),
                                        (socket.timeout("timed out"), "ETIMEDOUT"),
                                        (OSError(errno.EPROTOTYPE, "wrong type"), "EPROTOTYPE")])
def test_a_kept_socket_is_logged_by_the_errno_name_only(base, monkeypatch, caplog, error, name):
    path = dictation_client.socket_path(base)
    _dead_socket(path)
    _connect_fails(monkeypatch, error)
    caplog.set_level(logging.DEBUG, logger="voice_mode.dictation")
    with pytest.raises(PermissionError):
        dictation.Endpoint(path, dict).start()
    assert [r.getMessage() for r in caplog.records] == [f"dictation: socket_kept {name}"]


# Task 10 (review of Task 9): one helper holds <base>/dictation.lock while it lives, so two
# starting at once cannot both find the old socket dead and unlink each other's new one.

def _locked(base):
    """True when another holder has the lock."""
    import fcntl
    with open(base / "dictation.lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


@posix
def test_the_lock_is_held_while_the_endpoint_serves(base):
    ep = dictation.Endpoint(dictation_client.socket_path(base), dict)
    ep.start()
    try:
        assert _locked(base)
        assert stat.S_IMODE(os.stat(base / "dictation.lock").st_mode) == 0o600
    finally:
        ep.close()
    assert not _locked(base)
    assert (base / "dictation.lock").exists()          # never unlinked: a waiter may hold it open


@posix
def test_a_dead_socket_is_kept_while_another_helper_holds_the_lock(base):
    import fcntl
    path = dictation_client.socket_path(base)
    ino = _dead_socket(path)
    with open(base / "dictation.lock", "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(PermissionError):
            dictation.Endpoint(path, dict).start()
        assert os.stat(path).st_ino == ino
    ep = dictation.Endpoint(path, dict)                # the holder is gone: replaced now
    ep.start()
    ep.close()


@posix
def test_a_helper_exits_when_another_holds_the_lock(base, caplog):
    import fcntl
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    keys, stop = FakeKeys(), threading.Event()
    stop.set()
    with open(base / "dictation.lock", "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        assert dictation.run(keys, base=base, mic=_no_mic, recognise=None,
                             voice_state=lambda: "free", stop=stop) == 0
    assert keys.registered == []
    assert "already_running" in caplog.text


@posix
def test_a_start_that_fails_lets_go_of_the_lock(base):
    path = dictation_client.socket_path(base)
    path.write_text("keep me")
    with pytest.raises(FileExistsError):
        dictation.Endpoint(path, dict).start()
    assert not _locked(base)


@posix
def test_the_socket_is_removed_before_the_lock_is_let_go(base, monkeypatch):
    path = dictation_client.socket_path(base)
    ep = dictation.Endpoint(path, dict)
    ep.start()
    held = []
    real = Path.unlink

    def unlink(self, *a, **kw):
        if self == path:
            held.append(_locked(base))
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "unlink", unlink)
    ep.close()
    assert held == [True]


@posix
def test_the_lock_is_let_go_only_after_the_key_loop_has_ended(base):
    """Fix round 1: another helper must not register the shortcut while this one still has it."""
    keys, seen = FakeKeys(), []

    def loop(on_press, on_release):
        keys.looping.set()
        keys.stopped.wait(WAIT)
        time.sleep(0.7)                                # longer than closing the endpoint takes
        seen.append(_locked(base))
    keys.loop = loop
    with Helper(base, keys):
        _wait(keys.looping.is_set, "the loop")
    assert seen == [True]
    assert not _locked(base)


@posix
def test_a_key_loop_that_does_not_end_keeps_the_lock(base, monkeypatch):
    monkeypatch.setattr(dictation, "KEYS_END_S", 0.05)
    keys, gate = FakeKeys(), threading.Event()

    def loop(on_press, on_release):
        keys.looping.set()
        gate.wait(WAIT)
    keys.loop = loop
    try:
        with Helper(base, keys):
            _wait(keys.looping.is_set, "the loop")
        assert _locked(base)                           # until the process ends
        assert not dictation_client.socket_path(base).exists()
    finally:
        gate.set()


@posix
def test_a_file_that_is_no_socket_is_never_removed(base):
    path = dictation_client.socket_path(base)
    path.write_text("keep me")
    ep = dictation.Endpoint(path, dict)
    with pytest.raises(FileExistsError):
        ep.start()
    ep.close()
    assert path.read_text() == "keep me"


@posix
def test_a_socket_that_vanishes_before_the_connect_is_no_obstacle(base, monkeypatch):
    path = dictation_client.socket_path(base)
    _dead_socket(path)

    def gone(p, timeout):
        os.unlink(p)
        raise FileNotFoundError(errno.ENOENT, "gone")
    monkeypatch.setattr(dictation_client, "connect", gone)
    ep = dictation.Endpoint(path, dict)
    ep.start()
    ep.close()


@posix
def test_a_bad_answer_is_an_empty_status(base):
    ep = dictation.Endpoint(dictation_client.socket_path(base), lambda: ["not", "a", "dict"])
    ep.start()
    try:
        assert dictation_client.status(base) == {}
    finally:
        ep.close()


# -- the shortcut setting (ruling R3) ----------------------------------------------------

def test_an_unset_key_is_the_default_with_no_problem():
    assert dictation.choose_key(None) == (parse("ctrl+alt+space"), "")
    assert dictation.choose_key("  ") == (parse("ctrl+alt+space"), "")


def test_a_valid_key_is_used():
    assert dictation.choose_key("Ctrl + Alt + F9") == (parse("ctrl+alt+f9"), "")


def test_an_invalid_key_falls_back_to_the_default_and_says_why():
    hk, problem = dictation.choose_key("banana+space")
    assert hk == parse("ctrl+alt+space")
    assert "'banana' is not a key name" in problem
    assert problem.endswith("; using Ctrl+Alt+Space")
    assert ".;" not in problem


# -- the insert setting (Task 8b, ruling R-PASTE) ---------------------------------------

@pytest.mark.parametrize("text,method", [(None, "paste"), ("", "paste"), ("  ", "paste"),
                                         ("paste", "paste"), ("type", "type"), (" 'Type' ", "type"),
                                         ('"PASTE"', "paste")])
def test_the_insert_setting(text, method):
    assert dictation.choose_insert(text) == (method, "")


def test_an_invalid_insert_setting_is_paste_and_says_why():
    method, problem = dictation.choose_insert("shout")
    assert method == "paste"
    assert problem == "VOICEMODE_DICTATE_INSERT 'shout' is not paste or type; using paste"


def test_a_long_invalid_insert_setting_is_cut_as_the_key_is():
    _method, problem = dictation.choose_insert("x" * 100)
    assert "'" + "x" * 40 + "...'" in problem


# -- run(): the helper ----------------------------------------------------------------

class FakeKeys:
    """dictation_windows' interface. Registers nothing with the system."""

    def __init__(self, reason=""):
        self.reason = reason
        self.registered = []
        self.looping = threading.Event()
        self.stopped = threading.Event()
        self.handlers = None
        self.loop_thread = None
        self.register_thread = None

    def register(self, hk):
        self.registered.append(hk)
        self.register_thread = threading.get_ident()
        return self.reason

    def loop(self, on_press, on_release):
        self.loop_thread = threading.get_ident()
        self.handlers = (on_press, on_release)
        self.looping.set()
        self.stopped.wait(WAIT * 2)

    def stop(self):
        self.stopped.set()

    class Keyboard:
        made = []

        def __init__(self, insert="paste"):
            self.insert = insert
            FakeKeys.Keyboard.made.append(insert)

        def held(self):
            return False

        def type(self, text):
            raise AssertionError("a test typed")


class SpyDictation:
    def __init__(self):
        self.closed = threading.Event()
        self.presses = 0

    def press(self):
        self.presses += 1

    def release(self):
        pass

    def status(self):
        return {"state": "idle", "text": "", "message": "", "seq": 0}

    def close(self):
        self.closed.set()


class Helper:
    """run() on its own thread, stopped by the test."""

    def __init__(self, base, keys=None, dictation_obj=None):
        self.keys = keys or FakeKeys()
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.rc = None
        self.thread = threading.Thread(target=self._run, args=(base, dictation_obj), daemon=True)

    def _run(self, base, dictation_obj):
        self.rc = dictation.run(self.keys, base=base, mic=_no_mic, recognise=None,
                                voice_state=lambda: "free", stop=self.stop, ready=self.ready.set,
                                dictation=dictation_obj)

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(WAIT), "the helper never got ready"
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(WAIT)
        assert not self.thread.is_alive()


def _no_mic():
    raise AssertionError("a test opened the microphone")


@posix
def test_the_helper_serves_its_status_with_the_key_in_use(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_DICTATE_KEY", "ctrl+alt+f9")
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        got = dictation_client.status(base)
        assert got["state"] == "idle" and got["message"] == "" and got["key"] == "Ctrl+Alt+F9"
        assert h.keys.registered == [parse("ctrl+alt+f9")]
        assert h.keys.loop_thread == h.keys.register_thread     # RegisterHotKey binds the thread
    assert h.rc == 0
    assert dictation_client.status(base) == {}


@posix
def test_an_invalid_key_uses_the_default_and_status_names_both(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_DICTATE_KEY", "banana+space")
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        got = dictation_client.status(base)
        assert h.keys.registered == [parse("ctrl+alt+space")]
        assert got["key"] == "Ctrl+Alt+Space"
        assert got["state"] != "problem"                        # R3: dictation still works
        assert "'banana' is not a key name" in got["message"]
        assert got["message"].endswith("; using Ctrl+Alt+Space")


@posix
@pytest.mark.parametrize("setting,method", [(None, "paste"), ("type", "type"), ("paste", "paste")])
def test_the_helper_writes_by_the_insert_setting(base, monkeypatch, setting, method):
    if setting is not None:
        monkeypatch.setenv("VOICEMODE_DICTATE_INSERT", setting)
    FakeKeys.Keyboard.made.clear()
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        assert FakeKeys.Keyboard.made == [method]
        assert dictation_client.status(base)["message"] == ""


@posix
def test_an_invalid_insert_setting_pastes_and_status_says_why(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_DICTATE_INSERT", "shout")
    FakeKeys.Keyboard.made.clear()
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        got = dictation_client.status(base)
        assert FakeKeys.Keyboard.made == ["paste"]
        assert got["state"] != "problem"
        assert got["message"] == "VOICEMODE_DICTATE_INSERT 'shout' is not paste or type; using paste"


@posix
def test_both_setting_problems_are_said(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_DICTATE_INSERT", "shout")
    monkeypatch.setenv("VOICEMODE_DICTATE_KEY", "banana+space")
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        got = dictation_client.status(base)["message"]
        assert "'banana' is not a key name" in got and "'shout' is not paste or type" in got


@posix
def test_a_shortcut_that_cannot_be_had_is_a_problem_and_the_helper_stays(base):
    keys = FakeKeys(reason="Ctrl+Alt+Space is used by another program")
    with Helper(base, keys) as h:
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the problem")
        got = dictation_client.status(base)
        assert got["message"] == "Ctrl+Alt+Space is used by another program"
        assert got["key"] == "Ctrl+Alt+Space"
        assert not keys.looping.is_set()                        # no loop without the shortcut
        time.sleep(0.2)
        assert h.thread.is_alive()                              # still serving status
    assert h.rc == 0


@posix
@pytest.mark.parametrize("settings,label", [({"VOICEMODE_PTT_KEY": "ctrl+alt+space"}, "Ctrl+Alt+Space"),
                                            ({"VOICEMODE_DICTATE_KEY": "Ctrl + Space"}, "Ctrl+Space"),
                                            ({"VOICEMODE_PTT_KEY": "f9", "VOICEMODE_DICTATE_KEY": "F9"}, "F9")])
def test_talk_and_dictation_on_the_same_keys_is_reported_and_dictation_does_not_start(
        base, monkeypatch, caplog, settings, label):
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    keys = FakeKeys()
    with Helper(base, keys) as h:
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the problem")
        got = dictation_client.status(base)
        assert got["lasting"] is True                           # the pill shows it, not as a turn
        assert label in got["message"] and "push-to-talk" in got["message"]
        assert "VOICEMODE_DICTATE_KEY" in got["message"]
        assert keys.registered == [] and not keys.looping.is_set()   # the shortcut is not taken
        time.sleep(0.2)
        assert h.thread.is_alive()                              # still serving status
    assert h.rc == 0
    assert "key_same_as_talk" in caplog.text


@posix
@pytest.mark.parametrize("off", ["false", "0", "no", "OFF", '"false"'])
def test_same_keys_is_no_problem_while_push_to_talk_is_off(base, monkeypatch, caplog, off):
    """Fix round 1: with push-to-talk off no listener takes the talk key, so dictation may."""
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", off)
    monkeypatch.setenv("VOICEMODE_PTT_KEY", "ctrl+alt+space")
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        assert dictation_client.status(base)["state"] == "idle"
        assert h.keys.registered == [parse("ctrl+alt+space")]
    assert "key_same_as_talk" not in caplog.text


def test_same_as_talk_reads_push_to_talk_off():
    settings = {"VOICEMODE_PTT_KEY": "ctrl+alt+space"}
    read = lambda name, default=None: settings.get(name, default)   # noqa: E731
    hk = parse("ctrl+alt+space")
    assert dictation.same_as_talk(hk, read)                         # unset: a listener may run
    settings["VOICEMODE_PTT_ENABLED"] = "true"
    assert dictation.same_as_talk(hk, read)
    settings["VOICEMODE_PTT_ENABLED"] = "off"
    assert dictation.same_as_talk(hk, read) == ""


@posix
def test_different_talk_and_dictation_keys_both_work(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_PTT_KEY", "ctrl+shift+space")   # not the same as Ctrl+Alt+Space
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        assert dictation_client.status(base)["state"] == "idle"


@posix
def test_a_second_helper_exits_before_registering_anything(base, caplog):
    with Helper(base) as first:
        _wait(first.keys.looping.is_set, "the first loop")
        second = FakeKeys()
        caplog.set_level(logging.INFO, logger="voice_mode.dictation")
        rc = dictation.run(second, base=base, mic=_no_mic, recognise=None,
                           voice_state=lambda: "free", stop=threading.Event())
        assert rc == 0
        assert second.registered == []
        assert "already_running" in caplog.text
        assert dictation_client.status(base)["state"] == "idle"   # the first still answers


@posix
def test_a_stop_closes_the_dictation_and_ends_the_loop(base):
    spy = SpyDictation()
    with Helper(base, dictation_obj=spy) as h:
        _wait(h.keys.looping.is_set, "the loop")
        h.keys.handlers[0]()
        assert spy.presses == 1                                 # the loop drives the dictation
    assert spy.closed.is_set()                                  # R13
    assert h.keys.stopped.is_set()


# -- the stop request (Windows' `dictate off`; served here by a fake switch) ------------------

def _ask(base, request):
    """One raw request line to the endpoint; its answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(str(dictation_client.socket_path(base)))
        s.sendall(json.dumps(request).encode("utf-8") + b"\n")
        return json.loads(s.makefile("rb").readline())


@posix
@pytest.mark.parametrize("pid", [os.getpid, os.getppid], ids=["itself", "its launcher"])
def test_a_stop_request_for_this_helper_is_answered_then_done(base, pid):
    """The launcher: a virtual environment's pythonw.exe starts the real one as its child, and
    the launcher's pid is the recorded one."""
    asked = threading.Event()
    ep = dictation.Endpoint(dictation_client.socket_path(base), dict, asked.set)
    ep.start()
    try:
        assert dictation_client.request_stop(pid(), base) is True
        assert asked.wait(WAIT)
    finally:
        ep.close()


@posix
@pytest.mark.parametrize("request_", [{"cmd": "stop", "pid": 1 << 30}, {"cmd": "stop"},
                                      {"cmd": "stop", "pid": True}, {"cmd": "stop", "pid": "x"}])
def test_a_stop_request_for_another_process_stops_nothing(base, request_):
    asked = []
    ep = dictation.Endpoint(dictation_client.socket_path(base), dict, lambda: asked.append(1))
    ep.start()
    try:
        assert _ask(base, request_) == {"error": "other"}
        assert dictation_client.request_stop(1 << 30, base) is False
    finally:
        ep.close()
    assert asked == []


@posix
def test_a_helper_that_does_not_know_the_stop_request_says_so(base):
    """An older helper, and one on a Mac or Linux: `unknown`, as any other word."""
    ep = dictation.Endpoint(dictation_client.socket_path(base), dict)
    ep.start()
    try:
        assert _ask(base, {"cmd": "stop", "pid": os.getpid()}) == {"error": "unknown"}
        assert dictation_client.request_stop(os.getpid(), base) is False
        assert dictation_client.status(base) == {}
    finally:
        ep.close()


def test_a_stop_request_with_no_helper_is_false_at_once(base):
    began = time.monotonic()
    assert dictation_client.request_stop(os.getpid(), base) is False
    assert time.monotonic() - began < 0.3


class _Pasting(SpyDictation):
    """A turn between its paste and the restore: it ends 0.3 s after close()."""

    def __init__(self):
        super().__init__()
        self.restored = False

    def join(self, timeout):
        assert self.closed.is_set()
        time.sleep(0.3)
        self.restored = True
        return True


@posix
def test_a_stop_request_ends_the_helper_by_its_normal_stop_path(base, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    monkeypatch.setattr(dictation, "STOP_BY_REQUEST", True)          # as on Windows
    turn = _Pasting()
    with Helper(base, dictation_obj=turn) as h:
        _wait(h.keys.looping.is_set, "the loop")
        assert dictation_client.request_stop(os.getpid(), base) is True
        h.thread.join(WAIT)
        assert not h.thread.is_alive()
    assert h.rc == 0                                            # so `dictate run` never restarts it
    assert turn.restored and h.keys.stopped.is_set()
    assert "stop_requested" in caplog.text


@posix
def test_off_windows_the_helper_serves_no_stop_request(base):
    assert dictation.STOP_BY_REQUEST is False
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        assert dictation_client.request_stop(os.getpid(), base) is False
        assert not h.stop.is_set() and dictation_client.status(base)["state"] == "idle"


@posix
def test_a_loop_that_ends_by_itself_is_a_problem(base):
    keys = FakeKeys()
    keys.loop = lambda on_press, on_release: keys.looping.set()   # returns at once
    with Helper(base, keys):
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the problem")
        assert dictation_client.status(base)["message"] == dictation.KEYS_STOPPED


def test_main_off_windows_says_not_supported_and_exits_0(monkeypatch, capsys):
    monkeypatch.setattr(dictation.sys, "platform", "linux")
    assert dictation.main([]) == 0
    assert "not supported here" in capsys.readouterr().err


def test_main_picks_the_keys_module_of_the_platform():
    """Dictation standalone Task 6: main loads the platform's keys module by name; none here."""
    assert dictation.platform_keys("win32") is dw
    assert dictation.platform_keys("linux") is None


def _mac_setting(monkeypatch, home, text):
    """A pretend Mac's home whose voicemode.env holds `text` (None: no file)."""
    (home / ".voicemode").mkdir(parents=True)
    if text is not None:
        (home / ".voicemode" / "voicemode.env").write_text(text)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))                # Path.home() on Windows
    monkeypatch.setattr(dictation.sys, "platform", "darwin")


def test_main_on_a_mac_loads_dictation_macos(monkeypatch, tmp_path):
    """Task 9: the Mac keys module (Task 10) is faked; main must import it and hand it to run."""
    _mac_setting(monkeypatch, tmp_path / "home", "VOICEMODE_DICTATE=on\n")
    fake = types.ModuleType("dictation_macos")
    monkeypatch.setitem(sys.modules, "dictation_macos", fake)
    monkeypatch.setattr(dictation, "install_stop_handlers", lambda stop: None)
    given = []
    monkeypatch.setattr(dictation, "run", lambda keys, **kw: given.append(keys) or 0)
    assert dictation.main([]) == 0
    assert given == [fake]


@posix
@pytest.mark.parametrize("text", [None, "", "VOICEMODE_DICTATE=off\n", "VOICEMODE_DICTATE=\n"])
def test_main_on_a_mac_starts_nothing_while_dictation_is_off(monkeypatch, tmp_path, text):
    """Task 12 ruling: the LaunchAgent starts main() whatever the setting says, so main() looks, as
    `dictate run` does on Windows: voicemode.env only, exit 0, no shortcut, no endpoint, one code."""
    home = tmp_path / "home"
    _mac_setting(monkeypatch, home, text)
    monkeypatch.setenv("VOICEMODE_DICTATE", "on")               # the environment does not count
    monkeypatch.setattr(dictation, "platform_keys", lambda platform=None: pytest.fail("keys loaded"))
    monkeypatch.setattr(dictation, "run", lambda *a, **k: pytest.fail("the helper ran"))
    log_file = tmp_path / "dictation.log"
    assert dictation.main(["--log", str(log_file)]) == 0
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and "dictation: switched_off" in lines[0]
    assert not (home / ".voicemode" / "dictation.sock").exists()


def test_main_on_windows_leaves_the_setting_to_dictate_run(monkeypatch, tmp_path):
    """Windows looks in `dictate run`, before the helper starts: main() itself is as before."""
    _mac_setting(monkeypatch, tmp_path / "home", "VOICEMODE_DICTATE=off\n")
    _MainWorld(monkeypatch)
    ran = []
    monkeypatch.setattr(dictation, "run", lambda *a, **k: ran.append(1) or 0)
    assert dictation.main([]) == 0 and ran == [1]


class _MainWorld:
    """main() on a pretend Windows with FakeKeys; the stop handlers are not installed (they
    would replace pytest's Ctrl-C handler)."""

    def __init__(self, monkeypatch, keys=None):
        self.keys = keys or FakeKeys()
        self.handlers = []
        monkeypatch.setattr(dictation.sys, "platform", "win32")
        monkeypatch.setattr(dictation, "platform_keys", lambda platform=None: self.keys)
        monkeypatch.setattr(dictation, "install_stop_handlers", lambda stop: self.handlers.append(stop))


@posix
def test_a_second_dictate_run_exits_0_at_once_when_the_endpoint_is_taken(base, monkeypatch, tmp_path):
    log_file = tmp_path / "run" / "dictation.log"
    with Helper(base) as first:
        _wait(first.keys.looping.is_set, "the first loop")
        world = _MainWorld(monkeypatch)
        began = time.monotonic()
        assert dictation.main(["--log", str(log_file)]) == 0
        assert time.monotonic() - began < 1.0
        assert world.keys.registered == []                      # never took the shortcut
        assert dictation_client.status(base)["state"] == "idle"   # the first still answers
    text = log_file.read_text(encoding="utf-8")
    assert "already_running" in text
    assert "voice_mode.dictation" in text                       # the helper's own log lines
    # The handler is gone again: a later log line does not reach the file.
    logging.getLogger("voice_mode.dictation").warning("after main")
    assert "after main" not in log_file.read_text(encoding="utf-8")


@posix
def test_main_with_log_writes_the_helpers_lines_to_that_file_and_runs_until_stopped(base, monkeypatch, tmp_path):
    log_file = tmp_path / "deeper" / "run" / "dictation.log"
    world = _MainWorld(monkeypatch)
    monkeypatch.setattr(dictation, "recogniser", lambda: None)
    monkeypatch.setattr(dictation, "sounddevice_mic", lambda: _no_mic)
    monkeypatch.setattr(dictation, "_own_box", lambda: None)
    rc = []
    t = threading.Thread(target=lambda: rc.append(dictation.main(["--log", str(log_file)])), daemon=True)
    t.start()
    _wait(world.keys.looping.is_set, "the loop")
    assert dictation_client.status(base)["state"] == "idle"
    world.handlers[0].set()                                     # what Ctrl-C or SIGTERM does
    t.join(WAIT)
    assert rc == [0]
    text = log_file.read_text(encoding="utf-8")
    assert "dictation: ready" in text and "dictation: stopped" in text


def test_main_logs_an_uncaught_error_by_its_type_and_exits_1(monkeypatch, tmp_path):
    """pythonw has no stderr: an error that escapes the helper is logged by its type name (never
    its text, which may hold anything), and the exit code says it failed (Task 8b)."""
    _MainWorld(monkeypatch)
    marker = "zanzibarquokka"

    def boom(*a, **k):
        raise LookupError(marker)
    monkeypatch.setattr(dictation, "run", boom)
    log_file = tmp_path / "dictation.log"
    assert dictation.main(["--log", str(log_file)]) == 1
    text = log_file.read_text(encoding="utf-8")
    assert "dictation: crashed LookupError" in text
    assert marker not in text


def test_main_logs_an_escaping_thread_error_by_its_type_only(monkeypatch, tmp_path):
    """Review M6: a turn thread's error never reaches pythonw's missing stderr; it is logged by
    type name (its message could hold words), and the old hook is back after main."""
    _MainWorld(monkeypatch)
    marker = "zanzibarquokka"
    before = threading.excepthook

    def run_with_a_failing_thread(*a, **k):
        def boom():
            raise KeyError(marker)
        t = threading.Thread(target=boom)
        t.start()
        t.join(WAIT)
        return 0
    monkeypatch.setattr(dictation, "run", run_with_a_failing_thread)
    log_file = tmp_path / "dictation.log"
    assert dictation.main(["--log", str(log_file)]) == 0
    text = log_file.read_text(encoding="utf-8")
    assert "dictation: thread_crashed KeyError" in text
    assert marker not in text
    assert threading.excepthook is before


def test_main_says_not_supported_off_windows_also_with_a_log(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dictation.sys, "platform", "linux")
    log_file = tmp_path / "dictation.log"
    assert dictation.main(["--log", str(log_file)]) == 0
    assert "not supported here" in capsys.readouterr().err


# -- the local voice state: one read in flight (parked from Task 2) -----------------------

def test_a_stuck_local_voice_state_read_is_not_started_again(monkeypatch):
    gate = threading.Event()
    calls = []

    def status():
        calls.append(1)
        gate.wait(WAIT)
        return {}
    read = dictation.voice_state_reader(status=status, paused=lambda: False, muted=lambda: False,
                                        timeout=0.05, homes=[])
    try:
        for _ in range(3):
            began = time.monotonic()
            with pytest.raises(TimeoutError):
                read()
            assert time.monotonic() - began < 0.3
        assert len(calls) == 1                                  # one stuck read, not three
        assert sum(t.name == "dictation-voice-state" for t in threading.enumerate()) == 1
    finally:
        gate.set()
    _wait(lambda: not any(t.name == "dictation-voice-state" for t in threading.enumerate()), "the read")
    assert read() == "free"                                     # unstuck: read again
    assert len(calls) == 2


# -- the voice home's talk key, missed at start: read again later, never at a press -------

@posix
def test_a_home_talk_key_missed_at_start_is_read_again_off_the_press_path(base, monkeypatch, caplog):
    import dictation_voice_home as vh
    home = base / "wsl-home"
    (home / "pill").mkdir(parents=True)
    (home / "voicemode.env").write_text("VOICEMODE_PTT_KEY=ctrl+alt+space\n", encoding="utf-8")
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    monkeypatch.setattr(vh, "HOME_ENV_TIMEOUT_S", 0.05)
    monkeypatch.setattr(dictation, "TALK_RECHECK_S", 0.05)
    gate = threading.Event()
    real = vh._read_home_env
    readers = []

    def slow_then_real(h):
        readers.append(threading.current_thread().name)
        if len(readers) == 1:
            gate.wait(WAIT)                                     # WSL slow at helper start
        return real(h)
    monkeypatch.setattr(vh, "_read_home_env", slow_then_real)
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")                # started with the key: no clash seen
        assert h.keys.registered == [parse("ctrl+alt+space")]
        gate.set()
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the late clash")
        got = dictation_client.status(base)
        assert "push-to-talk" in got["message"] and "Ctrl+Alt+Space" in got["message"]
        assert got["message"] != dictation.KEYS_STOPPED         # the reason, not "stopped working"
        assert h.keys.stopped.is_set()                          # the shortcut is given up
        time.sleep(0.2)
        assert h.thread.is_alive()                              # still serving status
        assert dictation_client.status(base)["message"] == got["message"]
    assert "key_same_as_talk_late" in caplog.text
    assert all(name.startswith("dictation-voice-home") for name in readers)


@posix
def test_a_home_talk_key_read_again_without_a_clash_stops_reading(base, monkeypatch):
    import dictation_voice_home as vh
    home = base / "wsl-home"
    (home / "pill").mkdir(parents=True)
    (home / "voicemode.env").write_text("VOICEMODE_PTT_KEY=f8\n", encoding="utf-8")
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    monkeypatch.setattr(vh, "HOME_ENV_TIMEOUT_S", 0.05)
    monkeypatch.setattr(dictation, "TALK_RECHECK_S", 0.05)
    gate = threading.Event()
    real = vh._read_home_env
    reads = []

    def slow_then_real(h):
        reads.append(1)
        if len(reads) == 1:
            gate.wait(WAIT)
        return real(h)
    monkeypatch.setattr(vh, "_read_home_env", slow_then_real)
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        gate.set()
        _wait(lambda: len(reads) >= 2, "the second read")
        time.sleep(0.4)
        assert len(reads) == 2                                  # read once more, then no more
        assert dictation_client.status(base)["state"] == "idle"
        assert not h.keys.stopped.is_set()


def _env_threads():
    return sum(t.name == "dictation-voice-home-env" for t in threading.enumerate())


def test_a_hung_home_env_read_is_not_started_again(tmp_path, monkeypatch):
    """Review of Task 6 (Important): one read of a home's voicemode.env in flight at a time; a
    hung \\\\wsl.localhost share must not leak a thread per call."""
    import dictation_voice_home as vh
    home = tmp_path / "hung"
    gate = threading.Event()
    calls = []
    monkeypatch.setattr(vh, "HOME_ENV_TIMEOUT_S", 0.05)
    monkeypatch.setattr(vh, "_read_home_env", lambda h: calls.append(1) or gate.wait(WAIT) and {})
    before = _env_threads()
    try:
        for _ in range(5):
            began = time.monotonic()
            assert vh.home_setting_read(home, "VOICEMODE_PTT_KEY") == (None, True)
            assert time.monotonic() - began < 0.3
        assert len(calls) == 1
        assert _env_threads() - before == 1
    finally:
        gate.set()
    _wait(lambda: _env_threads() == before, "the read to end")
    assert vh.home_setting_read(home, "VOICEMODE_PTT_KEY") == (None, False)   # free again: read
    assert len(calls) == 2


@posix
def test_a_home_that_never_answers_keeps_at_most_one_reader_over_many_rechecks(base, monkeypatch):
    import dictation_voice_home as vh
    home = base / "wsl-home"
    (home / "pill").mkdir(parents=True)
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    monkeypatch.setattr(vh, "HOME_ENV_TIMEOUT_S", 0.02)
    monkeypatch.setattr(dictation, "TALK_RECHECK_S", 0.05)
    gate = threading.Event()
    calls = []
    monkeypatch.setattr(vh, "_read_home_env", lambda h: calls.append(1) or gate.wait(WAIT) and {})
    before = _env_threads()
    try:
        with Helper(base) as h:
            _wait(h.keys.looping.is_set, "the loop")
            time.sleep(0.6)                                     # about 10 recheck periods
            assert _env_threads() - before <= 1
            assert len(calls) == 1
            assert dictation_client.status(base)["state"] == "idle"
    finally:
        gate.set()


@posix
def test_a_late_talk_key_never_overwrites_a_shortcut_that_could_not_be_had(base, monkeypatch, caplog):
    """Review of Task 6 (minor 4): the home is read again only while the key loop runs."""
    import dictation_voice_home as vh
    home = base / "wsl-home"
    (home / "pill").mkdir(parents=True)
    (home / "voicemode.env").write_text("VOICEMODE_PTT_KEY=ctrl+alt+space\n", encoding="utf-8")
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    monkeypatch.setattr(vh, "HOME_ENV_TIMEOUT_S", 0.05)
    monkeypatch.setattr(dictation, "TALK_RECHECK_S", 0.05)
    gate = threading.Event()
    real = vh._read_home_env
    reads = []

    def slow_then_real(h):
        reads.append(1)
        if len(reads) == 1:
            gate.wait(WAIT)
        return real(h)
    monkeypatch.setattr(vh, "_read_home_env", slow_then_real)
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    keys = FakeKeys(reason="Ctrl+Alt+Space is used by another program")
    with Helper(base, keys):
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the problem")
        gate.set()
        time.sleep(0.4)
        assert dictation_client.status(base)["message"] == "Ctrl+Alt+Space is used by another program"
        assert len(reads) == 1                                  # no loop: not read again
    assert "key_same_as_talk_late" not in caplog.text


# -- the wiring --------------------------------------------------------------------------

@pytest.mark.parametrize("status,paused,want", [
    ({"listening": True}, False, "listening"),
    ({"holding": True}, False, "listening"),          # push-to-talk is recording
    ({"speaking": True}, False, "free"),              # a spoken reply does not block (spec)
    ({}, True, "muted"),
    ({"listening": True}, True, "listening"),
    ({}, False, "free"),
])
def test_voice_state(status, paused, want):
    read = dictation.voice_state_reader(status=lambda: status, paused=lambda: paused,
                                        muted=lambda: False)
    assert read() == want


def test_voice_state_is_bounded():
    gate = threading.Event()
    read = dictation.voice_state_reader(status=lambda: gate.wait(5) or {}, paused=lambda: False,
                                        muted=lambda: False)
    began = time.monotonic()
    with pytest.raises(TimeoutError):                 # Dictation takes a raise as free (R8)
        read()
    assert time.monotonic() - began < 0.45
    gate.set()


def test_voice_state_reads_the_control_socket_and_the_paused_file(base, monkeypatch):
    import voice_pill_state as st
    seen = []
    monkeypatch.setattr(st, "_status", lambda path: seen.append(path) or {"listening": True})
    assert dictation.voice_state_reader()() == "listening"
    assert seen == [base / "control.sock"]
    monkeypatch.setattr(st, "_status", lambda path: {})
    monkeypatch.setattr(st, "is_paused", lambda base=None: True)
    assert dictation.voice_state_reader()() == "muted"


def test_voice_state_is_muted_by_the_pills_mute_mic(base, monkeypatch):
    """The pill's Mute mic (mic_muted) blocks dictation as well as its Pause (spec)."""
    import voice_pill_state as st
    monkeypatch.setattr(st, "_status", lambda path: {})
    monkeypatch.setattr(st, "is_paused", lambda base=None: False)
    monkeypatch.setattr(st, "mic_muted", lambda base=None: True)
    assert dictation.voice_state_reader()() == "muted"
    monkeypatch.setattr(st, "mic_muted", lambda base=None: False)
    assert dictation.voice_state_reader()() == "free"


def test_voice_state_mute_mic_injected():
    read = dictation.voice_state_reader(status=lambda: {}, paused=lambda: False,
                                        muted=lambda: True)
    assert read() == "muted"


def test_recogniser_is_none_without_a_local_speech_server(base, monkeypatch):
    assert dictation.recogniser() is None
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", "https://api.openai.com/v1")
    assert dictation.recogniser() is None
    monkeypatch.setenv("VOICEMODE_STT_BASE_URLS", "http://127.0.0.1:22022/v1")
    assert callable(dictation.recogniser())


class FakeStream:
    instances = []

    def __init__(self, open_delay=0.0, stop_gate=None, **kw):
        self.kw = kw
        self.started = self.stopped = self.closed = False
        self.active = True
        self.open_delay = open_delay
        self.stop_gate = stop_gate     # an Event: stop() hangs until it is set
        FakeStream.instances.append(self)

    def start(self):
        time.sleep(self.open_delay)
        self.started = True

    def stop(self):
        if self.stop_gate is not None:
            self.stop_gate.wait(WAIT)
        self.stopped = True

    def close(self):
        self.closed = True

    def feed(self, samples):
        self.kw["callback"](np.asarray(samples, dtype=np.int16).reshape(-1, 1), len(samples), None, None)


class FakeSd:
    def __init__(self, open_delay=0.0, fail=None, stop_gate=None):
        self.open_delay, self.fail, self.stop_gate = open_delay, fail, stop_gate

    def InputStream(self, **kw):
        if self.fail:
            raise self.fail
        return FakeStream(self.open_delay, self.stop_gate, **kw)


def test_mic_opens_16k_mono_int16_and_closes():
    FakeStream.instances.clear()
    mic = dictation.sounddevice_mic(FakeSd())
    with mic() as blocks:
        s = FakeStream.instances[-1]
        assert (s.kw["samplerate"], s.kw["channels"], s.kw["dtype"]) == (16000, 1, "int16")
        assert s.started
        s.feed([1, 2, 3])
        it = iter(blocks)
        assert list(next(it)) == [1, 2, 3]
    assert s.stopped and s.closed


def test_mic_yields_at_least_every_0_1_s():
    mic = dictation.sounddevice_mic(FakeSd())
    with mic() as blocks:
        it = iter(blocks)
        began = time.monotonic()
        block = next(it)
        assert len(block) == 0
        assert time.monotonic() - began < 0.2


def test_mic_open_is_bounded_and_a_late_stream_is_closed():
    FakeStream.instances.clear()
    mic = dictation.sounddevice_mic(FakeSd(open_delay=0.5), open_timeout=0.1)
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        with mic():
            pass
    assert time.monotonic() - began < 0.4
    s = FakeStream.instances[-1]
    _wait(lambda: s.closed, "the late stream to be closed")


def test_mic_open_error_is_raised():
    mic = dictation.sounddevice_mic(FakeSd(fail=OSError("no device")))
    with pytest.raises(OSError):
        with mic():
            pass


def test_mic_raises_when_the_callback_simply_stops(monkeypatch):
    """An unplugged microphone: sounddevice's callback stops coming, no exception anywhere.
    The blocks raise OSError after about MIC_DEAD_S of nothing (Review Focus 3)."""
    monkeypatch.setattr(dictation, "MIC_DEAD_S", 0.3)
    FakeStream.instances.clear()
    mic = dictation.sounddevice_mic(FakeSd())
    began = time.monotonic()
    with pytest.raises(OSError):
        with mic() as blocks:
            s = FakeStream.instances[-1]
            s.feed([1, 2, 3])
            for _block in blocks:      # nothing more ever arrives
                assert time.monotonic() - began < WAIT
    assert time.monotonic() - began < 1.5


def test_mic_raises_when_the_stream_is_no_longer_active():
    FakeStream.instances.clear()
    mic = dictation.sounddevice_mic(FakeSd())
    began = time.monotonic()
    with pytest.raises(OSError):
        with mic() as blocks:
            FakeStream.instances[-1].active = False
            for _block in blocks:
                assert time.monotonic() - began < WAIT
    assert time.monotonic() - began < 0.5


def test_mic_quiet_but_alive_does_not_raise(monkeypatch):
    """Blocks of silence keep coming from a live device: that is not a lost microphone."""
    monkeypatch.setattr(dictation, "MIC_DEAD_S", 0.3)
    FakeStream.instances.clear()
    mic = dictation.sounddevice_mic(FakeSd())
    with mic() as blocks:
        s = FakeStream.instances[-1]
        it = iter(blocks)
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            s.feed([0] * 10)
            next(it)


def test_a_hanging_close_does_not_block_the_next_press(monkeypatch):
    """PortAudio's stop can hang after the device went away. The turn still ends with
    "No microphone" and the next press opens the microphone again."""
    monkeypatch.setattr(dictation, "MIC_DEAD_S", 0.2)
    monkeypatch.setattr(dictation, "MIC_CLOSE_TIMEOUT_S", 0.2)
    FakeStream.instances.clear()
    hang = threading.Event()
    sd = FakeSd(stop_gate=hang)

    class Keys:
        def held(self):
            return False

        def type(self, text):
            raise AssertionError("nothing may be typed")

    d = dictation.Dictation(dictation.sounddevice_mic(sd), lambda audio: "x", Keys(),
                            lambda: "free", lambda: None)
    try:
        d.press()
        _wait(lambda: d.status().get("message") == dictation.NO_MIC, "No microphone")
        assert len(FakeStream.instances) == 1
        d.press()
        _wait(lambda: len(FakeStream.instances) == 2, "the next press to open the microphone")
    finally:
        d.close()
        hang.set()


# -- dictation_windows: deferred minor 7 ---------------------------------------------------

def test_register_stores_api_before_the_thread():
    """A stop() between the two stores must find the api it posts with."""
    class Api:
        def __init__(self):
            self.posted = []

        def register(self, ident, mods, vk):
            return 0

        def ensure_queue(self):
            pass

        def thread_id(self):
            return 77

        def post_quit(self, tid):
            self.posted.append(tid)
            return True

    class Spy(dw._State):
        def __setattr__(self, name, value):
            object.__setattr__(self, name, value)
            if name == "thread" and value is not None:
                dw.stop()                       # a concurrent stop, with no api argument

    api = Api()
    dw._reset()
    dw._state = Spy()
    try:
        assert dw.register(parse("ctrl+alt+shift+f19"), api=api) == ""
        assert api.posted == [77]
    finally:
        dw._reset()


# -- voice_pill_state: the helper's failure is news only while it is wanted ---------------

def test_a_dictation_failure_is_news_only_while_dictation_is_on(base, monkeypatch, tmp_path):
    """Since standalone Task 6 no host writes a dictation failure record (dictation is no host
    helper); an old one is shown only while dictation is on in voicemode.env (ruling: the
    environment is ignored for VOICEMODE_DICTATE)."""
    import voice_pill_state as st
    home = tmp_path / "vm-home"
    home.mkdir()
    monkeypatch.setattr(st, "upstream_home", lambda: home)
    monkeypatch.delenv("VOICEMODE_DICTATE", raising=False)
    assert st.HELPER_NAMES["dictation"] == "dictation"
    assert not st._helper_wanted("dictation")
    monkeypatch.setenv("VOICEMODE_DICTATE", "on")
    assert not st._helper_wanted("dictation")          # the environment alone: not on
    (home / "voicemode.env").write_text("VOICEMODE_DICTATE=on\n")
    assert st._helper_wanted("dictation")
    monkeypatch.setenv("VOICEMODE_DICTATE", "off")
    assert st._helper_wanted("dictation")              # the file decides


@pytest.mark.parametrize("text,on", [("", False), ("VOICEMODE_DICTATE=on\n", True),
                                     ("VOICEMODE_DICTATE=TRUE\n", True), ('VOICEMODE_DICTATE="on"\n', True),
                                     ("VOICEMODE_DICTATE=off\n", False), ("VOICEMODE_DICTATE=yes\n", False)])
def test_dictation_switched_on_reads_voicemode_env_only(tmp_path, monkeypatch, text, on):
    import voice_pill_state as st
    (tmp_path / "voicemode.env").write_text(text)
    monkeypatch.setenv("VOICEMODE_DICTATE", "off" if on else "on")
    assert st.dictation_switched_on(tmp_path) is on


# -- Task 6: the pill shows it ------------------------------------------------------------

class FakeAutostart:
    def __init__(self, block=None):
        self.calls = []
        self.block = block

    def start_for_dictation(self, base):
        self.calls.append(Path(base))
        if self.block is not None:
            self.block.wait(WAIT)
        return ("started", "")


def test_show_starts_the_pill_window_for_the_box_without_waiting(base, monkeypatch):
    gate = threading.Event()
    fake = FakeAutostart(block=gate)
    monkeypatch.setattr(dictation, "_pill_autostart", lambda: fake)
    show = dictation.pill_shower(base)
    began = time.monotonic()
    show()                                                      # the turn never waits for a window
    assert time.monotonic() - began < 0.2
    _wait(lambda: fake.calls, "the pill start")
    assert fake.calls == [base / "pill"]
    gate.set()


def test_a_pill_that_cannot_start_is_logged_without_words_and_dictation_goes_on(base, monkeypatch, caplog):
    class Broken:
        def start_for_dictation(self, b):
            raise OSError("no powershell here")
    monkeypatch.setattr(dictation, "_pill_autostart", lambda: Broken())
    caplog.set_level(logging.WARNING, logger="voice_mode.dictation")
    dictation.pill_shower(base)()
    _wait(lambda: "pill_start_failed" in caplog.text, "the log line")
    assert "OSError" in caplog.text


class FakeBox:
    """dictation_box_windows.Box's interface: update(view), close()."""

    def __init__(self):
        self.views = []
        self.closed = threading.Event()

    def update(self, view):
        self.views.append(dict(view))

    def close(self):
        self.closed.set()


@posix
def test_the_helper_draws_its_own_box_and_never_starts_the_pill(base, monkeypatch):
    """Dictation standalone Task 5: the box is the helper's own; a press starts no pill."""
    fake = FakeAutostart()
    monkeypatch.setattr(dictation, "_pill_autostart", lambda: fake)
    box = FakeBox()
    stop = threading.Event()
    ready = threading.Event()
    keys = FakeKeys()
    t = threading.Thread(target=lambda: dictation.run(
        keys, base=base, mic=_no_mic, recognise=None, voice_state=lambda: "free", stop=stop,
        ready=ready.set, box=box), daemon=True)
    t.start()
    assert ready.wait(WAIT)
    _wait(keys.looping.is_set, "the loop")
    keys.handlers[0]()                                          # press: no speech server here
    keys.handlers[1]()                                          # release
    _wait(lambda: any(v["show"] for v in box.views), "the box")
    assert {"show": True, "title": dictation.NO_LOCAL_STT, "text": ""} in box.views
    _wait(lambda: box.views[-1]["show"] is False, "the box to hide after the problem")
    stop.set()
    t.join(WAIT)
    assert box.closed.is_set()                                  # the box goes with the helper
    time.sleep(0.1)
    assert fake.calls == []


@posix
def test_a_helper_that_finds_another_running_makes_no_box(base, monkeypatch):
    made = []
    monkeypatch.setattr(dictation, "_own_box", lambda: made.append(1) or FakeBox())
    monkeypatch.setattr(dictation.dictation_client, "status", lambda b: {"state": "idle"})
    assert dictation.run(FakeKeys(), base=base, mic=_no_mic, recognise=None,
                         voice_state=lambda: "free", stop=threading.Event()) == 0
    assert made == []


def test_no_box_off_windows_and_a_box_that_cannot_open_is_logged_by_name(monkeypatch, caplog):
    monkeypatch.setattr(dictation.sys, "platform", "linux")
    assert dictation._own_box() is None
    monkeypatch.setattr(dictation.sys, "platform", "win32")

    class Broken:
        class Box:
            def __init__(self):
                raise OSError("no desktop")
    monkeypatch.setattr(dictation, "_box_module", lambda: Broken)
    caplog.set_level(logging.WARNING, logger="voice_mode.dictation")
    assert dictation._own_box() is None
    assert "box_failed OSError" in caplog.text


@posix
def test_a_problem_of_the_helper_itself_is_marked_lasting(base):
    keys = FakeKeys(reason="Ctrl+Alt+Space is used by another program")
    with Helper(base, keys):
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the problem")
        assert dictation_client.status(base)["lasting"] is True   # the pill shows it, not the box


@posix
def test_a_turn_and_an_idle_helper_are_not_lasting(base):
    with Helper(base) as h:
        _wait(h.keys.looping.is_set, "the loop")
        assert dictation_client.status(base).get("lasting", False) is False


# -- a stop within the paste's wait (final review B-M1) -------------------------------------------

@posix
def test_a_stop_waits_for_the_turn_so_a_paste_puts_the_clipboard_back(base):
    order = []

    class Turn(SpyDictation):
        def close(self):
            order.append("close")
            super().close()

        def join(self, timeout):
            order.append(("join", timeout))
            return True
    with Helper(base, dictation_obj=Turn()):
        pass
    assert order[0] == "close" and order[-1] == ("join", dictation.TURN_END_S)
    assert 0.5 <= dictation.TURN_END_S <= 1.0


# -- a Mac: voice is listening without the control channel (final fix wave) -----------------------

def _heartbeat(base, monkeypatch, until, platform="darwin"):
    import voice_pill_state as st
    monkeypatch.setattr(dictation.sys, "platform", platform)
    monkeypatch.setattr(st, "_status", lambda path: {})
    monkeypatch.setattr(st, "is_paused", lambda base=None: False)
    monkeypatch.setattr(st, "mic_muted", lambda base=None: False)
    (base / "pill").mkdir(parents=True, exist_ok=True)
    (base / "pill" / "listening.json").write_text(json.dumps({"until": until}))
    return dictation.voice_state_reader(homes=[], now=lambda: 5000.0)


@pytest.mark.parametrize("until,want", [(5001.0, "listening"), (4999.0, "free"), (5011.0, "free")])
def test_on_a_mac_the_own_homes_heartbeat_blocks_dictation(base, monkeypatch, until, want):
    assert _heartbeat(base, monkeypatch, until)() == want


def test_on_a_mac_the_heartbeat_counts_when_the_control_channel_fails(base, monkeypatch):
    import voice_pill_state as st
    read = _heartbeat(base, monkeypatch, 5001.0)
    monkeypatch.setattr(st, "_status", lambda path: (_ for _ in ()).throw(OSError("broken")))
    assert read() == "listening"


def test_on_a_mac_a_stale_paused_file_of_the_own_home_is_left_to_is_paused(base, monkeypatch):
    """Not remote_state: that takes any paused.json as muted, also one whose owner is gone."""
    read = _heartbeat(base, monkeypatch, 4999.0)
    (base / "pill" / "paused.json").write_text(json.dumps({"owner": 1}))
    assert read() == "free"


def test_elsewhere_the_own_homes_heartbeat_is_not_read(base, monkeypatch):
    assert _heartbeat(base, monkeypatch, 5001.0, platform="win32")() == "free"
