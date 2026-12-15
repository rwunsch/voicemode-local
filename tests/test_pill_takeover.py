"""A new voice pill replaces an unused old one, and never one that is in use (2026-12-03).

The Windows tests run pill-windows.ps1 from WSL in native mode: its mutex and stop event are
named after a temporary folder, VOICEMODE_PILL is false so no window opens, and the "old pill" is a
PowerShell holding those names. The macOS tests use fakes: nothing here has run on a Mac.
"""
import importlib.util
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
sys.path.insert(0, str(PATCHES))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, PATCHES / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


st = _load("voice_pill_state")
pa = _load("pill_autostart")
vp = _load("voice_pill")
ME = os.getpid()


@pytest.fixture(autouse=True)
def no_distro(monkeypatch):
    """The log lines here name no distro; a test run in WSL has one."""
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)


@pytest.fixture
def sleeper():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    yield p
    p.kill()
    p.wait()


class Old:
    """A running pill: its base and home, and a live process as its backend."""

    def __init__(self, tmp, pid):
        self.base, self.home, self.sock = tmp / "old" / "pill", tmp / "old", tmp / "old.sock"
        (self.base / "sessions").mkdir(parents=True)
        self.pid = pid
        self.backend()

    def backend(self, **extra):
        st._write_json(self.base / "backend.json", {"pid": self.pid, "start": st.process_start(self.pid), **extra})

    def line(self, pid=None):
        return (f"15:01:39.982  backend: voice_pill: started pid={pid or self.pid} base={self.base} "
                f"home={self.home} sock={self.sock} TZ=")

    def hide(self):
        (self.base / "closed").write_text("1")

    def session(self, pid):
        (self.base / "sessions" / f"{pid}.json").write_text(json.dumps({"pid": pid}))

    def conch(self, pid):
        (self.home / "conch").write_text(json.dumps({"pid": pid}))

    def _listen(self):
        """The server end of this pill's control channel, as the voice server makes it: a Unix
        socket, or where there is none (Windows) the named pipe for that path, which is what
        voice_pill_state asks there (_connect: control_transport)."""
        if st._use_pipe():
            return st._control_transport().create_server(self.sock)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(self.sock))
        srv.listen(8)
        return srv

    def serve(self, **status):
        """A voice server on this pill's own control socket."""
        srv = self._listen()

        def run():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                with c:
                    line = b""
                    while b"\n" not in line:   # recv, not makefile: a pipe connection has none
                        chunk = c.recv(4096)
                        if not chunk:
                            break
                        line += chunk
                    c.sendall((json.dumps(status) + "\n").encode())
        threading.Thread(target=run, daemon=True).start()
        return srv

    def silent(self):
        """A server that listens but never answers: nothing accepts."""
        return self._listen()

    def used(self, ignore=None):
        return st.pill_in_use(self.base, self.home, self.sock, ignore)


@pytest.fixture
def old(tmp_path, sleeper):
    return Old(tmp_path, sleeper.pid)


# -- in use or not ------------------------------------------------------------

def test_an_old_version_hidden_by_the_user_is_unused(old):
    old.hide()
    assert old.used()[0] is False


def test_an_old_version_that_shows_is_unknown_even_with_idle_sessions(old):
    old.session(ME)
    used, why = old.used()
    assert used is None and "older version" in why


def test_a_turn_now_is_use_even_when_hidden(old):
    old.hide()
    old.session(ME)
    old.conch(ME)
    assert old.used()[0] is True


def test_another_installs_turn_or_the_asking_chats_own_is_not_use(old):
    old.hide()
    old.conch(ME)                       # holds the shared conch, but is no chat of that pill
    assert old.used()[0] is False
    old.session(ME)
    assert old.used(ignore=ME)[0] is False


@pytest.mark.parametrize("ago, used", [(60, True), (590, True), (700, False), (-2, True), (-50, None), (-9e9, None)])
def test_the_last_turn_decides_for_a_pill_that_shows(old, ago, used):
    old.backend(turn_at=time.time() - ago)
    assert old.used()[0] is used


def test_a_pause_held_by_the_pill_is_use(old):
    old.hide()
    st._write_json(old.base / "paused.json", {"owner": old.pid, "start": st.process_start(old.pid)})
    assert old.used()[0] is True
    assert (old.base / "paused.json").exists()


@pytest.mark.parametrize("name", ["conch", "backend.json"])
def test_an_unreadable_file_is_unknown_not_unused(old, name):
    old.hide()
    old.conch(ME)
    path = old.home / name if name == "conch" else old.base / name
    path.write_text("{half")
    assert old.used()[0] is None


def test_judging_never_writes_into_the_other_base(old):
    old.session(999999)                 # a dead chat: live_sessions would delete it
    before = sorted(p.name for p in old.base.rglob("*"))
    old.used()
    assert sorted(p.name for p in old.base.rglob("*")) == before


# -- a turn going on now ----------------------------------------------------------

@pytest.mark.parametrize("kind", ["speaking", "listening", "holding"])
def test_its_own_server_in_a_turn_is_use_whoever_holds_the_floor(old, kind):
    old.hide()
    srv = old.serve(**{kind: True})
    try:
        assert old.used()[0] is True
        old.conch(ME)                      # a chat of another install: its turn is another one
        assert old.used()[0] is True
        assert old.used(ignore=ME)[0] is True
    finally:
        srv.close()


def test_a_shared_socket_tells_only_about_the_floor_holder(old, monkeypatch):
    """One socket for both installs (VOICEMODE_CONTROL_SOCKET): it speaks for whoever has the floor."""
    old.hide()
    monkeypatch.setenv("VOICEMODE_CONTROL_SOCKET", str(old.sock))
    srv = old.serve(speaking=True)
    try:
        assert old.used()[0] is True       # no holder known: not told apart
        old.conch(ME)
        assert old.used()[0] is False      # another install's chat
        old.session(ME)
        assert old.used()[0] is True       # its own chat
        assert old.used(ignore=ME)[0] is False
    finally:
        srv.close()


def test_a_server_that_answers_idle_is_no_turn(old):
    old.hide()
    srv = old.serve(speaking=False, listening=False)
    try:
        assert old.used()[0] is False
    finally:
        srv.close()


def test_a_socket_that_does_not_answer_is_unknown(old):
    old.hide()
    with old.silent():
        assert old.used()[0] is None


