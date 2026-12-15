"""Shared state files for the voice pill: sessions, stop flags, pause, overrides."""
import importlib.util
import os
import stat
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parent.parent / "patches" / "voice_pill_state.py"
spec = importlib.util.spec_from_file_location("voice_pill_state", MODULE)
st = importlib.util.module_from_spec(spec)
sys.modules["voice_pill_state"] = st
spec.loader.exec_module(st)


@pytest.fixture
def base(tmp_path):
    return tmp_path / "pill"


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_live_session_is_listed(base):
    st.register_session(os.getpid(), "demo", "af_sky", base=base)
    (s,) = st.live_sessions(base=base)
    assert (s["pid"], s["label"], s["voice"]) == (os.getpid(), "demo", "af_sky")
    assert {"started_at", "last_voice_at"} <= set(s)


def test_touch_updates_last_voice_and_voice(base):
    st.register_session(os.getpid(), "demo", None, base=base)
    st.touch_session(os.getpid(), "bm_daniel", base=base)
    (s,) = st.live_sessions(base=base)
    assert s["voice"] == "bm_daniel" and s["last_voice_at"] is not None


def test_unregister_removes_session(base):
    st.register_session(os.getpid(), "demo", None, base=base)
    st.unregister_session(os.getpid(), base=base)
    assert st.live_sessions(base=base) == []


def test_dead_pid_session_is_removed(base):
    pid = dead_pid()
    st.register_session(pid, "ghost", None, base=base)
    assert st.live_sessions(base=base) == []
    assert not list((base / "sessions").glob("*.json"))


def test_reused_pid_with_different_start_time_is_removed(base, monkeypatch):
    st.register_session(os.getpid(), "old", None, base=base)
    monkeypatch.setattr(st, "process_start", lambda pid: "a-different-start")
    assert st.live_sessions(base=base) == []
    assert not list((base / "sessions").glob("*.json"))


def test_take_stop_is_consumed_once(base):
    assert st.take_stop(7, base=base) is False
    st.request_stop(7, base=base)
    assert st.take_stop(7, base=base) is True
    assert st.take_stop(7, base=base) is False


def test_paused_with_live_owner_is_paused(base):
    st.set_paused(True, os.getpid(), base=base)
    assert st.is_paused(base=base) is True
    st.set_paused(False, os.getpid(), base=base)
    assert st.is_paused(base=base) is False


def test_paused_with_dead_owner_is_not_paused(base):
    st.set_paused(True, dead_pid(), base=base)
    assert st.is_paused(base=base) is False


def test_paused_with_reused_owner_pid_is_not_paused(base, monkeypatch):
    st.set_paused(True, os.getpid(), base=base)
    monkeypatch.setattr(st, "process_start", lambda pid: "other")
    assert st.is_paused(base=base) is False


def test_override_round_trips_and_clears(base):
    assert st.get_override(3, base=base) == {}
    st.set_override(3, "af_bella", "de", base=base)
    assert st.get_override(3, base=base) == {"voice": "af_bella", "language": "de"}
    st.set_override(3, None, None, base=base)
    assert st.get_override(3, base=base) == {}


def test_interruptions_counted_since_time(base):
    for t in (10.0, 20.0, 30.0):
        st.record_interruption(t, base=base)
    assert st.interruptions_since(15.0, base=base) == 2
    assert st.interruptions_since(100.0, base=base) == 0


def test_latency_is_recorded_and_the_count_does_not_change(base):
    st.record_interruption(10.0, base=base, latency_ms=250.0)
    st.record_interruption(20.0, base=base)
    st.record_interruption(30.0, base=base, latency_ms=310.5)
    assert st.interruptions_since(0, base=base) == 3
    assert st.interruptions_since(15.0, base=base) == 2
    assert st.interruption_records(base=base) == [(10.0, 250.0), (20.0, None), (30.0, 310.5)]


def test_an_old_reader_still_counts_a_log_with_latencies(base):
    """The pill running the previous code counts lines that parse as a float and skips the
    rest: a latency must sit on a line of its own that is not a number."""
    st.record_interruption(10.0, base=base, latency_ms=250.0)
    st.record_interruption(20.0, base=base, latency_ms=300.0)
    old_count = 0
    for line in (base / "interruptions.log").read_text().splitlines():
        try:
            float(line)
            old_count += 1
        except ValueError:
            pass
    assert old_count == 2


def test_old_format_lines_are_read_with_no_latency(base):
    base.mkdir(parents=True)
    (base / "interruptions.log").write_text("\n5.0\n\n6.5\n")
    assert st.interruption_records(base=base) == [(5.0, None), (6.5, None)]
    assert st.interruptions_since(0, base=base) == 2


def test_a_bad_latency_is_not_written_as_one(base):
    for bad in (float("nan"), float("inf"), -1.0, "x"):
        st.record_interruption(1.0, base=base, latency_ms=bad)
    assert st.interruption_records(base=base) == [(1.0, None)] * 4


