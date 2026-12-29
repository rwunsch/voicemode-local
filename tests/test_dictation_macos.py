"""patches/dictation_macos.py: the shortcut and the writing on a Mac.

The logic is driven by a fake Mac layer (FakeMac) and runs anywhere. The real Carbon, Core
Graphics, Accessibility and pasteboard calls (class _Mac) are not run here at all: they need a
Mac, and even there posting a key would type into whatever window has the focus. _Mac's ctypes
code runs here against stand-in C functions (StandInLibs), built from the signatures it declares:
that shows its own steps hold together, not that Apple's functions have those signatures.
"""
import ast
import contextlib
import ctypes
import logging
import sys
import threading
import time
import types
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dictation  # noqa: E402
import dictation_macos as dm  # noqa: E402
import ptt_listener_macos  # noqa: E402
from hotkeys import parse  # noqa: E402
from test_dictation import Harness, speech  # noqa: E402

KEY = parse("ctrl+shift+space")
NOT_ALLOWED = "Not written: allow Accessibility for python3.12"
WORDS = "secret words"


class FakeMac:
    """Stands in for _Mac: events come from a script, posts and the clipboard are recorded."""

    def __init__(self, clip=None):
        self.main = True
        self.status = 0
        self.registered = []
        self.unregistered = 0
        self.on_event = None
        self.script = []        # one entry per next_event: an event kind, a callable or False
        self.waits = []
        self.flag_bits = 0
        self.allowed = True
        self.path = "/opt/venv/bin/python3.12"
        self.posted = []        # ("text", units) and ("key", code, flags)
        self.post_fails_at = None
        self.clip = [] if clip is None else clip
        self.count = 7
        self.writes = []
        self.write_fails = 0
        self.at_key = []        # the clipboard at each key press
        self.on_key = None
        self.unreadable = False
        self.on_read = None
        self.on_write = None    # called once, after the clipboard is ours: another program copies

    def is_main_thread(self):
        return self.main

    def register(self, code, mods, on_event):
        self.registered.append((code, mods))
        if not self.status:
            self.on_event = on_event
        return self.status

    def unregister(self):
        self.unregistered += 1

    def next_event(self, seconds):
        self.waits.append(seconds)
        step = self.script.pop(0) if self.script else (lambda: time.sleep(0.001))
        if step is False:
            return False
        if callable(step):
            step()
        else:
            self.on_event(step)
        return True

    def flags(self):
        return self.flag_bits

    def _post(self, what):
        if self.post_fails_at == len(self.posted):
            return False
        self.posted.append(what)
        return True

    def post_text(self, units):
        return self._post(("text", list(units)))

    def post_key(self, code, flags):
        self.at_key.append(self.clip)
        ok = self._post(("key", code, flags))
        if ok and self.on_key:
            self.on_key()
        return ok

    def trusted(self):
        return self.allowed

    def program_path(self):
        return self.path

    def change_count(self):
        return self.count

    def read_items(self):
        if self.on_read:
            self.on_read()
        return None if self.unreadable else [list(item) for item in self.clip]

    def write_items(self, items):
        self.count += 1
        self.writes.append(items)
        if self.write_fails > 0:
            self.write_fails -= 1
            self.clip = []
            return self.count, False
        self.clip = items
        ours, then = self.count, self.on_write
        if then:
            self.on_write = None
            then()
        return ours, self.clip is items


@pytest.fixture(autouse=True)
def fresh():
    dm._reset()
    yield
    dm._reset()


def keyboard(mac, **kw):
    kw.setdefault("sleep", lambda s: None)
    return dm.Keyboard(mac, **kw)


# -- importing ----------------------------------------------------------------------

def test_no_mac_module_is_imported_at_import_time():
    tree = ast.parse((PATCHES / "dictation_macos.py").read_text(encoding="utf-8"))
    names = set()
    for node in tree.body:
        for part in ast.walk(node) if not isinstance(node, (ast.ClassDef, ast.FunctionDef)) else ():
            if isinstance(part, ast.Import):
                names |= {a.name for a in part.names}
            elif isinstance(part, ast.ImportFrom):
                names.add(part.module)
    assert names <= {"__future__", "ctypes", "os", "threading", "time", "hotkeys"}


