"""macOS window for the voice pill: ui/pill in a small frameless, always-on-top pywebview window.

Run by file path, with the interpreter of the pill venv (pywebview lives there, not in the
main venv):  ~/.voicemode/pill-venv/bin/python patches/voice_pill_mac.py [--force]

Runs patches/voice_pill.py as a child and speaks JSON lines over its stdin/stdout, as
pill-windows.ps1 does. Page -> wrapper: {"cmd":...} goes to the backend, {"window":...}
is handled here. The top half of this file is pure logic with no GUI import, so pytest
covers it on Linux. pywebview and pyobjc are imported lazily in main().

Does not take focus automatically and has no Dock icon. pywebview asks for the Regular policy on import and
activates itself at start, so quiet_app() installs an application class that refuses both, before
pywebview loads. use_panel() swaps pywebview's window for a non-activating panel, so a click on
the pill leaves the frontmost app and its keyboard focus alone unless the person chooses Focus controls.
"""
import argparse
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIDTH, MARGIN, DEFAULT_H = 350, 16, 68
MIN_WIDTH, MAX_WIDTH = 320, 640
TAB_W, TAB_H, RAIL_W = 22, 64, 76
ORB_ROW = 56
ORB_OPEN_WIDTH = 328
ORB_DOCK_MARGIN = 14
# As ui/pill/orb-pill.css draws them (each shape fills its window; tests/test_orb_hosts.py).
ORB_SURFACES = {"compact": (ORB_ROW, ORB_ROW), "strip": (ORB_OPEN_WIDTH, 90),
                "menu": (ORB_OPEN_WIDTH, 340), "settings": (ORB_OPEN_WIDTH, 650)}
ACTIVATE_IGNORING_OTHER_APPS = 1 << 1  # NSApplicationActivateIgnoringOtherApps
ORB_MODES = ("orb-docked", "orb-floating")
BACKOFF_CAP_S = 30
NONACTIVATING_PANEL = 1 << 7  # NSWindowStyleMaskNonactivatingPanel
WINDOW_BEHAVIOUR = 1 << 0  # canJoinAllSpaces
EDGE_W = 10  # the page's .edge width
TRAY_RGB = {"speaking": (139, 92, 246), "listening": (13, 148, 136), "holding": (13, 148, 136)}  # as the Windows tray
TRAY_RGB_IDLE = (148, 163, 184)
STABLE_RUN_S = 30
HEARTBEAT_S = 60
BACKEND_SILENCE_S = 15  # the backend writes every 1 s idle, 0.25 s in a turn: 15 s is 15x the slower
WATCHDOG_TICK_S = 1.0
TERM_GRACE_S = 2  # SIGTERM first, then this long before SIGKILL


# -- pure logic ---------------------------------------------------------------

def route_page_message(text):
    """('cmd', text) for the backend, ('window', dict) for us, None for anything else."""
    try:
        m = json.loads(text)
    except ValueError:
        return None
    if not isinstance(m, dict):
        return None
    if "window" in m:
        return ("window", m["window"]) if isinstance(m["window"], dict) else None
    if "cmd" in m:
        return ("cmd", text)
    return None


def state_label(state):
    """What the window is doing, for the log."""
    if state.dismissed and state.visible:
        return "dismissed"
    if state.in_tray:
        return "minimized to menu bar"
    return "shown" if state.shown else "hidden"


def heartbeat_line(last_line_age, visible, dismissed, mode, win_visible, screens):
    age = "none" if last_line_age is None else f"{last_line_age:.1f}"
    return (f"hb last_line_age={age} visible={visible} dismissed={dismissed} mode={mode} "
            f"win_visible={win_visible} screens={screens}")


def snapshot_phase(line):
    """The snapshot's phase, or None when the line is not a snapshot with a string phase."""
    try:
        snap = json.loads(line)
    except ValueError:
        return None
    phase = snap.get("phase") if isinstance(snap, dict) else None
    return phase if isinstance(phase, str) else None


def snapshot_visible(line):
    """The `visible` flag of a backend line, or None if it has none."""
    try:
        m = json.loads(line)
    except ValueError:
        return None
    v = m.get("visible") if isinstance(m, dict) else None
    return v if isinstance(v, bool) else None


@dataclass
class WindowState:
    mode: str = "pill"
    side: str = "right"
    css_height: int = DEFAULT_H
    css_width: int = WIDTH
    dock_y: object = None  # centre of the docked window, top-left coordinates; None is the middle
    dismissed: bool = False
    visible: bool = False  # last snapshot's flag
    phase: str = ""
    orb_surface: str = "compact"

    @property
    def shown(self):
        return self.visible and not self.dismissed

    @property
    def in_tray(self):
        """Mode "dot" is minimized: the menu bar has it."""
        return self.shown and self.mode == "dot"

    @property
    def on_screen(self):
        return self.shown and self.mode != "dot"

    def on_window(self, w):
        """Apply a page {"window": ...} message. Returns 'drag', 'resize', 'changed' or None."""
        if "drag" in w:
            return "drag"
        if "resize" in w:
            return "resize"
        if "slide" in w:
            return "slide"
        if isinstance(w.get("phase"), str):
            self.phase = w["phase"]
            return "phase"
        h = w.get("height")
        if isinstance(h, int) and not isinstance(h, bool):
            if self.mode in ORB_MODES:
                return None  # their height comes from the surface, not the old card observer
            self.css_height = h
            return "changed"
        if isinstance(w.get("mode"), str):
            self.dismissed = w["mode"] == "hidden"
            if not self.dismissed:
                self.mode = w["mode"]
            surface = w.get("surface")
            if isinstance(surface, str) and surface in ORB_SURFACES:
                self.orb_surface = surface
            self.side = "left" if w.get("side") == "left" else "right"
            return "changed"
        return None

    def on_snapshot(self, visible):
        changed = visible != self.visible
        self.visible = visible
        return changed


def orb_drop_side(x, y, display):
    """Only a drop at the physical side edge chooses a new dock position."""
    left, bottom, width, height = display
    if not bottom <= y < bottom + height:
        return None
    if abs(x - left) <= ORB_DOCK_MARGIN:
        return "left"
    if abs(x - (left + width - 1)) <= ORB_DOCK_MARGIN:
        return "right"
    return None