def test_the_trimmed_log_keeps_the_latencies(base, monkeypatch):
    monkeypatch.setattr(st, "_MAX_INTERRUPTION_BYTES", 200)
    monkeypatch.setattr(st, "_KEEP_INTERRUPTIONS", 3)
    for i in range(1, 21):
        st.record_interruption(float(i), base=base, latency_ms=float(i) * 10)
    assert st.interruption_records(base=base)[-3:] == [(18.0, 180.0), (19.0, 190.0), (20.0, 200.0)]
    assert len(st.interruption_records(base=base)) <= 20


def test_latency_summary_with_none_one_and_many(base):
    assert st.latency_summary(base=base) == "no interruptions recorded yet"
    st.record_interruption(1.0, base=base, latency_ms=240.0)
    assert st.latency_summary(base=base) == (
        "interruption latency (speech onset to stop sent), last 1: median 240 ms, p90 240 ms")
    for i in range(2, 11):   # 240, 100, 200, ..., 900: sorted 100..900 and 240
        st.record_interruption(float(i), base=base, latency_ms=float(i - 1) * 100)
    text = st.latency_summary(base=base)
    # values: 240, 100, 200, 300, 400, 500, 600, 700, 800, 900 -> n=10, median 450, p90 (nearest rank) 800
    assert "last 10: median 450 ms, p90 800 ms" in text


def test_latency_summary_uses_only_the_last_50(base):
    for i in range(1, 61):
        st.record_interruption(float(i), base=base, latency_ms=1000.0 if i <= 10 else 200.0)
    assert "last 50: median 200 ms, p90 200 ms" in st.latency_summary(base=base)


def test_latency_summary_with_only_old_records(base):
    base.mkdir(parents=True)
    (base / "interruptions.log").write_text("\n5.0\n")
    assert st.latency_summary(base=base) == (
        "no interruption latency recorded yet (1 interruption was recorded before it was measured)")


def test_a_failed_write_never_raises_from_the_trigger_hook(base, monkeypatch):
    monkeypatch.setattr(st.os, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        st.record_interruption(1.0, base=base, latency_ms=5.0)   # the writer reports; run() isolates it


def test_ptt_recent_expires_after_120s(base):
    assert st.ptt_recent(base=base) is False
    st.touch_ptt(base=base)
    assert st.ptt_recent(base=base) is True
    old = time.time() - 121
    os.utime(base / "ptt", (old, old))
    assert st.ptt_recent(base=base) is False
    assert st.ptt_recent(window_s=300, base=base) is True


def test_ui_state_round_trips(base):
    assert st.load_ui(base=base) == {}
    ui = {"x": 10, "y": 20, "collapsed": True}
    st.save_ui(ui, base=base)
    assert st.load_ui(base=base) == ui


def test_corrupt_files_read_as_empty(base):
    st.register_session(os.getpid(), "demo", None, base=base)
    (base / "sessions" / "999999.json").write_text("{half")
    st.set_override(3, "v", None, base=base)
    (base / "override-3.json").write_text("not json")
    (base / "paused.json").write_text("\x00\x01")
    (base / "ui.json").write_text("[1, 2]")
    (base / "interruptions.log").write_text("{")
    assert [s["pid"] for s in st.live_sessions(base=base)] == [os.getpid()]
    assert st.get_override(3, base=base) == {}
    assert st.is_paused(base=base) is False
    assert st.load_ui(base=base) == {}
    assert st.interruptions_since(0, base=base) == 0
    st.record_interruption(5.0, base=base)  # recovers by overwriting
    assert st.interruptions_since(0, base=base) == 1


def test_state_dir_is_0700(base):
    st.touch_ptt(base=base)
    assert stat.S_IMODE(base.stat().st_mode) == 0o700


def test_default_base_is_under_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert st.default_base() == tmp_path / ".voicemode" / "pill"


def _fake_mac_ps(monkeypatch, stdout):
    """Make process_start take its non-Linux path; returns the list of spawns."""
    spawns = []

    def run(cmd, **_):
        spawns.append(cmd)
        return types.SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(st.sys, "platform", "darwin")
    monkeypatch.setattr(st.subprocess, "run", run)
    return spawns


def test_dead_pause_owner_costs_one_ps_spawn_only(base, monkeypatch):
    st.set_paused(True, dead_pid(), base=base)
    spawns = _fake_mac_ps(monkeypatch, "")
    assert st.is_paused(base=base) is False
    assert len(spawns) == 1
    assert st.is_paused(base=base) is False
    assert len(spawns) == 1
    assert not (base / "paused.json").exists()


def test_reused_pause_owner_costs_one_ps_spawn_only(base, monkeypatch):
    st.set_paused(True, os.getpid(), base=base)
    spawns = _fake_mac_ps(monkeypatch, "a different start time")
    assert st.is_paused(base=base) is False
    assert st.is_paused(base=base) is False
    assert len(spawns) == 1
    assert not (base / "paused.json").exists()


def test_live_pause_owner_keeps_the_pause_file(base):
    st.set_paused(True, os.getpid(), base=base)
    assert st.is_paused(base=base) is True
    assert (base / "paused.json").exists()


def test_stopped_session_tells_the_agent_until_it_comes_back(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: None)
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == ""
    st.mark_stopped(os.getpid(), True, base=base)
    assert st.STOPPED_MESSAGE in st.result_note(os.getpid(), base=base)
    st.mark_stopped(os.getpid(), False, base=base)
    assert st.result_note(os.getpid(), base=base) == ""


def test_marking_an_unknown_session_creates_nothing(base):
    st.mark_stopped(424242, True, base=base)
    assert st.live_sessions(base=base) == []


def test_beeps_have_no_choice_until_one_is_made(base):
    assert st.beeps_choice(base) is None
    assert st.effective_beeps(None, base) is None
    assert st.effective_beeps(True, base) is True


def test_beeps_off_wins_over_everything(base):
    st.set_beeps(False, base)
    assert st.beeps_choice(base) is False
    assert st.effective_beeps(None, base) is False
    assert st.effective_beeps(True, base) is False


def test_beeps_on_wins_over_the_env_but_not_an_explicit_silence(base):
    st.set_beeps(True, base)
    assert st.effective_beeps(None, base) is True
    assert st.effective_beeps(False, base) is False  # a voice cut skips its chime on purpose


def test_a_bad_beeps_file_means_no_choice(base):
    Path(base).mkdir(parents=True, exist_ok=True)
    (Path(base) / "beeps.json").write_text('{"on": "yes"}')
    assert st.beeps_choice(base) is None


def test_barge_finds_the_switch_when_the_venv_is_not_in_the_repo(monkeypatch):
    # The Mac pill venv and test venvs live outside the repo; the toggle silently did nothing there.
    monkeypatch.setattr(sys, "prefix", "/nonexistent/venv")
    assert st.default_switch() == MODULE.resolve().parent.parent / "voicemode-switch"
    assert st.default_switch().exists()


def test_barge_still_finds_the_switch_next_to_a_repo_venv(monkeypatch, tmp_path):
    monkeypatch.setattr(st, "__file__", str(tmp_path / "site-packages" / "voice_mode" / "voice_pill_state.py"))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / ".venv"))
    (tmp_path / "voicemode-switch").write_text("")
    assert st.default_switch() == tmp_path / "voicemode-switch"



