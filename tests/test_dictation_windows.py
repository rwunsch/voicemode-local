"""patches/dictation_windows.py: the shortcut and the typing on Windows.

The pure parts (UTF-16 units, the INPUT layout, key codes, reasons) and the loop's logic
(driven by a fake Win32 layer) run anywhere. The parts marked `windows` call the real
RegisterHotKey / UnregisterHotKey / GetMessageW / PostThreadMessageW, run by
tests/run_windows_transport_tests.sh.

SAFETY: nothing here calls the real SendInput or presses a key. On a working machine that
would type into whatever window has the focus. Typing is tested with a fake send only. The
real shortcut is ctrl+alt+shift+f19, which nobody presses by accident and few keyboards have.
"""
import ctypes
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation_windows as dw  # noqa: E402
from hotkeys import parse  # noqa: E402

windows = pytest.mark.skipif(sys.platform != "win32", reason="real Win32 calls")
UNUSUAL = "ctrl+alt+shift+f19"
WAIT = 5.0


# -- pure parts ---------------------------------------------------------------

def test_units_are_utf16_code_units():
    assert dw.units("ä😀") == [0xE4, 0xD83D, 0xDE00]
    assert dw.units("") == []
    assert dw.units("a b") == [0x61, 0x20, 0x62]


def test_input_is_40_bytes_on_64_bit():
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(dw.INPUT) == expected


def test_key_codes():
    assert dw.vk_for("space") == 0x20
    assert dw.vk_for("a") == 0x41 and dw.vk_for("z") == 0x5A
    assert dw.vk_for("0") == 0x30 and dw.vk_for("9") == 0x39
    assert dw.vk_for("f1") == 0x70 and dw.vk_for("f19") == 0x82 and dw.vk_for("f24") == 0x87
    with pytest.raises(ValueError):
        dw.vk_for("f25")


def test_modifier_flags_always_ask_for_no_repeat():
    assert dw.mods_for(parse("ctrl+alt+space")) == 0x2 | 0x1 | 0x4000
    assert dw.mods_for(parse("shift+cmd+f9")) == 0x4 | 0x8 | 0x4000
    assert dw.mods_for(parse("f9")) == 0x4000


def test_reason_for_a_shortcut_another_program_holds():
    assert dw.reason(parse("ctrl+alt+space"), 1409) == "Ctrl+Alt+Space is used by another program"


def test_reason_for_other_errors_names_the_keys_and_the_code():
    assert dw.reason(parse("win+f9"), 87) == "Win+F9 could not be registered (error 87)"


# -- typing, with a fake send ---------------------------------------------------

class FakeApi:
    """Stands in for the Win32 layer. Records what would have been sent; sends nothing."""

    def __init__(self, sent_per_call=None, error=0, down=()):
        self.batches = []
        self.sent_per_call = sent_per_call
        self.error = error
        self.down = set(down)
        self.registered = {}
        self.messages = []
        self.quit = threading.Event()
        self.tid = threading.get_ident()

    # typing
    def send(self, inputs):
        self.batches.append([(i.type, i.ki.wVk, i.ki.wScan, i.ki.dwFlags) for i in inputs])
        return len(inputs) if self.sent_per_call is None else self.sent_per_call

    def last_error(self):
        return self.error

    def key_down(self, vk):
        return vk in self.down

    # the shortcut
    def register(self, ident, mods, vk):
        if self.error:
            return self.error
        self.registered[ident] = (mods, vk)
        return 0

    def unregister(self, ident):
        self.registered.pop(ident, None)

    def thread_id(self):
        return threading.get_ident()

    def ensure_queue(self):
        pass

    def next_message(self):
        while True:
            if self.messages:
                return self.messages.pop(0)
            if self.quit.wait(0.005):
                return None

    def post_quit(self, tid):
        self.quit.set()
        return True


@pytest.fixture(autouse=True)
def clean_state():
    dw._reset()
    yield
    dw._reset()


