"""Run the orb against pristine VoiceMode 9.2.0 code, without recording or playing audio.

Run with: VM_SRC=<dir holding pristine voice-mode 9.2.0 sources>
"""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import py_compile
import shutil
import subprocess
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ROOT / "patches"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def control(tmp_path, monkeypatch):
    src = os.getenv("VM_SRC")
    if not src:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    target = tmp_path / "control_channel.py"
    shutil.copyfile(Path(src) / target.name, target)
    for name in ("patch_voice_barge", "patch_voice_pill", "patch_voice_orb"):
        patch = _load(PATCHES / f"{name}.py", name)
        assert patch.apply(target) == 0
    before = target.read_bytes()
    assert patch.apply(target) == 0
    assert target.read_bytes() == before
    return _load(target, "voice_orb_control")


def test_levels_follow_real_sample_values_and_expire(control, monkeypatch):
    now = [10.0]
    # Replace only the patched module's view of the monotonic clock.
    monkeypatch.setattr(control, "time", SimpleNamespace(monotonic=lambda: now[0],
                        monotonic_ns=lambda: int(now[0] * 1000000000)))
    state = control.ControlState()
    state.set_listening(True)
    state.pill_level("listening", np.full(512, -16384, dtype=np.int16), 32768)
    assert state.pill_levels() == {"listening": 0.5}
    now[0] += .10
    state.pill_level("listening", np.zeros(512, dtype=np.int16), 32768)
    assert state.pill_levels() == {"listening": 0.0}
    state.set_listening(False)
    assert state.pill_levels() == {}
    state.set_speaking(True)
    state.pill_level("speaking", np.full(512, 0.25, dtype=np.float32))
    assert state.pill_levels() == {"speaking": 0.25}
    now[0] += .36
    assert state.pill_levels() == {}
    state.pill_level("speaking", np.array([np.nan], dtype=np.float32))
    assert state.pill_levels() == {}
    state.pill_level("speaking", np.ones(512, dtype=np.float32))
    state.request_pause()
    assert state.pill_levels() == {}
    state.request_resume()
    assert state.pill_levels() == {}


def test_twice_interrupt_then_listen_and_ignore_old_click(control):
    state = control.ControlState()
    previous = None
    for _ in range(2):
        state.set_speaking(True)
        playback_id = state.pill_playback_id
        assert playback_id
        if previous:
            control.parse_command(json.dumps({"command": "pill_interrupt", "message": previous})).apply_to(state)
            assert not state.snapshot().is_skip_forward
        click = control.parse_command(json.dumps({"command": "pill_interrupt", "message": playback_id}))
        click.apply_to(state)
        assert state.snapshot().is_skip_forward
        assert state.pill_playback_id is None
        state.set_speaking(False)
        state.reset()  # existing converse path consumes skip_forward before recording
        state.set_listening(True)
        click.apply_to(state)
        assert not state.snapshot().is_skip_forward
        assert state.is_listening
        state.set_listening(False)
        previous = playback_id


def test_output_callback_passes_actual_audio_and_leaves_other_players_unmetered(
    control, tmp_path, monkeypatch
):
    import queue

    # 9.2.0 imports sounddevice through the package (from ._sounddevice import load, VM-2597),
    # so the player is loaded inside a throwaway package with a stand-in for that loader.
    package = tmp_path / "orb_player_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "_sounddevice.py").write_text(
        "import types\ndef load():\n    return types.SimpleNamespace(OutputStream=object)\n")
    target = package / "audio_player.py"
    shutil.copyfile(Path(os.environ["VM_SRC"]) / target.name, target)
    patch = _load(PATCHES / "patch_voice_orb.py", "voice_orb_patch_player")
    assert patch.apply(target) == 0
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [m for m in sys.modules if m.startswith("orb_player_pkg")]:
        monkeypatch.delitem(sys.modules, name)
    import importlib
    player_type = importlib.import_module("orb_player_pkg.audio_player").NonBlockingAudioPlayer

    state = control.ControlState()
    state.set_speaking(True)
    samples = np.full((128, 2), .3, dtype=np.float32)
    output = np.zeros_like(samples)
    for owner in (None, state):
        player = player_type()
        player.pill_control = owner
        player.audio_queue = queue.Queue()
        player.audio_queue.put(samples)
        player._audio_callback(output, len(output), None, None)
        np.testing.assert_array_equal(samples, output)
        assert state.pill_levels() == ({"speaking": .3} if owner else {})