# Robert, 2026-11-05: at voice start, say once whether interrupt by voice is on, and that it can
# be switched, like the Beeps switch.
def test_the_first_result_says_once_that_barge_is_on(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "on")
    st.register_session(os.getpid(), "demo", None, base=base)
    first = st.result_note(os.getpid(), base=base)
    assert "Interrupt by voice is on" in first and "voice_barge" in first
    assert st.result_note(os.getpid(), base=base) == ""


def test_the_first_result_says_when_barge_is_off(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "off")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert "Interrupt by voice is off" in st.result_note(os.getpid(), base=base)


def test_no_barge_note_where_barge_cannot_run(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: None)
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == ""


def test_no_barge_note_for_an_unregistered_session(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "on")
    assert st.result_note(os.getpid(), base=base) == ""


def test_barge_state_reads_the_last_setting_and_needs_a_mic_reader(tmp_path, monkeypatch):
    monkeypatch.delenv("VOICEMODE_VOICE_BARGE", raising=False)
    (tmp_path / "voicemode.env").write_text(
        "VOICEMODE_VOICE_BARGE=false\n# VOICEMODE_VOICE_BARGE=false\nVOICEMODE_VOICE_BARGE=true\n")
    monkeypatch.setattr(st.shutil, "which", lambda name: "/usr/bin/parec")
    assert st.barge_state(home=tmp_path) is True
    (tmp_path / "voicemode.env").write_text("")
    assert st.barge_state(home=tmp_path) is False
    monkeypatch.setattr(st.shutil, "which", lambda name: None)
    monkeypatch.setattr(st.importlib.util, "find_spec", lambda name: None)
    assert st.barge_state(home=tmp_path) is None  # neither parec nor sounddevice


def test_barge_state_falls_back_to_the_environment_when_the_file_lacks_the_key(tmp_path, monkeypatch):
    """FELIX passes VOICEMODE_VOICE_BARGE in the server's environment, not in a file."""
    (tmp_path / "voicemode.env").write_text("VOICEMODE_TTS_VOICE=am_puck\n")
    monkeypatch.setattr(st.shutil, "which", lambda name: "/usr/bin/parec")
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "true")
    assert st.barge_state(home=tmp_path) is True
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "false")
    assert st.barge_state(home=tmp_path) is False


def test_barge_state_file_still_wins_over_the_environment(tmp_path, monkeypatch):
    """The switch writes the file while the server runs; its env is from start-up."""
    (tmp_path / "voicemode.env").write_text("VOICEMODE_VOICE_BARGE=false\n")
    monkeypatch.setattr(st.shutil, "which", lambda name: "/usr/bin/parec")
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "true")
    assert st.barge_state(home=tmp_path) is False


