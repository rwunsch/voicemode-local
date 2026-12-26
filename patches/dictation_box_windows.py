"""The dictation helper's own word box on Windows (dictation standalone, Task 5, 2026-12-15).

A plain Win32 window drawn with GDI through ctypes, inside the helper process, so the words show
when no pill runs and never leave the process. It is the pill box's look (B) without WebView2:

  view(status) -> {"show", "title", "text"}   what to show for a Dictation.status(); pure
  Box()                                       the window, on its own thread and message loop
  Box.update(view)                            show, change or hide; returns at once
  Box.close()                                 destroy the window; the thread ends within 1 s

The window never takes the focus and lets clicks through: WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
(not in Alt+Tab or the taskbar) | WS_EX_TRANSPARENT | WS_EX_LAYERED (opaque, layered only for the
click-through) | WS_EX_TOPMOST, shown with SW_SHOWNOACTIVATE, moved with SWP_NOACTIVATE, and it
answers WM_MOUSEACTIVATE with MA_NOACTIVATE and WM_NCHITTEST with HTTRANSPARENT.

Where: bottom centre of the work area of the monitor with the foreground window, 640 logical px
wide, as high as its words need (BOX_MIN_H..BOX_MAX_H), 24 px above the bottom. The thread is
per-monitor DPI aware (V2): sizes and fonts scale with that monitor's DPI. The monitor, DPI and
colours (light or dark, AppsUseLightTheme) are read each time the box comes up; while shown it
stays where it is, as the pill's box does.

The window text (SetWindowTextW) is the title only ("Listening", "Writing" or the problem), never
the words. Log lines say shown / hidden and error type names, never words.

user32, gdi32 and shcore are loaded only when a Box is made, so the module imports anywhere (the
tests run its logic on Linux with a fake Win32 layer).
"""
from __future__ import annotations

import ctypes
import logging
import threading

log = logging.getLogger("voice_mode.dictation")

TEXT_CHARS = 230            # the newest words shown, as the pill's dictation view
TITLES = {"listening": "Listening", "writing": "Writing"}

WS_POPUP = 0x80000000
WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT = 0x08000000, 0x00000080, 0x00000020
WS_EX_LAYERED, WS_EX_TOPMOST = 0x00080000, 0x00000008
EX_STYLE = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
WM_DESTROY, WM_CLOSE, WM_PAINT, WM_ERASEBKGND = 0x0002, 0x0010, 0x000F, 0x0014
WM_NCHITTEST, WM_MOUSEACTIVATE = 0x0084, 0x0021
WM_APP_UPDATE = 0x8000 + 1  # WM_APP + 1: a new view is waiting
HTTRANSPARENT, MA_NOACTIVATE = -1, 3

BOX_W, BOX_MIN_H, BOX_MAX_H, BOX_MARGIN = 640, 40, 240, 24   # logical px, as pill-windows.ps1
PAD_X, PAD_Y, GAP, RADIUS = 18, 12, 2, 16                    # as pill.css's dictation view
TITLE_PX, TEXT_PX = 13, 15
READY_S = 2.0               # Box() waits this long for its window
CLOSE_S = 1.0               # close() waits this long for the thread


def rgb(hex_colour: str) -> int:
    """'#rrggbb' as a Win32 COLORREF (0x00BBGGRR)."""
    v = hex_colour.lstrip("#")
    r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    return r | (g << 8) | (b << 16)


# The pill's colours (ui/pill/pill.css: --bg, --line, --t, --listen, --interrupt).
COLOURS = {
    "light": {"bg": rgb("#ffffff"), "line": rgb("#d0d5dd"), "text": rgb("#101828"),
              "listen": rgb("#0f766e"), "problem": rgb("#b45309")},
    "dark": {"bg": rgb("#172033"), "line": rgb("#334155"), "text": rgb("#f1f5f9"),
             "listen": rgb("#5eead4"), "problem": rgb("#fbbf24")},
}

HIDDEN = {"show": False, "title": "", "text": ""}


