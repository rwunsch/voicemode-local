"""A muted listen gives up the voice floor (Robert, 2026-11-29; review of the Orb's mute).

voice_pill_state.wait_for_mic held the conch for as long as the microphone stayed muted, so every
other session waited until Stop. Now, while a listen waits only because of mute, it releases the
conch with upstream's own Conch.release (the next waiter is granted), takes it back through
upstream's queue (ConchQueue.register + Conch.try_acquire, as converse waits) once unmuted,
before listening, and ends after upstream's pause bound (VOICEMODE_CONTROL_PAUSE_TIMEOUT).

Run against upstream's real conch.py / conch_queue.py / file_lock.py from VM_SRC (pristine 9.2.0),
in a subprocess with HOME in tmp_path, so the real ~/.voicemode/conch is never touched. The other
session is a second process.
"""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ROOT / "patches"


@pytest.fixture
def world(tmp_path):
    src = os.getenv("VM_SRC")
    if not src:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode 9.2.0 sources)")
    pkg = tmp_path / "lib" / "voice_mode"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    for name in ("conch.py", "conch_queue.py", "file_lock.py"):
        shutil.copyfile(Path(src) / name, pkg / name)
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("VOICEMODE_")}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1",
               PYTHONPATH=os.pathsep.join([str(tmp_path / "lib"), str(PATCHES)]),
               VOICEMODE_BASE_DIR=str(tmp_path / "vm"))
    return tmp_path, env


OTHER = textwrap.dedent("""
    import sys, time
    from voice_mode.conch import Conch
    c = Conch(agent_name="other", session_id="sess-B")
    got = c.try_acquire()
    print("B", got, flush=True)
    if got:
        time.sleep(float(sys.argv[1]))
        c.release()
""")

DRIVER = textwrap.dedent("""
    import asyncio, json, subprocess, sys, time
    import voice_pill_state as st
    from voice_mode.conch import Conch
    base, other, case = sys.argv[1], sys.argv[2], sys.argv[3]
    out = {}
    c = Conch(agent_name="A", session_id="sess-A")
    assert c.try_acquire()
    st.set_turn_conch(c)
    st.set_mic_muted(True, base)

    def run_other(hold):
        return subprocess.Popen([sys.executable, other, str(hold)], stdout=subprocess.PIPE, text=True)

    async def until_released(task):
        for _ in range(200):
            if not c._acquired or task.done():
                return
            await asyncio.sleep(0.01)

    async def main():
        if case == "release_and_back":
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                         timeout=30, floor_timeout=10, interval=0.02))
            await until_released(task)
            out["released"] = not c._acquired
            b = run_other(0.6)
            out["other"] = b.stdout.readline().strip()        # the other session speaks now
            st.set_mic_muted(False, base)
            await asyncio.sleep(0.3)
            out["waits_for_the_floor"] = not task.done()
            out["result"] = await task
            b.wait()
            out["reacquired"] = c._acquired
        elif case == "timeout":
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                         timeout=0.3, floor_timeout=10, interval=0.02))
            out["result"] = await task
            out["reacquired"] = c._acquired
            out["note"] = st.mute_stop_note(base)
            b = run_other(0)
            out["other"] = b.stdout.readline().strip()
            b.wait()
        elif case == "no_floor":
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                         timeout=30, floor_timeout=0.3, interval=0.02))
            await until_released(task)
            b = run_other(2.0)
            out["other"] = b.stdout.readline().strip()
            st.set_mic_muted(False, base)
            out["result"] = await task
            out["reacquired"] = c._acquired
            out["note"] = st.mute_stop_note(base)
            b.wait()
        elif case == "stop":
            stop = {"on": False}
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: stop["on"], poll=0.02, base=base,
                                                         timeout=30, floor_timeout=10, interval=0.02))
            await until_released(task)
            stop["on"] = True
            out["result"] = await task
            out["reacquired"] = c._acquired
        elif case in ("voice_off", "voice_off_then_unmute", "voice_off_waiting_for_floor"):
            # The pill's Voice off for a session that gave its floor away: not the holder, so
            # voice_pill.py writes the stop file (request_stop) instead of the control socket.
            import os
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                         timeout=30, floor_timeout=10, interval=0.02))
            await until_released(task)
            b = None
            if case == "voice_off_waiting_for_floor":
                b = run_other(2.0)                   # another session speaks; we queue after unmute
                b.stdout.readline()
                st.set_mic_muted(False, base)
                await asyncio.sleep(0.2)
            t0 = time.monotonic()
            st.request_stop(os.getpid(), base)
            if case == "voice_off_then_unmute":
                st.set_mic_muted(False, base)       # unmuted before the wait looks again
            try:
                out["result"] = await asyncio.wait_for(task, 3)
            except asyncio.TimeoutError:
                out["result"] = "still waiting"
            out["seconds"] = round(time.monotonic() - t0, 2)
            out["reacquired"] = c._acquired
            out["stop_left"] = st.stop_requested(os.getpid(), base)
            if b is not None:
                b.wait()
        elif case in ("voice_off_unmuted", "voice_off_paused"):
            # Review minor 2 (2026-12-07): the stop file is read at the top of the loop, so a
            # pending Voice off ends the listen also when the mic is not muted.
            import os
            st.set_mic_muted(False, base)
            if case == "voice_off_paused":
                st.set_paused(True, os.getpid(), base)
                task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                             timeout=30, floor_timeout=10, interval=0.02))
                await asyncio.sleep(0.2)
                out["waiting"] = not task.done()
                st.request_stop(os.getpid(), base)
            else:
                st.request_stop(os.getpid(), base)
                task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                             timeout=30, floor_timeout=10, interval=0.02))
            try:
                out["result"] = await asyncio.wait_for(task, 3)
            except asyncio.TimeoutError:
                out["result"] = "still waiting"
            out["held"] = c._acquired
            out["stop_left"] = st.stop_requested(os.getpid(), base)
        elif case == "pause_keeps_the_floor":
            import os
            st.set_paused(True, os.getpid(), base)
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                         timeout=30, floor_timeout=10, interval=0.02))
            await asyncio.sleep(0.3)
            out["held_while_paused"] = c._acquired
            st.set_paused(False, os.getpid(), base)
            st.set_mic_muted(False, base)
            out["result"] = await task
            out["reacquired"] = c._acquired
        elif case == "no_conch":
            st.set_turn_conch(None)
            c.release()
            task = asyncio.ensure_future(st.wait_for_mic(until=lambda: False, poll=0.02, base=base,
                                                         timeout=30, floor_timeout=10, interval=0.02))
            await asyncio.sleep(0.1)
            st.set_mic_muted(False, base)
            out["result"] = await task
            out["acquired"] = c._acquired
        elif case == "unmuted":
            st.set_mic_muted(False, base)
            out["result"] = await st.wait_for_mic(until=lambda: False, base=base)
            out["held"] = c._acquired
    asyncio.run(main())
    print(json.dumps(out))
""")


