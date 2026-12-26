"""Shared state for the voice pill (stdlib only, safe across processes).

Used by the patched voice-mode server, the pill trigger and the pill backend,
which all run on one machine.  Every file lives under ``base`` (default
``<base dir>/pill``, mode 0700), where the base dir is upstream's
``VOICEMODE_BASE_DIR``, else ``~/.voicemode`` -- resolved on every call, never
cached, because FELIX gives each runtime its own.  Writes are atomic (temp file +
os.replace); a missing, corrupt or half-written file reads as empty and never
raises.  On Windows a file another process has open cannot be replaced or
deleted for a moment, so writes and deletes retry, and a file that could not be
read is left alone rather than treated as gone.  Only the pill backend
(``enable_backend_mode``) retries reads, and writes for about half a second;
elsewhere -- the voice server's recording and event loops -- a read happens
once and a write is tried at most twice, with one 25 ms sleep.

Upstream's own files stay where upstream keeps them, in the home folder's
.voicemode whatever the base dir (conch.py:133 the conch, config.py:33
voicemode.env): ``upstream_home()``.  Settings (``setting()``) come from the
process environment first, then that voicemode.env, read as UTF-8 with CRLF
tolerated -- except a setting the pill itself changes, read from where its
change lands (``file_first_setting()``).

Pause is owned by a pid: if the owner dies (or its pid is reused), the pause
is ignored, so a crashed pill can never leave every voice session hanging.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import importlib.util
import json
import logging
import math
import os
import random
import re
import shutil
import socket
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

_MAX_INTERRUPTION_BYTES = 64 * 1024
_KEEP_INTERRUPTIONS = 1000

# Windows sharing violations: a reader's open handle blocks os.replace/unlink.
_RETRIES = 20          # the pill backend: about half a second
_SERVER_ATTEMPTS = 2   # anywhere else (the voice server): one 25 ms sleep at most
_RETRY_S = 0.025
_BACKEND = False       # set by the pill backend's own process only

logger = logging.getLogger("voicemode.voice_pill_state")
_WARNED = set()


def enable_backend_mode(on: bool = True) -> None:
    """For the pill backend's own process, never the voice server's: reads retry, and
    writes retry longer. A sleep there costs nothing; in the server it stalls a turn."""
    global _BACKEND
    _BACKEND = bool(on)


def _warn_once(message: str) -> None:
    if message not in _WARNED:
        _WARNED.add(message)
        logger.warning(message)


def _on_windows() -> bool:
    return sys.platform == "win32"


def _retry_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _retrying(fn, *args):
    """Call fn; on Windows retry a PermissionError (file busy): about half a second in
    the pill backend, else one retry after 25 ms."""
    if not _on_windows():
        return fn(*args)
    attempts = _RETRIES if _BACKEND else _SERVER_ATTEMPTS
    for attempt in range(attempts):
        try:
            return fn(*args)
        except PermissionError:
            if attempt == attempts - 1:
                raise
            _retry_sleep(_RETRY_S)


# -- where things live ------------------------------------------------------

def upstream_home() -> Path:
    """Where upstream keeps the conch and voicemode.env, whatever the base dir."""
    return Path.home() / ".voicemode"


def voicemode_base() -> Path:
    """Upstream's base dir (config.py:545: VOICEMODE_BASE_DIR, variables then ~ expanded).

    From the environment, else from upstream_home()'s voicemode.env (the server loads
    that file into its environment first, config.py:521-527), else ~/.voicemode. Read
    on every call; an empty setting means unset. Limit: upstream also loads project
    .voicemode.env files found walking up from its working folder; the pill backend
    has no session working folder, so those are not followed.
    """
    raw = os.environ.get("VOICEMODE_BASE_DIR") or _env_view().get("VOICEMODE_BASE_DIR")
    if raw:
        return Path(os.path.expanduser(os.path.expandvars(raw)))
    return upstream_home()


def default_base() -> Path:
    return voicemode_base() / "pill"


def env_file(home=None) -> Path:
    """voicemode.env, or upstream's old name .voicemode.env when only that exists."""
    h = Path(home) if home is not None else upstream_home()
    path, old = h / "voicemode.env", h / ".voicemode.env"
    return old if not path.exists() and old.exists() else path


_ENV_CACHE = {}  # path -> (stamp, parsed): re-read only when it changes
# mtime moves on a coarse clock tick, so a file this fresh may change again without
# its stamp changing: read it, but do not cache it.
_ENV_FRESH_NS = 1_000_000_000


def read_env_file(home=None) -> dict:
    """KEY=value pairs from voicemode.env (see _parse_env), a copy the caller may change."""
    return dict(_env_view(home))


def _env_view(home=None) -> dict:
    """The cached parse of voicemode.env, else upstream's old name; never modify it.
    One stat per call when unchanged: the base dir is resolved on every is_paused()."""
    h = Path(home) if home is not None else upstream_home()
    for path in (h / "voicemode.env", h / ".voicemode.env"):
        try:
            info = os.stat(path)
        except OSError:
            continue
        return _cached_parse(path, info)
    return {}


def _read_env_path(path) -> dict:
    try:
        info = os.stat(path)
    except OSError:
        return {}
    return _cached_parse(path, info)


def _cached_parse(path, info) -> dict:
    # The inode catches an atomic replace; ctime any metadata change mtime missed.
    stamp = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    key = str(path)
    hit = _ENV_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    try:
        text = _read_policy(path).decode("utf-8-sig", errors="replace")
    except OSError:
        return {}
    parsed = _parse_env(text)
    if time.time_ns() - info.st_mtime_ns > _ENV_FRESH_NS:
        _ENV_CACHE[key] = (stamp, parsed)
    else:
        _ENV_CACHE.pop(key, None)
    return parsed


