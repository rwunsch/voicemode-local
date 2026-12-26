"""The voice server brings the voice pill's window up: no launcher needed.

(Robert, 2026-11-10) The pill opens with the first voice session and closes with the last,
on every host. voice_pill_state.enter() calls ensure() after a session has entered a turn.
It is cheap when there is nothing to do: a few file reads and no process. It starts the
window only when all of these hold:

  - VOICEMODE_PILL is true (environment, then voicemode.env: voice_pill_state.setting)
  - VOICEMODE_PILL_AUTOSTART is not "off" (off: this server never starts or stops a window)
  - the user has not closed the pill (<base>/pill/closed; see voice_pill_state)
  - no pill backend is alive (<base>/pill/backend.json, written by voice_pill.main), or the one
    that is runs older code and is not in use (voice_pill_state.pill_in_use): then it is replaced
  - no start was tried in the last LAUNCH_SPACING_S (two sessions entering at once)

The window closes itself when no session is left (voice_pill.EXIT_DONE), so nothing this
starts outlives the last voice session for long.

A dictation (Task 6) starts it through start_for_dictation() instead: the same rules except the
user's close, which neither keeps it away nor is changed, so a quit pill shows only the
dictation box; its backend then stays up, hidden, while the dictation helper runs.

Every start from here may replace another install's unused pill (-Takeover / --takeover): a
start comes only from a voice turn or "show the pill". The window asks its backend whether the
running pill is in use (voice_pill.may_replace); if it is, or that is not known, it stays and
the reason is kept in <base>/pill/blocked.json.

Per OS, from the files apply.py copies into the voice_mode package:
  native Windows  powershell.exe -STA pill-windows.ps1 -BackendExe <python>
                  -BackendArgs "-m voice_mode.voice_pill --stdio" -DataDir <data dir>
  WSL             pill-windows.ps1 on the Windows side through Start-Process, backend
                  "<python>" "<package>/voice_pill.py" --stdio run through wsl.exe
  macOS           <pill python> voice_pill_mac.py --backend "<python>" "<package>/voice_pill.py"

Settings (environment first, as voice_pill_state.setting reads them):
  VOICEMODE_PILL_DATA_DIR  the window's folder on Windows (log, position, WebView2, and the
                           mutex and stop-event names). Default <VOICEMODE_NATIVE_ROOT>\\pill,
                           else <base>/pill/window.
  VOICEMODE_PILL_PYTHON    the backend's interpreter on Windows and WSL (default: this one); on
                           macOS the WINDOW's interpreter, the pill venv's python (default
                           ~/.voicemode/pill-venv/bin/python).
  VOICEMODE_PILL_BACKEND_PYTHON
                           the backend's interpreter on every platform, when set. On macOS
                           without it the backend runs in this server's own interpreter, never
                           in the pill venv (it has no numpy or sounddevice for the previews).
                           Both Python settings are read from the environment only.

Stdlib only, like voice_pill_state. A patch copied into voice_mode: it must not import
vml_supervisor, so _detach below is that package's procs.detach sequence, kept small here.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

if __package__ == "voice_mode":
    from voice_mode import voice_pill_state as st
else:  # loaded from patches/ (tests): the sibling file, never an installed voice_mode
    import voice_pill_state as st

HERE = Path(__file__).resolve().parent
AUTOSTART_SETTING = "VOICEMODE_PILL_AUTOSTART"
DATA_DIR_SETTING = "VOICEMODE_PILL_DATA_DIR"
PYTHON_SETTING = "VOICEMODE_PILL_PYTHON"
BACKEND_PYTHON_SETTING = "VOICEMODE_PILL_BACKEND_PYTHON"
LAUNCH_SPACING_S = 20.0   # the WSL window takes up to ~15 s to start its backend
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def platform_kind() -> str | None:
    """"windows", "wsl", "macos", or None where there is no window to start."""
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if os.environ.get("WSL_DISTRO_NAME") and shutil.which("powershell.exe"):
        return "wsl"
    return None


def autostart_on() -> bool:
    return str(st.setting(AUTOSTART_SETTING, "") or "").strip().strip('"').lower() != "off"


def backend_pid(base=None) -> int | None:
    """The pid of the pill backend that has written its pid and is still that process, or None."""
    info = st._read_json(st._base(base) / "backend.json")
    pid = info.get("pid")
    same = isinstance(pid, int) and st._alive_same(pid, info.get("start"), info.get("start_unknown") is True)
    return pid if same else None


def backend_alive(base=None) -> bool:
    return backend_pid(base) is not None


def _launch_due(base) -> bool:
    """Claims the next launch, unless one was claimed in the last LAUNCH_SPACING_S."""
    path = st._base(base) / "autostart.json"
    last = st._read_json(path).get("at")
    now = time.time()
    if isinstance(last, (int, float)) and 0 <= now - last < LAUNCH_SPACING_S:
        return False
    st._write_json(path, {"at": now, "pid": os.getpid()})
    return True


def older_unused(base=None) -> int | None:
    """The pid of this base's own backend when it runs older code and is not in use, else None."""
    if not backend_alive(base):
        return None
    info = st._read_json(st._base(base) / "backend.json")
    if not st.runs_older_code(info):
        return None
    used, _ = st.pill_in_use(st._base(base), st.upstream_home(), st.control_socket_path(), ignore=os.getpid())
    return info["pid"] if used is False else None