def view(status) -> dict:
    """What the box shows for a Dictation.status(): "Listening" or "Writing" with the last
    TEXT_CHARS characters of the words, or the problem message as the title with no words.
    Idle, done (the words are typed), a lasting helper problem and anything unexpected: hidden."""
    if not isinstance(status, dict):
        return dict(HIDDEN)
    state = status.get("state")
    if state in TITLES:
        text = status.get("text")
        text = text[-TEXT_CHARS:] if isinstance(text, str) else ""
        return {"show": True, "title": TITLES[state], "text": text}
    message = status.get("message")
    if state == "problem" and status.get("lasting") is not True and isinstance(message, str) and message:
        return {"show": True, "title": message, "text": ""}
    return dict(HIDDEN)


def accent(v: dict, colours: dict) -> int:
    """The title's colour: the listen colour for Listening and Writing, amber for a problem."""
    return colours["listen"] if v.get("title") in TITLES.values() else colours["problem"]


def scale(px: int, dpi: int) -> int:
    """Logical px at a monitor's DPI (96 = 100 %), rounded as MulDiv rounds."""
    return (px * dpi + 48) // 96


def place(work, dpi: int, content_h: int):
    """(x, y, w, h) of the box in a work area (left, top, right, bottom), physical px."""
    left, top, right, bottom = work
    w = min(scale(BOX_W, dpi), right - left)
    h = max(scale(BOX_MIN_H, dpi), min(scale(BOX_MAX_H, dpi), content_h))
    x = left + (right - left - w) // 2
    y = bottom - h - scale(BOX_MARGIN, dpi)
    return x, y, w, h


def dark_from(apps_use_light_theme) -> bool:
    """Windows' AppsUseLightTheme: 0 = dark; missing = light (the Windows default)."""
    return apps_use_light_theme == 0


def _apps_use_light_theme():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0]
    except OSError:
        return None


# -- the Win32 layer, loaded when a Box is made; tests pass a fake with these methods --

