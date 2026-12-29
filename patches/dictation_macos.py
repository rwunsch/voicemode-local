"""Mac keys and writing for dictation (voicemode-local, 2026-12-29).

Hold the shortcut, speak, let go: the words are written at the cursor, pasted by default. The
interface is dictation_windows':

  register(hk) -> str        ask the Mac for the shortcut; "" or the reason it failed
  loop(on_press, on_release, step=None)  wait for the shortcut; blocks until stop()
  stop()                     end loop() from any thread, within about STEP_S
  unregister()               let go of the shortcut when loop() never ran
  Keyboard().held()          True while Shift, Ctrl, Option or Cmd is down
  Keyboard(insert=).type(text)  write text at the cursor by pasting (default) or typing;
                             OSError when it cannot; returns facts (no words) for the log
  Keyboard().cancel()        a typing in progress stops at the next piece (close/stop)
  Keyboard().blocked()       "" or why nothing can be written: Accessibility is not allowed
  permissions() -> list      the permissions that are missing, by the Mac's name for them

The shortcut is Carbon's RegisterEventHotKey, which reports both the press and the release and
needs no permission. It is no event tap: no other key reaches this process. Carbon delivers its
events on the main thread only, so register() and loop() refuse any other thread.

loop() calls step(seconds) again and again until stop(). A step handles the events that arrive
and returns after at most about that long; returning False ends the loop. The default step is
Carbon's (ReceiveNextEvent). The helper passes its box's step (dictation_box_macos.Box.step),
which runs AppKit's events instead and so hands the shortcut to the same handler. MAIN_THREAD tells
dictation.run() to call register() and loop() on its own (the main) thread.

Writing (ruling R-PASTE): save the clipboard, put the text on it, press Cmd+V, and after
RESTORE_WAIT_S put the old clipboard back unless something new was copied. The text carries the
markers of nspasteboard.org, which clipboard managers leave out of their history, and is kept off
the user's other devices (Universal Clipboard). A clipboard that cannot be read could not be put
back, so then nothing is pasted and the clipboard is left alone; the same when the user copies
something before Cmd+V. The Mac has no lock on the clipboard: a copy made in the instant between
the last look at the change count and our write is lost. VOICEMODE_DICTATE_INSERT=type posts the text
itself, at most PIECE_UNITS UTF-16 units per event, TYPE_PAUSE_S after each.

Both post events with CGEventPost. The Mac drops those without a word when the program is not
allowed under Accessibility, so dictation asks blocked() first.

Key codes are positions, not letters: a letter shortcut means the key where a US keyboard has that
letter, and the paste presses the US V key (right on QWERTY, QWERTZ and AZERTY, not on Dvorak).

The Mac's libraries are loaded only when a function needs them, so the module imports anywhere.
Nothing is logged here; the text and the clipboard's contents are never stored or put in an error.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time

try:
    from .hotkeys import Hotkey, shown
except ImportError:  # loaded as a plain module (tests, the helper)
    from hotkeys import Hotkey, shown

# Carbon's modifier masks (Events.h).
_MOD_FLAGS = {"cmd": 0x100, "shift": 0x200, "alt": 0x800, "ctrl": 0x1000}
# Virtual key codes (kVK_*, Events.h) of the keys hotkeys.py can name; a Mac has no F21-F24.
KEYCODES = {"space": 49, "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
            "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
            "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32,
            "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
            "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
            "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
            "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90}
HOTKEY_PRESSED, HOTKEY_RELEASED = 5, 6     # kEventHotKeyPressed, kEventHotKeyReleased
HOTKEY_EXISTS = -9878                      # eventHotKeyExistsErr
MAIN_THREAD = True       # dictation.run(): the shortcut (and the box) on the main thread
STEP_S = 0.2             # the longest wait for events before loop() looks at stop()

# CGEventFlags: the four modifiers. Caps Lock and Fn are left out, they may stay on.
FLAG_SHIFT, FLAG_CONTROL, FLAG_OPTION, FLAG_COMMAND = 0x20000, 0x40000, 0x80000, 0x100000
MODIFIER_FLAGS = FLAG_SHIFT | FLAG_CONTROL | FLAG_OPTION | FLAG_COMMAND

INSERT_METHODS = ("paste", "type")
PIECE_UNITS = 20         # CGEventKeyboardSetUnicodeString: more than this is cut off
TYPE_PAUSE_S = 0.04      # after each piece (Windows' value; not measured on a Mac)
RESTORE_WAIT_S = 0.3     # after Cmd+V, before the old clipboard is put back (Windows' value)
TEXT_TYPE = "public.utf8-plain-text"
# http://nspasteboard.org: clipboard managers do not record a clipboard that has these.
MARKERS = ("org.nspasteboard.TransientType", "org.nspasteboard.ConcealedType",
           "org.nspasteboard.AutoGeneratedType")

ACCESSIBILITY = "Accessibility"


class ClipboardFailed(OSError):
    """The Mac did not take the text on the clipboard."""


class ClipboardUnreadable(ClipboardFailed):
    """The clipboard could not be saved, so it was not touched. problem: (log code, message)."""
    problem = ("clipboard_unreadable", "Not written: the Mac did not let the clipboard be read. "
                                       "Set VOICEMODE_DICTATE_INSERT=type")


class ClipboardChanged(ClipboardFailed):
    """Something new was copied before Cmd+V: it stays, nothing was pasted."""
    problem = ("clipboard_changed", "Not written: the clipboard changed meanwhile")


# -- pure parts ---------------------------------------------------------------

def mods_for(hk: Hotkey) -> int:
    """RegisterEventHotKey's modifier mask for the shortcut."""
    flags = 0
    for name in hk.mods:
        flags |= _MOD_FLAGS[name]
    return flags