def test_an_empty_answer_is_unknown(old):
    old.hide()
    with old.serve():
        assert old.used()[0] is None


def test_a_pipe_that_does_not_answer_is_unknown_and_an_absent_one_is_no_turn(old, monkeypatch):
    old.hide()
    monkeypatch.setattr(st, "_use_pipe", lambda: True)

    def failing(exc):
        def exchange(*a, **k):
            raise exc
        monkeypatch.setattr(st, "_exchange", exchange)
    failing(FileNotFoundError())
    assert old.used()[0] is False
    for exc in (PermissionError(), socket.timeout(), ValueError()):
        failing(exc)
        assert old.used()[0] is None


def test_the_floor_holder_must_be_alive_and_its_hold_not_expired(old):
    old.hide()
    old.session(ME)
    (old.home / "conch").write_text(json.dumps({"pid": ME, "held": True, "expires": "2020-01-01T00:00:00"}))
    assert old.used()[0] is False
    (old.home / "conch").write_text(json.dumps({"pid": ME, "held": True, "expires": "2999-01-01T00:00:00"}))
    assert old.used()[0] is True
    old.session(999999)
    old.conch(999999)                      # dead
    assert old.used()[0] is False


def test_a_pause_whose_owner_is_gone_is_not_use(old):
    old.hide()
    for owner, start in ((999999, "1"), (old.pid, "another process's start")):
        st._write_json(old.base / "paused.json", {"owner": owner, "start": start})
        assert old.used()[0] is False


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="file modes")
@pytest.mark.parametrize("what", ["conch", "paused.json", "sessions", "closed"])
def test_what_cannot_be_read_is_unknown(old, what, monkeypatch):
    old.hide()
    if what == "closed":
        real = os.stat

        def stat(p, *a, **k):
            if str(p).endswith("closed"):
                raise PermissionError(p)
            return real(p, *a, **k)
        monkeypatch.setattr(st.os, "stat", stat)
        assert old.used()[0] is None
        old.backend(turn_at=1.0)           # read as "not hidden" it would be unused too
        assert old.used()[0] is None
        return
    path = old.home / what if what == "conch" else old.base / what
    if not path.exists():
        path.write_text("{}")
    mode = path.stat().st_mode
    path.chmod(0)
    try:
        assert old.used()[0] is None
    finally:
        path.chmod(mode)


# -- which pill is running ------------------------------------------------------

START = "pill window starting: distro=Ubuntu backend=x"


def test_the_window_log_names_the_running_backend(old):
    found, _ = st.running_pill(["14:00  " + START, old.line()], "Ubuntu")
    assert found["pid"] == old.pid and found["base"] == str(old.base) and found["sock"] == str(old.sock)


def test_a_reused_pid_is_not_the_backend(old):
    st._write_json(old.base / "backend.json", {"pid": old.pid, "start": "another start"})
    assert st.running_pill([START, old.line()], "Ubuntu")[0] is None


def test_the_backend_file_must_name_the_logged_pid(old):
    st._write_json(old.base / "backend.json", {"pid": ME, "start": st.process_start(old.pid)})
    assert st.running_pill([START, old.line()], "Ubuntu")[0] is None


@pytest.mark.parametrize("make", [
    lambda o: [],
    lambda o: [START, o.line(), "15:00 pill window stopped: code 0"],
    lambda o: [START, o.line(), START],                       # a later window, no backend yet
    lambda o: [START, o.line(pid=999999)],                    # dead
    lambda o: [START, o.line(pid=ME)],                        # alive, but not that base's backend
    lambda o: [START.replace("Ubuntu", "Debian"), o.line()],
    lambda o: ["pill window starting: native backend=x", o.line()],
])
def test_anything_less_than_certain_is_unknown(old, make):
    found, why = st.running_pill(make(old), "Ubuntu")
    assert found is None and why


# -- the answer the window gets -------------------------------------------------

@pytest.fixture
def mine(tmp_path):
    return tmp_path / "new" / "pill"


def test_a_hidden_old_pill_is_replaced(old, mine):
    old.hide()
    assert vp.may_replace([old.line()], mine) == {"replace": True, "pid": old.pid}
    kept = st.blocked(mine)
    assert kept["pending"] is True     # holds only if the old one does not close
    assert "asked" not in kept["reason"] and "did not close" in kept["reason"]   # not asked yet


def test_a_used_or_unknown_pill_stays_and_the_reason_is_kept(old, mine):
    out = vp.may_replace([old.line()], mine)
    assert out["replace"] is False and "older version" in out["reason"] and str(old.base) in out["reason"]
    assert st.blocked(mine)["reason"] == out["reason"] and not st.blocked(mine)["pending"]
    assert vp.may_replace([], mine)["replace"] is False


def _approve(base, pid, at=None):
    st._write_json(base / "takeover.json", {"pid": pid, "at": time.time() if at is None else at})


def test_the_servers_verdict_on_its_own_base_counts_for_a_minute(old):
    _approve(old.base, old.pid)
    assert vp.may_replace([old.line()], old.base)["replace"] is True


@pytest.mark.parametrize("ago", [61, -30])
def test_an_old_or_future_approval_does_not_count(old, ago):
    _approve(old.base, old.pid, time.time() - ago)
    assert vp.may_replace([old.line()], old.base)["replace"] is False


def test_an_approval_is_for_one_backend_of_one_base(old, mine):
    _approve(old.base, ME)                  # another backend
    assert vp.may_replace([old.line()], old.base)["replace"] is False
    _approve(st._base(mine), old.pid)       # approved in another base
    assert vp.may_replace([old.line()], mine)["replace"] is False


def test_an_approval_does_not_excuse_a_turn_going_on_now(old):
    _approve(old.base, old.pid)
    old.session(ME)
    old.conch(ME)
    assert vp.may_replace([old.line()], old.base)["replace"] is False
    st._write_json(old.base / "autostart.json", {"pid": ME})   # the asking chat's own turn
    assert vp.may_replace([old.line()], old.base)["replace"] is True


def test_an_approval_does_not_excuse_an_unknown_turn(old):
    _approve(old.base, old.pid)
    with old.silent():
        out = vp.may_replace([old.line()], old.base)
    assert out["replace"] is False and "not known" not in out["reason"] and "does not answer" in out["reason"]