def test_type_sends_one_call_per_character_as_unicode():
    """A character outside the BMP (an emoji) is a surrogate pair: both halves go in one
    SendInput call, so no other input can land between them."""
    api = FakeApi()
    dw.Keyboard(api).type("ä😀b")
    assert api.batches == [
        [(1, 0, 0xE4, 0x4), (1, 0, 0xE4, 0x6)],
        [(1, 0, 0xD83D, 0x4), (1, 0, 0xD83D, 0x6), (1, 0, 0xDE00, 0x4), (1, 0, 0xDE00, 0x6)],
        [(1, 0, 0x62, 0x4), (1, 0, 0x62, 0x6)],
    ]


def test_a_partly_sent_surrogate_pair_is_a_failure():
    with pytest.raises(OSError):
        dw.Keyboard(FakeApi(sent_per_call=2, error=0)).type("😀")


def test_a_blocked_send_raises_oserror_with_the_error_code():
    api = FakeApi(sent_per_call=0, error=5)  # UIPI: a window of higher integrity has the focus
    with pytest.raises(OSError) as e:
        dw.Keyboard(api).type("hi")
    assert e.value.errno == 5
    assert len(api.batches) == 1  # stops at the first refusal


def test_a_partly_sent_pair_is_a_failure_too():
    with pytest.raises(OSError):
        dw.Keyboard(FakeApi(sent_per_call=1, error=0)).type("x")


@pytest.mark.parametrize("vk", [0x10, 0x11, 0x12, 0x5B, 0x5C])
def test_held_sees_each_modifier(vk):
    assert dw.Keyboard(FakeApi(down={vk})).held() is True


def test_held_ignores_other_keys():
    assert dw.Keyboard(FakeApi(down={0x41, 0x20})).held() is False


# -- the shortcut and the loop, with a fake Win32 layer -------------------------

def test_register_returns_the_reason_when_windows_refuses():
    assert dw.register(parse("ctrl+alt+space"), api=FakeApi(error=1409)) == \
        "Ctrl+Alt+Space is used by another program"


def test_register_passes_the_flags_and_key():
    api = FakeApi()
    assert dw.register(parse("ctrl+alt+space"), api=api) == ""
    assert api.registered == {dw.HOTKEY_ID: (0x2 | 0x1 | 0x4000, 0x20)}


def test_loop_presses_then_releases_when_the_key_is_let_go():
    api = FakeApi(down={0x20})
    dw.register(parse("ctrl+alt+space"), api=api)
    events = []

    def press():
        events.append("press")
        threading.Timer(0.1, lambda: api.down.discard(0x20)).start()

    def release():
        events.append("release")
        dw.stop(api=api)

    api.messages.append(dw.WM_HOTKEY)
    t0 = time.monotonic()
    dw.loop(press, release, api=api)
    assert events == ["press", "release"]
    assert time.monotonic() - t0 >= 0.09  # release waited for the key
    assert api.registered == {}  # unregistered on the way out


def test_loop_ignores_other_messages():
    api = FakeApi()
    dw.register(parse("ctrl+alt+space"), api=api)
    api.messages += [0x0113, 0x0400]  # WM_TIMER, WM_USER
    threading.Timer(0.05, lambda: dw.stop(api=api)).start()
    calls = []
    dw.loop(lambda: calls.append(1), lambda: calls.append(2), api=api)
    assert calls == []


def test_stop_during_a_hold_ends_the_loop_without_a_release():
    api = FakeApi(down={0x20})  # the key never comes up
    api.messages.append(dw.WM_HOTKEY)
    events = []

    def press():
        events.append("press")
        threading.Timer(0.05, lambda: dw.stop(api=api)).start()

    def worker():  # register and loop on one thread, as on Windows
        dw.register(parse("ctrl+alt+space"), api=api)
        dw.loop(press, lambda: events.append("release"), api=api)

    done = threading.Thread(target=worker)
    done.start()
    done.join(WAIT)
    assert not done.is_alive() and events == ["press"]
    assert api.registered == {}


