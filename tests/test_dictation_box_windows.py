"""patches/dictation_box_windows.py: the dictation helper's own word box on Windows.

The pure parts (view, the window styles, placement, colours, the dark-mode setting) and the
box's logic (its thread, its message handling, what it shows and hides), driven by a fake Win32
layer, run anywhere. The parts marked `windows` open a real window through ctypes and are run by
tests/run_windows_transport_tests.sh: a click-through, never-activating box shows for a moment
at the bottom of the screen. Nothing is typed and no key is pressed.
"""
import ctypes
import logging
import queue
import sys
import threading
import time
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation_box_windows as db  # noqa: E402

windows = pytest.mark.skipif(sys.platform != "win32", reason="a real Win32 window")
MARKER = "zanzibarmarkerword"
WAIT = 5.0


def _wait(cond, what, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def status(state, text="", message="", **extra):
    return dict({"state": state, "text": text, "message": message, "seq": 1}, **extra)


# -- view(): what the box shows -----------------------------------------------------

def test_listening_shows_the_title_listening_with_the_words():
    assert db.view(status("listening", "hello there")) == {
        "show": True, "title": "Listening", "text": "hello there"}


def test_listening_with_no_words_yet_shows_the_title_alone():
    assert db.view(status("listening")) == {"show": True, "title": "Listening", "text": ""}


def test_writing_shows_the_title_writing_with_the_words():
    assert db.view(status("writing", "hello there")) == {
        "show": True, "title": "Writing", "text": "hello there"}


def test_a_problem_shows_its_message_as_the_title_and_no_words():
    got = db.view(status("problem", "words", "Nothing heard"))
    assert got == {"show": True, "title": "Nothing heard", "text": ""}


@pytest.mark.parametrize("state", ["idle", "done"])
def test_idle_and_done_hide_the_box(state):
    assert db.view(status(state, "typed words")) == {"show": False, "title": "", "text": ""}


def test_a_lasting_helper_problem_or_an_idle_note_is_not_for_the_box():
    assert db.view(status("problem", "", "Ctrl+Alt+Space is used by another program",
                          lasting=True))["show"] is False
    assert db.view(status("idle", "", "VOICEMODE_DICTATE_KEY is not valid"))["show"] is False


@pytest.mark.parametrize("bad", [None, {}, "listening", {"state": "problem", "message": ""},
                                 {"state": "problem", "message": 5}, {"state": "unknown"}])
def test_anything_unexpected_hides_the_box(bad):
    assert db.view(bad) == {"show": False, "title": "", "text": ""}


def test_words_that_are_not_text_show_the_title_alone():
    assert db.view({"state": "listening", "text": 5}) == {"show": True, "title": "Listening", "text": ""}


def test_the_words_are_the_last_230_characters():
    words = "a" * 100 + "b" * 230
    assert db.view(status("listening", words))["text"] == "b" * 230
    assert db.TEXT_CHARS == 230


def test_the_last_230_characters_never_split_a_surrogate_pair():
    words = "x" * 10 + "\U0001F600" * 300   # one character each, as the pill counts them
    assert db.view(status("listening", words))["text"] == "\U0001F600" * 230


def test_the_box_hides_at_done_and_a_problem_1_5_s_later():
    """A real turn (fakes for mic, speech and keys): Listening, Writing, typed = done = hidden at
    once; a problem shows for CLEAR_S (1.5 s), then idle hides it."""
    np = pytest.importorskip("numpy", reason="dictation.py needs numpy, not on this Python")
    import dictation
    assert dictation.CLEAR_S == 1.5
    views = []

    @__import__("contextlib").contextmanager
    def mic():
        yield iter([np.full(1600, 3000, dtype=np.int16)] * 20)

    class Keyboard:
        def held(self):
            return False

        def type(self, text):
            pass

    def on_change(s):
        views.append((time.monotonic(), s["state"], db.view(s)))

    d = dictation.Dictation(mic, lambda audio: "hello", Keyboard(), lambda: "free",
                            show=lambda: None, on_change=on_change)
    d.press()
    d.release()
    _wait(lambda: any(st == "done" for _t, st, _v in views), "the typing")
    shown = [v["title"] for _t, _st, v in views if v["show"]]
    assert shown[0] == "Listening" and "Writing" in shown
    assert next(v for _t, st, v in views if st == "done")["show"] is False
    _wait(lambda: views[-1][1] == "idle", "the clear")
    views.clear()
    d2 = dictation.Dictation(mic, lambda audio: "hello", Keyboard(), lambda: "listening",
                             show=lambda: None, on_change=on_change)
    d2.press()
    _wait(lambda: any(st == "idle" for _t, st, _v in views), "the problem to clear", timeout=4)
    problem = next((t, v) for t, st, v in views if st == "problem")
    hidden = next(t for t, st, v in views if st == "idle")
    assert problem[1] == {"show": True, "title": dictation.VOICE_LISTENING, "text": ""}
    assert 1.4 <= hidden - problem[0] < 2.5
    d.close()
    d2.close()


# -- the window's look and place ------------------------------------------------------

def test_the_extended_style_has_all_five_bits():
    for bit in (0x08000000, 0x80, 0x20, 0x80000, 0x8):   # NOACTIVATE TOOLWINDOW TRANSPARENT LAYERED TOPMOST
        assert db.EX_STYLE & bit == bit
    assert db.EX_STYLE == (db.WS_EX_NOACTIVATE | db.WS_EX_TOOLWINDOW | db.WS_EX_TRANSPARENT
                           | db.WS_EX_LAYERED | db.WS_EX_TOPMOST)
    assert db.SW_SHOWNOACTIVATE == 4 and db.SW_HIDE == 0


def test_scale_follows_the_monitor_dpi():
    assert db.scale(640, 96) == 640
    assert db.scale(640, 144) == 960
    assert db.scale(24, 120) == 30


def test_the_box_sits_at_the_bottom_centre_640_logical_px_wide():
    x, y, w, h = db.place((0, 0, 1920, 1040), 96, 80)
    assert (w, h) == (640, 80)
    assert x == (1920 - 640) // 2
    assert y == 1040 - 80 - 24


def test_the_box_scales_on_a_high_dpi_monitor_to_the_right():
    x, y, w, h = db.place((1920, 0, 1920 + 2560, 1400), 144, 120)
    assert w == 960 and h == 120
    assert x == 1920 + (2560 - 960) // 2
    assert y == 1400 - 120 - 36


def test_the_box_is_never_wider_than_the_screen_nor_taller_than_its_maximum():
    x, y, w, h = db.place((0, 0, 500, 800), 96, 5000)
    assert w == 500 and x == 0
    assert h == db.scale(db.BOX_MAX_H, 96)
    assert db.place((0, 0, 1920, 1040), 96, 1)[3] == db.scale(db.BOX_MIN_H, 96)


def test_colours_light_and_dark_as_the_pill():
    assert db.COLOURS["light"]["listen"] == db.rgb("#0f766e")
    assert db.COLOURS["dark"]["listen"] == db.rgb("#5eead4")
    assert db.COLOURS["light"]["problem"] == db.rgb("#b45309")
    assert db.COLOURS["dark"]["problem"] == db.rgb("#fbbf24")
    assert db.rgb("#102030") == 0x302010   # COLORREF is 0x00BBGGRR


def test_dark_follows_apps_use_light_theme():
    assert db.dark_from(0) is True
    assert db.dark_from(1) is False
    assert db.dark_from(None) is False   # no setting: light, as Windows defaults


def test_the_accent_is_the_listen_colour_for_listening_and_writing_and_amber_for_a_problem():
    pal = db.COLOURS["dark"]
    assert db.accent({"show": True, "title": "Listening", "text": ""}, pal) == pal["listen"]
    assert db.accent({"show": True, "title": "Writing", "text": ""}, pal) == pal["listen"]
    assert db.accent({"show": True, "title": "Nothing heard", "text": ""}, pal) == pal["problem"]


# -- Box with a fake Win32 layer ---------------------------------------------------------

class FakeApi:
    """The Win32 layer the Box drives, as a queue: post() queues, next_message() dispatches."""

    def __init__(self, dark=False, fail_create=False):
        self.calls = []
        self.q = queue.Queue()
        self.handler = None
        self.is_dark = dark
        self.fail_create = fail_create
        self.thread = None

    def setup_thread(self):
        self.calls.append(("setup_thread",))

    def create(self, ex_style, title, handler):
        if self.fail_create:
            raise OSError(5, "refused")
        self.thread = threading.get_ident()
        self.calls.append(("create", ex_style, title))
        self.handler = handler
        return 1234

    def post(self, hwnd, msg):
        self.q.put((hwnd, msg))
        return True

    def next_message(self):
        hwnd, msg = self.q.get()
        if msg is None:
            return False
        self.handler(hwnd, msg, 0, 0)
        return True

    def quit(self):
        self.calls.append(("quit",))
        self.q.put((0, None))

    def destroy(self, hwnd):
        self.calls.append(("destroy", hwnd))
        self.handler(hwnd, db.WM_DESTROY, 0, 0)

    def set_text(self, hwnd, text):
        self.calls.append(("set_text", text))

    def show(self, hwnd, cmd):
        assert threading.get_ident() == self.thread
        self.calls.append(("show", cmd))

    def work_area(self):
        return (0, 0, 1920, 1040), 96

    def dark(self):
        return self.is_dark

    def measure(self, hwnd, view, dpi, width):
        return 60

    def move(self, hwnd, x, y, w, h):
        self.calls.append(("move", x, y, w, h))

    def invalidate(self, hwnd):
        self.calls.append(("invalidate",))

    def paint(self, hwnd, view, colours, dpi):
        self.calls.append(("paint", view["title"]))

    def names(self, name):
        return [c for c in self.calls if c[0] == name]


def _box(api):
    box = db.Box(api=api)
    return box


def _settled(api, n):
    _wait(lambda: api.q.empty() and len(api.calls) >= n, "the box thread")


def test_the_window_is_made_with_all_five_extended_bits_and_no_words_in_its_title():
    api = FakeApi()
    box = _box(api)
    try:
        assert api.names("create")[0][1] == db.EX_STYLE
        assert api.names("setup_thread")
    finally:
        box.close()


def test_an_update_shows_without_activating_and_the_title_is_the_window_text_only(caplog):
    caplog.set_level(logging.DEBUG)
    api = FakeApi()
    box = _box(api)
    try:
        box.update({"show": True, "title": "Listening", "text": MARKER + " and more"})
        _wait(lambda: api.names("show"), "the show")
        assert api.names("show") == [("show", 4)]
        assert api.names("set_text") == [("set_text", "Listening")]
        x, y, w, h = api.names("move")[0][1:]
        assert (x, y, w, h) == db.place((0, 0, 1920, 1040), 96, 60)
    finally:
        box.close()
    assert MARKER not in caplog.text
    assert "dictation box" in caplog.text   # it does log, by state only


def test_a_hide_after_a_show_calls_show_window_with_0_once():
    api = FakeApi()
    box = _box(api)
    try:
        box.update({"show": True, "title": "Writing", "text": "x"})
        _wait(lambda: api.names("show"), "the show")
        box.update({"show": False, "title": "", "text": ""})
        box.update({"show": False, "title": "", "text": ""})
        _wait(lambda: ("show", 0) in api.calls, "the hide")
        time.sleep(0.05)
    finally:
        box.close()
    shows = [c[1] for c in api.names("show")]
    assert shows.count(0) == 1


def test_a_hidden_box_is_not_shown_by_a_hide():
    api = FakeApi()
    box = _box(api)
    try:
        box.update({"show": False, "title": "", "text": ""})
        time.sleep(0.05)
    finally:
        box.close()
    assert api.names("show") == []


def test_new_words_repaint_without_a_second_show():
    api = FakeApi()
    box = _box(api)
    try:
        box.update({"show": True, "title": "Listening", "text": "one"})
        _wait(lambda: api.names("show"), "the show")
        box.update({"show": True, "title": "Listening", "text": "one two"})
        _wait(lambda: len(api.names("invalidate")) >= 2, "the repaint")
    finally:
        box.close()
    assert api.names("show") == [("show", 4)]


def test_the_colours_are_read_at_each_show_dark_or_light():
    api = FakeApi(dark=True)
    box = _box(api)
    try:
        box.update({"show": True, "title": "Listening", "text": ""})
        _wait(lambda: api.names("show"), "the show")
        assert box._colours == db.COLOURS["dark"]
    finally:
        box.close()


def test_update_never_waits_for_the_window():
    api = FakeApi()
    box = _box(api)
    try:
        began = time.monotonic()
        for i in range(200):
            box.update({"show": True, "title": "Listening", "text": str(i)})
        assert time.monotonic() - began < 0.5
    finally:
        box.close()


def test_close_ends_the_thread_within_1_s_and_later_updates_do_nothing():
    api = FakeApi()
    box = _box(api)
    began = time.monotonic()
    box.close()
    assert time.monotonic() - began < 1.0
    assert not box._thread.is_alive()
    assert api.names("destroy")
    box.update({"show": True, "title": "Listening", "text": ""})   # no error, nothing shown
    box.close()                                                    # twice is harmless


def test_a_window_that_cannot_be_made_raises_by_name(caplog):
    with pytest.raises(OSError):
        db.Box(api=FakeApi(fail_create=True))


def test_a_failing_draw_is_logged_by_name_and_the_box_goes_on(caplog):
    caplog.set_level(logging.WARNING)

    class Broken(FakeApi):
        def move(self, *a):
            raise OSError(MARKER)

    api = Broken()
    box = _box(api)
    try:
        box.update({"show": True, "title": "Listening", "text": MARKER})
        _wait(lambda: "OSError" in caplog.text, "the log line")
        box.update({"show": False, "title": "", "text": ""})
    finally:
        box.close()
    assert MARKER not in caplog.text


# -- the real window (Windows) ---------------------------------------------------------------

def _user32():
    from ctypes import wintypes as w
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetForegroundWindow.restype = w.HWND
    u.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = ctypes.c_long
    u.IsWindowVisible.argtypes = [w.HWND]
    u.IsWindowVisible.restype = w.BOOL
    u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.IsWindow.argtypes = [w.HWND]
    u.IsWindow.restype = w.BOOL
    return u


class SpyWin32(db._Win32Box if sys.platform == "win32" else object):
    def __init__(self):
        super().__init__()
        self.shows = []

    def show(self, hwnd, cmd):
        self.shows.append(cmd)
        return super().show(hwnd, cmd)


class FocusWindow:
    """A plain test window that takes the focus, on its own thread with its own loop."""

    def __init__(self):
        self.hwnd = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self.ready.wait(WAIT)

    def _run(self):
        from ctypes import wintypes as w
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU,
                                      w.HINSTANCE, w.LPVOID]
        u.CreateWindowExW.restype = w.HWND
        u.SetForegroundWindow.argtypes = [w.HWND]
        u.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
        u.GetMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(w.MSG)]
        u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        self.u = u
        # The STATIC class needs no registration; WS_OVERLAPPEDWINDOW | WS_VISIBLE.
        self.hwnd = u.CreateWindowExW(0, "STATIC", "dictation box focus test", 0x00CF0000 | 0x10000000,
                                      100, 100, 400, 200, None, None, None, None)
        u.ShowWindow(self.hwnd, 5)
        u.SetForegroundWindow(self.hwnd)
        self.ready.set()
        msg = w.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))

    def close(self):
        self.u.PostMessageW(self.hwnd, 0x0010, 0, 0)   # WM_CLOSE: DefWindowProc destroys it