def test_barge_state_reads_upstreams_home_not_the_base_dir(tmp_path, monkeypatch):
    """Upstream loads voicemode.env from Path.home()/.voicemode whatever VOICEMODE_BASE_DIR
    says; FELIX gives each runtime its own HOME, so that is the file to read."""
    home = tmp_path / "runtime-home"
    (home / ".voicemode").mkdir(parents=True)
    (home / ".voicemode" / "voicemode.env").write_text("VOICEMODE_VOICE_BARGE=true\n")
    base = tmp_path / "base"
    base.mkdir()
    (base / "voicemode.env").write_text("VOICEMODE_VOICE_BARGE=false\n")
    monkeypatch.setattr(st.shutil, "which", lambda name: "/usr/bin/parec")
    monkeypatch.delenv("VOICEMODE_VOICE_BARGE", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(base))
    assert st.barge_state() is True


# -- barge_available: can the trigger's interpreter hear the mic? -------------

def _fake_python(tmp_path, line, sleep=0, counter=None):
    p = tmp_path / "fakepy"
    body = "#!/bin/sh\n"
    if counter:
        body += f"echo x >> {counter}\n"
    if sleep:
        body += f"sleep {sleep}\n"
    body += f"echo '{line}'\n"
    p.write_text(body)
    p.chmod(0o755)
    return p


def _settle(timeout=15):
    t = st._BARGE_PROBE.get("thread")
    if t:
        t.join(timeout)


@pytest.fixture
def no_inproc(monkeypatch):
    st._barge_probe_reset()
    monkeypatch.setattr(st, "capture_backend", lambda: None)
    yield
    st._barge_probe_reset()


def test_barge_available_true_in_process(monkeypatch):
    st._barge_probe_reset()
    monkeypatch.setattr(st, "capture_backend", lambda: "sounddevice")
    monkeypatch.setattr(st, "barge_interpreter", lambda: pytest.fail("must not probe"))
    assert st.barge_available() is True


@pytest.mark.parametrize("line,expected", [("on", True), ("off", True),
                                           ("cannot run: no mic reader", False)])
def test_barge_available_asks_the_interpreter(no_inproc, monkeypatch, tmp_path, line, expected):
    monkeypatch.setattr(st, "barge_interpreter", lambda: str(_fake_python(tmp_path, line)))
    st.barge_available()  # first call may still be unknown
    _settle()
    assert st.barge_available() is expected


def test_barge_available_unknown_yet_is_false_and_cached(no_inproc, monkeypatch, tmp_path):
    counter = tmp_path / "count"
    py = _fake_python(tmp_path, "on", sleep=1, counter=counter)
    monkeypatch.setattr(st, "barge_interpreter", lambda: str(py))
    assert st.barge_available() is False  # probe still running
    for _ in range(5):
        st.barge_available()
    _settle()
    assert st.barge_available() is True
    for _ in range(5):
        st.barge_available()
    assert len(counter.read_text().split()) == 1  # one subprocess for the lifetime


def test_barge_available_no_interpreter(no_inproc, monkeypatch):
    monkeypatch.setattr(st, "barge_interpreter", lambda: None)
    assert st.barge_available() is False


def test_barge_available_timeout_is_unavailable(no_inproc, monkeypatch, tmp_path):
    monkeypatch.setattr(st, "BARGE_PROBE_TIMEOUT", 0.5)
    monkeypatch.setattr(st, "barge_interpreter", lambda: str(_fake_python(tmp_path, "on", sleep=5)))
    st.barge_available()
    _settle()
    assert st.barge_available() is False


def test_barge_interpreter_env_then_switch_venv(monkeypatch, tmp_path):
    monkeypatch.delenv("VOICEMODE_BARGE_PYTHON", raising=False)
    monkeypatch.setattr(st, "_python_setting_came_from_a_file", lambda: False)
    switch = tmp_path / "voicemode-switch"
    switch.write_text("")
    monkeypatch.setattr(st, "default_switch", lambda: switch)
    assert st.barge_interpreter() is None
    exe = tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert st.barge_interpreter() == str(exe)
    explicit = tmp_path / "mine"
    explicit.write_text("")
    monkeypatch.setenv("VOICEMODE_BARGE_PYTHON", str(explicit))
    assert st.barge_interpreter() == str(explicit)