def test_orb_patch_leaves_a_file_unchanged_on_anchor_drift(control, capsys):
    target = Path(control.__file__)
    # Use a fresh target at the exact point where the orb patch normally applies.
    shutil.copyfile(Path(os.environ["VM_SRC"]) / target.name, target)
    for name in ("patch_voice_barge", "patch_voice_pill"):
        assert _load(PATCHES / f"{name}.py", name).apply(target) == 0
    target.write_text(target.read_text().replace("def request_barge_in(", "def renamed_request_barge_in(", 1))
    before = target.read_bytes()
    assert _load(PATCHES / "patch_voice_orb.py", "orb_patch_drift").apply(target) == 1
    assert "ANCHOR DRIFT" in capsys.readouterr().err
    assert target.read_bytes() == before


SOURCES = {"control_channel.py": "control_channel.py", "control_socket.py": "control_socket.py",
           "core.py": "core.py", "simple_failover.py": "simple_failover.py",
           "streaming.py": "streaming.py", "audio_player.py": "audio_player.py",
           "server.py": "server.py", "tools/converse.py": "converse.py",
           "conch_notify.py": "conch_notify.py", "conch_queue.py": "conch_queue.py",
           "conch.py": "conch.py", "config.py": "config.py",
           "tools/configuration_management.py": "configuration_management.py",
           "conversation_logger.py": "conversation_logger.py",
           "provider_discovery.py": "provider_discovery.py",
           "voice_profiles.py": "voice_profiles.py", "heard.py": "heard.py"}


@pytest.mark.parametrize("native", [False, True], ids=["manifest.json", "manifest.windows.json"])
def test_orb_and_mute_steps_apply_to_pristine_9_2_0(tmp_path, native):
    """Both new steps, anchored on 9.2.0, apply on top of every existing step, log what they
    did, leave each file compilable, and leave the conversation-text switches in place."""
    src = os.getenv("VM_SRC")
    if not src:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    assert '__version__ = "9.2.0"' in (Path(src) / "__version__.py").read_text(encoding="utf-8")
    pkg = tmp_path / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    for rel, name in SOURCES.items():
        shutil.copyfile(Path(src) / name, pkg / rel)
    args = [sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(pkg)]
    r = subprocess.run(args + (["--native-windows"] if native else []), capture_output=True, text=True,
                       env=dict(os.environ, PYTHONUTF8="1"))
    assert r.returncode == 0, r.stdout + r.stderr
    for rel in ("control_channel.py", "control_socket.py", "tools/converse.py", "streaming.py",
                "audio_player.py", "core.py"):
        assert f"patched (voice orb): {pkg / rel}" in r.stdout
    assert f"patched (mic mute): {pkg / 'tools/converse.py'}" in r.stdout
    for rel in SOURCES:
        py_compile.compile(str(pkg / rel), doraise=True, cfile=str(tmp_path / "x.pyc"))
    converse = (pkg / "tools/converse.py").read_text(encoding="utf-8")
    assert "voicemode-local mic mute" in converse and "voicemode-local voice orb" in converse
    assert "voicemode-local conversation text" in converse
    assert "VML: SAVE CONVERSATION TEXT" in (pkg / "heard.py").read_text(encoding="utf-8")
    # The listen start waits for an unmuted mic instead of only for Pause (the other
    # wait_while_paused, before the control listener starts, is unchanged).
    assert converse.count("await voice_pill_state.wait_for_mic(") == 1
    assert "# voicemode-local voice pill: Pause keeps the mic closed. A stop during the wait ends this." not in converse