@windows
def test_real_box_has_the_five_bits_shows_with_4_and_keeps_the_focus(caplog):
    caplog.set_level(logging.DEBUG)
    u = _user32()
    focus = FocusWindow()
    time.sleep(0.3)
    before = u.GetForegroundWindow()
    spy = SpyWin32()
    box = db.Box(api=spy)
    try:
        hwnd = box._hwnd
        ex = u.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF   # GWL_EXSTYLE
        for bit in (0x08000000, 0x80, 0x20, 0x80000, 0x8):
            assert ex & bit == bit, hex(ex)
        box.update({"show": True, "title": "Listening", "text": MARKER + " words so far"})
        _wait(lambda: u.IsWindowVisible(hwnd), "the box on screen")
        time.sleep(0.3)
        assert spy.shows == [4]
        assert u.GetForegroundWindow() == before
        assert u.GetForegroundWindow() != hwnd
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        assert buf.value == "Listening"
        box.update({"show": False, "title": "", "text": ""})
        _wait(lambda: not u.IsWindowVisible(hwnd), "the box hidden")
    finally:
        began = time.monotonic()
        box.close()
        assert time.monotonic() - began < 1.0
        focus.close()
    assert not box._thread.is_alive()
    assert not u.IsWindow(hwnd)
    assert MARKER not in caplog.text


