"""Read the dictation helper's status, and ask it to stop (voicemode-local, 2026-12-04).

  socket_path(home=None)  <home>/dictation.sock; home defaults to voice-mode's base folder
                          (VOICEMODE_BASE_DIR, else ~/.voicemode, as voice_pill_state reads it)
  status(home=None)       the helper's status as a dict, or {} when no helper answers
  request_stop(pid, home=None)  ask the helper with that pid to stop; True when it says it will
  Endpoint(path, answer, stop=None)  the helper's side: serves answer() to each status request,
                          and calls stop() at a stop request for its own process

The helper (patches/dictation.py) serves one JSON line per connection: the request
{"cmd": "status"} is answered with {state, text, message, seq, key}. {"cmd": "stop", "pid": n} is
answered {"stopping": true} by the helper n names, then it stops; {"error": "other"} by any other
helper, {"error": "unknown"} by one that serves no stop (an older one; on a Mac and Linux, where a
signal stops it as well). On Windows the endpoint is
a named pipe through control_transport (owned by and open to this user only; a pipe served by
anyone else is refused before anything is read). Elsewhere it is an AF_UNIX socket file with
mode 0600. status() never raises and gives up after TIMEOUT_S in all, so the pill can ask it
ten times a second.

The text field holds the words recognised so far: they stay in memory, never on disk or in a
log, here as in the helper. Standard library only; no import of voice_mode.
"""
from __future__ import annotations

import errno
import importlib.util
import json
import logging
import os
import socket
import stat
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("voice_mode.dictation")

SOCKET_NAME = "dictation.sock"
LOCK_NAME = "dictation.lock"
TIMEOUT_S = 0.3
STOP_TIMEOUT_S = 1.0     # a stop request may wait longer: with no answer the helper is killed
MAX_ANSWER = 64 * 1024

_HERE = Path(__file__).resolve().parent
_LOADED = {}