def older_kept(base=None) -> str:
    """Why this base's own pill, running older code, is kept (it is or may be in use); else ""."""
    if not backend_alive(base) or not st.runs_older_code(st._read_json(st._base(base) / "backend.json")):
        return ""
    used, why = st.pill_in_use(st._base(base), st.upstream_home(), st.control_socket_path(), ignore=os.getpid())
    return "" if used is False else why


def should_start(base=None, replacing=False) -> bool:
    kind = platform_kind()
    if kind is None or not st.pill_enabled() or not autostart_on():
        return False
    if kind == "macos" and not Path(mac_python()).exists():
        return False   # no pill venv yet: `voicemode-switch pill on` makes it
    return not st.pill_closed(base) and (replacing or not backend_alive(base))


def data_dir(base=None) -> Path:
    raw = st.setting(DATA_DIR_SETTING) or ""
    if raw:
        return Path(os.path.expanduser(os.path.expandvars(raw)))
    root = os.environ.get("VOICEMODE_NATIVE_ROOT")
    if root:
        return Path(root) / "pill"   # where voicemode_native.py has always kept it
    return st._base(base) / "window"


def backend_python() -> str:
    """The interpreter the backend (voice_pill.py --stdio) runs in, which also plays the voice
    previews, so it needs numpy and sounddevice. Environment only (a voicemode.env value is
    refused: a model can write that file). VOICEMODE_PILL_BACKEND_PYTHON wins everywhere. On
    macOS otherwise the server's own interpreter, because VOICEMODE_PILL_PYTHON there is the
    window's pill venv (no numpy). Elsewhere VOICEMODE_PILL_PYTHON, else the server's own."""
    explicit = st.trusted_env(BACKEND_PYTHON_SETTING)
    if explicit:
        return explicit
    if platform_kind() == "macos":
        return sys.executable
    return st.trusted_env(PYTHON_SETTING) or sys.executable


def mac_python() -> str:
    return st.trusted_env(PYTHON_SETTING) or str(Path.home() / ".voicemode" / "pill-venv" / "bin" / "python")


def windows_powershell() -> str:
    system = os.environ.get("SystemRoot", r"C:\Windows")
    return str(Path(system) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _wsl_windows_path(path: Path) -> str:
    return subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True,
                          check=True, timeout=10).stdout.strip()


def start_command(kind: str, base=None) -> list[str]:
    script = HERE / "pill-windows.ps1"
    if kind == "windows":
        return [windows_powershell(), "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", str(script),
                "-BackendExe", backend_python(),
                "-BackendArgs", subprocess.list2cmdline(["-m", "voice_mode.voice_pill", "--stdio"]),
                "-DataDir", str(data_dir(base)), "-Takeover"]
    if kind == "wsl":
        backend = f'"{backend_python()}" "{HERE / "voice_pill.py"}" --stdio'
        args = ",".join(_ps_quote(a) for a in (
            "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            f'"{_wsl_windows_path(script)}"', "-BackendCommand", f'"{backend.replace(chr(34), chr(92) + chr(34))}"',
            "-Takeover"))
        # Start-Process: the window is a Windows process of its own, not a child of this
        # WSL interop call, so it outlives the voice server that started it.
        return ["powershell.exe", "-NoProfile", "-Command",
                f"Start-Process powershell.exe -WindowStyle Hidden -ArgumentList {args}"]
    if kind == "macos":
        return [mac_python(), str(HERE / "voice_pill_mac.py"),
                "--backend", f'"{backend_python()}" "{HERE / "voice_pill.py"}" --stdio', "--takeover"]
    raise ValueError(kind)


def _log_file(base):
    return open(st._base(base) / "autostart.log", "ab")


def mac_window_log() -> Path:
    """The Mac window's own log, where voicemode-mcp used to send it."""
    return st.upstream_home() / "logs" / "pill-window.log"


# The middle process of _detach: starts the window in its own session, prints its pid, exits at
# once, so the window is reparented (launchd / init) and is no descendant of this server.
DETACH = (
    "import subprocess, sys\n"
    "cwd, log_path, *cmd = sys.argv[1:]\n"
    "with open(log_path, 'ab') as log:\n"
    "    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,\n"
    "                         start_new_session=True, close_fds=True)\n"
    "print(p.pid)\n"
)
DETACH_TIMEOUT_S = 10   # the middle answers in well under a second; a stalled one must not hold a start
last_failure = ""       # why the last start in this process did not happen (spawn sets it)


