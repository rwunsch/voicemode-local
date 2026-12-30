"""Linux unit tests for scripts/windows/voicemode_native.py, the native Windows launcher.

Logic only: port choice, settings, start order, lease bookkeeping, runtime selection,
and the --host defaults of the two speech servers. Nothing here starts a speech
service, binds a fixed port or touches ~/.voicemode: HOME is a temp folder.
The real thing on Windows is tests/test_voicemode_native_windows.py.
"""
import ast
import importlib.util
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "windows" / "voicemode_native.py"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from vml_supervisor import helpers as sv_helpers  # noqa: E402
from vml_supervisor import host as sv_host  # noqa: E402
from vml_supervisor import ports as sv_ports  # noqa: E402
from vml_supervisor import procs as sv_procs  # noqa: E402
from vml_supervisor import services as sv_services  # noqa: E402
from vml_supervisor import state as sv_state  # noqa: E402
from vml_supervisor import winjob as sv_winjob  # noqa: E402
from vml_supervisor.hooks import load_hooks  # noqa: E402
from vml_supervisor.profile import BASE_RESERVED_PORTS  # noqa: E402
from vml_supervisor.result import Result  # noqa: E402


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".voicemode").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    for key in ("VOICEMODE_PILL", "VOICEMODE_PTT_ENABLED", "VOICEMODE_VOICE_BARGE", "VOICEMODE_NATIVE_ROOT",
                "VOICEMODE_DICTATE", "VOICEMODE_DICTATE_KEY",
                "VOICEMODE_NATIVE_TTS_PORT", "VOICEMODE_NATIVE_STT_PORT", "VOICEMODE_BASE_DIR",
                "FELIX_HOME", "FELIX_VOICE_ROOT", "VOICEMODE_WHISPER_GPU", "VOICEMODE_NATIVE_PIPER",
                "VOICEMODE_NATIVE_PIPER_PORT"):
        monkeypatch.delenv(key, raising=False)
    return h


@pytest.fixture
def vn(home, monkeypatch):
    module = _load(SCRIPT, "voicemode_native_under_test")
    # No test runs this machine's nvidia-smi: the answer would depend on the machine. The GPU
    # detection tests load the module without this (vn_gpu).
    monkeypatch.setattr(module, "gpu_status", lambda: _status("no_nvidia_smi", "not looked for (test)"))
    return module


def _status(reason, detail="", gpu=None, driver=None):
    """vml_supervisor.gpu.summary()'s shape."""
    return {"available": reason == "ok", "reason": reason, "detail": detail, "gpu": gpu, "driver": driver}


@pytest.fixture
def vn_gpu(home):
    """The launcher with its real GPU detection; each test fakes nvidia-smi itself."""
    return _load(SCRIPT, "voicemode_native_gpu_under_test")


def _env_file(home, text):
    (home / ".voicemode" / "voicemode.env").write_text(text, encoding="utf-8")


# -- vml_supervisor's seams ----------------------------------------------------------
# Since Task 8 the launcher's lifecycle is vml_supervisor's, through the profile in
# vml_profiles/claude.py. These adapters reach the behaviour each test checks; they first ran
# green against the launcher's own functions (commit 0f4025c), then against the package.

def _fake_commands(monkeypatch, vn, lookup):
    """Every process-command lookup in the package answers from lookup: process_command, and
    owned and live_leases (which bind it as a default argument) wherever a module holds them."""
    real_owned, real_leases = sv_procs.owned, sv_state.live_leases
    owned = lambda entry, command_of=None: real_owned(entry, lookup)  # noqa: E731
    leases = lambda profile, command_of=None: real_leases(profile, lookup)  # noqa: E731
    for module in (sv_procs, sv_services, sv_helpers, sv_host):
        monkeypatch.setattr(module, "owned", owned)
    for module in (sv_state, sv_services, sv_host):
        monkeypatch.setattr(module, "live_leases", leases)
    for module in (sv_procs, sv_services, sv_host):
        monkeypatch.setattr(module, "process_command", lookup)


def _set_port_free(vn, monkeypatch, check):
    for module in (sv_ports, sv_host):
        monkeypatch.setattr(module, "port_free", check)


def _ranges(vn, root):
    """({kind: [ports]}, reserved ports)."""
    profile = vn.profile_of(root)
    ranges = {kind: list(range(spec.port_range[0], spec.port_range[1] + 1))
              for kind, spec in profile.services.items()}
    return ranges, set(BASE_RESERVED_PORTS) | set(profile.reserved_ports)


def _candidates(vn, root, kind):
    vn.write_port_settings(root)
    candidates, problem = sv_ports.port_candidates(vn.profile_of(root), kind)
    assert problem is None, problem
    return candidates


def _choose(vn, root, kind, taken):
    vn.write_port_settings(root)
    return sv_ports.choose_port(vn.profile_of(root), kind, taken)


def _ensure(vn, root, runtime, env=None):
    """The leased speech services alone (serve's start); returns their ports."""
    return vn.ensure_speech(vn.profile_of(root, runtime), helpers=False)


def _release(vn, root):
    return vn.leave(vn.profile_of(root))


def _fake_stop_recorded(vn, monkeypatch, record):
    monkeypatch.setattr(sv_services, "stop_recorded", lambda profile, state: record(state) or [])


def _live_leases(vn, root):
    return sv_state.live_leases(vn.profile_of(root))


def _owned(vn, entry):
    return sv_procs.owned(entry)


def _service_command(vn, kind, runtime, port):
    spec = vn.profile_of(runtime.parent, runtime).services[kind]
    return [a.replace("{port}", str(port)) for a in spec.argv], spec.marker


def _watch_tick(vn, root, restarts):
    profile = vn.profile_of(root)
    hooks, problems = load_hooks(profile)
    assert not problems, problems
    return sv_host.watch_tick(profile, hooks, restarts.setdefault("watch", sv_host.WatchState()))


def _max_restarts(vn, root):
    return vn.profile_of(root).restart_limit[0]


def _fake_services_job(vn, monkeypatch):
    """The services' Job Object as ("job", <install root>)."""
    monkeypatch.setattr(sv_winjob, "services_job", lambda profile: ("job", profile.root))
    monkeypatch.setattr(sv_helpers, "services_job", lambda profile: ("job", profile.root))


# -- ports ------------------------------------------------------------------

def test_port_ranges_avoid_the_live_setup_and_felix(vn, tmp_path):
    ranges, reserved = _ranges(vn, tmp_path / "root")
    live = {8880, 8881, 8882, 2022, 9000}
    felix = set(range(18880, 18900)) | set(range(12022, 12042))
    assert live <= reserved and felix <= reserved
    for kind in ("tts", "stt"):
        ports = set(ranges[kind])
        assert ports and not ports & reserved
        assert min(ports) >= 1024 and max(ports) <= 65535
    assert not set(ranges["tts"]) & set(ranges["stt"])
    assert ranges["tts"] == list(range(28880, 28900)) and ranges["stt"] == list(range(22022, 22042))


def test_port_free_sees_a_listener(vn):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert sv_procs.port_free(port) is False
    assert sv_procs.port_free(port) is True