def orb_geometry(state, area, pos=None):
    """(window frame, panel opens above). The row keeps its original screen coordinates."""
    ax, ay, aw, ah = area
    w, h = ORB_SURFACES[state.orb_surface]
    w, h = min(w, aw), min(h, ah)
    left = state.side == "left"
    if state.mode == "orb-docked":
        anchor_x = ax if left else ax + aw - ORB_ROW
        anchor_y = (state.dock_y if state.dock_y is not None else ay + ah // 2) - ORB_ROW // 2
    elif pos is not None:
        anchor_x, anchor_y = pos
    else:
        anchor_x = ax + MARGIN if left else ax + aw - ORB_ROW - MARGIN
        anchor_y = (state.dock_y if state.dock_y is not None else ay + ah // 2) - ORB_ROW // 2
    if state.mode == "orb-floating":
        widest = min(aw, ORB_SURFACES["settings"][0])
        lo = ax if left else ax + widest - ORB_ROW
        hi = ax + aw - (widest if left else ORB_ROW)
        anchor_x = max(lo, min(anchor_x, hi))
    anchor_y = max(ay, min(anchor_y, ay + ah - ORB_ROW))
    below_room, above_room = ay + ah - anchor_y, anchor_y + ORB_ROW - ay
    above = h > below_room and above_room > below_room
    h = min(h, above_room if above else below_room)
    x = anchor_x if left else anchor_x + ORB_ROW - w
    y = anchor_y + ORB_ROW - h if above else anchor_y
    return (max(ax, min(x, ax + aw - w)), max(ay, min(y, ay + ah - h)), w, h), above


def geometry(state, area, pos=None):
    """(x, y, w, h) in points, y down. `area` is the usable screen (x, y, w, h).

    Docked floats on the screen edge at its own height, as a slim "rail" or the full "docked"
    panel, and "tab" is what is left of it after sliding away. Both sit at dock_y, or the middle of the screen.
    """
    ax, ay, aw, ah = area
    if state.mode in ORB_MODES:
        return orb_geometry(state, area, pos)[0]
    if state.mode in ("docked", "rail", "tab"):
        w = {"tab": TAB_W, "rail": RAIL_W}.get(state.mode, state.css_width)
        h = TAB_H if state.mode == "tab" else state.css_height
        cy = ay + ah // 2 if state.dock_y is None else state.dock_y
        return (ax if state.side == "left" else ax + aw - w, max(ay, min(cy - h // 2, ay + ah - h)), w, h)
    w, h = state.css_width, state.css_height
    x, y = pos if pos else (ax + aw - w - MARGIN, ay + ah - DEFAULT_H - MARGIN)
    return (max(ax, min(x, ax + aw - w)), max(ay, min(y, ay + ah - h)), w, h)


def resized(edge, x, w, dx, area):
    """(x, w) after dragging an edge by dx. The opposite edge stays where it is."""
    ax, _, aw, _ = area
    room = x + w - ax if edge == "left" else ax + aw - x
    nw = max(MIN_WIDTH, min(MAX_WIDTH, room, w - dx if edge == "left" else w + dx))
    return (x + w - nw, nw) if edge == "left" else (x, nw)


def slide_off(side, area, width):
    """Where a slide ends, off the screen edge. AppKit refuses a fully off-screen move, so
    one point stays on screen."""
    return area[0] - width + 1 if side == "left" else area[0] + area[2] - 1


def slide_steps(start, end, n=10):
    """x positions for a slide, ending exactly on `end`."""
    return [start + (end - start) * i // n for i in range(1, n + 1)]


def parse_saved_position(text):
    """'x y [width [dock_y [cx cy]]]' -> ((x, y) or None, width or None, dock_y or None).
    '-' means not set. cx cy (the docked Orb's display) are read by parse_dock_display."""
    p = text.split()
    if len(p) < 2 or len(p) > 6 or len(p) == 5:
        return None, None, None
    try:
        pos = None if p[0] == "-" else (int(p[0]), int(p[1]))
        width = max(MIN_WIDTH, min(MAX_WIDTH, int(p[2]))) if len(p) > 2 and p[2] != "-" else None
        dock = int(p[3]) if len(p) > 3 and p[3] != "-" else None
    except ValueError:
        return None, None, None
    return pos, width, dock


def parse_dock_display(text):
    """The centre (Cocoa) of the display the Orb was docked on, or None."""
    p = text.split()
    if len(p) != 6:
        return None
    try:
        return int(p[4]), int(p[5])
    except ValueError:
        return None


def format_position(pos, width, dock_y, dock_display):
    text = f"{pos[0]} {pos[1]}" if pos else "- -"
    text += f" {width} {'-' if dock_y is None else dock_y}"
    return text + (f" {dock_display[0]} {dock_display[1]}" if dock_display else "")


def top_left_area(frame, visible, primary_h=None):
    """Cocoa (y up) screen frame + visible frame, each (x, y, w, h) -> (area, full_height).
    Top-left coordinates are measured from the primary display's top, for every display:
    pass the primary's height for any other display."""
    full_h = frame[3] if primary_h is None else primary_h
    return (visible[0], full_h - (visible[1] + visible[3]), visible[2], visible[3]), full_h


def display_index(point, frames):
    """The display (Cocoa frame x, y, w, h) holding a Cocoa point, or None."""
    x, y = point
    for i, (fx, fy, fw, fh) in enumerate(frames):
        if fx <= x < fx + fw and fy <= y < fy + fh:
            return i
    return None


def choose_area(screens, state, dock_display, pos):
    """(area, primary height) for the window. screens: [(frame, visible)], Cocoa, primary
    first. The Orb uses the display it was docked on, or the one under its centre (its
    top-left corner on a display's top edge is outside that display's frame in Cocoa, Talos
    #2219 r3); the classic pill stays on the primary display, as before."""
    primary_h = screens[0][0][3]
    i = None
    if state.mode == "orb-docked" and dock_display:
        i = display_index(dock_display, [s[0] for s in screens])
    elif state.mode in ORB_MODES and pos:
        centre = (pos[0] + ORB_ROW / 2, primary_h - pos[1] - ORB_ROW / 2)
        i = display_index(centre, [s[0] for s in screens])
    frame, visible = screens[i or 0]
    return top_left_area(frame, visible, primary_h=primary_h)


def drop_target(screens, point):
    """(side, display centre) when a floating Orb is dropped at a display's side edge, on
    any display (PR #8 review: only the primary was checked); else (None, None)."""
    frames = [s[0] for s in screens]
    i = display_index(point, frames)
    if i is None:
        return None, None
    side = orb_drop_side(point[0], point[1], frames[i])
    if side is None:
        return None, None
    fx, fy, fw, fh = frames[i]
    return side, (int(fx + fw / 2), int(fy + fh / 2))


def release_keyboard(previous_app, nsapp):
    """Give the keyboard back after the pill's keyboard controls (Escape): reactivate the app
    that had it, else deactivate ours. resignKeyWindow() does not move key status."""
    if previous_app is not None and not previous_app.isTerminated():
        previous_app.activateWithOptions_(ACTIVATE_IGNORING_OTHER_APPS)
        return "reactivated"
    nsapp.deactivate()
    return "deactivated"


def to_cocoa(rect, full_h):
    x, y, w, h = rect
    return (x, full_h - y - h, w, h)


BACKEND_DONE = 3  # voice_pill.EXIT_DONE: no voice session is left


@dataclass
class Decision:
    action: str          # 'retry' | 'exit' | 'stay'
    exit_code: int = 0
    delay: float = 0.0
    backoff: float = 1.0


def on_backend_exit(code, lines, had_output, ran_s, backoff, flag_on):
    """What to do when the backend ends. Same policy as pill-windows.ps1."""
    if not flag_on:
        return Decision("exit")
    if code == BACKEND_DONE:
        # The last voice session has left (voice_pill.EXIT_DONE): close, and stay closed.
        return Decision("exit")
    if code == 1 and lines == 0:
        # A second instance, or a failed import: retrying helps neither.
        return Decision("stay") if had_output else Decision("exit", 1)
    if ran_s >= STABLE_RUN_S:
        backoff = 1
    return Decision("retry", delay=backoff, backoff=min(backoff * 2, BACKOFF_CAP_S))


def _is_true(value):
    return value.strip().lower() == "true"


def pill_flag(env_text):
    """VOICEMODE_PILL from voicemode.env text, parsed as voice_pill_state reads the file:
    ``export``, quotes, whitespace, CRLF and a BOM allowed, the last assignment wins."""
    return _is_true(_pill_state()._parse_env(env_text.lstrip("\ufeff")).get("VOICEMODE_PILL", ""))


def flag_on(env_path):
    """Whether the pill should run: VOICEMODE_PILL from the environment when it is set there
    (FELIX sets it so, and upstream's default voicemode.env lacks the key), else from the
    file at env_path. Reading the file can raise OSError; the caller decides what that means."""
    if "VOICEMODE_PILL" in os.environ:
        return _is_true(os.environ["VOICEMODE_PILL"])
    return pill_flag(Path(env_path).read_text(encoding="utf-8", errors="replace"))


# -- the window (needs macOS; not covered by pytest) -------------------------

# pywebview wraps evaluate_js and builds its js_api functions with eval()/new Function, which
# the page's strict CSP forbids. So: page -> Python through our own WKScriptMessageHandler
# ("pill"), Python -> page through WKWebView.evaluateJavaScript, and this script is a
# WKUserScript (WebKit exempts those from the page CSP).
START_OPTIONS = {"http_server": False}
HANDLER = "pill"
BRIDGE = """
window.pillTransport={send:function(j){window.webkit.messageHandlers.pill.postMessage(j)}};
document.addEventListener('DOMContentLoaded',function(){var c=document.getElementById('card');
new ResizeObserver(function(){if(c.offsetHeight&&!document.body.hasAttribute('data-orb-layout'))window.pillTransport.send(JSON.stringify({window:{height:c.offsetHeight}}))}).observe(c)});
"""


def ui_dir():
    """Beside this file inside the voice_mode package (pill_autostart); the repo's ui/pill
    when run from patches/."""
    packaged = HERE / "ui" / "pill"
    return packaged if (packaged / "index.html").exists() else HERE.parent / "ui" / "pill"


def ui_file_url():
    # A plain path would make pywebview start a 127.0.0.1 HTTP server; file:// does not.
    return (ui_dir() / "index.html").as_uri()


def window_options():
    """create_window kwargs. No url: the wrapper loads the page itself, after the bridge is in."""
    return dict(title="Voice pill", width=WIDTH, height=DEFAULT_H, frameless=True, on_top=True,
                transparent=True, easy_drag=False, hidden=True,
                resizable=False)  # width comes from our edges; AppKit's own resize ignores the limits


def tray_rgb(phase):
    """The menu bar ball's colour, the same as the Windows tray's."""
    return TRAY_RGB.get(phase, TRAY_RGB_IDLE)


def hover_js(x, y):
    """Tell the page where the pointer is; None means it has left the window."""
    if x is None:
        x, y = -1, -1
    return f"window.pillHover&&window.pillHover({x},{y})"


def on_resize_edge(x, width, mode):
    return mode in ("pill", "expanded") and (x <= EDGE_W or x >= width - EDGE_W)


def js_call(name, line):
    """One JS expression calling window.<name>(<line as a JSON string literal>)."""
    return f"window.{name}&&window.{name}({json.dumps(line)})"  # ensure_ascii: no raw U+2028


def run_on_main(fn, schedule=None, is_main=None):
    """Run fn on the AppKit main thread and return its result. AppKit aborts otherwise."""
    if is_main is None:
        from Foundation import NSThread
        is_main = NSThread.isMainThread
    if is_main():
        return fn()
    if schedule is None:
        from PyObjCTools import AppHelper
        schedule = AppHelper.callAfter
    done, box = threading.Event(), {}

    def go():
        try:
            box["r"] = fn()
        except BaseException as e:
            box["e"] = e
        done.set()
    schedule(go)
    if not done.wait(10):
        raise TimeoutError("main thread did not run the call")
    if "e" in box:
        raise box["e"]
    return box.get("r")


def make_handler(app):
    from Foundation import NSObject

    class PillHandler(NSObject):
        def userContentController_didReceiveScriptMessage_(self, controller, message):
            app.from_page(str(message.body()))
    return PillHandler.alloc().init()


def make_hover_tracker(app):
    from Foundation import NSObject

    class PillHoverTracker(NSObject):
        def mouseEntered_(self, event):
            app.hover_at(event.locationInWindow())

        def mouseMoved_(self, event):
            app.hover_at(event.locationInWindow())

        def mouseExited_(self, _event):
            app.hover_at(None)
    return PillHoverTracker.alloc().init()


# The menu bar ball's menu (Robert 2026-11-27): the pill's _ only shrinks it to the menu bar,
# so quitting lives here. Quit = the old close: hidden until voice restarts
# from scratch or the pill is asked for (voice_pill show).
TRAY_MENU = (("Show pill", "restore"), ("Quit pill (say 'show the pill' to get it back)", "quit"))


def tray_tip(phase: str) -> str:
    """The menu-bar icon's hover text. Minimized, it is the only place that says where Quit is."""
    where = "Click: Show pill or Quit"
    return f"Voice pill: {phase}. {where}" if phase else f"Voice pill. {where}"


def page_command(cmd: str) -> str:
    """The script that hands the page one wrapper command (restore, quit)."""
    return "window.pillReceive(%s)" % json.dumps(json.dumps({"cmd": cmd}))


def make_tray_menu(app):
    """The ball's menu. Any click on the ball opens it (the Mac convention; AppKit does the
    clicking, statusItem.setMenu_). The first build restored on a click and opened the menu on a
    right-click or Control-click; on Robert's Mac right-clicking the ball gave no menu, so Quit
    could not be reached (2026-11-27)."""
    from AppKit import NSMenu, NSMenuItem
    from Foundation import NSObject

    class PillTrayTarget(NSObject):
        def menuWillOpen_(self, _menu):  # NSMenuDelegate: proves the click reached the menu
            app.log("tray: menu opened")

        def menuChose_(self, item):
            cmd = str(item.representedObject())
            app.log(f"tray: menu chose {cmd}")
            app.webview().evaluateJavaScript_completionHandler_(page_command(cmd), None)

    app.tray_target = PillTrayTarget.alloc().init()  # NSMenuItem does not retain its target
    menu = NSMenu.alloc().init()
    menu.setDelegate_(app.tray_target)
    for title, cmd in TRAY_MENU:
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "menuChose:", "")
        item.setTarget_(app.tray_target)
        item.setRepresentedObject_(cmd)
        menu.addItem_(item)
    return menu


def quiet_app():
    """Before pywebview loads: no Dock icon, and the app can never activate itself."""
    from Foundation import NSBundle
    info = NSBundle.mainBundle().infoDictionary()
    if info is not None:  # first, before AppKit: this is what removes the Dock icon (measured)
        info["LSUIElement"] = "1"
    import objc
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

    class PillApplication(NSApplication):
        def setActivationPolicy_(self, _policy):  # pywebview asks for Regular on import
            return objc.super(PillApplication, self).setActivationPolicy_(
                NSApplicationActivationPolicyAccessory)

        def activateIgnoringOtherApps_(self, _flag):  # pywebview activates at loop start
            pass
    PillApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)


def use_panel():
    """Before create_window: pywebview builds a non-activating panel that only becomes key on explicit request."""
    import objc
    from AppKit import NSPanel
    from webview.platforms.cocoa import BrowserView

    class PillPanel(NSPanel):
        def initWithContentRect_styleMask_backing_defer_(self, rect, mask, backing, defer):
            return objc.super(PillPanel, self).initWithContentRect_styleMask_backing_defer_(
                rect, mask | NONACTIVATING_PANEL, backing, defer)

        def canBecomeKeyWindow(self):
            return bool(getattr(self, "_pill_keyboard", False))

    class WebKitHost(objc.Category(BrowserView.WebKitHost)):  # PyObjC requires this name
        def acceptsFirstMouse_(self, _event):  # the window is never key, so every click is a first
            return True
    BrowserView.WindowHost = PillPanel


def _pill_state():
    """voice_pill_state beside this file, by path (it is stdlib only)."""
    mod = sys.modules.get("_vml_pill_state")
    if mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_vml_pill_state", HERE / "voice_pill_state.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["_vml_pill_state"] = mod
    return mod


class App:
    @property
    def pos_file(self) -> Path:
        """In the pill's own folder, which follows VOICEMODE_BASE_DIR."""
        return _pill_state().default_base() / "window-position.txt"

    def __init__(self, force, backend):
        self.force = force
        self.backend = backend
        self.state = WindowState()
        self.pos = None
        self.dock_display = None  # Cocoa centre of the display the Orb is docked on
        self.keyboard_previous = None  # the app that had the keyboard before Keyboard controls
        self.lock = threading.Lock()
        self.proc = self.stdin = self.win = self.tray = self.tray_target = None
        self.orb_menu_monitor = None
        self.slide_gen = 0
        self.sliding = False
        self.closing = self.had_output = self.dragging = False
        self.refused = False  # a restarted backend refused to start: none will come back
        self.backoff = 1.0
        self.started = None
        self.nap = threading.Event()  # never set: a sleep that tests' faked time.sleep cannot reach
        self.last_line = None  # monotonic time of the backend's last line
        self.last_phase = None  # the phase of the backend's last snapshot
        self.repause = False  # the watchdog killed a paused backend: pause the next one
        self.label = state_label(self.state)
        try:
            saved = self.pos_file.read_text()
            self.pos, width, self.state.dock_y = parse_saved_position(saved)
            self.dock_display = parse_dock_display(saved)
            if width:
                self.state.css_width = width
        except OSError:
            pass

    def log(self, s):
        print(time.strftime("%H:%M:%S"), s, file=sys.stderr, flush=True)

    def note_state(self):
        """One log line when what the window is doing changes."""
        now = state_label(self.state)
        if now == self.label:
            return
        was, self.label = self.label, now
        if now == "shown" and was == "minimized to menu bar":
            now = "restored"
        elif now == "minimized to menu bar":
            now = "minimized"
        self.log(f"window: {now} (was {was}; visible={self.state.visible} "
                 f"dismissed={self.state.dismissed} mode={self.state.mode})")

    def start_heartbeat(self):
        self.hb_thread = threading.Thread(target=self.heartbeat, daemon=True)
        self.hb_thread.start()

    def heartbeat(self):
        while not self.closing:
            end = time.monotonic() + HEARTBEAT_S
            while not self.closing and time.monotonic() < end:
                self.nap.wait(min(1.0, HEARTBEAT_S))  # not time.sleep: tests fake that one
            if self.closing:
                return
            win_visible = screens = None
            try:
                win_visible = bool(self.win.native.isVisible()) if self.win and self.win.native else None
            except Exception as e:
                win_visible = f"error:{e}"
            try:
                from AppKit import NSScreen
                screens = len(NSScreen.screens())
            except Exception:
                pass
            age = None if self.last_line is None else time.monotonic() - self.last_line
            self.log(heartbeat_line(age, self.state.visible, self.state.dismissed, self.state.mode,
                                    win_visible, screens))

    def watchdog(self, p):
        """Kill a backend that stays alive but writes nothing; supervise() then restarts it."""
        while p.poll() is None and not self.closing:
            self.nap.wait(WATCHDOG_TICK_S)
            quiet = time.monotonic() - (self.last_line or self.started)
            if p.poll() is None and not self.closing and quiet > BACKEND_SILENCE_S:
                self.log(f"backend silent for {quiet:.0f} s (limit {BACKEND_SILENCE_S} s): killing pid {p.pid}")
                # A killed backend never runs its finally (_release_pause), and a pause owned by a
                # dead pid reads as not paused: the next backend must take the pause over.
                self.repause = self.last_phase == "paused"
                try:
                    p.terminate()
                    p.wait(TERM_GRACE_S)
                except subprocess.TimeoutExpired:
                    self.log(f"backend pid {p.pid} ignored SIGTERM for {TERM_GRACE_S} s: SIGKILL")
                    try:
                        p.kill()
                    except OSError:
                        pass
                except OSError:
                    pass
                return

    # backend
    def start_backend(self):
        if not self.closing:
            self.thread = threading.Thread(target=self.supervise, daemon=True)
            self.thread.start()
            self.start_heartbeat()

    def spawn(self):
        try:
            p = subprocess.Popen(self.backend, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, encoding="utf-8")
        except OSError as e:
            self.log(f"backend failed to start: {e}")
            return None
        self.proc, self.stdin = p, p.stdin
        self.log(f"backend started: pid {p.pid}")
        threading.Thread(target=lambda: [self.log("backend: " + l.rstrip()) for l in p.stderr], daemon=True).start()
        return p

    def supervise(self):
        """Run the backend, and run it again by the exit policy. One loop: no recursion."""
        env = Path.home() / ".voicemode" / "voicemode.env"
        repause = False  # taken from the watchdog only once the killed backend has exited
        while not self.closing:
            self.started = time.monotonic()
            p, lines = self.spawn(), 0
            if p:
                self.last_line = None
                threading.Thread(target=self.watchdog, args=(p,), daemon=True).start()
                for line in p.stdout:
                    lines += 1
                    self.last_line = time.monotonic()
                    if repause:  # the new backend is up: hand it the pause it lost
                        self.log("re-pausing: the backend the watchdog killed was paused")
                        repause = not self.send('{"cmd":"pause"}')
                        if repause:  # it died too: the next backend gets the pause
                            self.log("re-pause not delivered; kept for the next backend")
                    self.on_line(line.strip())
                p.wait()
                repause, self.repause = repause or self.repause, False
            ran = time.monotonic() - self.started if p else 0  # a failed start ran for nothing
            code = p.returncode if p else 127
            self.stdin = self.proc = None
            if self.closing:
                return
            try:
                run_on = self.force or flag_on(env)
            except OSError:
                run_on = True  # cannot tell: keep running
            d = on_backend_exit(code, lines, self.had_output, ran, self.backoff, run_on)
            self.log(f"backend exited: code {code}, {lines} lines -> {d.action}")
            if d.action == "exit":
                self.exit_code = d.exit_code
                return self.shutdown()
            if d.action == "stay":
                self.refused = True
                return
            self.backoff = d.backoff
            time.sleep(d.delay)

    def on_line(self, line):
        self.had_output = True
        phase = snapshot_phase(line)
        if phase is not None:
            self.last_phase = phase
        if self.closing or not self.win:
            return
        v = snapshot_visible(line)
        if v is not None and self.state.on_snapshot(v):
            self.note_state()
            self.apply()
        self.to_page(line)

    def to_page(self, line):
        wv = self.webview()
        if wv is not None and self.page_ready:
            js = js_call("pillReceive", line)
            from PyObjCTools import AppHelper
            AppHelper.callAfter(wv.evaluateJavaScript_completionHandler_, js, None)  # not pywebview's eval wrapper

    def send(self, line):
        """One JSON line to the backend's stdin. False when there is no backend to write to
        or the write failed: the caller decides whether that matters."""
        try:
            if not self.stdin:
                return False
            self.stdin.write(line + "\n")
            self.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def from_page(self, text):
        r = route_page_message(text)
        if not r:
            return
        if r[0] == "window" and isinstance(r[1].get("log"), str):
            # The page's own trace (a click, a switch changing on screen): with the line below it
            # shows which hop of a click was missing or late (Mac, 2026-11-13).
            self.log("page: " + r[1]["log"][:200])
            return
        if r[0] == "cmd":
            # Never kept to replay later (a Stop could land on a turn it was not meant for):
            # the page hears at once that it went nowhere, as in pill-windows.ps1.
            cmd_name = json.loads(r[1]).get("cmd", "")
            if self.send(r[1]):
                if cmd_name != "save_ui":  # saved on every drag and resize: too many to log
                    self.log(f"cmd -> backend: {cmd_name}")
            else:
                self.log(f"command not delivered, no backend: {cmd_name}")
                if not self.closing:
                    self.to_page(json.dumps({"window": {"dropped": cmd_name}}))
                if self.refused and cmd_name == "dismiss":
                    # Quit, and no backend to write the close: at least let the window go.
                    threading.Thread(target=self.shutdown, daemon=True).start()
            return
        if type(r[1].get("orbMenuOpen")) is bool:
            self.watch_orb_menu(r[1]["orbMenuOpen"])
            return
        if type(r[1].get("keyboard")) is bool:
            self.focus_controls(r[1]["keyboard"])
            return
        prev = self.state.mode
        if "mode" in r[1]:
            self.slide_gen += 1  # a slide still running must not carry the window past the screen edge
        elif "height" in r[1] and self.sliding:
            self.state.on_window(r[1])  # the slide lands through apply() when it ends
            return
        what = self.state.on_window(r[1])
        self.note_state()
        if what == "drag":
            if r[1].get("fromOrb") is True and self.state.mode == "orb-floating":
                self.drag(from_orb=True)
            else:
                self.drag()
        elif what == "resize":
            self.resize(r[1]["resize"])
        elif what == "phase":
            self.update_tray()
        elif what == "slide":
            threading.Thread(target=self.slide, args=(True,), daemon=True).start()
        elif what == "changed":
            if prev == "tab" and self.state.mode in ("docked", "rail") and self.state.shown:
                self.sliding = True  # from now: a height message must not place it on screen first
                self.update_tray()
                threading.Thread(target=self.slide, args=(False,), daemon=True).start()
            else:
                self.apply()

    # window. Every AppKit call below runs on the main thread (run_on_main / callAfter).
    def webview(self):
        """The WKWebView, from pywebview's cocoa backend."""
        from webview.platforms.cocoa import BrowserView
        i = BrowserView.instances.get(self.win.uid) if self.win else None
        return i.webview if i else None

    def screen(self):
        def read():
            return choose_area(self.displays(), self.state, self.dock_display, self.pos)
        return run_on_main(read)

    def displays(self):
        """[(frame, visible)] of every display, Cocoa, the primary first. Main thread."""
        from AppKit import NSScreen
        out = []
        for s in NSScreen.screens():
            f, v = s.frame(), s.visibleFrame()
            out.append(((f.origin.x, f.origin.y, f.size.width, f.size.height),
                        (v.origin.x, v.origin.y, v.size.width, v.size.height)))
        return out

    def apply(self):
        from AppKit import NSMakeRect
        from PyObjCTools import AppHelper
        native = self.win.native if self.win else None
        if not native or self.closing:
            return
        self.update_tray()
        if not self.state.on_screen:
            self.watch_orb_menu(False)
            self.focus_controls(False)
            self.set_surface_visible(False)
            return AppHelper.callAfter(native.orderOut_, None)

        def go():
            area, full_h = self.screen()  # inline: already on the main thread
            if self.state.mode in ORB_MODES:
                frame, above = orb_geometry(self.state, area, self.pos)
                wv = self.webview()
                if wv is not None:
                    wv.evaluateJavaScript_completionHandler_("window.pillOrbAbove?.(" + json.dumps(above) + ")", None)
            else:
                frame = geometry(self.state, area, self.pos)
            x, y, w, h = to_cocoa(frame, full_h)
            native.setFrame_display_(NSMakeRect(x, y, w, h), True)
            native.orderFrontRegardless()  # pywebview's own show() makes it key
            self.set_surface_visible(True)
        AppHelper.callAfter(go)

    def watch_orb_menu(self, watching):
        """A nonactivating panel does not lose focus when another app is clicked."""
        if not watching and self.orb_menu_monitor is None:
            return
        from AppKit import NSEvent, NSEventMaskLeftMouseDown, NSEventMaskOtherMouseDown, NSEventMaskRightMouseDown

        def update():
            if watching and self.state.on_screen and not self.closing:
                if self.orb_menu_monitor is None:
                    self.orb_menu_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                        NSEventMaskLeftMouseDown | NSEventMaskOtherMouseDown | NSEventMaskRightMouseDown,
                        outside)
            elif self.orb_menu_monitor is not None:
                NSEvent.removeMonitor_(self.orb_menu_monitor)
                self.orb_menu_monitor = None

        def outside(_event):
            if self.orb_menu_monitor is None:
                return
            self.watch_orb_menu(False)
            wv = self.webview()
            if wv is not None:
                wv.evaluateJavaScript_completionHandler_("window.pillOrbDismissMenu?.()", None)

        run_on_main(update)

    def focus_controls(self, enabled):
        native = self.win.native if self.win else None
        if native is None:
            return

        def change():
            if enabled:
                if not self.state.on_screen:
                    return
                from AppKit import NSWorkspace
                front = NSWorkspace.sharedWorkspace().frontmostApplication()
                if front is not None and front.processIdentifier() != os.getpid():
                    self.keyboard_previous = front
                native._pill_keyboard = True
                native.makeKeyWindow()
                wv = self.webview()
                if wv is not None:
                    native.makeFirstResponder_(wv)
                    wv.evaluateJavaScript_completionHandler_("window.pillFocusControls?.()", None)
            elif getattr(native, "_pill_keyboard", False):
                from AppKit import NSApp
                native._pill_keyboard = False
                previous, self.keyboard_previous = self.keyboard_previous, None
                self.log(f"keyboard controls: given back ({release_keyboard(previous, NSApp)})")
        run_on_main(change)

    def set_surface_visible(self, visible):
        wv = self.webview()
        if wv is not None and self.page_ready:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(wv.evaluateJavaScript_completionHandler_,
                                "window.pillSurfaceVisible?.(" + json.dumps(visible) + ")", None)

    def update_tray(self):
        from PyObjCTools import AppHelper
        AppHelper.callAfter(self.update_tray_main)

    def update_tray_main(self):
        from AppKit import NSBezierPath, NSColor, NSImage, NSStatusBar, NSVariableStatusItemLength
        want = self.state.in_tray
        if want and not self.tray:
            self.tray = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
            self.tray.setMenu_(make_tray_menu(self))
        if not self.tray:
            return
        self.tray.button().setToolTip_(tray_tip(self.state.phase))
        r, g, b = tray_rgb(self.state.phase)
        image = NSImage.alloc().initWithSize_((16, 16))
        image.lockFocus()
        path = NSBezierPath.bezierPathWithOvalInRect_(((2, 2), (12, 12)))
        path.setLineWidth_(1.5)
        NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255, g / 255, b / 255, 1).set()
        path.fill()
        NSColor.whiteColor().set()  # the outline keeps it readable on a coloured bar
        path.stroke()
        image.unlockFocus()
        self.tray.button().setImage_(image)
        self.tray.setVisible_(want)

    def install_bridge_and_load(self):
        """Main thread. Add the handler and the user script, then load the page from its file."""
        from Foundation import NSURL
        from AppKit import (NSTrackingActiveAlways, NSTrackingArea, NSTrackingInVisibleRect,
                            NSTrackingMouseEnteredAndExited, NSTrackingMouseMoved)
        from WebKit import WKUserScript
        wv = self.webview()
        self.hover = make_hover_tracker(self)
        wv.addTrackingArea_(NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            wv.bounds(), NSTrackingMouseEnteredAndExited | NSTrackingMouseMoved
            | NSTrackingActiveAlways | NSTrackingInVisibleRect, self.hover, None))
        ucc = wv.configuration().userContentController()
        self.handler = make_handler(self)
        ucc.addScriptMessageHandler_name_(self.handler, HANDLER)
        ucc.addUserScript_(WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(BRIDGE, 0, True))
        wv.loadFileURL_allowingReadAccessToURL_(NSURL.URLWithString_(ui_file_url()),
                                                NSURL.fileURLWithPath_(str(ui_dir())))

    def hover_at(self, point):
        """Main thread. WebKit gives a window that is never key no hover, so report the pointer."""
        from AppKit import NSCursor
        wv = self.webview()
        size = wv.bounds().size
        x, y = (point.x, size.height - point.y) if point is not None else (None, None)
        wv.evaluateJavaScript_completionHandler_(hover_js(x, y), None)
        edge = x is not None and on_resize_edge(x, size.width, self.state.mode)
        (NSCursor.resizeLeftRightCursor() if edge else NSCursor.arrowCursor()).set()

    def drag(self, from_orb=False):
        if self.dragging or self.state.mode == "tab":
            return
        self.dragging = True
        threading.Thread(target=self.drag_loop, args=(from_orb,), daemon=True).start()

    def drag_loop(self, from_orb=False):
        from AppKit import NSEvent, NSMakePoint
        from PyObjCTools import AppHelper
        moved = False

        def notify(script):
            def go():
                wv = self.webview()
                if wv is not None:
                    wv.evaluateJavaScript_completionHandler_(script, None)
            AppHelper.callAfter(go)

        try:
            native = self.win.native
            c0, o0 = NSEvent.mouseLocation(), run_on_main(lambda: native.frame().origin)
            vertical = self.state.mode in ("docked", "rail", "orb-docked")
            while NSEvent.pressedMouseButtons() & 1:
                c = NSEvent.mouseLocation()
                dx, dy = c.x - c0.x, c.y - c0.y
                if from_orb and not moved:
                    if max(abs(dx), abs(dy)) < 5:
                        time.sleep(0.016)
                        continue
                    notify("window.pillOrbDragging?.(true)")
                x = o0.x if vertical else o0.x + dx
                AppHelper.callAfter(native.setFrameOrigin_, NSMakePoint(x, o0.y + dy))
                moved = moved or bool(dx or dy)
                time.sleep(0.016)
            if moved:
                edge = None
                if from_orb and self.state.mode == "orb-floating":
                    pointer = NSEvent.mouseLocation()
                    edge, display = drop_target(run_on_main(self.displays), (pointer.x, pointer.y))
                time.sleep(0.05)  # let the last move land
                fr = run_on_main(lambda: native.frame())
                o, size = fr.origin, fr.size
                top = self.screen()[1] - o.y - size.height
                orb_mode = self.state.mode in ORB_MODES
                if orb_mode and orb_geometry(self.state, self.screen()[0], self.pos)[1]:
                    top += size.height - ORB_ROW
                if edge:
                    top += c.y - pointer.y  # use the release height even between drag polls
                if vertical:
                    self.state.dock_y = int(top + (ORB_ROW if orb_mode else size.height) / 2)
                else:
                    anchor_x = o.x + size.width - ORB_ROW if orb_mode and self.state.side == "right" else o.x
                    self.pos = (int(anchor_x), int(top))
                    if edge:
                        self.state.dock_y = int(top + ORB_ROW / 2)
                        self.dock_display = display
                        self.state.mode, self.state.side = "orb-docked", edge
                        notify("window.pillOrbDocked?.(" + json.dumps(edge) + ")")
                self.save_position()
                self.apply()
        finally:
            self.dragging = False
            if from_orb and moved:
                notify("window.pillOrbDragging?.(false)")

    def save_position(self):
        try:
            path = self.pos_file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(format_position(self.pos, self.state.css_width, self.state.dock_y, self.dock_display))
        except OSError as e:
            self.log(f"position not saved: {e}")

    def place_off(self):
        """Main thread. Size the window for its mode and show it off screen, in one step, so the
        slide-in never starts with a flash at its final position. Returns (x, off, y)."""
        from AppKit import NSMakeRect
        area, full_h = self.screen()
        x, y, w, h = to_cocoa(geometry(self.state, area, self.pos), full_h)
        off = slide_off(self.state.side, area, w)
        native = self.win.native
        native.setFrame_display_(NSMakeRect(off, y, w, h), True)
        native.orderFrontRegardless()
        return x, off, y

    def slide(self, out):
        """Move the window off the screen edge, or back onto it from there."""
        from AppKit import NSMakePoint
        from PyObjCTools import AppHelper
        native = self.win.native
        gen = self.slide_gen
        self.sliding = True
        try:
            if gen != self.slide_gen:
                return
            if out:
                fr = run_on_main(lambda: native.frame())
                here, y = int(fr.origin.x), fr.origin.y
                steps = slide_steps(here, slide_off(self.state.side, self.screen()[0], int(fr.size.width)))
            else:
                here, off, y = run_on_main(self.place_off)
                steps = slide_steps(off, here)
            for x in steps:
                if gen != self.slide_gen:
                    return
                AppHelper.callAfter(native.setFrameOrigin_, NSMakePoint(x, y))
                time.sleep(0.016)
        finally:
            self.sliding = False
        if not out:
            self.apply()  # the height may have changed on the way in

    def resize(self, edge):
        if self.dragging or self.state.mode in ("docked", "rail", *ORB_MODES):
            return
        self.dragging = True
        threading.Thread(target=self.resize_loop, args=(edge,), daemon=True).start()

    def resize_loop(self, edge):
        from AppKit import NSEvent
        try:
            area = self.screen()[0]
            x0, y0, w0, _ = geometry(self.state, area, self.pos)
            c0, last = NSEvent.mouseLocation().x, w0
            while NSEvent.pressedMouseButtons() & 1:
                x, w = resized(edge, x0, w0, NSEvent.mouseLocation().x - c0, area)
                if w != last:
                    last, self.pos, self.state.css_width = w, (int(x), int(y0)), int(w)
                    self.apply()
                time.sleep(0.016)
            self.log(f"resize {edge}: width {w0} -> {int(last)}")
            if last != w0:
                self.save_position()
        finally:
            self.dragging = False

    def shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.watch_orb_menu(False)
        try:
            if self.stdin:
                self.stdin.close()  # EOF ends the backend and lifts its Pause
            if self.proc:
                self.proc.wait(2)
        except Exception:
            if self.proc:
                self.proc.kill()
        if self.win:
            try:
                self.win.destroy()
            except Exception:
                pass

    exit_code = 0
    thread = None
    handler = None
    page_ready = False
    stage = 0


def single_instance():
    run = Path.home() / ".voicemode" / "run"
    run.mkdir(parents=True, exist_ok=True)
    f = open(run / "pill-window.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None
    return f  # held until exit


# -- a new pill replaces an unused old one ------------------------------------

CLOSING_WAIT_S, STOP_WAIT_S, VERDICT_WAIT_S = 3.0, 10.0, 20.0


def wait_instance(seconds):
    """single_instance(), asked again until it succeeds or the time is up."""
    deadline = time.monotonic() + seconds
    while True:
        lock = single_instance()
        if lock is not None or time.monotonic() >= deadline:
            return lock
        time.sleep(0.2)


def ask_backend(backend, log_path):
    """voice_pill.py --may-replace: may the pill window now running be replaced? Its answer, or None."""
    if not backend or backend[-1] != "--stdio":
        return None
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        known = [l for l in text.splitlines() if "voice_pill: started pid=" in l][-40:]
        done = subprocess.run([*backend[:-1], "--may-replace"], input="\n".join(known) + "\n",
                              capture_output=True, text=True, encoding="utf-8", timeout=VERDICT_WAIT_S)
        verdict = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return verdict if isinstance(verdict, dict) else None


def window_of(backend_pid):
    """The pid of the window whose backend this is: its parent, if that is a pill window."""
    def ps(field, pid):
        return subprocess.run(["ps", "-ww", "-o", f"{field}=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=5).stdout.strip()
    try:
        parent = int(ps("ppid", backend_pid))
        return parent if parent > 1 and "voice_pill_mac.py" in ps("command", parent) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def take_over(backend, log_path=None):
    """The lock of a pill window that is closing, or not in use and asked to stop; else None."""
    def say(text):
        print(f"voice_pill_mac: {text}", file=sys.stderr, flush=True)
    lock = wait_instance(CLOSING_WAIT_S)
    if lock is not None:
        return lock
    verdict = ask_backend(backend, log_path or _pill_state().upstream_home() / "logs" / "pill-window.log")
    if not verdict or verdict.get("replace") is not True:
        say((verdict or {}).get("reason") or "no answer about the running pill; leaving it")
        return None
    pid = verdict.get("pid")
    window = window_of(pid) if isinstance(pid, int) else None
    if window is None:
        say("the running pill's window was not found; leaving it")
        return None
    say(f"replacing the unused pill (window pid {window}, backend pid {pid})")
    try:
        os.kill(window, signal.SIGTERM)
    except OSError as e:
        say(f"could not stop it: {e}")
        return None
    deadline = time.monotonic() + STOP_WAIT_S
    lock = wait_instance(STOP_WAIT_S)
    # Its backend ends after it, on the closed stdin; ours could not start before that.
    while lock is not None and _pill_state().pid_exists(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    if lock is None:
        say(f"the running pill did not close in {STOP_WAIT_S:.0f} s")
    return lock


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run even if VOICEMODE_PILL is not true")
    ap.add_argument("--backend", default=f'"{sys.executable}" "{HERE / "voice_pill.py"}" --stdio',
                    help="backend command line (tests use tests/pill_fake_backend.py)")
    ap.add_argument("--takeover", action="store_true",
                    help="replace a running pill that nobody uses (voice-mode passes it)")
    args = ap.parse_args(argv)
    if sys.platform != "darwin":
        print("voice_pill_mac: macOS only", file=sys.stderr)
        return 1
    env = Path.home() / ".voicemode" / "voicemode.env"
    try:
        if not args.force and not flag_on(env):
            print("voice_pill_mac: VOICEMODE_PILL is not true; exiting", file=sys.stderr)
            return 0
    except OSError:
        pass
    lock = single_instance()
    if lock is None and args.takeover:
        lock = take_over(shlex.split(args.backend))
    if lock is None:
        print("voice_pill_mac: another pill window is running; exiting", file=sys.stderr)
        return 0
    quiet_app()  # main thread, before pywebview's import can ask for Regular
    import webview
    from PyObjCTools import AppHelper

    use_panel()
    app = App(args.force, shlex.split(args.backend))
    app.win = webview.create_window(**window_options())

    def shown_on_main():
        try:  # all Spaces; best effort
            app.win.native.setCollectionBehavior_(WINDOW_BEHAVIOUR)
            app.win.native.setHidesOnDeactivate_(False)
        except Exception as e:
            app.log(f"window behaviour not set: {e}")

    def loaded_on_main():
        app.stage += 1
        if app.stage == 1:  # pywebview's blank page: now put the real one in
            app.install_bridge_and_load()
        else:
            app.page_ready = True
            if app.thread is None:
                app.start_backend()

    # These events fire on worker threads: hop to the main thread for anything AppKit.
    app.win.events.shown += lambda: AppHelper.callAfter(shown_on_main)
    app.win.events.loaded += lambda: AppHelper.callAfter(loaded_on_main)
    webview.start(**START_OPTIONS)
    app.shutdown()
    return app.exit_code


if __name__ == "__main__":
    sys.exit(main())