def _parse_env(text: str) -> dict:
    """UTF-8 (BOM allowed), CRLF tolerated, comments and ``export`` skipped, surrounding
    quotes dropped, the last assignment wins."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def setting(name: str, default=None, home=None):
    """The process environment first (FELIX passes settings that way), then voicemode.env."""
    if name in os.environ:
        return os.environ[name]
    return _env_view(home).get(name, default)


FALLBACK_VOICE = "am_puck"


def default_voice(home=None) -> str:
    """The voice a session gets with no choice: first of VOICEMODE_VOICES, else
    VOICEMODE_TTS_VOICE, else am_puck."""
    for name in ("VOICEMODE_VOICES", "VOICEMODE_TTS_VOICE"):
        for item in (setting(name, "", home) or "").split(","):
            if item.strip():
                return item.strip()
    return FALLBACK_VOICE


def file_first_setting(name: str, default=None, home=None):
    """For a setting the pill itself changes by writing voicemode.env: the file wins when
    it has the key, and the environment is only the default."""
    file = _env_view(home)
    if name in file:
        return file[name]
    return os.environ.get(name, default)


DICTATE_SETTING = "VOICEMODE_DICTATE"


def dictation_switched_on(home=None) -> bool:
    """VOICEMODE_DICTATE from voicemode.env only (ruling, dictation standalone Task 8 review): the
    sign-in entry never sees a connector's or FELIX's environment, so an environment value could
    only mislead. on or true (any case, quotes and spaces dropped) = on; anything else = off.
    The one reader for the native switch, dictate run, the control channel and this module."""
    word = (_env_view(home).get(DICTATE_SETTING) or "").strip().strip("\"'").strip().lower()
    return word in ("on", "true")


def pill_enabled(home=None) -> bool:
    return (setting("VOICEMODE_PILL", "", home) or "").strip().lower() == "true"


def _base(base) -> Path:
    b = Path(base) if base is not None else default_base()
    # Best effort: is_paused() runs in the recording loop and must not raise.
    # A real write fails later, on its own, where the caller can handle it.
    try:
        b.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(b, 0o700)
    except OSError:
        pass
    return b


def _sub(base, name: str) -> Path:
    d = _base(base) / name
    d.mkdir(mode=0o700, exist_ok=True)
    return d


# -- process identity -------------------------------------------------------

def process_start(pid: int) -> str | None:
    """Opaque start-time token for pid, or None if the process is gone."""
    if _on_windows():
        # OpenProcess + GetProcessTimes; never ps, /proc or os.kill(pid, 0).
        try:
            return _control_transport().process_start_time(int(pid))
        except (OSError, ValueError, AttributeError):
            return None
    try:
        if sys.platform.startswith("linux"):
            with open(f"/proc/{int(pid)}/stat", "rb") as f:
                data = f.read().decode("ascii", "replace")
            # comm may contain spaces/parens: fields resume after the last ')'.
            # starttime is field 22 overall = index 19 after state (field 3).
            return data[data.rindex(")") + 2:].split()[19]
        # lstart prints local time in the caller's locale: pin both, or the same process gets a
        # different token from a process with another TZ (or after the zone changes).
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(int(pid))],
            capture_output=True, text=True, timeout=5,
            env={**os.environ, "TZ": "UTC", "LC_ALL": "C"},
        ).stdout.strip()
        return out or None
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def pid_exists(pid) -> bool:
    """Is there a process with this pid? Never os.kill(pid, 0) on Windows: it terminates."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _on_windows():
        return windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def pid_gone(pid) -> bool:
    """True only on a positive answer that no process has this pid; an error or an answer that
    cannot be had is False. For deleting state: process_start and pid_exists both read an error
    as "gone", and on Windows both go through the same OpenProcess call, so together they deleted
    a live chat's choice on one transient failure (review minor 5, 2026-12-07)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _on_windows():
        try:
            return _control_transport().process_gone(int(pid)) is True
        except (OSError, ValueError, AttributeError):   # AttributeError: an older transport
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _identity(pid) -> dict:
    """The start token to record for pid. When it cannot be read just now (ps or OpenProcess
    failed), the record says so with "start_unknown", so a reader can tell a transient failure
    from a record that never had a start (Talos re-review, 2026-11-13)."""
    start = process_start(pid)
    return {"start": start} if start is not None else {"start": None, "start_unknown": True}


def _not_same_reason(pid, start, start_unknown=False):
    """None if pid is the process recorded; else why not. A record without a start time never
    matches, so a reused pid cannot inherit it, unless it says the start was unknown when it
    was written: then, as when only the current start is unknown (ps failed), an alive pid is
    kept. Unknown is not "another process" (get_override's rule); losing a live session or
    Pause is worse."""
    cur = process_start(pid)  # first, as before: same spawns on a Mac as before
    if start is None and not start_unknown:
        return "no start token recorded"
    if start is None:
        return None if pid_exists(pid) else "process gone"
    if cur is not None:
        return None if cur == start else f"start token differs: stored {start!r}, now {cur!r}"
    return None if pid_exists(pid) else "process gone"


def _alive_same(pid, start, start_unknown=False) -> bool:
    return _not_same_reason(pid, start, start_unknown) is None


prune_log = None  # the backend sets a function here; it reports each session file deleted


def windows_pid_alive(pid: int) -> bool:
    """Liveness on Windows: a live process we may query, or one we may not (it exists)."""
    try:
        return bool(_control_transport().process_alive(int(pid)))
    except (OSError, ValueError, AttributeError):
        return False


# -- file helpers -----------------------------------------------------------

def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        _retrying(os.replace, tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_json(path: Path, obj) -> None:
    _write_atomic(path, json.dumps(obj))


def _read_bytes(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _read_policy(path) -> bytes:
    """One read, or retried reads in the pill backend only (see enable_backend_mode)."""
    return _retrying(_read_bytes, path) if _BACKEND else _read_bytes(path)


def _read_json_state(path: Path, want=dict):
    """(object, status): status is ok, missing, invalid (corrupt or the wrong shape) or
    unreadable (it exists but could not be read: busy on Windows, or no access)."""
    try:
        raw = _read_policy(path)
    except FileNotFoundError:
        return want(), "missing"
    except OSError:
        return want(), "unreadable"
    try:
        obj = json.loads(raw.decode("utf-8"))
    except ValueError:
        return want(), "invalid"
    return (obj, "ok") if isinstance(obj, want) else (want(), "invalid")


def _read_json(path: Path, want=dict):
    return _read_json_state(path, want)[0]


def _unlink(path: Path) -> None:
    try:
        _retrying(os.unlink, path)
    except OSError:
        pass


# -- sessions ---------------------------------------------------------------

def _session_path(pid, base) -> Path:
    return _sub(base, "sessions") / f"{int(pid)}.json"


_UNSET = object()


def register_session(pid: int, label: str, voice: str | None, base=None, own=_UNSET) -> None:
    """own: the voice the session passed itself (per chat; None for none or the install's
    default), recorded as "own_voice" only when given."""
    _write_json(_session_path(pid, base), {
        "pid": int(pid), "label": label, "voice": voice,
        **_identity(pid), "started_at": time.time(),
        "last_voice_at": None,
        **({} if own is _UNSET else {"own_voice": own}),
    })


def touch_session(pid: int, voice: str | None = None, base=None,
                  label: str | None = None, own=_UNSET) -> None:
    path = _session_path(pid, base)
    s = _read_json(path)
    if not s:
        return
    s["last_voice_at"] = time.time()
    if voice is not None:
        s["voice"] = voice
    if label is not None:
        s["label"] = label
    if own is not _UNSET:
        s["own_voice"] = own
    _write_json(path, s)


def own_voice(pid: int, base=None) -> str | None:
    """The voice the session passed itself on its last turn (per chat), else None."""
    voice = _read_json(_session_path(pid, base)).get("own_voice")
    return voice if isinstance(voice, str) and voice else None


def set_session_label(pid: int, label: str, base=None) -> None:
    """The session's label now (voice_session_name), without counting as a voice turn."""
    path = _session_path(pid, base)
    s = _read_json(path)
    if s and isinstance(label, str) and label and s.get("label") != label:
        s["label"] = label
        _write_json(path, s)


def mark_stopped(pid: int, stopped: bool, base=None) -> None:
    """A stopped session stays listed: the pill closes only when its server exits."""
    path = _session_path(pid, base)
    s = _read_json(path)
    if s:
        s["stopped"] = stopped
        _write_json(path, s)


def unregister_session(pid: int, base=None) -> None:
    _unlink(_session_path(pid, base))
    _unlink(_barge_told_path(pid, base))  # voice again: say it again, as before
    _unlink(_helpers_told_path(pid, base))
    _unlink(_voice_asked_path(pid, base))


def live_sessions(base=None) -> list[dict]:
    out = []
    for path in sorted(_sub(base, "sessions").glob("*.json")):
        s, status = _read_json_state(path)
        if status == "unreadable":  # busy for a moment, or no access: never delete it
            continue
        pid = s.get("pid")
        why = ("pid is not an integer" if not isinstance(pid, int)
               else _not_same_reason(pid, s.get("start"), s.get("start_unknown") is True))
        if why:
            if prune_log:
                try:
                    prune_log(f"pruned session {path.name} (pid {pid!r}): {why}")
                except Exception:
                    pass
            _unlink(path)
            if isinstance(pid, int):  # a reused pid must not inherit these
                set_override(pid, None, None, base)
                take_stop(pid, base)
                _unlink(_barge_told_path(pid, base))
                _unlink(_helpers_told_path(pid, base))
                _unlink(_voice_asked_path(pid, base))
            continue
        out.append({k: s.get(k) for k in
                    ("pid", "label", "voice", "started_at", "last_voice_at", "stopped")})
    return out


# -- stop flag --------------------------------------------------------------

def request_stop(pid: int, base=None) -> None:
    """The time pressed is written in the file: enter() drops a stop from before its turn
    began (FELIX #2094: a Stop between turns cancelled the next turn, hours later)."""
    _write_atomic(_sub(base, "stop") / str(int(pid)), repr(time.time()))


def stop_time(pid: int, base=None):
    """When the stop for pid was pressed, or None if there is none. An old empty file
    (written before the time was) falls back to its mtime."""
    path = _sub(base, "stop") / str(int(pid))
    try:
        raw = _read_policy(path).decode("utf-8", "replace").strip()
        return float(raw) if raw else path.stat().st_mtime
    except (OSError, ValueError):
        try:
            return path.stat().st_mtime
        except OSError:
            return None


STOP_WINDOW_SETTING = "VOICEMODE_PILL_STOP_WINDOW_S"
STOP_WINDOW_DEFAULT = 30.0


def stop_window(home=None) -> float:
    """Seconds before a turn in which a pill Stop still ends it (0 = only a Stop pressed
    during the turn). 30 s covers the 3-20 s the assistant takes to write its next reply
    in a voice loop; a Stop older than that was for something that has ended."""
    try:
        v = float(setting(STOP_WINDOW_SETTING, "", home) or "x")
    except (TypeError, ValueError):
        return STOP_WINDOW_DEFAULT
    return v if math.isfinite(v) and v >= 0 else STOP_WINDOW_DEFAULT


def drop_stale_stop(pid: int, since: float, base=None) -> bool:
    """Consume a stop pressed more than stop_window() before `since` (the start of this
    turn). True if one was dropped."""
    t = stop_time(pid, base)
    return t is not None and t < since - stop_window() and take_stop(pid, base)


def stop_requested(pid: int, base=None) -> bool:
    """Is a stop waiting for pid? Looks only: take_stop consumes it."""
    return (_sub(base, "stop") / str(int(pid))).exists()


def take_stop(pid: int, base=None) -> bool:
    try:
        _retrying(os.unlink, _sub(base, "stop") / str(int(pid)))
        return True
    except OSError:
        return False


# -- pause ------------------------------------------------------------------

def set_paused(on: bool, owner_pid: int, base=None) -> None:
    path = _base(base) / "paused.json"
    if on:
        _write_json(path, {"owner": int(owner_pid), **_identity(owner_pid)})
    else:
        _unlink(path)


def is_paused(base=None) -> bool:
    path = _base(base) / "paused.json"
    p, status = _read_json_state(path)
    if status == "unreadable":
        # Not known to be paused, and not known to be stale: keep the file.
        return False
    if not p:
        return False
    owner = p.get("owner")
    if isinstance(owner, int) and _alive_same(owner, p.get("start"), p.get("start_unknown") is True):
        return True
    # Remove it: on non-Linux every owner check spawns ps, and the recording loop
    # calls this each chunk, so a crashed pill must cost one spawn, not one per chunk.
    # One attempt, no retry sleeps: this is the recording loop.
    try:
        os.unlink(path)
    except OSError:
        pass
    return False


async def wait_while_paused(until=None, poll: float = 0.25, base=None) -> None:
    """Sleep until resume, or until the optional until() says to stop waiting."""
    while is_paused(base) and not (until is not None and until()):
        await asyncio.sleep(poll)


def mic_mute_state(base=None) -> tuple[bool, int]:
    """Mute only VoiceMode's input. The revision invalidates audio captured across a toggle."""
    return mic_mute_at(_base(base))


def mic_mute_at(pill) -> tuple[bool, int]:
    """mic_mute_state of the pill folder `pill`, read only: no folder is created or changed
    (a dictation helper reads another OS's voice home with it)."""
    value, status = _read_json_state(Path(pill) / "mic-mute.json")
    if status == "missing":
        return False, 0
    if status != "ok" or type(value.get("on")) is not bool or type(value.get("revision")) is not int:
        return True, -1  # don't reopen a microphone when a saved mute cannot be read
    return value["on"], value["revision"]


def set_mic_muted(on: bool, base=None) -> None:
    root = _base(base)
    before, revision = mic_mute_state(root)
    if before != on or revision < 0:
        _write_json(root / "mic-mute.json", {"on": on, "revision": time.time_ns()})
    if on:
        _unlink(root / "barge_preroll.bin")


def mic_muted(base=None) -> bool:
    return mic_mute_state(base)[0]


# -- listening heartbeat (dictation standalone) -------------------------------
# While the recording loop listens, the voice server writes <base>/pill/listening.json =
# {"until": now + 2.0}, at most every 0.5 s, and removes it when the loop ends. A dictation
# helper on the other side of the WSL boundary only reads it. If the server dies, the file goes
# stale and the helper's block ends within 2 s. No audio, no words: one number.
LISTENING_BEAT_EVERY_S = 0.5
LISTENING_BEAT_TTL_S = 2.0
_LISTEN_LAST = {}  # file path -> time of the last write attempt, failed or not


def listening_beat(base=None, now=time.time) -> None:
    """Write the heartbeat unless one was attempted in the last 0.5 s: never raises, logs
    nothing per call. A throttled call touches no file or folder."""
    try:
        path = (Path(base) if base is not None else default_base()) / "listening.json"
        t = now()
        last = _LISTEN_LAST.get(str(path))
        if last is not None and 0 <= t - last < LISTENING_BEAT_EVERY_S:
            return
        _LISTEN_LAST[str(path)] = t
        _write_json(_base(base) / "listening.json", {"until": t + LISTENING_BEAT_TTL_S})
    except Exception as e:
        _warn_once(f"listening heartbeat not written: {type(e).__name__}")


class ListeningBeat:
    """A daemon thread that beats every 0.5 s from start() until stop(), whichever recording
    path runs (VAD loop or the fixed-length fallback). stop() ends the thread within the
    wait it is in (it waits on an event, not a sleep), then removes the file."""

    def __init__(self, base=None):
        self._base_arg = base
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="vml-listening-beat", daemon=True)

    def _run(self):
        try:
            while not self._stop.wait(LISTENING_BEAT_EVERY_S):
                listening_beat(self._base_arg)
        except BaseException:
            return

    def start(self):
        listening_beat(self._base_arg)  # the first beat is written before start() returns
        try:
            self._thread.start()
        except Exception as e:
            _warn_once(f"listening heartbeat thread not started: {type(e).__name__}")
        return self

    def stop(self):
        try:
            self._stop.set()
            if self._thread.is_alive() and self._thread is not threading.current_thread():
                self._thread.join(1.0)
        except Exception:
            pass
        listening_end(self._base_arg)


def start_listening_beat(base=None) -> ListeningBeat:
    """Start the heartbeat thread; the caller stops it in a finally."""
    return ListeningBeat(base).start()


def listening_end(base=None) -> None:
    """The recording loop ended: remove the heartbeat; a missing file is fine."""
    try:
        path = _base(base) / "listening.json"
        _LISTEN_LAST.pop(str(path), None)
        _unlink(path)
    except Exception as e:
        _warn_once(f"listening heartbeat not removed: {type(e).__name__}")


def listening_until(base) -> "float | None":
    """The heartbeat's end time, or None when missing or unreadable. Reads only: a stale
    file is left for the voice server to replace or remove."""
    obj, status = _read_json_state(Path(base) / "listening.json")
    until = obj.get("until") if status == "ok" else None
    if isinstance(until, bool) or not isinstance(until, (int, float)) or not math.isfinite(until):
        return None
    return float(until)


MIC_MUTED_NOTE = "Microphone muted in the voice pill."


def mute_control(action: str = "status", base=None) -> str:
    """Shared status and recovery for the pill, MCP tool and CLI."""
    if action not in ("status", "on", "off"):
        raise ValueError("Use mute status, on or off.")
    if action != "status":
        set_mic_muted(action == "on", base)
    on, revision = mic_mute_state(base)
    if revision < 0:
        return f"{MIC_MUTED_NOTE} The saved mute setting is unreadable or invalid; input stays closed."
    return MIC_MUTED_NOTE if on else "VoiceMode microphone is unmuted."


