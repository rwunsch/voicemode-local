"""Process and port primitives: command lines, process trees, listeners, signals.

Moved from FELIX's voice.py (the origin; the newer fixes) and voicemode_native.py. `owned` keeps
the type checks from voicemode_native.py. psutil is optional and imported lazily, so the package
imports without it; on Windows the functions that need it say so through their return value
(None, a one-pid tree, an empty set) rather than raising at import.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

from .result import Result

WINDOWS = sys.platform == "win32"
LOOPBACK = "127.0.0.1"
STOP_SIGNALS = {getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name)}


def _psutil():
    try:
        import psutil
    except ImportError:
        return None
    return psutil


def _psutil_process(pid):
    psutil = _psutil()
    if psutil is None:
        return None
    try:
        return psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def port_free(port) -> bool:
    """True only when nothing answers on the port and it can be bound on loopback.

    On POSIX the bind probe sets SO_REUSEADDR, so a port left in TIME_WAIT by a service that died
    counts as free. That relies on the services binding with SO_REUSEADDR too: true for Python's
    HTTPServer and uvicorn (Kokoro); the macOS native whisper.cpp server is unverified."""
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((LOOPBACK, port)) == 0:
            return False
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as probe:
        if not WINDOWS:
            # As the services bind (HTTPServer, uvicorn): a port left in TIME_WAIT by a service that
            # died is usable, and a listener still refuses the bind. Windows' SO_REUSEADDR would
            # instead let the probe share a port in use, so it is not set there.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((LOOPBACK, port))
        except OSError:
            return False
    return True


def listener_pids(port) -> set[int]:
    """Process ids listening on a TCP port: psutil on Windows, lsof elsewhere."""
    if WINDOWS:
        psutil = _psutil()
        if psutil is None:
            return set()
        return {item.pid for item in psutil.net_connections("tcp")
                if item.status == psutil.CONN_LISTEN and item.laddr and item.laddr.port == port and item.pid}
    # By full path where it can be: a Mac keeps it in /usr/sbin, most Linux systems in /usr/bin.
    known = [path for path in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.path.exists(path)]
    lsof = known[0] if known else shutil.which("lsof") or "lsof"
    result = subprocess.run([lsof, "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
                            capture_output=True, text=True, check=False)
    return {int(line) for line in result.stdout.split() if line.isdigit()}


def process_command(pid) -> str | None:
    """A process's command line, or None when it is gone."""
    if WINDOWS:
        psutil = _psutil()
        process = _psutil_process(pid)
        if psutil is None or process is None:
            return None
        try:
            return " ".join(process.cmdline()) or None
        except psutil.Error:
            return None
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return None
    result = subprocess.run(["/bin/ps", "-ww", "-o", "command=", "-p", str(pid)],
                            capture_output=True, text=True, check=False)
    return result.stdout.strip() or None


def process_tree(pid) -> set[int]:
    """A process and everything it started. On Windows a virtual environment's python.exe starts
    the real interpreter as a child, and it is the child that listens (FELIX, VM, 2026-11-04)."""
    if not WINDOWS:
        return {pid}
    psutil = _psutil()
    process = _psutil_process(pid)
    if psutil is None:
        return {pid}
    if process is None:
        return set()
    try:
        return {pid, *(child.pid for child in process.children(recursive=True))}
    except psutil.Error:
        return {pid}


def _reap(pid) -> bool:
    """True when pid (or, negative, any member of that process group) was an exited child of ours
    and has now been reaped. A zombie still answers signal 0, and macOS has no /proc to tell it
    from a live process, so an exited child must be reaped before it can count as gone (final
    review I9). Not our child (ChildProcessError): False, and nothing is touched."""
    reaped = False
    while True:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return reaped
        except OSError:
            return reaped
        if done == 0:
            return reaped
        reaped = True
        if pid > 0:
            return True


def _alive(pid) -> bool:
    if _reap(pid):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie still answers signal 0
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def require_psutil() -> Result | None:
    """On Windows, Result("psutil_missing") when psutil cannot be imported; None otherwise.
    Callers check this before relying on listener_pids, process_command or kill_tree."""
    if WINDOWS and _psutil() is None:
        return Result("psutil_missing", "psutil is not installed; process lookups and stops "
                      "need it on Windows")
    return None