def code_for(key: str) -> int:
    """The virtual key code of a hotkeys key name; ValueError when a Mac has no such key."""
    if key not in KEYCODES:
        raise ValueError(f"'{key}' has no Mac key code")
    return KEYCODES[key]


def reason(hk: Hotkey, status: int) -> str:
    """Why the shortcut could not be had, in plain words, with Mac key names."""
    keys = "+".join(shown(hk, mac=True))
    if status == HOTKEY_EXISTS:
        return f"{keys} is used by another program"
    return f"{keys} could not be registered (error {status})"


def pieces(text: str) -> list:
    """text as lists of at most PIECE_UNITS UTF-16 code units; a surrogate pair stays whole."""
    out = []
    for char in text:
        raw = char.encode("utf-16-le")
        units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
        if not out or len(out[-1]) + len(units) > PIECE_UNITS:
            out.append([])
        out[-1] += units
    return out


def program_name(path: str) -> str:
    """The program as the Mac's permission list names it: the app around it, else the file."""
    for part in reversed(path.split("/")):
        if part.endswith(".app"):
            return part[:-len(".app")]
    return os.path.basename(path) or "this program"


# -- the Mac layer, loaded on first use; tests pass a fake with these methods --------------

class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_KEYBOARD_CLASS = int.from_bytes(b"keyb", "big")   # kEventClassKeyboard
_SIGNATURE = int.from_bytes(b"VMLd", "big")
_EXCLUSIVE = 1                # kEventHotKeyExclusive: a shortcut another program holds is refused
_TIMED_OUT = -9875            # eventLoopTimedOutErr
_HID_STATE = 1                # kCGEventSourceStateHIDSystemState: the keys really down
_HID_TAP = 0                  # kCGHIDEventTap, where CGEventPost puts an event in
_THIS_MAC_ONLY = 1            # NSPasteboardContentsCurrentHostOnly
_ALWAYS_DENY = 3              # NSPasteboardAccessBehaviorAlwaysDeny
_PATH_MAX = 4096              # PROC_PIDPATHINFO_MAXSIZE