# A muted listen gives up the voice floor (Robert, 2026-11-29). converse sets its turn's Conch here
# (patch_mic_mute.py) right after building it; listen_and_transcribe, awaited in the same task,
# reads it back. A context variable: every MCP call is a task of its own, so a turn never sees
# another call's Conch. That the floor did not come back is marked on the Conch itself
# (_vml_floor_lost): a value set in a context variable would not reach a caller in another task.
_TURN_CONCH = contextvars.ContextVar("vml_turn_conch", default=None)
MUTE_FLOOR_NOTE = ("The microphone was unmuted, but the voice floor did not come back in time: "
                   "another session kept it. Call converse again to continue.")


def set_turn_conch(conch) -> None:
    """This turn's upstream Conch (None: the turn holds no floor, e.g. skip_conch)."""
    _TURN_CONCH.set(conch)


def _upstream_number(name: str, default: float) -> float:
    """voice_mode.config.<name> when the server has loaded it, else default."""
    value = getattr(sys.modules.get("voice_mode.config"), name, None)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def mute_wait_timeout() -> float:
    """How long a listen waits on a muted mic: upstream's pause bound (VM-1697,
    VOICEMODE_CONTROL_PAUSE_TIMEOUT, 300 s; 0 = no bound, as upstream)."""
    return _upstream_number("CONTROL_PAUSE_TIMEOUT", 300.0)


def floor_wait_timeout() -> float:
    """How long an unmuted listen waits to get the floor back: upstream's own wait for the
    conch (VOICEMODE_CONCH_TIMEOUT, 300 s)."""
    return _upstream_number("CONCH_TIMEOUT", 300.0)


def mute_stop_note(base=None) -> str:
    """For a turn the mute ended: the muted note, or that the floor did not come back."""
    if mic_muted(base):
        return MIC_MUTED_NOTE
    return MUTE_FLOOR_NOTE if getattr(_TURN_CONCH.get(), "_vml_floor_lost", False) is True else ""


async def _take_floor_back(conch, until, timeout, interval) -> bool:
    """Upstream's wait for the conch, as converse does it: try_acquire; else join the waiter
    queue (ConchQueue.register, visible in `voicemode conch status`) and poll try_acquire, which
    is grant-aware (FIFO) and deregisters on success. A Stop or the timeout ends it."""
    if conch.try_acquire():
        return True
    if conch.session_id is None:
        conch.session_id = f"converse-{os.getpid()}"
    queue = None
    try:
        from voice_mode.conch_queue import ConchQueue
        ConchQueue.register(conch.session_id, agent=conch.agent_name, project_path=conch.project_path,
                            voice=getattr(conch, "voice", None), pid=os.getpid())
        queue = ConchQueue
    except Exception as e:  # noqa: BLE001 - as converse: the queue must never break the lock
        _warn_once(f"mic mute: conch queue register failed ({e}); polling without a queue entry")
    started = time.monotonic()
    try:
        while not until() and not (timeout and time.monotonic() - started >= timeout):
            await asyncio.sleep(interval)
            if conch.try_acquire():
                return True
        return False
    finally:
        if queue is not None and not conch._acquired:
            try:
                queue.deregister(conch.session_id)
            except Exception:  # noqa: BLE001
                pass


async def wait_for_mic(until, poll: float = 0.08, base=None, conch=None, timeout=None,
                       floor_timeout=None, interval=None, pid=None) -> str:
    """Wait until the mic may open: neither muted nor paused, or until() (a Stop) says stop.
    Returns "open", "stopped", "timeout" (muted past mute_wait_timeout()), "no_floor" or
    "voice_off".

    "voice_off": the pill's Voice off reached this session (pid, default this process) as the
    stop file, which it writes when the session does not hold the conch, as a muted wait that gave
    its floor away does not (Talos on FELIX #2219). It is checked first on every pass, so a
    pending Voice off ends a listen that is waiting, muted or not (also paused, or one that finds
    the file on entry; review 2026-12-07). The stop is consumed, and wins over an unmute seen at
    the same time, so the stopped turn does not listen.

    While the listen waits only because of mute (muted, not paused), the turn's conch, if it
    holds one, is released with upstream's Conch.release (the next waiter is granted), so other
    sessions can speak. Once unmuted it is taken back through upstream's queue before the mic
    opens; not back within floor_wait_timeout() gives "no_floor". Pause keeps the floor, as before.
    conch / timeout / floor_timeout / interval default to the turn's Conch and upstream's values."""
    conch = conch if conch is not None else _TURN_CONCH.get()
    timeout = mute_wait_timeout() if timeout is None else timeout
    pid = os.getpid() if pid is None else pid
    released, muted_since, result = False, None, "open"
    while True:
        if until():
            result = "stopped"
            break
        if take_stop(pid, base):
            logger.info("mic mute: Voice off while the listen waited; ending the turn")
            result = "voice_off"
            break
        muted, paused = mic_muted(base), is_paused(base)
        if not (muted or paused):
            break
        if muted:
            muted_since = time.monotonic() if muted_since is None else muted_since
            if timeout and time.monotonic() - muted_since >= timeout:
                logger.info("mic mute: muted for %.0f s; ending the turn", timeout)
                result = "timeout"
                break
            if not paused and not released and conch is not None and getattr(conch, "_acquired", False):
                try:
                    conch.release(hold=False)
                    released = True
                    logger.info("mic mute: the voice floor is released while the mic is muted")
                except Exception as e:  # noqa: BLE001 - keeping the floor is the old behaviour
                    _warn_once(f"mic mute: could not release the voice floor: {e}")
        else:
            muted_since = None
        await asyncio.sleep(poll)
    if released and result == "open":
        back = await _take_floor_back(
            conch, lambda: until() or stop_requested(pid, base),
            floor_wait_timeout() if floor_timeout is None else floor_timeout,
            _upstream_number("CONCH_CHECK_INTERVAL", 0.5) if interval is None else interval)
        if take_stop(pid, base):   # Voice off while it waited for the floor (back or not)
            if back:
                conch.release(hold=False)
            logger.info("mic mute: Voice off while the floor was taken back; ending the turn")
            return "voice_off"
        if not back:
            result = "stopped" if until() else "no_floor"
            if result == "no_floor":
                conch._vml_floor_lost = True
                logger.info("mic mute: the voice floor did not come back; ending the turn")
    return result


# -- per-session voice/language override ------------------------------------

def _override_path(pid, base) -> Path:
    return _base(base) / f"override-{int(pid)}.json"


def set_override(pid: int, voice: str | None, language: str | None, base=None,
                 assigned: str | None = None, ask: bool = False) -> None:
    """Recorded with the process start, so a reused pid cannot inherit the choice: voice_stop
    unregisters the session but leaves the override, and the session may come back.

    assigned="random" marks a voice the server picked (per chat), ask=True that the session
    should ask the user once whether it suits; a choice the user makes is written without
    them. get_override returns voice and language only."""
    path = _override_path(pid, base)
    data = {k: v for k, v in (("voice", voice), ("language", language)) if v}
    if data:
        extra = {"assigned": assigned, "ask": bool(ask)} if assigned else {}
        _write_json(path, {**data, **extra, "start": process_start(pid)})
    else:
        _unlink(path)


def get_override(pid: int, base=None) -> dict:
    """{voice, language} chosen for this process, or {} (and the file removed) when the
    pid now belongs to another process. A file without a start, from before, is dropped."""
    path = _override_path(pid, base)
    data, status = _read_json_state(path)
    if status != "ok":
        return {}
    if "start" not in data:
        _unlink(path)
        return {}
    now = process_start(pid)
    if now is None and data["start"] is not None:   # ps / OpenProcess failed just now:
        return {}                                    # unknown is not "another process"
    if data["start"] is None and now is not None:
        # set_override could not read the start then; this is the same process we cannot
        # tell apart from another, so keep the choice and record the start from now on.
        _write_json(path, {**data, "start": now})
    elif data["start"] != now:
        _unlink(path)
        return {}
    return {k: data[k] for k in ("voice", "language") if data.get(k)}


# The pill's last choice, machine-wide (FELIX-MAC, 2026-11-18): the pill starts with a chat's
# first converse, so a choice made in it lands after that call resolved its voice. The backend
# writes every choice it applies here, and a session with no override of its own yet uses it.
REMEMBER_LAST_SETTING = "VOICEMODE_PILL_REMEMBER_LAST"            # default true
FOLLOWS_LANGUAGE_SETTING = "VOICEMODE_PILL_VOICE_FOLLOWS_LANGUAGE"  # default true
_OFF = ("false", "0", "no", "off")


def _setting_on(name: str, home=None) -> bool:
    return (setting(name, "", home) or "").strip().strip('"').lower() not in _OFF


def _last_choice_path(base) -> Path:
    return _base(base) / "last_choice.json"


def set_last_choice(voice: str | None, language: str | None, base=None) -> None:
    _write_json(_last_choice_path(base),
                {k: v for k, v in (("voice", voice), ("language", language)) if v})


def get_last_choice(base=None) -> dict:
    """{voice, language} last chosen in the pill, or {}; a missing or corrupt file is {}."""
    data, status = _read_json_state(_last_choice_path(base))
    if status != "ok":
        return {}
    return {k: data[k] for k in ("voice", "language") if isinstance(data.get(k), str) and data[k]}


def _override_in_force(pid, base, own: bool) -> dict:
    """pid's override, or {} when the session passes a voice of its own (own) and the override
    was not chosen for it: one kept by keep_other_chats or a random one (see _choice)."""
    override = get_override(pid, base)
    if own and override and _read_json(_override_path(pid, base)).get("assigned") in ("kept", "random"):
        return {}
    return override


def _choice(pid, base, home, own: bool) -> dict:
    """own: per chat, the session passes a voice of its own (Robert, 2026-11-29). Then only a
    choice made for it counts: an override kept for it by keep_other_chats (a copy of what it
    followed) is not, a random voice it got while it passed none is not (its own voice beats
    random), and the pill's last choice is not."""
    override = _override_in_force(pid, base, own)
    if own:
        return override
    if override or not _setting_on(REMEMBER_LAST_SETTING, home):
        return override
    return get_last_choice(base)


def pill_choice(pid: int, base=None, home=None) -> dict:
    """This session's override; without one, the pill's last choice (unless
    VOICEMODE_PILL_REMEMBER_LAST=false). Per chat, a session that passed a voice of its own on
    its last turn follows only a choice made for it, never the last choice. The one resolver
    for the voice, the language note, the speech-recognition language, the window and a
    partial change in the pill."""
    return _choice(pid, base, home, voice_per_chat(home) and own_voice(pid, base) is not None)


def _explicit(voice) -> bool:
    """A voice the caller chose: converse passes TTS_VOICES[0] when it was given none."""
    return bool(voice) and voice != _install_default()