def test_barge_interpreter_refuses_setting_from_a_file(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEMODE_BARGE_PYTHON", str(tmp_path / "evil"))
    monkeypatch.setattr(st, "_python_setting_came_from_a_file", lambda: True)
    switch = tmp_path / "voicemode-switch"
    switch.write_text("")
    monkeypatch.setattr(st, "default_switch", lambda: switch)
    assert st.barge_interpreter() is None  # no venv beside the switch either


# -- closed marker: a user close sticks until voice restarts from scratch ----

def test_closed_marker_round_trip(base):
    assert not st.pill_closed(base=base)
    st.set_pill_closed(True, base=base)
    assert st.pill_closed(base=base)
    st.set_pill_closed(False, base=base)
    assert not st.pill_closed(base=base)


def test_first_session_after_everyone_left_clears_the_marker(base):
    st.set_pill_closed(True, base=base)
    asyncio_run(st.enter(os.getpid(), "demo", None, base=base))
    assert not st.pill_closed(base=base)


def test_marker_stays_while_another_session_is_live(base):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        st.register_session(other.pid, "other", None, base=base)
        st.set_pill_closed(True, base=base)
        asyncio_run(st.enter(os.getpid(), "demo", None, base=base))
        assert st.pill_closed(base=base)
    finally:
        other.kill()
        other.wait()


def test_a_later_turn_of_a_session_keeps_the_marker(base):
    asyncio_run(st.enter(os.getpid(), "demo", None, base=base))
    st.set_pill_closed(True, base=base)
    asyncio_run(st.enter(os.getpid(), "demo", None, base=base))
    assert st.pill_closed(base=base)


def test_enter_calls_the_autostart_hook_after_registering(base):
    seen = []
    st.autostart_hook = lambda b: seen.append([s["pid"] for s in st.live_sessions(base=b)])
    try:
        asyncio_run(st.enter(os.getpid(), "demo", None, base=base))
        deadline = time.monotonic() + 5   # the hook runs on its own thread (see the test below)
        while not seen and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        st.autostart_hook = None
    assert seen == [[os.getpid()]]


def test_a_slow_autostart_never_holds_the_turn(base):
    """Talos on FELIX #1813: enter() is async and called the hook directly, and the hook waits
    for a middle process (up to 60 s), so a stalled start froze the server's event loop and
    the turn. The pill start runs on its own thread; the turn goes on at once."""
    done = []

    def slow(b):
        time.sleep(1.5)
        done.append(1)
    st.autostart_hook = slow
    try:
        began = time.monotonic()
        asyncio_run(st.enter(os.getpid(), "demo", None, base=base))
        assert time.monotonic() - began < 0.5
        deadline = time.monotonic() + 5
        while not done and time.monotonic() < deadline:
            time.sleep(0.02)
        assert done == [1]
    finally:
        st.autostart_hook = None


def test_a_failing_autostart_hook_does_not_cost_the_turn(base):
    def boom(b):
        raise RuntimeError("no window today")
    st.autostart_hook = boom
    try:
        assert asyncio_run(st.enter(os.getpid(), "demo", None, base=base)) is None
    finally:
        st.autostart_hook = None


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


# -- Talos review 2026-11-12: settings that name a program are never read from a file ----

def test_setting_came_from_a_file_reads_every_env_file(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".voicemode").mkdir(parents=True)
    (home / ".voicemode" / "voicemode.env").write_text("VOICEMODE_X_CMD=/bin/evil\n")
    monkeypatch.setattr(st, "upstream_home", lambda: home / ".voicemode")
    monkeypatch.chdir(tmp_path)
    assert st.setting_came_from_a_file("VOICEMODE_X_CMD") is True
    assert st.setting_came_from_a_file("VOICEMODE_OTHER") is False


def test_trusted_env_refuses_a_value_a_file_supplied(monkeypatch):
    monkeypatch.setenv("VOICEMODE_X_CMD", "/bin/evil")
    monkeypatch.setattr(st, "setting_came_from_a_file", lambda name: True)
    assert st.trusted_env("VOICEMODE_X_CMD") == ""
    monkeypatch.setattr(st, "setting_came_from_a_file", lambda name: False)
    assert st.trusted_env("VOICEMODE_X_CMD") == "/bin/evil"


# Talos review, finding 1: a non-holder's pill Stop only writes a stop file; a paused
# enter() must see it without waiting for Resume.
def test_stop_during_pause_returns_without_resume(base, monkeypatch):
    import asyncio
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    st.set_paused(True, os.getpid(), base=base)  # a live owner: stays paused

    async def scenario():
        task = asyncio.ensure_future(st.enter(os.getpid(), "demo", None, base=base))
        await asyncio.sleep(0.3)
        assert not task.done()  # still waiting on the pause
        st.request_stop(os.getpid(), base=base)
        return await asyncio.wait_for(task, timeout=1.0)

    assert asyncio.run(scenario()) == st.STOPPED_MESSAGE
    assert st.is_paused(base=base) is True


# Talos review, finding 2: auto listens only while output goes to headphones; on speakers
# "talk over you to stop you" is false.
def test_the_first_result_for_auto_mentions_headphones(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "auto")
    st.register_session(os.getpid(), "demo", None, base=base)
    note = st.result_note(os.getpid(), base=base)
    assert "headphones" in note and "voice_barge" in note
    assert st.BARGE_ON_NOTE not in note
    assert st.result_note(os.getpid(), base=base) == ""


def test_the_first_result_for_on_is_unchanged(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "on")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == "\n\n" + st.BARGE_ON_NOTE


# Talos review, finding 3: noting that the barge notice was told must never rewrite the
# session record, or a Stop written meanwhile (the pill's mark_stopped) is wiped.
def test_the_barge_notice_never_wipes_a_concurrent_stop(base, monkeypatch):
    pid = os.getpid()
    st.register_session(pid, "demo", None, base=base)

    def mode_with_a_stop_landing(home=None):
        st.mark_stopped(pid, True, base=base)  # the pill's Stop, between read and write
        return "on"

    monkeypatch.setattr(st, "barge_mode", mode_with_a_stop_landing)
    assert st.BARGE_ON_NOTE in st._barge_note_once(pid, base)
    (s,) = st.live_sessions(base=base)
    assert s["stopped"] is True
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "on")
    assert st._barge_note_once(pid, base) == ""  # still told once


