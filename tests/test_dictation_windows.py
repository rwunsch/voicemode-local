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

    def __init__(self, sent_per_call=None, error=0, down=(), clip=None):
        self.batches = []
        self.sent_per_call = sent_per_call
        self.error = error
        self.down = set(down)
        self.registered = {}
        self.messages = []
        self.quit = threading.Event()
        self.tid = threading.get_ident()
        # the clipboard: format -> bytes, in the order set
        self.clip = dict(clip or {})
        self.seq = 100
        self.is_open = False
        self.owners = []
        self.opens = 0
        self.open_fails = 0          # this many OpenClipboard calls fail (another app holds it)
        self.fail_opens_after = None  # every OpenClipboard after this many fails
        self.unreadable = set()
        self.write_fails = set()
        self.names = {}
        self.at_send = []            # (open?, clipboard copy) at each SendInput

    # typing
    def send(self, inputs):
        self.at_send.append((self.is_open, dict(self.clip)))
        self.batches.append([(i.type, i.ki.wVk, i.ki.wScan, i.ki.dwFlags) for i in inputs])
        return len(inputs) if self.sent_per_call is None else self.sent_per_call

    # the clipboard
    def open_clipboard(self, owner):
        assert not self.is_open, "opened twice"
        self.opens += 1
        if self.fail_opens_after is not None and self.opens > self.fail_opens_after:
            return False
        if self.open_fails > 0:
            self.open_fails -= 1
            return False
        self.is_open = True
        self.owners.append(owner)
        return True

    def close_clipboard(self):
        assert self.is_open, "closed while not open"
        self.is_open = False

    def empty_clipboard(self):
        assert self.is_open
        self.clip.clear()
        self.seq += 1
        return True

    def clipboard_formats(self):
        assert self.is_open
        return list(self.clip)

    def read_format(self, fmt):
        assert self.is_open
        return None if fmt in self.unreadable else self.clip.get(fmt)

    def write_format(self, fmt, data):
        assert self.is_open
        if fmt in self.write_fails:
            return False
        self.clip[fmt] = bytes(data)
        self.seq += 1
        return True

    def register_format(self, name):
        return self.names.setdefault(name, 0xC000 + len(self.names))

    def clipboard_sequence(self):
        return self.seq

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


class Sleeps:
    """A fake sleep: records each wait; `then` runs at the wait it is given for (index)."""

    def __init__(self, then=None):
        self.waits = []
        self.then = then or {}

    def __call__(self, s):
        self.waits.append(s)
        hook = self.then.get(len(self.waits) - 1)
        if hook is not None:
            hook()


def typer(api, sleep=None):
    return dw.Keyboard(api, insert="type", sleep=sleep or Sleeps())


def test_type_sends_one_call_per_character_as_unicode():
    """A character outside the BMP (an emoji) is a surrogate pair: both halves go in one
    SendInput call, so no other input can land between them."""
    api = FakeApi()
    typer(api).type("ä😀b")
    assert api.batches == [
        [(1, 0, 0xE4, 0x4), (1, 0, 0xE4, 0x6)],
        [(1, 0, 0xD83D, 0x4), (1, 0, 0xD83D, 0x6), (1, 0, 0xDE00, 0x4), (1, 0, 0xDE00, 0x6)],
        [(1, 0, 0x62, 0x4), (1, 0, 0x62, 0x6)],
    ]


def test_type_pauses_40_ms_after_each_character():
    """The new Notepad (Windows 11) garbles unpaced typing; 30 and 50 ms were clean (owner's
    check, 2026-12-15)."""
    sleeps = Sleeps()
    typer(FakeApi(), sleeps).type("ä😀b")
    assert dw.TYPE_PAUSE_S == 0.04
    assert sleeps.waits == [0.04, 0.04, 0.04]


def test_a_cancel_during_typing_stops_it():
    api = FakeApi()
    kb = None
    sleeps = Sleeps(then={0: lambda: kb.cancel()})
    kb = typer(api, sleeps)
    kb.type("abc")
    assert len(api.batches) == 1


def test_a_partly_sent_surrogate_pair_is_a_failure():
    with pytest.raises(OSError):
        typer(FakeApi(sent_per_call=2, error=0)).type("😀")