class _Win32Box:
    """user32 / gdi32 / shcore for one box window. Every call but post() runs on the box thread."""

    _class_lock = threading.Lock()
    _class_name = "VoicemodeDictationBox"
    _registered = False
    _handlers: dict = {}
    _wndproc = None

    def __init__(self):
        from ctypes import wintypes as w
        self._w = w
        u = ctypes.WinDLL("user32", use_last_error=True)
        g = ctypes.WinDLL("gdi32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", self.WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HANDLE),
                        ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                        ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON)]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [("hdc", w.HDC), ("fErase", w.BOOL), ("rcPaint", w.RECT),
                        ("fRestore", w.BOOL), ("fIncUpdate", w.BOOL), ("rgbReserved", ctypes.c_byte * 32)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT),
                        ("dwFlags", w.DWORD)]

        self.WNDCLASSEXW, self.PAINTSTRUCT, self.MONITORINFO = WNDCLASSEXW, PAINTSTRUCT, MONITORINFO
        sig = {
            (u, "RegisterClassExW"): ([ctypes.POINTER(WNDCLASSEXW)], w.ATOM),
            (u, "CreateWindowExW"): ([w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE,
                                      w.LPVOID], w.HWND),
            (u, "DefWindowProcW"): ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], LRESULT),
            (u, "DestroyWindow"): ([w.HWND], w.BOOL),
            (u, "PostMessageW"): ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], w.BOOL),
            (u, "PostQuitMessage"): ([ctypes.c_int], None),
            (u, "GetMessageW"): ([ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT], ctypes.c_int),
            (u, "TranslateMessage"): ([ctypes.POINTER(w.MSG)], w.BOOL),
            (u, "DispatchMessageW"): ([ctypes.POINTER(w.MSG)], LRESULT),
            (u, "SetWindowTextW"): ([w.HWND, w.LPCWSTR], w.BOOL),
            (u, "ShowWindow"): ([w.HWND, ctypes.c_int], w.BOOL),
            (u, "SetWindowPos"): ([w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, w.UINT], w.BOOL),
            (u, "SetWindowRgn"): ([w.HWND, w.HRGN, w.BOOL], ctypes.c_int),
            (u, "SetLayeredWindowAttributes"): ([w.HWND, w.COLORREF, w.BYTE, w.DWORD], w.BOOL),
            (u, "InvalidateRect"): ([w.HWND, ctypes.c_void_p, w.BOOL], w.BOOL),
            (u, "GetForegroundWindow"): ([], w.HWND),
            (u, "MonitorFromWindow"): ([w.HWND, w.DWORD], w.HMONITOR),
            (u, "MonitorFromPoint"): ([w.POINT, w.DWORD], w.HMONITOR),
            (u, "GetMonitorInfoW"): ([w.HMONITOR, ctypes.POINTER(MONITORINFO)], w.BOOL),
            (u, "BeginPaint"): ([w.HWND, ctypes.POINTER(PAINTSTRUCT)], w.HDC),
            (u, "EndPaint"): ([w.HWND, ctypes.POINTER(PAINTSTRUCT)], w.BOOL),
            (u, "GetClientRect"): ([w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
            (u, "GetDC"): ([w.HWND], w.HDC),
            (u, "ReleaseDC"): ([w.HWND, w.HDC], ctypes.c_int),
            (u, "DrawTextW"): ([w.HDC, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.RECT), w.UINT], ctypes.c_int),
            (g, "CreateSolidBrush"): ([w.COLORREF], w.HBRUSH),
            (g, "CreatePen"): ([ctypes.c_int, ctypes.c_int, w.COLORREF], w.HPEN),
            (g, "CreateFontW"): ([ctypes.c_int] * 5 + [w.DWORD] * 8 + [w.LPCWSTR], w.HFONT),
            (g, "CreateRoundRectRgn"): ([ctypes.c_int] * 6, w.HRGN),
            (g, "SelectObject"): ([w.HDC, w.HGDIOBJ], w.HGDIOBJ),
            (g, "DeleteObject"): ([w.HGDIOBJ], w.BOOL),
            (g, "RoundRect"): ([w.HDC] + [ctypes.c_int] * 6, w.BOOL),
            (g, "SetBkMode"): ([w.HDC, ctypes.c_int], ctypes.c_int),
            (g, "SetTextColor"): ([w.HDC, w.COLORREF], w.COLORREF),
            (k, "GetModuleHandleW"): ([w.LPCWSTR], w.HMODULE),
        }
        for (dll, name), (args, res) in sig.items():
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = args, res
        self._u, self._g, self._k = u, g, k
        try:
            self._shcore = ctypes.WinDLL("shcore")
            self._shcore.GetDpiForMonitor.argtypes = [w.HMONITOR, ctypes.c_int,
                                                      ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT)]
            self._shcore.GetDpiForMonitor.restype = ctypes.c_long
        except (OSError, AttributeError):
            self._shcore = None
        self._fonts = {}

    # -- the thread and the window --

    def setup_thread(self) -> None:
        """Per-monitor DPI aware (V2) for windows made on this thread; older Windows: as it is."""
        try:
            fn = self._u.SetThreadDpiAwarenessContext
            fn.argtypes, fn.restype = [ctypes.c_void_p], ctypes.c_void_p
            fn(ctypes.c_void_p(-4))   # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        except AttributeError:
            pass

    def _ensure_class(self, hinst) -> None:
        cls = type(self)
        with cls._class_lock:
            if cls._registered:
                return

            def wndproc(hwnd, msg, wparam, lparam):
                handler = cls._handlers.get(hwnd)
                if handler is not None:
                    try:
                        got = handler(hwnd, msg, wparam, lparam)
                    except Exception as exc:  # noqa: BLE001 - never raise through Windows
                        log.warning("dictation box: message failed: %s", type(exc).__name__)
                        got = None
                    if got is not None:
                        return got
                return self._u.DefWindowProcW(hwnd, msg, wparam, lparam)

            cls._wndproc = self.WNDPROC(wndproc)   # kept for the life of the process
            wc = self.WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(self.WNDCLASSEXW)
            wc.lpfnWndProc = cls._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = cls._class_name
            if not self._u.RegisterClassExW(ctypes.byref(wc)):
                code = ctypes.get_last_error()
                if code != 1410:   # ERROR_CLASS_ALREADY_EXISTS
                    raise OSError(code, "RegisterClassExW failed")
            cls._registered = True

    def create(self, ex_style, title, handler):
        hinst = self._k.GetModuleHandleW(None)
        self._ensure_class(hinst)
        hwnd = self._u.CreateWindowExW(ex_style, self._class_name, title, WS_POPUP,
                                       0, 0, 1, 1, None, None, hinst, None)
        if not hwnd:
            code = ctypes.get_last_error()
            raise OSError(code, "CreateWindowExW failed")
        type(self)._handlers[hwnd] = handler
        self._u.SetLayeredWindowAttributes(hwnd, 0, 255, 2)   # LWA_ALPHA, opaque
        return hwnd

    def post(self, hwnd, msg) -> bool:
        return bool(self._u.PostMessageW(hwnd, msg, 0, 0))

    def next_message(self) -> bool:
        msg = self._w.MSG()
        if self._u.GetMessageW(ctypes.byref(msg), None, 0, 0) in (0, -1):
            return False
        self._u.TranslateMessage(ctypes.byref(msg))
        self._u.DispatchMessageW(ctypes.byref(msg))
        return True

    def destroy(self, hwnd) -> None:
        self._u.DestroyWindow(hwnd)

    def quit(self) -> None:
        for f in self._fonts.values():
            self._g.DeleteObject(f)
        self._fonts.clear()
        self._u.PostQuitMessage(0)

    def forget(self, hwnd) -> None:
        type(self)._handlers.pop(hwnd, None)

    def set_text(self, hwnd, text) -> None:
        self._u.SetWindowTextW(hwnd, text)

    def show(self, hwnd, cmd) -> None:
        self._u.ShowWindow(hwnd, cmd)

    def move(self, hwnd, x, y, w, h) -> None:
        # HWND_TOPMOST, SWP_NOACTIVATE
        self._u.SetWindowPos(hwnd, self._w.HWND(-1), x, y, w, h, 0x0010)
        r = scale(RADIUS, self._dpi_of(hwnd))
        rgn = self._g.CreateRoundRectRgn(0, 0, w + 1, h + 1, r, r)
        if rgn and not self._u.SetWindowRgn(hwnd, rgn, True):   # on success Windows owns it
            self._g.DeleteObject(rgn)

    def invalidate(self, hwnd) -> None:
        self._u.InvalidateRect(hwnd, None, True)

    # -- where and how --

    def work_area(self):
        """The work area of the monitor with the foreground window (else the primary), its DPI."""
        fg = self._u.GetForegroundWindow()
        mon = (self._u.MonitorFromWindow(fg, 2) if fg            # MONITOR_DEFAULTTONEAREST
               else self._u.MonitorFromPoint(self._w.POINT(0, 0), 1))   # MONITOR_DEFAULTTOPRIMARY
        info = self.MONITORINFO()
        info.cbSize = ctypes.sizeof(self.MONITORINFO)
        if not mon or not self._u.GetMonitorInfoW(mon, ctypes.byref(info)):
            raise OSError(ctypes.get_last_error(), "GetMonitorInfoW failed")
        r = info.rcWork
        dpi = 96
        if self._shcore is not None:
            x, y = self._w.UINT(), self._w.UINT()
            if self._shcore.GetDpiForMonitor(mon, 0, ctypes.byref(x), ctypes.byref(y)) == 0 and x.value:
                dpi = x.value
        self._dpi = dpi
        return (r.left, r.top, r.right, r.bottom), dpi

    def _dpi_of(self, hwnd) -> int:
        return getattr(self, "_dpi", 96)

    def dark(self) -> bool:
        return dark_from(_apps_use_light_theme())

    def _font(self, px, weight, dpi):
        key = (px, weight, dpi)
        if key not in self._fonts:
            # height < 0: the character height; CLEARTYPE_QUALITY (5); DEFAULT_CHARSET (1)
            self._fonts[key] = self._g.CreateFontW(-scale(px, dpi), 0, 0, 0, weight, 0, 0, 0,
                                                   1, 0, 0, 5, 0, "Segoe UI")
        return self._fonts[key]

    def _layout(self, hdc, v, dpi, width):
        """The title's and the words' rectangles inside a box `width` px wide; the box height."""
        w = self._w
        flags_title = 0x20 | 0x800 | 0x8000 | 0x400   # SINGLELINE NOPREFIX END_ELLIPSIS CALCRECT
        flags_text = 0x10 | 0x800 | 0x2000 | 0x400    # WORDBREAK NOPREFIX EDITCONTROL CALCRECT
        left, inner = scale(PAD_X, dpi), width - 2 * scale(PAD_X, dpi)
        top = scale(PAD_Y, dpi)
        self._g.SelectObject(hdc, self._font(TITLE_PX, 600, dpi))
        rt = w.RECT(left, top, left + inner, top)
        self._u.DrawTextW(hdc, v["title"] or " ", -1, ctypes.byref(rt), flags_title)
        rt.right = left + inner
        bottom = rt.bottom
        rx = None
        if v["text"]:
            self._g.SelectObject(hdc, self._font(TEXT_PX, 400, dpi))
            y = rt.bottom + scale(GAP, dpi)
            rx = w.RECT(left, y, left + inner, y)
            self._u.DrawTextW(hdc, v["text"], -1, ctypes.byref(rx), flags_text)
            rx.right = left + inner
            bottom = rx.bottom
        return rt, rx, bottom + scale(PAD_Y, dpi)

    def measure(self, hwnd, v, dpi, width) -> int:
        hdc = self._u.GetDC(hwnd)
        try:
            old = self._g.SelectObject(hdc, self._font(TITLE_PX, 600, dpi))
            _rt, _rx, h = self._layout(hdc, v, dpi, width)
            self._g.SelectObject(hdc, old)
            return h
        finally:
            self._u.ReleaseDC(hwnd, hdc)

    def paint(self, hwnd, v, colours, dpi) -> None:
        ps = self.PAINTSTRUCT()
        hdc = self._u.BeginPaint(hwnd, ctypes.byref(ps))
        if not hdc:
            return
        try:
            rc = self._w.RECT()
            self._u.GetClientRect(hwnd, ctypes.byref(rc))
            brush = self._g.CreateSolidBrush(colours["bg"])
            pen = self._g.CreatePen(0, max(1, scale(1, dpi)), colours["line"])   # PS_SOLID
            old_b, old_p = self._g.SelectObject(hdc, brush), self._g.SelectObject(hdc, pen)
            old_f = self._g.SelectObject(hdc, self._font(TITLE_PX, 600, dpi))
            r = scale(RADIUS, dpi)
            self._g.RoundRect(hdc, 0, 0, rc.right, rc.bottom, r, r)
            if v and v.get("show"):
                self._g.SetBkMode(hdc, 1)   # TRANSPARENT
                rt, rx, _h = self._layout(hdc, v, dpi, rc.right)
                self._g.SelectObject(hdc, self._font(TITLE_PX, 600, dpi))
                self._g.SetTextColor(hdc, accent(v, colours))
                self._u.DrawTextW(hdc, v["title"], -1, ctypes.byref(rt), 0x20 | 0x800 | 0x8000)
                if rx is not None:
                    self._g.SelectObject(hdc, self._font(TEXT_PX, 400, dpi))
                    self._g.SetTextColor(hdc, colours["text"])
                    self._u.DrawTextW(hdc, v["text"], -1, ctypes.byref(rx), 0x10 | 0x800 | 0x2000)
            self._g.SelectObject(hdc, old_f)
            self._g.SelectObject(hdc, old_b)
            self._g.SelectObject(hdc, old_p)
            self._g.DeleteObject(brush)
            self._g.DeleteObject(pen)
        finally:
            self._u.EndPaint(hwnd, ctypes.byref(ps))


