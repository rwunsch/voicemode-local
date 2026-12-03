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


@pytest.mark.parametrize("ago, used", [(60, True), (590, True), (700, False), (-50, True)])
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


# -- which pill is running ------------------------------------------------------

START = "pill window starting: distro=Ubuntu backend=x"


def test_the_window_log_names_the_running_backend(old):
    found, _ = st.running_pill(["14:00  " + START, old.line()], "Ubuntu")
    assert found["pid"] == old.pid and found["base"] == str(old.base) and found["sock"] == str(old.sock)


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
    assert st.blocked(mine)["pending"] is True     # holds only if the old one does not close


def test_a_used_or_unknown_pill_stays_and_the_reason_is_kept(old, mine):
    out = vp.may_replace([old.line()], mine)
    assert out["replace"] is False and "older version" in out["reason"] and str(old.base) in out["reason"]
    assert st.blocked(mine)["reason"] == out["reason"] and not st.blocked(mine)["pending"]
    assert vp.may_replace([], mine)["replace"] is False


def test_the_servers_verdict_on_its_own_base_counts_for_a_minute(old):
    st._write_json(old.base / "takeover.json", {"pid": old.pid, "at": time.time()})
    assert vp.may_replace([old.line()], old.base)["replace"] is True
    st._write_json(old.base / "takeover.json", {"pid": old.pid, "at": time.time() - 61})
    assert vp.may_replace([old.line()], old.base)["replace"] is False


def test_the_command_line_answers_one_json_line(old, tmp_path):
    old.hide()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VOICEMODE", "WSL_DISTRO"))}
    env["HOME"] = str(tmp_path / "newhome")
    done = subprocess.run([sys.executable, str(PATCHES / "voice_pill.py"), "--may-replace"],
                          input=old.line() + "\n", capture_output=True, text=True, env=env, timeout=30)
    assert json.loads(done.stdout) == {"replace": True, "pid": old.pid}, done.stderr


# -- the backend: turn times, and ending on Quit / hide ----------------------------

@pytest.fixture
def ctx(tmp_path, monkeypatch):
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


def test_hide_the_pill_ends_the_backend(ctx):
    assert _run(ctx, lambda w: st.set_pill_closed(True, ctx.base)) == vp.EXIT_DONE
    assert st.pill_closed(ctx.base)


def test_quit_is_read_when_the_window_closes_right_after_it(ctx):
    def quit_and_close(w):
        os.write(w, b'{"cmd":"dismiss"}\n')
        os.dup2(os.open(os.devnull, os.O_WRONLY), w)   # EOF
    assert _run(ctx, quit_and_close) == vp.EXIT_DONE and st.pill_closed(ctx.base)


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
    monkeypatch.setattr(pa, "QUIT_WAIT_S", 0.3)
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
    (700, 1.0, True), (60, 1.0, False), (700, 9e12, False)])
def test_an_unused_pill_running_older_code_is_replaced(server, ago, code_at, replaced):
    server.backend(code="other", code_at=code_at, turn_at=time.time() - ago)
    assert (pa.start(server.base)[0] == "started") is replaced


def test_the_same_code_is_never_replaced(server):
    server.backend(**{**st.pill_code(), "code_at": 1.0}, turn_at=1.0)
    assert pa.start(server.base)[0] == "not_due"


def test_two_installs_do_not_close_each_others_pills_in_a_loop(old, mine):
    """B replaced A's unused pill. A's next turn finds B's pill just started, so it stays."""
    st._write_json(old.base / "backend.json", {"pid": old.pid, "start": st.process_start(old.pid),
                                               "turn_at": time.time()})
    assert vp.may_replace([old.line()], mine)["replace"] is False


@pytest.mark.parametrize("kind, flag", [("windows", "-Takeover"), ("macos", "--takeover"), ("wsl", "'-Takeover'")])
def test_only_the_voice_server_asks_to_replace(kind, flag, monkeypatch):
    monkeypatch.setattr(pa, "platform_kind", lambda: kind)
    monkeypatch.setattr(pa, "_wsl_windows_path", lambda p: "x")
    assert pa.start_command(kind, Path("/tmp"))[-1].endswith(flag)
    assert "akeover" not in (REPO / "voicemode-switch").read_text(encoding="utf-8")
    assert "akeover" not in (REPO / "scripts/windows/voicemode_native.py").read_text(encoding="utf-8")


def test_the_fingerprint_covers_every_pill_file():
    assert all((PATCHES / n).exists() or (REPO / n).exists() for n in st._PILL_FILES)


# -- Quit, page and windows -----------------------------------------------------------

def test_quit_ends_the_window_itself():
    page = (REPO / "ui/pill/app.js").read_text(encoding="utf-8")
    body = page[page.index("function quitPill()"):]
    assert body.index('cmd: "dismiss"') < body.index("{ window: { quit: true } }") < body.index("Hear the voice")
    assert 'ContainsKey("quit")' in (REPO / "pill-windows.ps1").read_text(encoding="utf-8")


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


def test_mac_quit_ends_the_window(mac):
    app = mac.App(True, ["x"])
    done = threading.Event()
    app.shutdown = done.set
    app.from_page('{"window":{"quit":true}}')
    assert done.wait(5)


# -- Windows, through pill-windows.ps1 ------------------------------------------------------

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