def test_a_blocked_send_raises_oserror_with_the_error_code():
    api = FakeApi(sent_per_call=0, error=5)  # UIPI: a window of higher integrity has the focus
    with pytest.raises(OSError) as e:
        typer(api).type("hi")
    assert e.value.errno == 5
    assert len(api.batches) == 1  # stops at the first refusal


def test_a_partly_sent_pair_is_a_failure_too():
    with pytest.raises(OSError):
        typer(FakeApi(sent_per_call=1, error=0)).type("x")


def test_an_unknown_insert_method_is_refused():
    with pytest.raises(ValueError):
        dw.Keyboard(FakeApi(), insert="shout")


# -- pasting, with a fake clipboard and a fake send ------------------------------------------

CF_UNICODETEXT, CF_TEXT, CF_BITMAP, CF_DIB = 13, 1, 2, 8
OLD = {CF_UNICODETEXT: "old words\0".encode("utf-16-le"), 0xC123: b"\x01\x02private"}
CTRL_V = [(1, 0x11, 0, 0), (1, 0x56, 0, 0), (1, 0x56, 0, 2), (1, 0x11, 0, 2)]
EXCLUDE, HISTORY, CLOUD = ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                           "CanUploadToCloudClipboard")


def paster(api, sleep=None):
    return dw.Keyboard(api, sleep=sleep or Sleeps())


def _text(api, clip):
    return clip[CF_UNICODETEXT].decode("utf-16-le")


def test_paste_is_the_default():
    api = FakeApi()
    dw.Keyboard(api, sleep=Sleeps()).type("hi")
    assert api.batches == [CTRL_V]


def test_paste_puts_the_text_and_the_three_markers_then_presses_ctrl_v_in_one_call():
    api = FakeApi(clip=OLD)
    paster(api).type("grüß 😀")
    assert api.batches == [CTRL_V]                       # one SendInput call, four events
    was_open, clip = api.at_send[0]
    assert not was_open                                  # closed before the paste
    assert _text(api, clip) == "grüß 😀\0"
    ids = api.names
    assert set(ids) == {EXCLUDE, HISTORY, CLOUD}
    assert ids[EXCLUDE] in clip                          # any data
    assert clip[ids[HISTORY]] == b"\0\0\0\0"            # DWORD 0
    assert clip[ids[CLOUD]] == b"\0\0\0\0"              # DWORD 0
    assert set(clip) == {CF_UNICODETEXT, *ids.values()}  # nothing of the old clipboard left in it
    assert api.owners[0] is None                         # no window of our own: no owner


def test_paste_restores_the_saved_formats_after_the_wait_when_nothing_changed():
    api = FakeApi(clip=OLD)
    during = []
    sleeps = Sleeps(then={0: lambda: during.append(dict(api.clip))})
    facts = paster(api, sleeps).type("new words")
    assert sleeps.waits == [dw.RESTORE_WAIT_S] and dw.RESTORE_WAIT_S == 0.3
    assert _text(api, during[0]) == "new words\0"          # the wait came before the restore
    assert api.clip[CF_UNICODETEXT] == OLD[CF_UNICODETEXT]
    assert api.clip[0xC123] == OLD[0xC123]
    # The restored item is kept out of history and the cloud too: it went there (or not) when it
    # was first copied, so dictation leaves the history as it was.
    assert api.clip[api.names[HISTORY]] == b"\0\0\0\0" and api.clip[api.names[CLOUD]] == b"\0\0\0\0"
    assert api.names[EXCLUDE] in api.clip
    assert not api.is_open
    assert facts["insert"] == "paste" and facts["restored"] == "yes" and facts["lost_formats"] == 0
    assert facts["saved_bytes"] == len(OLD[CF_UNICODETEXT]) + len(OLD[0xC123])


def test_paste_measures_how_long_saving_took_and_how_much_was_saved():
    """Review I1: measure before capping; a big clipboard is read in full at every dictation."""
    api = FakeApi(clip={CF_UNICODETEXT: b"ab\0\0", 0xC123: b"x" * 1000})
    times = iter([10.0, 10.25])
    facts = dw.Keyboard(api, sleep=Sleeps(), clock=lambda: next(times)).type("w")
    assert facts["save_s"] == pytest.approx(0.25)
    assert facts["saved_bytes"] == 1004
    assert facts["lost_formats"] == 0