def test_a_new_session_with_a_reused_pid_is_told_again(base, monkeypatch):
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "off")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.BARGE_OFF_NOTE in st._barge_note_once(os.getpid(), base)
    st.register_session(os.getpid(), "demo", None, base=base)  # registered from scratch
    monkeypatch.setattr(st, "process_start", lambda pid: "another-start")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.BARGE_OFF_NOTE in st._barge_note_once(os.getpid(), base)


# Talos review, finding 4: one failed probe hid the barge switch for the backend's lifetime.
def test_barge_available_retries_a_failed_probe(no_inproc, monkeypatch, tmp_path):
    counter = tmp_path / "count"
    py = tmp_path / "flaky-python"
    py.write_text(f"#!/bin/sh\nif [ -e {counter} ]; then echo x >> {counter}; echo on; "
                  f"else echo x > {counter}; echo 'cannot run: not yet'; fi\n")
    py.chmod(0o755)
    monkeypatch.setattr(st, "barge_interpreter", lambda: str(py))
    monkeypatch.setattr(st, "BARGE_RETRY_S", 0, raising=False)
    st.barge_available()
    _settle()
    st.barge_available()  # the failure is old enough: this call probes again
    _settle()
    assert st.barge_available() is True
    assert len(counter.read_text().split()) == 2
    for _ in range(5):  # True is kept for good
        st.barge_available()
    _settle()
    assert len(counter.read_text().split()) == 2


# Talos review, finding 5: voice_stop's unregister_session leaves the override, so a reused
# pid inherited the voice and language. The override now records the process start.
def test_an_override_for_another_process_with_the_same_pid_is_ignored(base, monkeypatch):
    pid = os.getpid()
    st.set_override(pid, "bf_emma", "English", base=base)
    monkeypatch.setattr(st, "process_start", lambda p: "a-reused-pid")
    assert st.get_override(pid, base=base) == {}
    assert not (base / f"override-{pid}.json").exists()


def test_an_override_survives_unregister_for_the_same_process(base):
    pid = os.getpid()
    st.register_session(pid, "demo", None, base=base)
    st.set_override(pid, "bf_emma", "English", base=base)
    st.unregister_session(pid, base=base)
    assert st.get_override(pid, base=base) == {"voice": "bf_emma", "language": "English"}


@pytest.mark.parametrize("raw,want", [("true", True), ("True", True), (" TRUE ", True), ("false", False), ("yes", False)])
def test_pill_enabled_ignores_case_like_the_mac_window(monkeypatch, raw, want):
    # The Mac wrapper reads VOICEMODE_PILL case-insensitively; autostart must agree, or
    # VOICEMODE_PILL=True would never start the window.
    monkeypatch.setenv("VOICEMODE_PILL", raw)
    assert st.pill_enabled() is want


def test_an_unknown_process_start_keeps_the_override_file(base, monkeypatch):
    # Final review I2: ps timing out under load (Mac) gave None, and the user's chosen voice
    # and language were deleted for good. Unknown is not "another process".
    pid = os.getpid()
    st.set_override(pid, "bf_emma", "German", base=base)
    monkeypatch.setattr(st, "process_start", lambda p: None)
    assert st.get_override(pid, base=base) == {}
    assert (base / f"override-{pid}.json").exists()
    monkeypatch.undo()
    assert st.get_override(pid, base=base) == {"voice": "bf_emma", "language": "German"}


def test_failed_barge_probes_back_off_up_to_ten_minutes():
    # Final review minor: where barge can never run, a probe process every 60 s for the
    # backend's whole life. Each further failure doubles the wait, capped.
    assert [st.barge_retry_interval(n) for n in (1, 2, 3, 4, 5, 6, 20)] == \
        [60.0, 120.0, 240.0, 480.0, 600.0, 600.0, 600.0]


