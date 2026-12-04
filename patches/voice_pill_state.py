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
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import socket
import subprocess
import shutil
import sys
import tempfile
import threading
import time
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


def register_session(pid: int, label: str, voice: str | None, base=None) -> None:
    _write_json(_session_path(pid, base), {
        "pid": int(pid), "label": label, "voice": voice,
        **_identity(pid), "started_at": time.time(),
        "last_voice_at": None,
    })


def touch_session(pid: int, voice: str | None = None, base=None,
                  label: str | None = None, *, session_id: str | None = None) -> None:
    path = _session_path(pid, base)
    s = _read_json(path)
    if not s:
        return
    s["last_voice_at"] = time.time()
    if voice is not None:
        s["voice"] = voice
    if label is not None:
        s["label"] = label
    if session_id:
        s["session_id"] = session_id
    else:
        s.pop("session_id", None)
    _write_json(path, s)


def mark_stopped(pid: int, stopped: bool, base=None, *, hide=False) -> None:
    """Keep the session listed; End voice may also hide its Pill until the next turn."""
    path = _session_path(pid, base)
    s = _read_json(path)
    if s:
        s["stopped"] = stopped
        if stopped and hide:
            s["hide_after_end"] = True
        elif not stopped:
            s.pop("hide_after_end", None)
        _write_json(path, s)


def unregister_session(pid: int, base=None) -> None:
    _unlink(_session_path(pid, base))
    _unlink(_barge_told_path(pid, base))  # voice again: say it again, as before
    _unlink(_helpers_told_path(pid, base))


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
            continue
        row = {k: s.get(k) for k in ("pid", "label", "voice", "started_at", "last_voice_at", "stopped")}
        if s.get("hide_after_end"):
            row["hide_after_end"] = True
        out.append(row)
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
    value, status = _read_json_state(_base(base) / "mic-mute.json")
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


async def wait_for_mic(until, poll: float = 0.08, base=None) -> None:
    while (mic_muted(base) or is_paused(base)) and not until():
        await asyncio.sleep(poll)


# -- per-session voice/language override ------------------------------------

def _override_path(pid, base) -> Path:
    return _base(base) / f"override-{int(pid)}.json"


def set_override(pid: int, voice: str | None, language: str | None, base=None) -> None:
    """Recorded with the process start, so a reused pid cannot inherit the choice: voice_stop
    unregisters the session but leaves the override, and the session may come back."""
    path = _override_path(pid, base)
    data = {k: v for k, v in (("voice", voice), ("language", language)) if v}
    if data:
        _write_json(path, {**data, "start": process_start(pid)})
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


def pill_choice(pid: int, base=None, home=None) -> dict:
    """This session's override; without one, the pill's last choice (unless
    VOICEMODE_PILL_REMEMBER_LAST=false). The one resolver for the voice, the language note,
    the speech-recognition language, the window and a partial change in the pill."""
    override = get_override(pid, base)
    if override or not _setting_on(REMEMBER_LAST_SETTING, home):
        return override
    return get_last_choice(base)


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
    VOICEMODE_PILL_VOICE_FOLLOWS_LANGUAGE=false."""
    _KEPT_NOTES.pop(pid, None)
    pinned = pill_choice(pid, base).get("voice")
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
HELPER_NAMES = {"pill": "the voice pill", "ptt": "push-to-talk", "barge": "interrupt by voice"}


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
    return note + _barge_note_once(pid, base) + _helpers_note_once(pid, base)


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


async def enter(pid: int, label: str, voice: str | None, base=None, *, session_id: str | None = None) -> str | None:
    """Runs before the conch is taken: a waiting session must not hold the floor.

    Returns a message for the agent if this session was stopped, else None.
    """
    began = time.time()
    voice = effective_voice(pid, voice, base)
    current = _read_json(_session_path(pid, base))
    if not current or current.get("start") != process_start(pid):
        # Before registering: is anyone else still here? If not, voice restarts from scratch.
        if not any(s["pid"] != pid for s in live_sessions(base)):
            set_pill_closed(False, base)
        register_session(pid, label, voice, base)
    touch_session(pid, voice, base, label=label, session_id=session_id)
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


# -- control socket (shared by the barge trigger and the pill backend) -------

def control_socket_path() -> Path:
    # Upstream's variable is VOICEMODE_CONTROL_SOCKET, default BASE_DIR/control.sock (config.py).
    explicit = os.getenv("VOICEMODE_CONTROL_SOCKET")
    if explicit:
        return Path(os.path.expanduser(os.path.expandvars(explicit)))
    return voicemode_base() / "control.sock"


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


def request_done(path: Path, *, recording=None):
    """The pill's Done in one exchange (Talos on FELIX #2104): True if the server applied it,
    False if it refused (no recording running, or speaking), None if this server has no
    vml_done (older voice server: no reply), so the caller falls back to the old check."""
    if not _use_pipe() and not path.exists():
        return False
    try:
        payload = {"command": "vml_done"} if recording is None else {
            "command": "vml_send_recording", "recording": recording}
        reply = _exchange(path, payload, want_reply=True)
    except (OSError, ValueError):
        return None
    if isinstance(reply, dict) and reply.get("action") == payload["command"]:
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