def test_nothing_listens_to_the_keyboard():
    """No event tap and no key monitor: the shortcut comes from RegisterEventHotKey only."""
    source = (PATCHES / "dictation_macos.py").read_text(encoding="utf-8")
    for name in ("CGEventTapCreate", "addGlobalMonitor", "addLocalMonitor", "pynput"):
        assert name not in source


# -- names, codes, masks --------------------------------------------------------------

def test_modifiers_map_to_carbon_masks():
    assert dm.mods_for(parse("cmd+a")) == 0x100
    assert dm.mods_for(parse("shift+f9")) == 0x200
    assert dm.mods_for(parse("alt+a")) == 0x800
    assert dm.mods_for(parse("ctrl+a")) == 0x1000
    assert dm.mods_for(parse("ctrl+alt+shift+cmd+a")) == 0x1B00
    assert dm.mods_for(parse("f9")) == 0


def test_key_codes_are_the_push_to_talk_listeners():
    assert dm.KEYCODES == ptt_listener_macos.MAC_KEYCODES
    assert dm.code_for("space") == 49 and dm.code_for("v") == 9 and dm.code_for("f20") == 90


def test_a_key_a_mac_does_not_have_is_said_and_nothing_is_registered():
    mac = FakeMac()
    assert dm.register(parse("ctrl+f21"), mac) == "Ctrl+F21 is not a key on a Mac"
    assert mac.registered == []


# -- register ---------------------------------------------------------------------------

def test_register_asks_for_the_key_and_its_modifiers():
    mac = FakeMac()
    assert dm.register(KEY, mac) == ""
    assert mac.registered == [(49, 0x1200)]


def test_a_taken_shortcut_says_so_with_mac_key_names():
    mac = FakeMac()
    mac.status = -9878
    assert dm.register(KEY, mac) == "Ctrl+Shift+Space is used by another program"
    assert dm.register(parse("alt+cmd+a"), mac) == "Option+Cmd+A is used by another program"


def test_another_failure_names_the_code():
    mac = FakeMac()
    mac.status = -50
    assert dm.register(KEY, mac) == "Ctrl+Shift+Space could not be registered (error -50)"


def test_register_off_the_main_thread_is_refused():
    """Carbon delivers hot keys on the main thread only."""
    mac = FakeMac()
    mac.main = False
    with pytest.raises(RuntimeError, match="main thread"):
        dm.register(KEY, mac)
    assert mac.registered == []


def test_registering_twice_is_refused():
    mac = FakeMac()
    dm.register(KEY, mac)
    with pytest.raises(RuntimeError):
        dm.register(KEY, mac)


# -- loop and stop ------------------------------------------------------------------------

def test_the_loop_calls_press_and_release_and_lets_go_at_the_end():
    mac, seen = FakeMac(), []
    dm.register(KEY, mac)
    mac.script = [dm.HOTKEY_PRESSED, dm.HOTKEY_RELEASED, 99, dm.HOTKEY_PRESSED, dm.HOTKEY_RELEASED, dm.stop]
    dm.loop(lambda: seen.append("down"), lambda: seen.append("up"))
    assert seen == ["down", "up", "down", "up"]
    assert mac.unregistered == 1
    assert set(mac.waits) == {dm.STEP_S}


def test_loop_without_register_is_refused():
    with pytest.raises(RuntimeError):
        dm.loop(lambda: None, lambda: None)


def test_loop_off_the_main_thread_is_refused():
    mac = FakeMac()
    dm.register(KEY, mac)
    mac.main = False
    with pytest.raises(RuntimeError, match="main thread"):
        dm.loop(lambda: None, lambda: None)


def test_a_stop_before_register_or_loop_ends_the_loop_at_once():
    mac = FakeMac()
    dm.stop()
    assert dm.register(KEY, mac) == ""
    dm.loop(lambda: None, lambda: None)
    assert mac.waits == [] and mac.unregistered == 1