def _group_alive(pgid) -> bool:
    """True when any non-zombie process is in the group (zombies awaiting a reaper do not count).
    Our own exited members are reaped first (see _reap)."""
    _reap(-pgid)
    try:
        names = [n for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    for name in names:
        try:
            with open(f"/proc/{name}/stat") as fh:
                fields = fh.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if fields[0] != "Z" and int(fields[2]) == pgid:
            return True
    return False


def kill_tree(pid, timeout) -> Result | None:
    """Stop a process and its children; None once the tree is confirmed gone.

    Windows: kill the psutil tree and wait. POSIX: children are started with start_new_session,
    so the pid leads a process group; signal the group (SIGTERM, then SIGKILL once `timeout`
    seconds pass), or just the pid when it is not a group leader. Returns Result("kill_incomplete")
    when something is still alive afterwards, Result("psutil_missing") on Windows without psutil."""
    if WINDOWS:
        missing = require_psutil()
        if missing is not None:
            return missing
        psutil = _psutil()
        process = _psutil_process(pid)
        if process is None:
            return None
        try:
            members = [*process.children(recursive=True), process]
        except psutil.Error:
            members = [process]
        for member in members:
            with contextlib.suppress(psutil.Error):
                member.kill()
        _, alive = psutil.wait_procs(members, timeout=timeout)
        if alive:
            return Result("kill_incomplete", f"still alive after kill: {sorted(p.pid for p in alive)}",
                          {"pids": sorted(p.pid for p in alive)})
        return None
    try:
        group = os.getpgid(pid)
    except ProcessLookupError:
        return None
    except PermissionError:
        group = None
    leader = group == pid

    def send(sig):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if leader:
                os.killpg(group, sig)
            else:
                os.kill(pid, sig)

    def alive():
        return _group_alive(group) if leader else _alive(pid)

    send(signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive():
            return None
        time.sleep(0.05)
    send(signal.SIGKILL)
    deadline = time.monotonic() + min(max(timeout, 0.5), 5)
    while time.monotonic() < deadline:
        if not alive():
            return None
        time.sleep(0.05)
    return Result("kill_incomplete", f"process {pid} is still alive after SIGKILL", {"pids": [pid]})


def owned(entry, command_of=process_command) -> bool:
    """A recorded service counts as ours only while its command still matches. Anything that is
    not a dict with a positive int pid (a bool included) is not ours."""
    if not isinstance(entry, dict):
        return False
    pid = entry.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    command = command_of(pid)
    if not command or entry.get("marker", "\0") not in command:
        return False
    return entry.get("port") is None or f"--port {entry['port']}" in command


def unblock_stop_signals() -> None:
    # A child inherits the blocked-signal mask; the service must still stop on SIGTERM.
    if not WINDOWS:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)


@contextlib.contextmanager
def stop_signals_held():
    """Hold stop signals until a new service is recorded, so cleanup can find it. Windows has no
    signal mask, and nothing delivers these signals to a process there."""
    if WINDOWS:
        yield
        return
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def connector_options() -> dict:
    """The voice server talks to the app over this process's own input and output. A Mac passes
    those on by itself. On Windows, Python passes on nothing unless named, and the server then
    never hears a request (laptop, 2026-11-04: `initialize` got no answer in 120 s)."""
    if not WINDOWS:
        return {}
    return {"stdin": sys.stdin, "stdout": sys.stdout, "stderr": sys.stderr,
            "creationflags": subprocess.CREATE_NO_WINDOW}


def background_options() -> dict:
    """How to start a process that outlives this one, with no window."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def powershell_env(env=None, windows=WINDOWS) -> dict:
    """The environment for a Windows PowerShell 5.1 child (powershell.exe): env, by default this
    process's, as a new dict without PSModulePath. PowerShell 7 puts its own module folders first
    there; a 5.1 that inherits them loads 7's Microsoft.PowerShell.Utility and then knows no
    Get-FileHash or Invoke-RestMethod (a Windows VM run from pwsh 7, 2026-12-04). Without the
    variable 5.1 builds its own default. From WSL (windows=False) a Windows process takes its
    environment from the wsl.exe that started the session, not from Linux, so the variable is
    passed there empty, through WSLENV, which also makes 5.1 build its default (measured 2026-12-04).
    voice_pill_state.powershell_env is a copy of this for the code installed into voice_mode."""
    out = {key: value for key, value in (os.environ if env is None else env).items()
           if key.upper() != "PSMODULEPATH"}
    if not windows:
        names = [n for n in out.get("WSLENV", "").split(":") if n and n.split("/")[0].upper() != "PSMODULEPATH"]
        out["PSModulePath"] = ""
        out["WSLENV"] = ":".join(names + ["PSModulePath"])
    return out


def alive(pid) -> bool:
    """True while pid is a live, non-zombie process (POSIX). For a detached process, which is not
    our child, this is how its exit is seen: there is no Popen and no exit code."""
    return _alive(pid)


# The middle process of detach: starts the target in its own session, prints its pid, exits at
# once, so the target is reparented (to launchd / init) and is no descendant of this process. The
# target must stop on SIGTERM even when the caller held stop signals (stop_signals_held), which a
# child inherits: they are unblocked in the target only.
DETACH = (
    "import signal, subprocess, sys\n"
    "cwd, log_path, *cmd = sys.argv[1:]\n"
    "stops = {getattr(signal, n) for n in ('SIGTERM', 'SIGINT', 'SIGHUP') if hasattr(signal, n)}\n"
    "def unblock():\n"
    "    signal.pthread_sigmask(signal.SIG_UNBLOCK, stops)\n"
    "with open(log_path, 'ab') as log:\n"
    "    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,\n"
    "                         start_new_session=True, close_fds=True, preexec_fn=unblock)\n"
    "print(p.pid)\n"
)


def detach(argv, cwd, log_path, env=None, timeout=60) -> Result:
    """POSIX: start argv so that it is no descendant of this process, and return its pid.

    Why: the Copilot app kills a deleted chat's processes by ancestry. On a Mac (FELIX-MAC,
    2026-11-13, n=1 each) children started with start_new_session=True still died within 1 s of the
    chat being deleted; a process started through a short-lived middle process (so reparented to
    launchd) survived with the same pid and port, and so did its own children. This mirrors FELIX's
    start_outside_chats (felix-framework 4cee983fc). Deliberately not os.fork: forking a threaded or
    asyncio process is unsafe on macOS.

    The middle runs `sys.executable -I -c DETACH cwd log_path *argv` with env (so the target inherits
    it); its stdout must be the target's pid and its exit code 0. stdout and stderr of the target go
    to log_path (opened for append).

    Result("detached", data {"pid": int}); Result("detach_failed", reason) for a middle that
    printed something else, exited non-zero (the tail of its stderr), timed out or could not run;
    Result("detach_unsupported") on Windows, where the Job Object / host path is used instead."""
    if WINDOWS:
        return Result("detach_unsupported", "detach is POSIX only; Windows starts outside the chat's "
                      "job through the host")
    command = [sys.executable, "-I", "-c", DETACH, str(cwd), str(log_path), *[str(a) for a in argv]]
    try:
        done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Result("detach_failed", f"the middle process timed out after {timeout} s",
                      {"argv": [str(a) for a in argv]})
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return Result("detach_failed", f"the middle process could not run: {error}",
                      {"argv": [str(a) for a in argv]})
    out = (done.stdout or "").strip()
    err = (done.stderr or "").strip()[-300:]
    if done.returncode != 0:
        return Result("detach_failed", f"the middle process exited with {done.returncode}: {err}",
                      {"argv": [str(a) for a in argv], "returncode": done.returncode})
    if not out.isascii() or not out.isdigit():
        return Result("detach_failed", f"the middle process printed {out[-100:]!r}, not a pid: {err}",
                      {"argv": [str(a) for a in argv]})
    return Result("detached", f"process {out}", {"pid": int(out)})
