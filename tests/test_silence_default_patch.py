"""A pause of 1.2 s ends the turn by default (patches/patch_silence_default.py; Robert, 2026-12-03).

Upstream's default is 1000 ms. A value the user set still wins. Run with:
VM_SRC=<dir holding pristine voice-mode sources> pytest tests/test_silence_default_patch.py
"""
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
SCRIPT = PATCHES / "patch_silence_default.py"


@pytest.fixture
def config(tmp_path):
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    shutil.copyfile(Path(raw) / "config.py", tmp_path / "config.py")
    return tmp_path / "config.py"


def _apply(target):
    return subprocess.run([sys.executable, str(SCRIPT), str(target)], capture_output=True, text=True,
                          env=dict(os.environ, PYTHONUTF8="1"))


def _value(target, monkeypatch, setting=None):
    if setting is None:
        monkeypatch.delenv("VOICEMODE_SILENCE_THRESHOLD_MS", raising=False)
    else:
        monkeypatch.setenv("VOICEMODE_SILENCE_THRESHOLD_MS", setting)
    line, = [l for l in target.read_text(encoding="utf-8").splitlines() if l.startswith("SILENCE_THRESHOLD_MS = ")]
    ns = {"os": os}
    exec(line, ns)
    return ns["SILENCE_THRESHOLD_MS"]


def test_unset_is_1200_ms(config, monkeypatch):
    r = _apply(config)
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"  patched (silence default): {config}\n"
    assert _value(config, monkeypatch) == 1200


def test_a_set_value_wins(config, monkeypatch):
    assert _apply(config).returncode == 0
    assert _value(config, monkeypatch, "1000") == 1000


def test_the_template_names_the_default(config):
    assert _apply(config).returncode == 0
    text = config.read_text(encoding="utf-8")
    assert "# Silence threshold in milliseconds before stopping (default: 1200)\n# VOICEMODE_SILENCE_THRESHOLD_MS=1200\n" in text
    compile(text, "config.py", "exec")


def test_a_second_run_changes_nothing(config):
    assert _apply(config).returncode == 0
    before = config.read_bytes()
    again = _apply(config)
    assert (again.returncode, again.stdout, again.stderr) == (0, "", "")
    assert config.read_bytes() == before


def test_an_anchor_missing_leaves_the_file_untouched(tmp_path):
    target = tmp_path / "config.py"
    target.write_text("x = 1\n", encoding="utf-8")
    r = _apply(target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert target.read_text(encoding="utf-8") == "x = 1\n"


def test_crlf_is_kept(config):
    config.write_bytes(config.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert _apply(config).returncode == 0
    out = config.read_bytes()
    assert b'"1200"' in out and b"\n" not in out.replace(b"\r\n", b"")


def test_voice_sensitivity_assumes_the_same_default():
    spec = importlib.util.spec_from_file_location("vs_default", PATCHES / "voice_sensitivity.py")
    vs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vs)
    assert vs.DEFAULT_SILENCE_MS == 1200
