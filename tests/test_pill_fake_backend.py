"""tests/pill_fake_backend.py, the stand-in backend for driving the native pill windows by hand:
it serves the per-chat fields (docs/voice-pill/per-chat-interface.md) and answers the Orb's
commands as voice_pill.py does."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("pill_fake_backend", Path(__file__).parent / "pill_fake_backend.py")
fb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fb)


def run(*lines):
    live, paused = {}, {}
    for line in lines:
        fb.apply_command(line.encode(), live, paused)
    return live


def test_another_voice_takes_a_free_one_and_frees_the_old():
    live = run('{"cmd": "random_voice"}')
    choices = {c["id"]: c["in_use_by"] for c in live["voice_choices"]}
    assert live["floor"]["voice"] == "am_adam" and choices["am_adam"] == 1 and choices["af_sky"] is None
    assert choices["af_bella"] == 2                      # the other chat keeps its voice
    assert [s["voice"] for s in live["sessions"] if s["pid"] == 1] == ["am_adam"]


def test_a_late_voice_off_for_another_session_is_dropped():
    assert run('{"cmd": "stop", "pid": 2}').get("phase") is None
    assert run('{"cmd": "stop", "pid": 1}')["phase"] == "stopped"
    assert run('{"cmd": "stop"}')["phase"] == "stopped"
    assert run('{"cmd": "done", "pid": 1}')["phase"] == "working"


def test_the_ui_state_is_kept_for_the_appearance_switch():
    assert run('{"cmd": "save_ui", "ui": {"appearance": "classic"}}')["ui"] == {"appearance": "classic"}
