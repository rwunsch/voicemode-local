"""patches/dictation_box_macos.py: the dictation helper's own word box on a Mac, and run() on the
Mac's main thread.

Everything runs against a fake AppKit, Foundation and objc, put into sys.modules. The fake checks
one thing PyObjC checks too: a selector takes as many arguments as its name has underscores. It
cannot show that Apple's classes have these selectors, how the box looks, or that the front
program keeps the focus: those need a Mac (see the checklist in the Task 11 report).
"""
import ast
import collections
import contextlib
import logging
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dictation  # noqa: E402
import dictation_box_macos as bm  # noqa: E402
import dictation_box_windows as bw  # noqa: E402
import dictation_client  # noqa: E402
import dictation_macos as dm  # noqa: E402
from test_dictation_endpoint import FakeKeys, _locked, _no_mic  # noqa: E402
from test_dictation_macos import FakeMac  # noqa: E402

MARKER = "zanzibarmarkerword"
WAIT = 5.0
LISTENING = {"show": True, "title": "Listening", "text": ""}
HIDE = {"show": False, "title": "", "text": ""}
UNREADABLE = dm.ClipboardUnreadable.problem[1]

Point = collections.namedtuple("Point", "x y")
Size = collections.namedtuple("Size", "width height")
Rect = collections.namedtuple("Rect", "origin size")


def rect(x, y, w, h):
    return Rect(Point(x, y), Size(w, h))


def _wait(cond, what):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


class Obj:
    """A Cocoa object (or class): each selector is recorded and gives its answer, else None."""

    def __init__(self, world, kind, **answers):
        self.__dict__.update(world=world, kind=kind, answers=answers)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args):
            assert len(args) == name.count("_"), f"{self.kind}.{name} with {len(args)} arguments"
            self.world.calls.append((self.kind, name, args))
            self.world.threads.setdefault(name, set()).add(threading.get_ident())
            answer = self.answers.get(name)
            return answer(*args) if callable(answer) else answer
        return call