def test_paste_leaves_the_clipboard_alone_when_something_new_was_copied():
    api = FakeApi(clip=OLD)

    def user_copies():
        api.open_clipboard(None)
        api.empty_clipboard()
        api.write_format(CF_UNICODETEXT, "theirs\0".encode("utf-16-le"))
        api.close_clipboard()
    facts = paster(api, Sleeps(then={0: user_copies})).type("new words")
    assert api.clip == {CF_UNICODETEXT: "theirs\0".encode("utf-16-le")}
    assert facts["restored"] == "changed"


def test_an_empty_clipboard_is_restored_as_empty():
    api = FakeApi(clip={})
    facts = paster(api).type("new words")
    assert api.clip == {}
    assert facts["restored"] == "yes"


def test_formats_that_cannot_be_saved_are_counted_and_the_rest_restored():
    """CF_BITMAP is a GDI handle, not an HGLOBAL: it cannot be copied. Windows offers its CF_DIB
    as well (synthesized), which is saved, so the picture survives as a DIB. A format whose data
    cannot be read (delayed rendering that fails) is lost too."""
    api = FakeApi(clip={CF_BITMAP: b"handle", CF_DIB: b"dib", 0xC200: b"x"})
    api.unreadable.add(0xC200)
    facts = paster(api).type("w")
    assert facts["lost_formats"] == 2
    assert api.clip[CF_DIB] == b"dib"
    assert CF_BITMAP not in api.clip and 0xC200 not in api.clip


@pytest.mark.parametrize("fmt,ok", [(1, True), (2, False), (3, False), (8, True), (9, False),
                                    (13, True), (14, False), (15, True), (0x80, False), (0x81, True),
                                    (0x82, False), (0x83, False), (0x8E, False), (0x200, False),
                                    (0x2FF, False), (0x300, False), (0x3FF, False), (0x400, True),
                                    (0xC000, True)])
def test_saveable_formats(fmt, ok):
    assert dw.saveable(fmt) is ok


def test_a_refused_paste_raises_with_the_error_code_and_restores_the_clipboard():
    api = FakeApi(clip=OLD, sent_per_call=0, error=5)   # an administrator window has the focus
    with pytest.raises(OSError) as e:
        paster(api).type("new words")
    assert e.value.errno == 5
    assert e.value.facts["restored"] == "yes"
    assert api.clip[CF_UNICODETEXT] == OLD[CF_UNICODETEXT] and api.clip[0xC123] == OLD[0xC123]
    assert len(api.batches) == 1


def test_a_partly_taken_paste_lets_go_of_ctrl_and_v():
    """Windows took Ctrl down (and V down) only: Ctrl must not stay held."""
    api = FakeApi(clip=OLD, sent_per_call=2)
    with pytest.raises(OSError):
        paster(api).type("w")
    assert api.batches[1] == [(1, 0x56, 0, 2), (1, 0x11, 0, 2)]


@pytest.mark.parametrize("taken,waits", [(0, []), (1, []), (2, [0.3]), (3, [0.3])])
def test_a_partly_taken_paste_with_v_down_waits_before_the_restore(taken, waits):
    """Review M4: once V went down the app may be reading the clipboard: give it the same wait."""
    api = FakeApi(clip=OLD, sent_per_call=taken)
    sleeps = Sleeps()
    with pytest.raises(OSError):
        paster(api, sleeps).type("w")
    assert sleeps.waits == waits
    assert api.clip[CF_UNICODETEXT] == OLD[CF_UNICODETEXT]


def test_a_busy_clipboard_is_tried_again_briefly():
    api = FakeApi(clip=OLD)
    api.open_fails = 3
    sleeps = Sleeps()
    paster(api, sleeps).type("w")
    assert sleeps.waits[:3] == [dw.OPEN_RETRY_S] * 3 and dw.OPEN_RETRY_S == 0.02
    assert api.batches == [CTRL_V]