def test_a_stop_from_another_thread_ends_the_loop():
    mac = FakeMac()
    dm.register(KEY, mac)
    timer = threading.Timer(0.05, dm.stop)
    timer.start()
    dm.loop(lambda: None, lambda: None)
    assert mac.unregistered == 1


def test_a_stop_while_held_gives_no_release():
    mac, seen = FakeMac(), []
    dm.register(KEY, mac)

    def release_after_stop():
        dm.stop()
        mac.on_event(dm.HOTKEY_RELEASED)
    mac.script = [dm.HOTKEY_PRESSED, release_after_stop]
    dm.loop(lambda: seen.append("down"), lambda: seen.append("up"))
    assert seen == ["down"]


def test_an_event_queue_that_fails_ends_the_loop():
    mac = FakeMac()
    dm.register(KEY, mac)
    mac.script = [False]
    dm.loop(lambda: None, lambda: None)
    assert mac.unregistered == 1


def test_an_error_in_a_callback_leaves_the_loop_not_the_carbon_handler():
    """ctypes prints an error that escapes a C callback, message and all, to stderr."""
    mac = FakeMac()
    dm.register(KEY, mac)
    mac.script = [dm.HOTKEY_PRESSED]

    def bad():
        raise ValueError(WORDS)
    with pytest.raises(ValueError):
        dm.loop(bad, lambda: None)
    assert mac.unregistered == 1


def test_the_loop_can_run_on_the_callers_event_step():
    """Task 11: AppKit's own event step pumps the events instead of Carbon's."""
    mac, seen, steps = FakeMac(), [], []
    dm.register(KEY, mac)

    def appkit_step(seconds):      # returns None, as a step that has nothing to say does
        steps.append(seconds)
        if len(steps) == 1:
            mac.on_event(dm.HOTKEY_PRESSED)
        elif len(steps) == 2:
            mac.on_event(dm.HOTKEY_RELEASED)
        else:
            dm.stop()
    dm.loop(lambda: seen.append("down"), lambda: seen.append("up"), step=appkit_step)
    assert seen == ["down", "up"]
    assert steps == [dm.STEP_S] * 3 and mac.waits == []


# -- held ---------------------------------------------------------------------------------

@pytest.mark.parametrize("bits,held", [(0, False), (0x20000, True), (0x40000, True), (0x80000, True),
                                       (0x100000, True), (0x10000, False), (0x800000, False),
                                       (0x100, False)])
def test_held_is_shift_control_option_or_command_only(bits, held):
    """Not Caps Lock (0x10000), Fn (0x800000) or the device bits: they can stay on."""
    mac = FakeMac()
    mac.flag_bits = bits
    assert keyboard(mac).held() is held


# -- type --------------------------------------------------------------------------------

def test_pieces_of_a_45_unit_text():
    assert [len(p) for p in dm.pieces("x" * 45)] == [20, 20, 5]
    assert dm.pieces("") == []


def test_a_surrogate_pair_is_never_split():
    parts = dm.pieces("x" * 19 + "\U0001F600" + "y")
    assert [len(p) for p in parts] == [19, 3]
    assert parts[1][:2] == [0xD83D, 0xDE00]
    assert [len(p) for p in dm.pieces("\U0001F600" * 25)] == [20, 20, 10]


def test_type_posts_the_pieces_with_a_pause_after_each():
    mac, slept = FakeMac(), []
    facts = keyboard(mac, insert="type", sleep=slept.append).type("x" * 45)
    assert mac.posted == [("text", [120] * 20), ("text", [120] * 20), ("text", [120] * 5)]
    assert slept == [dm.TYPE_PAUSE_S] * 3
    assert facts == {"insert": "type"}
    assert mac.writes == []                     # the clipboard is not touched


def test_a_refused_typing_is_an_oserror_without_the_words():
    mac = FakeMac()
    mac.post_fails_at = 0
    with pytest.raises(OSError) as err:
        keyboard(mac, insert="type").type(WORDS)
    assert WORDS not in str(err.value)


