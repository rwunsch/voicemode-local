"""The dictation helper's endpoint on a real named pipe, and its real shortcut. Windows only.

Run from WSL with tests/run_windows_transport_tests.sh. On any other OS every test skips.

SAFETY: no microphone is opened (the mic is a fake that fails the test), nothing is typed
(the keyboard is never asked to type: no key is pressed) and the only real shortcut is
ctrl+alt+shift+f19, which nobody presses by accident. The base folder is pytest's tmp_path
(VOICEMODE_BASE_DIR), never %USERPROFILE%\\.voicemode.
"""
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="real named pipes need Windows")

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation_client  # noqa: E402  (standard library only)

# The helper itself (dictation.py) needs numpy, which the runner's Windows Python may lack;
# then only the two run() tests below skip, and say so. The endpoint tests never need it.
try:
    import dictation  # noqa: E402
    import dictation_windows as dw  # noqa: E402
except ImportError as exc:  # numpy missing
    dictation = dw = None
    _NO_HELPER = f"dictation.py cannot load here: {exc}"
needs_helper = pytest.mark.skipif(dictation is None, reason=globals().get("_NO_HELPER", ""))

UNUSUAL = "ctrl+alt+shift+f19"
WAIT = 5.0


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path))
    for key in ("VOICEMODE_DICTATE", "VOICEMODE_DICTATE_KEY", "VOICEMODE_STT_BASE_URLS"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def _no_mic():
    raise AssertionError("a test opened the microphone")


def test_status_round_trip_on_a_named_pipe(base):
    answer = {"state": "idle", "text": "", "message": "", "seq": 0, "key": "Ctrl+Alt+Space"}
    ep = dictation_client.Endpoint(dictation_client.socket_path(base), lambda: dict(answer))
    ep.start()
    try:
        assert dictation_client.status(base) == answer
        began = time.monotonic()
        for _ in range(5):
            assert dictation_client.status(base) == answer
        assert time.monotonic() - began < 1.5
    finally:
        ep.close()
    assert dictation_client.status(base) == {}


def test_no_endpoint_is_an_empty_answer(base):
    began = time.monotonic()
    assert dictation_client.status(base) == {}
    assert time.monotonic() - began < 0.3


def test_a_second_endpoint_on_the_same_name_is_refused(base):
    first = dictation_client.Endpoint(dictation_client.socket_path(base), dict)
    first.start()
    try:
        with pytest.raises(PermissionError):
            dictation_client.Endpoint(dictation_client.socket_path(base), dict).start()
    finally:
        first.close()


def test_another_users_endpoint_is_refused(base, monkeypatch):
    """The client trusts only a pipe owned and served by its own user: seen as another user,
    our own pipe is refused and nothing is read from it."""
    ep = dictation_client.Endpoint(dictation_client.socket_path(base), lambda: {"state": "idle"})
    ep.start()
    try:
        ct = dictation_client._control_transport()
        monkeypatch.setattr(ct, "current_user_sid", lambda: "S-1-5-18")
        assert dictation_client.status(base) == {}
    finally:
        ep.close()


@needs_helper
def test_the_real_shortcut_registers_and_a_stop_ends_the_helper(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_DICTATE_KEY", UNUSUAL)
    dw._reset()
    stop, ready, out = threading.Event(), threading.Event(), {}

    def go():
        out["rc"] = dictation.run(dw, base=base, mic=_no_mic, recognise=None,
                                  voice_state=lambda: "free", stop=stop, ready=ready.set,
                                  box=None)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    try:
        assert ready.wait(WAIT)
        end = time.monotonic() + WAIT
        while dw._state.hk is None and time.monotonic() < end:
            time.sleep(0.02)
        got = dictation_client.status(base)
        assert got["key"] == "Ctrl+Alt+Shift+F19"
        assert got["state"] == "idle", got
    finally:
        stop.set()
        t.join(WAIT)
        dw._reset()
    assert not t.is_alive() and out["rc"] == 0
    assert dictation_client.status(base) == {}


@needs_helper
def test_a_second_helper_exits_before_registering(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_DICTATE_KEY", UNUSUAL)

    class Keys:
        registered = []

        def register(self, hk):
            self.registered.append(hk)
            return ""

        def loop(self, on_press, on_release):
            gate.wait(WAIT * 2)

        def stop(self):
            gate.set()

        class Keyboard:
            def held(self):
                return False

            def type(self, text):
                raise AssertionError("a test typed")

    gate, stop, ready = threading.Event(), threading.Event(), threading.Event()
    first = Keys()
    t = threading.Thread(target=dictation.run, args=(first,), daemon=True,
                         kwargs=dict(base=base, mic=_no_mic, recognise=None,
                                     voice_state=lambda: "free", stop=stop, ready=ready.set,
                                     box=None))
    t.start()
    try:
        assert ready.wait(WAIT)
        second = Keys()
        second.registered = []
        assert dictation.run(second, base=base, mic=_no_mic, recognise=None,
                             voice_state=lambda: "free", stop=threading.Event(), box=None) == 0
        assert second.registered == []
    finally:
        stop.set()
        t.join(WAIT)
