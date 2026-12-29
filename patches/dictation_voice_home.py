"""Voice state from another voice home, read only (dictation standalone).

The dictation helper runs natively (Windows), while voice mode may run elsewhere (WSL). The
helper then reads that voice's state from its voice home: VOICEMODE_DICTATE_VOICE_HOME, the
voice's base folder (the one that holds ``pill/``), e.g.
``\\\\wsl.localhost\\<distro>\\home\\<user>\\.voicemode``. Unset: no other home is read.

``remote_state(home, now)`` is "listening" while ``pill/listening.json`` says ``until`` is later
than now (and at most 10 s ahead: clock skew after a sleep never blocks long), "muted" while
``pill/mic-mute.json`` says on (or exists but cannot be read: a mute fails closed) or
``pill/paused.json`` is there, else "free". A home that is missing or cannot be reached is free
(ruling R8).

READ ONLY. Nothing in the voice home is written, renamed, deleted, created or chmod-ed. In
particular the local ``is_paused()`` is never called: it deletes a paused.json whose owner pid is
gone, and a WSL pid never exists as seen from Windows.

``HomeReader`` runs each read on its own daemon thread and keeps at most one read in flight per
home, so a ``\\\\wsl.localhost`` read that hangs never piles up threads on repeated presses.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

try:
    from . import voice_pill_state as _st
except ImportError:  # loaded on its own (tests, a script): the module is beside this file
    import voice_pill_state as _st

log = logging.getLogger("voice_mode.dictation")

HOME_SETTING = "VOICEMODE_DICTATE_VOICE_HOME"
SKEW_S = 10.0              # a heartbeat further ahead than this is stale (clock skew)
HOME_ENV_TIMEOUT_S = 1.0   # reading the home's voicemode.env at helper start gives up after this
THREAD_NAME = "dictation-voice-home"


def voice_home(setting=None):
    """The configured voice home (VOICEMODE_DICTATE_VOICE_HOME), or None when unset or empty.
    `setting(name, default)` reads settings (default: voice_pill_state.setting). Not checked
    here: a home that is not there reads as free."""
    read = setting or _st.setting
    raw = (read(HOME_SETTING, None) or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    return Path(raw) if raw else None


def heartbeat(pill, now) -> bool:
    """Whether <pill>/listening.json says the voice server records now (at `now`, epoch seconds),
    at most SKEW_S ahead. Read only."""
    until = _st.listening_until(pill)
    return until is not None and now < until <= now + SKEW_S


def remote_state(home, now=None) -> str:
    """"listening", "muted" or "free" for the voice home `home`, read only. `now`: epoch seconds
    (default: the clock)."""
    now = time.time() if now is None else now
    pill = Path(home) / "pill"
    try:
        os.stat(pill)
    except OSError:          # missing, stopped WSL, no access: free (R8)
        return "free"
    if heartbeat(pill, now):
        return "listening"
    if _st.mic_mute_at(pill)[0]:
        return "muted"
    try:
        os.stat(pill / "paused.json")
        return "muted"
    except FileNotFoundError:
        pass
    except OSError:          # there, but its state cannot be told: a pause fails closed
        return "muted"
    return "free"


class HomeReader:
    """Bounded reads of one voice home: ``start()`` begins a read on a daemon thread and returns
    ``(done, box)``; box["value"] holds the state once done is set. While an earlier read is still
    running (stuck), ``start()`` returns None and starts nothing: the caller counts it as free."""

    def __init__(self, home, now=time.time):
        self.home = Path(home)
        self._now = now
        self._lock = threading.Lock()
        self._busy = None

    def start(self):
        with self._lock:
            if self._busy is not None and not self._busy.is_set():
                return None
            done, box = threading.Event(), {}
            self._busy = done

        def run():
            try:
                box["value"] = remote_state(self.home, self._now())
            except Exception as exc:  # noqa: BLE001 - cannot tell: free (R8)
                log.warning("dictation: voice_home_read_failed %s", type(exc).__name__)
                box["value"] = "free"
            finally:
                done.set()
        try:
            threading.Thread(target=run, name=THREAD_NAME, daemon=True).start()
        except RuntimeError as exc:
            log.warning("dictation: voice_home_thread_failed %s", type(exc).__name__)
            done.set()
            return None
        return done, box


def _read_home_env(home) -> dict:
    return _st.read_env_file(home)


def home_setting(home, name):
    """`name` from the voice home's voicemode.env, or None (missing, unreadable, or slower than
    HOME_ENV_TIMEOUT_S). Read only."""
    return home_setting_read(home, name)[0]


_ENV_READS = {}                  # str(home) -> the done event of its last voicemode.env read
_ENV_READS_LOCK = threading.Lock()


def home_setting_read(home, name):
    """(value, timed_out): home_setting's value, and whether the read was given up as too slow
    (the home may still hold the setting: the caller can read again later). One read per home
    in flight: while an earlier one still hangs (a stuck \\\\wsl.localhost share), none is started
    and the answer is (None, True) at once, so repeated calls never pile up threads."""
    key = str(home)
    box, done = {}, threading.Event()
    with _ENV_READS_LOCK:
        busy = _ENV_READS.get(key)
        if busy is not None and not busy.is_set():
            return None, True
        _ENV_READS[key] = done

    def run():
        try:
            box["env"] = _read_home_env(home)
        except Exception as exc:  # noqa: BLE001 - no setting
            log.warning("dictation: voice_home_env_failed %s", type(exc).__name__)
        finally:
            done.set()
    try:
        threading.Thread(target=run, name=THREAD_NAME + "-env", daemon=True).start()
    except RuntimeError as exc:
        log.warning("dictation: voice_home_thread_failed %s", type(exc).__name__)
        done.set()
        return None, True
    if not done.wait(HOME_ENV_TIMEOUT_S):
        log.warning("dictation: voice_home_env_timeout")
        return None, True
    env = box.get("env")
    return (env.get(name) if isinstance(env, dict) else None), False
