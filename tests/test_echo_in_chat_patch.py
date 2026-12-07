"""patches/patch_echo_in_chat.py: converse's tool description asks the agent to write each
spoken turn into the chat again, with configurable names.

Upstream 8.12.0's description asked for `> **ASSISTANT (voicemode):** <message>` and
`> **USER (voicemode):** <reply>`; 9.2.0 dropped it (VM-2442). Owner's decision 2026-12-07:
put it back, default on, labels from VOICEMODE_ECHO_ASSISTANT_LABEL (default Claude) and
VOICEMODE_ECHO_USER_LABEL (default User), off with VOICEMODE_ECHO_IN_CHAT=false. Read when
voice-mode starts (the description is built at import): the environment, then voicemode.env.

Applied to pristine voice-mode sources (VM_SRC); the decorator is run on its own, with the real
voice_pill_state.py in a stand-in voice_mode package and HOME in tmp_path.
"""
import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
PATCHER = PATCHES / "patch_echo_in_chat.py"
SETTINGS = ("VOICEMODE_ECHO_IN_CHAT", "VOICEMODE_ECHO_ASSISTANT_LABEL", "VOICEMODE_ECHO_USER_LABEL")

DEFAULT_LINE = ("Echo each turn in the chat, verbatim: `> **Claude (voicemode):** <message>` "
                "before calling, and `> **User (voicemode):** <reply>` after a reply.")


def _run(target):
    return subprocess.run([sys.executable, str(PATCHER), str(target)], capture_output=True, text=True)


def _pristine(tmp_path, crlf=False):
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set")
    target = tmp_path / "converse.py"
    data = (Path(raw) / "converse.py").read_bytes()
    target.write_bytes(data.replace(b"\n", b"\r\n") if crlf else data)
    return target


@pytest.fixture
def env(tmp_path, monkeypatch):
    """No echo settings in the environment, HOME in tmp_path, voice_mode.voice_pill_state importable."""
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("VOICEMODE_BASE_DIR", raising=False)
    home = tmp_path / "home"
    (home / ".voicemode").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    pkg = tmp_path / "pkg" / "voice_mode"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    shutil.copy(PATCHES / "voice_pill_state.py", pkg / "voice_pill_state.py")
    monkeypatch.syspath_prepend(str(tmp_path / "pkg"))
    for mod in [m for m in sys.modules if m == "voice_mode" or m.startswith("voice_mode.")]:
        monkeypatch.delitem(sys.modules, mod)
    return home / ".voicemode" / "voicemode.env"


@pytest.fixture
def patched(tmp_path):
    target = _pristine(tmp_path)
    r = _run(target)
    assert r.returncode == 0, r.stdout + r.stderr
    return target


def _converse_def(tree):
    return next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "converse")


def _describe(target):
    """converse's description as @mcp.tool() would read it: the patched decorator run on a
    function carrying converse's docstring, in the conditions the test set up."""
    text = target.read_text(encoding="utf-8")
    tree = ast.parse(text)
    helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_vml_echo_in_chat")
    namespace = {}
    exec(ast.get_source_segment(text, helper), namespace)

    def fn():
        pass
    fn.__doc__ = ast.get_docstring(_converse_def(tree), clean=False)
    return namespace["_vml_echo_in_chat"](fn).__doc__


def _upstream_doc(tmp_path):
    up = tmp_path / "upstream"
    up.mkdir(exist_ok=True)
    return ast.get_docstring(_converse_def(ast.parse(_pristine(up).read_text(encoding="utf-8"))), clean=False)


def test_default_description_asks_for_the_echo_with_claude_and_user(env, patched, tmp_path):
    doc = _describe(patched)
    upstream = _upstream_doc(tmp_path)
    assert doc.count(DEFAULT_LINE) == 1
    # Its own paragraph, right before the resources line; nothing else changes.
    assert "\n\n" + DEFAULT_LINE + "\n\nResources: voicemode://docs" in doc
    assert doc.replace(DEFAULT_LINE + "\n\n", "", 1) == upstream


def test_labels_come_from_the_environment(env, patched, monkeypatch):
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", "FELIX")
    monkeypatch.setenv("VOICEMODE_ECHO_USER_LABEL", "Robert")
    doc = _describe(patched)
    assert "`> **FELIX (voicemode):** <message>`" in doc
    assert "`> **Robert (voicemode):** <reply>`" in doc
    assert "**Claude (voicemode)" not in doc and "**User (voicemode)" not in doc


def test_labels_come_from_voicemode_env_and_the_environment_wins(env, patched, monkeypatch):
    env.write_text('# echo\nexport VOICEMODE_ECHO_ASSISTANT_LABEL="Copilot"\n'
                   "VOICEMODE_ECHO_USER_LABEL='Stephan'\n")
    doc = _describe(patched)
    assert "**Copilot (voicemode):** <message>" in doc and "**Stephan (voicemode):** <reply>" in doc
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", "FELIX")
    doc = _describe(patched)
    assert "**FELIX (voicemode):** <message>" in doc and "**Stephan (voicemode):** <reply>" in doc


