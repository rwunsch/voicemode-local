"""The voice_pill MCP tool (patches/voice_barge_tool.py): show, hide or check the pill."""
import asyncio
import importlib.util
import sys
import threading
import types
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"


@pytest.fixture()
def tool(monkeypatch, tmp_path):
    """(module, state, fake autostart, registered tools), the state under a throwaway HOME."""
    before = set(threading.enumerate())
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("VOICEMODE_BASE_DIR", raising=False)
    monkeypatch.setenv("VOICEMODE_PILL", "true")
    spec = importlib.util.spec_from_file_location("vps_tool", PATCHES / "voice_pill_state.py")
    st = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(st)
    monkeypatch.setattr(st, "upstream_home", lambda: tmp_path / "home" / ".voicemode")

    pa = types.SimpleNamespace(calls=[], alive=False, result=True, error=None)

    def ensure(base=None):
        pa.calls.append(base)
        if pa.error:
            raise pa.error
        return pa.result

    pa.ensure = ensure
    pa.start_result = None   # set to ("failed", why) to fake a start that did not happen

    def start(base=None, show=False):
        if show:
            st.set_pill_closed(False)
        if pa.start_result is not None:
            pa.calls.append(base)
            return pa.start_result
        return ("started", "") if ensure(base) else ("not_due", "")
    pa.start = start
    pa.backend_alive = lambda base=None: pa.alive
    pa.pid, pa.kept = None, ""
    pa.older_kept = lambda base=None: pa.kept
    pa.backend_pid = lambda base=None: pa.pid if pa.pid else (1 if pa.alive else None)
    pa.kind, pa.autostart, pa.mac_venv = "windows", True, tmp_path / "pill-venv-python"
    pa.platform_kind = lambda: pa.kind
    pa.autostart_on = lambda: pa.autostart
    pa.mac_python = lambda: str(pa.mac_venv)
    pa.LAUNCH_SPACING_S = 20.0

    tools = []
    server = types.ModuleType("voice_mode.server")
    server.mcp = types.SimpleNamespace(tool=lambda: (lambda f: tools.append(f) or f))
    barge = types.ModuleType("voice_mode.voice_barge")
    barge.barge_control = lambda a: a
    pkg = types.ModuleType("voice_mode")
    pkg.voice_pill_state, pkg.pill_autostart = st, pa
    for name, mod in (("voice_mode", pkg), ("voice_mode.server", server),
                      ("voice_mode.voice_barge", barge), ("voice_mode.voice_pill_state", st),
                      ("voice_mode.pill_autostart", pa)):
        monkeypatch.setitem(sys.modules, name, mod)
    spec = importlib.util.spec_from_file_location("vbt_tool", PATCHES / "voice_barge_tool.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.SHOW_WAIT_S = 0.0
    yield mod, st, pa, tools
    # A test's timers (st.set_blocked with no base) must end here, before the monkeypatches are
    # undone: one that ran on afterwards resolved the real ~/.voicemode/pill (2026-12-04).
    started = [t for t in threading.enumerate() if t not in before]
    for t in started:
        t.join(10)
    left = [t for t in started if t.is_alive()]
    assert not left, f"threads still running at teardown: {left}"


def run(mod, action="status"):
    return asyncio.run(mod.voice_pill(action))


def test_registered_on_mcp(tool):
    mod, _, _, tools = tool
    assert mod.voice_pill in tools
    assert "pill" in mod.voice_pill.__doc__


def test_voice_mute_recovers_an_invalid_file_and_voice_stop_preserves_mute(tool):
    mod, st, _, tools = tool
    assert mod.voice_mute in tools
    assert "explicitly" in mod.voice_mute.__doc__
    path = st.default_base() / "mic-mute.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("invalid JSON")
    assert "unreadable or invalid" in asyncio.run(mod.voice_mute())
    assert st.mic_muted()
    assert "unmuted" in asyncio.run(mod.voice_mute("off"))
    assert not st.mic_muted()
    assert "muted in the voice pill" in asyncio.run(mod.voice_mute("on"))
    asyncio.run(mod.voice_stop())
    assert st.mic_muted()


def test_voice_mute_reports_unreadable_state_without_unmuting(tool, monkeypatch):
    mod, st, _, _ = tool
    monkeypatch.setattr(st, "_read_policy", lambda path: (_ for _ in ()).throw(PermissionError(path)))
    assert "unreadable" in asyncio.run(mod.voice_mute())
    assert st.mic_muted()


def test_show_clears_closed_and_starts_the_window(tool):
    mod, st, pa, _ = tool
    st.set_pill_closed(True)
    out = run(mod, "show")
    assert not st.pill_closed() and len(pa.calls) == 1
    assert "start" in out.lower() or "shown" in out.lower()


def test_show_with_a_window_already_up(tool):
    mod, st, pa, _ = tool
    st.set_pill_closed(True)
    pa.alive, pa.result = True, False
    out = run(mod, "show")
    assert not st.pill_closed()
    assert "already" in out.lower()


# FELIX #2177 (2026-12-02, a Mac): "show the pill" answered "already showing" while the pill
# was minimized to the menu bar, and left it there. A running pill is asked to come back.
def test_show_brings_back_a_running_pill_that_is_minimized(tool):
    mod, st, pa, _ = tool
    pa.alive, pa.result = True, False
    assert st.show_requested() is None
    out = run(mod, "show")
    assert isinstance(st.show_requested(), float)
    assert "already" in out.lower() and "minimized" in out.lower()


def test_show_asks_nothing_of_a_pill_it_just_started(tool):
    mod, st, pa, _ = tool
    run(mod, "show")
    assert st.show_requested() is None


def test_show_names_why_the_window_was_not_started(tool):
    """A chat asked to open the pill must be able to say why it did not: the reasons are the ones
    pill_autostart.should_start/ensure already apply, so the tool names them, and a start that is
    already under way is not reported as a failure."""
    mod, _, pa, _ = tool
    pa.result = False
    pa.kind = None
    assert "no pill window on this system" in run(mod, "show")
    pa.kind, pa.autostart = "windows", False
    assert "VOICEMODE_PILL_AUTOSTART" in run(mod, "show")
    pa.kind, pa.autostart = "macos", True   # mac_venv does not exist
    out = run(mod, "show")
    assert "not set up" in out and "voicemode-switch" not in out
    pa.kind = "windows"
    out = run(mod, "show")
    assert "already tried" in out and "could not" not in out.lower()


def test_show_with_the_pill_off_does_not_start_it(tool, monkeypatch):
    mod, st, pa, _ = tool
    monkeypatch.setenv("VOICEMODE_PILL", "false")
    out = run(mod, "show")
    assert pa.calls == []
    # Say what is off, never a command only some installs ship (FELIX review of v1.2.7).
    assert "VOICEMODE_PILL" in out and "voicemode-switch" not in out


def test_hide_sets_closed(tool):
    mod, st, _, _ = tool
    out = run(mod, "hide")
    assert st.pill_closed()
    assert "hidden" in out and "show the pill" in out


def test_status_reports_the_three_facts(tool):
    mod, st, pa, _ = tool
    out = run(mod, "status")
    assert "enabled" in out and "not closed" in out and "no window" in out
    pa.alive = True
    st.set_pill_closed(True)
    out = run(mod, "status")
    assert "window is running" in out and "closed by the user" in out and "enabled" in out


def test_status_with_the_pill_off(tool, monkeypatch):
    mod, _, _, _ = tool
    monkeypatch.setenv("VOICEMODE_PILL", "false")
    assert "turned off" in run(mod, "status")


def test_default_action_is_status(tool):
    mod, _, _, _ = tool
    assert asyncio.run(mod.voice_pill()) == run(mod, "status")


@pytest.mark.parametrize("action", ["open", "", "SHOW me", None])
def test_unknown_action_lists_the_valid_ones(tool, action):
    mod, st, pa, _ = tool
    out = run(mod, action)
    assert "show" in out and "hide" in out and "status" in out
    assert pa.calls == [] and not st.pill_closed()


def test_action_is_case_and_space_tolerant(tool):
    mod, st, _, _ = tool
    run(mod, "  HIDE ")
    assert st.pill_closed()


def test_nothing_raises_when_ensure_raises(tool):
    mod, _, pa, _ = tool
    pa.error = OSError("no powershell")
    out = run(mod, "show")
    assert isinstance(out, str) and "no powershell" in out and "autostart.log" in out


def test_no_answer_names_a_command_only_some_installs_ship(tool, monkeypatch):
    """FELIX's review of v1.2.7: `voicemode-switch` is voicemode-local's own script; FELIX and other
    harnesses do not ship it, so advice to run it is a dead end there."""
    mod, st, pa, _ = tool
    pa.result = False
    outs = []
    for kind, autostart in ((None, True), ("windows", False), ("macos", True), ("windows", True)):
        pa.kind, pa.autostart = kind, autostart
        outs.append(run(mod, "show"))
    monkeypatch.setenv("VOICEMODE_PILL", "false")
    outs += [run(mod, "show"), run(mod, "status"), run(mod, "hide")]
    assert not [o for o in outs if "voicemode-switch" in o]


def test_show_says_a_failed_start_failed_and_why(tool):
    """Talos on FELIX #1813: a detached launch that failed was reported as "starting"."""
    mod, _, pa, _ = tool
    pa.start_result = ("failed", "the middle process exited with 1: not executable")
    out = run(mod, "show")
    assert "could not start" in out.lower() and "not executable" in out and "starting" not in out.lower()


def test_show_and_status_say_why_another_pill_kept_this_one_from_opening(tool):
    mod, st, pa, _ = tool
    real = pa.start

    def start(base=None, show=False):
        out = real(base, show)
        st.set_blocked("Another voice pill is open and is in use (x).")
        return out
    pa.start = start
    assert run(mod, "show") == "Another voice pill is open and is in use (x)."
    assert "in use (x)" in run(mod, "status")
    pa.start = lambda base=None, show=False: ("not_due", "")   # asked again within the spacing
    assert "in use (x)" in run(mod, "show")
    pa.alive = True      # an older pill of this same base is the one in the way
    assert "in use (x)" in run(mod, "status") and "in use (x)" in run(mod, "show")


def test_show_waits_past_the_old_backend_for_the_answer(tool):
    mod, st, pa, _ = tool
    mod.SHOW_WAIT_S = 5.0
    pa.alive, pa.pid = True, 111            # the old pill of this base is up

    def start(base=None, show=False):
        import threading
        threading.Timer(0.6, lambda: st.set_blocked("It is in use (late).")).start()
        return ("started", "")
    pa.start = start
    assert run(mod, "show") == "It is in use (late)."


def test_show_ends_the_wait_when_the_new_backend_is_up(tool):
    import threading
    import time
    mod, st, pa, _ = tool
    mod.SHOW_WAIT_S = 5.0
    pa.alive, pa.pid = True, 111
    st.set_blocked("not closed", pending=True)

    def start(base=None, show=False):
        def up():
            st.set_blocked(None)
            pa.pid = 222
        threading.Timer(0.4, up).start()
        return ("started", "")
    pa.start = start
    began = time.monotonic()
    assert "starting" in run(mod, "show") and time.monotonic() - began < 4


def test_a_start_still_pending_is_said_to_be_still_opening(tool):
    mod, st, pa, _ = tool

    def start(base=None, show=False):
        st.set_blocked("It was asked to close but did not.", pending=True)
        return ("started", "")
    pa.start = start
    for out in (run(mod, "show"), run(mod, "status")):
        assert "still opening" in out and "did not" not in out
    st._write_json(st._base(None) / "blocked.json",
                   {"reason": "It was asked to close but did not.", "at": 1.0, "pending": True})
    assert "did not" in run(mod, "status")


def test_a_start_that_never_answers_is_still_opening_then_has_a_reason(tool):
    import time
    mod, st, pa, _ = tool

    def start(base=None, show=False):
        st.set_blocked("gave no answer", pending=True)
        return ("started", "")
    pa.start = start
    assert mod.OPENING_S >= 60.0            # Windows: 3 s + 22 s + 10 s, and the starts around them
    out = run(mod, "show")
    assert "still opening" in out and "older pill was asked" not in out
    for at in (time.time() - mod.OPENING_S - 1, time.time() + 9e6):
        st._write_json(st._base(None) / "blocked.json", {"reason": "gave no answer", "at": at, "pending": True})
        assert "gave no answer" in run(mod, "status")


def test_show_says_that_an_older_pill_of_this_install_was_kept(tool):
    mod, _, pa, _ = tool
    pa.alive, pa.result, pa.kept = True, False, "it was used 1 min ago"
    out = run(mod, "show")
    assert "already" in out and "older version" in out and "it was used 1 min ago" in out


def test_show_names_the_start_limit_before_any_recorded_reason(tool):
    mod, st, pa, _ = tool
    pa.alive, pa.kept, pa.start_result = True, "it was used 2 min ago", ("not_due", "the 20 s limit")
    st.set_blocked("It is in use (x).")
    out = run(mod, "show")
    assert "older version" in out and "the 20 s limit" in out and "used" not in out and "in use" not in out


def test_show_ignores_a_reason_dated_in_the_future(tool):
    import time
    mod, st, pa, _ = tool
    pa.alive, pa.result = True, False
    st._write_json(st._base(None) / "blocked.json", {"reason": "It is in use (x).", "at": time.time() + 9e6})
    assert "already showing" in run(mod, "show")


def test_show_never_guesses_that_a_start_is_under_way(tool):
    mod, _, pa, _ = tool
    pa.result = False                       # within the launch spacing, nothing else known
    out = run(mod, "show")
    assert "probably" not in out and "ask again" in out and "20 s" in out


def test_show_does_not_report_a_refusal_from_an_earlier_start(tool):
    mod, st, _, _ = tool
    st._write_json(st._base(None) / "blocked.json", {"reason": "old news", "at": 1.0})
    assert "old news" not in run(mod, "show")


# -- voice_barge status shows the recorded interruption latency ----------------

def _barge(mod, action):
    return asyncio.run(mod.voice_barge(action))


def test_barge_status_is_unchanged_until_a_latency_is_measured(tool):
    """Real Windows (2026-11-17): the status answer is read by scripts and tests that pin its exact
    lines, so it only grows a latency line once there is a measured interruption."""
    mod, st, _, _ = tool
    assert _barge(mod, "status") == "status"
    st.record_interruption(1.0)    # an old-format record: counted, but no latency to report
    assert _barge(mod, "status") == "status"


def test_barge_status_shows_n_median_and_p90(tool):
    mod, st, _, _ = tool
    for i, ms in enumerate((200.0, 300.0, 400.0), 1):
        st.record_interruption(float(i), latency_ms=ms)
    out = _barge(mod, "status")
    assert out.startswith("status\n") and "last 3: median 300 ms, p90 400 ms" in out


def test_other_barge_actions_are_not_changed(tool):
    mod, st, _, _ = tool
    st.record_interruption(1.0, latency_ms=200.0)
    assert _barge(mod, "off") == "off"


def test_a_broken_latency_log_never_breaks_barge_status(tool, monkeypatch):
    mod, st, _, _ = tool
    monkeypatch.setattr(st, "latency_summary", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    assert _barge(mod, "status") == "status"
