# patches/ptt_listener_linux.py
"""Native Linux (X11) push-to-talk key listener.

Captures the talk key (VOICEMODE_PTT_KEY, default ctrl+space; patches/hotkeys.py names it)
globally via pynput and forwards it straight to
voice-mode's control channel -- but only while the Claude Code terminal window
has focus (checked via ``xdotool``). Key down sends ``hold_start`` at once (the
reply is cut and the mic opens); key up after ``ptt_core.TAP_MAX_S`` (0.8 s)
sends ``hold_release`` (transcribe and answer), sooner it sends ``short_press``,
which the control client turns into a full ``stop`` (back to text mode).

The modifiers must be exactly the key's (Task 7, 2026-12-07): Ctrl+Shift+Space or
Ctrl+Alt+Space (dictation's default) no longer start a Ctrl+Space talk turn. An invalid
setting falls back to Ctrl+Space and the log says why.

Not usable on pure-Wayland desktops (no XWayland); see the design doc's
terminal-keybinding fallback for that case.

**2026-09-05 rewrite.** This used to run its own asyncio relay bus
(``ptt_ipc.PTTEventServer``) and speak to a converse-side bridge we patched in.
Upstream 8.11 shipped a control channel that does the transport properly —
AF_UNIX socket, peer-credential auth, bounded input — so the listener is now a
plain synchronous client of that socket (``ptt_control_client``). No asyncio, no
relay server, no event bus. The whole file got shorter and the failure modes got
smaller: a control channel that is down makes PTT inert rather than wedging a
background server.

Requires ``VOICEMODE_CONTROL_CHANNEL_ENABLED=true`` — upstream's control channel
is opt-in.

Installed into voice_mode/ptt_listener_linux.py by patches/apply.sh.
Run standalone: `python3 -m voice_mode.ptt_listener_linux`
"""
import importlib.util
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import psutil

logger = logging.getLogger("voicemode.ptt_listener_linux")

KEY_SETTING = "VOICEMODE_PTT_KEY"


