"""Windows keys and writing for dictation (voicemode-local, 2026-12-04; paste 2026-12-15).

Hold the shortcut, speak, let go: the words are written at the cursor, pasted by default.

  register(hk) -> str        ask Windows for the shortcut; "" or the reason it failed
  loop(on_press, on_release) wait for the shortcut on the registering thread; blocks
  stop()                     end loop() from any thread (posts WM_QUIT to that thread)
  unregister()               let go of the shortcut when loop() never ran
  Keyboard().held()          True while Ctrl, Alt, Shift or a Win key is down
  Keyboard(insert=).type(text)  write text at the cursor by pasting (default) or typing;
                             OSError when Windows refuses; returns facts (no words) for the log
  Keyboard().cancel()        a typing in progress stops at the next character (close/stop)
  units(text)                the UTF-16 code units SendInput is given
  saveable(fmt)              whether a clipboard format's data can be saved and put back

How it works. RegisterHotKey tells us when the shortcut goes down; no key watching. It binds
the shortcut to the calling thread's message queue, so register() and loop() run on the same
thread. RegisterHotKey matches the modifier set exactly: a Ctrl+Alt+Space shortcut does not
fire for Ctrl+Alt+Shift+Space. MOD_NOREPEAT stops auto-repeat from sending it again while
held. The release is found by asking GetAsyncKeyState for the main key every 20 ms.

Writing (ruling R-PASTE, owner 2026-12-15). Typing with KEYEVENTF_UNICODE garbles text in the
Windows 11 Notepad unless each character is paced (owner's check, n=1 per row: no gap, 10 ms
and 20 ms lost or garbled letters; 30 ms and 50 ms clean), so the default is to paste:
  1. open the clipboard (another program may hold it: OPEN_TRIES tries OPEN_RETRY_S apart, then
     ClipboardBusy), save every format whose data is an HGLOBAL (saveable(); the others, GDI
     handles and data that cannot be read, are lost on the restore and only counted; when none of
     them can be saved it is left alone, ClipboardUnreadable), empty it,
     put the text as CF_UNICODETEXT plus the three markers that keep it out of clipboard history
     and the cloud clipboard (MARKERS), close it, note GetClipboardSequenceNumber;
  2. press Ctrl+V: VK_CONTROL down, V down, V up, VK_CONTROL up, in one SendInput call;
  3. wait RESTORE_WAIT_S, then put the saved formats back (with the markers, so the restore
     adds nothing to the history either), but only while the sequence number is still ours:
     anything copied meanwhile is left alone. An empty clipboard is restored as empty.
VOICEMODE_DICTATE_INSERT=type types instead: one SendInput call per character (KEYEVENTF_UNICODE,
a surrogate pair in one call), TYPE_PAUSE_S after each, so any character works on any layout.
Windows refuses input into a window of higher integrity (UIPI, an administrator window): type()
raises OSError then, and a paste puts the clipboard back first.

user32 is loaded only when a function needs it, so the module imports anywhere (the tests
run on Linux). Nothing is logged here; the text written and the clipboard's contents are never
stored or put in an error (the clipboard holds the words only between the paste's steps 1 and 3).
"""
from __future__ import annotations

import ctypes
import threading
import time

try:
    from .hotkeys import Hotkey, shown