def test_cancel_stops_a_typing_at_the_next_piece():
    mac = FakeMac()
    kb = keyboard(mac, insert="type", sleep=lambda s: kb.cancel())
    assert kb.type("x" * 45) == {"insert": "type", "stopped": True}
    assert len(mac.posted) == 1


def test_an_unknown_insert_method_is_refused():
    with pytest.raises(ValueError):
        dm.Keyboard(FakeMac(), insert="shout")


# -- paste (the default, ruling R-PASTE) ----------------------------------------------------

OLD = [[("public.utf8-plain-text", b"old"), ("public.html", b"<b>old</b>")], [("public.png", b"\x89")]]


def test_paste_is_the_default_and_puts_the_old_clipboard_back():
    mac, slept = FakeMac(clip=[list(i) for i in OLD]), []
    facts = keyboard(mac, sleep=slept.append, clock=iter([1.0, 1.5]).__next__).type("grün \U0001F600")
    assert mac.posted == [("key", dm.KEYCODES["v"], dm.FLAG_COMMAND)]
    on_clip = dict(mac.at_key[0][0])
    assert on_clip["public.utf8-plain-text"] == "grün \U0001F600".encode("utf-8")
    assert set(dm.MARKERS) <= set(on_clip)      # clipboard managers leave it out of their history
    assert slept == [dm.RESTORE_WAIT_S]
    assert [i[:len(o)] for i, o in zip(mac.clip, OLD)] == OLD and len(mac.clip) == 2
    assert set(dm.MARKERS) <= {name for name, _ in mac.clip[0]}
    assert facts == {"insert": "paste", "restored": "yes", "lost_formats": 0,
                     "saved_bytes": 3 + 10 + 1, "save_s": 0.5}


def test_a_marker_that_is_already_there_is_not_added_twice():
    mac = FakeMac(clip=[[("public.utf8-plain-text", b"pw"), (dm.MARKERS[0], b"x")]])
    keyboard(mac).type("a")
    names = [name for name, _ in mac.clip[0]]
    assert len(names) == len(set(names))


def test_something_copied_meanwhile_wins():
    mac = FakeMac(clip=OLD)
    new = [[("public.utf8-plain-text", b"new")]]

    def copy():
        mac.clip, mac.count = new, mac.count + 1
    mac.on_key = copy
    assert keyboard(mac).type("a")["restored"] == "changed"
    assert mac.clip is new


def test_an_empty_clipboard_is_restored_as_empty():
    mac = FakeMac()
    assert keyboard(mac).type("a")["restored"] == "yes"
    assert mac.clip == []


def test_a_format_that_cannot_be_read_is_counted():
    mac = FakeMac(clip=[[("public.utf8-plain-text", b"old"), ("promise", None)], [("gone", None)]])
    facts = keyboard(mac).type("a")
    assert facts["lost_formats"] == 2 and facts["saved_bytes"] == 3
    assert facts["restored"] == "partial"       # a whole item is gone: not a plain yes
    assert len(mac.clip) == 1 and "promise" not in dict(mac.clip[0])


def test_a_clipboard_that_refuses_the_text_is_put_back_and_no_key_is_pressed():
    mac = FakeMac(clip=OLD)
    mac.write_fails = 1
    with pytest.raises(dm.ClipboardFailed) as err:
        keyboard(mac).type(WORDS)
    assert WORDS not in str(err.value)
    assert mac.posted == []
    assert mac.clip[0][:2] == OLD[0]


def test_a_paste_key_that_cannot_be_made_puts_the_clipboard_back():
    mac = FakeMac(clip=OLD)
    mac.post_fails_at = 0
    with pytest.raises(OSError) as err:
        keyboard(mac).type(WORDS)
    assert WORDS not in str(err.value)
    assert err.value.facts["restored"] == "yes"
    assert mac.clip[0][:2] == OLD[0]


UNREADABLE = "VOICEMODE_DICTATE_INSERT=type"