@windows
def test_real_box_problem_title_and_close_within_1_s():
    u = _user32()
    box = db.Box()
    hwnd = box._hwnd
    try:
        box.update({"show": True, "title": "Nothing heard", "text": ""})
        _wait(lambda: u.IsWindowVisible(hwnd), "the box on screen")
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        assert buf.value == "Nothing heard"
    finally:
        began = time.monotonic()
        box.close()
        assert time.monotonic() - began < 1.0
    assert not box._thread.is_alive()


@windows
def test_real_measure_grows_with_the_words():
    box = db.Box()
    try:
        api = box._api
        short = api.measure(box._hwnd, {"show": True, "title": "Listening", "text": "a"}, 96, 604)
        long_ = api.measure(box._hwnd, {"show": True, "title": "Listening",
                                        "text": "word " * 46}, 96, 604)
        assert 20 < short < long_
    finally:
        box.close()


# -- review fixes (2026-12-15) ------------------------------------------------------------

def test_a_refused_post_does_not_freeze_the_box_and_is_logged_without_words(caplog):
    caplog.set_level(logging.DEBUG)

    class Refusing(FakeApi):
        refuse = 1

        def post(self, hwnd, msg):
            if msg == db.WM_APP_UPDATE and self.refuse:
                self.refuse -= 1
                return False
            return super().post(hwnd, msg)

    api = Refusing()
    box = _box(api)
    try:
        box.update({"show": True, "title": "Listening", "text": MARKER})   # refused
        assert box._pending is None
        box.update({"show": True, "title": "Writing", "text": "later"})    # must post again
        _wait(lambda: api.names("show"), "the show")
        assert api.names("set_text") == [("set_text", "Writing")]
    finally:
        box.close()
    assert "post_failed" in caplog.text
    assert MARKER not in caplog.text


def test_a_window_that_comes_up_too_late_is_destroyed_not_left_behind(monkeypatch):
    monkeypatch.setattr(db, "READY_S", 0.1)
    gate = threading.Event()

    class Slow(FakeApi):
        def create(self, ex_style, title, handler):
            gate.wait(WAIT)
            return super().create(ex_style, title, handler)

    api = Slow()
    before = {t.ident for t in threading.enumerate()}
    with pytest.raises(TimeoutError):
        db.Box(api=api)
    gate.set()
    _wait(lambda: api.names("destroy"), "the late window destroyed")
    _wait(lambda: not [t for t in threading.enumerate()
                       if t.name == "dictation-box" and t.ident not in before], "the thread end")
    assert api.names("quit")
    assert api.names("show") == []