class _Mac:
    def __init__(self):
        frameworks = "/System/Library/Frameworks/"
        carbon = ctypes.CDLL(frameworks + "Carbon.framework/Carbon")
        app = ctypes.CDLL(frameworks + "ApplicationServices.framework/ApplicationServices")
        cf = ctypes.CDLL(frameworks + "CoreFoundation.framework/CoreFoundation")
        system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        ref, out_ref = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        count, u32, status = ctypes.c_ulong, ctypes.c_uint32, ctypes.c_int32
        # OSStatus (*)(EventHandlerCallRef, EventRef, void *)
        self._handler_type = ctypes.CFUNCTYPE(status, ref, ref, ref)

        def declare(lib, name, restype, *argtypes):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = restype, list(argtypes)

        declare(carbon, "GetEventDispatcherTarget", ref)
        declare(carbon, "InstallEventHandler", status, ref, self._handler_type, count,
                ctypes.POINTER(_EventTypeSpec), ref, out_ref)
        declare(carbon, "RemoveEventHandler", status, ref)
        declare(carbon, "RegisterEventHotKey", status, u32, u32, _EventHotKeyID, ref, u32, out_ref)
        declare(carbon, "UnregisterEventHotKey", status, ref)
        declare(carbon, "GetEventKind", u32, ref)
        declare(carbon, "ReceiveNextEvent", status, count, ctypes.POINTER(_EventTypeSpec),
                ctypes.c_double, ctypes.c_ubyte, out_ref)
        declare(carbon, "SendEventToEventTarget", status, ref, ref)
        declare(carbon, "ReleaseEvent", None, ref)
        declare(app, "CGEventSourceFlagsState", ctypes.c_uint64, ctypes.c_int32)
        declare(app, "CGEventCreateKeyboardEvent", ref, ref, ctypes.c_uint16, ctypes.c_bool)
        declare(app, "CGEventKeyboardSetUnicodeString", None, ref, count, ctypes.POINTER(ctypes.c_uint16))
        declare(app, "CGEventSetFlags", None, ref, ctypes.c_uint64)
        declare(app, "CGEventPost", None, u32, ref)
        declare(app, "AXIsProcessTrusted", ctypes.c_ubyte)
        declare(cf, "CFRelease", None, ref)
        declare(system, "pthread_main_np", ctypes.c_int)
        declare(system, "proc_pidpath", ctypes.c_int, ctypes.c_int, ref, u32)
        self._carbon, self._app, self._cf, self._system = carbon, app, cf, system
        self._hotkey = self._handler_ref = self._handler = None

    # the shortcut
    def is_main_thread(self) -> bool:
        return bool(self._system.pthread_main_np())

    def register(self, code, mods, on_event) -> int:
        """0 when registered, else the OSStatus. on_event(kind) gets each press and release: this
        process has one shortcut, so the event's id is not looked at."""
        carbon = self._carbon

        def handle(_call, event, _data):
            on_event(carbon.GetEventKind(event))
            return 0
        self._handler = self._handler_type(handle)     # kept: Carbon holds only the address
        target = carbon.GetEventDispatcherTarget()
        kinds = (_EventTypeSpec * 2)((_KEYBOARD_CLASS, HOTKEY_PRESSED), (_KEYBOARD_CLASS, HOTKEY_RELEASED))
        ref = ctypes.c_void_p()
        status = carbon.InstallEventHandler(target, self._handler, 2, kinds, None, ctypes.byref(ref))
        if status:
            return status
        self._handler_ref = ref
        ref = ctypes.c_void_p()
        status = carbon.RegisterEventHotKey(code, mods, _EventHotKeyID(_SIGNATURE, 1), target,
                                            _EXCLUSIVE, ctypes.byref(ref))
        if status:
            self.unregister()
            return status
        self._hotkey = ref
        return 0

    def unregister(self) -> None:
        if self._hotkey is not None:
            self._carbon.UnregisterEventHotKey(self._hotkey)
        if self._handler_ref is not None:
            self._carbon.RemoveEventHandler(self._handler_ref)
        self._hotkey = self._handler_ref = None

    def next_event(self, seconds) -> bool:
        """Wait up to `seconds` for one event and handle it; False when the queue has failed."""
        event = ctypes.c_void_p()
        status = self._carbon.ReceiveNextEvent(0, None, seconds, True, ctypes.byref(event))
        if status:
            return status == _TIMED_OUT
        try:
            self._carbon.SendEventToEventTarget(event, self._carbon.GetEventDispatcherTarget())
        finally:
            self._carbon.ReleaseEvent(event)
        return True

    # the keyboard
    def flags(self) -> int:
        return self._app.CGEventSourceFlagsState(_HID_STATE)

    def _post(self, code, flags, units=()) -> bool:
        """The key down and up; False (nothing posted) when the Mac did not make both events."""
        app = self._app
        events = [app.CGEventCreateKeyboardEvent(None, code, down) for down in (True, False)]
        try:
            if not all(events):
                return False
            for event in events:
                app.CGEventSetFlags(event, flags)
                if units:
                    app.CGEventKeyboardSetUnicodeString(event, len(units), (ctypes.c_uint16 * len(units))(*units))
            for event in events:
                app.CGEventPost(_HID_TAP, event)
            return True
        finally:
            for event in events:
                if event:
                    self._cf.CFRelease(event)

    def post_text(self, units) -> bool:
        return self._post(0, 0, units)

    def post_key(self, code, flags) -> bool:
        return self._post(code, flags)

    # permissions
    def trusted(self) -> bool:
        return bool(self._app.AXIsProcessTrusted())

    def program_path(self) -> str:
        buf = ctypes.create_string_buffer(_PATH_MAX)
        size = self._system.proc_pidpath(os.getpid(), buf, _PATH_MAX)
        return os.fsdecode(buf.raw[:size]) if size > 0 else ""

    # the clipboard, through PyObjC: a list of items, each a list of (type name, bytes)
    def _pasteboard(self):
        from AppKit import NSPasteboard
        return NSPasteboard.generalPasteboard()

    def change_count(self) -> int:
        import objc
        with objc.autorelease_pool():
            return int(self._pasteboard().changeCount())

    def read_items(self):
        """Every item with every type's bytes (None for data that cannot be had); [] for an empty
        clipboard, None for one that cannot be read."""
        import objc
        with objc.autorelease_pool():      # the turn's thread has no pool of its own
            pasteboard = self._pasteboard()
            behavior = getattr(pasteboard, "accessBehavior", None)   # newer macOS only
            if behavior is not None and behavior() == _ALWAYS_DENY:
                return None
            items = pasteboard.pasteboardItems()
            if items is None or (not items and pasteboard.types()):
                return None
            found = []
            for item in items:
                formats = []
                for name in item.types():
                    data = item.dataForType_(name)
                    formats.append((str(name), None if data is None else bytes(data)))
                found.append(formats)
            return found

    def write_items(self, items) -> tuple:
        """Replace the clipboard with items, on this Mac only: (change count, taken). The count is
        the one that emptying it gave: any other means that another program wrote after us. Once
        the clipboard is emptied no error leaves here (its words could be in the message, and the
        caller must put the old clipboard back): taken is False."""
        import objc
        from AppKit import NSPasteboardItem
        from Foundation import NSData
        with objc.autorelease_pool():
            made, ok = [], True
            for formats in items:
                item = NSPasteboardItem.alloc().init()
                for name, data in formats:
                    try:
                        ok = bool(item.setData_forType_(NSData.dataWithBytes_length_(data, len(data)), name)) and ok
                    except Exception:  # noqa: BLE001 - the other formats still go
                        ok = False
                made.append(item)
            pasteboard = self._pasteboard()
            count = int(pasteboard.prepareForNewContentsWithOptions_(_THIS_MAC_ONLY))   # empties it too
            try:
                ok = (bool(pasteboard.writeObjects_(made)) if made else True) and ok
            except Exception:  # noqa: BLE001
                ok = False
            return count, ok


