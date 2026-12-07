"""The Orb's per-chat voice menu against the REAL voice_pill backend, not the fake one.

Snapshots come from voice_pill.gather (real state files, two live sessions); the Orb page
(ui/pill/orb-pill.js in the fake DOM of tests/pill_orb_dom.mjs, run by node) renders them, and
the commands its clicks send go back through voice_pill.handle_command.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ROOT / "patches"
DRIVER = ROOT / "tests" / "pill_orb_real_backend.mjs"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not on PATH")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, PATCHES / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


st = _load("voice_pill_state")
vp = _load("voice_pill")

VOICES = {"English": ["af_sky", "am_puck", "bf_emma"], "German": ["p_de_thorsten"]}
PID = os.getpid()


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("VOICEMODE_PILL_REMEMBER_LAST", "VOICEMODE_TTS_VOICE", "VOICEMODE_BASE_DIR",
                "VOICEMODE_VOICE_PER_CHAT", "VOICEMODE_PILL_LANGUAGES", "VOICEMODE_PILL_APPEARANCE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VOICEMODE_VOICES", "af_sky")
    monkeypatch.setattr(st, "capture_backend", lambda: None)
    monkeypatch.setattr(vp, "_install_dirs", lambda: [])
    monkeypatch.setattr(vp, "BACKGROUND_REFRESH", False, raising=False)
    monkeypatch.setattr(vp, "voices_by_language",
                        lambda home=None, wait=True: {k: list(v) for k, v in VOICES.items()})
    return vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "no.sock", switch=None)


@pytest.fixture
def other():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield p.pid
    p.kill()
    p.wait()


def _orb(ctx, tmp_path, action=""):
    snap = vp.gather(ctx)
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap), encoding="utf-8")
    r = subprocess.run([NODE, str(DRIVER), str(path), action], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout)


def _two_sessions(ctx, other):
    st.register_session(PID, "felix", "af_sky", ctx.base)
    st.register_session(other, "beta", "am_puck", ctx.base)
    st._write_json(ctx.base / "last_floor.json", {"pid": PID, "label": "felix"})


def test_the_menu_names_the_voice_another_chat_uses(ctx, other, tmp_path):
    _two_sessions(ctx, other)
    menu = _orb(ctx, tmp_path)
    assert menu["labels"] == ["af_sky", "am_puck (beta)", "bf_emma"]
    assert menu["value"] == "af_sky"
    assert menu["voiceFor"] == "Voice for felix"
    assert (menu["anotherHidden"], menu["anotherDisabled"]) == (False, False)
    assert menu["commands"] == []


def test_another_voice_round_trips_through_the_backend(ctx, other, tmp_path):
    _two_sessions(ctx, other)
    menu = _orb(ctx, tmp_path, "another")
    assert menu["commands"] == [{"cmd": "random_voice", "pid": PID}]   # the menu's session
    for msg in menu["commands"]:
        vp.handle_command(msg, ctx)
    after = _orb(ctx, tmp_path)
    assert after["value"] == "bf_emma"            # the one free English voice
    assert after["labels"] == ["af_sky", "am_puck (beta)", "bf_emma"]
    # the floor gave up af_sky, so it is free again and Another voice stays usable
    assert after["anotherDisabled"] is False


def test_another_voice_is_disabled_when_every_other_voice_is_taken(ctx, other, tmp_path, monkeypatch):
    monkeypatch.setattr(vp, "voices_by_language", lambda home=None, wait=True: {"English": ["af_sky", "am_puck"]})
    _two_sessions(ctx, other)
    menu = _orb(ctx, tmp_path, "another")
    assert menu["labels"] == ["af_sky", "am_puck (beta)"]
    assert (menu["anotherHidden"], menu["anotherDisabled"]) == (False, True)
    assert menu["commands"] == []


def test_a_picked_voice_round_trips_through_the_backend(ctx, other, tmp_path):
    _two_sessions(ctx, other)
    menu = _orb(ctx, tmp_path, "pick:bf_emma")
    assert menu["commands"] == [{"cmd": "set_voice", "voice": "bf_emma", "pid": PID}]
    vp.handle_command(menu["commands"][0], ctx)
    assert _orb(ctx, tmp_path)["value"] == "bf_emma"


def test_a_pick_that_lands_after_the_floor_moved_is_dropped(ctx, other, tmp_path):
    """Review 2026-11-29: the menu showed felix; beta has the floor when the pick arrives."""
    _two_sessions(ctx, other)
    menu = _orb(ctx, tmp_path, "pick:bf_emma")
    st._write_json(ctx.base / "last_floor.json", {"pid": other, "label": "beta"})
    vp.handle_command(menu["commands"][0], ctx)
    assert st.get_override(other, ctx.base) == {} and st.get_override(PID, ctx.base) == {}


def test_per_chat_off_hides_another_voice(ctx, other, tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "false")
    _two_sessions(ctx, other)
    menu = _orb(ctx, tmp_path)
    assert menu["anotherHidden"] is True


def test_the_fake_backend_has_the_real_snapshots_shape(ctx, other):
    """tests/pill_fake_backend.py drives the native windows by hand: its per-chat fields must
    have the shape the real backend sends, or the Orb is checked against a fiction."""
    spec = importlib.util.spec_from_file_location("pill_fake_backend", ROOT / "tests" / "pill_fake_backend.py")
    fb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb)
    _two_sessions(ctx, other)
    real, fake = vp.gather(ctx), fb.DEFAULT
    assert set(fake) <= set(real)
    assert set(fake["floor"]) == set(real["floor"])
    assert {k for row in fake["sessions"] for k in row} == {k for row in real["sessions"] for k in row}
    assert {k for c in fake["voice_choices"] for k in c} == {k for c in real["voice_choices"] for k in c}
    assert type(fake["voice_per_chat"]) is type(real["voice_per_chat"])