def _language_from_id(voice):
    """voice_languages.language_from_id (the one shared table), or None when it is absent."""
    global _LANGUAGES
    if _LANGUAGES is None:
        _LANGUAGES = False
        try:
            if __package__:
                from . import voice_languages as mod
            else:
                path = Path(__file__).with_name("voice_languages.py")
                spec = importlib.util.spec_from_file_location("_vml_voice_languages", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
            _LANGUAGES = mod.language_from_id
        except Exception:  # noqa: BLE001 - unknown language: the pill's voice wins, as before
            _warn_once("voice pill: voice_languages not found; the pill's voice replaces every voice")
    return _LANGUAGES(voice) if _LANGUAGES else None


def _install_default() -> str | None:
    """The voice converse uses with none given: its own TTS_VOICES[0] (it imports the name
    from config at start, converse.py:61), else config's, when the server has loaded them;
    else default_voice() from the settings."""
    for name in ("voice_mode.tools.converse", "voice_mode.config"):
        voices = getattr(sys.modules.get(name), "TTS_VOICES", None)
        if isinstance(voices, (list, tuple)) and voices and isinstance(voices[0], str):
            return voices[0]
    return default_voice()


_LANGUAGES = None
_KEPT_NOTES = {}  # pid -> note for this turn's result: the caller's voice was kept


def effective_voice(pid: int, voice: str | None, base=None) -> str | None:
    """The voice to speak with. The pill's voice replaces the caller's when the caller passed
    none or one of the same language; also when either language is unknown. A caller voice
    of another language is kept (the voice follows the language of the text), the install's
    default included, and the turn's result says so. Replace always:
    VOICEMODE_PILL_VOICE_FOLLOWS_LANGUAGE=false.

    Per chat, a caller voice other than the install's default is the session's own (Robert,
    2026-11-29): the pill's last choice never replaces it, a choice made in the pill for this
    session does. Any such choice, with a language (a language switch) or without, still gives
    way for that turn to a caller voice of another language, as above: a voice never speaks
    text of another language than the caller's voice indicates (FELIX #1910)."""
    _KEPT_NOTES.pop(pid, None)
    own = voice_per_chat() and _explicit(voice)
    choice = _choice(pid, base, None, own)
    pinned = choice.get("voice")
    if not pinned:
        return voice
    if not voice or voice == pinned or not _setting_on(FOLLOWS_LANGUAGE_SETTING):
        return pinned
    own, chosen = _language_from_id(voice), _language_from_id(pinned)
    if own is None or chosen is None or own == chosen:
        return pinned
    _KEPT_NOTES[pid] = (
        f"\n\nSpoken with your voice {voice} ({own}), not the pill's {pinned} ({chosen}): "
        f"the voice follows the language of your text. For {chosen} text pass no voice, "
        f"or a {chosen} voice.")
    return voice


def language_note(pid: int, base=None) -> str:
    """Text for the agent, not spoken: a voice speaks only its own language."""
    language = pill_choice(pid, base).get("language")
    if not language:
        return ""
    return f"\n\nThe user selected {language}. Write your next messages in {language}."


# -- beeps switch, machine-wide ---------------------------------------------

def set_beeps(on: bool, base=None) -> None:
    _write_json(_base(base) / "beeps.json", {"on": bool(on)})


def beeps_choice(base=None) -> bool | None:
    """The pill's choice, or None if none was made and the env setting still decides."""
    on = _read_json(_base(base) / "beeps.json").get("on")
    return on if isinstance(on, bool) else None


def effective_beeps(enabled: bool | None, base=None) -> bool | None:
    """Off silences everything. On beats the env, not a caller's own False: a voice cut
    skips its chime on purpose."""
    choice = beeps_choice(base)
    if choice is None or enabled is False:
        return enabled
    return choice


BARGE_ON_NOTE = ("Interrupt by voice is on: the user can talk over you to stop you. Tell them "
                 "once, in a few words, that they can switch it off or on at any time by asking "
                 "(the voice_barge tool) or in the voice pill.")
# auto listens only while the output route is headphones (voice_barge.output_route).
BARGE_AUTO_NOTE = ("Interrupt by voice is on while the user listens on headphones: then they "
                   "can talk over you to stop you; on speakers it does not listen. Tell them "
                   "once, in a few words, that they can switch it off or on at any time by "
                   "asking (the voice_barge tool) or in the voice pill.")
BARGE_OFF_NOTE = ("Interrupt by voice is off. Tell the user once, in a few words, that they can "
                  "switch it on or off at any time by asking (the voice_barge tool) or in the "
                  "voice pill.")


def capture_backend() -> str | None:
    """How voice barge-in can hear the mic: "parec" (PulseAudio/PipeWire, Linux and WSL),
    else "sounddevice" (PortAudio, Windows and macOS), else None. Found, not imported:
    loading PortAudio here would cost every caller."""
    if shutil.which("parec") is not None:
        return "parec"
    if importlib.util.find_spec("sounddevice") is not None:
        return "sounddevice"
    return None


def barge_mode(home=None) -> str | None:
    """"on", "off" or "auto" for interrupt by voice, or None where it cannot run (no mic
    reader). auto (Robert, 2026-11-10): the trigger runs, and listens only while the
    output route is headphones (voice_barge.output_route), decided at each stretch.

    voicemode.env wins when it sets VOICEMODE_VOICE_BARGE: the switch writes it while the
    server runs, and the server's environment is from start-up. Without the key, the
    environment decides: FELIX passes the setting there and writes no file."""
    if capture_backend() is None:
        return None
    settings = read_env_file(home)
    value = settings.get("VOICEMODE_VOICE_BARGE")
    if value is None:
        value = os.environ.get("VOICEMODE_VOICE_BARGE", "")
    value = value.strip().strip('"').lower()
    return {"true": "on", "auto": "auto"}.get(value, "off")


def barge_state(home=None) -> bool | None:
    """Whether the trigger should run (on or auto), or None where it cannot run."""
    mode = barge_mode(home)
    return None if mode is None else mode in ("on", "auto")


def _barge_told_path(pid, base) -> Path:
    return _sub(base, "barge_told") / str(int(pid))


def _barge_note_once(pid: int, base) -> str:
    """Said once per session, at its first turn (Robert, 2026-11-05).

    That it was said is kept in its own marker file, holding the session's start token,
    never in the session record: rewriting the record here would wipe a Stop the pill
    wrote meanwhile. A reused pid has another start token, so it is told again."""
    s = _read_json(_session_path(pid, base))
    if not s:
        return ""
    token = json.dumps(s.get("start"))
    marker = _barge_told_path(pid, base)
    try:
        if _read_policy(marker).decode("utf-8", "replace") == token:
            return ""
    except OSError:
        pass
    mode = barge_mode()
    if mode is None:
        return ""
    _write_atomic(marker, token)
    note = {"on": BARGE_ON_NOTE, "auto": BARGE_AUTO_NOTE}.get(mode, BARGE_OFF_NOTE)
    return "\n\n" + note


# Windows VM, 2026-11-29 (n=1): a helper killed because its job forbade breakaway was silently
# missing. vml_supervisor.failures keeps one record per helper kind (<kind>.json: code, reason,
# time, next_step) in the folder this setting names; voicemode_native.py sets it for voice-mode.
# Read from the real environment only (trusted_env): its text goes to the agent.
HELPER_FAILURES_SETTING = "VOICEMODE_HELPER_FAILURES_DIR"
HELPER_NAMES = {"pill": "the voice pill", "ptt": "push-to-talk", "barge": "interrupt by voice",
                "dictation": "dictation"}


def _helpers_told_path(pid, base) -> Path:
    return _sub(base, "helpers_told") / str(int(pid))


def _helper_wanted(kind: str) -> bool:
    """Its setting is on (as voicemode_native.optional_services reads it): a record of a helper
    that is off now is not news. Other kinds are taken as wanted."""
    if kind == "pill":
        return pill_enabled()
    if kind == "ptt":
        return (setting("VOICEMODE_PTT_ENABLED", "") or "").strip().strip("\"'").strip().lower() == "true"
    if kind == "barge":
        return (setting("VOICEMODE_VOICE_BARGE", "") or "").strip().strip("\"'").strip().lower() in ("true", "auto")
    if kind == "dictation":   # no host writes this record since standalone Task 6: an old one only
        return dictation_switched_on()
    return True


def _pill_backend_up(base) -> bool:
    """pill_autostart.backend_alive's check: a window voice-mode started itself is up, so a
    record from a failed `pill on` is stale."""
    info = _read_json(_base(base) / "backend.json")
    pid = info.get("pid")
    try:
        return isinstance(pid, int) and bool(_alive_same(pid, info.get("start"), info.get("start_unknown") is True))
    except (OSError, ValueError):
        return False


def helper_failures(base=None) -> list:
    """[(kind, reason)] of the wanted helpers with a failure record; [] without the setting. A
    corrupt or unreadable record is left out: this runs in a turn and must not raise."""
    raw = trusted_env(HELPER_FAILURES_SETTING)
    if not raw:
        return []
    try:
        paths = sorted(p for p in Path(raw).glob("*.json") if not p.name.startswith("."))
    except OSError:
        return []
    found = []
    for path in paths:
        record, status = _read_json_state(path)
        reason = record.get("reason") if status == "ok" else None
        if not (isinstance(reason, str) and reason.strip() and _helper_wanted(path.stem)):
            continue
        if path.stem == "pill" and _pill_backend_up(base):
            continue
        found.append((path.stem, " ".join(reason.split()).rstrip(".")))
    return found


def _helpers_note_once(pid: int, base) -> str:
    """One line, once per session, at the first turn at which a wanted helper has a failure
    record. Kept like the barge notice: a marker holding the session's start token, never the
    session record. No record, no marker: one that appears later is still said, once."""
    s = _read_json(_session_path(pid, base))
    if not s:
        return ""
    token = json.dumps(s.get("start"))
    marker = _helpers_told_path(pid, base)
    try:
        if _read_policy(marker).decode("utf-8", "replace") == token:
            return ""
    except OSError:
        pass
    failed = helper_failures(base)
    if not failed:
        return ""
    _write_atomic(marker, token)
    named = "; ".join(f"{HELPER_NAMES.get(kind, kind)} ({reason})" for kind, reason in failed)
    return ("\n\nNot running, could not start: " + named + ". Tell the user once, in a few words, "
            "and that the voice status names the next step.")


def result_note(pid: int, base=None, already: str = "") -> str:
    """Everything the agent should read after a turn. The stop note covers a turn cut by the
    socket, which only says playback stopped; our rule to keep talking would otherwise win."""
    note = language_note(pid, base) + _KEPT_NOTES.pop(pid, "")
    if _read_json(_session_path(pid, base)).get("stopped") and STOPPED_MESSAGE not in already:
        note += "\n\n" + STOPPED_MESSAGE
    return (note + _barge_note_once(pid, base) + _helpers_note_once(pid, base)
            + _voice_question_once(pid, base))


# -- entering a voice turn --------------------------------------------------

STOPPED_MESSAGE = ("Voice was stopped from the pill. "
                   "Continue in text unless the user asks for voice again; "
                   "then call converse again, which resumes voice.")


# -- closed marker: the user's close sticks until voice restarts from scratch --
# (Robert, 2026-11-10) The pill opens with the first voice session and closes with the
# last; closed by the user, it stays closed until no voice session is left and a new one
# starts. "From scratch" = no other live registered session when one enters its first turn.

def _closed_path(base) -> Path:
    return _base(base) / "closed"


def pill_closed(base=None) -> bool:
    return _closed_path(base).exists()


def set_pill_closed(closed: bool, base=None) -> None:
    if closed:
        _write_atomic(_closed_path(base), str(time.time()))
    else:
        _unlink(_closed_path(base))


# -- a new pill replaces an unused old one (2026-12-03, Robert) ------------------
# Only one pill window runs per user (a lock held by the window). The window that finds the lock
# taken asks its own backend (`voice_pill.py --may-replace`), which judges the running pill here.
# The running pill is in use when a voice turn of one of ITS chats is on, or when the user has not
# hidden it and such a turn happened in the last USED_WINDOW_S. "Not known" is never "unused".
#   <base>/backend.json   pid, start, and since this feature: code, code_at, turn_at
#   <base>/takeover.json  the running backend (same base, older code) the server judged unused
#   <base>/blocked.json   why the last start opened no window; removed when a backend starts
USED_WINDOW_S = 600.0
CLOCK_SKEW_S = 5.0   # a turn time further in the future is wrong (the clock was set back)
TAKEOVER_FRESH_S = 60.0
UNREADABLE = "its state files could not be read"


def _expired(iso) -> bool:
    """True if the ISO time has passed; unparseable or missing counts as not expired."""
    try:
        t = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return False
    return datetime.now(t.tzinfo) > t


def turn_here(status, paused, holder, pids, ignore=None, shared=False) -> bool:
    """A voice turn of one of these chats (pids) is on: the pill is paused, one of them holds the
    floor, or their server says so. ignore is the chat whose own turn is asking. shared: the status
    comes from a socket the asking install uses too, so it tells only about the floor's holder."""
    if paused or (holder in pids and holder != ignore):
        return True
    if not any(status.get(k) for k in ("speaking", "listening", "holding")):
        return False
    return not (shared and holder is not None and (holder == ignore or holder not in pids))


def _known_status(path: Path):
    """The server's status; {} when no server is there (no turn); None when one may be there but
    did not answer."""
    if not _use_pipe():
        try:
            os.stat(path)
        except FileNotFoundError:
            return {}
        except OSError:
            return None
    try:
        reply = _exchange(path, {"command": "status"}, want_reply=True)
    except FileNotFoundError:
        return {}
    except ConnectionRefusedError:
        # Linux: nobody listens (a crashed server's file). macOS refuses a full backlog too.
        return {} if sys.platform.startswith("linux") else None
    except (OSError, ValueError):
        return None
    return reply if isinstance(reply, dict) and reply else None


def pill_turn(base, home, sock, ignore=None):
    """(True, why) when a voice turn of that pill is on, (False, "") when none is, (None, why) when
    that is not known. Reads only: base may belong to another install."""
    base, home = Path(base), Path(home)
    conch, conch_status = _read_json_state(home / "conch")
    pause, pause_status = _read_json_state(base / "paused.json")
    if not {conch_status, pause_status} <= {"ok", "missing"}:
        return None, UNREADABLE
    try:
        pids = {int(n[:-5]) for n in os.listdir(base / "sessions") if n.endswith(".json") and n[:-5].isdigit()}
    except OSError:
        return None, UNREADABLE
    holder = conch.get("pid")
    if not pid_exists(holder) or (conch.get("held") and _expired(conch.get("expires"))):
        holder = None
    owner = pause.get("owner")
    paused = isinstance(owner, int) and _alive_same(owner, pause.get("start"), pause.get("start_unknown") is True)
    status = _known_status(Path(sock))
    if status is None:
        return None, "its voice server does not answer, so a voice turn may be going on there"
    shared = os.path.realpath(sock) == os.path.realpath(control_socket_path())
    if turn_here(status, paused, holder, pids, ignore, shared):
        return True, "a voice turn is going on there now"
    return False, ""


def pill_in_use(base, home, sock, ignore=None):
    """(True, why), (False, why) or (None, why it is not known)."""
    base = Path(base)
    turn, why = pill_turn(base, home, sock, ignore)
    if turn is not False:
        return turn, why
    info, status = _read_json_state(base / "backend.json")
    try:
        os.stat(base / "closed")
        closed = True
    except FileNotFoundError:
        closed = False
    except OSError:
        return None, UNREADABLE
    if status != "ok":
        return None, UNREADABLE
    if closed:
        return False, "the user hid it"
    at = info.get("turn_at")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None, "it is an older version, which does not record when it was last used"
    if at - time.time() > CLOCK_SKEW_S:
        return None, "the time of its last use is in the future"
    minutes = (time.time() - at) / 60
    if minutes * 60 < USED_WINDOW_S:
        return True, f"it was used {max(0, int(minutes))} min ago"
    return False, f"it was last used {int(minutes)} min ago"


# Every file of the pill: an update that changes any of them replaces a running older pill.
# The ui/pill entries are every page file the manifests copy (the Orb's included: Talos #2219 r2).
_PILL_FILES = ("voice_pill.py", "voice_pill_state.py", "voice_pill_mac.py", "pill-windows.ps1",
               "ui/pill/index.html", "ui/pill/app.js", "ui/pill/model.js", "ui/pill/pill.css",
               "ui/pill/orb-pill.css", "ui/pill/orb-pill.js", "ui/pill/orb-felix.png",
               "ui/pill/orb-felix-motion.webp", "ui/pill/spectrum.js", "ui/pill/spectrum.NOTICES.txt")
_CODE = None


def pill_code() -> dict:
    """{"code": fingerprint, "code_at": newest change} of the pill's files beside this one (the
    installed package; patches/ and the repo above it in a checkout). Read once per process."""
    global _CODE
    if _CODE is None:
        here, sha, newest = Path(__file__).resolve().parent, hashlib.sha256(), 0.0
        for name in _PILL_FILES:
            for path in (here / name, here.parent / name):
                try:
                    data, at = path.read_bytes(), path.stat().st_mtime
                except OSError:
                    continue
                sha.update(name.encode() + b"\0" + data.replace(b"\r\n", b"\n") + b"\0")
                newest = max(newest, at)
                break
        _CODE = {"code": sha.hexdigest()[:16], "code_at": newest}
    return dict(_CODE)


def runs_older_code(info: dict) -> bool:
    """This running backend (its backend.json) is an older pill than ours. No fingerprint: from
    before this feature. Otherwise the code differs and ours was installed later, so two installs
    on one base never take turns replacing each other."""
    if "code" not in info:
        return True
    mine, at = pill_code(), info.get("code_at")
    return info["code"] != mine["code"] and isinstance(at, (int, float)) and mine["code_at"] > at


_STARTED_RE = re.compile(r"voice_pill: started pid=(\d+) base=(.*?) home=(.*?) sock=(.*?)(?: TZ=.*)?$")
_WINDOW_RE = re.compile(r"pill window starting: (?:distro=(\S+) )?")


def running_pill(log_lines, distro=None):
    """({"pid", "base", "home", "sock"}, "") of the backend of the window that holds the lock, from
    the window log every version since v1.1.0 writes; (None, why) when that is not certain. The
    log alone is not trusted: the backend it names must still be alive and be the one its own
    base names."""
    found, where = None, None
    for line in log_lines:
        m = _WINDOW_RE.search(line)
        if m:
            found, where = None, m.group(1)
            continue
        if "pill window stopped" in line:
            found = None
            continue
        m = _STARTED_RE.search(line.rstrip("\r\n"))
        if m:
            found = dict(zip(("pid", "base", "home", "sock"), m.groups()), distro=where)
    if found is None:
        return None, "its log does not say which install it belongs to"
    if (found["distro"] or None) != (distro or None):
        return None, "it runs in another Linux distro or outside WSL"
    pid = found["pid"] = int(found["pid"])
    info = _read_json(Path(found["base"]) / "backend.json")
    if info.get("pid") != pid or not _alive_same(pid, info.get("start"), info.get("start_unknown") is True):
        return None, "its helper process is not running, so nothing records whether it is used"
    return found, ""


def set_blocked(reason, base=None, pending=False) -> None:
    """pending: the start is still under way; the reason holds only if no backend comes up. A
    reason that cannot be written never stops a start."""
    path = _base(base) / "blocked.json"
    if reason:
        with contextlib.suppress(OSError):
            _write_json(path, {"reason": reason, "at": time.time(), "pending": pending})
    # This base's own pill is up with this code: no start is blocked. Checked after the write: a
    # backend that comes up later removes the reason itself.
    info = _read_json(_base(base) / "backend.json")
    if not reason or (info.get("code") == pill_code()["code"] and isinstance(info.get("pid"), int)
                      and _alive_same(info["pid"], info.get("start"), info.get("start_unknown") is True)):
        _unlink(path)


def approved(base) -> int | None:
    """The backend pid the server judged unused in this base within TAKEOVER_FRESH_S, else None."""
    info = _read_json(Path(base) / "takeover.json")
    pid, at = info.get("pid"), info.get("at")
    fresh = isinstance(at, (int, float)) and 0 <= time.time() - at < TAKEOVER_FRESH_S
    return pid if fresh and isinstance(pid, int) else None


def blocked(base=None) -> dict:
    """{"reason", "at", "pending"}, or {}."""
    info = _read_json(_base(base) / "blocked.json")
    return info if isinstance(info.get("reason"), str) and isinstance(info.get("at"), (int, float)) else {}


# Set by the server (pill_autostart): called with the base after a session has entered a
# turn, to bring the window up when it should be up. Never allowed to cost the turn.
autostart_hook = None


def _default_autostart():
    """pill_autostart.ensure inside the installed voice_mode package; None anywhere else
    (this module loaded on its own, as in tests, must never start a real window)."""
    if __package__ != "voice_mode":
        return None
    try:
        from voice_mode import pill_autostart
    except ImportError:
        return None
    return pill_autostart.ensure


async def enter(pid: int, label: str, voice: str | None, base=None) -> str | None:
    """Runs before the conch is taken: a waiting session must not hold the floor.

    Returns a message for the agent if this session was stopped, else None.
    """
    began = time.time()
    current = _read_json(_session_path(pid, base))
    first_turn = not current or current.get("start") != process_start(pid)
    if first_turn:
        # Per chat, the voice is assigned before it is resolved; both, the check whether anyone
        # else is still here (if not, voice restarts from scratch) and registering, under one lock.
        voice = await asyncio.to_thread(_start_session, pid, label, voice, base)
        touch_session(pid, voice, base, label=label)
    else:
        own = voice if _explicit(voice) else None
        voice = effective_voice(pid, voice, base)
        touch_session(pid, voice, base, label=label, own=own)
    hook = autostart_hook if autostart_hook is not None else _default_autostart()
    if hook is not None:
        # On its own thread: the hook waits for a middle process (POSIX detach), and this is
        # the server's event loop. A stalled start must not hold the turn or other requests
        # (Talos on FELIX #1813). A failure is still said once.
        def _start_pill():
            try:
                hook(base)
            except Exception as e:
                _warn_once(f"voice pill autostart failed: {e}")
        threading.Thread(target=_start_pill, name="voice-pill-autostart", daemon=True).start()
    # A Stop pressed well before this turn began was for something that has ended: drop it.
    drop_stale_stop(pid, began, base)
    # A Stop from the pill must end the wait: it does not lift the pause.
    await wait_while_paused(until=lambda: stop_requested(pid, base), base=base)
    if take_stop(pid, base):
        mark_stopped(pid, True, base)
        return STOPPED_MESSAGE
    mark_stopped(pid, False, base)
    return None


# -- per-chat voices and names (2026-11-29) -----------------------------------
# docs/voice-pill/per-chat-interface.md, decided by Robert. VOICEMODE_VOICE_PER_CHAT (default
# true): the first live session keeps the default voice (or the pill's last pick); each new
# session gets a random voice of its language that no other live session uses, stored in its
# own override (assigned="random"), and asks the user once whether it suits. Each session's
# name is spoken before its first spoken turn and whenever another session spoke last; the
# last speaker is a file under the base dir, because every chat has its own voice server.
# Off: one voice for all and no names, as before.

VOICE_PER_CHAT_SETTING = "VOICEMODE_VOICE_PER_CHAT"
LOCAL_TTS_HOSTS = ("127.0.0.1", "localhost")
POOL_TIMEOUT_S = 1.0
POOL_CACHE_S = 60.0
VOICE_POOL = None   # callable(home) -> {language: [voice ids]}: replaces the local servers' list
_POOL_CACHE = {}    # VOICEMODE_TTS_BASE_URLS value -> (monotonic time, {language: [ids]})
VOICE_QUESTION = ("This chat was given the voice {voice} ({language}) at random, so that each "
                  "chat sounds different. Ask the user once, in a few words, whether this voice "
                  "is good or another random one should be picked; to change it, call the "
                  "voice_session_voice tool with \"random\" or a voice id.")


# -- which voices can speak here (the pill's filter, shared) ---------------------------------
# The pill hides a voice that cannot speak on this install: dm_martin without the German
# Kokoro model (2026-11-16: it failed on every server), and the experimental Japanese and
# Chinese voices unless VOICEMODE_PILL_LANGUAGES names their language (2026-11-17). It lives
# here, not in voice_pill.py, because the voice server picks per-chat voices too and never
# imports voice_pill.py; voice_pill.voices_by_language calls speakable() (2026-11-29).

LANGUAGES_SETTING = "VOICEMODE_PILL_LANGUAGES"   # e.g. "English" or "English,German"
PIPER_PORT = ":8881"                             # piper-proxy, which serves p_de_* (voicemode-switch)
KOKORO_MODEL = Path("models/kokoro/kokoro-v1.0.onnx")
GERMAN_MODEL = (Path("models/kokoro-de-martin/kokoro-martin.onnx"),   # kokoro-onnx-server.py:
                Path("models/kokoro-de-martin/voices-martin.npz"))    # <model-dir>-de-martin
GERMAN_VOICES = ("dm_martin", "p_de_thorsten", "p_de_eva")
EXPERIMENTAL_LANGUAGES = ("Japanese", "Chinese")   # Kokoro ja / zh: espeak-only phonemising, 2026-11-17


def install_dirs():
    """Folders that may hold models/kokoro: the install this runs from (a repo checkout, or a
    native runtime whose .venv runs it), and the repo beside voicemode-switch."""
    dirs = [Path(sys.prefix).parent, Path(__file__).resolve().parent.parent, default_switch().parent]
    return list(dict.fromkeys(dirs))


def listed_languages(home=None):
    """The languages VOICEMODE_PILL_LANGUAGES names, lower-cased (a comma list of the names
    the pill shows: English, German, Spanish ...), or None when it is unset or blank."""
    raw = (setting(LANGUAGES_SETTING, "", home) or "").strip()
    if not raw:
        return None
    return [x.strip().lower() for x in raw.split(",") if x.strip()]


def german_voices(home=None, dirs=None) -> list:
    """The German voices that can speak here (2026-11-16: dm_martin was offered with Piper in
    the chain but no German Kokoro model, and failed on every server). dm_martin needs the
    German Kokoro model; p_de_* need Piper in the TTS chain or a configured p_de_* voice. With
    no evidence either way, all are offered, as before: a wrong no hides a working voice.
    dirs: the install folders to look in (install_dirs() when None)."""
    kokoro_german = None   # True: model found; False: English Kokoro found without it
    for d in (install_dirs() if dirs is None else dirs):
        try:
            if all((d / f).is_file() for f in GERMAN_MODEL):
                kokoro_german = True
                break
            if (d / KOKORO_MODEL).is_file():
                kokoro_german = False
        except OSError:
            continue
    configured = []
    for name in ("VOICEMODE_VOICES", "VOICEMODE_TTS_VOICE"):
        configured += [v.strip() for v in (setting(name, "", home) or "").split(",")]
    piper = (PIPER_PORT in (setting("VOICEMODE_TTS_BASE_URLS", "", home) or "")
             or any(v.startswith("p_de_") for v in configured))
    if kokoro_german is None and not piper:
        return list(GERMAN_VOICES)
    out = []
    if kokoro_german is not False or "dm_martin" in configured:
        out.append("dm_martin")
    if piper:
        out += ["p_de_thorsten", "p_de_eva"]
    return out


def id_quality(voice):
    """A voice's quality from its id alone, for servers that say nothing: Kokoro's j (Japanese)
    and z (Chinese) voices are experimental (2026-11-17, round trips n=1); Piper's p_<code>_
    voices and every other Kokoro voice are good."""
    if not isinstance(voice, str) or voice.startswith("p_"):
        return "good"
    return "experimental" if _language_from_id(voice) in EXPERIMENTAL_LANGUAGES else "good"


def voice_entries(body):
    """[(voice id, language, quality)] from a /audio/voices answer of either shape; anything
    else gives nothing. quality is the server's own "quality" when it is "experimental", else
    classed by the id when the server gave none; an unknown value counts as good."""
    out = []
    if isinstance(body, dict) and isinstance(body.get("data"), list):
        for item in body["data"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            name = item.get("language_name")
            lang = name if isinstance(name, str) and name else _language_from_id(item["id"])
            said = item.get("quality")
            quality = ("experimental" if said == "experimental" else "good") if isinstance(said, str) \
                else id_quality(item["id"])
            out.append((item["id"], lang, quality))
    elif isinstance(body, dict) and isinstance(body.get("voices"), list):
        out = [(v, _language_from_id(v), id_quality(v)) for v in body["voices"] if isinstance(v, str)]
    return [(v, lang, q) for v, lang, q in out if lang]


def speakable(by_lang, experimental, home=None, dirs=None) -> dict:
    """{language: [voice ids]} of by_lang the pill would show: VOICEMODE_PILL_LANGUAGES, when
    set, keeps only the languages it lists; an experimental voice is dropped unless its
    language is named there; a German voice german_voices() knows but does not offer here is
    dropped (one it does not know is kept: its server says it speaks it). Order is kept."""
    allowed = set(german_voices(home, dirs))
    listed = listed_languages(home)
    out = {}
    for lang, ids in by_lang.items():
        if listed is not None and lang.lower() not in listed:
            continue
        opted_in = listed is not None and lang.lower() in listed   # naming a language opts in
        keep = [v for v in ids if (v not in GERMAN_VOICES or v in allowed)
                and (opted_in or v not in experimental)]
        if keep:
            out[lang] = keep
    return out


def voice_per_chat(home=None) -> bool:
    """VOICEMODE_VOICE_PER_CHAT: on unless false, 0, no or off."""
    return _setting_on(VOICE_PER_CHAT_SETTING, home)


def _fetch_voices(url):
    """The JSON a local TTS server answers at url, without any proxy."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=POOL_TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _pool_and_experimental(home=None):
    """({language: [voice ids]}, {experimental voice ids}) the local TTS servers in
    VOICEMODE_TTS_BASE_URLS list, in server order; the first server naming a voice decides its
    quality. Only 127.0.0.1 / localhost endpoints are asked: a cloud voice is never assigned. A
    server that is down is skipped; a non-empty answer is kept for POOL_CACHE_S. VOICE_POOL,
    when set, replaces the servers' list (its voices are classed by id)."""
    if VOICE_POOL is not None:
        pool = VOICE_POOL(home)
        return ({k: list(v) for k, v in pool.items()},
                {v for ids in pool.values() for v in ids if id_quality(v) == "experimental"})
    raw = setting("VOICEMODE_TTS_BASE_URLS", "", home) or ""
    hit = _POOL_CACHE.get(raw)
    if hit is not None and time.monotonic() - hit[0] < POOL_CACHE_S:
        return {k: list(v) for k, v in hit[1].items()}, set(hit[2])
    out, experimental, seen = {}, set(), set()
    for item in raw.split(","):
        item = item.strip()
        try:
            host = urllib.parse.urlsplit(item).hostname
        except ValueError:
            continue
        if host not in LOCAL_TTS_HOSTS:
            continue
        try:
            entries = voice_entries(_fetch_voices(item.rstrip("/") + "/audio/voices"))
        except Exception:  # noqa: BLE001 - one server's trouble must not stop the rest
            continue
        for voice, language, quality in entries:
            ids = out.setdefault(language, [])
            if voice not in ids:
                ids.append(voice)
            if voice not in seen:
                seen.add(voice)
                if quality == "experimental":
                    experimental.add(voice)
    if out:
        _POOL_CACHE[raw] = (time.monotonic(), out, experimental)
    return {k: list(v) for k, v in out.items()}, set(experimental)


def voice_pool(home=None) -> dict:
    """{language: [voice ids]}: every voice the local TTS servers list (see
    _pool_and_experimental). An explicit choice is checked against this; a random pick draws
    from speakable_pool()."""
    return _pool_and_experimental(home)[0]


def speakable_pool(home=None) -> dict:
    """voice_pool() without the voices the pill hides (speakable()): what a random per-chat
    voice is drawn from, so a session is never given dm_martin without its model, or an
    experimental voice the user has not opted into."""
    return speakable(*_pool_and_experimental(home), home)


def voices_in_use(base=None, exclude=None) -> dict:
    """{voice: pid} of the live sessions other than exclude: each one's override (assigned or
    chosen), else the voice its last turn spoke with (none: the install's default, which
    upstream then speaks). An override the session's own voice supersedes (random or kept, see
    _choice) does not count: the voice it speaks does (Talos on FELIX #2219). Also the override
    of a live process that is not registered (yet): a session is given its voice before it
    registers, so a second one starting meanwhile must not be given the same (review,
    2026-11-29). The override of a process that has exited (pid_gone: a positive answer, never
    an error) is removed: voice_stop unregisters a session but keeps it, so live_sessions never
    prunes it once the chat exits.

    Also the voice a live session's last turn spoke when it is of another language than its
    choice in force: a caller voice of another language is spoken over the user's pick
    (effective_voice), and the chat goes on passing it while it writes that language, so a new
    chat of that language must not be given it (Talos #2219 r3). One of the same language is
    not: the next turn speaks the pick. So after the user switches a chat's pick to another
    language, the voice that chat last spoke stays reserved until its next turn (then it is
    released), and until the chat exits."""
    out, seen = {}, set()
    for s in live_sessions(base):
        seen.add(s["pid"])
        if s["pid"] == exclude:
            continue
        own = voice_per_chat() and own_voice(s["pid"], base) is not None
        voice = (_override_in_force(s["pid"], base, own).get("voice") or s.get("voice")
                 or _install_default())
        if voice:
            out.setdefault(voice, s["pid"])
        spoke = s.get("voice")
        if spoke and spoke != voice and _other_language(spoke, voice):
            out.setdefault(spoke, s["pid"])
    for path in sorted(_base(base).glob("override-*.json")):
        try:
            pid = int(path.stem.split("-", 1)[1])
        except ValueError:
            continue
        if pid == exclude or pid in seen:
            continue
        if process_start(pid) is None:
            # Removed only when pid_gone says positively that no such process exists (an error
            # from ps or OpenProcess keeps it), or every later pick probes it again, one ps spawn
            # each on macOS (Talos on FELIX #2219). A dead process cannot come back for it; a
            # reused pid has another start.
            if pid_gone(pid):
                _unlink(path)
            continue
        voice = get_override(pid, base).get("voice")
        if voice:
            out.setdefault(voice, pid)
    return out


def _other_language(a, b) -> bool:
    """Both voices' languages are known and differ."""
    la, lb = _language_from_id(a), _language_from_id(b)
    return la is not None and lb is not None and la != lb


def keep_other_chats(exclude, base=None, home=None) -> None:
    """Per chat, before the pill writes a new last choice: every other live session without an
    override of its own follows the last choice, so a pick made for one chat would move them
    too (review, 2026-11-29). Each is given an override holding what it follows now (the old
    last choice, else the voice its last turn spoke with, else the install's default), marked
    assigned="kept". A session
    not registered yet is left alone: a new chat's first turn still takes the remembered
    choice (#1901). Off per chat: nothing, one voice for all."""
    if not voice_per_chat(home):
        return
    for s in live_sessions(base):
        if s["pid"] == exclude or get_override(s["pid"], base) or own_voice(s["pid"], base):
            continue   # its own choice, or its own voice: the last choice does not move it
        now = pill_choice(s["pid"], base, home)
        voice = now.get("voice") or s.get("voice") or _install_default()
        if voice or now.get("language"):
            set_override(s["pid"], voice, now.get("language"), base, assigned="kept")


def pick_voice(pool, in_use, current=None, fallback=False):
    """A random voice of pool that is not in use and not current; with fallback and none free,
    a random one of pool (a language with one voice gives that voice). None when nothing fits."""
    free = [v for v in pool if v not in in_use and v != current]
    if free:
        return random.choice(free)
    return random.choice(list(pool)) if fallback and pool else None


@contextlib.contextmanager
def _pick_lock(base, wait_s=1.0, stale_s=10.0):
    """Two sessions starting together must not pick the same free voice. A directory made
    atomically on every system; one older than stale_s is left over from a crash. After
    wait_s it goes on without the lock: a shared voice is better than a lost turn."""
    path = _base(base) / "voice_pick.lock"
    deadline = time.monotonic() + wait_s
    got = False
    while True:
        try:
            os.mkdir(path)
            got = True
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > stale_s:
                    os.rmdir(path)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        except OSError:
            break
    try:
        yield
    finally:
        if got:
            try:
                os.rmdir(path)
            except OSError:
                pass


def session_voice(pid, base=None, home=None):
    """(voice, language) the session speaks: its choice in force (override, else the pill's
    last pick), else its last turn's voice, else the install's default."""
    choice = pill_choice(pid, base, home)
    voice = choice.get("voice") or _read_json(_session_path(pid, base)).get("voice") or _install_default()
    return voice, choice.get("language") or _language_from_id(voice)


def _assign_pool(pid, voice, base=None, home=None):
    """(pool, language of the choice in force) a new session's random voice is drawn from, or
    None when none is to be assigned: per chat off, an override already (the user's choice
    wins), or no local voice of its language. Asks the local servers: call it outside the lock."""
    if not voice_per_chat(home) or get_override(pid, base):
        return None
    choice = pill_choice(pid, base, home)
    language = choice.get("language") or _language_from_id(
        choice.get("voice") or voice or _install_default())
    if not language:
        return None
    pool = speakable_pool(home).get(language) or []
    return (pool, choice.get("language")) if pool else None


def _pick_into(pid, pool, language, base=None):
    """Under the pick lock: a free voice of pool, stored as pid's override (asked about once when
    the language has more than one voice)."""
    pick = pick_voice(pool, voices_in_use(base, exclude=pid), fallback=True)
    if pick:
        set_override(pid, pick, language, base, assigned="random", ask=len(pool) > 1)
    return pick


def assign_voice(pid, voice, base=None, home=None):
    """A new session's random voice: of the language of its choice in force, else of the voice
    it was called with; not used by another live session. Stored as its override, marked to ask
    once when the language has more than one voice. Nothing when per chat is off, the session
    already has an override (the user's choice wins), or no local voice speaks its language."""
    found = _assign_pool(pid, voice, base, home)
    if not found:
        return None
    with _pick_lock(base):
        return _pick_into(pid, *found, base)


def reroll_voice(pid, base=None, home=None, pool=None):
    """Another random free voice of the session's language, kept as its override (no question:
    the user asked for it). None, and nothing changed, when no other voice is free.

    Stored as the user's choice, not assigned="random": the user asked for it, and a chat that
    passes its own voice ignores a random override (_choice), so the pick was written and never
    spoken (Orb live try 2026-12-05: five clicks, dm_martin kept)."""
    voice, language = session_voice(pid, base, home)
    ids = (pool if pool is not None else speakable_pool(home)).get(language) or []
    with _pick_lock(base):
        pick = pick_voice(ids, voices_in_use(base, exclude=pid), current=voice)
        if pick:
            set_override(pid, pick, pill_choice(pid, base, home).get("language"), base)
    return pick


def _start_session(pid, label, voice, base):
    """A session's first turn: decide whether it is the first live session, give it a random
    voice unless it is (per chat), resolve its voice and register it, all under the pick lock,
    so two sessions starting together cannot both be "first" or pick the same voice (review,
    2026-11-29). The servers' voice list is asked for before the lock. Returns the voice.

    An explicit caller voice wins (Robert, 2026-11-29): sessions pass a fixed voice per
    product, so a voice that is not the install's default is the session's and none is
    assigned. converse passes TTS_VOICES[0] when the caller gave none, so no voice and the
    default voice cannot be told apart here; both get a random one. An assignment is never
    allowed to cost the turn."""
    found = None
    try:
        if voice_per_chat() and not (voice and voice != _install_default()):
            found = _assign_pool(pid, voice, base)
    except Exception as e:  # noqa: BLE001
        _warn_once(f"per-chat voice: could not assign a voice: {e}")
    with _pick_lock(base):
        alone = not any(s["pid"] != pid for s in live_sessions(base))
        if found and not alone:  # the first live session keeps the default voice, or the last pick
            try:
                _pick_into(pid, *found, base)
            except Exception as e:  # noqa: BLE001
                _warn_once(f"per-chat voice: could not assign a voice: {e}")
        resolved = effective_voice(pid, voice, base)
        if alone:  # nobody else is here: voice restarts from scratch
            set_pill_closed(False, base)
        register_session(pid, label, resolved, base, own=voice if _explicit(voice) else None)
    return resolved


def _voice_asked_path(pid, base) -> Path:
    return _sub(base, "voice_asked") / str(int(pid))


def _voice_question_once(pid: int, base) -> str:
    """The one-time question about a randomly assigned voice, kept like the barge notice: a
    marker holding the session's start token."""
    if not voice_per_chat() or not get_override(pid, base):
        return ""
    data, status = _read_json_state(_override_path(pid, base))
    if status != "ok" or data.get("assigned") != "random" or data.get("ask") is not True:
        return ""
    s = _read_json(_session_path(pid, base))
    if not s:
        return ""
    token = json.dumps(s.get("start"))
    marker = _voice_asked_path(pid, base)
    try:
        if _read_policy(marker).decode("utf-8", "replace") == token:
            return ""
    except OSError:
        pass
    _write_atomic(marker, token)
    voice = data.get("voice")
    language = data.get("language") or _language_from_id(voice) or "its language"
    return "\n\n" + VOICE_QUESTION.format(voice=voice, language=language)


def _last_speaker_path(base) -> Path:
    return _base(base) / "last_speaker.json"


def name_prefix(pid: int, base=None) -> str:
    """"<name>: " to say before this session's message when its name is due: it has not spoken
    since another session did (or ever). The name is its label (the resolved session name). ""
    when per chat is off or the session is not registered."""
    if not voice_per_chat():
        return ""
    s = _read_json(_session_path(pid, base))
    label = s.get("label") if s else None
    if not isinstance(label, str):
        return ""
    last = _read_json(_last_speaker_path(base))
    if last and last.get("pid") == s.get("pid") and last.get("start") == s.get("start"):
        return ""
    name = " ".join(label.split())[:64].rstrip(" :.,;")
    return f"{name}: " if name else ""


def mark_spoken(pid: int, base=None) -> None:
    """This session spoke last (after a spoken turn). Written only when it changes."""
    if not voice_per_chat():
        return
    s = _read_json(_session_path(pid, base))
    if not s:
        return
    record = {"pid": int(pid), "start": s.get("start")}
    path = _last_speaker_path(base)
    if _read_json(path) != record:
        _write_json(path, record)


# -- interruptions (append-only log of timestamps) --------------------------

def record_interruption(t: float, base=None, latency_ms=None) -> None:
    """Append one interruption: its time, and when known the latency (speech onset to stop
    sent, in ms) on a line of its own. The latency line is not a number, so a reader of the
    old format (``float(line)`` per line, others skipped) still counts exactly one per
    interruption."""
    path = _base(base) / "interruptions.log"
    try:
        ok = latency_ms is not None and math.isfinite(float(latency_ms)) and float(latency_ms) >= 0
    except (TypeError, ValueError):
        ok = False
    extra = f"latency_ms={float(latency_ms):.1f}\n" if ok else ""
    # Leading newline so a torn previous line cannot swallow this one.
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, f"\n{float(t)!r}\n{extra}".encode())
    finally:
        os.close(fd)
    try:
        if path.stat().st_size > _MAX_INTERRUPTION_BYTES:
            keep = _interruption_records(path)[-_KEEP_INTERRUPTIONS:]
            _write_atomic(path, "".join(_record_text(x, ms) for x, ms in keep))
    except OSError:
        pass


def _record_text(t: float, latency_ms) -> str:
    extra = f"latency_ms={latency_ms:.1f}\n" if latency_ms is not None else ""
    return f"\n{t!r}\n{extra}"


def _interruption_records(path: Path) -> list:
    """[(time, latency_ms or None)] in file order. A ``latency_ms=`` line belongs to the
    time line before it."""
    try:
        lines = _read_policy(path).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append((float(ln), None))
            continue
        except ValueError:
            pass
        if ln.startswith("latency_ms=") and out and out[-1][1] is None:
            try:
                ms = float(ln[len("latency_ms="):])
            except ValueError:
                continue
            if math.isfinite(ms) and ms >= 0:
                out[-1] = (out[-1][0], ms)
    return out


def _interruption_times(path: Path) -> list[float]:
    return [t for t, _ in _interruption_records(path)]


def interruption_records(base=None) -> list:
    return _interruption_records(_base(base) / "interruptions.log")


def interruptions_since(t: float, base=None) -> int:
    return sum(1 for x in _interruption_times(_base(base) / "interruptions.log")
               if x >= t)


LATENCY_WINDOW = 50


def latency_summary(base=None) -> str:
    """n, median and p90 (nearest rank) of the latencies of the last 50 interruptions."""
    records = interruption_records(base)[-LATENCY_WINDOW:]
    if not records:
        return "no interruptions recorded yet"
    values = sorted(ms for _, ms in records if ms is not None)
    if not values:
        n = len(records)
        return (f"no interruption latency recorded yet ({n} interruption{'s were' if n != 1 else ' was'} "
                "recorded before it was measured)")
    mid = len(values) // 2
    median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    p90 = values[max(0, math.ceil(0.9 * len(values)) - 1)]
    return (f"interruption latency (speech onset to stop sent), last {len(values)}: "
            f"median {median:.0f} ms, p90 {p90:.0f} ms")


# -- push-to-talk recency ---------------------------------------------------

def touch_ptt(base=None) -> None:
    path = _base(base) / "ptt"
    path.touch()
    os.utime(path, None)


def ptt_recent(window_s: float = 120.0, base=None) -> bool:
    try:
        return time.time() - (_base(base) / "ptt").stat().st_mtime <= window_s
    except OSError:
        return False


# -- UI state ---------------------------------------------------------------

def load_ui(base=None) -> dict:
    return _read_json(_base(base) / "ui.json")


def save_ui(ui: dict, base=None) -> None:
    _write_json(_base(base) / "ui.json", ui)


def start_shown(base=None) -> None:
    """A pill window that starts is shown, not minimized (FELIX #2177): the page restores its
    UI from ui.json once, so a "minimized" kept from the last pill brought the next one up as
    the menu-bar dot or tray icon only. The rest of the saved UI is kept."""
    ui = load_ui(base)
    if ui.get("minimized"):
        save_ui({**ui, "minimized": False}, base)


def request_show(base=None) -> None:
    """"Show the pill" while a pill runs (FELIX #2177): the time asked goes to the page as
    show_at, and a new value brings a pill minimized to the tray or menu bar back. A file of
    its own, not a field in ui.json: the page writes ui.json and would overwrite it."""
    _write_atomic(_base(base) / "show_request", repr(time.time()))


def show_requested(base=None):
    """When "show the pill" was last asked, or None."""
    try:
        v = float((_base(base) / "show_request").read_text().strip())
    except (OSError, ValueError):
        return None
    return v if math.isfinite(v) else None


# -- control socket (shared by the barge trigger and the pill backend) -------

def control_socket_path() -> Path:
    # Upstream's variable is VOICEMODE_CONTROL_SOCKET, default BASE_DIR/control.sock (config.py).
    explicit = os.getenv("VOICEMODE_CONTROL_SOCKET")
    if explicit:
        return Path(os.path.expanduser(os.path.expandvars(explicit)))
    return voicemode_base() / "control.sock"


def powershell_env(env=None, windows=None) -> dict:
    """The environment for a Windows PowerShell 5.1 child (powershell.exe): env, by default this
    process's, as a new dict without PSModulePath. PowerShell 7 puts its own module folders first
    there; a 5.1 that inherits them loads 7's Microsoft.PowerShell.Utility and then knows no
    Get-FileHash or Invoke-RestMethod (a Windows VM run from pwsh 7, 2026-12-04). Without the
    variable 5.1 builds its own default. From WSL (windows=False) a Windows process takes its
    environment from the wsl.exe that started the session, not from Linux, so the variable is
    passed there empty, through WSLENV, which also makes 5.1 build its default (measured 2026-12-04).
    A copy of vml_supervisor.procs.powershell_env, which code installed into voice_mode cannot
    import; windows=None means this platform. tests/test_powershell_env.py keeps the two equal."""
    if windows is None:
        windows = _on_windows()
    out = {key: value for key, value in (os.environ if env is None else env).items()
           if key.upper() != "PSMODULEPATH"}
    if not windows:
        names = [n for n in out.get("WSLENV", "").split(":") if n and n.split("/")[0].upper() != "PSMODULEPATH"]
        out["PSModulePath"] = ""
        out["WSLENV"] = ":".join(names + ["PSModulePath"])
    return out


def _use_pipe() -> bool:
    """No AF_UNIX (Windows): the control channel is a named pipe, with no file."""
    return not hasattr(socket, "AF_UNIX")


# Where the transport may come from: the installed voice_mode package, or the
# file beside this one (patches/ in the repo; voice_mode/ itself once installed).
# Never a bare `control_transport` found elsewhere on sys.path.
_TRANSPORT_FILE = Path(__file__).with_name("control_transport.py")
_TRANSPORT = None


def _control_transport():
    """The named-pipe transport, for Pythons without AF_UNIX (Windows)."""
    global _TRANSPORT
    installed = sys.modules.get("voice_mode.control_transport")
    if installed is not None:
        return installed
    if _TRANSPORT is None:
        if not _TRANSPORT_FILE.is_file():  # an install that never copied the module
            raise OSError(f"no control transport at {_TRANSPORT_FILE}")
        spec = importlib.util.spec_from_file_location("_vml_control_transport", _TRANSPORT_FILE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _TRANSPORT = mod
    return _TRANSPORT


def _connect(path: Path, timeout: float):
    if _use_pipe():
        # Owner-checked: refuses a pipe that is not the current user's.
        return _control_transport().connect(path, timeout)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(str(path))
    except BaseException:
        s.close()
        raise
    return s


def _exchange(path: Path, payload: dict, want_reply: bool):
    with _connect(path, 0.3) as s:
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        if not want_reply:
            return None
        buf = b""
        while b"\n" not in buf and len(buf) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.split(b"\n", 1)[0])


def _status(path: Path) -> dict:
    """The server's status, or {}. The socket exists only during an active
    converse, so an absent one is the normal idle state."""
    if not _use_pipe() and not path.exists():
        return {}
    try:
        reply = _exchange(path, {"command": "status"}, want_reply=True)
    except (OSError, ValueError):
        return {}
    return reply if isinstance(reply, dict) else {}


def request_done(path: Path):
    """The pill's Done in one exchange (Talos on FELIX #2104): True if the server applied it,
    False if it refused (no recording running, or speaking), None if this server has no
    vml_done (older voice server: no reply), so the caller falls back to the old check."""
    if not _use_pipe() and not path.exists():
        return False
    try:
        reply = _exchange(path, {"command": "vml_done"}, want_reply=True)
    except (OSError, ValueError):
        return None
    if isinstance(reply, dict) and reply.get("action") == "vml_done":
        return bool(reply.get("applied"))
    return None


def send_control(path: Path, command: str, *, message: str | None = None) -> bool:
    """Fire-and-forget control command. True if it was delivered to a live socket."""
    if not _use_pipe() and not path.exists():
        return False
    try:
        payload = {"command": command}
        if message is not None:
            payload["message"] = message
        _exchange(path, payload, want_reply=False)
    except OSError:
        return False
    return True


def default_switch() -> Path:
    """Beside this file's folder when run from the repo's patches/; else next to a repo venv."""
    beside = Path(__file__).resolve().parent.parent / "voicemode-switch"
    return beside if beside.exists() else Path(sys.prefix).parent / "voicemode-switch"


BARGE_COMMAND_SETTING = "VOICEMODE_BARGE_CONTROL_COMMAND"


_PROJECT_DIR = ".voicemode"  # upstream's per-project folder name, below any parent


def _env_files_upstream_loads() -> list:
    """Every file upstream's load_voicemode_env may copy into os.environ: the global
    voicemode.env (either name) and project files from the working folder up. Wider than
    upstream's own walk (it stops at the first find), and upstream's own list is added
    when voice_mode.config is loaded here."""
    home = upstream_home()
    files = [home / "voicemode.env", home / ".voicemode.env"]
    try:
        here = Path.cwd()
    except OSError:
        here = None
    if here is not None:
        for d in (here, *here.parents):
            files += [d / ".voicemode.env", d / _PROJECT_DIR / "voicemode.env"]
    config = sys.modules.get("voice_mode.config")
    find = getattr(config, "find_voicemode_env_files", None)
    if callable(find):
        try:
            files += [Path(f) for f in find()]
        except Exception:  # noqa: BLE001 - our own list still applies
            pass
    return files


def setting_came_from_a_file(name: str) -> bool:
    """True when any voicemode.env file upstream loads holds ``name``. A model can write
    those files (upstream's update_config takes any key), and the server copies them into
    os.environ (load_voicemode_env, on start and on config_reload), so a setting that
    names a program to run is trusted from the real environment only."""
    return any(name in _read_env_path(f) for f in _env_files_upstream_loads())


def trusted_env(name: str) -> str:
    """``name`` from the environment, or "" (one warning) when a voicemode.env holds it."""
    raw = (os.environ.get(name) or "").strip()
    if raw and setting_came_from_a_file(name):
        _warn_once(f"{name} is set in a voicemode.env file, which a model can write; "
                   "ignoring it. Pass it in the environment only.")
        return ""
    return raw


def _command_came_from_a_file() -> bool:
    return setting_came_from_a_file(BARGE_COMMAND_SETTING)


def barge_command(switch=None):
    """(argv prefix, error). The action is appended to the prefix.

    An explicit ``switch`` wins; else VOICEMODE_BARGE_CONTROL_COMMAND, read from the
    environment only -- never voicemode.env, which upstream's update_config tool lets a
    model write: a JSON list of strings, executable first, or a bare path to one
    executable; else ``voicemode-switch barge``.

    The voice server copies voicemode.env into its own environment (load_voicemode_env,
    on start and on config_reload), so the environment alone proves nothing there: if
    any file upstream loads holds the key, the setting is refused with one warning.
    """
    if switch is None:
        raw = (os.environ.get(BARGE_COMMAND_SETTING) or "").strip()
        if raw and _command_came_from_a_file():
            _warn_once(f"{BARGE_COMMAND_SETTING} is set in a voicemode.env file, which a model "
                       "can write; ignoring it and using voicemode-switch. Pass it in the "
                       "environment only.")
            raw = ""
        if raw:
            if raw.startswith("["):
                try:
                    argv = json.loads(raw)
                except ValueError:
                    argv = None
                if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
                    return None, f"{BARGE_COMMAND_SETTING} must be a JSON list of strings or a path"
            elif raw.startswith("{"):
                return None, f"{BARGE_COMMAND_SETTING} must be a JSON list of strings or a path"
            else:
                argv = [raw]
            exe = Path(argv[0])
            if not (exe.exists() or (not exe.is_absolute() and shutil.which(argv[0]))):
                return None, f"barge control command not found: {argv[0]}"
            return argv, None
        switch = default_switch()
    switch = Path(switch)
    if not switch.exists():
        return None, f"voicemode-switch not found at {switch}"
    return [str(switch), "barge"], None


BARGE_PYTHON_SETTING = "VOICEMODE_BARGE_PYTHON"
BARGE_PROBE_TIMEOUT = 10.0
BARGE_RETRY_S = 60.0  # a failed probe is asked again after this long; a success is kept
BARGE_RETRY_MAX_S = 600.0  # each further failure doubles the wait, up to this


def barge_retry_interval(failures: int) -> float:
    return min(BARGE_RETRY_S * (2 ** max(0, failures - 1)), BARGE_RETRY_MAX_S)
_BARGE_PROBE: dict = {"result": None, "thread": None, "started": False, "at": None}
_BARGE_PROBE_LOCK = threading.Lock()


def _python_setting_came_from_a_file() -> bool:
    """Same reasoning as barge_command: a model can write voicemode.env, so an
    interpreter named there is never trusted."""
    return setting_came_from_a_file(BARGE_PYTHON_SETTING)


def barge_interpreter() -> str | None:
    """The python that runs the barge trigger: VOICEMODE_BARGE_PYTHON from the environment
    only (refused when a voicemode.env holds it), else the venv beside voicemode-switch."""
    raw = (os.environ.get(BARGE_PYTHON_SETTING) or "").strip()
    if raw and not _python_setting_came_from_a_file():
        return raw if Path(raw).exists() else None
    venv = default_switch().parent / ".venv"
    exe = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return str(exe) if exe.exists() else None


def _probe_barge() -> None:
    result = False
    try:
        py = barge_interpreter()
        if py:
            out = subprocess.run([py, "-m", "voice_mode.voice_barge", "status"],
                                 capture_output=True, text=True, timeout=BARGE_PROBE_TIMEOUT)
            line = (out.stdout or "").strip().splitlines()
            result = bool(line) and not line[0].startswith("cannot run")
    except Exception:  # noqa: BLE001 - any failure means we cannot say the mic is reachable
        result = False
    _BARGE_PROBE["at"] = time.monotonic()
    _BARGE_PROBE["result"] = result
    _BARGE_PROBE["fails"] = 0 if result else _BARGE_PROBE.get("fails", 0) + 1


def _barge_probe_reset() -> None:
    with _BARGE_PROBE_LOCK:
        _BARGE_PROBE.update(result=None, thread=None, started=False, at=None, fails=0)


def barge_available() -> bool:
    """Can the interpreter that runs the trigger hear the mic? In-process capture_backend()
    first; otherwise ask the trigger's python, in a thread. Yes is kept for the process
    lifetime; no is asked again once BARGE_RETRY_S has passed, so one failed probe (a slow
    start, a busy device) cannot hide the switch for good. Unknown-yet counts as unavailable."""
    if capture_backend() is not None:
        return True
    with _BARGE_PROBE_LOCK:
        at = _BARGE_PROBE["at"]
        stale_no = (_BARGE_PROBE["result"] is False and at is not None
                    and time.monotonic() - at >= barge_retry_interval(_BARGE_PROBE.get("fails", 1)))
        if not _BARGE_PROBE["started"] or stale_no:
            _BARGE_PROBE["started"] = True
            _BARGE_PROBE["at"] = None  # one retry at a time: set again when it answers
            t = threading.Thread(target=_probe_barge, daemon=True)
            _BARGE_PROBE["thread"] = t
            t.start()
    return _BARGE_PROBE["result"] is True


def barge_control(action: str, switch=None) -> str:
    """Run the barge control command with ``<action>``, by default
    ``voicemode-switch barge <action>``. The action is checked against a fixed
    list and the command comes from the environment or the caller only, so
    model output never reaches the command line."""
    action = (action or "").strip().lower()
    if action not in ("on", "off", "auto", "status"):
        return "action must be on, off, auto or status"
    argv, error = barge_command(switch)
    if error:
        return error
    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if _on_windows() else {}
    try:
        # `on` may download the Silero model. No stdin: the voice server's is the MCP pipe, and on
        # Windows a child inheriting it blocks at start-up while a thread reads it (2026-11-06).
        done = subprocess.run([*argv, action], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=180, **extra)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"voice barge {action} failed: {e}"
    output = re.sub(r"\x1b\[[0-9;]*m", "", (done.stdout + done.stderr)).strip()
    if done.returncode != 0:
        return f"voice barge {action} failed: {output}"
    return output