def test_the_chat_that_asks_is_not_a_turn_of_the_old_pill(old, mine):
    old.hide()
    old.session(ME)
    old.conch(ME)
    assert vp.may_replace([old.line()], mine)["replace"] is False
    st._write_json(st._base(mine) / "autostart.json", {"pid": ME})
    assert vp.may_replace([old.line()], mine)["replace"] is True


@pytest.mark.skipif(os.name == "nt", reason="a WSL backend's rule; faking sys.platform on Windows makes the "
                    "liveness check os.kill(pid, 0), which is a Ctrl-C to this console there")
def test_the_distro_of_this_backend_must_be_the_old_pills(old, mine, monkeypatch):
    old.hide()
    monkeypatch.setattr(vp.sys, "platform", "linux")
    for distro, ok in (("Ubuntu", True), ("Debian", False)):
        monkeypatch.setenv("WSL_DISTRO_NAME", distro)
        assert vp.may_replace([START, old.line()], mine)["replace"] is ok


def test_an_unknown_pill_names_the_way_out(mine):
    reason = vp.may_replace([], mine)["reason"].lower()
    assert "hide" in reason and "quit" in reason and "end its window" in reason


def test_the_command_line_answers_one_json_line(old, tmp_path):
    old.hide()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VOICEMODE", "WSL_DISTRO"))}
    # Both: Windows' Path.home() reads USERPROFILE, not HOME. With HOME alone, a Windows run
    # wrote this answer's blocked.json into the real %USERPROFILE%\\.voicemode\\pill (2026-12-04).
    env["HOME"] = env["USERPROFILE"] = str(tmp_path / "newhome")
    done = subprocess.run([sys.executable, str(PATCHES / "voice_pill.py"), "--may-replace"],
                          input=old.line() + "\n", capture_output=True, text=True, env=env, timeout=30)
    assert json.loads(done.stdout) == {"replace": True, "pid": old.pid}, done.stderr
    assert (tmp_path / "newhome" / ".voicemode" / "pill" / "blocked.json").exists()   # the note, here


# -- the backend: turn times, and ending on Quit / hide ----------------------------

@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.delenv("VOICEMODE_PILL_AUTOSTART", raising=False)
    monkeypatch.setattr(st, "upstream_home", lambda: tmp_path / "vm")
    monkeypatch.setattr(vp, "gather", lambda c: {"phase": "idle", "visible": True})
    monkeypatch.setattr(vp, "IDLE_INTERVAL_S", 0.05)
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    return c


def _run(ctx, during):
    r, w = os.pipe()
    out, result = io.StringIO(), {}
    t = threading.Thread(target=lambda: result.update(v=vp.run_stdio(ctx, stdin_fd=r, out=out)), daemon=True)
    t.start()
    time.sleep(0.2)
    during(w)
    t.join(2)
    ended = not t.is_alive()
    os.close(w)
    t.join(5)
    os.close(r)
    return result.get("v") if ended else None


def test_quit_ends_the_backend_and_the_close_sticks(ctx):
    assert _run(ctx, lambda w: os.write(w, b'{"cmd":"dismiss"}\n')) == vp.EXIT_DONE
    assert st.pill_closed(ctx.base)


def test_quit_hides_only_where_show_could_not_start_a_pill(ctx, monkeypatch):
    monkeypatch.setenv("VOICEMODE_PILL_AUTOSTART", " OFF ")
    assert _run(ctx, lambda w: os.write(w, b'{"cmd":"dismiss"}\n')) is None
    assert st.pill_closed(ctx.base)


def test_hide_the_pill_keeps_the_process(ctx):
    assert _run(ctx, lambda w: st.set_pill_closed(True, ctx.base)) is None
    assert st.pill_closed(ctx.base)


def test_quit_stays_up_when_the_close_could_not_be_written(ctx, monkeypatch):
    def fail(*a):
        raise OSError("disk full")
    monkeypatch.setattr(st, "set_pill_closed", fail)
    assert _run(ctx, lambda w: os.write(w, b'{"cmd":"dismiss"}\n')) is None


def test_a_pill_started_while_closed_waits_hidden(ctx):
    st.set_pill_closed(True, ctx.base)
    assert _run(ctx, lambda w: None) is None
    assert st.pill_closed(ctx.base)


def test_the_backend_publishes_use_and_code_and_clears_a_refusal(tmp_path, monkeypatch):
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    monkeypatch.setattr(vp, "Context", lambda: c)
    monkeypatch.setattr(vp, "_install_stop_signals", lambda: None)
    monkeypatch.setattr(st, "enable_backend_mode", lambda: None)
    st.set_blocked("x", c.base)
    seen = []

    def run(cx):
        seen.append(st._read_json(c.base / "backend.json"))
        sessions, conch = [{"pid": ME}], {"holder": {"pid": ME}}
        vp.note_turn(c, {}, False, {"holder": {"pid": 1}}, sessions)   # another install's turn
        seen.append(st._read_json(c.base / "backend.json"))
        c.turn_written = 0.0
        vp.note_turn(c, {}, False, conch, sessions)
        seen.append(st._read_json(c.base / "backend.json"))
    monkeypatch.setattr(vp, "run_stdio", run)
    assert vp.main([]) == 0
    assert seen[0]["pid"] == ME and seen[0]["code"] == st.pill_code()["code"]
    assert seen[0]["turn_at"] == seen[1]["turn_at"] < seen[2]["turn_at"]
    assert st.blocked(c.base) == {}


def test_gather_notes_the_turn(tmp_path, monkeypatch):
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    monkeypatch.setattr(vp, "_fetch_voices", lambda url: None)
    monkeypatch.setattr(vp, "BACKGROUND_REFRESH", False)
    monkeypatch.setattr(st, "upstream_home", lambda: tmp_path / "vm")
    st.register_session(ME, "a", None, c.base)
    (tmp_path / "vm").mkdir(exist_ok=True)
    (tmp_path / "vm" / "conch").write_text(json.dumps({"pid": ME}))
    wrote = []
    c.on_turn, c.turn_at = (lambda: wrote.append(1)), 1.0
    vp.gather(c)
    assert wrote and c.turn_at > 1.0


def test_its_own_servers_turn_is_noted_whoever_holds_the_floor(tmp_path):
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    c.turn_at = 1.0
    vp.note_turn(c, {"listening": True}, False, {"holder": {"pid": 1}}, [{"pid": ME}])
    assert c.turn_at > 1.0