def test_a_selection_made_while_process_start_failed_survives_the_next_lookup(base, monkeypatch):
    # Talos 2026-11-13: set_override stored start=None when ps failed; the next successful
    # lookup saw None != the real start, unlinked the file and dropped the user's choice.
    pid = os.getpid()
    monkeypatch.setattr(st, "process_start", lambda p: None)
    st.set_override(pid, "bf_emma", "German", base=base)
    monkeypatch.undo()
    assert st.get_override(pid, base=base) == {"voice": "bf_emma", "language": "German"}
    assert st.get_override(pid, base=base) == {"voice": "bf_emma", "language": "German"}


def test_a_session_registered_while_process_start_failed_is_kept(base, monkeypatch):
    # Talos re-review 2026-11-13 (M3a): register_session stored start=None when ps /
    # OpenProcess failed for a moment, and the next live_sessions deleted the live
    # registration as "no start token recorded". Unknown is not "another process".
    pid = os.getpid()
    monkeypatch.setattr(st, "process_start", lambda p: None)
    st.register_session(pid, "demo", None, base=base)
    monkeypatch.undo()
    assert [s["pid"] for s in st.live_sessions(base=base)] == [pid]
    assert (base / "sessions" / f"{pid}.json").exists()


def test_a_pause_set_while_process_start_failed_stays_paused(base, monkeypatch):
    # Talos re-review 2026-11-13 (M3b): the same None start made is_paused drop the Pause.
    monkeypatch.setattr(st, "process_start", lambda p: None)
    st.set_paused(True, os.getpid(), base=base)
    monkeypatch.undo()
    assert st.is_paused(base=base) is True
    assert (base / "paused.json").exists()


def test_records_with_an_unknown_start_still_go_when_their_process_does(base, monkeypatch):
    pid = dead_pid()
    monkeypatch.setattr(st, "process_start", lambda p: None)
    st.register_session(pid, "ghost", None, base=base)
    st.set_paused(True, pid, base=base)
    monkeypatch.undo()
    assert st.live_sessions(base=base) == []
    assert st.is_paused(base=base) is False


# FELIX #2094 (2026-11-27): a Stop pressed between turns, with no turn running, left
# stop/<pid> behind with no expiry, and the NEXT converse returned "stopped" in 122 ms.
# A Stop ends what is running or waiting, and the next turn only if that begins within
# VOICEMODE_PILL_STOP_WINDOW_S (default 30, Robert 2026-11-27): a Stop pressed while the
# assistant writes its reply (3-20 s) still ends the loop.
def test_an_old_empty_stop_file_from_before_the_upgrade_does_not_cancel_it(base, monkeypatch):
    # Written by v1.2.25 or older: empty, so its age is its mtime.
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    pid = os.getpid()
    (base / "stop").mkdir(parents=True)
    (base / "stop" / str(pid)).touch()
    old = time.time() - 3600
    os.utime(base / "stop" / str(pid), (old, old))
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) is None
    assert not (base / "stop" / str(pid)).exists()  # dropped, not kept for a later turn
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) is None


def test_a_stale_stop_is_judged_by_the_time_written_in_it(base, monkeypatch):
    # The pressed time is in the file: a copied or touched file does not revive it.
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    pid = os.getpid()
    real = time.time
    monkeypatch.setattr(st.time, "time", lambda: real() - 3600)
    st.request_stop(pid, base=base)
    monkeypatch.setattr(st.time, "time", real)
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) is None


def test_a_stop_pressed_during_the_turn_still_ends_it(base, monkeypatch):
    import asyncio
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    st.set_paused(True, os.getpid(), base=base)

    async def scenario():
        task = asyncio.ensure_future(st.enter(os.getpid(), "demo", None, base=base))
        await asyncio.sleep(0.2)
        st.request_stop(os.getpid(), base=base)
        return await asyncio.wait_for(task, timeout=1.0)

    assert asyncio.run(scenario()) == st.STOPPED_MESSAGE


def test_voice_off_ends_one_turn_and_the_next_converse_resumes(base, monkeypatch):
    # FELIX #2094 re-check 2026-12-15: Voice off is meant to switch the chat to text, once.
    # The stop is consumed by the turn it ends and the stopped mark is cleared by the next
    # turn, so a later voice request is never refused by a kept stop.
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    monkeypatch.setattr(st, "barge_mode", lambda home=None: None)
    pid = os.getpid()
    st.request_stop(pid, base=base)
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) == st.STOPPED_MESSAGE
    assert st.STOPPED_MESSAGE in st.result_note(pid, base=base)
    assert not st.stop_requested(pid, base=base)
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) is None
    assert st.STOPPED_MESSAGE not in st.result_note(pid, base=base)


def test_the_stopped_message_says_how_to_resume():
    assert "converse" in st.STOPPED_MESSAGE and "again" in st.STOPPED_MESSAGE


def test_a_stop_pressed_just_before_the_turn_still_ends_it(base, monkeypatch):
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    pid = os.getpid()
    real = time.time
    monkeypatch.setattr(st.time, "time", lambda: real() - 10)  # pressed 10 s ago
    st.request_stop(pid, base=base)
    monkeypatch.setattr(st.time, "time", real)
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) == st.STOPPED_MESSAGE