# -- the box ----------------------------------------------------------------------------

class Box:
    """The word box: its own thread and message loop. update() and close() from any thread."""

    def __init__(self, api=None):
        self._api = api if api is not None else _Win32Box()
        self._lock = threading.Lock()
        self._pending = None
        self._hwnd = None
        self._closing = False
        self._error = None
        self._visible = False
        self._shown = dict(HIDDEN)
        self._colours = COLOURS["light"]
        self._work, self._dpi = (0, 0, 0, 0), 96
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="dictation-box", daemon=True)
        self._thread.start()
        if not self._ready.wait(READY_S):
            with self._lock:   # a window that comes up later destroys itself (_loop)
                self._closing = True
            raise TimeoutError("the dictation box window did not come up")
        if self._error is not None:
            raise self._error

    def update(self, v: dict) -> None:
        """Show, change or hide the box. Returns at once; the box thread draws."""
        with self._lock:
            if self._closing or self._hwnd is None:
                return
            busy = self._pending is not None
            self._pending = dict(v)
            hwnd = self._hwnd
        if not busy:   # one message carries the newest view, however many updates came first
            if not self._api.post(hwnd, WM_APP_UPDATE):
                with self._lock:   # nothing will take it: the next update must post again
                    self._pending = None
                log.warning("dictation box: post_failed")

    def close(self) -> None:
        with self._lock:
            already, self._closing = self._closing, True
            hwnd = self._hwnd
        if not already and hwnd is not None:
            self._api.post(hwnd, WM_CLOSE)
        self._thread.join(CLOSE_S)

    # -- the box thread --

    def _loop(self) -> None:
        try:
            self._api.setup_thread()
            hwnd = self._api.create(EX_STYLE, "", self._handle)
        except Exception as exc:  # noqa: BLE001 - raised to Box()'s caller
            self._error = exc if isinstance(exc, OSError) else OSError(type(exc).__name__)
            self._ready.set()
            return
        with self._lock:
            self._hwnd = hwnd
            late = self._closing
        if late:   # Box() gave up waiting: no orphan window
            self._api.destroy(hwnd)   # WM_DESTROY forgets it and quits the loop
            return
        self._ready.set()
        while self._api.next_message():
            pass

    def _handle(self, hwnd, msg, wparam, lparam):
        if msg == WM_APP_UPDATE:
            self._apply(hwnd)
            return 0
        if msg == WM_PAINT:
            self._api.paint(hwnd, self._shown, self._colours, self._dpi)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_NCHITTEST:
            return HTTRANSPARENT
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_CLOSE:
            self._api.destroy(hwnd)
            return 0
        if msg == WM_DESTROY:
            forget = getattr(self._api, "forget", None)
            if forget is not None:
                forget(hwnd)
            self._api.quit()
            return 0
        return None

    def _apply(self, hwnd) -> None:
        with self._lock:
            v, self._pending = self._pending, None
        if v is None:
            return
        try:
            if not v.get("show"):
                if self._visible:
                    self._api.show(hwnd, SW_HIDE)
                    self._visible = False
                    log.info("dictation box: hidden")
                self._shown = dict(HIDDEN)
                return
            if self._visible and v == self._shown:
                return
            coming_up = not self._visible
            if coming_up:   # the monitor, DPI and colours as the box comes up; it stays there
                self._work, self._dpi = self._api.work_area()
                self._colours = COLOURS["dark" if self._api.dark() else "light"]
            if v.get("title") != self._shown.get("title") or coming_up:
                self._api.set_text(hwnd, v.get("title", ""))   # the title only, never the words
            self._shown = v
            width = place(self._work, self._dpi, 0)[2]
            x, y, w, h = place(self._work, self._dpi, self._api.measure(hwnd, v, self._dpi, width))
            self._api.move(hwnd, x, y, w, h)
            self._api.invalidate(hwnd)
            if coming_up:
                self._api.show(hwnd, SW_SHOWNOACTIVATE)
                self._visible = True
                log.info("dictation box: shown")
        except Exception as exc:  # noqa: BLE001 - said by name; the words are typed anyway
            log.warning("dictation box: draw failed: %s", type(exc).__name__)