def test_a_turn_recorded_in_the_future_is_put_right(tmp_path):
    """The clock was set back: the time must not count as use until then."""
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    wrote = []
    c.on_turn = lambda: wrote.append(c.turn_at)
    c.turn_at = c.turn_written = time.time() + 9e6
    vp.note_turn(c, {}, False, {"holder": None}, [])
    assert len(wrote) == 1 and abs(wrote[0] - time.time()) < 5
    vp.note_turn(c, {"speaking": True}, False, {"holder": None}, [])
    assert len(wrote) == 1


def test_quit_lets_show_start_at_once(ctx):
    ctx.base.mkdir(parents=True)
    st._write_json(ctx.base / "autostart.json", {"at": time.time(), "pid": ME})
    assert pa._launch_due(ctx.base) is False
    ctx.launch = st._read_json(ctx.base / "autostart.json")
    vp.handle_command({"cmd": "dismiss"}, ctx)
    assert pa._launch_due(ctx.base) is True


def test_quit_keeps_a_newer_launch(ctx):
    ctx.base.mkdir(parents=True)
    ctx.launch = {"at": 1.0, "pid": ME}
    st._write_json(ctx.base / "autostart.json", {"at": time.time(), "pid": ME})
    vp.handle_command({"cmd": "dismiss"}, ctx)
    assert pa._launch_due(ctx.base) is False


def test_the_backend_remembers_the_launch_it_came_from(tmp_path, monkeypatch):
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    c.base.mkdir()
    st._write_json(c.base / "autostart.json", {"at": 5.0, "pid": ME})
    monkeypatch.setattr(vp, "Context", lambda: c)
    monkeypatch.setattr(vp, "_install_stop_signals", lambda: None)
    monkeypatch.setattr(st, "enable_backend_mode", lambda: None)
    monkeypatch.setattr(vp, "run_stdio", lambda cx: 0)
    assert vp.main([]) == 0 and c.launch == {"at": 5.0, "pid": ME}


def test_hide_only_quit_keeps_the_launch_spacing(ctx, monkeypatch):
    monkeypatch.setenv("VOICEMODE_PILL_AUTOSTART", "off")
    ctx.base.mkdir(parents=True)
    st._write_json(ctx.base / "autostart.json", {"at": time.time(), "pid": ME})
    vp.handle_command({"cmd": "dismiss"}, ctx)
    assert pa._launch_due(ctx.base) is False


def test_a_replacing_backend_waits_for_the_old_one_to_be_gone(tmp_path, monkeypatch):
    c = vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "s")
    monkeypatch.setattr(vp, "Context", lambda: c)
    monkeypatch.setattr(vp, "_install_stop_signals", lambda: None)
    monkeypatch.setattr(st, "enable_backend_mode", lambda: None)
    monkeypatch.setattr(vp, "run_stdio", lambda cx: None)
    held = vp.acquire_lock(c.base)
    assert vp.main([]) == 1                                 # no takeover: refuse at once
    _approve(c.base, 12345)
    threading.Timer(0.8, lambda: vp.release_lock(held)).start()
    assert vp.main([]) == 0


# -- the server: an older pill on its own base -------------------------------------