def test_a_clipboard_that_stays_busy_fails_cleanly():
    api = FakeApi(clip=OLD)
    api.open_fails = 1000
    sleeps = Sleeps()
    with pytest.raises(dw.ClipboardBusy) as e:
        paster(api, sleeps).type("w")
    assert isinstance(e.value, OSError)
    assert api.opens == dw.OPEN_TRIES == 10
    assert sleeps.waits == [dw.OPEN_RETRY_S] * 9          # no wait after the last try
    assert api.batches == [] and api.clip == OLD


def test_a_clipboard_busy_at_the_restore_is_reported_not_raised():
    api = FakeApi(clip=OLD)
    api.fail_opens_after = 1                               # the first open works, no later one
    facts = paster(api).type("w")
    assert facts["restored"] == "busy"
    assert api.batches == [CTRL_V]


def test_a_refused_clipboard_write_gives_the_old_clipboard_back_and_sends_nothing():
    """A marker Windows will not take: the text must not stay on the clipboard without it."""
    api = FakeApi(clip=OLD)
    api.write_fails.add(api.register_format(HISTORY))
    with pytest.raises(dw.ClipboardFailed):
        paster(api).type("w")
    assert api.batches == []
    assert api.clip[CF_UNICODETEXT] == OLD[CF_UNICODETEXT] and api.clip[0xC123] == OLD[0xC123]
    assert not api.is_open


def test_paste_never_puts_the_text_in_an_error():
    marker = "zanzibarquokka"
    for api in (FakeApi(clip=OLD, sent_per_call=0, error=5), FakeApi(clip=OLD)):
        if not api.sent_per_call == 0:
            api.open_fails = 1000
        with pytest.raises(OSError) as e:
            paster(api).type(marker)
        assert marker not in str(e.value) and marker not in repr(e.value.args)
        assert marker not in repr(getattr(e.value, "facts", {}))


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


def test_every_name_the_real_clipboard_test_uses_exists():
    """tests/test_dictation_clipboard_windows.py runs only on Windows: a name it uses that is
    gone would fail there and nowhere else. Its dw.<name> and api.<method> names are checked
    here, against the module and the real Win32 layer's class."""
    import re
    text = (Path(__file__).resolve().parent / "test_dictation_clipboard_windows.py").read_text(encoding="utf-8")
    module_names = set(re.findall(r"\bdw\.([A-Za-z_]\w*)", text))
    api_names = set(re.findall(r"\bapi\.([A-Za-z_]\w*)", text))
    keyboard_names = set(re.findall(r"\bkeyboard\.([A-Za-z_]\w*)", text))
    assert module_names and api_names and keyboard_names
    assert [n for n in sorted(module_names) if not hasattr(dw, n)] == []
    assert [n for n in sorted(api_names) if not hasattr(dw._Win32, n)] == []
    assert [n for n in sorted(keyboard_names) if not hasattr(dw.Keyboard, n)] == []
    assert {n for n in api_names if hasattr(FakeApi, n)} == api_names   # the fake speaks it too


def test_the_real_clipboard_tests_sentinels_carry_the_markers():
    """Review M5: the Windows test's own texts stay out of the tester's history and cloud
    clipboard: its _put_text writes dw.MARKERS with them."""
    import ast
    path = Path(__file__).resolve().parent / "test_dictation_clipboard_windows.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    put = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_put_text")
    assert "dw.MARKERS" in ast.unparse(put)


@pytest.mark.parametrize("clip,unreadable", [({CF_BITMAP: b"handle"}, ()), ({0xC200: b"x"}, (0xC200,))])
def test_a_clipboard_of_which_nothing_can_be_saved_is_left_alone(clip, unreadable):
    """Final review A-M4, as on a Mac: no paste, the clipboard untouched, the box says why."""
    api = FakeApi(clip=clip)
    api.unreadable |= set(unreadable)
    with pytest.raises(dw.ClipboardFailed) as raised:
        paster(api).type("secret words")
    assert api.clip == clip and api.batches == [] and not api.is_open
    code, message = raised.value.problem
    assert code == "clipboard_unreadable"
    assert message == "Not written: the clipboard cannot be saved"
    assert "secret" not in str(raised.value)
