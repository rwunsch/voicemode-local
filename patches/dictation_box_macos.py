"""The dictation helper's own word box on a Mac (dictation standalone, Task 11, 2026-12-29).

An AppKit panel inside the helper process, so the words show when no pill runs and never leave
the process. The look and the interface are dictation_box_windows':

  view(status) -> {"show", "title", "text"}   what to show for a Dictation.status(); pure
  Box()                 the panel, hidden; main thread only (AppKit)
  Box.update(view)      show, change or hide; from any thread, returns at once
  Box.step(seconds)     main thread: handle the AppKit events of up to `seconds`, then draw what
                        update() left. dictation_macos.loop() takes it as its step, so the one
                        main thread serves both the shortcut and the box. If AppKit's event queue
                        fails, dictation_macos' own step (Carbon's) takes over for good
  Box.close()           main thread: take the panel away

The panel never takes the focus and lets clicks through: the program is an accessory (no Dock
icon, no menu bar), the panel is non-activating and borderless, ignores the mouse, floats above
other windows on every Space and is only ever ordered front, never made key.

Where: bottom centre of the screen with the key window, 640 points wide, as high as its text needs
(BOX_MIN_H..BOX_MAX_H), 24 points above the Dock. A long title (a problem message) wraps. The
screen and the colours (light or dark) are read each time the box comes up; while shown it stays
where it is.

update() does not call AppKit itself: it runs under the Dictation's lock, which a press on the main
thread waits for. A thread of its own posts the event that wakes step().

Log lines say shown / hidden and error type names, never words. AppKit is loaded when a Box is
made, so the module imports anywhere.
"""
from __future__ import annotations

import logging
import math
import threading

log = logging.getLogger("voice_mode.dictation")

# view() and its two constants are dictation_box_windows', which a Mac does not get; a test keeps
# them the same.
TEXT_CHARS = 230            # the newest words shown
TITLES = {"listening": "Listening", "writing": "Writing"}

BOX_W, BOX_MIN_H, BOX_MAX_H, BOX_MARGIN = 640, 40, 240, 24   # points
PAD_X, PAD_Y, GAP = 18, 12, 2
CORNER = 8                  # the Windows box's 16 is the corner's width, twice the radius
TITLE_PT, TEXT_PT = 13, 15
CLOSE_EVENTS = 20           # close() hands on at most this many waiting events

# The Windows box's colours, as (red, green, blue).
COLOURS = {
    "light": {"bg": (0xff, 0xff, 0xff), "line": (0xd0, 0xd5, 0xdd), "text": (0x10, 0x18, 0x28),
              "listen": (0x0f, 0x76, 0x6e), "problem": (0xb4, 0x53, 0x09)},
    "dark": {"bg": (0x17, 0x20, 0x33), "line": (0x33, 0x41, 0x55), "text": (0xf1, 0xf5, 0xf9),
             "listen": (0x5e, 0xea, 0xd4), "problem": (0xfb, 0xbf, 0x24)},
}
APPEARANCES = ["NSAppearanceNameAqua", "NSAppearanceNameDarkAqua"]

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


def place(area, content_h):
    """(x, y, w, h) of the box on a screen area (x, y, w, h), in points from the bottom left."""
    left, bottom, width, _height = area
    w = min(BOX_W, width)
    h = max(BOX_MIN_H, min(BOX_MAX_H, content_h))
    return left + (width - w) / 2, bottom + BOX_MARGIN, w, h


def _carbon_step():
    try:
        from . import dictation_macos
    except ImportError:  # loaded as a plain module (tests)
        import dictation_macos
    return dictation_macos._api().next_event


