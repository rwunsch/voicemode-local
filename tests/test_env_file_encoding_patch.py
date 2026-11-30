"""voicemode.env is written as UTF-8 and read whatever encoding wrote it (patches/patch_env_file_encoding.py).

Windows VM 2026-11-30 (FELIX-voice, release/9.2-perchat da3cdf5, reproduced 3/3): two voice
sessions died before initialize in config.load_voicemode_env, `lines = f.readlines()`:
UnicodeDecodeError 0xd7 at 8020. Upstream writes the default template with open(path, 'w')
and reads every config file with open(path, 'r'), both in the locale encoding. The template
holds "~2x realtime" with a multiplication sign: a process outside UTF-8 mode writes it as
cp1252 0xD7, and every later process in UTF-8 mode (ours, PYTHONUTF8=1) cannot read it.
Verified there: PYTHONUTF8=0 wrote 0xD7 at 8020, PYTHONUTF8=1 wrote C3 97 (n=1 each).
Present in 8.12.0 too. Run with:
VM_SRC=<dir holding pristine voice-mode sources> pytest tests/test_env_file_encoding_patch.py
"""
import ast
import io
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
SCRIPT = PATCHES / "patch_env_file_encoding.py"
MARKER = "VML: ENV FILE ENCODING"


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


def _loader(target, home, cwd, monkeypatch):
    """Exec only the env-file functions of the patched config.py (no import side effects),
    with HOME and the working directory pointed at a scratch dir."""
    source = target.read_text(encoding="utf-8")
    names = {"find_voicemode_env_files", "load_voicemode_env", "_vml_env_text"}
    nodes = [n for n in ast.parse(source).body if getattr(n, "name", "") in names]
    assert {n.name for n in nodes} == names
    # Only what config.py itself imports at the top: no sys, no io (the patch imports them).
    ns = {"os": os, "Path": Path, "logging": logging, "logger": logging.getLogger("voicemode")}
    for node in nodes:
        exec(compile(ast.get_source_segment(source, node), str(target), "exec"), ns)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(cwd)
    return ns


def _env_file(home):
    path = home / ".voicemode" / "voicemode.env"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_applies_compiles_and_is_idempotent(config):
    r = _apply(config)
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"  patched (env file encoding): {config}\n"
    text = config.read_text(encoding="utf-8")
    compile(text, "config.py", "exec")
    assert MARKER in text
    again = _apply(config)
    assert again.returncode == 0 and config.read_text(encoding="utf-8") == text
    assert again.stdout == "" and again.stderr == ""


def test_a_cp1252_file_loads_and_names_its_path(config, tmp_path, monkeypatch, capsys):
    assert _apply(config).returncode == 0
    home, cwd = tmp_path / "home", tmp_path / "work"
    cwd.mkdir()
    path = _env_file(home)
    path.write_bytes("# ~2× realtime\nVML_TEST_ENC_KEY=on\n".encode("cp1252"))
    monkeypatch.delenv("VML_TEST_ENC_KEY", raising=False)
    ns = _loader(config, home, cwd, monkeypatch)
    ns["load_voicemode_env"]()          # pristine: UnicodeDecodeError in UTF-8 mode
    assert os.environ.get("VML_TEST_ENC_KEY") == "on"
    err = capsys.readouterr().err
    assert str(path) in err and "not UTF-8" in err


def test_a_utf8_file_loads_silently_even_with_a_bom_and_crlf(config, tmp_path, monkeypatch, capsys):
    assert _apply(config).returncode == 0
    home, cwd = tmp_path / "home", tmp_path / "work"
    cwd.mkdir()
    _env_file(home).write_bytes(b"\xef\xbb\xbfVML_TEST_ENC_BOM=yes\r\n# ~2\xc3\x97\r\n")
    monkeypatch.delenv("VML_TEST_ENC_BOM", raising=False)
    ns = _loader(config, home, cwd, monkeypatch)
    ns["load_voicemode_env"]()
    assert os.environ.get("VML_TEST_ENC_BOM") == "yes"
    assert capsys.readouterr().err == ""


def test_the_default_template_is_written_as_utf8(config, tmp_path, monkeypatch):
    assert _apply(config).returncode == 0
    home, cwd = tmp_path / "home", tmp_path / "work"
    cwd.mkdir()
    ns = _loader(config, home, cwd, monkeypatch)
    ns["load_voicemode_env"]()
    raw = (home / ".voicemode" / "voicemode.env").read_bytes()
    assert b"\xc3\x97" in raw          # the template's multiplication sign, as UTF-8
    raw.decode("utf-8")


def test_an_anchor_missing_leaves_the_file_untouched(tmp_path):
    target = tmp_path / "config.py"
    target.write_text("x = 1\n", encoding="utf-8")
    r = _apply(target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert target.read_text(encoding="utf-8") == "x = 1\n"


def test_crlf_is_kept(config):
    raw = config.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    config.write_bytes(raw)
    assert _apply(config).returncode == 0
    out = config.read_bytes()
    assert MARKER.encode() in out and b"\n" not in out.replace(b"\r\n", b"")