def test_a_clipboard_that_cannot_be_read_is_left_alone_and_nothing_is_pasted():
    mac = FakeMac(clip=OLD)
    mac.unreadable = True
    with pytest.raises(dm.ClipboardUnreadable):
        keyboard(mac).type(WORDS)
    assert mac.writes == [] and mac.posted == [] and mac.clip is OLD


def test_items_with_no_readable_data_at_all_count_as_unreadable():
    mac = FakeMac(clip=[[("a", None)], [("b", None)]])
    with pytest.raises(dm.ClipboardUnreadable):
        keyboard(mac).type(WORDS)
    assert mac.writes == [] and mac.posted == []


def test_type_does_not_care_about_an_unreadable_clipboard():
    mac = FakeMac()
    mac.unreadable = True
    assert keyboard(mac, insert="type").type("a") == {"insert": "type"}


def _user_copies(mac):
    def copy():
        mac.clip, mac.count = [[("public.utf8-plain-text", b"new")]], mac.count + 1
    return copy


@pytest.mark.parametrize("when", ["on_read", "on_write"])
def test_a_copy_made_before_the_paste_key_is_kept_and_nothing_is_pasted(when):
    mac = FakeMac(clip=OLD)
    setattr(mac, when, _user_copies(mac))
    with pytest.raises(dm.ClipboardChanged) as err:
        keyboard(mac).type(WORDS)
    assert WORDS not in str(err.value)
    assert mac.posted == []
    assert mac.clip == [[("public.utf8-plain-text", b"new")]]


def test_a_failed_restore_is_said():
    mac = FakeMac(clip=OLD)
    mac.on_key = lambda: setattr(mac, "write_fails", 1)
    assert keyboard(mac).type("a")["restored"] == "failed"


# -- Accessibility ------------------------------------------------------------------------

def test_permissions():
    mac = FakeMac()
    assert dm.permissions(mac) == []
    mac.allowed = False
    assert dm.permissions(mac) == ["Accessibility"]


@pytest.mark.parametrize("path,name", [
    ("/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python", "Python"),
    ("/opt/venv/bin/python3.12", "python3.12"), ("", "this program")])
def test_the_program_is_named_as_the_permission_list_shows_it(path, name):
    assert dm.program_name(path) == name


def test_blocked_names_the_permission_and_the_program():
    mac = FakeMac()
    assert keyboard(mac).blocked() == ""
    mac.allowed = False
    assert keyboard(mac).blocked() == NOT_ALLOWED


@pytest.fixture
def turn():
    made = []

    def make(mac, **kw):
        made.append(Harness(keyboard=keyboard(mac), script=speech(), **kw))
        return made[-1]
    yield make
    for h in made:
        h.d.close()


def test_without_accessibility_the_press_says_so_and_nothing_is_recorded_or_typed(turn, caplog):
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    mac = FakeMac()
    mac.allowed = False
    h = turn(mac)
    h.d.press()
    assert h.wait_state("problem")["message"] == NOT_ALLOWED
    end = time.monotonic() + 5
    while h.d.status()["state"] != "idle" and time.monotonic() < end:
        h.clock.advance(dictation.CLEAR_S)      # the message goes after CLEAR_S: the turn is over
        time.sleep(0.005)
    assert h.d.status()["state"] == "idle"
    assert h.mic.opened == 0 and h.recognise.calls == []
    assert mac.posted == [] and mac.writes == []
    assert "result=not_allowed" in caplog.text


def test_a_long_message_is_still_there_after_the_usual_time_and_then_goes(turn):
    mac = FakeMac()
    mac.allowed = False
    h = turn(mac)
    h.d.press()
    said = h.wait_state("problem")
    time.sleep(0.05)                              # the turn's thread is at its wait by now
    h.clock.advance(dictation.CLEAR_S + 0.5)
    time.sleep(0.05)
    assert h.d.status()["message"] == NOT_ALLOWED
    h.clock.advance(dictation.message_s(NOT_ALLOWED) - dictation.CLEAR_S)
    assert h.wait_state("idle", after=said["seq"])["message"] == ""