@pytest.mark.parametrize("value", ["false", "0", "no", "off", "OFF", " False ", '"false"'])
def test_switched_off_the_description_is_upstreams_to_the_byte(env, patched, tmp_path, monkeypatch, value):
    monkeypatch.setenv("VOICEMODE_ECHO_IN_CHAT", value)
    assert _describe(patched) == _upstream_doc(tmp_path)


def test_switched_off_in_voicemode_env(env, patched, tmp_path):
    env.write_text("VOICEMODE_ECHO_IN_CHAT=false\n")
    assert _describe(patched) == _upstream_doc(tmp_path)


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "", "maybe"])
def test_any_other_value_keeps_it_on(env, patched, monkeypatch, value):
    monkeypatch.setenv("VOICEMODE_ECHO_IN_CHAT", value)
    assert DEFAULT_LINE in _describe(patched)


def test_a_label_cannot_break_the_markdown(env, patched, monkeypatch):
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", "  **Fe`lix**\r\nx  ")
    monkeypatch.setenv("VOICEMODE_ECHO_USER_LABEL", " * ` ")
    doc = _describe(patched)
    assert "`> **Felix x (voicemode):** <message>`" in doc   # the line break becomes one space
    assert "`> **User (voicemode):** <reply>`" in doc   # blank after cleaning: the default


def test_label_whitespace_collapses_to_single_spaces(env, patched, monkeypatch):
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", "Fe\tlix \u00a0 \u2003 Bot")
    doc = _describe(patched)
    assert "`> **Fe lix Bot (voicemode):** <message>`" in doc


@pytest.mark.parametrize("raw", ['"Felix"', "'Felix'", ' "Felix" '])
def test_matching_quotes_around_a_label_are_stripped_from_the_environment(env, patched, monkeypatch, raw):
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", raw)
    assert "`> **Felix (voicemode):** <message>`" in _describe(patched)


def test_a_label_is_capped_at_40_characters(env, patched, monkeypatch):
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", "A" * 39 + "B" * 30)
    doc = _describe(patched)
    assert "`> **" + "A" * 39 + "B (voicemode):** <message>`" in doc
    assert "BB" not in doc


@pytest.mark.parametrize("raw", ["", "   ", '""', "\t\u00a0", "''"])
def test_an_empty_label_falls_back_to_the_default(env, patched, monkeypatch, raw):
    monkeypatch.setenv("VOICEMODE_ECHO_ASSISTANT_LABEL", raw)
    monkeypatch.setenv("VOICEMODE_ECHO_USER_LABEL", raw)
    assert DEFAULT_LINE in _describe(patched)


def test_a_broken_settings_reader_falls_back_to_the_environment(env, patched, monkeypatch, tmp_path):
    (tmp_path / "pkg" / "voice_mode" / "voice_pill_state.py").write_text("raise ImportError('gone')\n")
    env.write_text("VOICEMODE_ECHO_ASSISTANT_LABEL=FromFile\n")
    monkeypatch.setenv("VOICEMODE_ECHO_USER_LABEL", "FromEnv")
    doc = _describe(patched)
    assert "**Claude (voicemode):** <message>" in doc and "**FromEnv (voicemode):** <reply>" in doc


def test_only_the_tool_is_decorated_and_the_file_compiles(patched):
    text = patched.read_text(encoding="utf-8")
    compile(text, str(patched), "exec")
    assert "@mcp.tool()\n@_vml_echo_in_chat\nasync def converse(\n" in text
    assert text.count("@_vml_echo_in_chat\n") == 1
    tree = ast.parse(text)
    names = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    assert names.index("_vml_echo_in_chat") < names.index("converse")


@pytest.mark.parametrize("crlf", [False, True], ids=["LF", "CRLF"])
def test_idempotent_keeps_endings_and_refuses_a_changed_file(tmp_path, crlf):
    target = _pristine(tmp_path, crlf)
    r = _run(target)
    assert r.returncode == 0 and "patched (echo in chat)" in r.stdout, r.stdout + r.stderr
    once = target.read_bytes()
    r = _run(target)
    assert r.returncode == 0 and "already patched (echo in chat)" in r.stdout
    assert target.read_bytes() == once
    if crlf:
        assert b"\n" not in once.replace(b"\r\n", b"")
    other = tmp_path / "converse2" / "converse.py"
    other.parent.mkdir()
    other.write_text("@mcp.tool()\nasync def other():\n    pass\n")
    before = other.read_bytes()
    r = _run(other)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert other.read_bytes() == before


def test_refuses_another_file_name(tmp_path):
    other = tmp_path / "core.py"
    other.write_text("x = 1\n")
    assert _run(other).returncode == 2