except ImportError:  # loaded as a plain module (tests, the helper)
    from hotkeys import Hotkey, shown

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_MOD_FLAGS = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "shift": MOD_SHIFT, "cmd": MOD_WIN}
WM_QUIT, WM_HOTKEY = 0x0012, 0x0312
PM_NOREMOVE = 0
ERROR_HOTKEY_ALREADY_REGISTERED = 1409
INPUT_KEYBOARD, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 1, 0x2, 0x4
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
MODIFIER_KEYS = (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
HOTKEY_ID = 1
POLL_S = 0.02
VK_V = 0x56

INSERT_METHODS = ("paste", "type")
TYPE_PAUSE_S = 0.04      # after each typed character (owner's check: 30 and 50 ms were clean)
RESTORE_WAIT_S = 0.3     # after Ctrl+V, before the old clipboard is put back (the spike: enough)
OPEN_TRIES = 10          # OpenClipboard while another program holds it: this many tries ...
OPEN_RETRY_S = 0.02      # ... this far apart
GMEM_MOVEABLE = 0x2
CF_UNICODETEXT = 13
# Registered formats whose names Windows knows (Microsoft Learn, "Clipboard Formats", section
# "Cloud Clipboard and Clipboard History Formats",
# https://learn.microsoft.com/en-us/windows/win32/dataxchg/clipboard-formats, checked 2026-12-15):
#   ExcludeClipboardContentFromMonitorProcessing: any data; keeps all formats out of the history
#     and off the user's other devices.
#   CanIncludeInClipboardHistory: a serialized DWORD 0 keeps it out of the clipboard history.
#   CanUploadToCloudClipboard: a serialized DWORD 0 keeps it from syncing to other devices.
MARKERS = (("ExcludeClipboardContentFromMonitorProcessing", b"\0\0\0\0"),
           ("CanIncludeInClipboardHistory", b"\0\0\0\0"),
           ("CanUploadToCloudClipboard", b"\0\0\0\0"))
# Formats whose handle is not an HGLOBAL of plain bytes (winuser.h): CF_BITMAP, CF_METAFILEPICT
# (holds an HMETAFILE), CF_PALETTE, CF_ENHMETAFILE, CF_OWNERDISPLAY, CF_DSPBITMAP,
# CF_DSPMETAFILEPICT, CF_DSPENHMETAFILE; CF_PRIVATEFIRST..CF_PRIVATELAST, whose handle means
# what its program says; and CF_GDIOBJFIRST..CF_GDIOBJLAST, left out too (review M2) although
# Microsoft says they hold GlobalAlloc handles. Windows also offers a bitmap as CF_DIB
# (synthesized), which is saved.
_NOT_SAVEABLE = frozenset({2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E})
_PRIVATE = range(0x200, 0x400)   # CF_PRIVATEFIRST 0x200 .. CF_GDIOBJLAST 0x3FF


class ClipboardBusy(OSError):
    """Another program held the clipboard through every try."""


class ClipboardFailed(OSError):
    """Windows refused to empty the clipboard or to take the text or a marker."""


class ClipboardUnreadable(ClipboardFailed):
    """Nothing on the clipboard could be saved, so it was not touched. problem: (log code, message);
    the box shows a title on one line, so the message is short."""
    problem = ("clipboard_unreadable", "Not written: the clipboard cannot be saved")


# -- the INPUT structure (winuser.h); 40 bytes on 64-bit, 28 on 32-bit ----------

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32),
                ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_uint32), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _INPUT_UNION)]


# -- pure parts ---------------------------------------------------------------

def units(text: str) -> list:
    """The UTF-16 code units of text; a character outside the BMP is two (a surrogate pair)."""
    raw = text.encode("utf-16-le")
    return [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]


def saveable(fmt: int) -> bool:
    """True when the format's data is an HGLOBAL that can be copied and put back."""
    return fmt not in _NOT_SAVEABLE and fmt not in _PRIVATE


def _keys(steps) -> "ctypes.Array":
    """INPUT events for (virtual key, flags) pairs."""
    events = (INPUT * len(steps))()
    for event, (vk, flags) in zip(events, steps):
        event.type = INPUT_KEYBOARD
        event.ki.wVk, event.ki.wScan, event.ki.dwFlags = vk, 0, flags
    return events


def ctrl_v():
    """Ctrl+V as four events for one SendInput call."""
    return _keys([(VK_CONTROL, 0), (VK_V, 0), (VK_V, KEYEVENTF_KEYUP), (VK_CONTROL, KEYEVENTF_KEYUP)])