_mac = None
_lock = threading.Lock()


def _api(api=None):
    global _mac
    if api is not None:
        return api
    with _lock:
        if _mac is None:
            _mac = _Mac()
        return _mac


class _State:
    def __init__(self):
        self.api = None                    # set while a shortcut is registered
        self.on_event = lambda kind: None
        self.stopping = threading.Event()


_state = _State()


def _reset() -> None:
    """Forget the registration (tests)."""
    global _state
    _state = _State()


# -- the shortcut ---------------------------------------------------------------

def _main_thread_only(api, what) -> None:
    if not api.is_main_thread():
        raise RuntimeError(f"{what} must run on the main thread: Carbon delivers the shortcut there")


def register(hk: Hotkey, api=None) -> str:
    """Ask the Mac for the shortcut, on the main thread. "" when it is ours, else the reason."""
    api = _api(api)
    state = _state
    _main_thread_only(api, "register()")
    if state.api is not None:
        raise RuntimeError("a shortcut is already registered; unregister() first")
    try:
        code = code_for(hk.key)
    except ValueError:
        return f"{'+'.join(shown(hk, mac=True))} is not a key on a Mac"
    status = api.register(code, mods_for(hk), lambda kind: state.on_event(kind))
    if status:
        return reason(hk, status)
    state.api = api
    return ""