@pytest.fixture
def server(tmp_path, monkeypatch, sleeper):
    for key in ("VOICEMODE_PILL_AUTOSTART", "VOICEMODE_BASE_DIR", "VOICEMODE_CONTROL_SOCKET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    o = Old(tmp_path, sleeper.pid)
    monkeypatch.setattr(st, "upstream_home", lambda: o.home)
    monkeypatch.setattr(pa, "platform_kind", lambda: "wsl")
    monkeypatch.setattr(pa, "start_command", lambda kind, base=None: [kind])
    o.started = []
    monkeypatch.setattr(pa, "spawn", lambda cmd, kind, base=None: o.started.append(cmd) or 1)
    return o


def test_an_old_version_hidden_by_the_user_is_replaced_on_show_not_on_a_turn(server):
    server.hide()
    assert pa.start(server.base)[0] == "not_due"          # the close sticks
    assert pa.start(server.base, show=True)[0] == "started"
    assert st._read_json(server.base / "takeover.json")["pid"] == server.pid
    assert not st.pill_closed(server.base)
    assert vp.may_replace([server.line()], server.base)["replace"] is True   # though now not hidden


def test_an_old_version_that_shows_is_left(server):
    assert pa.start(server.base)[0] == "not_due" and server.started == []


@pytest.mark.parametrize("ago, code_at, replaced", [
    (700, 1.0, True), (605, 1.0, True), (595, 1.0, False), (60, 1.0, False), (700, 9e12, False)])
def test_an_unused_pill_running_older_code_is_replaced(server, ago, code_at, replaced):
    server.backend(code="other", code_at=code_at, turn_at=time.time() - ago)
    assert (pa.start(server.base)[0] == "started") is replaced


def test_every_start_records_no_answer_first(server, monkeypatch):
    """Whatever goes wrong before the judge answers (time-out, bad JSON, no log), a reason is kept."""
    (server.base / "backend.json").unlink()
    seen = []
    monkeypatch.setattr(pa, "spawn", lambda cmd, kind, base=None: seen.append(st.blocked(base)) or 1)
    assert pa.start(server.base)[0] == "started"
    assert seen[0]["pending"] is True and "gave no answer" in seen[0]["reason"]
    assert "asked to close" not in seen[0]["reason"]


def test_a_start_that_failed_leaves_no_pending_record(server, monkeypatch):
    (server.base / "backend.json").unlink()
    monkeypatch.setattr(pa, "spawn", lambda *a, **k: None)
    assert pa.start(server.base)[0] == "failed" and st.blocked(server.base) == {}


def test_a_backend_that_opened_before_the_record_leaves_no_reason(server, monkeypatch):
    """Another start's backend came up between the check and the record."""
    (server.base / "backend.json").unlink()
    due = pa._launch_due
    monkeypatch.setattr(pa, "_launch_due", lambda base: due(base) and not server.backend(**st.pill_code()))
    assert pa.start(server.base)[0] == "started" and st.blocked(server.base) == {}


def test_a_second_window_records_nothing_about_this_installs_own_pill(old):
    old.backend(**st.pill_code(), turn_at=time.time())
    assert vp.may_replace([old.line()], old.base)["replace"] is False
    assert st.blocked(old.base) == {}


@pytest.mark.parametrize("alive, code", [(True, "other"), (False, None)])
def test_a_reason_about_an_older_or_dead_backend_stays(old, alive, code):
    old.backend(**{**st.pill_code(), **({"code": code} if code else {})})
    if not alive:
        info = st._read_json(old.base / "backend.json")
        st._write_json(old.base / "backend.json", {**info, "pid": 2 ** 22 + 1})
    st.set_blocked("why", old.base)
    assert st.blocked(old.base)["reason"] == "why"


@pytest.mark.parametrize("what", ["spawn", "start_command"])
def test_a_start_that_raises_leaves_no_pending_record(server, monkeypatch, what):
    (server.base / "backend.json").unlink()

    def fail(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(pa, what, fail)
    with pytest.raises(RuntimeError):
        pa.start(server.base)
    assert st.blocked(server.base) == {}


def test_a_record_that_cannot_be_written_does_not_stop_the_start(server, monkeypatch):
    (server.base / "backend.json").unlink()
    write = st._write_json

    def fail(path, obj):
        if path.name == "blocked.json":
            raise OSError("disk full")
        write(path, obj)
    monkeypatch.setattr(st, "_write_json", fail)
    assert pa.start(server.base)[0] == "started" and len(server.started) == 1


def test_show_on_a_hidden_older_pill_too_soon_names_the_limit(server):
    server.backend(code="other", code_at=1.0, turn_at=time.time() - 120)
    server.hide()
    st._write_json(server.base / "autostart.json", {"at": time.time(), "pid": ME})
    outcome, why = pa.start(server.base, show=True)
    assert outcome == "not_due" and "20 s" in why and "used" not in why


def test_an_older_pill_kept_says_why(server):
    server.backend(code="other", code_at=1.0, turn_at=time.time() - 90)
    assert "used 1 min ago" in pa.older_kept(server.base)
    server.backend(code="other", code_at=1.0, turn_at=1.0)
    assert pa.older_kept(server.base) == ""
    server.backend(**st.pill_code(), turn_at=time.time())
    assert pa.older_kept(server.base) == ""


def test_the_same_code_is_never_replaced(server):
    server.backend(**{**st.pill_code(), "code_at": 1.0}, turn_at=1.0)
    assert pa.start(server.base)[0] == "not_due"


def test_the_asking_chats_own_turn_does_not_keep_the_older_pill(server):
    server.backend(code="other", code_at=1.0, turn_at=time.time() - 700)
    server.session(ME)
    server.conch(ME)                        # this chat's turn may have begun already
    assert pa.start(server.base)[0] == "started"


def test_the_launch_spacing_holds_for_replacements_too(server):
    assert pa.LAUNCH_SPACING_S == 20.0
    server.backend(code="other", code_at=1.0, turn_at=time.time() - 700)
    assert pa.start(server.base)[0] == "started"
    assert pa.start(server.base)[0] == "not_due" and len(server.started) == 1


def test_two_installs_taking_turns_swap_at_most_once_per_ten_minutes(tmp_path, monkeypatch):
    """Chats of A and B speak in turn, one a minute for an hour. Each start goes through the real
    judgement; a replacement kills the old backend and starts the other install's."""
    clock = [1_000_000.0]
    monkeypatch.setattr(st.time, "time", lambda: clock[0])
    procs, swaps = {}, []

    def install(name):
        base, home = tmp_path / name / "pill", tmp_path / name
        (base / "sessions").mkdir(parents=True)
        return base, home
    homes = {n: install(n) for n in "AB"}

    def run(name):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        procs[name] = p
        base, home = homes[name]
        st._write_json(base / "backend.json", {"pid": p.pid, "start": st.process_start(p.pid),
                                               "turn_at": vp.Context(base, home, home / "s").turn_at})
        return (f"voice_pill: started pid={p.pid} base={base} home={home} sock={home / 's'} TZ=")
    up, line = "A", run("A")
    try:
        for minute in range(60):
            clock[0] += 60
            asks = "AB"[minute % 2]
            if asks == up:
                if minute < 20:             # A's and B's chats talk for a while, then only B's
                    info = st._read_json(homes[up][0] / "backend.json")
                    st._write_json(homes[up][0] / "backend.json", {**info, "turn_at": clock[0]})
            elif vp.may_replace([line], homes[asks][0])["replace"]:
                procs[up].kill()
                procs[up].wait()
                up, line = asks, run(asks)
                swaps.append(minute)
        assert swaps, "an unused pill was never replaced"
        assert swaps[0] >= 20 and all(b - a >= 10 for a, b in zip(swaps, swaps[1:])), swaps
    finally:
        for p in procs.values():
            p.kill()
            p.wait()


@pytest.mark.parametrize("kind, flag", [("windows", "-Takeover"), ("macos", "--takeover"), ("wsl", "'-Takeover'")])
def test_only_the_voice_server_asks_to_replace(kind, flag, monkeypatch):
    monkeypatch.setattr(pa, "platform_kind", lambda: kind)
    monkeypatch.setattr(pa, "_wsl_windows_path", lambda p: "x")
    assert pa.start_command(kind, Path("/tmp"))[-1].endswith(flag)
    assert "akeover" not in (REPO / "voicemode-switch").read_text(encoding="utf-8")
    assert "akeover" not in (REPO / "scripts/windows/voicemode_native.py").read_text(encoding="utf-8")


def test_the_fingerprint_covers_every_pill_file():
    assert all((PATCHES / n).exists() or (REPO / n).exists() for n in st._PILL_FILES)


def test_the_fingerprint_covers_every_page_file_the_install_copies():
    """Talos #2219 r2: orb-pill.js/css and the Orb images were not in the fingerprint, so an
    update that changed only the Orb left the old pill running. Every ui/pill file the
    manifests copy is fingerprinted."""
    copied = set()
    for manifest in ("manifest.json", "manifest.windows.json"):
        path = PATCHES / manifest
        if not path.exists():
            continue
        for step in json.loads(path.read_text(encoding="utf-8")).get("steps", []):
            if isinstance(step, dict) and str(step.get("to", "")).startswith("ui/pill/"):
                copied.add(step["to"])
    assert copied, "no ui/pill copy steps found: the manifest layout changed"
    assert copied <= set(st._PILL_FILES), sorted(copied - set(st._PILL_FILES))


def test_an_orb_only_change_changes_the_fingerprint(tmp_path):
    shutil.copy(PATCHES / "voice_pill_state.py", tmp_path / "voice_pill_state.py")
    shutil.copytree(REPO / "ui" / "pill", tmp_path / "ui" / "pill")
    spec = importlib.util.spec_from_file_location("vps_orb_fp", tmp_path / "voice_pill_state.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    before = mod.pill_code()["code"]
    orb = tmp_path / "ui" / "pill" / "orb-pill.js"
    orb.write_text(orb.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    mod._CODE = None
    assert mod.pill_code()["code"] != before


# -- Quit, page and windows -----------------------------------------------------------

def test_quit_goes_through_the_backend_so_the_close_is_written_first():
    """The window never ends itself on Quit: the backend writes the close, then exits (code 3 ends
    the window). With no backend the pill hides, and the page asks again until it is done."""
    page = (REPO / "ui/pill/app.js").read_text(encoding="utf-8")
    body = page[page.index("function quitPill()"):page.index("Hear the voice")]
    assert 'cmd: "dismiss"' in body and 'mode: "hidden"' in body and "quit: true" not in body
    assert 'ContainsKey("quit")' not in (REPO / "pill-windows.ps1").read_text(encoding="utf-8")
    assert '"quit" in r[1]' not in (PATCHES / "voice_pill_mac.py").read_text(encoding="utf-8")


# -- macOS (fakes; not run on a Mac) ------------------------------------------------------

@pytest.fixture
def mac(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    m = _load("voice_pill_mac")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(m, "CLOSING_WAIT_S", 0.1)
    monkeypatch.setattr(m, "STOP_WAIT_S", 3.0)
    return m


HOLD = ("import fcntl,sys,time; f=open(sys.argv[1],'w'); fcntl.flock(f, fcntl.LOCK_EX); "
        "print('up', flush=True); time.sleep(300)")


@pytest.fixture
def mac_old(mac, tmp_path):
    lock = tmp_path / ".voicemode" / "run" / "pill-window.lock"
    lock.parent.mkdir(parents=True)
    p = subprocess.Popen([sys.executable, "-c", HOLD, str(lock), "voice_pill_mac.py"], stdout=subprocess.PIPE)
    p.stdout.readline()
    yield p
    p.kill()
    p.wait()


def test_mac_replaces_an_unused_pill(mac, mac_old, monkeypatch):
    monkeypatch.setattr(mac, "ask_backend", lambda b, l: {"replace": True, "pid": 999999})
    monkeypatch.setattr(mac, "window_of", lambda pid: mac_old.pid)
    lock = mac.take_over(["x", "--stdio"])
    assert lock is not None and mac_old.wait(5) == -15
    lock.close()


@pytest.mark.parametrize("verdict, window", [
    ({"replace": False, "reason": "in use"}, True), (None, True), ({"replace": True, "pid": 999999}, False)])
def test_mac_leaves_a_used_or_unknown_pill(mac, mac_old, monkeypatch, verdict, window, capsys):
    monkeypatch.setattr(mac, "ask_backend", lambda b, l: verdict)
    monkeypatch.setattr(mac, "window_of", lambda pid: mac_old.pid if window else None)
    assert mac.take_over(["x", "--stdio"]) is None and mac_old.poll() is None
    assert capsys.readouterr().err


def test_mac_without_takeover_never_asks(mac, mac_old, monkeypatch):
    monkeypatch.setattr(mac.sys, "platform", "darwin")
    monkeypatch.setattr(mac, "take_over", lambda *a: pytest.fail("asked"))
    assert mac.main(["--force"]) == 0 and mac_old.poll() is None


def test_mac_asks_its_backend_with_the_window_log(mac, old, tmp_path):
    old.hide()
    log = tmp_path / "w.log"
    log.write_text("noise\n" + old.line() + "\n")
    env = os.environ.copy()
    out = mac.ask_backend(["env", "-u", "WSL_DISTRO_NAME", "-u", "VOICEMODE_BASE_DIR", sys.executable,
                           str(PATCHES / "voice_pill.py"), "--stdio"], log)
    assert out == {"replace": True, "pid": old.pid}
    assert mac.ask_backend(["fake"], log) is None and env == os.environ.copy()


def test_mac_window_is_the_backends_parent_only_if_it_is_a_pill(mac, sleeper):
    assert mac.window_of(sleeper.pid) is None or "voice_pill_mac.py" in " ".join(sys.argv)
    code = "import subprocess,sys,time; p=subprocess.Popen(['sleep','60']); print(p.pid, flush=True); time.sleep(60)"
    win = subprocess.Popen([sys.executable, "-c", code, "voice_pill_mac.py"], stdout=subprocess.PIPE, text=True)
    child = int(win.stdout.readline())
    try:
        assert mac.window_of(child) == win.pid
    finally:
        os.kill(child, 15)
        win.kill()
        win.wait()


@pytest.mark.parametrize("refused, ends", [(True, True), (False, False)])
def test_mac_quit_ends_a_window_whose_backend_will_not_come_back(mac, refused, ends):
    app = mac.App(True, ["x"])
    done = threading.Event()
    app.shutdown, app.to_page, app.refused = done.set, (lambda line: None), refused
    app.from_page('{"cmd":"stop"}')
    assert not done.wait(0.3)
    app.from_page('{"cmd":"dismiss"}')
    assert done.wait(0.5) is ends


def test_mac_marks_a_restarted_backend_that_refuses(mac):
    app = mac.App(True, [sys.executable, "-c", "import sys; sys.exit(1)"])
    app.had_output = True
    app.supervise()
    assert app.refused is True


def test_windows_quit_ends_a_window_whose_backend_will_not_come_back():
    """Read from the source: the page's Quit cannot be pressed in a test."""
    ps1 = (REPO / "pill-windows.ps1").read_text(encoding="utf-8")
    stay = ps1[ps1.index("refused to start (exit 1); not restarting"):]
    assert "refused = true;" in stay[:200]
    drop = ps1[ps1.index("command not delivered, no backend"):][:400]
    assert 'if (refused && Convert.ToString(v) == "dismiss")' in drop and "Post(Shutdown)" in drop


@pytest.mark.parametrize("answer", ["yes", 1, None])
def test_mac_needs_exactly_true(mac, mac_old, monkeypatch, answer):
    monkeypatch.setattr(mac, "ask_backend", lambda b, l: {"replace": answer, "pid": 999999})
    monkeypatch.setattr(mac, "window_of", lambda pid: mac_old.pid)
    assert mac.take_over(["x", "--stdio"]) is None and mac_old.poll() is None


def test_mac_gives_up_on_a_backend_that_does_not_answer(mac, tmp_path, monkeypatch):
    log = tmp_path / "w.log"
    log.write_text("voice_pill: started pid=1\n")
    monkeypatch.setattr(mac, "VERDICT_WAIT_S", 0.5)
    began = time.monotonic()
    assert mac.ask_backend([sys.executable, "-c", "import time; time.sleep(8); print('{}')", "--stdio"], log) is None
    assert time.monotonic() - began < 5


def test_mac_waits_for_the_old_backend_to_be_gone(mac, mac_old, monkeypatch, sleeper):
    monkeypatch.setattr(mac, "ask_backend", lambda b, l: {"replace": True, "pid": 4242})
    monkeypatch.setattr(mac, "window_of", lambda pid: mac_old.pid)
    gone_at = time.monotonic() + 1.5
    monkeypatch.setattr(mac._pill_state(), "pid_exists", lambda pid: time.monotonic() < gone_at)
    lock = mac.take_over(["x", "--stdio"])
    assert lock is not None and time.monotonic() >= gone_at
    lock.close()


# -- Windows, through# -- Windows, through pill-windows.ps1 ------------------------------------------------------

WIN_TEMP = Path("/mnt/c/Temp")
windows = pytest.mark.skipif(shutil.which("powershell.exe") is None or shutil.which("wslpath") is None
                             or not WIN_TEMP.is_dir(), reason="needs powershell.exe and C:\\Temp (WSL)")
HOLDER = """$m = New-Object Threading.Mutex($true, '{mutex}')
$e = New-Object Threading.EventWaitHandle($false, 'AutoReset', '{stop}')
Write-Output up; [Console]::Out.Flush()
if ({obeys}) {{ if ($e.WaitOne(60000)) {{ Write-Output stopped }} }} else {{ Start-Sleep 60 }}
$m.ReleaseMutex()"""


def _win(p):
    return subprocess.run(["wslpath", "-w", str(p)], capture_output=True, text=True, check=True).stdout.strip()


class Window:
    def __init__(self, tmp_path):
        text = (REPO / "pill-windows.ps1").read_text(encoding="utf-8")
        version = text.split('$WebView2Version = "')[1].split('"')[0]
        self.data = WIN_TEMP / f"vml-takeover-{uuid.uuid4().hex[:8]}"
        dlls = self.data / "webview2" / version
        dlls.mkdir(parents=True)
        # Present, so nothing is downloaded; the real core DLL, since Add-Type loads it.
        seeds = list(Path("/mnt/c/Users").glob(f"*/AppData/Local/voicemode-local/webview2/{version}"))
        if not seeds:
            pytest.skip("no WebView2 DLLs to copy on this machine")
        for f in seeds[0].iterdir():
            shutil.copy(f, dlls)
        self.log_file = self.data / "pill-window.log"
        # -Takeover's judge runs in WSL with a private HOME; a native log names no distro.
        self.args = (f"--exec env -u WSL_DISTRO_NAME -u VOICEMODE_BASE_DIR HOME={tmp_path}/newhome "
                     f"{sys.executable} {PATCHES}/voice_pill.py --stdio")
        self.holder = None

    def run(self, *extra):
        quoted = " ".join(extra)
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-Command",
             f"$env:VOICEMODE_PILL='false'; & '{_win(REPO / 'pill-windows.ps1')}' -BackendExe wsl.exe "
             f"-BackendArgs '{self.args}' -DataDir '{_win(self.data)}' {quoted}; exit $LASTEXITCODE"],
            capture_output=True, timeout=120)
        return out, (self.log_file.read_text(encoding="utf-8-sig") if self.log_file.exists() else "")

    def hold(self, obeys=True):
        names = self.run("-PrintNames")[0].stdout.decode().split()
        assert len(names) == 2 and all("-" in n for n in names), names   # never the fixed WSL names
        script = HOLDER.format(mutex=names[0], stop=names[1], obeys="$true" if obeys else "$false")
        self.holder = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        assert self.holder.stdout.readline().strip() == "up"
        return self

    def close(self):
        if self.holder is not None:
            try:
                self.holder.wait(70)    # it ends by itself within 60 s; killing the interop client may not end it
            except subprocess.TimeoutExpired:
                self.holder.kill()
        shutil.rmtree(self.data, ignore_errors=True)


@pytest.fixture
def window(tmp_path):
    w = Window(tmp_path)
    yield w
    w.close()


@windows
def test_windows_replaces_an_unused_pill(window, old):
    old.hide()
    window.log_file.write_text(f"1  pill window starting: native backend=x\n{old.line()}\n", encoding="utf-8")
    window.hold()
    out, log = window.run("-Takeover")
    assert f"replacing the unused pill (backend pid {old.pid})" in log, log
    assert log.rstrip().endswith("VOICEMODE_PILL is not true; exiting"), log   # it got the lock
    assert "stopped" in window.holder.communicate(timeout=20)[0]


@windows
@pytest.mark.parametrize("takeover", [True, False])
def test_windows_leaves_a_used_pill_and_a_start_that_may_not_replace(window, old, takeover):
    if not takeover:
        old.hide()
    window.log_file.write_text(f"1  pill window starting: native backend=x\n{old.line()}\n", encoding="utf-8")
    window.hold()
    out, log = window.run(*(["-Takeover"] if takeover else []))
    assert out.returncode == 0 and log.rstrip().endswith("another pill window is running; exiting"), log
    assert ("older version" in log) is takeover and "replacing" not in log
    assert window.holder.poll() is None


@windows
def test_windows_says_when_the_old_pill_does_not_close(window, old):
    old.hide()
    window.log_file.write_text(f"1  pill window starting: native backend=x\n{old.line()}\n", encoding="utf-8")
    window.hold(obeys=False)
    out, log = window.run("-Takeover")
    assert "did not close in 10 s" in log and "another pill window is running; exiting" in log, log


@windows
def test_windows_opens_with_no_other_pill(window):
    out, log = window.run("-Takeover")
    assert log.rstrip().endswith("VOICEMODE_PILL is not true; exiting") and "replacing" not in log, log


ABANDON = """Add-Type -TypeDefinition 'using System.Threading; public class A { public static void Run(string n) { var t = new Thread(() => { var m = new Mutex(false, n); m.WaitOne(); System.GC.KeepAlive(m); hold = m; }); t.Start(); t.Join(); } public static Mutex hold; }'
[A]::Run('%s')
"""


def _function(name, until):
    text = (REPO / "pill-windows.ps1").read_text(encoding="utf-8")
    return text[text.index(f"function {name} "):text.index(until)]


def _script(body, timeout=100):
    path = WIN_TEMP / f"vml-takeover-{uuid.uuid4().hex[:8]}.ps1"
    path.write_text(body, encoding="utf-8-sig")
    try:
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", _win(path)], capture_output=True, text=True, errors="replace",
                              timeout=timeout)
    finally:
        path.unlink()


@windows
def test_windows_takes_a_lock_whose_holder_died(window):
    name = f"Local\\vml-test-{uuid.uuid4().hex}"
    out = _script('$ErrorActionPreference = "Stop"\n' + _function("Wait-Mutex", "# Ask this install")
                  + ABANDON % name + f"$m = New-Object Threading.Mutex($false, '{name}')\n"
                  "Wait-Mutex $m 1000\n$m.ReleaseMutex()\nWrite-Output released")
    assert out.stdout.split() == ["True", "released"], out


def _verdict(tmp_log, native, exe, line, ms, tag=""):
    body = ("$ErrorActionPreference = 'Stop'\nfunction Log { param([string]$Text) Write-Host $Text }\n"
            f"$Native = ${native}; $BackendExe = '{exe}'; $BackendArgs = '{line}'; $BackendCommand = '{line}'\n"
            f"$Distro = '{os.environ.get('VML_TEST_DISTRO', '')}'; $LogFile = '{_win(tmp_log)}'; $Local = 'C:\\Temp'\n"
            + _function("Get-Verdict", "# Replace the running pill")
            + "$w = [Diagnostics.Stopwatch]::StartNew()\n$v = Get-Verdict " + (f"-Ms {ms}" if ms else "") + "\n"
            "Write-Output ('ms=' + [int]$w.Elapsed.TotalMilliseconds)\n"
            # Looked at now: this script's own end waits for a child that holds its output.
            f"$left = @(Get-CimInstance Win32_Process | Where-Object {{ $_.ProcessId -ne $PID -and '{tag}' -and $_.CommandLine -match '{tag}' }})\n"
            "Write-Output ('left=' + $left.Count)\n"
            "if ($v) { Write-Output ('replace=' + $v.replace) } else { Write-Output 'none' }\n")
    out = _script(body, 60)
    ms = int(out.stdout.split("ms=")[1].split()[0]) if "ms=" in out.stdout else None
    return out, ms


@pytest.fixture
def biglog(tmp_path):
    log = tmp_path / "big.log"
    log.write_text("\n".join("voice_pill: started pid=1 base=" + "x" * 900 for _ in range(60)), encoding="utf-8")
    return log


@windows
def test_windows_question_is_time_bounded_natively_and_ends_the_child(biglog):
    tag = uuid.uuid4().hex
    out, ms = _verdict(biglog, "true", "powershell.exe",
                       f"-NoProfile -Command \"Start-Sleep 40; exit #{tag}\" --stdio", 3000, tag)
    assert ms is not None and ms < 12000 and out.stdout.split()[-1] == "none", out
    assert "left=0" in out.stdout, out


@pytest.fixture
def distro(monkeypatch):
    out = subprocess.run(["wslpath", "-w", "/"], capture_output=True, text=True, check=True).stdout.strip()
    name = out.strip("\\").split("\\")[-1]
    monkeypatch.setenv("VML_TEST_DISTRO", name)
    return name


@windows
def test_windows_question_is_time_bounded_through_wsl_and_ends_the_child(biglog, distro):
    tag = "vmlhang" + uuid.uuid4().hex
    out, ms = _verdict(biglog, "false", "", f"python3 -c \"import signal,time;signal.signal(1,signal.SIG_IGN);time.sleep(40)\" {tag} --stdio", 3000, tag)
    assert ms is not None and ms < 12000 and out.stdout.split()[-1] == "none", out
    time.sleep(3)
    assert subprocess.run(["pgrep", "-f", tag], capture_output=True, text=True).stdout == ""
    assert "left=0" in out.stdout, out


@windows
def test_windows_asks_through_wsl_and_the_distro_counts(old, distro, tmp_path):
    old.hide()
    log = tmp_path / "w.log"
    line = f"env -u VOICEMODE_BASE_DIR HOME={tmp_path}/newhome {sys.executable} {PATCHES}/voice_pill.py --stdio"
    for named, want in ((distro, "replace=True"), ("OtherDistro", "replace=False")):
        log.write_text(f"1  pill window starting: distro={named} backend=x\n{old.line()}\n", encoding="utf-8")
        out, ms = _verdict(log, "false", "", line, None)
        assert out.stdout.split()[-1] == want, out


@windows
def test_windows_login_entry_never_gets_takeover(window):
    folder = window.data / "startup"
    folder.mkdir()
    window.run("-Takeover", "-InstallAutostart", "-StartupDir", f"'{_win(folder)}'")
    entry = (folder / "voicemode-pill.cmd").read_text(encoding="utf-8")
    assert "-BackendExe" in entry and "-Takeover" not in entry


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX sockets")
@pytest.mark.parametrize("platform, known", [("linux", True), ("darwin", False)])
def test_a_dead_servers_socket_file_is_no_turn_where_refused_proves_it(tmp_path, monkeypatch, platform, known):
    """A crashed server leaves its socket file. On Linux a refused connect means nobody listens;
    on macOS a full backlog is refused too, so it stays not known."""
    path = tmp_path / "dead.sock"
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    s.close()
    monkeypatch.setattr(st.sys, "platform", platform)
    assert (st._known_status(path) == {}) is known
    assert (st._known_status(path) is None) is not known