class World:
    """The fake AppKit: what was called, in order, and the event queue."""

    def __init__(self):
        self.calls, self.threads = [], {}
        self.events = queue.Queue()
        self.main, self.dark = True, False
        self.visible = rect(100, 50, 1600, 900)       # the screen without menu bar and Dock
        self.screens = True
        self.pools = 0
        self.info = {}
        self.app = Obj(self, "app", nextEventMatchingMask_untilDate_inMode_dequeue_=self._next,
                       sendEvent_=lambda event: event() if callable(event) else None,
                       postEvent_atStart_=lambda event, _start: self.events.put(event),
                       effectiveAppearance=lambda: Obj(
                           self, "appearance", bestMatchFromAppearancesWithNames_=lambda names: names[self.dark]))
        self.panel = Obj(self, "panel", contentView=lambda: Obj(self, "content"))
        self.panel.answers["initWithContentRect_styleMask_backing_defer_"] = lambda *a: self.panel
        self.box = Obj(self, "box", initWithFrame_=lambda r: self.box)
        self.fields = []
        screen = Obj(self, "screen", visibleFrame=lambda: self.visible)
        single = lambda kind, **a: Obj(self, kind, **a)  # noqa: E731
        self.appkit = types.SimpleNamespace(
            NSApplication=single("NSApplication", sharedApplication=lambda: self.app),
            NSPanel=single("NSPanel", alloc=lambda: self.panel),
            NSBox=single("NSBox", alloc=lambda: self.box),
            NSTextField=single("NSTextField", wrappingLabelWithString_=self._field),
            NSScreen=single("NSScreen", mainScreen=lambda: screen if self.screens else None,
                            screens=lambda: [screen] if self.screens else []),
            NSColor=single("NSColor", clearColor="clear",
                           colorWithSRGBRed_green_blue_alpha_=lambda *c: tuple(round(v * 255) for v in c[:3])),
            NSFont=single("NSFont", systemFontOfSize_=lambda s: ("font", s),
                          boldSystemFontOfSize_=lambda s: ("bold", s)),
            NSEvent=single("NSEvent", **{
                "otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_":
                    lambda *a: "wake"}),
            NSMakeRect=rect, NSMakePoint=Point,
            NSApplicationActivationPolicyAccessory=1, NSWindowStyleMaskBorderless=0,
            NSWindowStyleMaskNonactivatingPanel=128, NSBackingStoreBuffered=2, NSFloatingWindowLevel=3,
            NSWindowCollectionBehaviorCanJoinAllSpaces=1, NSWindowCollectionBehaviorStationary=16,
            NSWindowCollectionBehaviorIgnoresCycle=64, NSWindowCollectionBehaviorFullScreenAuxiliary=256,
            NSBoxCustom=4, NSNoTitle=0, NSEventMaskAny=2 ** 64 - 1, NSEventTypeApplicationDefined=15)
        self.foundation = types.SimpleNamespace(
            NSThread=single("NSThread", isMainThread=lambda: self.main),
            NSBundle=single("NSBundle", mainBundle=lambda: single("bundle", infoDictionary=lambda: self.info)),
            NSDate=single("NSDate", dateWithTimeIntervalSinceNow_=lambda s: s),
            NSDefaultRunLoopMode="default")

    def _next(self, _mask, until, _mode, _dequeue):
        try:
            return self.events.get(timeout=until) if until else self.events.get_nowait()
        except queue.Empty:
            return None

    def _field(self, _text):
        """A label 7 points a character wide, 16 points a line high."""
        def size(bounds):
            chars = len(field.answers["text"])
            return Size(0, 16 * max(1, -(-chars * 7 // int(bounds.size.width))))
        field = Obj(self, f"field{len(self.fields)}", text="", cell=lambda: Obj(
            self, "cell", cellSizeForBounds_=size))
        field.answers["setStringValue_"] = lambda t: field.answers.update(text=t)
        self.fields.append(field)
        return field

    @contextlib.contextmanager
    def pool(self):
        self.pools += 1
        yield

    def names(self):
        return [name for _kind, name, _args in self.calls]

    def args(self, kind, name):
        return [a for k, n, a in self.calls if (k, n) == (kind, name)]

    def texts(self):
        return [f.answers["text"] for f in self.fields]


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setitem(sys.modules, "AppKit", w.appkit)
    monkeypatch.setitem(sys.modules, "Foundation", w.foundation)
    monkeypatch.setitem(sys.modules, "objc", types.SimpleNamespace(autorelease_pool=w.pool))
    return w


def shown(box, view):
    box.update(view)
    box.step(0)


# -- importing and view() -------------------------------------------------------------

def test_no_mac_module_is_imported_at_import_time():
    tree = ast.parse((PATCHES / "dictation_box_macos.py").read_text(encoding="utf-8"))
    names = {a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in tree.body if isinstance(n, ast.ImportFrom)}
    assert names <= {"__future__", "logging", "math", "threading"}


@pytest.mark.parametrize("status", [
    None, {}, "listening", {"state": "idle", "text": "x", "message": "note"}, {"state": "done", "text": "x"},
    {"state": "listening", "text": "a" * 100 + "b" * 230}, {"state": "listening", "text": 5},
    {"state": "listening", "text": "\U0001F600" * 300}, {"state": "writing", "text": "hello"},
    {"state": "problem", "message": UNREADABLE}, {"state": "problem", "message": 5},
    {"state": "problem", "message": ""}, {"state": "problem", "message": "taken", "lasting": True}])
def test_view_is_the_windows_boxs(status):
    """The Mac does not get dictation_box_windows.py, so view() is written twice: kept the same here."""
    assert bm.view(status) == bw.view(status)


# -- the window -----------------------------------------------------------------------

def test_the_app_is_an_accessory_before_the_first_window(world):
    bm.Box()
    names = world.names()
    assert world.args("app", "setActivationPolicy_") == [(1,)]
    assert names.index("setActivationPolicy_") < names.index("finishLaunching")
    assert names.index("setActivationPolicy_") < names.index("initWithContentRect_styleMask_backing_defer_")
    assert world.info["LSUIElement"] == "1"           # as the pill: no Dock icon


def test_the_panel_never_activates_lets_clicks_through_and_is_on_every_space(world):
    bm.Box()
    _rect, style, backing, defer = world.args("panel", "initWithContentRect_styleMask_backing_defer_")[0]
    assert (style, backing, defer) == (128, 2, False)
    assert world.args("panel", "setIgnoresMouseEvents_") == [(True,)]
    assert world.args("panel", "setLevel_") == [(3,)]
    behaviour = world.args("panel", "setCollectionBehavior_")[0][0]
    assert behaviour & 1 and behaviour & 256          # every Space, beside a full-screen window
    assert world.args("panel", "setHidesOnDeactivate_") == [(False,)]   # this app is never active


def test_update_never_activates_the_app_nor_takes_the_keyboard(world):
    box = bm.Box()
    shown(box, LISTENING)
    shown(box, {"show": True, "title": "Writing", "text": "hello"})
    shown(box, HIDE)
    shown(box, LISTENING)
    box.close()
    assert world.names().count("orderFrontRegardless") == 2
    for name in ("activateIgnoringOtherApps_", "activate", "makeKeyWindow", "makeKeyAndOrderFront_",
                 "makeMainWindow", "becomeKeyWindow", "makeFirstResponder_", "run"):
        assert name not in world.names()


def test_a_box_off_the_main_thread_is_refused(world):
    world.main = False
    with pytest.raises(RuntimeError):
        bm.Box()
    assert "initWithContentRect_styleMask_backing_defer_" not in world.names()


def test_the_box_sits_at_the_bottom_centre_of_the_screen_with_the_key_window(world):
    shown(bm.Box(), LISTENING)
    frame, display = world.args("panel", "setFrame_display_")[-1]
    assert display is True
    assert frame.size.width == 640 and frame.size.height == bm.BOX_MIN_H
    assert frame.origin == (100 + (1600 - 640) / 2, 50 + 24)     # AppKit counts from the bottom


def test_the_box_is_never_wider_than_the_screen_nor_taller_than_its_maximum():
    assert bm.place((0, 0, 500, 800), 5000) == (0, 24, 500, bm.BOX_MAX_H)
    assert bm.place((0, 0, 1920, 1040), 1)[3] == bm.BOX_MIN_H


def test_the_words_go_under_the_title_and_the_box_grows_with_them(world):
    box = bm.Box()
    shown(box, {"show": True, "title": "Listening", "text": "w" * 230})
    assert world.texts() == ["Listening", "w" * 230]
    title, words = (world.args(f"field{i}", "setFrame_")[-1][0] for i in (0, 1))
    frame = world.args("panel", "setFrame_display_")[-1][0]
    assert words.size.height == 16 * 3                            # 230 characters: three lines
    assert title.origin.y == words.origin.y + words.size.height + bm.GAP
    assert words.origin.y == bm.PAD_Y
    assert frame.size.height == title.origin.y + title.size.height + bm.PAD_Y


def test_a_long_message_wraps_and_the_box_is_high_enough_for_it(world):
    shown(bm.Box(), {"show": True, "title": UNREADABLE, "text": ""})
    title = world.args("field0", "setFrame_")[-1][0]
    frame = world.args("panel", "setFrame_display_")[-1][0]
    assert title.size.height == 16 * 2
    assert frame.size.height == 16 * 2 + 2 * bm.PAD_Y


def test_a_short_title_is_in_the_middle_of_the_smallest_box(world):
    shown(bm.Box(), LISTENING)
    title = world.args("field0", "setFrame_")[-1][0]
    assert title.origin.y == (bm.BOX_MIN_H - 16) / 2


@pytest.mark.parametrize("dark,theme", [(False, "light"), (True, "dark")])
def test_the_colours_follow_the_mac_and_the_kind_of_title(world, dark, theme):
    world.dark = dark
    colours = bm.COLOURS[theme]
    box = bm.Box()
    shown(box, LISTENING)
    assert world.args("box", "setFillColor_")[-1] == (colours["bg"],)
    assert world.args("field0", "setTextColor_")[-1] == (colours["listen"],)
    assert world.args("field1", "setTextColor_")[-1] == (colours["text"],)
    shown(box, {"show": True, "title": "Nothing heard", "text": ""})
    assert world.args("field0", "setTextColor_")[-1] == (colours["problem"],)


def test_the_colours_are_the_windows_boxs():
    for theme, colours in bm.COLOURS.items():
        assert {k: r | g << 8 | b << 16 for k, (r, g, b) in colours.items()} == bw.COLOURS[theme]


def test_hiding_takes_the_words_off_the_window_and_is_done_once(world):
    box = bm.Box()
    shown(box, HIDE)
    assert "orderOut_" not in world.names()
    shown(box, {"show": True, "title": "Writing", "text": MARKER})
    shown(box, HIDE)
    shown(box, HIDE)
    assert world.names().count("orderOut_") == 1
    assert world.texts() == ["", ""]


def test_the_box_stays_on_its_screen_while_shown(world):
    box = bm.Box()
    shown(box, LISTENING)
    world.visible = rect(5000, 0, 1600, 900)
    shown(box, {"show": True, "title": "Listening", "text": "hello"})
    assert world.args("panel", "setFrame_display_")[-1][0].origin.x < 5000
    shown(box, HIDE)
    shown(box, LISTENING)
    assert world.args("panel", "setFrame_display_")[-1][0].origin.x >= 5000


def test_the_log_says_shown_and_hidden_never_the_words(world, caplog):
    caplog.set_level(logging.DEBUG)
    box = bm.Box()
    shown(box, {"show": True, "title": "Listening", "text": MARKER})
    shown(box, HIDE)
    assert "dictation box: shown" in caplog.text and "dictation box: hidden" in caplog.text
    assert MARKER not in caplog.text


def test_a_draw_that_fails_is_logged_by_its_kind_and_the_next_one_shows(world, caplog):
    caplog.set_level(logging.DEBUG)
    box = bm.Box()
    world.screens = False
    shown(box, {"show": True, "title": "Listening", "text": MARKER})
    assert "draw failed: OSError" in caplog.text and MARKER not in caplog.text
    world.screens = True
    shown(box, {"show": True, "title": "Listening", "text": MARKER})
    assert "orderFrontRegardless" in world.names()


# -- update() from other threads, step() on the main one --------------------------------

def test_an_update_wakes_a_waiting_step_and_only_the_main_thread_touches_the_window(world):
    box = bm.Box()
    began = time.monotonic()
    threading.Timer(0.05, box.update, (LISTENING,)).start()
    box.step(WAIT)
    assert time.monotonic() - began < WAIT / 2
    assert "orderFrontRegardless" in world.names()
    here = {threading.get_ident()}
    for name in ("setFrame_display_", "orderFrontRegardless", "setStringValue_", "setFrame_"):
        assert world.threads[name] == here


def test_update_does_not_call_appkit_on_the_callers_thread(world):
    """It runs under the Dictation's lock, which a press on the main thread waits for."""
    box = bm.Box()
    box.update(LISTENING)
    _wait(lambda: "postEvent_atStart_" in world.names(), "the wake event")
    assert threading.get_ident() not in world.threads["postEvent_atStart_"]


def test_many_updates_show_the_newest_only(world):
    box = bm.Box()
    for i in range(20):
        box.update({"show": True, "title": "Listening", "text": str(i)})
    box.step(0)
    assert world.texts() == ["Listening", "19"]
    assert world.names().count("setFrame_display_") == 1


def test_a_step_hands_events_to_the_app_inside_its_own_pool(world):
    box = bm.Box()
    got, before = [], world.pools
    world.events.put(lambda: got.append(1))
    assert box.step(0) is not False
    assert got == [1] and world.pools > before


def test_an_event_that_fails_does_not_end_the_steps(world, caplog):
    box = bm.Box()

    def bad():
        raise ValueError(MARKER)
    world.events.put(bad)
    assert box.step(0) is not False
    assert "event failed: ValueError" in caplog.text and MARKER not in caplog.text


def test_close_takes_the_window_away_and_later_updates_do_nothing(world):
    box = bm.Box()
    shown(box, {"show": True, "title": "Listening", "text": MARKER})
    box.close()
    box.close()
    assert world.names().count("close") == 1 and world.texts() == ["", ""]
    shown(box, LISTENING)
    assert world.names().count("orderFrontRegardless") == 1


def test_close_runs_the_waiting_events_so_the_window_goes_at_once(world):
    """The stop can go on for long after close() (the speech server): no later step would do it."""
    box = bm.Box()
    shown(box, LISTENING)
    got = []
    world.events.put("wake")
    world.events.put(lambda: got.append(1))
    world.calls.clear()
    box.close()
    names = world.names()
    assert names.index("close") < names.index("nextEventMatchingMask_untilDate_inMode_dequeue_")
    assert got == [1]                       # also behind a wake event that was still waiting


def test_the_labels_cannot_be_selected(world):
    bm.Box()
    for field in ("field0", "field1"):
        assert world.args(field, "setSelectable_") == [(False,)]


def _broken_queue(world):
    def fail(*_args):
        raise ValueError(MARKER)
    world.app.answers["nextEventMatchingMask_untilDate_inMode_dequeue_"] = fail


def test_a_failing_event_queue_is_logged_once_and_carbons_step_takes_over(world, monkeypatch, caplog):
    mac = FakeMac()
    monkeypatch.setattr(dm, "_mac", mac)
    box = bm.Box()
    _broken_queue(world)
    box.update({"show": True, "title": "Listening", "text": MARKER})
    assert box.step(0.2) is not False
    assert box.step(0.1) is not False
    assert mac.waits == [0.2, 0.1]
    assert caplog.text.count("ValueError") == 1 and MARKER not in caplog.text
    assert "orderFrontRegardless" in world.names()        # the box still draws
    box.close()
    assert world.args("panel", "close") == [()]


def test_with_both_queues_gone_a_step_raises_instead_of_spinning(world, monkeypatch):
    """run() then logs it and only waits for the stop."""
    mac = FakeMac()
    mac.script = [False]
    monkeypatch.setattr(dm, "_mac", mac)
    box = bm.Box()
    _broken_queue(world)
    with pytest.raises(OSError):
        box.step(0.1)


def test_the_shortcut_survives_a_failing_event_queue(world, monkeypatch):
    dm._reset()
    mac = FakeMac()
    monkeypatch.setattr(dm, "_mac", mac)
    try:
        box = bm.Box()
        _broken_queue(world)
        assert dm.register(dictation.choose_key(None)[0]) == ""
        got = []
        mac.script = [dm.HOTKEY_PRESSED, dm.HOTKEY_RELEASED, dm.stop]
        dm.loop(lambda: got.append("press"), lambda: got.append("release"), step=box.step)
        assert got == ["press", "release"]
    finally:
        dm._reset()


# -- how long a message stays ------------------------------------------------------------

def test_a_long_message_stays_longer_and_a_short_one_as_before():
    assert dictation.message_s("") == dictation.CLEAR_S
    for short in (dictation.VOICE_LISTENING, dictation.MIC_PAUSED, dictation.NOTHING_HEARD,
                  dictation.KEYS_HELD, dictation.NO_MIC, dictation.STT_FAILED, dictation.NO_LOCAL_STT,
                  dictation.NOT_WRITTEN, dictation.FAILED):       # all that Windows can show
        assert dictation.message_s(short) == dictation.CLEAR_S == 1.5
    assert 5 <= dictation.message_s(UNREADABLE) <= dictation.LONG_MAX_S
    assert dictation.message_s("Not written: allow Accessibility for python3.12") > 2.5
    assert dictation.message_s("x" * 5000) == dictation.LONG_MAX_S


# -- run(): on a Mac the calling (main) thread has the keys and the window -----------------

@pytest.fixture
def base(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="vd"))
    for key in list(os.environ):
        if key.startswith("VOICEMODE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(d))
    monkeypatch.setenv("HOME", str(d))
    yield d
    shutil.rmtree(d, ignore_errors=True)


class MacKeys(FakeKeys):
    """dictation_macos' interface: loop() takes a step, and both want the main thread."""
    MAIN_THREAD = True

    def loop(self, on_press, on_release, step=None):
        self.loop_thread = threading.get_ident()
        self.handlers, self.step = (on_press, on_release), step
        self.looping.set()
        while not self.stopped.is_set():
            step(0.01) if step else time.sleep(0.01)


class StepBox:
    def __init__(self):
        self.steps, self.threads, self.views = 0, set(), []
        self.closed, self.on_close = threading.Event(), None

    def update(self, view):
        self.views.append(view)

    def step(self, seconds):
        self.steps += 1
        self.threads.add(threading.get_ident())
        time.sleep(0.005)

    def close(self):
        self.threads.add(threading.get_ident())
        self.closed.set()


class MacHelper:
    """run() on one thread, which stands for the main one."""

    def __init__(self, base, keys, **kw):
        self.keys, self.stop, self.rc, self.error = keys, threading.Event(), None, None
        kw = {"mic": _no_mic, "recognise": None, "voice_state": lambda: "free", **kw}

        def run():
            try:
                self.rc = dictation.run(keys, base=base, stop=self.stop, **kw)
            except Exception as exc:  # noqa: BLE001 - looked at by the test
                self.error = exc
        self.thread = threading.Thread(target=run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(WAIT)
        assert not self.thread.is_alive()


def test_the_mac_keys_ask_for_the_main_thread():
    import dictation_windows
    assert dm.MAIN_THREAD is True
    assert not getattr(dictation_windows, "MAIN_THREAD", False)


def test_keys_window_and_close_are_all_on_the_calling_thread(base):
    keys, box = MacKeys(), StepBox()
    with MacHelper(base, keys, box=box) as h:
        _wait(lambda: keys.looping.is_set() and box.steps, "the loop with the box's step")
        assert dictation_client.status(base)["state"] == "idle"
        keys.handlers[0]()
        _wait(lambda: any(v["title"] == dictation.NO_LOCAL_STT for v in box.views), "the box")
    assert keys.register_thread == keys.loop_thread == h.thread.ident
    assert box.threads == {h.thread.ident} and box.closed.is_set()
    assert h.rc == 0


def test_the_lock_is_let_go_only_after_the_mac_key_loop_has_ended(base):
    keys, seen = MacKeys(), []

    def loop(on_press, on_release, step=None):
        keys.looping.set()
        keys.stopped.wait(WAIT)
        time.sleep(0.5)
        seen.append(_locked(base))
    keys.loop = loop
    with MacHelper(base, keys, box=StepBox()):
        _wait(keys.looping.is_set, "the loop")
    assert seen == [True] and not _locked(base)


@pytest.mark.parametrize("trouble", ["refused", "same keys", "loop ended"])
def test_the_window_stays_alive_when_there_is_no_key_loop(base, monkeypatch, trouble):
    keys, box = MacKeys(reason="taken" if trouble == "refused" else ""), StepBox()
    if trouble == "same keys":
        monkeypatch.setattr(dictation, "same_as_talk", lambda *a, **k: "same keys")
    if trouble == "loop ended":
        keys.loop = lambda on_press, on_release, step=None: None
    with MacHelper(base, keys, box=box):
        _wait(lambda: dictation_client.status(base).get("state") == "problem", "the problem")
        before = box.steps
        _wait(lambda: box.steps > before + 5, "more steps")
    assert box.closed.is_set() and not _locked(base)


def test_a_mac_without_a_box_uses_the_keys_own_step_and_still_stops(base):
    keys = MacKeys()
    with MacHelper(base, keys, box=None):
        _wait(keys.looping.is_set, "the loop")
        assert keys.step is None
    with MacHelper(base, MacKeys(reason="taken"), box=None):
        _wait(lambda: dictation_client.status(base).get("message") == "taken", "the problem")


def test_a_window_that_cannot_step_any_more_is_logged_and_the_helper_stays(base, caplog):
    box = StepBox()

    def step(seconds):
        raise OSError(MARKER)
    box.step = step
    with MacHelper(base, MacKeys(reason="taken"), box=box) as h:
        _wait(lambda: "box_step_failed OSError" in caplog.text, "the log line")
        assert dictation_client.status(base)["message"] == "taken"
        assert h.thread.is_alive()
    assert MARKER not in caplog.text


def test_an_error_while_supervising_ends_the_helper_as_before(base, monkeypatch):
    monkeypatch.setattr(dictation, "IDLE_LOOK_S", 0.0)
    real = threading.Thread

    def thread(*a, **kw):
        if kw.get("name") == "dictation-idle":
            raise RuntimeError("can't start new thread")
        return real(*a, **kw)
    recognise = lambda audio: ""  # noqa: E731
    recognise.idle_check = lambda: False
    keys = MacKeys()
    helper = MacHelper(base, keys, box=StepBox(), recognise=recognise)
    monkeypatch.setattr(dictation.threading, "Thread", thread)
    helper.thread.start()
    helper.thread.join(WAIT)
    assert not helper.thread.is_alive()
    assert isinstance(helper.error, RuntimeError) and keys.stopped.is_set() and not _locked(base)


def test_the_box_of_each_platform(monkeypatch):
    monkeypatch.setattr(dictation.sys, "platform", "darwin")
    assert dictation._box_module() is bm
    monkeypatch.setattr(dictation.sys, "platform", "win32")
    assert dictation._box_module() is bw


def test_a_mac_box_that_cannot_open_is_logged_by_its_kind(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "Foundation", None)          # PyObjC is not installed
    monkeypatch.setattr(dictation.sys, "platform", "darwin")
    assert dictation._own_box() is None
    assert "box_failed ModuleNotFoundError" in caplog.text


def test_the_mac_parts_together(base, world, monkeypatch, caplog):
    """run() with the real keys module and the real box over the fake Mac and the fake AppKit:
    the shortcut comes in through the box's step and the box shows what went wrong."""
    dm._reset()
    mac = FakeMac()
    mac.allowed = False
    monkeypatch.setattr(dm, "_mac", mac)
    monkeypatch.setattr(dictation.sys, "platform", "darwin")
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    try:
        with MacHelper(base, dm, recognise=lambda audio: "") as h:
            _wait(lambda: "ready key=Ctrl+Shift+Space" in caplog.text, "the shortcut")
            world.events.put(lambda: mac.on_event(dm.HOTKEY_PRESSED))
            world.events.put(lambda: mac.on_event(dm.HOTKEY_RELEASED))
            _wait(lambda: "orderFrontRegardless" in world.names(), "the box")
            assert world.texts()[0] == "Not written: allow Accessibility for python3.12"
            _wait(lambda: "orderOut_" in world.names(), "the box to go")
        assert h.rc == 0 and h.error is None
        assert mac.unregistered == 1 and mac.waits == []          # never Carbon's own step
        assert world.args("panel", "close") == [()]
        assert world.threads["orderFrontRegardless"] == {h.thread.ident}
    finally:
        dm._reset()
