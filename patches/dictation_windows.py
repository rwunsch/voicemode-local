"""Windows keys and typing for dictation (voicemode-local, 2026-12-04).

Hold the shortcut, speak, let go: the words are typed at the cursor.

  register(hk) -> str        ask Windows for the shortcut; "" or the reason it failed
  loop(on_press, on_release) wait for the shortcut on the registering thread; blocks
  stop()                     end loop() from any thread (posts WM_QUIT to that thread)
  unregister()               let go of the shortcut when loop() never ran
  Keyboard().held()          True while Ctrl, Alt, Shift or a Win key is down
  Keyboard().type(text)      type text at the cursor; OSError when Windows refuses
  units(text)                the UTF-16 code units SendInput is given

How it works. RegisterHotKey tells us when the shortcut goes down; no key watching. It binds
the shortcut to the calling thread's message queue, so register() and loop() run on the same
thread. RegisterHotKey matches the modifier set exactly: a Ctrl+Alt+Space shortcut does not
fire for Ctrl+Alt+Shift+Space. MOD_NOREPEAT stops auto-repeat from sending it again while
held. The release is found by asking GetAsyncKeyState for the main key every 20 ms. Text is
typed with SendInput and KEYEVENTF_UNICODE, one down and up pair per UTF-16 unit, so any
character works on any keyboard layout. Windows refuses typing into a window of higher
integrity (UIPI, an administrator window); type() raises OSError then.

user32 is loaded only when a function needs it, so the module imports anywhere (the tests
run on Linux). Nothing is logged here; the text typed is never stored.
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


# -- typing -----------------------------------------------------------------------

class Keyboard:
    """What patches/dictation.py's Dictation needs: held() and type(text)."""

    def __init__(self, api=None):
        self._given = api

    @property
    def _a(self):
        return _api(self._given)

    def held(self) -> bool:
        """True while Ctrl, Alt, Shift or a Win key is down: typing then would be a shortcut."""
        return any(self._a.key_down(vk) for vk in MODIFIER_KEYS)

    def type(self, text: str) -> None:
        """Type text at the cursor. Raises OSError (the Windows error code) when Windows takes
        fewer events than sent, for example while an administrator window has the focus.
        What was typed before the refusal stays typed."""
        api = self._a
        for char in text:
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