def unregister() -> None:
    """Let go of the shortcut, on the main thread; harmless when none is held."""
    if _state.api is not None:
        _state.api.unregister()
        _state.api = None


def loop(on_press, on_release, step=None) -> None:
    """Call on_press when the shortcut goes down and on_release when it comes up, until stop().
    Runs on the main thread and unregisters on the way out. step: see the module's text; the
    default is Carbon's. A stop() while the shortcut is held ends the loop without on_release;
    the caller closes the dictation itself."""
    state = _state
    api = state.api
    if api is None:
        raise RuntimeError("register() the shortcut before loop()")
    _main_thread_only(api, "loop()")
    step = step or api.next_event
    errors = []

    def on_event(kind):
        # Called from C, where an error cannot pass: it is kept, and raised by the loop below.
        if state.stopping.is_set() or errors:
            return
        try:
            if kind == HOTKEY_PRESSED:
                on_press()
            elif kind == HOTKEY_RELEASED:
                on_release()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    state.on_event = on_event
    try:
        while not state.stopping.is_set():
            going = step(STEP_S)
            if errors:
                raise errors[0]
            if going is False:
                return
    finally:
        unregister()


def stop() -> None:
    """End loop() from any thread, at its next look (STEP_S at most, when its step keeps to it).
    Before register() or loop(), loop() ends at once when it starts. Final for the process, as on
    Windows."""
    _state.stopping.set()


# -- permissions ------------------------------------------------------------------------

def permissions(api=None) -> list:
    """The permissions that are missing: ["Accessibility"] when writing is not allowed, else []."""
    return [] if _api(api).trusted() else [ACCESSIBILITY]


# -- writing: paste (default) or type --------------------------------------------------