def test_accessibility_taken_away_during_the_turn_is_said_and_nothing_is_typed(turn):
    mac = FakeMac()
    h = turn(mac)

    def on_block(i):
        if i == 14:
            mac.allowed = False
            h.d.release()
    h.mic.on_block = on_block
    h.d.press()
    assert h.wait_state("problem")["message"] == NOT_ALLOWED
    assert mac.posted == [] and mac.writes == []


@pytest.mark.parametrize("trouble,code,says", [
    ("unreadable", "clipboard_unreadable", UNREADABLE), ("changed", "clipboard_changed", "clipboard changed")])
def test_a_turn_that_cannot_use_the_clipboard_says_why_and_logs_a_code(turn, caplog, trouble, code, says):
    caplog.set_level(logging.INFO, logger="voice_mode.dictation")
    mac = FakeMac(clip=OLD)
    if trouble == "unreadable":
        mac.unreadable = True
    else:
        mac.on_write = _user_copies(mac)
    h = turn(mac)
    h.mic.on_block = lambda i: h.d.release() if i == 14 else None
    h.d.press()
    message = h.wait_state("problem")["message"]
    assert message.startswith("Not written: ") and says in message
    end = time.monotonic() + 5
    while f"result={code}" not in caplog.text and time.monotonic() < end:
        time.sleep(0.005)
    assert f"result={code}" in caplog.text
    assert "error=" not in caplog.text and says not in caplog.text


def test_with_accessibility_the_words_are_pasted(turn):
    mac = FakeMac()
    h = turn(mac)
    h.mic.on_block = lambda i: h.d.release() if i == 14 else None
    h.d.press()
    h.wait_state("done")
    assert mac.posted == [("key", 9, dm.FLAG_COMMAND)]


# -- the Mac's default shortcut -------------------------------------------------------------

def test_the_default_shortcut_per_platform(monkeypatch):
    monkeypatch.setattr(dictation.sys, "platform", "darwin")
    assert dictation.choose_key(None) == (KEY, "")
    hk, problem = dictation.choose_key("banana+space")
    assert hk == KEY and problem.endswith("; using Ctrl+Shift+Space")
    monkeypatch.setattr(dictation.sys, "platform", "win32")
    assert dictation.choose_key(None) == (parse("ctrl+alt+space"), "")


def test_the_mac_default_is_not_the_mac_talk_key(monkeypatch):
    monkeypatch.setattr(dictation.sys, "platform", "darwin")
    unset = lambda name, default=None: default  # noqa: E731
    assert dictation.same_as_talk(dictation.choose_key(None)[0], unset, homes=[]) == ""
    clash = dictation.same_as_talk(parse("ctrl+alt+space"), unset, homes=[])
    assert "Ctrl+Option+Space" in clash          # as the Mac's keys are called


# -- _Mac's own steps, against stand-in C functions ---------------------------------------------

class StandInLibs:
    """Takes the place of ctypes.CDLL. Each function becomes a real C callback into `calls` as
    soon as _Mac has declared its types, so arguments go through ctypes both ways."""

    def __init__(self, **results):
        self.calls, self.results, self.handler, self.kind = [], results, None, 0

    def __call__(self, _path):
        return self

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        libs = self

        class Function:
            restype = argtypes = made = None

            def __call__(self, *args):
                if self.made is None:
                    self.made = ctypes.CFUNCTYPE(self.restype, *self.argtypes)(
                        lambda *a: libs._called(name, a))
                return self.made(*args)
        function = Function()
        setattr(self, name, function)
        return function

    def _called(self, name, args):
        self.calls.append((name, args))
        if name == "InstallEventHandler":
            self.handler = args[1]              # the kinds are read now: they live for the call only
            self.kinds = [(args[3][i].eventClass, args[3][i].eventKind) for i in range(args[2])]
            args[5][0] = 0x51
        elif name == "RegisterEventHotKey" and not self.results.get(name):
            args[5][0] = 0x52
        elif name == "ReceiveNextEvent" and not self.results.get(name):
            args[4][0] = 0x53
        elif name == "SendEventToEventTarget":
            self.handler(None, args[0], None)
        elif name == "GetEventKind":
            return self.kind
        elif name == "CGEventKeyboardSetUnicodeString":
            self.calls[-1] = (name, (args[0], [args[2][i] for i in range(args[1])]))
        elif name == "proc_pidpath":
            path = b"/x/Python.app/Contents/MacOS/Python"
            ctypes.memmove(args[1], path, len(path))
            return len(path)
        return self.results.get(name, 0)

    def named(self, name):
        return [args for called, args in self.calls if called == name]


