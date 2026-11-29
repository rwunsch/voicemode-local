"""patches/patch_voice_language.py on pristine voice-mode 9.2.0 tools/converse.py.

The converse tool tells the LLM which voices are language-locked. 9.2.0 (VM-2442) cut the
tool description; each parameter's text lives once in _PARAM_DESCRIPTIONS and both
signatures (the MCP wrapper and _converse_core) take it through _param(name). The note goes
into the "voice" entry, so both registrations carry it.

Run with: VM812_SRC=<dir holding pristine 9.2.0 converse.py>
"""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCH = REPO / "patches" / "patch_voice_language.py"
MARKER = "LANGUAGE-LOCKED VOICES"


def _src() -> Path:
    raw = os.environ.get("VM812_SRC")
    if not raw:
        pytest.skip("VM812_SRC not set (dir holding pristine voice-mode sources)")
    return Path(raw) / "converse.py"


def _run(target: Path):
    return subprocess.run([sys.executable, str(PATCH), str(target)], capture_output=True, text=True)


def _voice_description(text: str) -> str:
    """The "voice" value of _PARAM_DESCRIPTIONS, evaluated from the source."""
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_PARAM_DESCRIPTIONS" for t in node.targets):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Constant) and k.value == "voice":
                    return ast.literal_eval(v)
    raise AssertionError("_PARAM_DESCRIPTIONS['voice'] not found")


@pytest.fixture
def patched(tmp_path):
    target = tmp_path / "converse.py"
    target.write_bytes(_src().read_bytes())
    r = _run(target)
    assert r.returncode == 0, r.stdout + r.stderr
    return target


def test_the_voice_description_carries_the_note(patched):
    pristine = _voice_description(_src().read_text(encoding="utf-8"))
    now = _voice_description(patched.read_text(encoding="utf-8"))
    assert now.startswith(pristine)              # upstream's text first, unchanged
    note = now[len(pristine):]
    assert MARKER in note
    for needle in ("dm_martin", "p_de_*", "German", "English", "change the voice"):
        assert needle in note, needle


def test_both_registrations_take_the_described_voice(patched):
    text = patched.read_text(encoding="utf-8")
    # One text, two signatures: the MCP wrapper and _converse_core.
    assert text.count('voice: Annotated[Optional[str], _param("voice")] = None') == 2
    assert text.count(MARKER) == 1


def test_idempotent(patched):
    once = patched.read_bytes()
    r = _run(patched)
    assert r.returncode == 0 and "already patched" in r.stdout
    assert patched.read_bytes() == once


def test_drift_fails_and_writes_nothing(tmp_path):
    target = tmp_path / "converse.py"
    target.write_text("_PARAM_DESCRIPTIONS = {}\n")
    r = _run(target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert target.read_text() == "_PARAM_DESCRIPTIONS = {}\n"


def test_keeps_crlf(tmp_path):
    target = tmp_path / "converse.py"
    target.write_bytes(_src().read_bytes().replace(b"\n", b"\r\n"))
    r = _run(target)
    assert r.returncode == 0, r.stderr
    data = target.read_bytes()
    assert MARKER.encode() in data and b"\n" not in data.replace(b"\r\n", b"")