def _run_on_worker(api):
    """register + loop on one worker thread, as on Windows; True if the loop ended in time."""
    def worker():
        assert dw.register(parse("ctrl+alt+space"), api=api) == ""
        dw.loop(lambda: None, lambda: None, api=api)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(WAIT)
    if t.is_alive():
        api.quit.set()  # free the worker so the test run does not hang
        return False
    return True


def test_a_stop_before_register_still_ends_the_loop():
    """Task 5 shutting down while the worker is still starting: the stop must not be lost."""
    api = FakeApi()
    dw.stop(api=api)  # nothing registered yet: no thread to post to
    assert _run_on_worker(api)


class StopDuringRegisterApi(FakeApi):
    """A stop() arrives while register() records the thread (its first thread_id call).
    Posting works only once the thread has a queue, as on Windows."""

    def __init__(self):
        super().__init__()
        self.queue = False
        self.calls = 0

    def thread_id(self):
        self.calls += 1
        if self.calls == 1:
            dw.stop(api=self)
        return super().thread_id()

    def ensure_queue(self):
        self.queue = True

    def post_quit(self, tid):
        if not self.queue:
            return False  # PostThreadMessageW fails: no queue yet
        return super().post_quit(tid)


def test_a_stop_during_register_still_ends_the_loop():
    assert _run_on_worker(StopDuringRegisterApi())


def test_loop_needs_register_first():
    with pytest.raises(RuntimeError):
        dw.loop(lambda: None, lambda: None, api=FakeApi())


def test_loop_must_run_on_the_registering_thread():
    api = FakeApi()
    dw.register(parse("ctrl+alt+space"), api=api)
    errors = []

    def other():
        try:
            dw.loop(lambda: None, lambda: None, api=api)
        except RuntimeError as e:
            errors.append(e)

    t = threading.Thread(target=other)
    t.start()
    t.join(WAIT)
    assert errors


def test_module_imports_without_user32():
    """Linux has no user32; nothing loads it until register, loop, stop or Keyboard need it."""
    assert dw._win is None or sys.platform == "win32"


# -- real Windows: register, conflict, stop. No keys pressed, nothing typed. ----

CHILD = r"""
import sys
sys.path.insert(0, sys.argv[1])
import dictation_windows as dw
from hotkeys import parse
print(dw.register(parse(sys.argv[2])) or "ok", flush=True)
dw.unregister()
"""


def _child(combo):
    r = subprocess.run([sys.executable, "-c", CHILD, str(PATCHES), combo],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@windows
def test_real_second_process_gets_the_reason():
    hk = parse(UNUSUAL)
    assert dw.register(hk) == ""
    try:
        assert _child(UNUSUAL) == "Ctrl+Alt+Shift+F19 is used by another program"
    finally:
        dw.unregister()
    assert _child(UNUSUAL) == "ok"  # free again once we let go


@windows
def test_real_registrations_are_per_exact_modifier_set():
    """Ctrl+Alt+F19 is a different registration from Ctrl+Alt+Shift+F19. Whether pressing the
    larger set fires the smaller is not checked: that needs a key press."""
    assert dw.register(parse(UNUSUAL)) == ""
    try:
        assert _child("ctrl+alt+f19") == "ok"
    finally:
        dw.unregister()


@windows
def test_real_stop_ends_the_loop_and_unregisters():
    ready, out = threading.Event(), {}

    def worker():
        out["reason"] = dw.register(parse(UNUSUAL))
        ready.set()
        if not out["reason"]:
            dw.loop(lambda: out.setdefault("press", 1), lambda: out.setdefault("release", 1))

    t = threading.Thread(target=worker)
    t.start()
    assert ready.wait(WAIT) and out["reason"] == ""
    time.sleep(0.2)  # let it reach GetMessageW
    dw.stop()
    t.join(WAIT)
    assert not t.is_alive()
    assert "press" not in out and "release" not in out
    assert _child(UNUSUAL) == "ok"