def real_layer(monkeypatch, **results):
    libs = StandInLibs(**results)
    monkeypatch.setattr(dm.ctypes, "CDLL", libs)
    return dm._Mac(), libs


def test_the_real_layer_hands_a_press_from_carbon_to_the_loop(monkeypatch):
    mac, libs = real_layer(monkeypatch, pthread_main_np=1, GetEventDispatcherTarget=0x99)
    assert dm.register(KEY, mac) == ""
    (code, mods, ident, target, options, _out), = libs.named("RegisterEventHotKey")
    assert (code, mods, ident.id, target, options) == (49, 0x1200, 1, 0x99, 1)
    assert libs.kinds == [(0x6B657962, 5), (0x6B657962, 6)]       # 'keyb', pressed and released
    seen = []
    libs.kind = dm.HOTKEY_PRESSED

    def press():
        seen.append("down")
        dm.stop()
    dm.loop(press, lambda: None)
    assert seen == ["down"]
    assert libs.named("ReleaseEvent") == [(0x53,)]
    assert libs.named("UnregisterEventHotKey") == [(0x52,)] and libs.named("RemoveEventHandler") == [(0x51,)]


def test_the_real_layer_takes_its_handler_away_when_the_shortcut_is_taken(monkeypatch):
    mac, libs = real_layer(monkeypatch, pthread_main_np=1, RegisterEventHotKey=dm.HOTKEY_EXISTS)
    assert dm.register(KEY, mac) == "Ctrl+Shift+Space is used by another program"
    assert len(libs.named("RemoveEventHandler")) == 1 and libs.named("UnregisterEventHotKey") == []


@pytest.mark.parametrize("status,going", [(-9875, True), (-9876, False)])
def test_the_real_layer_goes_on_after_a_quiet_wait_only(monkeypatch, status, going):
    mac, _libs = real_layer(monkeypatch, ReceiveNextEvent=status)
    assert mac.next_event(0.2) is going


def test_the_real_layer_posts_down_and_up_and_frees_both(monkeypatch):
    mac, libs = real_layer(monkeypatch, CGEventCreateKeyboardEvent=0x77)
    assert mac.post_text([0x68, 0xD83D, 0xDE00])
    assert libs.named("CGEventCreateKeyboardEvent") == [(None, 0, True), (None, 0, False)]
    assert libs.named("CGEventKeyboardSetUnicodeString") == [(0x77, [0x68, 0xD83D, 0xDE00])] * 2
    assert mac.post_key(9, dm.FLAG_COMMAND)
    assert libs.named("CGEventSetFlags")[2:] == [(0x77, dm.FLAG_COMMAND)] * 2
    assert len(libs.named("CGEventPost")) == 4 and len(libs.named("CFRelease")) == 4


def test_the_real_layer_posts_nothing_when_an_event_cannot_be_made(monkeypatch):
    mac, libs = real_layer(monkeypatch)
    assert mac.post_key(9, 0) is False
    assert libs.named("CGEventPost") == []


def test_the_real_layer_reads_flags_trust_and_its_program(monkeypatch):
    mac, _libs = real_layer(monkeypatch, CGEventSourceFlagsState=dm.FLAG_COMMAND)
    assert keyboard(mac).held()
    assert keyboard(mac).blocked() == "Not written: allow Accessibility for Python"


class Item:
    refuse = None       # setData_forType_ raises for this type

    def __init__(self, data=None):
        self.data = dict(data or {})

    alloc = classmethod(lambda cls: cls())

    def init(self):
        return self

    def types(self):
        return list(self.data)

    def dataForType_(self, name):
        return self.data[name]

    def setData_forType_(self, data, name):
        if name == Item.refuse:
            raise RuntimeError(WORDS)
        self.data[name] = data
        return True