class Keyboard:
    """What patches/dictation.py's Dictation needs: held(), type(text), cancel() and blocked().

    insert: "paste" (default, ruling R-PASTE) or "type". sleep: the waits; clock: monotonic
    seconds for save_s (tests pass fakes)."""

    def __init__(self, api=None, insert="paste", sleep=time.sleep, clock=time.monotonic):
        if insert not in INSERT_METHODS:
            raise ValueError(f"insert is paste or type, not {insert!r}")
        self._given = api
        self.insert = insert
        self._sleep = sleep
        self._clock = clock
        self._cancelled = threading.Event()

    @property
    def _a(self):
        return _api(self._given)

    def held(self) -> bool:
        """True while Shift, Ctrl, Option or Cmd is down: writing then would be a shortcut."""
        return bool(self._a.flags() & MODIFIER_FLAGS)

    def blocked(self) -> str:
        """"" or, when a permission is missing, the message that names it and this program."""
        missing = permissions(self._a)
        if not missing:
            return ""
        return f"Not written: allow {' and '.join(missing)} for {program_name(self._a.program_path())}"

    def mic_silent(self) -> str:
        """The message for a recording of zeros only: the Microphone permission and this program."""
        return f"Nothing heard: allow Microphone for {program_name(self._a.program_path())}"

    def cancel(self) -> None:
        """Stop a typing in progress at its next piece; final (the helper is closing). A paste is
        not cut short: its clipboard is still put back."""
        self._cancelled.set()

    def type(self, text: str) -> dict:
        """Write text at the cursor by this keyboard's method. Returns facts for the log (no
        words): insert, and for a paste restored (yes / partial / changed / failed), lost_formats,
        saved_bytes and save_s. OSError when the events cannot be made; ClipboardUnreadable,
        ClipboardChanged or ClipboardFailed when the clipboard cannot be used; none holds the
        text. The Mac does not say whether a program took the events."""
        if self.insert == "type":
            return self._type(text)
        return self._paste(text)

    def _type(self, text: str) -> dict:
        for units in pieces(text):
            if self._cancelled.is_set():
                return {"insert": "type", "stopped": True}
            if not self._a.post_text(units):
                raise OSError("the Mac did not make the key events")
            self._sleep(TYPE_PAUSE_S)
        return {"insert": "type"}

    @staticmethod
    def _marked(items) -> list:
        """items with the markers that are missing added to the first; an empty clipboard stays empty."""
        if not items:
            return []
        present = {name for name, _ in items[0]}
        return [items[0] + [(name, b"1") for name in MARKERS if name not in present]] + items[1:]

    def _give_back(self, saved, ours, whole) -> str:
        """The old clipboard back, only while the change count is still `ours`: "yes", "partial"
        (not `whole`: an item had no readable data), "changed" (something new was copied: left
        alone) or "failed"."""
        if self._a.change_count() != ours:
            return "changed"
        _count, taken = self._a.write_items(self._marked(saved))
        if not taken:
            return "failed"
        return "yes" if whole else "partial"

    def _paste(self, text: str) -> dict:
        api = self._a
        began = self._clock()
        before = api.change_count()
        items = api.read_items()
        if items is None:
            raise ClipboardUnreadable("the clipboard could not be read")
        saved, lost = [], 0
        for item in items:
            kept = [(name, data) for name, data in item if data is not None]
            lost += len(item) - len(kept)
            if kept:
                saved.append(kept)
        if items and not saved:
            raise ClipboardUnreadable("nothing on the clipboard could be read")
        whole = len(saved) == len(items)
        if api.change_count() != before:       # copied while the old one was being read
            raise ClipboardChanged("the clipboard changed before the text was put on it")
        ours, taken = api.write_items(self._marked([[(TEXT_TYPE, text.encode("utf-8"))]]))
        facts = {"insert": "paste", "restored": "", "lost_formats": lost,
                 "saved_bytes": sum(len(data) for item in saved for _, data in item),
                 "save_s": self._clock() - began}
        error = None
        if api.change_count() != ours:         # Cmd+V would paste what the user copied
            error = ClipboardChanged("the clipboard changed before the paste")
        elif not taken:
            error = ClipboardFailed("the Mac did not take the text on the clipboard")
        elif not api.post_key(KEYCODES["v"], FLAG_COMMAND):
            error = OSError("the Mac did not make the key events")
        if error is not None:
            facts["restored"] = self._give_back(saved, ours, whole)
            error.facts = facts
            raise error
        self._sleep(RESTORE_WAIT_S)
        facts["restored"] = self._give_back(saved, ours, whole)
        return facts