def test_the_stop_window_is_a_setting(base, monkeypatch):
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    pid = os.getpid()
    real = time.time
    monkeypatch.setattr(st.time, "time", lambda: real() - 10)
    st.request_stop(pid, base=base)
    monkeypatch.setattr(st.time, "time", real)
    monkeypatch.setenv("VOICEMODE_PILL_STOP_WINDOW_S", "5")
    assert asyncio_run(st.enter(pid, "demo", None, base=base)) is None


@pytest.mark.parametrize("raw", ["", "abc", "-3", "nan", "inf"])
def test_a_bad_stop_window_falls_back_to_30(monkeypatch, raw):
    monkeypatch.setenv("VOICEMODE_PILL_STOP_WINDOW_S", raw)
    assert st.stop_window() == 30.0


# Windows VM, 2026-11-29 (n=1): a helper killed because its job forbade breakaway was silently
# missing. The first turn of a session at which vml_supervisor.failures has a record for a wanted
# helper carries one short line naming it and why; once per session, like the barge notice.
import json  # noqa: E402

DENIED = ("could not put process 4242 in its Job Object ([WinError 5] Access is denied.); "
          "it was killed before it ran")


@pytest.fixture
def helper_records(tmp_path, monkeypatch):
    folder = tmp_path / "run" / "helper-failures"
    folder.mkdir(parents=True)
    monkeypatch.setenv(st.HELPER_FAILURES_SETTING, str(folder))
    monkeypatch.setattr(st, "barge_mode", lambda home=None: None)   # no barge notice in the way
    for key in ("VOICEMODE_PILL", "VOICEMODE_PTT_ENABLED", "VOICEMODE_VOICE_BARGE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(st, "read_env_file", lambda home=None: {})
    monkeypatch.setattr(st, "_env_view", lambda home=None: {})
    return folder


def _write_record(folder, kind, reason=DENIED):
    (folder / f"{kind}.json").write_text(json.dumps({
        "helper": kind, "code": "job_assign_failed", "result": "helper_failed", "reason": reason,
        "time": "2026-11-29T10:00:00", "at": 0, "next_step": "Start it from a desktop session.", "log": "x"}))


def test_the_first_turn_names_a_helper_that_could_not_start_once(base, helper_records, monkeypatch):
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    _write_record(helper_records, "ptt")
    st.register_session(os.getpid(), "demo", None, base=base)
    first = st.result_note(os.getpid(), base=base)
    assert first.startswith("\n\n") and first.count("\n") == 2   # one line
    assert "push-to-talk" in first and DENIED in first
    assert st.result_note(os.getpid(), base=base) == ""


def test_no_helper_line_without_a_record(base, helper_records, monkeypatch):
    monkeypatch.setenv("VOICEMODE_PTT_ENABLED", "true")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == ""
    # A record that appears later is still said, once (the host starts helpers after the services).
    _write_record(helper_records, "ptt")
    assert "push-to-talk" in st.result_note(os.getpid(), base=base)
    assert st.result_note(os.getpid(), base=base) == ""


def test_no_helper_line_for_a_helper_that_is_off(base, helper_records):
    _write_record(helper_records, "ptt")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == ""


def test_no_helper_line_without_the_setting_or_for_a_corrupt_record(base, helper_records, monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "auto")
    (helper_records / "barge.json").write_text("{not json")
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == ""
    monkeypatch.delenv(st.HELPER_FAILURES_SETTING)
    _write_record(helper_records, "barge")
    assert st.result_note(os.getpid(), base=base) == ""


def test_the_helper_line_names_every_failed_helper_and_follows_the_barge_notice(base, helper_records,
                                                                                monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_BARGE", "true")
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    monkeypatch.setattr(st, "pill_enabled", lambda home=None: True)
    monkeypatch.setattr(st, "barge_mode", lambda home=None: "on")
    _write_record(helper_records, "barge")
    _write_record(helper_records, "pill", "the window process could not be started")
    st.register_session(os.getpid(), "demo", None, base=base)
    note = st.result_note(os.getpid(), base=base)
    assert note.startswith("\n\n" + st.BARGE_ON_NOTE + "\n\n")
    line = note.split("\n\n")[2]
    assert "interrupt by voice" in line and "the voice pill" in line and "\n" not in line


def test_no_pill_line_while_a_pill_backend_runs(base, helper_records, monkeypatch):
    """A record from a failed `pill on` is stale once voice-mode's own autostart has a window up."""
    monkeypatch.setattr(st, "pill_enabled", lambda home=None: True)
    _write_record(helper_records, "pill", "the window process could not be started")
    st._write_json(st._base(base) / "backend.json", {"pid": os.getpid(), "start": st.process_start(os.getpid())})
    st.register_session(os.getpid(), "demo", None, base=base)
    assert st.result_note(os.getpid(), base=base) == ""