class Box:
    """The word box. Make, step and close it on the main thread; update it from any."""

    def __init__(self):
        from Foundation import NSBundle, NSThread
        if not NSThread.isMainThread():
            raise RuntimeError("the dictation box needs the main thread")
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:        # before AppKit loads: no Dock icon (measured for the pill)
            info["LSUIElement"] = "1"
        import AppKit
        import objc
        self._kit, self._pool = AppKit, objc.autorelease_pool
        self._lock = threading.Lock()
        self._pending = None
        self._closing = False
        self._visible = False
        self._carbon = None         # Carbon's step, once AppKit's event queue has failed
        self._shown = dict(HIDDEN)
        self._area = (0, 0, 0, 0)
        self._colours = COLOURS["light"]
        with self._pool():
            self._app = AppKit.NSApplication.sharedApplication()
            self._app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
            self._app.finishLaunching()     # NSApp.run() would do it; step() runs the events instead
            self._make_panel()

    def _make_panel(self) -> None:
        kit = self._kit
        rect = kit.NSMakeRect(0, 0, BOX_W, BOX_MIN_H)
        panel = kit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, kit.NSWindowStyleMaskBorderless | kit.NSWindowStyleMaskNonactivatingPanel,
            kit.NSBackingStoreBuffered, False)
        panel.setReleasedWhenClosed_(False)     # Python holds it
        panel.setLevel_(kit.NSFloatingWindowLevel)
        panel.setIgnoresMouseEvents_(True)
        panel.setHidesOnDeactivate_(False)      # a panel's default is True, and this app is never active
        panel.setCollectionBehavior_(
            kit.NSWindowCollectionBehaviorCanJoinAllSpaces | kit.NSWindowCollectionBehaviorStationary
            | kit.NSWindowCollectionBehaviorIgnoresCycle | kit.NSWindowCollectionBehaviorFullScreenAuxiliary)
        panel.setOpaque_(False)                 # the corners
        panel.setBackgroundColor_(kit.NSColor.clearColor())
        panel.setHasShadow_(False)
        back = kit.NSBox.alloc().initWithFrame_(rect)
        back.setBoxType_(kit.NSBoxCustom)
        back.setTitlePosition_(kit.NSNoTitle)
        back.setCornerRadius_(CORNER)
        back.setBorderWidth_(1)
        title = kit.NSTextField.wrappingLabelWithString_("")
        title.setFont_(kit.NSFont.boldSystemFontOfSize_(TITLE_PT))
        words = kit.NSTextField.wrappingLabelWithString_("")
        words.setFont_(kit.NSFont.systemFontOfSize_(TEXT_PT))
        for label in (title, words):
            label.setSelectable_(False)         # a wrapping label can be selected by default
        content = panel.contentView()
        for part in (back, title, words):
            content.addSubview_(part)
        self._panel, self._back, self._title, self._words = panel, back, title, words

    # -- any thread --

    def update(self, v: dict) -> None:
        """Show, change or hide the box. Returns at once; the main thread draws at its next step."""
        with self._lock:
            if self._closing:
                return
            waking = self._pending is not None
            self._pending = dict(v)
        if not waking:      # one event carries the newest view, however many updates came first
            try:
                threading.Thread(target=self._wake, name="dictation-box-wake", daemon=True).start()
            except RuntimeError:        # no thread to be had: step() looks again by itself
                log.warning("dictation box: wake failed")

    def _wake(self) -> None:
        kit = self._kit
        try:
            with self._pool():
                make = kit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_
                event = make(kit.NSEventTypeApplicationDefined, kit.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0)
                self._app.postEvent_atStart_(event, True)
        except Exception as exc:  # noqa: BLE001 - step() looks again by itself
            log.warning("dictation box: wake failed: %s", type(exc).__name__)

    # -- the main thread --

    def step(self, seconds) -> None:
        """Wait up to `seconds` for an event, hand it on, and draw the newest view. OSError when
        neither AppKit nor Carbon has events to give any more."""
        with self._pool():      # nothing else empties the main thread's pool
            self._event(seconds)
            self._apply()

    def _event(self, seconds) -> bool:
        """Wait up to `seconds` for one event and hand it on; False when AppKit had none."""
        from Foundation import NSDate, NSDefaultRunLoopMode
        if self._carbon is None:
            try:
                event = self._app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                    self._kit.NSEventMaskAny, NSDate.dateWithTimeIntervalSinceNow_(seconds),
                    NSDefaultRunLoopMode, True)
            except Exception as exc:  # noqa: BLE001 - the shortcut goes on with Carbon's step
                log.warning("dictation box: event queue failed: %s; using Carbon's", type(exc).__name__)
                self._carbon = _carbon_step()
        if self._carbon is not None:
            if self._carbon(seconds) is False:
                raise OSError("the event queue has failed")
            return True
        if event is None:
            return False
        try:
            self._app.sendEvent_(event)
        except Exception as exc:  # noqa: BLE001 - one bad event must not end the shortcut
            log.warning("dictation box: event failed: %s", type(exc).__name__)
        return True

    def close(self) -> None:
        with self._lock:
            already, self._closing = self._closing, True
            self._pending = None
        if already:
            return
        with self._pool():
            self._hide()
            self._panel.close()
            for _ in range(CLOSE_EVENTS):   # no step() comes after this: the window goes now
                if not self._event(0):
                    break

    def _hide(self) -> None:
        if self._visible:
            self._panel.orderOut_(None)
            self._visible = False
            log.info("dictation box: hidden")
        self._shown = dict(HIDDEN)
        self._title.setStringValue_("")
        self._words.setStringValue_("")

    def _apply(self) -> None:
        with self._lock:
            v, self._pending = self._pending, None
        if v is None:
            return
        try:
            if not v.get("show"):
                self._hide()
            elif not (self._visible and v == self._shown):
                self._draw(v)
        except Exception as exc:  # noqa: BLE001 - said by name; the words are written anyway
            log.warning("dictation box: draw failed: %s", type(exc).__name__)

    def _draw(self, v) -> None:
        coming_up = not self._visible
        if coming_up:       # the screen and the colours as the box comes up; it stays there
            self._area = self._screen_area()
            best = self._app.effectiveAppearance().bestMatchFromAppearancesWithNames_(APPEARANCES)
            self._colours = COLOURS["dark" if best == APPEARANCES[1] else "light"]
        colours, title, text = self._colours, v["title"], v["text"]
        self._back.setFillColor_(self._colour(colours["bg"]))
        self._back.setBorderColor_(self._colour(colours["line"]))
        self._title.setTextColor_(self._colour(colours["listen" if title in TITLES.values() else "problem"]))
        self._words.setTextColor_(self._colour(colours["text"]))
        self._title.setStringValue_(title)
        self._words.setStringValue_(text)

        inner = place(self._area, 0)[2] - 2 * PAD_X
        title_h = self._height(self._title, inner)
        words_h = self._height(self._words, inner) if text else 0
        below = words_h + GAP if text else 0        # what is under the title
        x, y, w, h = place(self._area, title_h + below + 2 * PAD_Y)
        rect = self._kit.NSMakeRect
        title_y = h - PAD_Y - title_h
        self._back.setFrame_(rect(0, 0, w, h))
        self._title.setFrame_(rect(PAD_X, title_y, inner, title_h))
        self._words.setFrame_(rect(PAD_X, title_y - below, inner, words_h))
        self._panel.setFrame_display_(rect(x, y, w, h), True)
        self._shown = v
        if coming_up:
            self._panel.orderFrontRegardless()      # shows it; does not activate or make it key
            self._visible = True
            log.info("dictation box: shown")

    def _screen_area(self):
        """The screen with the key window (else the first), without the menu bar and the Dock."""
        screens = self._kit.NSScreen
        screen = screens.mainScreen() or next(iter(screens.screens() or ()), None)
        if screen is None:
            raise OSError("no screen")
        frame = screen.visibleFrame()
        return frame.origin.x, frame.origin.y, frame.size.width, frame.size.height

    def _height(self, field, width) -> int:
        """How high the field's text is when wrapped at `width`."""
        return math.ceil(field.cell().cellSizeForBounds_(self._kit.NSMakeRect(0, 0, width, 10000)).height)

    def _colour(self, rgb):
        return self._kit.NSColor.colorWithSRGBRed_green_blue_alpha_(*(c / 255 for c in rgb), 1.0)