def test_choose_port_skips_taken_and_busy_ports(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    first, second, third = _ranges(vn, root)[0]["tts"][:3]
    _set_port_free(vn, monkeypatch, lambda p: p != first)
    assert _choose(vn, root, "tts", set()) == second
    assert _choose(vn, root, "tts", {second}) == third


def test_choose_port_tries_the_setting_first(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    _set_port_free(vn, monkeypatch, lambda p: True)
    _env_file(home, "VOICEMODE_NATIVE_STT_PORT=23456\n")
    assert _candidates(vn, root, "stt")[0] == 23456
    assert _choose(vn, root, "stt", set()) == 23456
    monkeypatch.setenv("VOICEMODE_NATIVE_STT_PORT", "24000")
    assert _choose(vn, root, "stt", set()) == 24000


@pytest.mark.parametrize("value", ["8880", "2022", "9000", "18880", "12022", "80", "abc", "70000"])
def test_choose_port_refuses_a_reserved_or_bad_setting(vn, home, tmp_path, monkeypatch, value):
    monkeypatch.setenv("VOICEMODE_NATIVE_TTS_PORT", value)
    with pytest.raises(vn.VoiceError):
        _candidates(vn, tmp_path / "root", "tts")


def test_choose_port_reports_when_every_port_is_busy(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    _set_port_free(vn, monkeypatch, lambda p: False)
    with pytest.raises(vn.VoiceError, match="No free local port"):
        _ensure(vn, root, _fake_runtime(vn, root))
    assert not [e for e in world.events if e.startswith("spawn:")]


# -- settings ---------------------------------------------------------------

def test_setting_environment_beats_voicemode_env(vn, home, monkeypatch):
    _env_file(home, "VOICEMODE_PILL=true\r\nVOICEMODE_PTT_ENABLED=true\r\n")
    assert vn.optional_services() == ["pill", "ptt"]
    monkeypatch.setenv("VOICEMODE_PILL", "false")
    assert vn.optional_services() == ["ptt"]
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "false")
    assert vn.optional_services() == []


def test_optional_services_are_off_unless_enabled(vn, home):
    assert vn.optional_services() == []
    _env_file(home, "VOICEMODE_PILL=yes\nVOICEMODE_PTT_ENABLED=1\n")
    assert vn.optional_services() == []  # only the word true, as the pill reads it


def test_native_root_default_and_override(vn, home, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert vn.native_root() == (tmp_path / "Local" / "voicemode-local-native").resolve()
    monkeypatch.setenv("VOICEMODE_NATIVE_ROOT", str(tmp_path / "Local" / "elsewhere"))
    assert vn.native_root() == (tmp_path / "Local" / "elsewhere").resolve()
    monkeypatch.setenv("VOICEMODE_NATIVE_ROOT", str(home / "vml"))
    assert vn.native_root() == (home / "vml").resolve()


def test_default_root_is_not_the_wsl_pills_folder(vn, home, tmp_path, monkeypatch):
    import re as _re
    text = (REPO / "pill-windows.ps1").read_text(encoding="utf-8")
    pill_name = _re.search(r'Join-Path \$env:LOCALAPPDATA "([^"]+)"', text).group(1)
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    root, pill = vn.native_root(), (tmp_path / "Local" / pill_name).resolve()
    assert root != pill and pill not in root.parents and root not in pill.parents


def test_root_outside_profile_is_refused_unless_allowed(vn, home, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("VOICEMODE_NATIVE_ROOT", str(tmp_path / "shared"))
    with pytest.raises(vn.VoiceError, match="outside your profile"):
        vn.native_root()
    assert vn.native_root(allow_outside=True) == (tmp_path / "shared").resolve()
    rc = vn.main(["status"])
    assert rc == 1


def test_allow_flag_reaches_the_watchdog(vn, home, tmp_path, monkeypatch):
    """Observed where the watchdog is spawned (vml_supervisor's _start_watchdog), not in the profile."""
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    monkeypatch.setattr(vn, "ALLOW_OUTSIDE", True)
    _ensure(vn, root, _fake_runtime(vn, root))
    assert len(world.watched) == 1
    assert world.watched[0][-2:] == ["watch", "--allow-root-outside-profile"]
    assert "voicemode_native.py watch" in " ".join(world.watched[0])   # its marker, owned later


def test_push_to_talk_starts_natively(vn, home, monkeypatch, capsys):
    monkeypatch.setattr(vn, "WINDOWS", True)
    _env_file(home, "VOICEMODE_PILL=true\nVOICEMODE_PTT_ENABLED=true\n")
    assert vn.optional_services() == ["pill", "ptt"]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("felix_var", [None, "FELIX_HOME", "FELIX_VOICE_ROOT"])
def test_native_root_never_inside_felix(vn, home, tmp_path, monkeypatch, felix_var):
    felix = home / ".felix" if felix_var is None else tmp_path / "felixdir"
    if felix_var:
        monkeypatch.setenv(felix_var, str(felix))
    monkeypatch.setenv("VOICEMODE_NATIVE_ROOT", str(felix / "voice" / "x"))
    with pytest.raises(vn.VoiceError, match="FELIX"):
        vn.native_root()


def test_runtime_environment_points_at_loopback_ports(vn, tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:1")
    monkeypatch.setenv("VOICEMODE_TTS_BASE_URLS", "http://127.0.0.1:8880/v1")
    monkeypatch.setenv("VOICEMODE_DEBUG", "true")
    env = vn.runtime_environment(tmp_path / "rt", {"tts": 28881, "stt": 22023})
    assert env["VOICEMODE_TTS_BASE_URLS"] == "http://127.0.0.1:28881/v1"
    assert env["VOICEMODE_STT_BASE_URLS"] == "http://127.0.0.1:22023/v1"
    assert env["VOICEMODE_STT_AUDIO_FORMAT"] == "wav"
    assert "HTTPS_PROXY" not in env and env["NO_PROXY"].startswith("127.0.0.1")
    assert env["VOICEMODE_DEBUG"] == "true"        # the user's own settings stay
    assert env["HOME"] == str(Path.home())          # a personal install: the user's home
    assert env["PYTHONUTF8"] == "1"


# -- services ---------------------------------------------------------------

def test_service_commands_bind_loopback(vn, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    for kind in ("tts", "stt"):
        command, marker = _service_command(vn, kind, tmp_path, 28880)
        assert command[command.index("--host") + 1] == "127.0.0.1"
        assert command[command.index("--port") + 1] == "28880"
        assert marker and any(marker in part for part in command)


def _os_kill_calls(source):
    return [node for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "os.kill"]


def test_no_os_kill_zero_anywhere_in_the_launcher():
    # The check itself sees a probe with 0 (the old `assert calls` guarded against a vacuous
    # check; the launcher's POSIX stop signals moved into vml_supervisor with Task 8).
    probe = _os_kill_calls("import os\nos.kill(5, 0)\n")
    assert probe and probe[0].args[1].value == 0
    calls = _os_kill_calls(SCRIPT.read_text(encoding="utf-8"))
    assert not [c for c in calls if isinstance(c.args[1], ast.Constant) and c.args[1].value == 0]


class FakeWorld:
    """Fakes process creation and inspection in vml_supervisor's seams, and records what starts
    in which order.

    By default the package runs its POSIX path (the connector starts the services and a watchdog)
    while the launcher believes it is on Windows. host=True runs the package's Windows path too
    (final review M5): ensure_host starts a fake host, which makes one look in-process (its
    services under the connector's lock, its helpers just before the connector waits), the way
    the real host's first look does."""

    def __init__(self, vn, monkeypatch, root, host=False):
        self.vn, self.root, self.events, self.commands, self.next_pid = vn, root, [], {}, 1000
        self.observers = []   # f(command, job, kwargs) for every start
        self.replace = {}     # kind -> f(command, kwargs) returning a real process
        self.allowed = set()  # real pids a test may signal
        self.commands[vn.os.getpid()] = "python voicemode_native.py launch"
        # Fake pids are real numbers on this machine: no signal may ever reach them.
        self._kill = vn.os.kill
        monkeypatch.setattr(vn, "WINDOWS", True)
        monkeypatch.setattr(vn.os, "kill", self.no_signals)
        monkeypatch.setattr(vn, "connector_job", lambda: None)
        _fake_commands(monkeypatch, vn, self.commands.get)
        for module in (sv_winjob, sv_services, sv_helpers, sv_host):
            monkeypatch.setattr(module, "spawn", self.spawn_in_job)
            monkeypatch.setattr(module, "services_job", lambda profile: None)
        for module in (sv_procs, sv_services, sv_host):
            monkeypatch.setattr(module, "kill_tree", self.kill)
        monkeypatch.setattr(sv_services, "process_tree", lambda pid: {pid})
        monkeypatch.setattr(sv_services, "listener_pids", self.listeners)
        monkeypatch.setattr(sv_services, "check_service", self.check)
        # The real _start_watchdog runs; only its procs.detach is this world's (watched: the argv).
        # On POSIX the services, helpers and restarts start through detach too (2026-11-13).
        self.watched = []
        for module in (sv_services, sv_helpers, sv_host):
            monkeypatch.setattr(module, "detach", self.detach)
        for module in (sv_services, sv_helpers):
            monkeypatch.setattr(module, "alive", lambda pid: pid in self.commands)
        _set_port_free(vn, monkeypatch, lambda p: True)
        monkeypatch.setattr(sv_helpers, "running_commands", lambda: (list(self.commands.items()), None))
        monkeypatch.setattr(sv_helpers, "HELPER_START_CHECK", 0)
        for module in (sv_helpers, sv_host):   # the trigger and the listener are Windows' helpers
            monkeypatch.setattr(module, "PLATFORM", "win32")
        self.host_pid = None
        if host:
            for module in (sv_services, sv_host, sv_helpers):
                monkeypatch.setattr(module, "WINDOWS", True)
            monkeypatch.setattr(sv_host, "start_host", self.start_host)
            self._pending_helpers = []
            real_wait = sv_services.wait_until_ready

            def wait_until_ready(*args, **kwargs):
                while self._pending_helpers:
                    self._pending_helpers.pop(0)()
                return real_wait(*args, **kwargs)

            monkeypatch.setattr(sv_services, "wait_until_ready", wait_until_ready)

    def start_host(self, profile):
        """The fake host: recorded as a live process carrying host_marker; its first look."""
        pid, self.next_pid = self.next_pid, self.next_pid + 1
        self.host_pid = pid
        self.commands[pid] = f"python voicemode_native.py host {profile.run_dir / sv_host.HOST_PROFILE}"
        self.events.append("host")
        hooks, problems = load_hooks(profile)
        assert not problems, problems
        watch, records, results = sv_host.WatchState(), {}, []
        sv_host._host_services(profile, hooks, watch, results)   # the connector holds the lock
        self.host_results = results
        self._pending_helpers.append(lambda: sv_host._host_helpers(profile, hooks, watch, records, results))
        return Result("host_started", f"host {pid}", {"pid": pid, "command": []})

    def no_signals(self, pid, sig):
        if pid in self.allowed:
            return self._kill(pid, sig)
        raise AssertionError(f"a test sent signal {sig} to real pid {pid}")

    def spawn(self, command, job=None, **kwargs):
        for observe in self.observers:
            observe(command, job, kwargs)
        lease = self.root / "run" / "clients" / str(self.vn.os.getpid())
        self.events.append(("lease" if lease.exists() else "NO-LEASE"))
        kind = self.kind_of(command)
        if kind in self.replace:
            process = self.replace[kind](command, kwargs)
            self.allowed.add(process.pid)
            self.events.append(f"spawn:{kind}")
            return process
        pid, self.next_pid = self.next_pid, self.next_pid + 1
        self.commands[pid] = " ".join(map(str, command))
        self.events.append(f"spawn:{kind}")
        return FakeProcess(self, pid)

    def start_watchdog(self, argv, **kwargs):
        self.watched.append([str(a) for a in argv])
        self.events.append("watchdog")
        pid, self.next_pid = self.next_pid, self.next_pid + 1
        self.commands[pid] = " ".join(map(str, argv))
        return FakeProcess(self, pid)

    def detach(self, argv, cwd, log_path, env=None, timeout=60):
        """procs.detach: the watchdog (its marker) or a service or helper; a Result with the pid."""
        if "voicemode_native.py watch" in " ".join(map(str, argv)):
            process = self.start_watchdog(argv)
        else:
            process = self.spawn(argv, job=None, env=env, cwd=cwd, log=log_path)
        return Result("detached", f"process {process.pid}", {"pid": process.pid})

    def spawn_in_job(self, command, job, **kwargs):
        return self.spawn(command, job=job, **kwargs), Result("no_job")

    def check(self, kind, port, path=None):
        self.events.append("ready:" + {"kokoro": "tts", "whisper": "stt"}.get(kind, kind))
        return True

    def kind_of(self, command):
        text = " ".join(map(str, command))
        for kind, needle in (("tts", "kokoro-onnx-server"), ("stt", "whisper-server"), ("piper", "piper-proxy"),
                             ("pill", "pill-windows.ps1"), ("ptt", "ptt-listener-windows.ps1"),
                             ("barge", "voice_mode.voice_barge"), ("dictation", "voice_mode.dictation"),
                             ("voice-mode", "voice-mode")):
            if needle in text:
                return kind
        return text

    def listeners(self, port):
        return {pid for pid, cmd in self.commands.items() if f"--port {port}" in cmd}

    def kill(self, pid, timeout=None):
        self.events.append(f"kill:{self.kind_of(self.commands.get(pid, '').split())}")
        self.commands.pop(pid, None)


class FakeProcess:
    """Alive while the world still has its command; wait() is an exit."""

    def __init__(self, world, pid):
        self.world, self.pid, self.returncode = world, pid, None

    def poll(self):
        if self.returncode is None and self.pid not in self.world.commands:
            self.returncode = 0
        return self.returncode

    def wait(self, timeout=None):
        self.world.commands.pop(self.pid, None)
        self.returncode = 0
        return 0


def _fake_runtime(vn, root):
    runtime = root / "runtime" / "abc"
    (runtime / "services" / "whisper").mkdir(parents=True)
    (runtime / ".complete.json").write_text("{}")
    return runtime


def _non_events(events):
    return [e for e in events if e not in ("lease", "NO-LEASE")]


_SETTING_OF = {"pill": "VOICEMODE_PILL", "ptt": "VOICEMODE_PTT_ENABLED", "barge": "VOICEMODE_VOICE_BARGE"}


@pytest.mark.parametrize("enabled", [[], ["pill"], ["pill", "ptt"], ["barge"]])
def test_start_order(vn, home, tmp_path, monkeypatch, enabled):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    for kind in enabled:
        monkeypatch.setenv(_SETTING_OF[kind], "true")
    assert vn.launch(root) == 0
    assert "NO-LEASE" not in world.events          # the lease exists before anything starts
    # The pill is the voice server's to open (pill_autostart, 2026-11-10), never the launcher's.
    started = [k for k in enabled if k != "pill"]
    events = _non_events(world.events)
    assert sorted(e for e in events if e.startswith("spawn:")) == sorted(
        ["spawn:tts", "spawn:stt", "spawn:voice-mode"] + [f"spawn:{k}" for k in started])
    # The watchdog first; the services, then their readiness, then voice-mode. The trigger and
    # the listener start after the services and before voice-mode (since Task 8 after the
    # services answer, as vml_supervisor orders them; before it, while they loaded).
    at = events.index
    assert events[0] == "watchdog"
    assert at("spawn:tts") < at("spawn:stt") < at("ready:tts") < at("ready:stt") < at("spawn:voice-mode")
    for kind in started:
        assert at("spawn:stt") < at(f"spawn:{kind}") < at("spawn:voice-mode")
    assert "spawn:pill" not in world.events
    # The last connector left: every service it started is stopped, the lease is gone.
    stops = [e for e in world.events if e.startswith("kill:")]
    assert sorted(stops) == sorted(["kill:tts", "kill:stt"] + [f"kill:{k}" for k in started])
    assert not list((root / "run" / "clients").iterdir())


def test_services_are_reused_not_restarted(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "WINDOWS", True)
    env = vn.runtime_environment(runtime)
    first = _ensure(vn, root, runtime, env)
    world.events.clear()
    second = _ensure(vn, root, runtime, env)
    assert first == second
    assert not [e for e in world.events if e.startswith("spawn:")]


def test_two_kinds_never_share_a_port(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    FakeWorld(vn, monkeypatch, root)
    monkeypatch.setattr(vn, "WINDOWS", True)
    ports = _ensure(vn, root, _fake_runtime(vn, root))
    ranges = _ranges(vn, root)[0]
    assert ports["tts"] in ranges["tts"] and ports["stt"] in ranges["stt"]


# -- leases -----------------------------------------------------------------

def test_live_leases_keeps_live_and_removes_the_rest(vn, tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    clients = run_dir / "clients"
    clients.mkdir(parents=True)
    commands = {
        11: r"C:\rt\python.exe C:\repo\scripts\windows\voicemode_native.py launch",
        12: r"C:\rt\python.exe C:\repo\scripts\windows\voicemode_native.py serve",
        31: r"C:\rt\.venv\Scripts\voice-mode.exe",
        41: "notepad.exe",
    }
    _fake_commands(monkeypatch, vn, lambda pid: commands.get(pid))
    for name in ("11", "12", "21", "41"):
        (clients / name).write_text("")
    (clients / "30").write_text(json.dumps({"child": 31}))  # launcher gone, its voice-mode lives
    (clients / "not-a-pid").write_text("")
    (clients / ".lease-being-written").write_text("")
    assert sorted(_live_leases(vn, tmp_path)) == [11, 12, 30]
    assert sorted(p.name for p in clients.iterdir()) == [".lease-being-written", "11", "12", "30"]


def test_release_stops_services_only_after_the_last_connector(vn, tmp_path, monkeypatch):
    root = tmp_path / "root"
    clients = root / "run" / "clients"
    clients.mkdir(parents=True)
    me = vn.os.getpid()
    other = me + 1
    (clients / str(me)).write_text("")
    (clients / str(other)).write_text("")
    alive = {other: "python voicemode_native.py launch"}
    _fake_commands(monkeypatch, vn, lambda pid: alive.get(pid))
    stopped = []
    _fake_stop_recorded(vn, monkeypatch, stopped.append)
    vn.atomic_json(root / "run" / "state.json", {"tts": {"pid": 5, "port": 28880, "marker": "m"}})
    _release(vn, root)
    assert stopped == [] and not (clients / str(me)).exists()
    alive.clear()
    _release(vn, root)
    assert stopped == [{"tts": {"pid": 5, "port": 28880, "marker": "m"}}]


def test_owned_needs_marker_and_port(vn, monkeypatch):
    _fake_commands(monkeypatch, vn, lambda pid: "python kokoro-onnx-server.py --port 28880")
    assert _owned(vn, {"pid": 5, "port": 28880, "marker": "kokoro-onnx-server.py"})
    assert not _owned(vn, {"pid": 5, "port": 28881, "marker": "kokoro-onnx-server.py"})
    assert not _owned(vn, {"pid": 5, "port": 28880, "marker": "whisper"})
    assert _owned(vn, {"pid": 5, "port": None, "marker": "kokoro-onnx-server.py"})  # pill, ptt: no port
    assert not _owned(vn, None) and not _owned(vn, {"pid": 0, "port": 1, "marker": "x"})


# -- runtime selection ------------------------------------------------------

def test_runtime_inputs_cover_lock_servers_and_every_patch(vn):
    names = {p.relative_to(REPO).as_posix() for p in vn.runtime_inputs()}
    manifest = json.loads((REPO / "patches" / "manifest.windows.json").read_text(encoding="utf-8"))
    listed = {f"patches/{s.get('patch') or s.get('copy')}" for s in manifest["steps"]}
    assert {"scripts/windows/dependencies.json", "scripts/windows/requirements.lock",
            "kokoro-onnx-server.py", "patches/apply.py", "patches/manifest.windows.json",
            "patches/patch_no_ffmpeg_gate.py", "patches/patch_no_ffmpeg_warning.py"} <= names
    assert listed <= names
    data, digest = vn.manifest()
    assert re.fullmatch(r"[0-9a-f]{64}", digest)


def test_setup_patches_with_the_native_windows_list():
    source = SCRIPT.read_text(encoding="utf-8")
    assert '"--native-windows"' in source


def test_dependencies_pin_url_size_and_hash(vn):
    data, _ = vn.manifest()
    for item in [*data["models"], data["whisper"]]:
        assert item["url"].startswith("https://")
        assert isinstance(item["size"], int) and item["size"] > 0
        assert re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
    lock = (REPO / "scripts" / "windows" / "requirements.lock").read_text(encoding="utf-8")
    pins = re.findall(r"^([A-Za-z0-9_.-]+)==", lock, flags=re.M)
    assert "voice-mode" in pins and "psutil" in pins and "kokoro-onnx" in pins
    assert lock.count("--hash=sha256:") >= len(pins)


def test_configured_runtime_checks_the_record(vn, tmp_path):
    root = tmp_path / "root"
    (root / "runtime").mkdir(parents=True)
    with pytest.raises(vn.VoiceError, match="not set up"):
        vn.configured_runtime(root, "d1")
    vn.atomic_json(root / "active.json", {"manifest": "d1", "runtime": "../escape"})
    with pytest.raises(vn.VoiceError, match="Invalid"):
        vn.configured_runtime(root, "d1")
    runtime = root / "runtime" / "d1abc-x"
    runtime.mkdir()
    vn.atomic_json(root / "active.json", {"manifest": "d1", "runtime": runtime.name})
    with pytest.raises(vn.VoiceError, match="incomplete"):
        vn.configured_runtime(root, "d1")
    vn.atomic_json(runtime / ".complete.json", {"manifest": "d1", "layout": vn.LAYOUT})
    with pytest.raises(vn.VoiceError, match="missing"):
        vn.configured_runtime(root, "d1")
    for name in vn.REQUIRED_FILES:
        (runtime / name).parent.mkdir(parents=True, exist_ok=True)
        (runtime / name).write_text("")
    assert vn.configured_runtime(root, "d1") == (runtime.resolve(), True)
    assert vn.configured_runtime(root, "d2") == (runtime.resolve(), False)


def test_atomic_json_leaves_no_temp_file(vn, tmp_path):
    folder = tmp_path / "records"
    vn.atomic_json(folder / "active.json", {"runtime": "x"})
    assert [p.name for p in folder.iterdir()] == ["active.json"]
    assert json.loads((folder / "active.json").read_text()) == {"runtime": "x"}


# -- --host on the two speech servers ---------------------------------------

def _serve_once(module, monkeypatch, server_attr, argv):
    bound = []

    class FakeServer:
        def __init__(self, address, handler):
            bound.append(address)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(module, server_attr, FakeServer)
    monkeypatch.setattr(sys, "argv", argv)
    module.main()
    return bound[0]


@pytest.fixture
def kokoro(monkeypatch):
    module = _load(REPO / "kokoro-onnx-server.py", "kokoro_onnx_server_under_test")
    monkeypatch.setattr(module, "get_kokoro", lambda: None)
    monkeypatch.setattr(module, "get_kokoro_de", lambda: None)
    return module


def test_kokoro_host_defaults_to_todays_bind(kokoro, monkeypatch):
    assert _serve_once(kokoro, monkeypatch, "ThreadingHTTPServer", ["k", "--port", "18"]) == ("0.0.0.0", 18)


def test_kokoro_host_loopback(kokoro, monkeypatch):
    argv = ["k", "--host", "127.0.0.1", "--port", "19"]
    assert _serve_once(kokoro, monkeypatch, "ThreadingHTTPServer", argv) == ("127.0.0.1", 19)


def test_whisper_proxy_host_default_and_loopback(monkeypatch, tmp_path):
    # The proxy stands down when the config says STT_ENGINE=faster-whisper (this machine's real
    # config does): point it at a config that does not exist, so the test never depends on the host.
    monkeypatch.setenv("VOICEMODE_LOCAL_CONFIG", str(tmp_path / "no-such-config"))
    module = _load(REPO / "whisper-proxy.py", "whisper_proxy_under_test")
    assert _serve_once(module, monkeypatch, "ThreadingHTTPServer", ["w"]) == ("0.0.0.0", 2022)
    argv = ["w", "--host", "127.0.0.1", "--port", "20"]
    assert _serve_once(module, monkeypatch, "ThreadingHTTPServer", argv) == ("127.0.0.1", 20)


# -- leases name their runtime; old runtimes are pruned ----------------------

def test_lease_records_its_runtime(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    _ensure(vn, root, runtime)
    lease = json.loads((root / "run" / "clients" / str(vn.os.getpid())).read_text())
    assert lease["runtime"] == str(runtime)
    state = json.loads((root / "run" / "state.json").read_text())
    assert state["tts"]["runtime"] == str(runtime) and state["tts"]["command"]


def test_a_runtime_replaced_meanwhile_is_not_started(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    (runtime / ".complete.json").unlink()
    with pytest.raises(vn.VoiceError, match="replaced"):
        _ensure(vn, root, runtime)
    assert not [e for e in world.events if e.startswith("spawn:")]


def test_prune_keeps_active_leased_and_serving_runtimes(vn, tmp_path, monkeypatch):
    root = tmp_path / "root"
    for name in ("active", "leased", "serving", "old1", "old2"):
        (root / "runtime" / name / ".venv").mkdir(parents=True)
    clients = root / "run" / "clients"
    clients.mkdir(parents=True)
    (clients / "50").write_text(json.dumps({"runtime": str(root / "runtime" / "leased")}))
    (clients / "51").write_text(json.dumps({"runtime": str(root / "runtime" / "old2")}))  # dead
    commands = {50: "python voicemode_native.py launch", 60: "python kokoro-onnx-server.py --port 28880"}
    _fake_commands(monkeypatch, vn, lambda pid: commands.get(pid))
    vn.atomic_json(root / "run" / "state.json", {"tts": {
        "pid": 60, "port": 28880, "marker": "kokoro-onnx-server.py", "runtime": str(root / "runtime" / "serving")}})
    removed = vn.prune_runtimes(root, "active")
    assert sorted(removed) == ["old1", "old2"]
    assert sorted(p.name for p in (root / "runtime").iterdir()) == ["active", "leased", "serving"]


# -- setup: uv under the root, cache removed on failure, Kokoro synthesises ----

def test_failed_setup_removes_uv_cache_and_runtime(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(map(str, args)), kwargs.get("env") or {}))
        Path(kwargs["env"]["UV_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
        if "sync" in map(str, args):
            raise vn.subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(vn, "check_machine", lambda: None)
    monkeypatch.setattr(vn, "MAX_ESPEAK_PATH", 10_000)  # pytest's tmp paths are long
    monkeypatch.setattr(vn, "download", lambda item, target: None)
    monkeypatch.setattr(vn, "run", fake_run)
    monkeypatch.setattr(vn, "package_index_reachable", lambda: True)
    monkeypatch.setenv("VOICEMODE_UV", "uv")
    with pytest.raises(vn.subprocess.CalledProcessError):
        vn.setup(root)
    venv_call = calls[0]
    assert venv_call[1]["UV_PYTHON_INSTALL_DIR"] == str(root / "python")
    assert venv_call[1]["UV_CACHE_DIR"] == str(root / ".uv-cache")
    assert not (root / ".uv-cache").exists()
    assert not list((root / "runtime").iterdir())


def _fake_kokoro(tmp_path, samples):
    pkg = tmp_path / "fake" / "kokoro_onnx"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "class Kokoro:\n"
        "    def __init__(self, model, voices):\n        self.args = (model, voices)\n"
        f"    def create(self, text, voice, lang):\n        return {samples!r}, 24000\n")
    return tmp_path / "fake"


@pytest.mark.parametrize("samples,ok", [([0.1, 0.2], True), ([], False)])
def test_synth_check_needs_audio_and_plays_none(vn, tmp_path, samples, ok):
    import subprocess as sp
    assert "play" not in vn.SYNTH_CHECK and "sounddevice" not in vn.SYNTH_CHECK
    env = dict(vn.os.environ, PYTHONPATH=str(_fake_kokoro(tmp_path, samples)))
    r = sp.run([sys.executable, "-c", vn.SYNTH_CHECK, "m.onnx", "v.bin", "af_sky"],
               capture_output=True, text=True, env=env)
    assert (r.returncode == 0) is ok, r.stderr


def test_setup_runs_the_synth_check():
    assert "SYNTH_CHECK" in SCRIPT.read_text(encoding="utf-8").split("def setup(", 1)[1]


# -- the watchdog restarts a crashed speech service on its port ---------------

def _serving(vn, monkeypatch, tmp_path):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "runtime_environment", lambda runtime, ports=None: {})
    ports = _ensure(vn, root, runtime)
    return root, world, ports


def _state(root):
    return json.loads((root / "run" / "state.json").read_text())


def test_watchdog_restarts_a_crashed_service_on_the_same_port(vn, home, tmp_path, monkeypatch):
    root, world, ports = _serving(vn, monkeypatch, tmp_path)
    old = _state(root)["tts"]["pid"]
    world.commands.pop(old)  # it crashed
    world.events.clear()
    assert _watch_tick(vn, root, {}) is True
    entry = _state(root)["tts"]
    assert entry["pid"] != old and entry["port"] == ports["tts"]
    assert [e for e in world.events if e.startswith("spawn:")] == ["spawn:tts"]
    assert "restarted tts" in (root / "run" / "watch.log").read_text()


def test_watchdog_does_not_restart_on_a_taken_port_or_too_often(vn, home, tmp_path, monkeypatch):
    root, world, ports = _serving(vn, monkeypatch, tmp_path)
    world.commands.pop(_state(root)["stt"]["pid"])
    _set_port_free(vn, monkeypatch, lambda p: False)
    world.events.clear()
    assert _watch_tick(vn, root, {}) is True
    assert not [e for e in world.events if e.startswith("spawn:")]
    _set_port_free(vn, monkeypatch, lambda p: True)
    restarts = {}
    for _ in range(_max_restarts(vn, root) + 2):
        world.commands.pop(_state(root)["stt"]["pid"], None)
        _watch_tick(vn, root, restarts)
    assert len([e for e in world.events if e == "spawn:stt"]) == _max_restarts(vn, root)


def test_watchdog_stops_everything_when_no_lease_is_left(vn, home, tmp_path, monkeypatch):
    root, world, ports = _serving(vn, monkeypatch, tmp_path)
    (root / "run" / "clients" / str(vn.os.getpid())).unlink()
    assert _watch_tick(vn, root, {}) is False
    assert sorted(e for e in world.events if e.startswith("kill:")) == ["kill:stt", "kill:tts"]


def test_voice_mode_starts_in_the_runtime_folder_not_the_clients(vn, home, tmp_path, monkeypatch):
    """Upstream loads every .voicemode/voicemode.env found walking up from its working folder.
    Started in the client's folder (2026-11-06: \\\\wsl.localhost\\...\\voicemode-local) it read
    the WSL setup's file: streaming off, debug on, audio saved. The client's folder still
    reaches the session label through VOICEMODE_CLIENT_FOLDER."""
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    client = tmp_path / "work" / "my-project"
    client.mkdir(parents=True)
    monkeypatch.chdir(client)
    seen = {}
    world.observers.append(lambda command, job, kwargs: world.kind_of(command) == "voice-mode"
                           and seen.update(kwargs))
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    assert vn.launch(root) == 0
    assert Path(seen["cwd"]) == runtime
    assert seen["env"]["VOICEMODE_CLIENT_FOLDER"] == str(client)


def test_barge_trigger_is_an_optional_service_with_the_pinned_silero(vn, tmp_path, monkeypatch):
    runtime = tmp_path / "runtime" / "abc"
    command, marker = vn.optional_command("barge", runtime)
    assert command[1:3] == ["-m", "voice_mode.voice_barge"]
    assert Path(command[3]) == runtime / "models" / "silero" / "silero_vad.onnx"
    assert marker == "voice_mode.voice_barge"
    deps = json.loads((vn.HERE / "dependencies.json").read_text(encoding="utf-8"))
    silero = [m for m in deps["models"] if m["path"] == "models/silero/silero_vad.onnx"]
    assert silero == [{"path": "models/silero/silero_vad.onnx",
                       "url": "https://raw.githubusercontent.com/snakers4/silero-vad/"
                              "bfdc0193023f121ea5b3cc7b176dbed570a68a59/src/silero_vad/data/silero_vad.onnx",
                       "size": 2327524,
                       "sha256": "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3"}]


@pytest.mark.parametrize("value,started", [("true", True), ("false", False), ("", False), ("yes", False)])
def test_barge_starts_only_when_its_setting_is_exactly_true(vn, monkeypatch, value, started):
    monkeypatch.setattr(vn, "setting", lambda name, default=None: value if name == "VOICEMODE_VOICE_BARGE" else "")
    assert ("barge" in vn.optional_services()) is started


# -- the pill window, native (task 6) ----------------------------------------

def test_pill_command_starts_the_backend_directly_with_a_data_dir_per_install(vn, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    command, marker = vn.optional_command("pill", runtime, root)
    assert marker == str(vn.REPO / "pill-windows.ps1")
    assert command[0] == vn.powershell()
    assert command.index("-STA") < command.index("-File") and command[command.index("-File") + 1] == marker

    def value(flag):
        return command[command.index(flag) + 1]

    assert value("-BackendExe") == str(vn.venv_program(runtime, "python"))
    assert value("-BackendArgs") == "-m voice_mode.voice_pill --stdio"
    assert value("-DataDir") == str(vn.pill_data_dir(root)) == str(root / "pill")
    text = " ".join(command)
    assert "-BackendCommand" not in text and "-Distro" not in text and "wsl" not in text.lower()


def test_pill_command_root_defaults_to_the_runtimes_install(vn, tmp_path):
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    assert vn.optional_command("pill", runtime) == vn.optional_command("pill", runtime, root)


# -- push-to-talk, native (task 7) -------------------------------------------

def test_ptt_command_runs_the_sender_from_the_runtime(vn, home, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    command, marker = vn.optional_command("ptt", runtime, root)
    assert marker == str(vn.REPO / "ptt-listener-windows.ps1")
    assert command[0] == vn.powershell() and command[command.index("-File") + 1] == marker

    def value(flag):
        return command[command.index(flag) + 1]

    # The sender names the pipe itself, per send, from the environment voice-mode also gets.
    assert value("-SenderExe") == str(vn.venv_program(runtime, "python"))
    assert value("-SenderArgs") == "-m voice_mode.ptt_control_client --stdin"
    assert value("-LogPath") == str(root / "run" / "ptt-listener.log")
    text = " ".join(command)
    assert "-RelayHost" not in text and "-Port" not in text and "wsl" not in text.lower()


def test_the_sender_names_the_pipe_voice_mode_serves(home, tmp_path, monkeypatch):
    """ptt_control_client resolves control.sock as voice_pill_state does (upstream's
    VOICEMODE_CONTROL_SOCKET, else the base dir), and the transport turns it into the pipe."""
    client = _load(REPO / "patches" / "ptt_control_client.py", "ptt_cc_pipe")
    ct = _load(REPO / "patches" / "control_transport.py", "ct_ptt_pipe")
    monkeypatch.delenv("VOICEMODE_CONTROL_SOCKET", raising=False)
    monkeypatch.delenv("VOICEMODE_CONTROL_SOCKET_PATH", raising=False)
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path / "base"))
    assert client.socket_path() == tmp_path / "base" / "control.sock"
    seen = []
    monkeypatch.setattr(client, "_control_transport", lambda: type("T", (), {
        "connect": staticmethod(lambda path, timeout: seen.append(ct.pipe_name(path)) or (_ for _ in ()).throw(
            FileNotFoundError(2, "no pipe")))})())
    monkeypatch.delattr(client.socket, "AF_UNIX", raising=False)
    assert client.action_outcome("short_press") == "no-channel"
    assert seen == [ct.pipe_name(tmp_path / "base" / "control.sock")]


def test_ptt_command_root_defaults_to_the_runtimes_install(vn, tmp_path):
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    assert vn.optional_command("ptt", runtime) == vn.optional_command("ptt", runtime, root)


def test_ptt_is_a_switch(vn):
    assert vn.SWITCHES["ptt"] == vn.OPTIONAL_SETTINGS["ptt"] == "VOICEMODE_PTT_ENABLED"
    assert vn.SWITCH_NOUNS["ptt"] == "listener"


def test_pill_names_are_per_data_dir_and_ignore_case_and_trailing_slash(vn):
    mutex, stop = vn.pill_names(r"C:\Users\Me\AppData\Local\voicemode-local-native\pill")
    assert re.fullmatch(r"Local\\VoiceModePillWindow-[0-9a-f]{12}", mutex)
    assert re.fullmatch(r"Local\\VoiceModePillStop-[0-9a-f]{12}", stop)
    assert mutex[-12:] == stop[-12:]
    assert vn.pill_names(r"c:\users\me\appdata\local\voicemode-local-native\pill\\") == (mutex, stop)
    other = vn.pill_names(r"C:\Users\Me\AppData\Local\other-install\pill")
    assert other[0] != mutex and other[1] != stop
    # Never the WSL pill's machine-wide names, which voicemode-switch signals.
    assert mutex != "Local\\VoiceModePillWindow" and stop != "Local\\VoiceModePillStop"


def test_pill_names_hash_is_sha256_of_the_lowercased_utf8_path(vn):
    import hashlib
    path = "C:\\Users\\J\u00fcrgen M\u00fcller\\vml\\pill"
    want = hashlib.sha256(path.lower().encode("utf-8")).hexdigest()[:12]
    assert vn.pill_names(path) == (f"Local\\VoiceModePillWindow-{want}", f"Local\\VoiceModePillStop-{want}")


def test_pill_stop_event_is_the_stop_name_of_the_installs_data_dir(vn, tmp_path):
    root = tmp_path / "root"
    assert vn.pill_stop_event(root) == vn.pill_names(root / "pill")[1]


# -- the native switch (task 8) ------------------------------------------------

def test_write_setting_keeps_other_lines_comments_and_crlf(vn, tmp_path):
    path = tmp_path / ".voicemode" / "voicemode.env"
    path.parent.mkdir()
    path.write_bytes(b"\xef\xbb\xbf# mine\r\nVOICEMODE_VOICES=af_sky\r\n# VOICEMODE_PILL=true\r\n"
                     b"export VOICEMODE_PILL=false\r\nOTHER=1")
    vn.write_setting(path, "VOICEMODE_PILL", "true")
    assert path.read_bytes() == (b"\xef\xbb\xbf# mine\r\nVOICEMODE_VOICES=af_sky\r\n# VOICEMODE_PILL=true\r\n"
                                 b"export VOICEMODE_PILL=true\r\nOTHER=1")
    vn.write_setting(path, "VOICEMODE_VOICE_BARGE", "false")
    assert path.read_bytes().endswith(b"OTHER=1\r\nVOICEMODE_VOICE_BARGE=false\r\n")
    assert sorted(p.name for p in path.parent.iterdir()) == ["voicemode.env", "voicemode.env.lock"]  # no temp file


def test_write_setting_replaces_every_assignment_and_keeps_lf(vn, tmp_path):
    path = tmp_path / "voicemode.env"
    path.write_text("A=1\nVOICEMODE_PILL=true\nB=2\n VOICEMODE_PILL = \"true\"\n", encoding="utf-8")
    vn.write_setting(path, "VOICEMODE_PILL", "false")
    assert path.read_text(encoding="utf-8") == "A=1\nVOICEMODE_PILL=false\nB=2\n VOICEMODE_PILL=false\n"


def test_write_setting_creates_the_folder_and_file(vn, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    path = tmp_path / "new" / ".voicemode" / "voicemode.env"
    vn.write_setting(path, "VOICEMODE_PILL", "true")
    assert path.read_bytes() == b"VOICEMODE_PILL=true\r\n"


class Switch:
    """FakeWorld plus a configured runtime with the Silero model, and the stop event faked."""

    def __init__(self, vn, home, tmp_path, monkeypatch, lease=True):
        self.vn, self.home = vn, home
        self.root = tmp_path / "root"
        self.world = FakeWorld(vn, monkeypatch, self.root)
        self.runtime = _fake_runtime(vn, self.root)
        silero = self.runtime / vn.SILERO
        silero.parent.mkdir(parents=True)
        silero.write_bytes(b"x")
        self.events = self.world.events
        monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (self.runtime, True))
        monkeypatch.setattr(vn, "silero_present", lambda runtime: (runtime / vn.SILERO).is_file())
        monkeypatch.setattr(vn, "set_pill_stop_event", lambda root: self.events.append("stop-event") or True)
        monkeypatch.setattr(vn, "STOP_WAIT", 0)
        monkeypatch.setattr(vn, "can_inspect", lambda: True)
        monkeypatch.delenv("VOICEMODE_NATIVE_ENV_SETTINGS", raising=False)
        monkeypatch.setattr(vn.resolver(), "capture_backend", lambda: "sounddevice")
        if lease:
            # A running connector: its launcher's command line is this process's (FakeWorld).
            (self.root / "run" / "clients").mkdir(parents=True)
            (self.root / "run" / "clients" / str(vn.os.getpid())).write_text(
                json.dumps({"runtime": str(self.runtime)}))

    def env_file(self):
        return (self.home / ".voicemode" / "voicemode.env").read_text(encoding="utf-8")

    def state(self):
        return json.loads((self.root / "run" / "state.json").read_text())


@pytest.mark.parametrize("kind,name", [("barge", "VOICEMODE_VOICE_BARGE"), ("pill", "VOICEMODE_PILL"),
                                       ("ptt", "VOICEMODE_PTT_ENABLED")])
def test_switch_on_writes_the_setting_and_starts_the_service_for_a_running_connector(
        vn, home, tmp_path, monkeypatch, capsys, kind, name):
    s = Switch(vn, home, tmp_path, monkeypatch)
    assert vn.switch(s.root, kind, "on") == 0
    assert f"{name}=true" in s.env_file()
    assert [e for e in s.events if e.startswith("spawn:")] == [f"spawn:{kind}"]
    entry = s.state()[kind]
    assert _owned(vn, entry)
    # It runs from the serving runtime. A pill record names it; the trigger's and the
    # listener's records (vml_supervisor helpers since Task 8) carry it in their command.
    assert (entry["runtime"] == str(s.runtime) if kind == "pill"
            else str(s.runtime) in " ".join(entry["command"]))
    out = capsys.readouterr().out
    assert f"started (process {entry['pid']})" in out
    s.events.clear()
    assert vn.switch(s.root, kind, "on") == 0                # one per install
    assert not [e for e in s.events if e.startswith("spawn:")]
    assert "already running" in capsys.readouterr().out


def test_switch_starts_into_the_services_job_like_ensure_services(vn, home, tmp_path, monkeypatch):
    s = Switch(vn, home, tmp_path, monkeypatch)
    jobs, envs = [], []
    s.world.observers.append(lambda command, job, kwargs: jobs.append(job) or envs.append(kwargs["env"]))
    _fake_services_job(vn, monkeypatch)
    vn.switch(s.root, "pill", "on")
    assert jobs == [("job", s.root)]
    assert envs[0]["VOICEMODE_PILL"] == "true"   # the window checks it; a stale false must not stop it
    assert json.loads(envs[0]["VOICEMODE_BARGE_CONTROL_COMMAND"])[-1] == "barge"


@pytest.mark.parametrize("kind", ["barge", "pill", "ptt"])
def test_switch_on_without_a_connector_only_writes_the_setting(vn, home, tmp_path, monkeypatch, capsys, kind):
    s = Switch(vn, home, tmp_path, monkeypatch, lease=False)
    assert vn.switch(s.root, kind, "on") == 0
    assert not [e for e in s.events if e.startswith("spawn:")]
    assert "with the next voice connector" in capsys.readouterr().out


def test_barge_off_kills_the_trigger(vn, home, tmp_path, monkeypatch):
    s = Switch(vn, home, tmp_path, monkeypatch)
    vn.switch(s.root, "barge", "on")
    s.events.clear()
    assert vn.switch(s.root, "barge", "off") == 0
    assert "VOICEMODE_VOICE_BARGE=false" in s.env_file()
    assert s.events == ["kill:barge"]
    assert "barge" not in s.state()


def test_pill_off_sets_the_stop_event_first_then_kills_what_is_left(vn, home, tmp_path, monkeypatch):
    s = Switch(vn, home, tmp_path, monkeypatch)
    vn.switch(s.root, "pill", "on")
    pid = s.state()["pill"]["pid"]
    s.events.clear()
    assert vn.switch(s.root, "pill", "off") == 0
    assert s.events == ["stop-event", "kill:pill"]          # still there after the wait
    assert "pill" not in s.state()
    # A window that closes on the event is not killed.
    vn.switch(s.root, "pill", "on")
    s.events.clear()
    pid = s.state()["pill"]["pid"]
    monkeypatch.setattr(vn, "set_pill_stop_event", lambda root: s.world.commands.pop(pid) and True)
    vn.switch(s.root, "pill", "off")
    assert s.events == []


def test_ptt_off_kills_the_listener(vn, home, tmp_path, monkeypatch):
    s = Switch(vn, home, tmp_path, monkeypatch)
    vn.switch(s.root, "ptt", "on")
    s.events.clear()
    assert vn.switch(s.root, "ptt", "off") == 0
    assert "VOICEMODE_PTT_ENABLED=false" in s.env_file()
    assert s.events == ["kill:ptt"]                          # no stop event: it holds no state
    assert "ptt" not in s.state()


def test_ptt_status_is_on_or_off_then_the_listener(vn, home, tmp_path, monkeypatch, capsys):
    s = Switch(vn, home, tmp_path, monkeypatch)
    vn.switch(s.root, "ptt", "status")
    assert capsys.readouterr().out.splitlines() == ["off", "listener: not running"]
    vn.switch(s.root, "ptt", "on")
    capsys.readouterr()
    vn.switch(s.root, "ptt", "status")
    pid = s.state()["ptt"]["pid"]
    assert capsys.readouterr().out.splitlines() == ["on", f"listener: running (process {pid})"]


def test_barge_on_refuses_without_the_silero_model(vn, home, tmp_path, monkeypatch, capsys):
    s = Switch(vn, home, tmp_path, monkeypatch)
    (s.runtime / vn.SILERO).unlink()
    with pytest.raises(vn.VoiceError, match="Silero model"):
        vn.switch(s.root, "barge", "on")          # main() prints it and exits 1
    assert not (home / ".voicemode" / "voicemode.env").exists()
    assert not [e for e in s.events if e.startswith("spawn:")]


def _barge_cannot_run():
    import ast
    tree = ast.parse((REPO / "patches" / "voice_barge.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "CANNOT_RUN":
            return ast.literal_eval(node.value)
    raise AssertionError("CANNOT_RUN not found")


def test_barge_status_is_voice_barges_one_line_contract_then_the_trigger(vn, home, tmp_path, monkeypatch, capsys):
    s = Switch(vn, home, tmp_path, monkeypatch)
    assert vn.switch(s.root, "barge", "status") == 0
    assert capsys.readouterr().out.splitlines() == ["off", "trigger: not running"]
    vn.switch(s.root, "barge", "on")
    capsys.readouterr()
    vn.switch(s.root, "barge", "status")
    pid = s.state()["barge"]["pid"]
    assert capsys.readouterr().out.splitlines() == ["on", f"trigger: running (process {pid})"]
    monkeypatch.setattr(vn.resolver(), "capture_backend", lambda: None)
    vn.switch(s.root, "barge", "status")
    line = capsys.readouterr().out.splitlines()[0]
    assert line == _barge_cannot_run() and line.startswith("cannot run: ")


def test_pill_status_is_on_or_off_then_the_window(vn, home, tmp_path, monkeypatch, capsys):
    s = Switch(vn, home, tmp_path, monkeypatch)
    vn.switch(s.root, "pill", "status")
    assert capsys.readouterr().out.splitlines() == ["off", "window: not running"]
    vn.switch(s.root, "pill", "on")
    capsys.readouterr()
    vn.switch(s.root, "pill", "status")
    pid = s.state()["pill"]["pid"]
    assert capsys.readouterr().out.splitlines() == ["on", f"window: running (process {pid})"]


def test_switch_says_when_the_environment_overrides_the_file(vn, home, tmp_path, monkeypatch, capsys):
    s = Switch(vn, home, tmp_path, monkeypatch, lease=False)
    monkeypatch.setenv("VOICEMODE_PILL", "false")
    vn.switch(s.root, "pill", "on")
    out = capsys.readouterr().out
    assert "VOICEMODE_PILL=false" in out and "environment" in out
    # Under a connector, only what the connector's own environment held counts: voice-mode
    # copies voicemode.env's old values into its environment, which is no override.
    monkeypatch.setenv("VOICEMODE_NATIVE_ENV_SETTINGS", "")
    vn.switch(s.root, "pill", "on")
    assert "environment" not in capsys.readouterr().out
    monkeypatch.setenv("VOICEMODE_NATIVE_ENV_SETTINGS", "VOICEMODE_PILL")
    vn.switch(s.root, "pill", "on")
    assert "VOICEMODE_PILL=false" in capsys.readouterr().out


def test_runtime_environment_passes_the_native_barge_command(vn, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    monkeypatch.delenv("VOICEMODE_NATIVE_ENV_SETTINGS", raising=False)
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    env = vn.runtime_environment(runtime)
    python = str(vn.venv_program(runtime, "python"))
    assert json.loads(env["VOICEMODE_BARGE_CONTROL_COMMAND"]) == [python, str(vn.SCRIPT), "barge"]
    assert env["VOICEMODE_BARGE_PYTHON"] == python
    assert env["VOICEMODE_NATIVE_ROOT"] == str(root)
    assert env["VOICEMODE_NATIVE_ENV_SETTINGS"] == "VOICEMODE_PILL"
    monkeypatch.setattr(vn, "ALLOW_OUTSIDE", True)
    assert json.loads(vn.runtime_environment(runtime)["VOICEMODE_BARGE_CONTROL_COMMAND"]) == [
        python, str(vn.SCRIPT), "--allow-root-outside-profile", "barge"]


def test_launcher_env_reaches_voice_mode_and_the_pill_backend(vn, home, tmp_path, monkeypatch):
    for name in vn.TOOL_SETTINGS:  # another test in this process may have loaded a voicemode.env
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    envs = {}
    world.observers.append(lambda command, job, kwargs: envs.update({world.kind_of(command): kwargs["env"]}))
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    assert vn.launch(root) == 0
    # The pill window is now started by voice-mode itself (pill_autostart), so its backend
    # inherits voice-mode's environment: reaching voice-mode is reaching the pill.
    assert "pill" not in envs
    command = json.loads(envs["voice-mode"]["VOICEMODE_BARGE_CONTROL_COMMAND"])
    assert command[1:] == [str(vn.SCRIPT), "barge"]
    assert envs["voice-mode"]["VOICEMODE_TOOLS_ENABLED"] == "converse,service,voice_barge_tool"


def test_the_barge_command_is_accepted_by_voice_pill_state(vn, tmp_path, monkeypatch):
    st = _load(REPO / "patches" / "voice_pill_state.py", "vps_switch_test")
    python = tmp_path / "python"
    python.write_text("")
    monkeypatch.setenv("VOICEMODE_BARGE_CONTROL_COMMAND", json.dumps([str(python), str(vn.SCRIPT), "barge"]))
    assert st.barge_command() == ([str(python), str(vn.SCRIPT), "barge"], None)


def test_main_parses_the_switch_and_restarts_with_its_action(vn, home, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(vn, "native_root", lambda: tmp_path)
    monkeypatch.setattr(vn, "restart_with_runtime_python", lambda root, args: seen.append(args) or 0)
    assert vn.main(["barge", "on"]) == 0
    assert vn.main(["pill", "status"]) == 0
    assert vn.main(["ptt", "off"]) == 0
    assert seen == [["barge", "on"], ["pill", "status"], ["ptt", "off"]]
    with pytest.raises(SystemExit):
        vn.main(["barge", "maybe"])
    with pytest.raises(SystemExit):
        vn.main(["barge"])


def test_status_reports_disk_use_counting_hard_links_once(vn, tmp_path):
    root = tmp_path / "root"
    (root / "downloads" / "x").mkdir(parents=True)
    (root / "runtime" / "abc").mkdir(parents=True)
    (root / "downloads" / "x" / "m").write_bytes(b"1" * 100)
    import os
    os.link(root / "downloads" / "x" / "m", root / "runtime" / "abc" / "m")
    (root / "runtime" / "abc" / "f").write_bytes(b"2" * 10)
    use = vn.disk_use(root)
    assert use["root"] == 110 and use["downloads"] == 100 and use["runtime"] == 110


def test_info_names_a_python_that_survives_runtime_rebuilds(vn, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    monkeypatch.setattr(vn, "WINDOWS", True)
    link = root / "python" / "cpython-3.12-windows-x86_64-none"
    (link / "").mkdir(parents=True)
    (link / "python.exe").write_text("")
    (root / "active.json").write_text(json.dumps({"runtime": "abc-1", "manifest": "m"}))
    assert vn.info(root) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["root"] == str(root) and data["script"] == str(vn.SCRIPT)
    assert data["python"] == str(link / "python.exe")
    assert data["runtime"] == str(root / "runtime" / "abc-1")
    (link / "python.exe").unlink()
    vn.info(root)
    assert json.loads(capsys.readouterr().out)["python"] is None


def test_barge_on_adds_its_tool_to_an_existing_whitelist_only(vn, home, tmp_path, monkeypatch):
    s = Switch(vn, home, tmp_path, monkeypatch, lease=False)
    vn.switch(s.root, "barge", "on")
    assert "VOICEMODE_TOOLS_ENABLED" not in s.env_file()          # never creates one
    _env_file(home, "VOICEMODE_TOOLS_ENABLED=converse,service\n")
    vn.switch(s.root, "barge", "on")
    assert "VOICEMODE_TOOLS_ENABLED=converse,service,voice_barge_tool\n" in s.env_file()
    vn.switch(s.root, "barge", "on")
    assert s.env_file().count("voice_barge_tool") == 1


def test_voice_mode_gets_the_barge_tool_unless_the_user_chose_tools(vn, home, monkeypatch):
    for name in vn.TOOL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert vn.tool_selection() == {"VOICEMODE_TOOLS_ENABLED": "converse,service,voice_barge_tool"}
    monkeypatch.setenv("VOICEMODE_TOOLS_DISABLED", "statistics")
    assert vn.tool_selection() == {}
    monkeypatch.delenv("VOICEMODE_TOOLS_DISABLED")
    _env_file(home, "VOICEMODE_TOOLS_ENABLED=converse\n")
    assert vn.tool_selection() == {}


def test_upstream_default_tools_are_what_tool_selection_extends():
    """DEFAULT_TOOLS is upstream's default (8.12 and 9.2) plus voice_barge_tool: check against its source."""
    import os
    src = os.environ.get("VM_SRC")
    init = Path(src).parent / "pkg" / "voice_mode" / "tools" / "__init__.py" if src else None
    if not init or not init.is_file():
        pytest.skip("needs VM_SRC beside a pkg/voice_mode tree")
    assert 'default_tools = {"converse", "service"}' in init.read_text(encoding="utf-8")


# -- controller additions: control channel and streaming (2026-11-06) ----------

def _clear(monkeypatch, *names):
    for name in names:
        monkeypatch.delenv(name, raising=False)


SPEECH_SETTINGS = ("VOICEMODE_CONTROL_CHANNEL_ENABLED", "VOICEMODE_STREAMING_ENABLED")


@pytest.mark.parametrize("enabled", ["VOICEMODE_PILL", "VOICEMODE_VOICE_BARGE", "VOICEMODE_PTT_ENABLED"])
def test_control_channel_is_on_when_an_optional_service_is(vn, home, monkeypatch, enabled):
    _clear(monkeypatch, *SPEECH_SETTINGS, "VOICEMODE_PTT_ENABLED")
    assert "VOICEMODE_CONTROL_CHANNEL_ENABLED" not in vn.voice_mode_settings()
    monkeypatch.setenv(enabled, "true")
    assert vn.voice_mode_settings()["VOICEMODE_CONTROL_CHANNEL_ENABLED"] == "true"


def test_control_channel_follows_the_file_the_switch_writes(vn, home, monkeypatch):
    _clear(monkeypatch, *SPEECH_SETTINGS)
    _env_file(home, "VOICEMODE_PILL=true\n")
    assert vn.voice_mode_settings()["VOICEMODE_CONTROL_CHANNEL_ENABLED"] == "true"


@pytest.mark.parametrize("where", ["env", "file"])
def test_an_explicit_control_channel_or_streaming_value_is_kept(vn, home, monkeypatch, where):
    _clear(monkeypatch, *SPEECH_SETTINGS)
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "true")
    if where == "env":
        monkeypatch.setenv("VOICEMODE_CONTROL_CHANNEL_ENABLED", "false")
        monkeypatch.setenv("VOICEMODE_STREAMING_ENABLED", "true")
    else:
        _env_file(home, "VOICEMODE_CONTROL_CHANNEL_ENABLED=false\nVOICEMODE_STREAMING_ENABLED=true\n")
    assert vn.voice_mode_settings() == {}


def test_barge_turns_streaming_off_unless_the_user_set_it(vn, home, monkeypatch):
    _clear(monkeypatch, *SPEECH_SETTINGS)
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    assert "VOICEMODE_STREAMING_ENABLED" not in vn.voice_mode_settings()   # the pill alone: streaming stays
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "true")
    assert vn.voice_mode_settings()["VOICEMODE_STREAMING_ENABLED"] == "false"


def test_voice_mode_gets_the_control_channel_and_streaming_settings(vn, home, tmp_path, monkeypatch):
    _clear(monkeypatch, *SPEECH_SETTINGS, "VOICEMODE_PILL", "VOICEMODE_PTT_ENABLED")
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "true")
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    envs = {}
    world.observers.append(lambda command, job, kwargs: envs.update({world.kind_of(command): kwargs["env"]}))
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    assert vn.launch(root) == 0
    assert envs["voice-mode"]["VOICEMODE_CONTROL_CHANNEL_ENABLED"] == "true"
    assert envs["voice-mode"]["VOICEMODE_STREAMING_ENABLED"] == "false"


def test_switch_on_says_when_a_running_connector_has_no_control_channel(vn, home, tmp_path, monkeypatch, capsys):
    s = Switch(vn, home, tmp_path, monkeypatch)
    lease = s.root / "run" / "clients" / str(vn.os.getpid())
    lease.write_text(json.dumps({"runtime": str(s.runtime), "control_channel": False}))
    vn.switch(s.root, "barge", "on")
    assert "reconnect" in capsys.readouterr().out
    vn.switch(s.root, "barge", "off")
    lease.write_text(json.dumps({"runtime": str(s.runtime), "control_channel": True}))
    capsys.readouterr()
    vn.switch(s.root, "barge", "on")
    assert "reconnect" not in capsys.readouterr().out


def test_native_control_channel_needs_the_pipe_transport_in_the_native_manifest(vn):
    """FELIX point 5: the launcher may turn the channel on natively, and Windows has no
    AF_UNIX, so the native manifest must carry the named-pipe transport."""
    assert "VOICEMODE_CONTROL_CHANNEL_ENABLED" in (vn.SCRIPT.read_text(encoding="utf-8"))
    steps = json.loads((REPO / "patches" / "manifest.windows.json").read_text(encoding="utf-8"))["steps"]
    patches = {s.get("patch") for s in steps}
    copies = {s.get("copy") for s in steps}
    assert "patch_control_transport.py" in patches and "control_transport.py" in copies
    targets = next(s["targets"] for s in steps if s.get("patch") == "patch_control_transport.py")
    assert "control_socket.py" in targets


# -- fix round 1 (review of task 8) -------------------------------------------

@pytest.mark.parametrize("which", ["home", "localappdata", "ancestor"])
def test_native_root_refuses_the_profile_localappdata_and_their_ancestors(vn, home, tmp_path, monkeypatch, which):
    local = home / "AppData" / "Local"
    local.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    root = {"home": home, "localappdata": local, "ancestor": home.parent}[which]
    monkeypatch.setenv("VOICEMODE_NATIVE_ROOT", str(root))
    with pytest.raises(vn.VoiceError, match="holds your|is your"):
        vn.native_root(allow_outside=True)
    monkeypatch.setenv("VOICEMODE_NATIVE_ROOT", str(local / "voicemode-local-native"))
    assert vn.native_root() == (local / "voicemode-local-native").resolve()


def _root_with_data(path):
    (path / "runtime").mkdir(parents=True)
    (path / "active.json").write_text("{}")
    return path


@pytest.fixture
def protected(home, tmp_path, monkeypatch):
    local = home / "AppData" / "Local"
    (local / "voicemode-local").mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    return local


def test_remove_data_deletes_an_install_folder(vn, protected, capsys):
    root = _root_with_data(protected / "voicemode-local-native")
    assert vn.remove_data(root) == 0
    assert not root.exists() and (protected / "voicemode-local").is_dir()


@pytest.mark.parametrize("target", ["wsl-pill", "inside-wsl-pill", "localappdata", "profile", "felix", "inside-felix"])
def test_remove_data_never_touches_a_protected_folder_or_one_that_holds_it(vn, home, protected, monkeypatch, target):
    felix = home / ".felix"
    (felix / "voice").mkdir(parents=True)
    path = {"wsl-pill": protected / "voicemode-local",
            "inside-wsl-pill": protected / "voicemode-local" / "x",
            "localappdata": protected, "profile": home, "felix": felix, "inside-felix": felix / "voice"}[target]
    _root_with_data(path)
    with pytest.raises(vn.VoiceError, match="Refusing"):
        vn.remove_data(path)
    assert path.is_dir() and (protected / "voicemode-local").is_dir() and felix.is_dir()


def test_remove_data_refuses_a_folder_that_contains_a_protected_one(vn, home, protected, tmp_path, monkeypatch):
    # An ancestor of LOCALAPPDATA's voicemode-local, given as the root from outside the profile.
    outer = tmp_path / "outer"
    inner = outer / "voicemode-local"
    inner.mkdir(parents=True)
    _root_with_data(outer)
    monkeypatch.setenv("LOCALAPPDATA", str(outer))
    with pytest.raises(vn.VoiceError, match="Refusing"):
        vn.remove_data(outer)
    assert inner.is_dir()


def test_remove_data_refuses_a_folder_that_is_not_an_install(vn, protected):
    stranger = protected / "something"
    stranger.mkdir()
    with pytest.raises(vn.VoiceError, match="not an install"):
        vn.remove_data(stranger)
    assert stranger.is_dir()


def test_remove_data_is_not_restarted_under_the_runtime_it_deletes(vn, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(vn, "native_root", lambda: tmp_path)
    monkeypatch.setattr(vn, "restart_with_runtime_python", lambda root, args: calls.append(args) or 0)
    monkeypatch.setattr(vn, "remove_data", lambda root: 0)
    assert vn.main(["remove-data"]) == 0
    assert calls == []


def test_info_names_the_default_root(vn, home, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(home / "L"))
    vn.info(tmp_path / "root")
    data = json.loads(capsys.readouterr().out)
    assert data["default_root"] == str(home / "L" / "voicemode-local-native")


_WRITER = r'''
import importlib.util, sys
spec = importlib.util.spec_from_file_location("vn_writer", sys.argv[1])
vn = importlib.util.module_from_spec(spec); spec.loader.exec_module(vn)
from pathlib import Path
for i in range(int(sys.argv[4])):
    vn.write_setting(Path(sys.argv[2]), sys.argv[3], str(i))
'''


def test_two_concurrent_writers_keep_both_keys(vn, tmp_path):
    import subprocess
    path = tmp_path / ".voicemode" / "voicemode.env"
    path.parent.mkdir()
    path.write_text("KEEP=1\n")
    writer = tmp_path / "writer.py"
    writer.write_text(_WRITER)
    procs = [subprocess.Popen([sys.executable, str(writer), str(vn.SCRIPT), str(path), key, "150"])
             for key in ("VOICEMODE_PILL", "VOICEMODE_VOICE_BARGE")]
    assert [p.wait(120) for p in procs] == [0, 0]
    text = path.read_text()
    assert "KEEP=1\n" in text and "VOICEMODE_PILL=149\n" in text and "VOICEMODE_VOICE_BARGE=149\n" in text
    assert (path.parent / "voicemode.env.lock").exists()


def test_settings_lock_is_held_around_read_modify_write(vn, tmp_path, monkeypatch):
    held = []
    real = vn.exclusive

    @vn.contextlib.contextmanager
    def watched(path):
        with real(path):
            held.append(path)
            yield
            held.append("released")

    monkeypatch.setattr(vn, "exclusive", watched)
    path = tmp_path / "voicemode.env"
    path.write_text("VOICEMODE_TOOLS_ENABLED=converse\n")
    vn.write_setting(path, "VOICEMODE_PILL", "true")
    vn.expose_barge_tool(path)
    assert held == [tmp_path / "voicemode.env.lock", "released"] * 2
    assert "converse,voice_barge_tool" in path.read_text()


class _FakeJob:
    def assign(self, handle):
        raise OSError("access denied")


class _FakePopen:
    killed = []

    def __init__(self, command, **kwargs):
        self.pid, self._handle = 4242, 7
        self.stdin = self.stdout = self.stderr = None

    def kill(self):
        _FakePopen.killed.append(self.pid)

    def wait(self, timeout=None):
        return -9


def test_a_failed_job_assignment_kills_the_child_and_raises(vn, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(sv_winjob, "WINDOWS", True)
    monkeypatch.setattr(vn.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(sv_winjob, "_resume_threads", lambda pid: (_ for _ in ()).throw(AssertionError("resumed")))
    monkeypatch.setattr(sv_winjob, "_parent_in_job", lambda: True)
    _FakePopen.killed.clear()
    with pytest.raises(vn.VoiceError, match="Job Object"):
        vn.start_in_job(["x.exe"], _FakeJob())
    assert _FakePopen.killed == [4242]


@pytest.mark.parametrize("value,on", [("true", True), ("TRUE", True), ('"true"', True), (" True ", True),
                                      ("'true'", True), ("yes", False), ("", False)])
def test_on_parsing_matches_barge_state(vn, monkeypatch, value, on):
    monkeypatch.setattr(vn, "setting", lambda name, default=None: value if name == "VOICEMODE_PILL" else "")
    assert ("pill" in vn.optional_services()) is on
    assert vn.truthy(value) is on


# -- carried from FELIX (Task 8) ------------------------------------------------

def test_launch_stops_a_voice_server_that_ignores_the_stop_request(vn, home, tmp_path, monkeypatch):
    """FELIX 454f20d0e tests/repo/test_voicemode_setup.py
    test_launch_stops_a_voice_server_that_ignores_the_stop_request, its launch half (the
    services half is vml_supervisor's test_stop_ends_a_service_that_ignores_the_stop_request).
    A stop request reaches launch; voice-mode ignores the SIGTERM launch forwards; after
    STOP_TIMEOUT launch kills it, releases its lease, and the last connector's services stop.
    Adapted: the speech services are FakeWorld's; voice-mode is a real process."""
    import signal
    import subprocess
    import threading
    import time
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "STOP_TIMEOUT", 1)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    begin = []
    # This signals the whole test process, so it must not outlive this test. It starts once the
    # voice server is ignoring the signal.
    stop_request = threading.Timer(0.5, lambda: signal.raise_signal(signal.SIGTERM))

    def voice_mode(command, kwargs):
        child = subprocess.Popen([sys.executable, "-c",
                                  "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                  "print('ready', flush=True); time.sleep(60)"],
                                 stdout=subprocess.PIPE, text=True)
        assert child.stdout.readline().strip() == "ready"
        begin.append(time.monotonic())
        stop_request.start()
        return child

    world.replace["voice-mode"] = voice_mode
    try:
        assert vn.launch(root) == -signal.SIGKILL
    finally:
        stop_request.cancel()
        if stop_request.is_alive():
            stop_request.join()  # A timer already past its check would still send the signal.
    assert time.monotonic() - begin[0] < 15
    assert json.loads((root / "run/state.json").read_text()) == {}
    assert sorted(e for e in world.events if e.startswith("kill:")) == ["kill:stt", "kill:tts"]


def test_a_refused_breakaway_is_said_not_silent(vn, monkeypatch, capsys):
    """Task 4 ruling: the old spawn retried without breakaway and said nothing. Where the
    connector's job forbids breakaway, the child is also in that job and ends with it: said."""
    monkeypatch.setattr(sv_winjob, "WINDOWS", True)
    flags = []

    class Popen:
        def __init__(self, command, creationflags=0, **kwargs):
            flags.append(creationflags)
            if creationflags & sv_winjob.CREATE_BREAKAWAY_FROM_JOB:
                raise PermissionError("breakaway is not allowed")
            self.pid, self._handle = 4243, 8

    monkeypatch.setattr(vn.subprocess, "Popen", Popen)
    monkeypatch.setattr(sv_winjob, "_resume_threads", lambda pid: None)
    monkeypatch.setattr(sv_winjob, "_parent_in_job", lambda: True)
    job = type("Job", (), {"assign": lambda self, handle: None})()
    process = vn.start_in_job(["x.exe"], job)
    assert process.pid == 4243 and len(flags) == 2
    err = capsys.readouterr().err
    assert "breakaway" in err and "x.exe" in err


def test_the_relaunched_launcher_keeps_its_lease_marker_with_the_allow_flag(vn, tmp_path, monkeypatch):
    """A lease is alive while its launcher's command holds `voicemode_native.py launch`. The
    relaunch under the runtime's Python put --allow-root-outside-profile between the two, so
    the marker never matched and only voice-mode's own marker kept the lease (found 2026-11-13)."""
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(vn, "ALLOW_OUTSIDE", True)
    monkeypatch.setitem(sys.modules, "psutil", None)          # this Python cannot inspect
    root = tmp_path / "root"
    (root / "runtime" / "abc" / ".venv" / "Scripts").mkdir(parents=True)
    (root / "runtime" / "abc" / ".venv" / "Scripts" / "python.exe").write_text("")
    (root / "active.json").write_text(json.dumps({"runtime": "abc"}))
    seen = []
    done = type("P", (), {"pid": 9, "wait": lambda self: 0})()
    monkeypatch.setattr(sv_winjob, "Job", lambda **kw: None)
    monkeypatch.setattr(sv_winjob, "spawn", lambda command, job, **kw: seen.append(command) or (done, Result("breakaway")))
    assert vn.restart_with_runtime_python(root, ["launch"]) == 0
    line = " ".join(seen[0])
    assert "voicemode_native.py launch" in line and "--allow-root-outside-profile" in line


def _host_mode(vn, root, kind):
    """What the voice host's next look decides for a helper (its read_mode hook)."""
    from vml_supervisor import hooks as hook_calls
    profile = vn.profile_of(root)
    hooks, problems = load_hooks(profile)
    assert not problems
    return hook_calls.read_mode(hooks, profile, kind)


def test_a_switch_is_not_undone_by_the_hosts_next_look(vn, home, tmp_path, monkeypatch, capsys):
    """The connector's environment says false (it wins over voicemode.env at launch); `ptt on`
    still starts the listener, as before, and the host's next look must keep it (Windows test
    test_ptt_switch_starts_and_stops_the_listener_in_the_services_job runs exactly this)."""
    s = Switch(vn, home, tmp_path, monkeypatch)
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "false")
    monkeypatch.setenv("VOICEMODE_NATIVE_ENV_SETTINGS", "VOICEMODE_PTT_ENABLED")
    assert _host_mode(vn, s.root, "ptt") == ("off", None)
    assert vn.switch(s.root, "ptt", "on") == 0
    assert "started (process" in capsys.readouterr().out
    assert _host_mode(vn, s.root, "ptt") == ("true", None)
    vn.switch(s.root, "ptt", "off")
    assert _host_mode(vn, s.root, "ptt") == ("off", None)


def test_launch_decides_the_modes_again_from_its_settings(vn, home, tmp_path, monkeypatch):
    """An earlier switch's decision does not outlive the next launch: launch reads its settings,
    the environment first, as it always did."""
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    (root / "run").mkdir(parents=True)
    (root / "run" / "modes.json").write_text(json.dumps({"ptt": "off", "barge": "off"}))
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    assert vn.launch(root) == 0
    assert "spawn:ptt" in world.events and "spawn:barge" not in world.events


def test_setup_prunes_nothing_when_it_cannot_check_the_leases(vn, tmp_path, monkeypatch, capsys):
    """Setup runs under the user's Python, which may lack psutil. Before Task 8 a lease lookup
    there raised; through the package every lease would look dead and be deleted, and the
    runtime a running connector uses could go. Nothing is pruned, and that is said."""
    root = tmp_path / "root"
    for name in ("active", "leased", "old"):
        (root / "runtime" / name / ".venv").mkdir(parents=True)
    clients = root / "run" / "clients"
    clients.mkdir(parents=True)
    (clients / "50").write_text(json.dumps({"runtime": str(root / "runtime" / "leased")}))
    monkeypatch.setattr(sv_procs, "require_psutil", lambda: Result("psutil_missing", "no psutil"))
    _fake_commands(monkeypatch, vn, lambda pid: None)   # what a lookup gives without psutil
    assert vn.prune_runtimes(root, "active") == []
    assert sorted(p.name for p in (root / "runtime").iterdir()) == ["active", "leased", "old"]
    assert (clients / "50").exists()
    assert "kept" in capsys.readouterr().err
    (clients / "50").unlink()                           # nothing to look up: it prunes as before
    assert sorted(vn.prune_runtimes(root, "active")) == ["leased", "old"]


def test_a_failed_launch_never_leaves_a_voice_mode_that_ignores_sigterm(vn, home, tmp_path, monkeypatch):
    """launch's own cleanup on POSIX: SIGTERM, and after STOP_TIMEOUT a kill (before Task 8 a
    voice-mode ignoring SIGTERM was left running when launch failed after starting it)."""
    import subprocess
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "WINDOWS", False)
    monkeypatch.setattr(vn, "STOP_TIMEOUT", 1)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    started = []

    def voice_mode(command, kwargs):
        child = subprocess.Popen([sys.executable, "-c",
                                  "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                  "print('ready', flush=True); time.sleep(60)"],
                                 stdout=subprocess.PIPE, text=True)
        assert child.stdout.readline().strip() == "ready"
        started.append(child)
        return child

    world.replace["voice-mode"] = voice_mode
    real = sv_state.atomic_json

    def lease_write(path, value):
        if isinstance(value, dict) and "child" in value:
            raise OSError("disk full")
        return real(path, value)

    monkeypatch.setattr(sv_state, "atomic_json", lease_write)
    with pytest.raises(OSError, match="disk full"):
        vn.launch(root)
    assert started and started[0].poll() == -9


def test_the_launcher_compiles_without_warnings():
    """Every MCP start compiles it: a SyntaxWarning (an invalid escape such as run\\m in a
    docstring) lands on the connector's stderr each time (seen in the Windows run, 2026-11-13)."""
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        compile(SCRIPT.read_text(encoding="utf-8"), str(SCRIPT), "exec")


def test_every_launcher_name_the_windows_only_tests_use_exists(vn):
    """The *_windows.py tests run only on Windows; a name they use from the launcher that is
    gone fails there and nowhere else (Task 8 deleted background_options and kill_tree, and
    test_pill_windows_native_windows.py failed 10 times on the laptop, 2026-11-13)."""
    used = set()
    for path in sorted((REPO / "tests").glob("*_windows.py")):
        used |= {(path.name, name) for name in re.findall(r"\bvn\.([A-Za-z_]\w*)", path.read_text(encoding="utf-8"))}
    assert used   # the check sees something
    assert [(f, name) for f, name in sorted(used) if not hasattr(vn, name)] == []


def test_the_relaunched_launcher_starts_in_the_install_folder(vn, tmp_path, monkeypatch):
    """Not the client's folder (Windows searches the current folder first, and it may be a
    customer's repo): every child of the relaunched launcher would inherit it."""
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setitem(sys.modules, "psutil", None)
    root = tmp_path / "root"
    (root / "runtime" / "abc" / ".venv" / "Scripts").mkdir(parents=True)
    (root / "runtime" / "abc" / ".venv" / "Scripts" / "python.exe").write_text("")
    (root / "active.json").write_text(json.dumps({"runtime": "abc"}))
    client = tmp_path / "client"
    client.mkdir()
    monkeypatch.chdir(client)
    seen = []
    done = type("P", (), {"pid": 9, "wait": lambda self: 0})()
    monkeypatch.setattr(sv_winjob, "Job", lambda **kw: None)
    monkeypatch.setattr(sv_winjob, "spawn", lambda command, job, **kw: seen.append(kw) or (done, Result("breakaway")))
    monkeypatch.delenv("VOICEMODE_CLIENT_FOLDER", raising=False)
    assert vn.restart_with_runtime_python(root, ["launch"]) == 0
    assert seen[0].get("cwd") == str(root)
    # The session label still gets the client's folder: launch reads it from here.
    assert seen[0]["env"]["VOICEMODE_CLIENT_FOLDER"] == str(client)


def test_launch_labels_with_the_client_folder_its_relauncher_passed(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    monkeypatch.chdir(root)                                   # as relaunched: the install folder
    monkeypatch.setenv("VOICEMODE_CLIENT_FOLDER", str(tmp_path / "work" / "my-project"))
    envs = {}
    world.observers.append(lambda command, job, kwargs: envs.update({world.kind_of(command): kwargs["env"]}))
    assert vn.launch(root) == 0
    assert envs["voice-mode"]["VOICEMODE_CLIENT_FOLDER"] == str(tmp_path / "work" / "my-project")


def test_a_stale_client_folder_in_the_environment_does_not_beat_the_real_cwd(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    client = tmp_path / "work" / "real-project"
    client.mkdir(parents=True)
    monkeypatch.chdir(client)                                 # a direct launch, not a relaunch
    monkeypatch.setenv("VOICEMODE_CLIENT_FOLDER", str(tmp_path / "old" / "stale-project"))
    envs = {}
    world.observers.append(lambda command, job, kwargs: envs.update({world.kind_of(command): kwargs["env"]}))
    assert vn.launch(root) == 0
    assert envs["voice-mode"]["VOICEMODE_CLIENT_FOLDER"] == str(client)


def test_a_relaunch_replaces_a_stale_client_folder_with_its_own_cwd(vn, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setitem(sys.modules, "psutil", None)
    root = tmp_path / "root"
    (root / "runtime" / "abc" / ".venv" / "Scripts").mkdir(parents=True)
    (root / "runtime" / "abc" / ".venv" / "Scripts" / "python.exe").write_text("")
    (root / "active.json").write_text(json.dumps({"runtime": "abc"}))
    client = tmp_path / "client"
    client.mkdir()
    monkeypatch.chdir(client)
    seen = []
    done = type("P", (), {"pid": 9, "wait": lambda self: 0})()
    monkeypatch.setattr(sv_winjob, "Job", lambda **kw: None)
    monkeypatch.setattr(sv_winjob, "spawn", lambda command, job, **kw: seen.append(kw) or (done, Result("breakaway")))
    monkeypatch.setenv("VOICEMODE_CLIENT_FOLDER", str(tmp_path / "old" / "stale-project"))
    assert vn.restart_with_runtime_python(root, ["launch"]) == 0
    assert seen[0]["env"]["VOICEMODE_CLIENT_FOLDER"] == str(client)


def test_a_launch_only_turns_a_helper_on(vn, home, tmp_path, monkeypatch, capsys):
    """Launches are a union, as before Task 8: a connector whose settings do not want the
    listener must not turn off another connector's. Only an explicit switch turns it off."""
    s = Switch(vn, home, tmp_path, monkeypatch)
    monkeypatch.delenv("VOICEMODE_PTT_ENABLED", raising=False)
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    vn.ensure_speech(vn.profile_of(s.root, s.runtime))            # connector A wants it
    assert _host_mode(vn, s.root, "ptt") == ("true", None)
    monkeypatch.delenv("VOICEMODE_PTT_ENABLED")
    vn.ensure_speech(vn.profile_of(s.root, s.runtime))            # connector B does not say
    assert _host_mode(vn, s.root, "ptt") == ("true", None)
    assert s.state()["ptt"]["mode"] == "true"
    vn.switch(s.root, "ptt", "off")                               # the user does
    assert _host_mode(vn, s.root, "ptt") == ("off", None)


# ----- final review I8 / M2: the launcher's host backstop says each thing once ------------------


def test_the_host_backstop_says_each_problem_once_per_launch(vn, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(vn.profile_values, "_SAID", set())
    root = tmp_path / "root"
    (root / "run").mkdir(parents=True)
    profile = vn.profile_values.personal_profile(root, root / "runtime" / "x")
    limit = Result("host_restart_limit", "the host was started 3 times in 300 s; not started again", {"starts": 3})
    monkeypatch.setattr(vn.sv_host, "check_host", lambda p: [limit])
    said = set()
    for look in range(3):
        if look == 1:
            (root / "run" / "helpers.json").write_text(json.dumps({"ptt": {
                "state": "failed", "code": "helper_restart_limit_reached",
                "detail": "ptt: ptt stopped 3 times in 300 s; not started again"}}))
        vn.host_backstop(profile, said)
    assert capsys.readouterr().err.splitlines() == [
        "voicemode-local: host_restart_limit: the host was started 3 times in 300 s; not started again",
        "voicemode-local: helper_restart_limit_reached: ptt: ptt stopped 3 times in 300 s; not started again"]


# ----- final review M5: the same launches through the package's Windows path (the host) -----------


@pytest.mark.parametrize("enabled", [[], ["ptt"], ["barge"]])
def test_start_order_through_the_host(vn, home, tmp_path, monkeypatch, enabled):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root, host=True)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    for kind in enabled:
        monkeypatch.setenv(_SETTING_OF[kind], "true")
    assert vn.launch(root) == 0
    assert "NO-LEASE" not in world.events          # the lease exists before the host starts anything
    events = _non_events(world.events)
    assert events[0] == "host" and "watchdog" not in events   # the host, not a watchdog
    assert sorted(e for e in events if e.startswith("spawn:")) == sorted(
        ["spawn:tts", "spawn:stt", "spawn:voice-mode"] + [f"spawn:{k}" for k in enabled])
    at = events.index
    assert at("spawn:tts") < at("spawn:stt") < at("ready:tts") < at("ready:stt") < at("spawn:voice-mode")
    for kind in enabled:   # the host starts the helpers, before the connector's voice-mode
        assert at("spawn:stt") < at(f"spawn:{kind}") < at("spawn:voice-mode")
    stops = [e for e in world.events if e.startswith("kill:")]
    assert sorted(stops) == sorted(["kill:tts", "kill:stt"] + [f"kill:{k}" for k in enabled])
    assert (root / "run" / "host.pid").read_text() == str(world.host_pid)


def test_services_are_reused_through_the_host(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root, host=True)
    runtime = _fake_runtime(vn, root)
    first = _ensure(vn, root, runtime)
    world.events.clear()
    second = _ensure(vn, root, runtime)
    assert first == second
    assert not [e for e in world.events if e.startswith("spawn:") or e == "host"]   # the host still runs


def test_a_port_the_host_cannot_get_fails_the_launch_at_once(vn, home, tmp_path, monkeypatch):
    """Final review I1 through the launcher: the host's no_free_port reaches the connector at once,
    worded as on POSIX, instead of a 60 s wait and a log that does not exist."""
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root, host=True)
    _set_port_free(vn, monkeypatch, lambda p: False)
    monkeypatch.setattr(sv_services.time, "sleep", lambda s: pytest.fail("the connector waited"))
    with pytest.raises(vn.VoiceError, match="No free local port"):
        _ensure(vn, root, _fake_runtime(vn, root))
    assert world.events.count("host") == 1 and not [e for e in world.events if e.startswith("spawn:")]


def test_a_stop_keeps_the_host_from_starting_again(vn, home, tmp_path, monkeypatch, capsys):
    """Final review I3 through the launcher: after `stop`, a running connector's backstop starts no
    host (said once), so the stop's message is true."""
    monkeypatch.setattr(vn.profile_values, "_SAID", set())
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root, host=True)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "active_runtime", lambda root: runtime)
    _ensure(vn, root, runtime)
    vn.stop(root)
    assert "voice connector(s) still running will have no speech until they restart" in capsys.readouterr().out
    world.events.clear()
    said = set()
    profile = vn.profile_of(root, runtime)
    for _ in range(3):
        vn.host_backstop(profile, said)
    assert "host" not in world.events
    assert capsys.readouterr().err.count("host_kept_stopped") == 1


# -- speech recognition on an NVIDIA GPU: the pinned whisper.cpp CUDA build ----------------
# VOICEMODE_WHISPER_GPU = auto (default) | on | off. auto asks vml_supervisor.gpu; the choice goes
# into the runtime digest, so changing it makes setup build a new runtime; setup checks that the
# CUDA server really loads its model on the GPU; a failure says so, with the next step.

_GPU = "NVIDIA GeForce RTX 4080 Laptop GPU"


def _fake_gpu(vn, monkeypatch, status):
    """vml_supervisor.gpu.probe answering status (a summary dict). Returns the calls made."""
    calls = []

    def probe():
        calls.append(1)
        return vn.sv_gpu.Result(status["reason"], status["detail"],
                                {"gpu": status["gpu"], "driver": status["driver"]})

    monkeypatch.setattr(vn.sv_gpu, "probe", probe)
    return calls


def test_whisper_cuda_is_pinned_like_the_cpu_zip(vn):
    data = json.loads((REPO / "scripts" / "windows" / "dependencies.json").read_text(encoding="utf-8"))
    cpu, cuda = data["whisper"], data["whisper_cuda"]
    assert set(cuda) == set(cpu) == {"path", "url", "size", "sha256"}
    assert cuda == {
        "path": "whisper-bin-win-cuda-12.4.0-x64.zip",
        "url": "https://github.com/ggml-org/whisper.cpp/releases/download/b5454/whisper-bin-win-cuda-12.4.0-x64.zip",
        "size": 684913404,
        "sha256": "afef0b881c500958921c3f5523b50e59ee2ec9b6f5cbd25b324c51ed308a957a"}
    # The same release as the CPU zip: one whisper.cpp version, two builds.
    assert cpu["url"].rsplit("/", 2)[-2] == cuda["url"].rsplit("/", 2)[-2] == "b5454"
    assert "whisper_cuda" in data["_provenance"]


def test_detection_is_the_shared_module():
    """One detection: setup asks vml_supervisor.gpu, the module FELIX vendors, and has none of its own."""
    vn = _load(SCRIPT, "voicemode_native_shared_gpu")
    from vml_supervisor import gpu
    assert vn.sv_gpu.probe is gpu.probe
    assert not hasattr(vn, "nvidia_gpus")
    assert "nvidia-smi -L" not in SCRIPT.read_text(encoding="utf-8")


def test_gpu_status_is_the_modules_summary(vn_gpu, monkeypatch):
    _fake_gpu(vn_gpu, monkeypatch, _status("ok", f"{_GPU}, driver 566.14", _GPU, "566.14"))
    assert vn_gpu.gpu_status() == _status("ok", f"{_GPU}, driver 566.14", _GPU, "566.14")


def test_no_nvidia_smi_means_the_cpu_build(vn_gpu, monkeypatch):
    _fake_gpu(vn_gpu, monkeypatch, _status("no_nvidia_smi", "nvidia-smi is not on PATH"))
    choice = vn_gpu.whisper_choice()
    assert choice["build"] == "cpu" and choice["setting"] == "auto"
    assert "no_nvidia_smi" in choice["reason"] and "nvidia-smi is not on PATH" in choice["reason"]


def test_a_usable_gpu_means_the_cuda_build(vn_gpu, monkeypatch):
    _fake_gpu(vn_gpu, monkeypatch, _status("ok", f"{_GPU}, driver 566.14", _GPU, "566.14"))
    choice = vn_gpu.whisper_choice()
    assert choice["build"] == "cuda" and choice["setting"] == "auto"
    assert _GPU in choice["reason"]


@pytest.mark.parametrize("reason,detail", [
    ("no_gpu_listed", "nvidia-smi lists no GPU"),
    ("nvidia_smi_failed", "nvidia-smi exited 9"),
    ("nvidia_smi_timeout", "nvidia-smi did not answer in 5 s"),
    ("driver_too_old", "driver 470.82 is older than 525, which the CUDA 12.4 build needs"),
])
def test_no_usable_gpu_means_the_cpu_build_and_says_why(vn_gpu, monkeypatch, reason, detail):
    _fake_gpu(vn_gpu, monkeypatch, _status(reason, detail))
    choice = vn_gpu.whisper_choice()
    assert choice["build"] == "cpu"
    assert reason in choice["reason"] and detail in choice["reason"]


@pytest.mark.parametrize("where", ["env", "file"])
@pytest.mark.parametrize("value,build", [("on", "cuda"), ("off", "cpu"), (" OFF ", "cpu"), ('"on"', "cuda")])
def test_the_setting_overrides_detection(vn_gpu, home, monkeypatch, where, value, build):
    calls = _fake_gpu(vn_gpu, monkeypatch,  # detection would say the opposite
                      _status("no_nvidia_smi") if build == "cuda" else _status("ok", "", _GPU, "566.14"))
    if where == "env":
        monkeypatch.setenv("VOICEMODE_WHISPER_GPU", value)
    else:
        _env_file(home, f"VOICEMODE_WHISPER_GPU={value}\n")
    choice = vn_gpu.whisper_choice()
    assert choice["build"] == build
    assert choice["setting"] == value.strip().strip('"').lower()
    assert "VOICEMODE_WHISPER_GPU" in choice["reason"]
    assert not calls  # an override asks nvidia-smi nothing


def test_an_unknown_setting_is_an_error_not_a_guess(vn_gpu, monkeypatch):
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "cuda")
    with pytest.raises(vn_gpu.VoiceError, match="VOICEMODE_WHISPER_GPU") as raised:
        vn_gpu.whisper_choice()
    assert "auto, on or off" in raised.value.next_step


# -- setup asks about the GPU (Robert 2026-11-17: "offer GPU if NVIDIA is available - the user
# can decide"): interactive, a usable GPU, VOICEMODE_WHISPER_GPU unset or auto. The answer is
# written to voicemode.env, so the launch computes the same runtime as setup did.

GPU_QUESTION = "Use the NVIDIA GPU for speech recognition? (about 2 GB more) [Y/n] "


def _offer(vn, monkeypatch, answers, *, status=None, interactive=True):
    """offer_gpu with answers typed in turn (EOFError when they run out). Returns the prompts."""
    _fake_gpu(vn, monkeypatch, status or _status("ok", f"{_GPU}, driver 566.14", _GPU, "566.14"))
    prompts, queue = [], list(answers)

    def ask(prompt):
        prompts.append(prompt)
        if not queue:
            raise EOFError
        return queue.pop(0)

    vn.offer_gpu(ask=ask, interactive=interactive)
    return prompts


def _env_text(home):
    path = home / ".voicemode" / "voicemode.env"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.mark.parametrize("answer,value", [("", "on"), ("y", "on"), (" Yes ", "on"), ("n", "off"), ("NO", "off")])
def test_setup_asks_about_the_gpu_and_records_the_answer(vn_gpu, home, monkeypatch, capsys, answer, value):
    prompts = _offer(vn_gpu, monkeypatch, [answer])
    assert prompts == [GPU_QUESTION]
    assert f"VOICEMODE_WHISPER_GPU={value}" in _env_text(home)
    assert vn_gpu.whisper_choice()["build"] == ("cuda" if value == "on" else "cpu")
    assert _GPU in capsys.readouterr().err


def test_an_unclear_answer_asks_again(vn_gpu, home, monkeypatch):
    prompts = _offer(vn_gpu, monkeypatch, ["maybe", "n"])
    assert prompts == [GPU_QUESTION, GPU_QUESTION]
    assert "VOICEMODE_WHISPER_GPU=off" in _env_text(home)


def test_no_answer_at_all_keeps_auto(vn_gpu, home, monkeypatch):
    _offer(vn_gpu, monkeypatch, [])
    assert "VOICEMODE_WHISPER_GPU" not in _env_text(home)


def test_an_auto_in_voicemode_env_is_asked_and_replaced(vn_gpu, home, monkeypatch):
    _env_file(home, "VOICEMODE_WHISPER_GPU=auto\n")
    assert _offer(vn_gpu, monkeypatch, ["n"]) == [GPU_QUESTION]
    assert _env_text(home) == "VOICEMODE_WHISPER_GPU=off\n"


def test_not_interactive_asks_nothing_and_keeps_auto(vn_gpu, home, monkeypatch):
    assert _offer(vn_gpu, monkeypatch, ["n"], interactive=False) == []
    assert _env_text(home) == ""


def test_interactive_by_default_means_a_console_on_stdin(vn_gpu, home, monkeypatch):
    monkeypatch.setattr(vn_gpu.sys.stdin, "isatty", lambda: False, raising=False)
    assert _offer(vn_gpu, monkeypatch, ["n"], interactive=None) == []


def test_no_usable_gpu_asks_nothing(vn_gpu, home, monkeypatch):
    assert _offer(vn_gpu, monkeypatch, ["y"], status=_status("driver_too_old", "driver 470 is older")) == []
    assert _env_text(home) == ""


@pytest.mark.parametrize("where,value", [("file", "on"), ("file", "off"), ("env", "off"), ("env", "auto")])
def test_a_decided_setting_is_never_asked(vn_gpu, home, monkeypatch, where, value):
    """on/off anywhere, and auto in the environment (which voicemode.env cannot override)."""
    if where == "env":
        monkeypatch.setenv("VOICEMODE_WHISPER_GPU", value)
    else:
        _env_file(home, f"VOICEMODE_WHISPER_GPU={value}\n")
    before = _env_text(home)
    assert _offer(vn_gpu, monkeypatch, ["n"]) == []
    assert _env_text(home) == before


def test_main_setup_offers_the_gpu_first(vn, home, monkeypatch):
    order = []
    monkeypatch.setattr(vn, "offer_gpu", lambda **kwargs: order.append("offer"))
    monkeypatch.setattr(vn, "setup", lambda root: order.append("setup"))
    monkeypatch.setattr(vn, "WINDOWS", False)
    assert vn.main(["setup"]) == 0
    assert order == ["offer", "setup"]


def test_setup_no_questions_asks_nothing(vn, home, monkeypatch):
    """install.ps1 run non-interactively passes --no-questions: auto stays, nothing waits."""
    seen = []
    monkeypatch.setattr(vn, "offer_gpu", lambda **kwargs: seen.append(kwargs))
    monkeypatch.setattr(vn, "setup", lambda root: None)
    monkeypatch.setattr(vn, "WINDOWS", False)
    assert vn.main(["setup", "--no-questions"]) == 0
    assert seen == [{"interactive": False}]


def test_the_runtime_digest_covers_the_whisper_build(vn, monkeypatch):
    cpu = {"build": "cpu", "setting": "auto", "reason": "r"}
    cuda = {"build": "cuda", "setting": "auto", "reason": "r"}
    assert vn.manifest(cpu)[1] != vn.manifest(cuda)[1]
    # The reason and the setting are not inputs: auto and on with a GPU are the same runtime.
    assert vn.manifest(cuda)[1] == vn.manifest({**cuda, "setting": "on", "reason": "other"})[1]
    # Without a choice given, manifest() decides it as setup does.
    monkeypatch.setattr(vn, "whisper_choice", lambda: cuda)
    assert vn.manifest()[1] == vn.manifest(cuda)[1]


def _zip_with(path, names):
    import zipfile
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as bundle:
        for name in names:
            bundle.writestr(f"Release/{name}", name)


@pytest.mark.parametrize("build,key", [("cpu", "whisper"), ("cuda", "whisper_cuda")])
def test_install_whisper_unpacks_the_chosen_zip(vn, tmp_path, monkeypatch, build, key):
    data = json.loads((REPO / "scripts" / "windows" / "dependencies.json").read_text(encoding="utf-8"))
    fetched = []

    def download(item, target):
        fetched.append(item)
        _zip_with(target, ["whisper-server.exe", "ggml-base.dll", "whisper-cli.exe",
                           *(["ggml-cuda.dll", "cublas64_12.dll"] if build == "cuda" else [])])

    monkeypatch.setattr(vn, "download", download)
    root, runtime = tmp_path / "root", tmp_path / "root" / "runtime" / "abc"
    vn.install_whisper(data, root, runtime, build)
    assert fetched == [data[key]]
    names = sorted(p.name for p in (runtime / "services" / "whisper").iterdir())
    assert names == sorted(["whisper-server.exe", "ggml-base.dll",
                            *(["ggml-cuda.dll", "cublas64_12.dll"] if build == "cuda" else [])])


def _setup_world(vn, monkeypatch, gpu_check=None):
    """setup with every outside step faked: uv, apply, the checks, the downloads. Records the
    whisper build installed and every GPU check."""
    seen = {"installed": [], "checked": []}
    monkeypatch.setattr(vn, "check_machine", lambda: None)
    monkeypatch.setattr(vn, "MAX_ESPEAK_PATH", 10_000)  # pytest's tmp paths are long
    monkeypatch.setattr(vn, "LONGEST_RUNTIME_FILE", 0)
    def download(item, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")

    monkeypatch.setattr(vn, "download", download)
    monkeypatch.setattr(vn, "run", lambda args, **kwargs: None)
    monkeypatch.setattr(vn, "link_model", lambda destination, source: destination.write_bytes(b""))
    monkeypatch.setenv("VOICEMODE_UV", "uv")

    def install(data, root, runtime, build="cpu"):
        seen["installed"].append(build)
        # What uv would have made, so a later setup finds the runtime complete.
        for name in [*vn.REQUIRED_FILES, vn.whisper_program(runtime).relative_to(runtime)]:
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            (runtime / name).write_bytes(b"")

    def check(runtime):
        seen["checked"].append(runtime)
        if gpu_check is not None:
            return gpu_check(runtime)
        return "whisper_backend_init_gpu: using CUDA0 backend"

    monkeypatch.setattr(vn, "install_whisper", install)
    monkeypatch.setattr(vn, "check_whisper_gpu", check)
    return seen


@pytest.mark.parametrize("value,build", [("off", "cpu"), ("on", "cuda")])
def test_setup_installs_records_and_says_the_chosen_build(vn, home, tmp_path, monkeypatch, capsys, value, build):
    root = tmp_path / "root"
    seen = _setup_world(vn, monkeypatch)
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", value)
    runtime = vn.setup(root)
    assert seen["installed"] == [build]
    assert seen["checked"] == ([runtime] if build == "cuda" else [])
    record = json.loads((runtime / ".complete.json").read_text())["whisper"]
    assert record["build"] == build and record["setting"] == value
    assert "VOICEMODE_WHISPER_GPU" in record["reason"]
    if build == "cuda":
        assert record["gpu_check"] == "whisper_backend_init_gpu: using CUDA0 backend"
    out = capsys.readouterr().out
    assert f"Speech recognition: whisper.cpp {'CUDA' if build == 'cuda' else 'CPU'} build" in out
    assert record["reason"] in out


def test_changing_the_setting_makes_setup_build_a_new_runtime(vn, home, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    seen = _setup_world(vn, monkeypatch)
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "off")
    first = vn.setup(root)
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "on")
    second = vn.setup(root)
    assert seen["installed"] == ["cpu", "cuda"] and first != second
    assert json.loads((root / "active.json").read_text())["runtime"] == second.name
    assert not first.exists()  # the CPU runtime was pruned
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "auto")
    monkeypatch.setattr(vn, "gpu_status", lambda: _status("ok", "listed", "NVIDIA GeForce RTX 4080 Laptop GPU",
                                                          "566.14"))
    assert vn.setup(root) == second  # auto with a GPU is the same CUDA runtime: nothing rebuilt
    assert seen["installed"] == ["cpu", "cuda"]
    assert "Already installed" in capsys.readouterr().out


def test_a_failed_gpu_check_fails_setup_with_the_next_step_and_keeps_the_old_runtime(
        vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"

    def broken(runtime):
        raise vn.VoiceError("whisper_gpu_failed: whisper-server loaded the model on the CPU "
                            "(whisper_backend_init_gpu: no GPU found)",
                            vn.WHISPER_GPU_OFF_STEP)

    _setup_world(vn, monkeypatch)
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "off")
    old = vn.setup(root)
    _setup_world(vn, monkeypatch, gpu_check=broken)
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "on")
    with pytest.raises(vn.VoiceError, match="whisper_gpu_failed") as raised:
        vn.setup(root)
    assert "VOICEMODE_WHISPER_GPU=off" in raised.value.next_step and "setup" in raised.value.next_step
    assert json.loads((root / "active.json").read_text())["runtime"] == old.name
    assert sorted(p.name for p in (root / "runtime").iterdir()) == [old.name]


_FAKE_WHISPER = r'''
import os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
args = sys.argv[1:]
port = int(args[args.index("--port") + 1])
assert args[args.index("--host") + 1] == "127.0.0.1"
sys.stderr.write(os.environ.get("FAKE_LINES", "") + "\n")
sys.stderr.flush()
if os.environ.get("FAKE_EXIT"):
    sys.exit(int(os.environ["FAKE_EXIT"]))
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')
    def log_message(self, *a):
        pass
HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


@pytest.fixture
def fake_whisper(vn, tmp_path, monkeypatch):
    """check_whisper_gpu against a real process: a Python stand-in for whisper-server that writes
    FAKE_LINES to stderr, then answers /health (or exits with FAKE_EXIT)."""
    script = tmp_path / "fake-whisper-server.py"
    script.write_text(_FAKE_WHISPER)
    runtime = tmp_path / "runtime" / "abc"
    (runtime / "models" / "whisper").mkdir(parents=True)
    monkeypatch.setattr(vn, "whisper_check_command",
                        lambda runtime, port: [sys.executable, str(script), "--host", "127.0.0.1",
                                               "--port", str(port)])
    started = []
    real_popen = vn.subprocess.Popen

    def popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(vn.subprocess, "Popen", popen)
    yield runtime, started
    for process in started:
        assert process.poll() is not None, "check_whisper_gpu left its server running"


def test_the_gpu_check_passes_when_the_server_loads_on_cuda(vn, fake_whisper, monkeypatch):
    runtime, started = fake_whisper
    monkeypatch.setenv("FAKE_LINES", "ggml_cuda_init: found 1 CUDA devices:\n"
                                     "whisper_backend_init_gpu: using CUDA0 backend")
    line = vn.check_whisper_gpu(runtime)
    assert "using CUDA0 backend" in line
    assert len(started) == 1
    assert sorted(p.name for p in runtime.rglob("*") if p.is_file()) == []  # its log is not left behind


def test_the_gpu_check_fails_when_the_server_falls_back_to_the_cpu(vn, fake_whisper, monkeypatch):
    runtime, _ = fake_whisper
    monkeypatch.setenv("FAKE_LINES", "whisper_backend_init_gpu: no GPU found")
    with pytest.raises(vn.VoiceError, match="whisper_gpu_failed") as raised:
        vn.check_whisper_gpu(runtime)
    assert "no GPU found" in str(raised.value)
    assert raised.value.next_step == vn.WHISPER_GPU_OFF_STEP


def test_the_gpu_check_fails_when_the_server_names_no_backend(vn, fake_whisper, monkeypatch):
    runtime, _ = fake_whisper
    monkeypatch.setenv("FAKE_LINES", "ggml_cuda_init: found 1 CUDA devices:")
    with pytest.raises(vn.VoiceError, match="whisper_gpu_failed: .*did not say what it runs on"):
        vn.check_whisper_gpu(runtime)


@pytest.mark.parametrize("entry,log", [
    ({"log": "x/output/piper-1.log"}, "x/output/piper-1.log"),
    ({"failed": "service_start_failed", "data": {"log": "x/output/piper-2.log"}}, "x/output/piper-2.log"),
    ({"failed": "no_free_port", "data": None}, None), (None, None)])
def test_the_output_file_of_a_service_that_did_not_start_is_found(vn, entry, log):
    assert vn.recorded_log(entry) == log


def test_status_says_where_the_running_speech_programs_run(vn, tmp_path, monkeypatch):
    log = tmp_path / "output" / "stt-20261203-100000-000000.log"
    log.parent.mkdir()
    log.write_text("whisper_backend_init_gpu: no GPU found\n")
    monkeypatch.setattr(vn.sv_devices, "speech_device",
                        lambda port: vn.sv_devices.Device("unknown", None, f"nobody on {port}"))
    assert vn.device_lines({"stt": {"log": str(log), "port": 1}, "tts": {"port": 2}}) == [
        "Speech recognition runs on: the processor (whisper_backend_init_gpu: no GPU found).",
        "Speech runs on: unknown (nobody on 2)."]
    assert vn.device_lines({}) == []


def test_the_gpu_check_fails_when_the_server_exits(vn, fake_whisper, monkeypatch):
    runtime, _ = fake_whisper
    monkeypatch.setenv("FAKE_LINES", "ggml_cuda_init: failed to initialize CUDA: no CUDA-capable device")
    monkeypatch.setenv("FAKE_EXIT", "3")
    with pytest.raises(vn.VoiceError, match="whisper_gpu_failed: whisper-server exited with 3") as raised:
        vn.check_whisper_gpu(runtime)
    assert "no CUDA-capable device" in str(raised.value)


def test_the_gpu_check_fails_when_the_server_never_answers(vn, fake_whisper, monkeypatch):
    runtime, started = fake_whisper
    monkeypatch.setattr(vn, "WHISPER_CHECK_TIMEOUT", 1.5)
    monkeypatch.setattr(vn, "whisper_check_command",
                        lambda runtime, port: [sys.executable, "-c", "import time; time.sleep(60)"])
    with pytest.raises(vn.VoiceError, match="whisper_gpu_failed: .*did not answer"):
        vn.check_whisper_gpu(runtime)
    assert started and started[0].poll() is not None


def test_the_gpu_check_runs_the_real_server_command_on_loopback(vn, tmp_path):
    runtime = tmp_path / "runtime" / "abc"
    command = vn.whisper_check_command(runtime, 23456)
    assert command[0] == str(vn.whisper_program(runtime))
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[command.index("--port") + 1] == "23456"
    assert command[command.index("-m") + 1] == str(runtime / "models/whisper/ggml-base.bin")
    assert "--no-gpu" not in command and "-ng" not in command


def _service_failed(kind="stt", code="service_exited"):
    return [Result(code, f"{kind} exited with 1; see C:/x/{kind}.log",
                   {"service": kind, "code": 1, "log": f"C:/x/{kind}.log"})]


def test_a_cuda_stt_that_fails_to_start_says_whisper_gpu_failed_and_the_next_step(vn, tmp_path):
    runtime = tmp_path / "runtime" / "abc"
    runtime.mkdir(parents=True)
    vn.atomic_json(runtime / ".complete.json", {"manifest": "m", "layout": vn.LAYOUT,
                                                "whisper": {"build": "cuda", "setting": "auto", "reason": "r"}})
    error = vn.failure(_service_failed(), runtime)
    assert "whisper_gpu_failed" in str(error)
    assert "C:/x/stt.log" in str(error)
    assert error.next_step == vn.WHISPER_GPU_OFF_STEP
    # TTS failing on a CUDA runtime, and STT failing on a CPU runtime, are not a GPU matter.
    assert "whisper_gpu_failed" not in str(vn.failure(_service_failed("tts"), runtime))
    vn.atomic_json(runtime / ".complete.json", {"manifest": "m", "layout": vn.LAYOUT,
                                                "whisper": {"build": "cpu", "setting": "off", "reason": "r"}})
    assert "whisper_gpu_failed" not in str(vn.failure(_service_failed(), runtime))
    assert vn.WHISPER_GPU_OFF_STEP == ("Set VOICEMODE_WHISPER_GPU=off (in the environment or "
                                       "~/.voicemode/voicemode.env) and run setup again, then restart "
                                       "the voice connector.")


def test_status_says_which_whisper_build_runs(vn, home, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    _setup_world(vn, monkeypatch)
    monkeypatch.setenv("VOICEMODE_WHISPER_GPU", "on")
    runtime = vn.setup(root)
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    capsys.readouterr()
    assert vn.status(root) == 0
    assert "Speech recognition: whisper.cpp CUDA build (VOICEMODE_WHISPER_GPU=on)" in capsys.readouterr().out


# -- Piper TTS on native Windows (2026-11-29) ---------------------------------------
# VOICEMODE_NATIVE_PIPER: on unless it says false. A runtime set up with Piper records it in
# .complete.json; only such a runtime, with the setting on, runs the Piper service.

PIPER_MODELS = {"models/piper/de_DE-thorsten-high.onnx", "models/piper/de_DE-thorsten-high.onnx.json",
                "models/piper/de_DE-eva_k-x_low.onnx", "models/piper/de_DE-eva_k-x_low.onnx.json"}


def _piper_runtime(vn, root, piper=True):
    runtime = _fake_runtime(vn, root)
    vn.atomic_json(runtime / ".complete.json", {"piper": piper})
    return runtime


@pytest.mark.parametrize("where,value,on", [
    (None, None, True), ("env", "false", False), ("env", " FALSE ", False), ("file", "false", False),
    ("env", "true", True), ("file", '"false"', False),
    # A default-on setting: every usual "off" word turns it off, not only "false".
    ("env", "off", False), ("env", "0", False), ("env", "No", False), ("file", "OFF", False)])
def test_piper_is_on_unless_the_setting_says_false(vn, home, monkeypatch, where, value, on):
    if where == "env":
        monkeypatch.setenv("VOICEMODE_NATIVE_PIPER", value)
    elif where == "file":
        _env_file(home, f"VOICEMODE_NATIVE_PIPER={value}\n")
    assert vn.piper_enabled() is on


def test_a_runtime_set_up_with_piper_gets_the_piper_service(vn, home, tmp_path, monkeypatch):
    monkeypatch.setattr(vn, "WINDOWS", True)
    root = tmp_path / "root"
    runtime = _piper_runtime(vn, root)
    spec = vn.profile_of(root, runtime).services["piper"]
    assert spec.port_range == vn.profile_values.PIPER_PORTS
    command, marker = _service_command(vn, "piper", runtime, 28905)
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[command.index("--port") + 1] == "28905"
    assert command[command.index("--models-dir") + 1] == str(runtime / "models/piper")
    assert marker == str(runtime / "services/piper-proxy.py")


def test_piper_off_or_a_runtime_without_it_means_no_piper_service(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    runtime = _piper_runtime(vn, root)
    monkeypatch.setenv("VOICEMODE_NATIVE_PIPER", "false")
    assert set(vn.profile_of(root, runtime).services) == {"tts", "stt"}
    monkeypatch.delenv("VOICEMODE_NATIVE_PIPER")
    older = _piper_runtime(vn, tmp_path / "older", piper=False)   # set up before Piper, or with it off
    assert set(vn.profile_of(tmp_path / "older", older).services) == {"tts", "stt"}


def test_runtime_environment_lists_kokoro_first_then_piper(vn, tmp_path):
    env = vn.runtime_environment(tmp_path / "rt", {"tts": 28881, "stt": 22023, "piper": 28902})
    assert env["VOICEMODE_TTS_BASE_URLS"] == "http://127.0.0.1:28881/v1,http://127.0.0.1:28902/v1"
    assert env["VOICEMODE_STT_BASE_URLS"] == "http://127.0.0.1:22023/v1"
    env = vn.runtime_environment(tmp_path / "rt", {"tts": 28881, "stt": 22023})
    assert env["VOICEMODE_TTS_BASE_URLS"] == "http://127.0.0.1:28881/v1"      # exactly as before


def test_the_piper_models_are_pinned_and_marked(vn):
    data, _ = vn.manifest()
    piper = [m for m in data["models"] if m.get("feature") == "piper"]
    assert {m["path"] for m in piper} == PIPER_MODELS
    for item in piper:
        assert item["url"].startswith("https://huggingface.co/rhasspy/piper-voices/resolve/")
        assert item["url"].endswith("/" + Path(item["path"]).name)
        assert isinstance(item["size"], int) and item["size"] > 0
        assert re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
    assert {m["path"] for m in vn.models_for(data, True)} >= PIPER_MODELS
    assert not {m["path"] for m in vn.models_for(data, False)} & PIPER_MODELS
    assert [m for m in vn.models_for(data, False)] == [m for m in data["models"] if m.get("feature") is None]


def test_the_piper_setting_is_part_of_the_runtime_digest(vn, monkeypatch):
    _, on = vn.manifest()
    monkeypatch.setenv("VOICEMODE_NATIVE_PIPER", "false")
    _, off = vn.manifest()
    assert on != off
    piper = {"piper-proxy.py", "voices/piper-voices.json"}
    assert piper <= {p.relative_to(REPO).as_posix() for p in vn.runtime_inputs(True)}
    assert not piper & {p.relative_to(REPO).as_posix() for p in vn.runtime_inputs(False)}
    assert vn.runtime_inputs() == vn.runtime_inputs(False)   # the setting decides by default


@pytest.mark.parametrize("piper", [True, False])
def test_setup_downloads_links_and_records_piper_only_when_on(vn, home, tmp_path, monkeypatch, piper):
    root = tmp_path / "root"
    _setup_world(vn, monkeypatch)
    downloaded, ran = [], []
    real = vn.download
    monkeypatch.setattr(vn, "download", lambda item, target: (downloaded.append(item["path"]), real(item, target)))
    monkeypatch.setattr(vn, "run", lambda args, **kwargs: ran.append(list(map(str, args))))
    if not piper:
        monkeypatch.setenv("VOICEMODE_NATIVE_PIPER", "false")
    runtime = vn.setup(root)
    assert bool(set(downloaded) & PIPER_MODELS) is piper
    assert (set(downloaded) >= PIPER_MODELS) is piper
    assert all((runtime / p).is_file() is piper for p in PIPER_MODELS)
    assert json.loads((runtime / ".complete.json").read_text())["piper"] is piper
    assert (runtime / "services/piper-proxy.py").is_file() is piper
    checks = [a for a in ran if vn.PIPER_SYNTH_CHECK in a]
    assert len(checks) == (1 if piper else 0)
    if piper:
        voices = json.loads((runtime / "services/piper-voices.json").read_text(encoding="utf-8"))
        assert [v["id"] for v in voices["voices"]] == ["p_de_thorsten", "p_de_eva"]
        assert voices["default_voice"] == "p_de_thorsten"
        assert checks[0][checks[0].index(vn.PIPER_SYNTH_CHECK) + 1:] == [
            "p_de_thorsten", str(runtime / "models/piper/de_DE-thorsten-high.onnx"),
            "p_de_eva", str(runtime / "models/piper/de_DE-eva_k-x_low.onnx")]
        imports = next(a for a in ran if any("import voice_mode" in part for part in a))
        assert "piper" in imports[-1]


def test_check_models_skips_piper_when_off_and_checks_it_when_on(vn, home, tmp_path, monkeypatch):
    runtime = tmp_path / "rt"
    runtime.mkdir()
    data, _ = vn.manifest()
    vn.atomic_write(runtime / "dependencies.json", json.dumps(data).encode())
    for item in vn.models_for(data, False):     # every model except Piper's, at its size
        path = runtime / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as f:
            f.truncate(item["size"])
    vn.atomic_json(runtime / ".complete.json", {"piper": False})
    vn.check_models(runtime)                      # a runtime set up without Piper
    vn.atomic_json(runtime / ".complete.json", {"piper": True})
    monkeypatch.setenv("VOICEMODE_NATIVE_PIPER", "false")
    vn.check_models(runtime)                      # Piper off: its models are not needed
    monkeypatch.delenv("VOICEMODE_NATIVE_PIPER")
    with pytest.raises(vn.VoiceError, match="de_DE-thorsten-high"):
        vn.check_models(runtime)


def _fake_piper(tmp_path, frames, fail=None):
    pkg = tmp_path / "fakepiper" / "piper"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "class PiperVoice:\n"
        "    @staticmethod\n"
        "    def load(model):\n"
        f"        if {fail!r} and model.endswith({fail!r}):\n"
        "            raise RuntimeError('model is broken')\n"
        "        return PiperVoice()\n"
        "    def synthesize_wav(self, text, wav):\n"
        "        assert text == 'Kurzer Test.'\n"
        "        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(22050)\n"
        f"        wav.writeframes(b'\\x00\\x00' * {frames})\n")
    return tmp_path / "fakepiper"


@pytest.mark.parametrize("frames,fail,ok", [(100, None, True), (0, None, False), (100, "eva.onnx", False)])
def test_the_piper_check_synthesises_into_memory_and_names_a_failing_voice(vn, tmp_path, frames, fail, ok):
    import subprocess as sp
    assert "play" not in vn.PIPER_SYNTH_CHECK and "sounddevice" not in vn.PIPER_SYNTH_CHECK
    env = dict(vn.os.environ, PYTHONPATH=str(_fake_piper(tmp_path, frames, fail)))
    r = sp.run([sys.executable, "-c", vn.PIPER_SYNTH_CHECK, "p_de_thorsten", "thorsten.onnx",
                "p_de_eva", "eva.onnx"], capture_output=True, text=True, env=env)
    assert (r.returncode == 0) is ok, r.stderr
    if fail:
        assert "p_de_eva" in r.stderr and "model is broken" in r.stderr and "p_de_thorsten" not in r.stderr
    elif not ok:
        assert "no audio" in r.stderr


def test_a_failed_piper_check_fails_setup_naming_the_voice_and_the_way_out(vn, home, tmp_path, monkeypatch):
    def run(args, **kwargs):
        if vn.PIPER_SYNTH_CHECK in list(map(str, args)):
            raise vn.subprocess.CalledProcessError(1, args, stderr="Piper voice p_de_eva (x.onnx): boom\n")
    monkeypatch.setattr(vn, "run", run)
    with pytest.raises(vn.VoiceError, match="p_de_eva.*boom") as raised:
        vn.check_piper(tmp_path, [("p_de_eva", tmp_path / "x.onnx")])
    assert "VOICEMODE_NATIVE_PIPER=false" in raised.value.next_step


def test_piper_starts_beside_kokoro_and_its_port_reaches_voice_mode(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _piper_runtime(vn, root)
    ports = _ensure(vn, root, runtime)
    assert set(ports) == {"tts", "stt", "piper"}
    assert ports["piper"] in range(28900, 28920)
    assert "spawn:piper" in world.events and "ready:piper" in world.events
    env = vn.runtime_environment(runtime, ports)
    assert env["VOICEMODE_TTS_BASE_URLS"] == f"http://127.0.0.1:{ports['tts']}/v1,http://127.0.0.1:{ports['piper']}/v1"
    _release(vn, root)
    assert "kill:piper" in world.events


def test_a_piper_that_does_not_start_leaves_kokoro_speaking(vn, home, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root)
    runtime = _piper_runtime(vn, root)
    real = world.check
    monkeypatch.setattr(sv_services, "check_service",
                        lambda kind, port, path=None: kind != "piper" and real(kind, port, path))
    monkeypatch.setattr(sv_services, "wait_until_ready", _no_wait(sv_services.wait_until_ready))
    ports = _ensure(vn, root, runtime)
    assert set(ports) == {"tts", "stt"}
    err = capsys.readouterr().err
    assert "Piper" in err and "Kokoro" in err


def _no_wait(real):
    """wait_until_ready with its deadline already passed: a service that does not answer fails at once."""
    def wait(profile, started=None, deadline=None, kinds=None):
        return real(profile, started, deadline=0, kinds=kinds)
    return wait


def test_the_piper_port_setting_goes_to_ports_json(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    monkeypatch.setenv("VOICEMODE_NATIVE_PIPER_PORT", "29500")
    vn.write_port_settings(root)
    assert json.loads((root / "run" / "ports.json").read_text())["piper"] == 29500
    monkeypatch.setenv("VOICEMODE_NATIVE_PIPER_PORT", "8881")
    with pytest.raises(vn.VoiceError, match="VOICEMODE_NATIVE_PIPER_PORT"):
        vn.write_port_settings(root)


def test_setup_no_piper_writes_the_setting_off(vn, home, monkeypatch):
    seen = []
    monkeypatch.setattr(vn, "setup", lambda root: seen.append(vn.piper_enabled()))
    monkeypatch.setattr(vn, "offer_gpu", lambda interactive=None: None)
    assert vn.main(["setup", "--no-piper"]) == 0
    assert seen == [False]
    assert "VOICEMODE_NATIVE_PIPER=false" in (home / ".voicemode" / "voicemode.env").read_text()


def test_install_ps1_hands_no_piper_to_native_setup():
    # The dead `$Mode -eq "windows-native"` piper-tts line in the WSL-mode section stays: that
    # section is frozen byte-identical (tests/test_install_ps1.py::test_wsl_modes_are_unchanged),
    # and windows-native exits into Invoke-NativeInstall before reaching it.
    text = (REPO / "install.ps1").read_text(encoding="utf-8-sig")
    native = text.split("function Invoke-NativeInstall", 1)[1].split("\nfunction ", 1)[0]
    assert '"--no-piper"' in native and "$NoPiper" in native


# -- helpers that cannot start are said by status (Windows VM, 2026-11-29, n=1) -----------------
# Under a Task Scheduler task whose job forbids breakaway, a helper was killed before it ran
# (job_assign_failed) and status said nothing about helpers: the pill, barge or push-to-talk was
# silently missing. status now prints one line per optional helper: running, off, or not running
# with the reason and next step from vml_supervisor.failures.

from vml_supervisor import failures as sv_failures  # noqa: E402

DENIED = ("could not put process 4242 in its Job Object ([WinError 5] Access is denied.); "
          "it was killed before it ran")


def _status_world(vn, monkeypatch, tmp_path):
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    runtime.mkdir(parents=True)
    monkeypatch.setattr(vn, "manifest", lambda choice=None, piper=None: ({}, "m"))
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    monkeypatch.setattr(vn, "disk_use", lambda root: {"root": 1, "runtime": 1, "downloads": 0, "python": 0})
    monkeypatch.setattr(vn, "pill_backend_alive", lambda: False)
    return root


def _helper_lines(out):
    return [line for line in out.splitlines() if line.split(":", 1)[0] in ("Pill", "Push-to-talk",
                                                                          "Interrupt by voice")]


def test_status_names_a_helper_killed_by_its_job_with_reason_and_next_step(vn, home, tmp_path,
                                                                           monkeypatch, capsys):
    root = _status_world(vn, monkeypatch, tmp_path)
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    sv_failures.record(root / "run", "ptt", "job_assign_failed", DENIED, sv_failures.JOB_STEP)
    assert vn.status(root) == 0
    lines = _helper_lines(capsys.readouterr().out)
    assert lines == ["Pill: off.",
                     f"Push-to-talk: not running: {DENIED}. Next step: {sv_failures.JOB_STEP}",
                     "Interrupt by voice: off."]
    assert "normal desktop session" in sv_failures.JOB_STEP


def test_status_says_a_running_helper_runs_and_ignores_an_old_record(vn, home, tmp_path, monkeypatch, capsys):
    root = _status_world(vn, monkeypatch, tmp_path)
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "auto")
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    monkeypatch.setattr(vn, "pill_backend_alive", lambda: True)
    monkeypatch.setattr(vn.procs, "owned", lambda entry: isinstance(entry, dict) and entry.get("pid") == 77)
    sv_state.atomic_json(root / "run" / "state.json", {"barge": {"pid": 77, "port": None, "marker": "m"}})
    sv_failures.record(root / "run", "barge", "job_assign_failed", DENIED, sv_failures.JOB_STEP)
    assert vn.status(root) == 0
    assert _helper_lines(capsys.readouterr().out) == ["Pill: running.", "Push-to-talk: off.",
                                                      "Interrupt by voice: running (process 77)."]


def test_status_does_not_report_a_helper_that_is_off_as_failed(vn, home, tmp_path, monkeypatch, capsys):
    root = _status_world(vn, monkeypatch, tmp_path)
    sv_failures.record(root / "run", "ptt", "job_assign_failed", DENIED, sv_failures.JOB_STEP)
    assert vn.status(root) == 0
    out = capsys.readouterr().out
    assert _helper_lines(out) == ["Pill: off.", "Push-to-talk: off.", "Interrupt by voice: off."]
    assert DENIED not in out


def test_status_survives_a_corrupt_helper_record(vn, home, tmp_path, monkeypatch, capsys):
    root = _status_world(vn, monkeypatch, tmp_path)
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    folder = root / "run" / sv_failures.FAILURES_DIR
    folder.mkdir(parents=True)
    (folder / "ptt.json").write_text("{not json")
    assert vn.status(root) == 0
    (line,) = [l for l in _helper_lines(capsys.readouterr().out) if l.startswith("Push-to-talk")]
    assert line.startswith("Push-to-talk: not running; its failure record could not be read")
    assert "ptt.json" in line


def test_status_says_a_wanted_helper_without_a_record_starts_with_the_connector(vn, home, tmp_path,
                                                                                 monkeypatch, capsys):
    root = _status_world(vn, monkeypatch, tmp_path)
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    assert vn.status(root) == 0
    assert "Push-to-talk: not running; it starts with the voice connector." in _helper_lines(
        capsys.readouterr().out)


def test_a_pill_that_cannot_join_its_job_leaves_a_record_and_a_later_start_clears_it(vn, home, tmp_path,
                                                                                    monkeypatch):
    root = tmp_path / "root"
    runtime = root / "runtime" / "abc"
    runtime.mkdir(parents=True)
    (root / "run").mkdir()   # the caller holds the service lock, which makes it
    profile = vn.profile_values.personal_profile(root, runtime)
    monkeypatch.setattr(vn.winjob, "services_job", lambda profile: object())
    monkeypatch.setattr(vn, "optional_command", lambda kind, runtime, root=None: (["pill.exe"], "pill-marker"))

    def refused(command, job, **kwargs):
        raise vn.winjob.SpawnError(Result("job_assign_failed", DENIED))

    monkeypatch.setattr(vn.winjob, "spawn", refused)
    with pytest.raises(vn.VoiceError):
        vn.start_pill(profile, runtime, {}, {})
    record = sv_failures.read(root / "run")[0]["pill"]
    assert record["code"] == "job_assign_failed" and record["reason"] == DENIED
    assert record["next_step"] == sv_failures.JOB_STEP

    class Started:
        pid = 55

    monkeypatch.setattr(vn.winjob, "spawn", lambda command, job, **kwargs: (Started(), Result("breakaway")))
    vn.start_pill(profile, runtime, {}, {})
    assert sv_failures.read(root / "run") == ({}, [])


def test_voice_mode_is_told_where_the_helper_records_are(vn, tmp_path):
    runtime = tmp_path / "root" / "runtime" / "abc"
    env = vn.runtime_environment(runtime)
    assert env["VOICEMODE_HELPER_FAILURES_DIR"] == str(tmp_path / "root" / "run" / sv_failures.FAILURES_DIR)


def test_status_survives_a_pill_backend_check_that_fails(vn, home, tmp_path, monkeypatch, capsys):
    real = vn.pill_backend_alive
    root = _status_world(vn, monkeypatch, tmp_path)
    monkeypatch.setattr(vn, "pill_backend_alive", real)
    monkeypatch.setenv("VOICEMODE_PILL", "true")

    resolver = vn.resolver()

    class Broken:
        def __getattr__(self, name):
            return getattr(resolver, name)

        def _base(self, base):
            raise OSError(5, "Access is denied")

    monkeypatch.setattr(vn, "resolver", lambda: Broken())
    monkeypatch.setattr(vn, "optional_services", lambda: ["pill"])
    assert vn.status(root) == 0
    assert "Pill: not running; it starts with the voice connector." in _helper_lines(capsys.readouterr().out)


# ----- dictation: the helper runs on its own (dictation standalone Task 6), VOICEMODE_DICTATE ------


def test_dictate_is_a_switch(vn):
    assert vn.SWITCHES["dictation"] == vn.OPTIONAL_SETTINGS["dictation"] == "VOICEMODE_DICTATE"
    assert vn.SWITCH_TITLES["dictation"] == "Dictation" and vn.STATUS_TITLES["dictation"] == "Dictation"
    assert "dictation" in vn.OPTIONAL


def test_dictate_on_off_status_reach_the_dictation_switch(vn, home, monkeypatch):
    seen = []
    monkeypatch.setattr(vn, "native_root", lambda allow_outside=False: Path("/nowhere"))
    monkeypatch.setattr(vn, "switch", lambda root, kind, action: seen.append([kind, action]) or 0)
    for action in ("on", "off", "status"):
        assert vn.main(["dictate", action]) == 0
    assert seen == [["dictation", "on"], ["dictation", "off"], ["dictation", "status"]]
    with pytest.raises(SystemExit):
        vn.main(["dictate", "auto"])          # auto is barge's only


@pytest.mark.parametrize("command", ["pill", "ptt", "barge"])
def test_run_is_dictates_only(vn, home, monkeypatch, command):
    monkeypatch.setattr(vn, "native_root", lambda allow_outside=False: Path("/nowhere"))
    with pytest.raises(SystemExit):
        vn.main([command, "run"])


@pytest.mark.parametrize("value,on", [("on", True), ("ON", True), ('"on"', True), ("true", True),
                                      ("off", False), ("false", False), ("", False), ("yes", False)])
def test_dictation_is_an_optional_service_only_when_on(vn, home, value, on):
    _env_file(home, f"VOICEMODE_DICTATE={value}\n")
    assert ("dictation" in vn.optional_services()) == on


def test_dictation_unset_is_not_started_at_launch(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root, host=True)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    assert vn.launch(root) == 0
    assert "spawn:dictation" not in world.events


@pytest.mark.parametrize("host", [False, True])
def test_dictation_on_is_not_started_by_the_voice_host(vn, home, tmp_path, monkeypatch, host):
    """Dictation standalone Task 6: VOICEMODE_DICTATE in a voice connector's environment starts
    nothing; the helper runs on its own (`dictate run`)."""
    root = tmp_path / "root"
    world = FakeWorld(vn, monkeypatch, root, host=host)
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    monkeypatch.setenv("VOICEMODE_DICTATE", "on")
    _env_file(home, "VOICEMODE_DICTATE=on\n")
    assert vn.launch(root) == 0
    assert "spawn:voice-mode" in world.events
    assert "spawn:dictation" not in world.events
    assert "dictation" not in (json.loads((root / "run" / "state.json").read_text())
                               if (root / "run" / "state.json").exists() else {})
    modes = root / "run" / "modes.json"
    assert "dictation" not in (json.loads(modes.read_text()) if modes.exists() else {})


# -- dictate on|off|status: the sign-in entry and the switch (dictation standalone Task 7) ----------


class Dictate:
    """A Windows install with its stable Python, a Startup folder in tmp (VOICEMODE_STARTUP_DIR),
    and fakes for everything outside: the helper's start, its status endpoint, WSL, the speech
    server probe and the process table. Nothing real is started, asked or killed."""

    def __init__(self, vn, home, tmp_path, monkeypatch, user="robert"):
        self.vn = vn
        monkeypatch.setattr(vn, "WINDOWS", True)
        monkeypatch.delenv("VOICEMODE_DICTATE_VOICE_HOME", raising=False)
        monkeypatch.delenv("VOICEMODE_NATIVE_ENV_SETTINGS", raising=False)
        self.root = tmp_path / "Users" / user / "AppData" / "Local" / "voicemode-local-native"
        version = json.loads(vn.DEPENDENCIES.read_text(encoding="utf-8"))["python"]
        folder = self.root / "python" / f"cpython-{version}-windows-x86_64-none"
        folder.mkdir(parents=True)
        (folder / "python.exe").write_bytes(b"")
        (folder / "pythonw.exe").write_bytes(b"")
        self.pythonw = folder / "pythonw.exe"
        self.startup = tmp_path / "Startup"
        monkeypatch.setenv("VOICEMODE_STARTUP_DIR", str(self.startup))
        self.entry = self.startup / "voicemode-dictation.cmd"
        self.home = home
        self.starts, self.answer, self.wsl, self.wsl_asked, self.speech = [], {}, None, [], None
        monkeypatch.setattr(vn, "start_dictation_helper", lambda root: self.starts.append(root) or 4242)
        monkeypatch.setattr(vn, "dictation_status", lambda: dict(self.answer))
        monkeypatch.setattr(vn, "wsl_windows_home", lambda: self.wsl_asked.append(1) or self.wsl)
        monkeypatch.setattr(vn, "dictation_speech", lambda: self.speech)
        monkeypatch.setattr(vn, "can_inspect", lambda: True)
        self.commands, self.kills = {}, []
        _fake_commands(monkeypatch, vn, self.commands.get)
        monkeypatch.setattr(sv_procs, "kill_tree", lambda pid, timeout: self.kills.append(pid) or None)
        self.asked, self.stops = [], False      # helpers asked to stop; whether they say yes
        monkeypatch.setattr(vn, "request_dictation_stop", lambda pid: self.asked.append(pid) or self.stops)

    def env_file(self):
        path = self.home / ".voicemode" / "voicemode.env"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def record(self, pid, command):
        """A helper record as `dictate run` writes it, and the process table's line for its pid."""
        folder = self.root / "run" / self.vn.DICTATION_RECORDS
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{pid}.json").write_text(json.dumps({"pid": pid, "marker": "voice_mode.dictation"}))
        if command is not None:
            self.commands[pid] = command


def _expected_entry(vn, d):
    return ("@chcp 65001>nul\r\n"
            f'@start "" /min "{d.pythonw}" "{vn.SCRIPT}" dictate run --root "{d.root}"\r\n')


def test_dictate_on_writes_the_sign_in_entry_and_off_removes_it(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    assert vn.switch(d.root, "dictation", "on") == 0
    assert "VOICEMODE_DICTATE=on" in d.env_file()
    raw = d.entry.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")                 # no BOM: cmd would run it
    assert raw.decode("utf-8") == _expected_entry(vn, d)
    out = capsys.readouterr().out
    assert "Dictation is on: VOICEMODE_DICTATE=on" in out and str(d.entry) in out
    assert vn.switch(d.root, "dictation", "off") == 0
    assert "VOICEMODE_DICTATE=off" in d.env_file()
    assert not d.entry.exists()
    assert vn.switch(d.root, "dictation", "off") == 0             # off twice is fine
    assert not d.entry.exists() and d.kills == []


def test_the_sign_in_entry_keeps_a_non_ascii_user_name(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch, user="J\u00fcrgen \u0414\u043c\u0438\u0442\u0440\u0438\u0439 100%")
    assert vn.switch(d.root, "dictation", "on") == 0
    text = d.entry.read_bytes().decode("utf-8")                  # UTF-8, after chcp 65001
    assert text.startswith("@chcp 65001>nul\r\n")
    # cmd reads %% in a batch file as one %: every % of a path is doubled, the rest kept as is.
    assert str(d.pythonw).replace("%", "%%") in text and str(d.root).replace("%", "%%") in text
    assert "J\u00fcrgen \u0414\u043c\u0438\u0442\u0440\u0438\u0439 100%%" in text


def test_the_sign_in_entry_quotes_like_the_pills_format_argument(vn, home, tmp_path, monkeypatch):
    """Review of Task 7 (minor 1): pill-windows.ps1 Format-Argument doubles a trailing backslash, so
    it does not escape the closing quote (and backslashes before a quote, which is escaped)."""
    assert vn.format_argument("C:\\dir\\") == '"C:\\dir\\\\"'
    assert vn.format_argument('a\\"b') == '"a\\\\\\"b"'
    assert vn.format_argument("plain") == '"plain"'
    d = Dictate(vn, home, tmp_path, monkeypatch)
    monkeypatch.setattr(vn, "dictation_run_words", lambda root: [str(d.pythonw), "dictate", "run", "--root", "C:\\r\\"])
    assert vn.dictation_entry_text(d.root).endswith(' dictate run --root "C:\\r\\\\"\r\n')


def test_protect_cmd_line_escapes_like_the_pills_entry(vn):
    """pill-windows.ps1 Protect-CmdLine: % doubled everywhere, & | < > ^ escaped outside quotes."""
    assert vn.protect_cmd_line('a & b "c & d" 5% ^|<>') == 'a ^& b "c & d" 5%% ^^^|^<^>'


def test_dictate_on_starts_the_helper_now_when_none_answers(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    assert vn.switch(d.root, "dictation", "on") == 0
    assert d.starts == [d.root]
    assert "started (process 4242)" in capsys.readouterr().out


def test_dictate_on_while_a_helper_answers_starts_no_second_one(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.answer = {"state": "idle", "text": "", "message": "", "seq": 3, "key": "ctrl+alt+space"}
    assert vn.switch(d.root, "dictation", "on") == 0
    assert d.starts == []
    assert "already running" in capsys.readouterr().out
    assert d.entry.exists()                                      # the sign-in entry all the same


def test_dictate_on_without_the_native_setup_changes_nothing(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    for name in ("python.exe", "pythonw.exe"):
        (d.pythonw.parent / name).unlink()
    with pytest.raises(vn.VoiceError) as raised:
        vn.switch(d.root, "dictation", "on")
    assert "setup" in str(raised.value) + str(raised.value.next_step)
    assert "VOICEMODE_DICTATE" not in d.env_file() and not d.entry.exists() and d.starts == []


def test_dictate_off_stops_only_a_process_whose_command_line_holds_the_helper(vn, home, tmp_path, monkeypatch,
                                                                            capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, r"C:\x\runtime\abc\.venv\Scripts\pythonw.exe -m voice_mode.dictation --log C:\x\run\dictation.log")
    d.record(502, r"C:\Windows\notepad.exe")                    # the pid was reused: a stranger
    d.record(503, None)                                          # gone
    # A helper an older voice host started, in its state.json (before dictation standalone).
    (d.root / "run" / "state.json").write_text(json.dumps({
        "dictation": {"pid": 504, "marker": "voice_mode.dictation", "port": None},
        "tts": {"pid": 600, "marker": "kokoro", "port": 28880}}))
    d.commands[504] = r"C:\x\runtime\old\.venv\Scripts\python.exe -m voice_mode.dictation"
    d.commands[600] = "python kokoro-onnx-server.py --port 28880"
    assert vn.switch(d.root, "dictation", "off") == 0
    assert sorted(d.kills) == [501, 504]
    out = capsys.readouterr().out
    assert "process 501" in out and "process 504" in out and "502" not in out
    assert not list((d.root / "run" / vn.DICTATION_RECORDS).iterdir())   # every record gone
    assert json.loads((d.root / "run" / "state.json").read_text()) == {
        "tts": {"pid": 600, "marker": "kokoro", "port": 28880}}


def test_dictate_off_asks_the_helper_first_and_kills_nothing_when_it_ends(vn, home, tmp_path, monkeypatch, capsys):
    """A hard kill within 0.3 s of a paste loses the old clipboard: the helper is asked to stop."""
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, "pythonw.exe -m voice_mode.dictation")
    waits = []

    def ask(pid):
        assert "VOICEMODE_DICTATE=off" in d.env_file()           # so dictate run starts none again
        d.asked.append(pid)
        return True

    def sleep(seconds):                                          # it ends while dictate off waits
        waits.append(seconds)
        if len(waits) == 3:
            d.commands.pop(501)
    monkeypatch.setattr(vn, "request_dictation_stop", ask)
    monkeypatch.setattr(vn.time, "sleep", sleep)
    assert vn.switch(d.root, "dictation", "off") == 0
    assert (d.asked, d.kills, len(waits)) == ([501], [], 3)
    assert "Stopped the dictation helper (process 501)." in capsys.readouterr().out
    assert not list((d.root / "run" / vn.DICTATION_RECORDS).iterdir())


def test_dictate_off_kills_a_helper_that_said_yes_and_did_not_end(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, "pythonw.exe -m voice_mode.dictation")
    d.stops = True
    monkeypatch.setattr(vn, "DICTATION_STOP_WAIT", 0.3)
    began = time.monotonic()
    assert vn.switch(d.root, "dictation", "off") == 0
    assert (d.asked, d.kills) == ([501], [501])
    assert 0.3 <= time.monotonic() - began < 3


def test_dictate_off_kills_at_once_a_helper_that_does_not_know_the_request(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, "pythonw.exe -m voice_mode.dictation")
    monkeypatch.setattr(vn.time, "sleep", lambda s: pytest.fail("waited for a helper that was not asked"))
    assert vn.switch(d.root, "dictation", "off") == 0
    assert (d.asked, d.kills) == ([501], [501])


def test_off_windows_no_helper_is_asked(vn, home, tmp_path, monkeypatch):
    """There a kill_tree starts with SIGTERM, which is already the helper's normal stop."""
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.stops = True
    monkeypatch.setattr(vn, "WINDOWS", False)
    assert vn.stop_dictation_helper(501) is None
    assert (d.asked, d.kills) == ([], [501])


def test_a_stop_request_that_fails_is_no(vn, home, monkeypatch):
    def broken():
        raise OSError("no client here")
    assert vn.request_dictation_stop(501) is False               # nobody answers in the test's home
    monkeypatch.setattr(vn, "_dictation_client", broken)
    assert vn.request_dictation_stop(501) is False


def test_dictate_off_keeps_the_record_of_a_helper_that_would_not_stop(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, "pythonw.exe -m voice_mode.dictation")
    monkeypatch.setattr(sv_procs, "kill_tree", lambda pid, timeout: Result("kill_incomplete", "still alive"))
    with pytest.raises(vn.VoiceError) as raised:
        vn.switch(d.root, "dictation", "off")
    assert "process 501" in str(raised.value)
    assert (d.root / "run" / vn.DICTATION_RECORDS / "501.json").exists()   # status still finds it
    assert not d.entry.exists()


def test_dictate_off_leaves_the_record_of_a_helper_starting_meanwhile(vn, home, tmp_path, monkeypatch):
    """Review of Task 7 (minor 2): only records dictate off looked at are removed; a `dictate run`
    that records its helper while off runs keeps its record."""
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, "pythonw.exe -m voice_mode.dictation")
    d.record(503, None)                                          # gone: its record goes

    def kill(pid, timeout):
        d.kills.append(pid)
        d.record(900, "pythonw.exe -m voice_mode.dictation")      # written meanwhile
    monkeypatch.setattr(sv_procs, "kill_tree", kill)
    assert vn.switch(d.root, "dictation", "off") == 0
    names = sorted(p.name for p in (d.root / "run" / vn.DICTATION_RECORDS).iterdir())
    assert d.kills == [501] and names == ["900.json"]


def test_dictate_off_leaves_no_live_lease_of_the_helpers_speech_server(vn, home, tmp_path, monkeypatch):
    """Review of Task 7 (minor 3): kill_tree of the helper also ends its `serve --stt-only` child,
    whose lease file stays behind. The supervisor's next look (live_leases, the host's every
    watch_interval) finds its launcher gone and removes it, so no STT lease is left to keep the
    host's speech recognition running."""
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.record(501, "pythonw.exe -m voice_mode.dictation")
    serve = 502
    d.commands[serve] = f"python.exe {vn.SCRIPT} serve --stt-only"
    clients = d.root / "run" / "clients"
    clients.mkdir(parents=True)
    (clients / str(serve)).write_text(json.dumps({"services": ["stt"]}))
    profile = vn.profile_of(d.root)
    assert sv_state.live_leases(profile) == [serve]                       # while the helper runs

    def kill(pid, timeout):                                       # the tree: the helper and serve
        d.kills.append(pid)
        d.commands.pop(pid, None)
        d.commands.pop(serve, None)
    monkeypatch.setattr(sv_procs, "kill_tree", kill)
    assert vn.switch(d.root, "dictation", "off") == 0
    assert sv_state.live_leases(profile) == []
    assert not (clients / str(serve)).exists()


def test_dictate_off_says_a_helper_that_still_answers_and_was_not_found(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.answer = {"state": "idle"}
    assert vn.switch(d.root, "dictation", "off") == 0
    assert d.kills == []
    assert "still answers" in capsys.readouterr().out


def test_no_wsl_leaves_the_voice_home_unset(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    assert vn.switch(d.root, "dictation", "on") == 0
    assert "VOICEMODE_DICTATE_VOICE_HOME" not in d.env_file()
    assert "Voice home: none" in capsys.readouterr().out


def test_a_wsl_home_without_voicemode_is_not_a_voice_home(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.wsl = str(tmp_path / "wsl-home")
    (tmp_path / "wsl-home").mkdir()
    assert vn.switch(d.root, "dictation", "on") == 0
    assert "VOICEMODE_DICTATE_VOICE_HOME" not in d.env_file()


def test_the_wsl_voice_home_is_written_once_and_never_overwritten(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    wsl = tmp_path / "wsl-home"
    (wsl / ".voicemode").mkdir(parents=True)
    d.wsl = str(wsl)
    assert vn.switch(d.root, "dictation", "on") == 0
    voice_home = wsl / ".voicemode"
    assert f"VOICEMODE_DICTATE_VOICE_HOME={voice_home}" in d.env_file()
    assert f"Voice home: {voice_home}" in capsys.readouterr().out
    assert len(d.wsl_asked) == 1
    vn.switch(d.root, "dictation", "on")                         # set: WSL is not asked again
    assert len(d.wsl_asked) == 1 and d.env_file().count("VOICEMODE_DICTATE_VOICE_HOME=") == 1
    # A home the user set is kept, also one that differs from what WSL says.
    _env_file(home, "VOICEMODE_DICTATE_VOICE_HOME=D:\\elsewhere\n")
    vn.switch(d.root, "dictation", "on")
    assert "VOICEMODE_DICTATE_VOICE_HOME=D:\\elsewhere\n" in d.env_file() and len(d.wsl_asked) == 1


def test_a_voice_home_in_the_environment_is_kept(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    (tmp_path / "wsl-home" / ".voicemode").mkdir(parents=True)
    d.wsl = str(tmp_path / "wsl-home")
    monkeypatch.setenv("VOICEMODE_DICTATE_VOICE_HOME", "E:\\voice")
    vn.switch(d.root, "dictation", "on")
    assert "VOICEMODE_DICTATE_VOICE_HOME" not in d.env_file() and d.wsl_asked == []


@pytest.mark.parametrize("action,env", [("on", "off"), ("on", "on"), ("off", "on"), ("off", "off")])
def test_dictate_says_the_environment_is_ignored(vn, home, tmp_path, monkeypatch, capsys, action, env):
    """Ruling (Task 8 review): VOICEMODE_DICTATE is decided by voicemode.env only. The sign-in entry
    never sees a connector's or FELIX's environment, so the generic "the environment wins" note
    would mislead: dictation says the environment is ignored instead."""
    d = Dictate(vn, home, tmp_path, monkeypatch)
    monkeypatch.setenv("VOICEMODE_DICTATE", env)
    vn.switch(d.root, "dictation", action)
    out = capsys.readouterr().out
    assert "wins over voicemode.env" not in out
    assert ("Note: VOICEMODE_DICTATE is set in the environment; dictation ignores it: only "
            "voicemode.env (dictate on/off) counts.") in out
    assert f"VOICEMODE_DICTATE={action}" in d.env_file()


def test_dictate_says_nothing_of_the_environment_when_it_is_unset(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    for action in ("on", "off"):
        vn.switch(d.root, "dictation", action)
        assert "environment" not in capsys.readouterr().out


def test_other_switches_keep_the_environment_wins_note(vn, home, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VOICEMODE_PILL", "false")
    vn._write_switch("pill", "on", "VOICEMODE_PILL", "true")
    out = capsys.readouterr().out
    assert "wins over voicemode.env" in out and "ignores" not in out


@pytest.mark.parametrize("file_text,env,channel", [
    ("VOICEMODE_DICTATE=on\n", "off", True),     # a connector's env off cannot hide listening
    ("", "on", False),                             # env alone: dictation is not on
    ("VOICEMODE_DICTATE=off\n", "on", False),
    ("VOICEMODE_DICTATE=true\n", None, True)])
def test_the_control_channel_follows_dictation_in_voicemode_env_only(vn, home, monkeypatch, file_text, env, channel):
    _clear(monkeypatch, *SPEECH_SETTINGS)
    _env_file(home, file_text)
    if env is not None:
        monkeypatch.setenv("VOICEMODE_DICTATE", env)
    assert (vn.CONTROL_CHANNEL in vn.voice_mode_settings()) is channel
    assert ("dictation" in vn.optional_services()) is channel


def test_the_wsl_home_is_asked_with_wslpath_bounded_and_never_off_windows(vn, tmp_path, monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, stdout="\\\\wsl.localhost\\Ubuntu\\home\\r\n", stderr="")
    exe = tmp_path / "wsl.exe"
    assert vn.wsl_windows_home(run=run, exe=exe) is None and calls == []          # no wsl.exe here
    exe.write_bytes(b"")
    assert vn.wsl_windows_home(run=run, exe=exe) == "\\\\wsl.localhost\\Ubuntu\\home\\r"
    argv, kw = calls[0]
    assert argv == [str(exe), "-e", "sh", "-c", 'wslpath -w "$HOME"'] and kw["timeout"] == 10

    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    assert vn.wsl_windows_home(run=slow, exe=exe) is None
    assert vn.wsl_windows_home(run=lambda a, **k: subprocess.CompletedProcess(a, 1, "", ""), exe=exe) is None
    assert vn.wsl_windows_home(run=lambda a, **k: subprocess.CompletedProcess(a, 0, "/home/r\n", ""),
                               exe=exe) is None                                   # not a Windows path
    monkeypatch.setattr(vn, "WINDOWS", False)
    assert vn.wsl_windows_home(run=lambda *a, **k: pytest.fail("asked WSL off Windows")) is None


def test_dictate_status_says_setting_entry_helper_speech_server_and_voice_home(vn, home, tmp_path, monkeypatch,
                                                                             capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    vn.switch(d.root, "dictation", "status")
    assert capsys.readouterr().out.splitlines() == [
        "off", "sign-in entry: no", "helper: not running",
        "speech server: none answers (the native one starts at the first press)", "voice home: none"]
    _env_file(home, "VOICEMODE_DICTATE=on\nVOICEMODE_DICTATE_VOICE_HOME=D:\\voice\n")
    vn.switch(d.root, "dictation", "on")
    d.record(777, "pythonw.exe -m voice_mode.dictation")
    d.answer = {"state": "problem", "message": "Windows refused the shortcut Ctrl+Alt+Space", "lasting": True}
    d.speech = "http://127.0.0.1:2022/v1"
    capsys.readouterr()
    vn.switch(d.root, "dictation", "status")
    assert capsys.readouterr().out.splitlines() == [
        "on", f"sign-in entry: yes ({d.entry})", "helper: running (process 777)",
        "helper problem: Windows refused the shortcut Ctrl+Alt+Space",
        "speech server: http://127.0.0.1:2022/v1", "voice home: D:\\voice"]


def test_dictate_status_says_a_helper_that_answers_without_a_record(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    d.answer = {"state": "idle", "message": "VOICEMODE_DICTATE_KEY is not a shortcut; using ctrl+alt+space"}
    vn.switch(d.root, "dictation", "status")
    lines = capsys.readouterr().out.splitlines()
    assert "helper: running" in lines
    assert "helper note: VOICEMODE_DICTATE_KEY is not a shortcut; using ctrl+alt+space" in lines


def test_the_startup_folder_is_the_setting_or_a_parameter(vn, tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEMODE_STARTUP_DIR", str(tmp_path / "s"))
    assert vn.startup_dir() == tmp_path / "s"
    assert vn.startup_dir(tmp_path / "p") == tmp_path / "p"
    monkeypatch.delenv("VOICEMODE_STARTUP_DIR")
    monkeypatch.setattr(vn, "WINDOWS", False)
    with pytest.raises(vn.VoiceError):
        vn.startup_dir()                                         # no Startup folder off Windows


def test_dictate_on_starts_dictate_run_outside_every_job(vn, home, tmp_path, monkeypatch):
    real_start = vn.start_dictation_helper
    d = Dictate(vn, home, tmp_path, monkeypatch)
    monkeypatch.setattr(vn, "start_dictation_helper", real_start)   # Windows' process service faked
    asked = []
    monkeypatch.setattr(sv_host, "create_outside", lambda words, folder, what="", timeout=60: asked.append(
        (words, folder)) or Result("outside_started", "", {"pid": 31}))
    assert vn.start_dictation_helper(d.root) == 31
    assert asked == [([str(d.pythonw), str(vn.SCRIPT), "dictate", "run", "--root", str(d.root)], str(d.root))]
    monkeypatch.setattr(sv_host, "create_outside", lambda *a, **k: Result("outside_refused", "denied"))
    with pytest.raises(vn.VoiceError):
        vn.start_dictation_helper(d.root)


def test_dictate_status_asks_the_helpers_own_speech_choice_and_endpoint(vn, home, monkeypatch):
    """The real dictation_speech and dictation_status (not faked): a loopback server that answers
    /health is the one in use; none answering is None; no helper is {}."""
    import http.server
    import threading

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()

        def log_message(self, *a):
            pass
    # Review of Task 7 (minor 5): loaded from the checkout's patches/ without sys.path changed and
    # without a top-level `dictation` module (another test may have imported one).
    patches = str(vn.PATCHES)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != patches])
    for name in ("dictation", "dictation_core", "dictation_client", "dictation_voice_home", "hotkeys"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    before = list(sys.path)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            dead = f"http://127.0.0.1:{probe.getsockname()[1]}/v1"
            monkeypatch.setenv("VOICEMODE_DICTATE_STT_URLS", f"{dead},{url},https://api.openai.com/v1")
            assert vn.dictation_speech() == url
            monkeypatch.setenv("VOICEMODE_DICTATE_STT_URLS", dead)
            assert vn.dictation_speech() is None
    finally:
        server.shutdown()
        server.server_close()
    assert vn.dictation_status() == {}
    assert sys.path == before and "dictation" not in sys.modules


def test_dictate_run_takes_the_root_it_is_given(vn, home, tmp_path, monkeypatch):
    """The sign-in entry and Windows' process service pass no environment of ours: the root comes
    as --root, checked like VOICEMODE_NATIVE_ROOT."""
    seen = []
    monkeypatch.delenv("VOICEMODE_NATIVE_ROOT", raising=False)
    monkeypatch.setattr(vn, "dictate_run", lambda root: seen.append(root) or 0)
    root = home / "AppData" / "Local" / "voicemode-local-native"
    assert vn.main(["dictate", "run", "--root", str(root)]) == 0
    assert seen == [root]
    for argv in (["dictate", "on", "--root", str(root)], ["status", "--root", str(root)]):
        with pytest.raises(SystemExit):
            vn.main(argv)


def test_dictate_run_records_its_helper_while_it_runs(vn, home, tmp_path, monkeypatch, dictating):
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    seen = []

    class Child:
        pid = 9876

        def wait(self, timeout=None):
            seen.append(json.loads((root / "run" / vn.DICTATION_RECORDS / "9876.json").read_text()))
            return 0
    monkeypatch.setattr(vn.subprocess, "Popen", lambda *a, **k: Child())
    assert vn.dictate_run(root) == 0
    assert seen == [{"pid": 9876, "marker": "voice_mode.dictation", "runtime": str(runtime)}]
    assert not (root / "run" / vn.DICTATION_RECORDS / "9876.json").exists()


def test_status_has_a_dictation_line(vn, home, tmp_path):
    root = tmp_path / "root"
    lines = vn.helper_status_lines(root, {}, {})
    assert "Dictation: off." in lines
    _env_file(home, "VOICEMODE_DICTATE=on\n")
    lines = [line for line in vn.helper_status_lines(root, {}, {}) if line.startswith("Dictation")]
    assert len(lines) == 1 and "on its own" in lines[0]
    assert "starts with the voice connector" not in lines[0]


def test_dictation_on_turns_the_control_channel_on(vn, home, monkeypatch):
    """A native voice's listening stays visible to the helper: it reads the voice server's
    status (is it listening?) over the control channel, also now that it runs on its own."""
    _clear(monkeypatch, *SPEECH_SETTINGS)
    assert vn.CONTROL_CHANNEL not in vn.voice_mode_settings()
    _env_file(home, "VOICEMODE_DICTATE=on\n")
    assert vn.voice_mode_settings()[vn.CONTROL_CHANNEL] == "true"


# -- dictate run: the helper on its own ------------------------------------------------------------

@pytest.fixture
def dictating(home):
    """VOICEMODE_DICTATE=on in voicemode.env: dictate run starts its helper only then."""
    _env_file(home, "VOICEMODE_DICTATE=on\n")


@pytest.mark.parametrize("file_text,env", [
    ("", None),                                       # unset: off (the default)
    ("VOICEMODE_DICTATE=off\n", None),
    ("VOICEMODE_DICTATE=off\n", "on"),                # voicemode.env only (ruling)
    ("", "off"),
    ("", "on")])                                      # the environment is ignored (ruling)
def test_dictate_run_starts_nothing_while_dictation_is_off(vn, home, tmp_path, monkeypatch, capsys,
                                                         file_text, env):
    """The sign-in entry runs dictate run whatever the setting says: off = exit 0 at once, one
    line in the log, no runtime looked up, no helper started."""
    root = tmp_path / "root"
    root.mkdir()
    _env_file(home, file_text)
    if env is not None:
        monkeypatch.setenv("VOICEMODE_DICTATE", env)
    monkeypatch.setattr(vn, "configured_runtime", lambda *a, **k: pytest.fail("looked up the runtime"))
    monkeypatch.setattr(vn.subprocess, "Popen", lambda *a, **k: pytest.fail("started a helper"))
    assert vn.dictate_run(root) == 0
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and "off" in lines[0] and "dictate on" in lines[0]
    log = (root / "run" / "dictation.log").read_text(encoding="utf-8").splitlines()
    assert len(log) == 1 and log[0].endswith(lines[0])
    assert not (root / "run" / vn.DICTATION_RECORDS).exists()


@pytest.mark.parametrize("file_text,env", [("VOICEMODE_DICTATE=on\n", None), ("VOICEMODE_DICTATE=on\n", "off"),
                                           ("VOICEMODE_DICTATE=true\n", None), ("VOICEMODE_DICTATE=' on '\n", None)])
def test_dictate_run_starts_the_helper_while_dictation_is_on(vn, home, tmp_path, monkeypatch, file_text, env):
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root, code=5)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    _env_file(home, file_text)
    if env is not None:
        monkeypatch.setenv("VOICEMODE_DICTATE", env)
    assert vn.dictate_run(root) == 5


def test_dictate_run_without_a_runtime_is_one_line_naming_setup(vn, home, tmp_path, monkeypatch, capsys, dictating):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(vn, "native_root", lambda allow_outside=False: root)
    monkeypatch.setattr(vn, "WINDOWS", True)    # no restart under the runtime's Python either
    monkeypatch.setattr(vn, "restart_with_runtime_python",
                        lambda root, args: pytest.fail("dictate run needs no psutil"))
    assert vn.main(["dictate", "run"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    lines = err.splitlines()
    assert len(lines) == 1 and "setup" in lines[0]
    assert lines[0] in (root / "run" / "dictation.log").read_text(encoding="utf-8")   # pythonw: no stderr


def test_dictate_run_finds_the_runtime_without_the_manifest(vn, home, tmp_path, monkeypatch, dictating):
    """Review of Task 6 (minor 3): no manifest digest, whisper choice or nvidia-smi at start."""
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root)
    seen = []
    monkeypatch.setattr(vn, "manifest", lambda *a, **k: pytest.fail("dictate run computed the manifest"))
    monkeypatch.setattr(vn, "whisper_choice", lambda *a, **k: pytest.fail("dictate run chose a whisper build"))
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: seen.append(expected) or (runtime, True))
    assert vn.dictate_run(root) == 0
    assert seen == [None]


def test_dictate_run_without_the_helper_python_is_one_line_naming_setup(vn, home, tmp_path, monkeypatch, capsys, dictating):
    """Review of Task 6 (minor 2): a runtime without pythonw.exe is said before anything starts."""
    root = tmp_path / "root"
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn.subprocess, "Popen", lambda *a, **k: pytest.fail("started without a helper Python"))
    assert vn.dictate_run(root) == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and "setup" in lines[0] and str(vn.helper_python(runtime)) in lines[0]
    assert lines[0] in (root / "run" / "dictation.log").read_text(encoding="utf-8")


def test_dictate_run_a_helper_that_cannot_start_is_logged(vn, home, tmp_path, monkeypatch, capsys, dictating):
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))

    def refuse(*a, **k):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(vn.subprocess, "Popen", refuse)
    assert vn.dictate_run(root) == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and "PermissionError" in lines[0]
    assert lines[0] in (root / "run" / "dictation.log").read_text(encoding="utf-8")


# The only environment names the fake helper records: never the whole environment (it may hold
# tokens, and a failing assert would print it).
_SEEN_KEYS = {"VOICEMODE_DICTATE_KEY", "VOICEMODE_DICTATE_VOICE_HOME", "VOICEMODE_DICTATE_STT_URLS",
              "VOICEMODE_PTT_KEY", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "VOICEMODE_DICTATE_STT_COMMAND",
              "VOICEMODE_NATIVE_ROOT", "VOICEMODE_STT_BASE_URLS"}


def _helper_runtime(vn, root, code=0):
    """A runtime whose helper Python is this interpreter and whose voice_mode.dictation is a fake
    that records its argv, its environment and the install's run folder as it found it."""
    runtime = _fake_runtime(vn, root)
    python = vn.helper_python(runtime)
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    package = runtime / "voice_mode"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "dictation.py").write_text(
        "import json, os, sys\n"
        f"run = {str(root / 'run')!r}\n"
        "found = sorted(os.listdir(run)) if os.path.isdir(run) else None\n"
        "with open(os.path.join(os.getcwd(), 'seen.json'), 'w') as f:\n"
        f"    keys = {sorted(_SEEN_KEYS)!r}\n"
        "    env = {k: os.environ[k] for k in keys if k in os.environ}\n"
        "    json.dump({'argv': sys.argv, 'env': env, 'run': found}, f)\n"
        f"sys.exit({code})\n")
    return runtime


def test_dictate_run_runs_the_runtimes_helper_and_exits_with_its_code(vn, home, tmp_path, monkeypatch, dictating):
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root, code=7)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    assert vn.dictate_run(root) == 7
    seen = json.loads((runtime / "seen.json").read_text())
    assert seen["argv"][1:] == ["--log", str(root / "run" / "dictation.log")]
    assert seen["argv"][0].endswith(str(Path("voice_mode") / "dictation.py"))


def test_dictate_run_logs_how_the_helper_ended(vn, home, tmp_path, monkeypatch, dictating):
    """pythonw has no stderr: the exit code is the one trace of a helper that ended (Task 8b)."""
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root, code=3)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    assert vn.dictate_run(root) == 3
    log = (root / "run" / "dictation.log").read_text(encoding="utf-8").splitlines()
    assert any(line.endswith("voicemode-local: the dictation helper ended (exit code 3).") for line in log)


def test_dictate_run_logs_a_clean_end_too(vn, home, tmp_path, monkeypatch, dictating):
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root, code=0)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    assert vn.dictate_run(root) == 0
    assert (root / "run" / "dictation.log").read_text(encoding="utf-8").rstrip().endswith(
        "the dictation helper ended (exit code 0).")


def test_the_helper_python_is_pythonw_on_windows(vn, tmp_path, monkeypatch):
    runtime = tmp_path / "runtime" / "abc"
    monkeypatch.setattr(vn, "WINDOWS", True)
    assert vn.helper_python(runtime) == runtime / ".venv/Scripts/pythonw.exe"
    assert vn.dictation_command(tmp_path, runtime) == [
        str(runtime / ".venv/Scripts/pythonw.exe"), "-m", "voice_mode.dictation",
        "--log", str(tmp_path / "run" / "dictation.log")]


def test_dictate_run_command_line_holds_no_setting_values_and_no_words(vn, home, tmp_path, monkeypatch, dictating):
    """Settings reach the helper through its environment only (Global Constraints: nothing of
    the settings or of what is dictated on a command line)."""
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    secret = {"VOICEMODE_DICTATE_KEY": "ctrl+alt+f9", "VOICEMODE_DICTATE_VOICE_HOME": "/wsl/voicehome",
              "VOICEMODE_DICTATE_STT_URLS": "http://127.0.0.1:2022/v1", "VOICEMODE_PTT_KEY": "f8"}
    for name, value in secret.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.delenv("VOICEMODE_STT_BASE_URLS", raising=False)   # none set here: none added
    calls = []
    real_popen = vn.subprocess.Popen
    monkeypatch.setattr(vn.subprocess, "Popen", lambda argv, **kw: calls.append(list(argv)) or real_popen(argv, **kw))
    assert vn.dictate_run(root) == 0
    assert calls == [vn.dictation_command(root, runtime)]   # exit 0: not started again
    line = " ".join(calls[0])
    for value in secret.values():
        assert value not in line
    assert calls[0][1:] == ["-m", "voice_mode.dictation", "--log", str(root / "run" / "dictation.log")]
    env = json.loads((runtime / "seen.json").read_text())["env"]
    for name, value in secret.items():
        assert env[name] == value                       # the environment carries them
    assert "HTTPS_PROXY" not in env and "https_proxy" not in env
    assert "127.0.0.1" in env["NO_PROXY"]
    command = json.loads(env["VOICEMODE_DICTATE_STT_COMMAND"])
    assert command[1:] == [str(vn.SCRIPT), "serve", "--stt-only"]
    assert env["VOICEMODE_NATIVE_ROOT"] == str(root)
    # The helper's own speech-server order (dictation_speech.candidates) is not overridden.
    assert "VOICEMODE_STT_BASE_URLS" not in env


def test_dictate_run_starts_the_helper_with_no_voice_host_no_lease_and_no_pill(vn, home, tmp_path, monkeypatch):
    root = tmp_path / "root"
    runtime = _helper_runtime(vn, root)
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    _env_file(home, "VOICEMODE_DICTATE=on\nVOICEMODE_PILL=true\n")
    never = lambda *a, **k: pytest.fail("dictate run started a voice host, a service or the pill")  # noqa: E731
    monkeypatch.setattr(sv_host, "start_host", never)
    monkeypatch.setattr(vn, "ensure_speech", never)
    monkeypatch.setattr(vn, "start_pill", never)
    assert vn.dictate_run(root) == 0
    seen = json.loads((runtime / "seen.json").read_text())
    # No state, lease, host or modes file: only the helper's own record (Task 7), gone after.
    assert set(seen["run"] or []) <= {vn.DICTATION_RECORDS}
    after = sorted(p.name for p in (root / "run").iterdir()) if (root / "run").exists() else []
    assert set(after) <= {"dictation.log", vn.DICTATION_RECORDS}
    assert not list((root / "run" / vn.DICTATION_RECORDS).iterdir()) if (root / "run" / vn.DICTATION_RECORDS).exists() else True
    assert not (root / "active.json").exists()          # nothing selected or written


# -- the dictation helper's own speech recognition (dictation standalone, Task 4) -----------------

def test_runtime_environment_names_the_stt_only_serve_command_for_dictation(vn, tmp_path, monkeypatch):
    """The dictation helper starts native STT through `serve --stt-only`: a lease holder whose
    command keeps `voicemode_native.py serve` together, so every host (also one started before
    this change) sees the lease as live."""
    from vml_profiles import claude as profile_values
    runtime = tmp_path / "root" / "runtime" / "abc"
    python = str(vn.venv_program(runtime, "python"))
    command = json.loads(vn.runtime_environment(runtime)["VOICEMODE_DICTATE_STT_COMMAND"])
    assert command == [python, str(vn.SCRIPT), "serve", "--stt-only"]
    assert any(marker in " ".join(command) for marker in profile_values.LEASE_MARKERS)
    monkeypatch.setattr(vn, "ALLOW_OUTSIDE", True)
    command = json.loads(vn.runtime_environment(runtime)["VOICEMODE_DICTATE_STT_COMMAND"])
    assert command == [python, str(vn.SCRIPT), "serve", "--stt-only", "--allow-root-outside-profile"]


def _serve_world(vn, monkeypatch, tmp_path, ports):
    root = tmp_path / "root"
    runtime = _fake_runtime(vn, root)
    monkeypatch.setattr(vn, "manifest", lambda: ({}, "digest"))
    monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
    monkeypatch.setattr(vn, "check_models", lambda runtime: None)
    calls = []

    def ensure_services(profile, pid, hooks=None, resolved=None, kinds=None):
        calls.append(("ensure", kinds, sorted(profile.services)))
        return dict(ports), []
    monkeypatch.setattr(sv_services, "ensure_services", ensure_services)
    monkeypatch.setattr(sv_services, "release", lambda profile, pid: calls.append(("release", pid)) or [])
    monkeypatch.setattr(vn.sys, "stdin", __import__("io").StringIO(""))
    return root, calls


def test_serve_stt_only_leases_stt_alone_with_the_whole_profile_and_prints_its_port(
        vn, tmp_path, monkeypatch, capsys):
    root, calls = _serve_world(vn, monkeypatch, tmp_path, {"stt": 22023})
    assert vn.serve(root, only=("stt",)) == 0
    assert json.loads(capsys.readouterr().out) == {"stt": 22023}
    assert calls[0][:2] == ("ensure", ("stt",)) and {"tts", "stt"} <= set(calls[0][2])
    assert calls[-1][0] == "release"


def test_serve_stt_only_without_stt_fails_and_releases(vn, tmp_path, monkeypatch, capsys):
    root, calls = _serve_world(vn, monkeypatch, tmp_path, {})
    with pytest.raises(vn.VoiceError):
        vn.serve(root, only=("stt",))
    assert capsys.readouterr().out == ""
    assert calls[-1][0] == "release"


def test_stt_only_goes_with_serve_only(vn):
    with pytest.raises(SystemExit):
        vn.main(["launch", "--stt-only"])


def test_a_relaunch_under_the_runtime_python_keeps_stt_only(vn, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(vn, "native_root", lambda *a, **k: tmp_path)
    monkeypatch.setattr(vn, "restart_with_runtime_python", lambda root, args: seen.append(args) or 7)
    assert vn.main(["serve", "--stt-only"]) == 7
    assert seen == [["serve", "--stt-only"]]


# -- final review: a helper that dies, an update or uninstall while one runs ----------------------

class HelperRuns:
    """dictate run with fake helpers: each start takes the next exit code (the last one repeats) and
    the clock moves on by `lasts` seconds."""

    def __init__(self, vn, root, monkeypatch, codes, lasts=1.0, at_wait=None):
        self.vn, self.root, self.codes, self.lasts, self.at_wait = vn, root, list(codes), lasts, at_wait
        self.now, self.starts, self.terminated = 1000.0, 0, 0
        self.slept, self.at_sleep = [], None       # (starts so far, seconds) of each sleep
        runtime = _helper_runtime(vn, root)
        monkeypatch.setattr(vn, "configured_runtime", lambda root, expected: (runtime, True))
        monkeypatch.setattr(vn.subprocess, "Popen", self.popen)

    def popen(self, *args, **kwargs):
        runs = self
        runs.starts += 1
        assert runs.starts < 50, "started for ever"

        class Child:
            pid = 9000 + runs.starts

            def terminate(self):
                runs.terminated += 1

            def wait(self, timeout=None):
                runs.now += runs.lasts
                if runs.at_wait:
                    runs.at_wait(runs)
                return runs.codes.pop(0) if len(runs.codes) > 1 else runs.codes[0]
        return Child()

    def run(self):
        return self.vn.dictate_run(self.root, clock=lambda: self.now, sleep=self.sleep)

    def sleep(self, seconds):
        self.now += seconds
        self.slept.append((self.starts, seconds))
        if self.at_sleep:
            self.at_sleep(self)

    def log(self):
        return (self.root / "run" / "dictation.log").read_text(encoding="utf-8")


def test_dictate_run_starts_a_helper_that_died_again(vn, home, tmp_path, monkeypatch, dictating):
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [3221225477, 0])
    assert runs.run() == 0
    assert runs.starts == 2                                     # never again after exit 0
    assert "ended (exit code 3221225477)" in runs.log() and "ended (exit code 0)" in runs.log()
    assert "starting it again" in runs.log()


def test_dictate_run_starts_it_again_at_most_three_times_in_ten_minutes(vn, home, tmp_path, monkeypatch, dictating):
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [1])
    assert runs.run() == 1
    assert runs.starts == 4
    assert runs.log().count("ended (exit code 1)") == 4
    assert "not started again" in runs.log().splitlines()[-1] and "dictate on" in runs.log().splitlines()[-1]


def test_dictate_run_counts_only_the_last_ten_minutes(vn, home, tmp_path, monkeypatch, dictating):
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [1] * 8 + [0], lasts=300.0)
    assert runs.run() == 0                                      # one death every 5 minutes
    assert runs.starts == 9


def test_dictate_run_starts_nothing_again_after_dictate_off(vn, home, tmp_path, monkeypatch, dictating):
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [15],
                      at_wait=lambda runs: _env_file(home, "VOICEMODE_DICTATE=off\n"))
    assert runs.run() == 15
    assert runs.starts == 1
    assert "again" not in runs.log()


def test_dictate_run_pauses_before_it_starts_a_helper_again(vn, home, tmp_path, monkeypatch, dictating):
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [1, 1, 0])
    assert runs.run() == 0
    assert 2 <= vn.DICTATION_RESTART_PAUSE <= 5
    for start in (1, 2):
        assert sum(s for n, s in runs.slept if n == start) == pytest.approx(vn.DICTATION_RESTART_PAUSE, abs=0.01)
    assert {n for n, _ in runs.slept} == {1, 2}                 # none after the clean end


def test_dictate_off_ends_the_pause_at_once(vn, home, tmp_path, monkeypatch, dictating):
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [7])
    runs.at_sleep = lambda runs: _env_file(home, "VOICEMODE_DICTATE=off\n")
    assert runs.run() == 7
    assert runs.starts == 1
    assert len(runs.slept) == 1 and runs.slept[0][1] <= 0.5


def test_ctrl_c_during_the_pause_ends_dictate_run(vn, home, tmp_path, monkeypatch, dictating):
    def interrupt(runs):
        raise KeyboardInterrupt
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [7])
    runs.at_sleep = interrupt
    assert runs.run() == 130
    assert runs.starts == 1


@pytest.mark.parametrize("yes,ends,terminated", [(True, True, 0), (True, False, 1), (False, True, 1)])
def test_ctrl_c_in_dictate_run_asks_the_helper_first(vn, home, tmp_path, monkeypatch, dictating, yes, ends,
                                                     terminated):
    """On Windows terminate() is a hard end too."""
    asked, waits = [], []

    def wait(runs):
        waits.append(1)
        if len(waits) == 1:
            raise KeyboardInterrupt
        if len(waits) == 2 and yes and not ends:
            raise subprocess.TimeoutExpired("helper", 1)
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [0], at_wait=wait)
    monkeypatch.setattr(vn, "WINDOWS", True)
    monkeypatch.setattr(vn, "helper_python", lambda runtime: Path(sys.executable))
    monkeypatch.setattr(vn, "request_dictation_stop", lambda pid: asked.append(pid) or yes)
    assert runs.run() == 130
    assert (asked, runs.terminated, runs.starts) == ([9001], terminated, 1)


def test_dictate_off_while_the_helper_starts_ends_it(vn, home, tmp_path, monkeypatch, dictating):
    """dictate off looked for records before this one was written: the helper is ended here."""
    runs = HelperRuns(vn, tmp_path / "root", monkeypatch, [15])
    real = vn.atomic_write

    def write(path, data):
        real(path, data)
        _env_file(home, "VOICEMODE_DICTATE=off\n")
    monkeypatch.setattr(vn, "atomic_write", write)
    assert runs.run() == 15
    assert (runs.starts, runs.terminated) == (1, 1)


def _with_helper(vn, root, runtime, pid=70):
    for name in ("active", "helper", "old"):
        (root / "runtime" / name / ".venv").mkdir(parents=True)
    (root / "active.json").write_text("{}")
    folder = root / "run" / vn.DICTATION_RECORDS
    folder.mkdir(parents=True)
    record = {"pid": pid, "marker": "voice_mode.dictation"}
    if runtime is not None:
        record["runtime"] = str(root / "runtime" / runtime)
    (folder / f"{pid}.json").write_text(json.dumps(record))
    return folder / f"{pid}.json"


def _names(root):
    return sorted(p.name for p in (root / "runtime").iterdir())


@pytest.mark.parametrize("psutil", [True, False])
def test_prune_keeps_the_runtime_of_a_running_dictation_helper(vn, tmp_path, monkeypatch, capsys, psutil):
    root = tmp_path / "root"
    _with_helper(vn, root, "helper")
    if not psutil:                                              # setup under the user's Python
        monkeypatch.setattr(sv_procs, "require_psutil", lambda: Result("psutil_missing", "no psutil"))
    _fake_commands(monkeypatch, vn, lambda pid: "pythonw.exe -m voice_mode.dictation" if psutil else None)
    assert vn.prune_runtimes(root, "active") == ["old"]
    assert _names(root) == ["active", "helper"]
    vn.say_dictation_restart(root, root / "runtime" / "active")
    out = capsys.readouterr().out
    assert "dictate off" in out and "dictate on" in out and "previous version" in out


def test_prune_does_not_keep_the_runtime_of_a_helper_that_is_gone(vn, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    _with_helper(vn, root, "helper")
    _fake_commands(monkeypatch, vn, lambda pid: None)
    assert sorted(vn.prune_runtimes(root, "active")) == ["helper", "old"]
    vn.say_dictation_restart(root, root / "runtime" / "active")
    assert capsys.readouterr().out == ""


def test_prune_removes_nothing_while_a_helper_with_an_unnamed_runtime_runs(vn, tmp_path, monkeypatch, capsys):
    """A record written before the runtime was in it."""
    root = tmp_path / "root"
    _with_helper(vn, root, None)
    _fake_commands(monkeypatch, vn, lambda pid: "pythonw.exe -m voice_mode.dictation")
    assert vn.prune_runtimes(root, "active") == []
    assert "kept" in capsys.readouterr().err


def test_a_helper_on_the_active_runtime_needs_no_restart(vn, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    _with_helper(vn, root, "active")
    _fake_commands(monkeypatch, vn, lambda pid: "pythonw.exe -m voice_mode.dictation")
    vn.say_dictation_restart(root, root / "runtime" / "active")
    assert capsys.readouterr().out == ""


def test_setup_says_the_helper_must_be_restarted(vn):
    import inspect
    assert inspect.getsource(vn._setup_locked).count("say_dictation_restart(root, runtime)") == 2


@pytest.mark.parametrize("psutil", [True, False])
def test_remove_data_refuses_while_a_dictation_helper_is_recorded(vn, protected, monkeypatch, psutil):
    root = protected / "voicemode-local-native"
    record = _with_helper(vn, root, "active")
    if not psutil:
        monkeypatch.setattr(sv_procs, "require_psutil", lambda: Result("psutil_missing", "no psutil"))
    _fake_commands(monkeypatch, vn, lambda pid: "pythonw.exe -m voice_mode.dictation" if psutil else None)
    with pytest.raises(vn.VoiceError, match="dictation helper") as raised:
        vn.remove_data(root)
    assert "dictate off" in raised.value.next_step and str(record) in raised.value.next_step
    assert _names(root) == ["active", "helper", "old"]


def test_remove_data_goes_on_after_a_dead_helpers_record(vn, protected, monkeypatch):
    root = protected / "voicemode-local-native"
    _with_helper(vn, root, "active")
    _fake_commands(monkeypatch, vn, lambda pid: None)
    assert vn.remove_data(root) == 0 and not root.exists()


def test_dictate_off_leaves_the_sign_in_entry_of_another_install(vn, home, tmp_path, monkeypatch, capsys):
    d = Dictate(vn, home, tmp_path, monkeypatch)
    assert vn.switch(d.root, "dictation", "on") == 0
    before = d.entry.read_bytes()
    other = d.root.with_name("voicemode-local-native-2")        # its name begins with this root's
    assert vn.switch(other, "dictation", "off") == 0
    assert d.entry.read_bytes() == before
    assert "another install" in capsys.readouterr().out
    d.entry.write_bytes(before.replace(str(d.root).encode(), str(other).encode()))
    assert vn.switch(d.root, "dictation", "off") == 0
    assert d.entry.exists()
    d.entry.write_bytes(before)
    assert vn.switch(d.root, "dictation", "off") == 0
    assert not d.entry.exists()


def test_dictate_off_knows_its_entry_with_a_percent_in_the_path(vn, home, tmp_path, monkeypatch):
    d = Dictate(vn, home, tmp_path, monkeypatch, user="J\u00fcrgen 100%")
    vn.switch(d.root, "dictation", "on")
    assert vn.switch(d.root, "dictation", "off") == 0 and not d.entry.exists()