def _run(world, case):
    tmp, env = world
    (tmp / "other.py").write_text(OTHER)
    (tmp / "driver.py").write_text(DRIVER)
    r = subprocess.run([sys.executable, str(tmp / "driver.py"), str(tmp / "pill"), str(tmp / "other.py"), case],
                       capture_output=True, text=True, env=env, cwd=str(tmp), timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_a_muted_wait_gives_the_floor_away_and_takes_it_back_through_the_queue(world):
    out = _run(world, "release_and_back")
    assert out["released"] is True
    assert out["other"] == "B True"                 # another session could take the floor
    assert out["waits_for_the_floor"] is True       # unmuted, but the other one still speaks
    assert out["result"] == "open"
    assert out["reacquired"] is True                # listens with the floor again


def test_muted_past_the_bound_ends_the_turn_with_the_muted_note(world):
    out = _run(world, "timeout")
    assert out["result"] == "timeout"
    assert out["reacquired"] is False
    assert out["note"] == "Microphone muted in the voice pill."
    assert out["other"] == "B True"                 # the floor stays free for the others


def test_a_floor_that_does_not_come_back_ends_the_turn_and_says_so(world):
    out = _run(world, "no_floor")
    assert out["other"] == "B True"
    assert out["result"] == "no_floor" and out["reacquired"] is False
    assert "floor" in out["note"] and "converse again" in out["note"]


def test_a_stop_while_muted_ends_the_wait_without_taking_the_floor_back(world):
    out = _run(world, "stop")
    assert out["result"] == "stopped" and out["reacquired"] is False


@pytest.mark.parametrize("case", ["voice_off", "voice_off_then_unmute", "voice_off_waiting_for_floor"])
def test_voice_off_while_muted_ends_the_wait_and_unmute_does_not_resume_it(world, case):
    """Talos on FELIX #2219: the muted wait gave its conch away, so the pill's Voice off came as
    the stop file, which only enter() read: the turn waited until unmute (then listened despite
    the stop) or 300 s. The stop is consumed, so it does not cancel the next turn as well."""
    out = _run(world, case)
    assert out["result"] == "voice_off", out
    assert out["seconds"] < 1.0
    assert out["reacquired"] is False and out["stop_left"] is False


@pytest.mark.parametrize("case", ["voice_off_unmuted", "voice_off_paused"])
def test_voice_off_ends_a_waiting_listen_also_when_the_mic_is_not_muted(world, case):
    """Review minor 2 (2026-12-07): a pending Voice off (the stop file) ends the listen whether
    or not the mic is muted; it is consumed, and an unmuted wait never gave its floor away."""
    out = _run(world, case)
    assert out["result"] == "voice_off", out
    assert out.get("waiting", True) is True
    assert out["held"] is True and out["stop_left"] is False


def test_pause_keeps_the_floor_as_before(world):
    out = _run(world, "pause_keeps_the_floor")
    assert out["held_while_paused"] is True
    assert out["result"] == "open" and out["reacquired"] is True


def test_without_a_held_conch_nothing_is_taken(world):
    """skip_conch=true or conch off: the turn holds no floor, so none is given away or taken."""
    out = _run(world, "no_conch")
    assert out["result"] == "open" and out["acquired"] is False


def test_an_unmuted_mic_returns_at_once_and_keeps_the_floor(world):
    out = _run(world, "unmuted")
    assert out["result"] == "open" and out["held"] is True


def test_the_bound_is_upstreams_pause_timeout(monkeypatch):
    sys.path.insert(0, str(PATCHES))
    try:
        import voice_pill_state as st
    finally:
        sys.path.remove(str(PATCHES))
    import types
    monkeypatch.setitem(sys.modules, "voice_mode.config",
                        types.SimpleNamespace(CONTROL_PAUSE_TIMEOUT=42.0, CONCH_TIMEOUT=7.0,
                                              CONCH_CHECK_INTERVAL=0.25))
    assert st.mute_wait_timeout() == 42.0
    assert st.floor_wait_timeout() == 7.0
    monkeypatch.delitem(sys.modules, "voice_mode.config")
    assert st.mute_wait_timeout() == 300.0 and st.floor_wait_timeout() == 300.0


# -- the converse wiring (patch_mic_mute.py on a fully patched 9.2.0 tree) --------------------

import ast  # noqa: E402
import asyncio  # noqa: E402
import importlib.util  # noqa: E402
import logging  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import typing  # noqa: E402
from types import SimpleNamespace  # noqa: E402

SOURCES = {"control_channel.py": "control_channel.py", "control_socket.py": "control_socket.py",
           "core.py": "core.py", "simple_failover.py": "simple_failover.py",
           "streaming.py": "streaming.py", "audio_player.py": "audio_player.py", "server.py": "server.py",
           "tools/converse.py": "converse.py", "conch_notify.py": "conch_notify.py",
           "conch_queue.py": "conch_queue.py", "conch.py": "conch.py", "config.py": "config.py",
           "tools/configuration_management.py": "configuration_management.py",
           "conversation_logger.py": "conversation_logger.py",
           "provider_discovery.py": "provider_discovery.py", "voice_profiles.py": "voice_profiles.py",
           "heard.py": "heard.py"}


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    src = os.getenv("VM_SRC")
    if not src:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode 9.2.0 sources)")
    pkg = tmp_path_factory.mktemp("mute") / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    for rel, name in SOURCES.items():
        shutil.copyfile(Path(src) / name, pkg / rel)
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(pkg)],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
    assert r.returncode == 0, r.stdout + r.stderr
    return pkg