def _load_hotkeys():
    """patches/hotkeys.py: installed beside this file as voice_mode.hotkeys, or in patches/."""
    try:
        from voice_mode import hotkeys
        return hotkeys
    except ImportError:
        if "vml_hotkeys" in sys.modules:
            return sys.modules["vml_hotkeys"]
        spec = importlib.util.spec_from_file_location("vml_hotkeys", Path(__file__).with_name("hotkeys.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["vml_hotkeys"] = mod   # dataclasses look their module up there
        spec.loader.exec_module(mod)
        return mod


hotkeys = _load_hotkeys()


def setting(name: str):
    """The environment, then ~/.voicemode/voicemode.env (as the pill reads it), else None."""
    try:
        from voice_mode import voice_pill_state as st
        return st.setting(name, None)
    except Exception:  # noqa: BLE001 - not installed (tests, a fresh checkout): the environment
        return os.environ.get(name)


MODIFIER_KEYS = {"ctrl": ("ctrl", "ctrl_l", "ctrl_r"), "alt": ("alt", "alt_l", "alt_r", "alt_gr"),
                 "shift": ("shift", "shift_l", "shift_r"), "cmd": ("cmd", "cmd_l", "cmd_r")}


def modifier_names(keyboard) -> dict:
    """pynput's modifier keys -> "ctrl", "alt", "shift" or "cmd"."""
    out = {}
    for name, attrs in MODIFIER_KEYS.items():
        for attr in attrs:
            key = getattr(keyboard.Key, attr, None)
            if key is not None:
                out[key] = name
    return out


def key_matcher(keyboard, hk):
    """A predicate: is this pynput key the talk key's (not modifier) key?"""
    if hk.key == "space" or hk.key.startswith("f") and len(hk.key) > 1:
        want = getattr(keyboard.Key, hk.key, None)
        return lambda key: want is not None and key == want
    return lambda key: ((getattr(key, "char", None) or "").lower() == hk.key
                        or getattr(key, "vk", None) == ord(hk.key))


class Hotkey:
    """The talk key (default Control-Space) as a down/up pair, fed to a ``ptt_core.PTTKeyState``.

    Pure: ``emit`` gets the action name, ``focused`` says whether the terminal has
    focus. Only a fresh press while focused, with exactly the key's modifiers down, starts a
    cycle; auto-repeat is ignored, and the release ends the cycle wherever focus has gone by then.
    """

    def __init__(self, state, emit, focused, hotkey=None):
        self._state, self._emit, self._focused = state, emit, focused
        self._hk = hotkey if hotkey is not None else hotkeys.parse(hotkeys.TALK_DEFAULT)
        self._mods = set()  # (name, which) of each modifier key down; Ctrl is down while any is
        self._held = False
        # The key seen down with other modifiers (Ctrl+Alt+Space) stays blocked until it goes
        # up: auto-repeat after letting go of Alt is not a press of Ctrl+Space (fix round 1).
        self._blocked = False

    def modifier(self, down: bool, name: str, which=None) -> None:
        """Track each modifier key on its own: with both Ctrl keys down, letting go of one
        leaves Ctrl down (one Boolean for both used to drop the hotkey)."""
        if down:
            self._mods.add((name, which or name))
        else:
            self._mods.discard((name, which or name))

    def ctrl(self, down: bool, which="ctrl") -> None:
        self.modifier(down, "ctrl", which)

    def _exact(self) -> bool:
        return hotkeys.exact(self._hk, {name for name, _ in self._mods})

    def release_held(self, ts: float) -> None:
        """The listener is stopping. If a hold is active, send hold_release so
        the server's hold (mic open) is not left latched. Otherwise nothing."""
        if not self._held:
            return
        self._held = False
        self._state.on_release(ts)
        self._emit("hold_release")

    def key(self, down: bool, ts: float) -> None:
        """The talk key's own key (Space by default) went down or up."""
        if down:
            if self._held or self._blocked:
                return
            if not self._exact():
                self._blocked = True
                return
            if not self._focused():
                return
            self._held = True
            action = self._state.on_press(ts)
        else:
            self._blocked = False
            if not self._held:
                return
            self._held = False
            action = self._state.on_release(ts)
        if action is not None:
            self._emit(action.value)

    space = key   # the default key's name, kept for callers from before Task 7


def is_focused_terminal(terminal_pid: int) -> bool:
    """True if the currently-focused X11 window belongs to terminal_pid."""
    try:
        window = subprocess.run(
            ["xdotool", "getactivewindow"], capture_output=True, text=True,
            timeout=1, check=True,
        ).stdout.strip()
        focused_pid = subprocess.run(
            ["xdotool", "getwindowpid", window], capture_output=True, text=True,
            timeout=1, check=True,
        ).stdout.strip()
        return int(focused_pid) == terminal_pid
    except (FileNotFoundError, subprocess.CalledProcessError, ValueError, subprocess.TimeoutExpired):
        return False


def resolve_terminal_pid(pid: Optional[int] = None) -> Optional[int]:
    """Walks the process tree upward from `pid` (default: this process) and
    returns the oldest ancestor before PID 1 — a best-effort proxy for "the
    terminal emulator that ultimately owns this session" (documented v1
    heuristic; see the design doc's known limitation on ambiguous titles)."""
    try:
        proc = psutil.Process(pid)
        last = proc
        while True:
            parent = last.parent()
            if parent is None or parent.pid <= 1:
                return last.pid
            last = parent
    except psutil.Error:
        return None


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def install_stop_signals() -> None:
    """SIGTERM and SIGHUP stop the listener the way Ctrl-C does, so its finally
    runs and an active hold is released. Main thread only; elsewhere a no-op."""
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _interrupt)
        except ValueError:  # not the main thread
            pass


def run_listener() -> None:
    """Capture the talk key and drive the control channel until interrupted."""
    from pynput import keyboard

    # Deferred: import the voice_mode-installed modules here, not at module
    # level, so the pure functions above stay importable on a fresh checkout
    # before patches/apply.sh has installed them.
    from voice_mode import ptt_core, ptt_control_client

    terminal_pid = resolve_terminal_pid()
    if terminal_pid is None:
        logger.error("Could not resolve terminal PID — PTT listener not starting")
        return

    if not ptt_control_client.available():
        logger.warning(
            "voice-mode control socket at %s is not accepting connections. "
            "PTT will be inert until voice-mode is running with "
            "VOICEMODE_CONTROL_CHANNEL_ENABLED=true.",
            ptt_control_client.socket_path(),
        )

    hk, problem = hotkeys.talk_key(setting(KEY_SETTING))
    label = "+".join(hotkeys.shown(hk))
    if problem:
        logger.warning("%s: %s", KEY_SETTING, problem)
    hotkey = Hotkey(ptt_core.PTTKeyState(), ptt_control_client.on_action,
                    lambda: is_focused_terminal(terminal_pid), hotkey=hk)
    mods = modifier_names(keyboard)
    is_talk_key = key_matcher(keyboard, hk)

    def on_press(key):
        if key in mods:
            hotkey.modifier(True, mods[key], key)
        elif is_talk_key(key):
            hotkey.key(True, time.monotonic())

    def on_release(key):
        if key in mods:
            hotkey.modifier(False, mods[key], key)
        elif is_talk_key(key):
            hotkey.key(False, time.monotonic())

    install_stop_signals()
    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.start()
    logger.info("PTT listener active (%s) -> %s", label, ptt_control_client.socket_path())

    try:
        listener.join()
    except KeyboardInterrupt:
        pass
    finally:
        listener.stop()
        hotkey.release_held(time.monotonic())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_listener()