def vk_for(key: str) -> int:
    """The virtual-key code of a hotkeys key name: space, a-z, 0-9, f1-f24."""
    if key == "space":
        return 0x20
    if len(key) == 1 and key.isascii() and key.isalnum():
        return ord(key.upper())
    if key[:1] == "f" and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x6F + int(key[1:])
    raise ValueError(f"'{key}' has no Windows key code")


def mods_for(hk: Hotkey) -> int:
    """RegisterHotKey's modifier flags for the shortcut (cmd is the Win key), with MOD_NOREPEAT."""
    flags = MOD_NOREPEAT
    for name in hk.mods:
        flags |= _MOD_FLAGS[name]
    return flags


def reason(hk: Hotkey, code: int) -> str:
    """Why the shortcut could not be had, in plain words, with Windows key names."""
    keys = "+".join(shown(hk))
    if code == ERROR_HOTKEY_ALREADY_REGISTERED:
        return f"{keys} is used by another program"
    return f"{keys} could not be registered (error {code})"


# -- the Win32 layer, loaded on first use; tests pass a fake with these methods --

class _Win32:
    def __init__(self):
        from ctypes import wintypes as w
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.RegisterHotKey.argtypes = [w.HWND, ctypes.c_int, w.UINT, w.UINT]
        u.RegisterHotKey.restype = w.BOOL
        u.UnregisterHotKey.argtypes = [w.HWND, ctypes.c_int]
        u.UnregisterHotKey.restype = w.BOOL
        u.GetMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]
        u.GetMessageW.restype = ctypes.c_int  # -1 on error
        u.PeekMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
        u.PeekMessageW.restype = w.BOOL
        u.PostThreadMessageW.argtypes = [w.DWORD, w.UINT, w.WPARAM, w.LPARAM]
        u.PostThreadMessageW.restype = w.BOOL
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = w.UINT
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = w.DWORD
        # the clipboard
        u.OpenClipboard.argtypes = [w.HWND]
        u.OpenClipboard.restype = w.BOOL
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = w.BOOL
        u.EmptyClipboard.argtypes = []
        u.EmptyClipboard.restype = w.BOOL
        u.EnumClipboardFormats.argtypes = [w.UINT]
        u.EnumClipboardFormats.restype = w.UINT
        u.GetClipboardData.argtypes = [w.UINT]
        u.GetClipboardData.restype = w.HANDLE
        u.SetClipboardData.argtypes = [w.UINT, w.HANDLE]
        u.SetClipboardData.restype = w.HANDLE
        u.RegisterClipboardFormatW.argtypes = [w.LPCWSTR]
        u.RegisterClipboardFormatW.restype = w.UINT
        u.GetClipboardSequenceNumber.argtypes = []
        u.GetClipboardSequenceNumber.restype = w.DWORD
        k.GlobalAlloc.argtypes = [w.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = w.HGLOBAL
        k.GlobalLock.argtypes = [w.HGLOBAL]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [w.HGLOBAL]
        k.GlobalUnlock.restype = w.BOOL
        k.GlobalSize.argtypes = [w.HGLOBAL]
        k.GlobalSize.restype = ctypes.c_size_t
        k.GlobalFree.argtypes = [w.HGLOBAL]
        k.GlobalFree.restype = w.HGLOBAL
        self._u, self._k, self._msg = u, k, w.MSG

    def register(self, ident, mods, vk) -> int:
        """0 when registered, else the error code (never 0)."""
        if self._u.RegisterHotKey(None, ident, mods, vk):
            return 0
        return ctypes.get_last_error() or -1

    def unregister(self, ident) -> None:
        self._u.UnregisterHotKey(None, ident)

    def thread_id(self) -> int:
        return self._k.GetCurrentThreadId()

    def ensure_queue(self) -> None:
        """Make sure this thread has a message queue, so stop() can post to it at once."""
        msg = self._msg()
        self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

    def next_message(self):
        """The next message id for this thread; None on WM_QUIT or an error."""
        msg = self._msg()
        if self._u.GetMessageW(ctypes.byref(msg), None, 0, 0) in (0, -1):
            return None
        return msg.message

    def post_quit(self, tid) -> bool:
        return bool(self._u.PostThreadMessageW(tid, WM_QUIT, 0, 0))

    def key_down(self, vk) -> bool:
        return bool(self._u.GetAsyncKeyState(vk) & 0x8000)

    def send(self, inputs) -> int:
        return self._u.SendInput(len(inputs), inputs, ctypes.sizeof(INPUT))

    def last_error(self) -> int:
        return ctypes.get_last_error()

    # the clipboard: bytes in and out, handles stay in here
    def open_clipboard(self, owner) -> bool:
        return bool(self._u.OpenClipboard(owner))

    def close_clipboard(self) -> None:
        self._u.CloseClipboard()

    def empty_clipboard(self) -> bool:
        return bool(self._u.EmptyClipboard())

    def clipboard_formats(self) -> list:
        found, fmt = [], 0
        while True:
            fmt = self._u.EnumClipboardFormats(fmt)
            if not fmt:
                return found
            found.append(fmt)

    def read_format(self, fmt):
        """The format's bytes, or None when its data cannot be had as an HGLOBAL."""
        handle = self._u.GetClipboardData(fmt)
        if not handle:
            return None
        size = self._k.GlobalSize(handle)
        if not size:
            return None
        where = self._k.GlobalLock(handle)
        if not where:
            return None
        try:
            return ctypes.string_at(where, size)
        finally:
            self._k.GlobalUnlock(handle)

    def write_format(self, fmt, data) -> bool:
        """SetClipboardData with a moveable HGLOBAL copy of data; the system owns it after."""
        handle = self._k.GlobalAlloc(GMEM_MOVEABLE, max(len(data), 1))
        if not handle:
            return False
        where = self._k.GlobalLock(handle)
        if not where:
            self._k.GlobalFree(handle)
            return False
        ctypes.memmove(where, data, len(data))
        self._k.GlobalUnlock(handle)
        if not self._u.SetClipboardData(fmt, handle):
            self._k.GlobalFree(handle)
            return False
        return True

    def register_format(self, name) -> int:
        return self._u.RegisterClipboardFormatW(name)

    def clipboard_sequence(self) -> int:
        return self._u.GetClipboardSequenceNumber()


_win = None
_lock = threading.Lock()


def _api(api=None):
    global _win
    if api is not None:
        return api
    with _lock:
        if _win is None:
            _win = _Win32()
        return _win


class _State:
    def __init__(self):
        self.hk = None
        self.thread = None
        self.api = None
        self.stopping = threading.Event()


_state = _State()


def _reset() -> None:
    """Forget the registration (tests)."""
    global _state
    _state = _State()


# -- the shortcut ---------------------------------------------------------------

def register(hk: Hotkey, api=None) -> str:
    """Ask Windows for the shortcut on this thread. "" when it is ours, else the reason."""
    api = _api(api)
    if _state.hk is not None:
        raise RuntimeError("a shortcut is already registered; unregister() first")
    code = api.register(HOTKEY_ID, mods_for(hk), vk_for(hk.key))
    if code:
        return reason(hk, code)
    # The queue first, so a stop() that sees the thread id can post to it. The stop flag is
    # never cleared here: a stop() before or during register() must still end loop(), which
    # checks the flag before it waits. The api before the thread id: a stop() that sees the
    # thread id must also find the api to post with.
    api.ensure_queue()
    _state.api = api
    _state.hk = hk
    _state.thread = api.thread_id()
    return ""


def unregister() -> None:
    """Let go of the shortcut. Call on the registering thread; harmless when none is held."""
    if _state.hk is not None:
        _state.api.unregister(HOTKEY_ID)
        _state.hk = None


def loop(on_press, on_release, api=None, sleep=time.sleep) -> None:
    """Call on_press when the shortcut goes down and on_release when its key comes up, until
    stop(). Runs on the thread that called register(), and unregisters on the way out.
    A stop() while the shortcut is held ends the loop without on_release; the caller closes
    the dictation itself."""
    api = _api(api)
    hk = _state.hk
    if hk is None:
        raise RuntimeError("register() the shortcut before loop()")
    if api.thread_id() != _state.thread:
        raise RuntimeError("loop() must run on the thread that called register()")
    vk = vk_for(hk.key)
    try:
        while not _state.stopping.is_set():
            message = api.next_message()
            if message is None:
                return
            if message != WM_HOTKEY:
                continue
            on_press()
            while api.key_down(vk):
                if _state.stopping.is_set():
                    return
                sleep(POLL_S)
            on_release()
    finally:
        unregister()


def stop(api=None) -> None:
    """End loop() from any thread. Before or during register(), loop() ends at once when it
    starts. A stop is final for the process: a later loop() also ends at once (one run per
    process; tests start over with _reset()). The flag is set before the thread id is read, so
    either loop() sees the flag or this call sees the thread and posts WM_QUIT to it."""
    state = _state
    state.stopping.set()
    if state.thread is not None:
        (api or state.api).post_quit(state.thread)


# -- writing: paste (default) or type --------------------------------------------------

class Keyboard:
    """What patches/dictation.py's Dictation needs: held(), type(text) and cancel().

    insert: "paste" (default, ruling R-PASTE) or "type". owner: the window that owns the
    clipboard while the text is on it; the helper has no window of its own, so None.
    sleep: the waits; clock: monotonic seconds for save_s (tests pass fakes)."""

    def __init__(self, api=None, insert="paste", sleep=time.sleep, owner=None, clock=time.monotonic):
        if insert not in INSERT_METHODS:
            raise ValueError(f"insert is paste or type, not {insert!r}")
        self._given = api
        self.insert = insert
        self._sleep = sleep
        self._owner = owner
        self._clock = clock
        self._cancelled = threading.Event()

    @property
    def _a(self):
        return _api(self._given)

    def held(self) -> bool:
        """True while Ctrl, Alt, Shift or a Win key is down: typing then would be a shortcut."""
        return any(self._a.key_down(vk) for vk in MODIFIER_KEYS)

    def cancel(self) -> None:
        """Stop a typing in progress at its next character; final (the helper is closing). A
        paste is one Ctrl+V and is not cut short: its clipboard is still put back."""
        self._cancelled.set()

    def type(self, text: str) -> dict:
        """Write text at the cursor by this keyboard's method. Returns facts for the log (no
        words): insert, and for a paste restored (yes / changed / busy / failed), lost_formats,
        saved_bytes (the clipboard's size, read in full at every paste) and save_s (how long
        saving and setting it took; review I1: measured before any cap).
        Raises OSError (the Windows error code) when Windows takes fewer events than sent, for
        example while an administrator window has the focus; ClipboardBusy / ClipboardFailed
        when the clipboard cannot be had. Errors never hold the text."""
        if self.insert == "type":
            return self._type(text)
        return self._paste(text)

    # -- type --------------------------------------------------------------------------------

    def _type(self, text: str) -> dict:
        """One SendInput call per character, TYPE_PAUSE_S after each. What was typed before a
        refusal or a cancel stays typed."""
        api = self._a
        for char in text:
            if self._cancelled.is_set():
                return {"insert": "type", "stopped": True}
            codes = units(char)   # two for a surrogate pair: sent in one call, never split
            events = (INPUT * (2 * len(codes)))()
            steps = [(unit, flags) for unit in codes
                     for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
            for event, (unit, flags) in zip(events, steps):
                event.type = INPUT_KEYBOARD
                event.ki.wVk, event.ki.wScan, event.ki.dwFlags = 0, unit, flags
            if api.send(events) != len(events):
                code = api.last_error()
                raise OSError(code, f"Windows refused the typing (error {code})")
            self._sleep(TYPE_PAUSE_S)
        return {"insert": "type"}

    # -- paste -------------------------------------------------------------------------------

    def _open(self, api) -> None:
        """OpenClipboard, tried OPEN_TRIES times OPEN_RETRY_S apart; ClipboardBusy after."""
        for attempt in range(OPEN_TRIES):
            if api.open_clipboard(self._owner):
                return
            if attempt < OPEN_TRIES - 1:
                self._sleep(OPEN_RETRY_S)
        code = api.last_error()
        raise ClipboardBusy(code, f"another program holds the clipboard (error {code})")

    def _put(self, api, formats) -> bool:
        """With the clipboard open and empty: each (format, bytes), then the markers that are
        missing; True when Windows took every one. Nothing at all for an empty list."""
        if not formats:
            return True
        ok = True
        present = {fmt for fmt, _ in formats}
        for fmt, data in formats:
            ok = api.write_format(fmt, data) and ok
        for name, data in MARKERS:
            fmt = api.register_format(name)
            if not fmt:
                ok = False
            elif fmt not in present:
                ok = api.write_format(fmt, data) and ok
        return ok

    def take(self, text: str):
        """Steps 1 of the paste: (saved formats, lost count, our sequence number). The
        clipboard then holds the text and the markers. On a refusal the saved formats are put
        back at once and ClipboardFailed is raised; ClipboardUnreadable, the clipboard untouched,
        when it holds something and none of it can be saved."""
        api = self._a
        self._open(api)
        try:
            saved, lost = [], 0
            for fmt in api.clipboard_formats():
                data = api.read_format(fmt) if saveable(fmt) else None
                if data is None:
                    lost += 1
                else:
                    saved.append((fmt, data))
            if lost and not saved:
                raise ClipboardUnreadable("nothing on the clipboard could be saved")
            if not api.empty_clipboard():
                code = api.last_error()
                raise ClipboardFailed(code, f"Windows would not empty the clipboard (error {code})")
            if not self._put(api, [(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))]):
                code = api.last_error()
                api.empty_clipboard()
                self._put(api, saved)
                raise ClipboardFailed(code, f"Windows would not take the text (error {code})")
        finally:
            api.close_clipboard()
        return saved, lost, api.clipboard_sequence()

    def give_back(self, saved, ours) -> str:
        """Step 3: the saved formats back, only while the sequence number is still `ours`.
        "yes", "changed" (something new was copied: left alone), "busy" or "failed"."""
        api = self._a
        if api.clipboard_sequence() != ours:
            return "changed"
        try:
            self._open(api)
        except ClipboardBusy:
            return "busy"
        try:
            if api.clipboard_sequence() != ours:   # copied between the look and the open
                return "changed"
            if not api.empty_clipboard():
                return "failed"
            return "yes" if self._put(api, saved) else "failed"
        finally:
            api.close_clipboard()

    def _paste(self, text: str) -> dict:
        api = self._a
        began = self._clock()
        saved, lost, ours = self.take(text)
        facts = {"insert": "paste", "restored": "", "lost_formats": lost,
                 "saved_bytes": sum(len(data) for _, data in saved), "save_s": self._clock() - began}
        events = ctrl_v()
        sent = api.send(events)
        if sent != len(events):
            code = api.last_error()
            if sent:   # Ctrl (and V) went down: let go of them, or Ctrl stays held
                api.send(_keys([(VK_V, KEYEVENTF_KEYUP), (VK_CONTROL, KEYEVENTF_KEYUP)]))
            if sent >= 2:   # V went down: the app may be pasting now (review M4)
                self._sleep(RESTORE_WAIT_S)
            facts["restored"] = self.give_back(saved, ours)
            error = OSError(code, f"Windows refused the paste (error {code})")
            error.facts = facts
            raise error
        self._sleep(RESTORE_WAIT_S)
        facts["restored"] = self.give_back(saved, ours)
        return facts