def _lift(source, names, namespace):
    tree = ast.parse(source)
    body = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert len(body) == len(names), names
    exec(compile(ast.Module(body=body, type_ignores=[]), "<lifted>", "exec"), namespace)
    return [namespace[n] for n in names]


def test_converse_hands_its_conch_to_the_mute_wait(tree):
    converse = (tree / "tools" / "converse.py").read_text(encoding="utf-8")
    at = converse.index("    conch = Conch(\n")
    assert converse.index("voice_pill_state.set_turn_conch(conch)", at) < converse.index("conch.try_acquire()", at)
    assert converse.count("voice_pill_state.set_turn_conch(") == 1


@pytest.mark.parametrize("why", ["timeout", "no_floor", "voice_off"])
def test_a_mute_that_ends_the_wait_ends_the_turn_with_its_note(tree, why):
    spec = importlib.util.spec_from_file_location("vml_mute_control", tree / "control_channel.py")
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    state = control.ControlState()
    note = {"timeout": "Microphone muted in the voice pill.", "no_floor": "floor note",
            "voice_off": "Microphone muted in the voice pill."}[why]

    async def wait_for_mic(until=None):
        return why

    fake = SimpleNamespace(wait_for_mic=wait_for_mic, wait_while_paused=wait_for_mic, is_paused=lambda: False,
                           mic_mute_state=lambda: (why != "no_floor", 1), mute_stop_note=lambda: note,
                           mic_muted=lambda: why != "no_floor")
    ns = {"asyncio": asyncio, "time": time, "threading": threading, "logger": logging.getLogger("t"),
          "voice_pill_state": fake, "ListenResult": lambda **kw: SimpleNamespace(**kw), "Dict": dict,
          "Optional": typing.Optional, "intent_sentence": control.intent_sentence}
    listen, build = _lift((tree / "tools" / "converse.py").read_text(encoding="utf-8"),
                          ["listen_and_transcribe", "_build_control_stop_result"], ns)
    ns["_format_control_timing"] = lambda timings: ""
    result = asyncio.run(listen(state, listen_duration_max=30, listen_duration_min=0,
                                disable_silence_detection=False, vad_aggressiveness=None,
                                chime_enabled=True, chime_leading_silence=None,
                                chime_trailing_silence=None, transport="local", pre_listen_pause=0))
    assert result.outcome == "stopped" and result.control.is_stopped
    assert build(result.control, {}) == f"[control: stop] playback stopped via control channel | {note}"


