"""patches/patch_heard_text_setting.py, after patch_heard_text_switch.py, on pristine 9.2.0 heard.py.

Review 2026-11-29: the heard log's switch read only os.environ and kept surrounding quotes, while
conversation_text.enabled() (the exchanges log, events, transcriptions) reads the environment,
then ~/.voicemode/voicemode.env, on every write. So VOICEMODE_SAVE_CONVERSATION_TEXT=false in
voicemode.env kept the exchanges log off but still wrote heard and spoken text to the heard log.
The new step reads the setting the same way, with a small stdlib parser embedded in heard.py
(the ride-along hook runs heard.py as a script under any python3: no voice_mode import, fast).
The two readers are compared here on one table, so they cannot drift apart.
"""
import importlib.util
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
SWITCH = PATCHES / "patch_heard_text_switch.py"
SCRIPT = PATCHES / "patch_heard_text_setting.py"
MARKER = "VML: HEARD TEXT SETTING"
SETTING = "VOICEMODE_SAVE_CONVERSATION_TEXT"


def _src() -> Path:
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine 9.2.0 sources)")
    path = Path(raw) / "heard.py"
    if not path.is_file():
        pytest.skip(f"{path} missing: heard.py is new in voice-mode 9.x")
    return path


def _run(script, target):
    return subprocess.run([sys.executable, str(script), str(target)], capture_output=True, text=True)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".voicemode").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.delenv(SETTING, raising=False)
    return h


@pytest.fixture
def patched(tmp_path):
    d = tmp_path / "patched"
    d.mkdir()
    target = d / "heard.py"
    target.write_bytes(_src().read_bytes())
    for script in (SWITCH, SCRIPT):
        r = _run(script, target)
        assert r.returncode == 0, r.stdout + r.stderr
    return target


def _load(path: Path):
    name = "vml_heard_" + uuid.uuid4().hex[:8]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _env_file(home, text):
    (home / ".voicemode" / "voicemode.env").write_text(text, encoding="utf-8")


def test_false_in_voicemode_env_writes_no_heard_file_without_a_restart(patched, home, tmp_path):
    heard = _load(patched)
    logs = tmp_path / "logs"
    _env_file(home, "VOICEMODE_SAVE_CONVERSATION_TEXT=false\n")
    rec = heard.turn("hello there", via="converse", directory=logs)
    assert rec["seq"] == 0 and not logs.exists()
    _env_file(home, "VOICEMODE_SAVE_CONVERSATION_TEXT=true\n")      # the same process
    heard.turn("now kept", directory=logs)
    assert [json.loads(l)["text"] for f in logs.glob("heard_*.jsonl")
            for l in f.read_text(encoding="utf-8").splitlines()] == ["now kept"]


@pytest.mark.parametrize("raw", ['"false"', "'off'", ' "No" ', "0"])
def test_a_quoted_value_in_the_environment_is_read(patched, home, tmp_path, monkeypatch, raw):
    heard = _load(patched)
    monkeypatch.setenv(SETTING, raw)
    heard.turn("x", directory=tmp_path / "logs")
    assert not (tmp_path / "logs").exists()


def test_the_environment_wins_over_the_file(patched, home, tmp_path, monkeypatch):
    heard = _load(patched)
    _env_file(home, "VOICEMODE_SAVE_CONVERSATION_TEXT=false\n")
    monkeypatch.setenv(SETTING, "true")
    heard.turn("x", directory=tmp_path / "logs")
    assert (tmp_path / "logs").exists()


TABLE = [  # (environment value or None, voicemode.env text or None)
    (None, None), ("false", None), ('"false"', None), ("OFF", None), ("true", None), ("", None),
    ("maybe", None), (None, "VOICEMODE_SAVE_CONVERSATION_TEXT=false\n"),
    (None, 'export VOICEMODE_SAVE_CONVERSATION_TEXT="no"\n'),
    (None, "﻿# c\r\nVOICEMODE_SAVE_CONVERSATION_TEXT = '0'\r\n"),
    (None, "VOICEMODE_SAVE_CONVERSATION_TEXT=false\nVOICEMODE_SAVE_CONVERSATION_TEXT=true\n"),
    (None, "OTHER=false\n"), ("yes", "VOICEMODE_SAVE_CONVERSATION_TEXT=false\n"),
    ("", "VOICEMODE_SAVE_CONVERSATION_TEXT=false\n"),
]


@pytest.mark.parametrize("env,text", TABLE)
def test_heard_reads_the_setting_as_conversation_text_does(patched, home, monkeypatch, env, text):
    sys.path.insert(0, str(PATCHES))
    try:
        import conversation_text
        import voice_pill_state
    finally:
        sys.path.remove(str(PATCHES))
    voice_pill_state._ENV_CACHE.clear()
    if env is not None:
        monkeypatch.setenv(SETTING, env)
    if text is not None:
        (home / ".voicemode" / "voicemode.env").write_bytes(text.encode("utf-8"))
    heard = _load(patched)
    assert heard.save_conversation_text() is conversation_text.enabled(), (env, text)


def test_heard_stays_standard_library_only_and_runs_as_a_script(patched, home, tmp_path):
    src = patched.read_text(encoding="utf-8")
    assert MARKER in src and "voice_mode" not in src.split('"""', 2)[2].split("def ", 1)[0]
    env = {k: v for k, v in os.environ.items() if k not in (SETTING, "PYTHONPATH")}
    env["HOME"] = str(home)
    r = subprocess.run([sys.executable, "-I", "-c",
                        f"import runpy; runpy.run_path({str(patched)!r}, run_name='not_main')"],
                       capture_output=True, text=True, env=env, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr


def test_idempotent_and_drift(patched, tmp_path):
    before = patched.read_bytes()
    r = _run(SCRIPT, patched)
    assert r.returncode == 0 and "already patched" in r.stdout
    assert patched.read_bytes() == before
    bare = tmp_path / "bare" / "heard.py"
    bare.parent.mkdir()
    bare.write_bytes(_src().read_bytes())               # without the switch: its anchor is missing
    r = _run(SCRIPT, bare)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert bare.read_bytes() == _src().read_bytes()


def test_keeps_crlf(tmp_path):
    target = tmp_path / "crlf" / "heard.py"
    target.parent.mkdir()
    target.write_bytes(_src().read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    for script in (SWITCH, SCRIPT):
        assert _run(script, target).returncode == 0
    data = target.read_bytes()
    assert data.count(b"\n") == data.count(b"\r\n") and MARKER.encode() in data