class Pasteboard:
    def __init__(self, items):
        self.items, self.options, self.count, self.write_errors = items, [], 5, 0

    def pasteboardItems(self):
        return self.items

    def types(self):
        return [name for item in self.items or () for name in item.types()]

    def changeCount(self):
        return self.count

    def prepareForNewContentsWithOptions_(self, options):
        self.items = []
        self.options.append(options)
        self.count += 1
        return self.count

    def writeObjects_(self, items):
        if self.write_errors:
            self.write_errors -= 1
            raise RuntimeError(WORDS)
        self.items = items
        return True


@pytest.fixture
def board(monkeypatch):
    board = Pasteboard([Item({"a": b"1", "promise": None})])
    monkeypatch.setattr(Item, "refuse", None)
    monkeypatch.setitem(sys.modules, "objc", types.SimpleNamespace(autorelease_pool=contextlib.nullcontext))
    monkeypatch.setitem(sys.modules, "AppKit", types.SimpleNamespace(
        NSPasteboard=types.SimpleNamespace(generalPasteboard=lambda: board), NSPasteboardItem=Item))
    monkeypatch.setitem(sys.modules, "Foundation", types.SimpleNamespace(
        NSData=types.SimpleNamespace(dataWithBytes_length_=lambda data, n: data[:n])))
    return board


def test_the_real_layer_reads_and_writes_the_clipboard(monkeypatch, board):
    mac, _libs = real_layer(monkeypatch)
    assert mac.read_items() == [[("a", b"1"), ("promise", None)]]
    assert mac.change_count() == 5
    assert mac.write_items([[("a", b"2"), ("b", b"")], [("c", b"3")]]) == (6, True)
    assert [i.data for i in board.items] == [{"a": b"2", "b": b""}, {"c": b"3"}]
    assert mac.write_items([]) == (7, True) and board.items == []
    assert board.options == [1, 1]              # on this Mac only


def test_the_real_layer_tells_an_empty_clipboard_from_one_it_cannot_read(monkeypatch, board):
    mac, _libs = real_layer(monkeypatch)
    board.items = []
    assert mac.read_items() == []
    board.types = lambda: ["public.utf8-plain-text"]     # something is there, but no items
    assert mac.read_items() is None
    board.items = None
    assert mac.read_items() is None


@pytest.mark.parametrize("behavior,readable", [(0, True), (1, True), (2, True), (3, False)])
def test_the_real_layer_does_not_read_when_the_mac_always_denies_it(monkeypatch, board, behavior, readable):
    mac, _libs = real_layer(monkeypatch)
    board.accessBehavior = lambda: behavior
    assert (mac.read_items() is not None) is readable


def test_an_error_while_writing_the_text_gives_the_clipboard_back(monkeypatch, board):
    mac, libs = real_layer(monkeypatch, CGEventCreateKeyboardEvent=0x77)
    board.write_errors = 1
    with pytest.raises(dm.ClipboardFailed) as err:
        keyboard(mac).type(WORDS)
    assert WORDS not in str(err.value) and err.value.facts["restored"] == "yes"
    assert board.items[0].data["a"] == b"1"
    assert libs.named("CGEventPost") == []


def test_an_error_while_making_the_text_item_gives_the_clipboard_back(monkeypatch, board):
    mac, libs = real_layer(monkeypatch, CGEventCreateKeyboardEvent=0x77)
    Item.refuse = dm.TEXT_TYPE
    with pytest.raises(dm.ClipboardFailed) as err:
        keyboard(mac).type(WORDS)
    assert WORDS not in str(err.value)
    assert board.items[0].data["a"] == b"1"
    assert libs.named("CGEventPost") == []


def test_mic_silent_names_the_microphone_permission_and_the_program():
    assert keyboard(FakeMac()).mic_silent() == "Nothing heard: allow Microphone for python3.12"