@pytest.mark.parametrize("muted", [True, False])
def test_voice_off_during_a_listen_wait_ends_the_turn_with_the_stopped_message(tree, tmp_path, monkeypatch, muted):
    """Review minor 2 (2026-12-07): the converse result of a turn that Voice off ended in
    wait_for_mic carries STOPPED_MESSAGE (continue in text), muted or not, not only a mute note.
    The pill's Voice off for a session that does not hold the floor is mark_stopped + the stop
    file (patches/voice_pill.py, cmd == "stop"); the real voice_pill_state, state in tmp_path."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("VOICEMODE_BASE_DIR", str(tmp_path / "vm"))
    spec = importlib.util.spec_from_file_location("vml_mute_state_turn", PATCHES / "voice_pill_state.py")
    st = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(st)
    monkeypatch.setattr(st, "capture_backend", lambda: None)            # no barge note
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    st.set_turn_conch(None)
    spec = importlib.util.spec_from_file_location("vml_mute_control_turn", tree / "control_channel.py")
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    state = control.ControlState()
    pid = os.getpid()
    st.register_session(pid, "demo", None)
    st.set_mic_muted(muted)
    st.mark_stopped(pid, True)                  # the pill's Voice off, as voice_pill.py does it
    st.request_stop(pid)
    ns = {"asyncio": asyncio, "time": time, "threading": threading, "logger": logging.getLogger("t"),
          "voice_pill_state": st, "ListenResult": lambda **kw: SimpleNamespace(**kw), "Dict": dict,
          "Optional": typing.Optional, "intent_sentence": control.intent_sentence, "os": os}
    listen, build, wrap = _lift((tree / "tools" / "converse.py").read_text(encoding="utf-8"),
                                ["listen_and_transcribe", "_build_control_stop_result", "_voice_pill_result"], ns)
    ns["_format_control_timing"] = lambda timings: ""
    try:
        result = asyncio.run(asyncio.wait_for(listen(
            state, listen_duration_max=30, listen_duration_min=0, disable_silence_detection=False,
            vad_aggressiveness=None, chime_enabled=True, chime_leading_silence=None,
            chime_trailing_silence=None, transport="local", pre_listen_pause=0), 5))
        assert result.outcome == "stopped" and result.control.is_stopped
        text = wrap(build(result.control, {}))
        assert text.startswith("[control: stop]")
        assert st.STOPPED_MESSAGE in text
        assert not st.stop_requested(pid)       # consumed: it does not cancel the next turn
    finally:
        st.set_mic_muted(False)
        st.unregister_session(pid)