def _detach(command: list[str], log_path, env=None) -> tuple[int | None, str]:
    """POSIX: start command through a short-lived middle process, so it is no descendant of this
    server. (pid, "") or (None, the reason). The Copilot app kills a deleted chat's processes by
    ancestry: on a Mac (FELIX-MAC, 2026-11-13, n=1) a start_new_session child died within 1 s of
    the chat being deleted; one started through a middle process survived. Not os.fork: forking
    a threaded or asyncio process is unsafe on macOS."""
    try:
        done = subprocess.run([sys.executable, "-I", "-c", DETACH, os.getcwd(), str(log_path), *command],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
                              timeout=DETACH_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return None, f"the middle process timed out after {DETACH_TIMEOUT_S} s"
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return None, f"the middle process could not run: {e}"
    out, err = (done.stdout or "").strip(), (done.stderr or "").strip()[-300:]
    if done.returncode != 0:
        return None, f"the middle process exited with {done.returncode}: {err}"
    if not out.isascii() or not out.isdigit():
        return None, f"the middle process printed {out[-100:]!r}, not a pid: {err}"
    return int(out), ""


def spawn(command: list[str], kind: str, base=None):
    """Start the window detached. On Windows, break away from the server's Job Object
    where the job allows it, so the window outlives this server; else start it plainly
    (it then lives as long as the job, and the next turn of another session restarts it);
    the Popen is returned. Elsewhere through _detach, so the window is no descendant of the
    server (a chat's processes are killed by ancestry); its pid is returned, or None when it
    could not start (said in autostart.log, never raised).
    The start is logged in autostart.log. The Mac window writes its own log to stderr,
    which goes to mac_window_log(); the Windows window keeps its log in its data folder."""
    with _log_file(base) as log:
        log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} start: {json.dumps(command)}\n".encode())
        log.flush()
        if kind == "windows":
            # Windows PowerShell 5.1 must not inherit PowerShell 7's PSModulePath: it then lacks
            # Get-FileHash, which pill-windows.ps1 needs (voice_pill_state.powershell_env).
            common = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                          env=st.powershell_env(windows=True))
            flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            try:
                return subprocess.Popen(command, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **common)
            except OSError as e:
                log.write(f"breakaway refused ({e}); starting inside the job\n".encode())
                return subprocess.Popen(command, creationflags=flags, **common)
        if kind == "macos":
            path = mac_window_log()
            path.parent.mkdir(parents=True, exist_ok=True)
            log.write(f"window log: {path}\n".encode())
            log.flush()
        else:
            path = st._base(base) / "autostart.log"
        # From WSL the powershell.exe gets PSModulePath empty (voice_pill_state.powershell_env).
        pid, reason = _detach(command, path, st.powershell_env(windows=False) if kind == "wsl" else None)
        if pid is None:
            global last_failure
            last_failure = reason
            log.write(f"start failed: {reason}\n".encode())
        return pid


def start(base=None, show=False) -> tuple[str, str]:
    """Bring the window up if it should be up: ("started", ""), ("not_due", why) when it should
    not or a start was claimed in the last LAUNCH_SPACING_S (why: only when that is all that kept
    an unused older pill), or ("failed", why) when the start
    did not happen (Talos on FELIX #1813: a failed detached launch used to count as started).
    show: the user asked for the pill, so an earlier close is undone, after the running pill was
    judged: an old version hidden by the user is known to be unused only by that close."""
    replace = older_unused(base) if st.pill_enabled() and autostart_on() else None
    if show:
        st.set_pill_closed(False, base)
    if not should_start(base, replace is not None):
        return ("not_due", "")
    if not _launch_due(base):
        return ("not_due", f"a pill start was already made in the last {int(LAUNCH_SPACING_S)} s" if replace else "")
    if replace is not None:
        st._write_json(st._base(base) / "takeover.json", {"pid": replace, "at": time.time()})
    return _launch(base)


def _launch(base) -> tuple[str, str]:
    """Start the window process now: ("started", "") or ("failed", why)."""
    # Replaced by the real answer, or removed by the backend that comes up. Written here because
    # the window may get no answer to its question, and then nobody else can write one.
    st.set_blocked(f"The pill window was started but gave no answer; see {st._base(base) / 'autostart.log'} "
                   "and pill-window.log.", base, pending=True)
    global last_failure
    last_failure = ""
    kind = platform_kind()
    proc = None
    try:
        proc = spawn(start_command(kind, base), kind, base)
    finally:
        if proc is None:
            st.set_blocked(None, base)
    if proc is None:
        return ("failed", last_failure or f"the window process could not be started; see {st._base(base) / 'autostart.log'}")
    return ("started", "")


def start_for_dictation(base=None) -> tuple[str, str]:
    """The window for a dictation (Task 6): the words show in the pill, or in its box when the
    pill is not on screen. Started as start() would, except that a user's close (Quit pill) does
    not keep it away and is never changed: the window comes up hidden and shows only the box.
    Never replaces a running pill. ("started", ""), ("not_due", "") or ("failed", why)."""
    kind = platform_kind()
    if kind is None or not st.pill_enabled() or not autostart_on():
        return ("not_due", "")
    if kind == "macos" and not Path(mac_python()).exists():
        return ("not_due", "")
    if backend_alive(base) or not _launch_due(base):
        return ("not_due", "")
    return _launch(base)


def ensure(base=None) -> bool:
    """Bring the window up if it should be up. True only if a window process was started."""
    return start(base)[0] == "started"