def _beside(name: str):
    """voice_mode.<name> when installed, else the file beside this one (patches/ in the repo).
    Never a bare module of that name found elsewhere on sys.path."""
    installed = sys.modules.get(f"voice_mode.{name}")
    if installed is not None:
        return installed
    if name not in _LOADED:
        path = _HERE / f"{name}.py"
        if not path.is_file():
            raise OSError(f"no {name} at {path}")
        spec = importlib.util.spec_from_file_location(f"_vml_dictation_{name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _LOADED[name] = module
    return _LOADED[name]


def _control_transport():
    return _beside("control_transport")


def _use_pipe() -> bool:
    return not hasattr(socket, "AF_UNIX")


def socket_path(home=None) -> Path:
    if home is not None:
        return Path(home) / SOCKET_NAME
    return _beside("voice_pill_state").voicemode_base() / SOCKET_NAME


def connect(path, timeout: float):
    """A connected client end: the owner-checked pipe on Windows, else AF_UNIX."""
    if _use_pipe():
        return _control_transport().connect(path, timeout)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(str(path))
    except BaseException:
        s.close()
        raise
    return s


def status(home=None) -> dict:
    """The helper's status, or {} when there is none, it is not ours, or it does not answer in
    time. Never raises."""
    return _request({"cmd": "status"}, home, TIMEOUT_S)


def request_stop(pid, home=None) -> bool:
    """Ask the helper whose process, or whose launcher (a virtual environment's pythonw.exe), has
    this pid to stop as a signal would. True: it said it will; the caller waits for its end. False:
    no answer in time, another process, or a helper that serves no stop. Never raises."""
    return _request({"cmd": "stop", "pid": pid}, home, STOP_TIMEOUT_S).get("stopping") is True


def _request(request, home, timeout) -> dict:
    """The endpoint's answer to one request, or {} (absent, refused, slow, garbled)."""
    deadline = time.monotonic() + timeout
    try:
        path = socket_path(home)
        if not _use_pipe() and not path.exists():
            return {}
        with connect(path, timeout) as conn:
            conn.sendall((json.dumps(request) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf and len(buf) < MAX_ANSWER:
                left = deadline - time.monotonic()
                if left <= 0:
                    return {}
                conn.settimeout(left)
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
        answer = json.loads(buf.split(b"\n", 1)[0])
    except Exception:  # noqa: BLE001 - absent, refused, slow or garbled: no status
        return {}
    return answer if isinstance(answer, dict) else {}


class Endpoint:
    """The status endpoint: one JSON line in ({"cmd": "status"}), one JSON line out (answer()),
    per connection. With `stop`, {"cmd": "stop", "pid": n} calls it, once answered, when n is this
    process or its parent (_ours). Windows: control_transport's named pipe for `path`, owned by and open to
    this user only, refused when the name is taken. Elsewhere: an AF_UNIX socket file with mode
    0600, served while holding a flock on dictation.lock beside it, from before the look at the
    socket until after its removal. The lock file itself stays: removing it would let two helpers
    lock two files of that name. A lock someone else holds is PermissionError.
    A socket already there is replaced only when connecting to it is refused (ECONNREFUSED: its
    server is dead); when a server answers, or the connect fails in any other way (EACCES, a
    timeout), it is kept, the log says the errno's name, and start() raises PermissionError.
    Nothing it is sent is logged."""

    ACCEPT_S = 0.2
    READ_S = 1.0

    def __init__(self, path, answer, stop=None):
        self.path = Path(path)
        self._answer = answer
        self._stop = stop
        self._server = None
        self._ino = None
        self._lock_fd = None
        self._closed = threading.Event()
        self._thread = None

    def start(self) -> None:
        if not hasattr(socket, "AF_UNIX"):
            self._server = _control_transport().create_server(self.path)
        else:
            self._lock()
            try:
                self._server = self._bind_unix()
            except BaseException:
                self._unlock()
                raise
        self._server.settimeout(self.ACCEPT_S)
        self._thread = threading.Thread(target=self._accept_loop, name="dictation-endpoint", daemon=True)
        self._thread.start()

    def _lock(self) -> None:
        import fcntl   # not on Windows
        path = self.path.with_name(LOCK_NAME)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)   # not inherited by child processes
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise PermissionError(f"{path} is held by another process") from None
        except BaseException:
            os.close(fd)
            raise
        self._lock_fd = fd

    def _unlock(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None

    def _bind_unix(self):
        """Lock held (_lock): only then may a dead server's file be removed."""
        path = self.path
        if os.path.lexists(path):
            try:
                connect(path, 0.3).close()
            except FileNotFoundError:
                pass                              # gone meanwhile: nothing to replace
            except OSError as exc:
                if not stat.S_ISSOCK(os.lstat(path).st_mode):
                    raise FileExistsError(f"{path} is not a socket")
                if exc.errno != errno.ECONNREFUSED:   # slow is not dead
                    code = errno.ETIMEDOUT if isinstance(exc, socket.timeout) else exc.errno
                    log.warning("dictation: socket_kept %s", errno.errorcode.get(code, "unknown"))
                    raise PermissionError(f"{path} did not refuse the connection; kept") from None
                path.unlink()                     # a dead server's file
            else:
                raise PermissionError(f"{path} is served by another process")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            s.bind(str(path))
        except BaseException:
            s.close()
            raise
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        self._ino = os.stat(path).st_ino
        s.listen(8)
        return s

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._closed.is_set():
                    return
                time.sleep(0.1)
                continue
            threading.Thread(target=self._serve, args=(conn,), name="dictation-endpoint-client",
                             daemon=True).start()

    @staticmethod
    def _ours(pid) -> bool:
        """This process, or the launcher that started it: a virtual environment's pythonw.exe runs
        the real one as its child, and `dictate run` records the launcher's pid."""
        return isinstance(pid, int) and not isinstance(pid, bool) and pid in (os.getpid(), os.getppid())

    def _serve(self, conn) -> None:
        stopping = False
        try:
            with conn:
                conn.settimeout(self.READ_S)
                buf = b""
                while b"\n" not in buf and len(buf) < 4096:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                try:
                    request = json.loads(buf.split(b"\n", 1)[0])
                except ValueError:
                    request = None
                if isinstance(request, dict) and request.get("cmd") == "status":
                    try:
                        reply = self._answer()
                    except Exception as exc:  # noqa: BLE001 - the endpoint keeps serving
                        log.warning("dictation: status failed: %s", type(exc).__name__)
                        reply = {"error": "failed"}
                elif isinstance(request, dict) and request.get("cmd") == "stop" and self._stop is not None:
                    stopping = self._ours(request.get("pid"))
                    reply = {"stopping": True} if stopping else {"error": "other"}
                else:
                    reply = {"error": "unknown"}
                conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - one client's trouble is its own
            log.debug("dictation: endpoint client: %s", type(exc).__name__)
        if stopping:   # after the answer, also when the client did not wait for it
            log.info("dictation: stop_requested")
            self._stop()

    def close(self, keep_lock=False) -> None:
        """Stop serving and remove the socket. keep_lock: leave the lock to the process's end."""
        if self._closed.is_set():
            return
        self._closed.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(2.0)
        if self._ino is not None:
            try:
                if os.stat(self.path).st_ino == self._ino:   # still ours, not a later helper's
                    self.path.unlink()
            except OSError:
                pass
        if not keep_lock:
            self._unlock()   # last: the socket is gone before another helper may look
