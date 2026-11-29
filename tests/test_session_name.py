"""Tests for patch_session_name.py — distinguishable conch names per session.

voice-mode 9.2.0 names a session by ``_conch_agent_name`` (#556): VOICEMODE_SESSION_NAME,
else the project folder. This patch folds our sources into it: the Claude session's
user-set name, the session-label file and the Copilot chat title, between the two.

Run:
    VM812_SRC=<dir with pristine 9.2.0 converse.py> pytest tests/test_session_name.py
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"


@pytest.fixture(scope="module")
def src_dir() -> Path:
    raw = os.environ.get("VM812_SRC")
    if not raw:
        pytest.skip("VM812_SRC not set (dir holding pristine 8.12.0 sources)")
    p = Path(raw)
    if not (p / "converse.py").exists():
        pytest.fail(f"VM812_SRC={p} has no converse.py")
    return p


@pytest.fixture(scope="module")
def patched(tmp_path_factory, src_dir) -> str:
    work = tmp_path_factory.mktemp("sessname")
    target = work / "converse.py"
    shutil.copy(src_dir / "converse.py", target)
    r = subprocess.run(
        [sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"patch failed: {r.stderr}"
    return target.read_text()


@pytest.fixture(scope="module")
def resolver(patched):
    """Extract and exec just the helper, so no voice_mode import is needed."""
    m = re.search(r"\ndef _vml_session_name\(\) -> str:.*?\n    return \"converse\"\n",
                  patched, re.S)
    assert m, "helper not found in patched source"
    ns = {}
    exec(m.group(0), ns)
    return ns["_vml_session_name"]


@pytest.fixture
def clean_env(monkeypatch):
    monkeypatch.delenv("VOICEMODE_SESSION_NAME", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    # These tests put Claude Code's registry under a temp HOME; conftest's CLAUDE_CONFIG_DIR
    # (which keeps session_wake off real sessions) would otherwise point elsewhere.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


# --- the patch itself -------------------------------------------------------

def _conch_agent_name(patched, resolver):
    """Upstream's _conch_agent_name as patched, run with the helper beside it."""
    m = re.search(r"\ndef _conch_agent_name\(project_path: Optional\[str\]\) -> str:\n.*?\n(?=\S)",
                  patched, re.S)
    assert m, "_conch_agent_name not found in patched source"
    ns = {"Optional": __import__("typing").Optional, "os": os, "_vml_session_name": resolver}
    exec(m.group(0), ns)
    return ns["_conch_agent_name"]


def test_conch_agent_name_delegates_to_our_helper(patched):
    """9.2.0 (#556): the Conch and the queue both take resolved_agent_name, which
    _conch_agent_name gives. Its body now asks our helper; upstream's folder step is gone."""
    body = patched[patched.index("\ndef _conch_agent_name("):]
    body = body[:body.index("\n\n\n") + 1]
    assert "    return _vml_session_name()  # voicemode-local session name\n" in body
    assert "os.path.basename(os.path.normpath(project_path))" not in body
    # The two sites #556 changed, untouched: both use the resolved name.
    assert "agent_name=resolved_agent_name," in patched
    assert "agent=resolved_agent_name," in patched
    assert "resolved_agent_name = _conch_agent_name(resolved_project_path)" in patched


def test_conch_agent_name_follows_our_order(patched, resolver, monkeypatch, clean_env, tmp_path):
    name = _conch_agent_name(patched, resolver)
    home = tmp_path / "home"
    d = home / ".voicemode" / "session_names"
    d.mkdir(parents=True)
    (d / "SID9.txt").write_text("label-file\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "SID9")
    work = tmp_path / "some-repo"
    work.mkdir()
    monkeypatch.chdir(work)
    assert name(str(work)) == "label-file"          # upstream would say "some-repo"
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "explicit")
    assert name(str(work)) == "explicit"
    monkeypatch.delenv("VOICEMODE_SESSION_NAME")
    (d / "SID9.txt").unlink()
    assert name(str(work)) == "some-repo"
    assert name(None) == "some-repo"                # the caller passes os.getcwd() or None


def test_drift_names_the_anchor(tmp_path):
    target = tmp_path / "converse.py"
    target.write_text("def _conch_agent_name(project_path):\n    return 'x'\n")
    r = subprocess.run([sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
                       capture_output=True, text=True)
    assert r.returncode == 1
    assert "ANCHOR DRIFT" in r.stderr and "_conch_agent_name" in r.stderr
    assert target.read_text() == "def _conch_agent_name(project_path):\n    return 'x'\n"


def test_helper_is_module_level(patched):
    """A nested def would not be in scope at the Conch construction site."""
    assert re.search(r"^def _vml_session_name", patched, re.M), \
        "helper is indented — it must be module-level"


def test_helper_defined_before_use(patched):
    assert patched.index("def _vml_session_name") < patched.index("return _vml_session_name()")
    assert patched.count("\ndef _vml_session_name() -> str:") == 1


# --- resolution order -------------------------------------------------------

def test_env_override_wins(resolver, monkeypatch, clean_env):
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "queue-naming")
    assert resolver() == "queue-naming"


def test_env_override_is_stripped(resolver, monkeypatch, clean_env):
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "  windows-port \n")
    assert resolver() == "windows-port"


def test_blank_env_falls_through(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "   ")
    monkeypatch.chdir(tmp_path)
    assert resolver() == tmp_path.name


def test_session_names_file_is_read(resolver, monkeypatch, clean_env, tmp_path):
    home = tmp_path / "home"
    d = home / ".voicemode" / "session_names"
    d.mkdir(parents=True)
    (d / "SID123.txt").write_text("  upstream-realign \n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "SID123")
    assert resolver() == "upstream-realign"


def test_missing_label_file_falls_back_to_cwd(resolver, monkeypatch, clean_env, tmp_path):
    home = tmp_path / "home"
    (home / ".voicemode" / "session_names").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "NOSUCH")
    work = tmp_path / "my-repo"
    work.mkdir()
    monkeypatch.chdir(work)
    assert resolver() == "my-repo"


def test_label_is_length_capped(resolver, monkeypatch, clean_env):
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "x" * 500)
    assert len(resolver()) == 64


def test_never_raises_on_an_unreadable_home(resolver, monkeypatch, clean_env, tmp_path):
    """A label is a convenience — it must never cost the caller a turn."""
    # HOME points at a regular FILE, so the session_names path is not a dir.
    broken = tmp_path / "not-a-dir"
    broken.write_text("")
    monkeypatch.setenv("HOME", str(broken))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "SID")
    assert isinstance(resolver(), str)


def test_never_raises_when_cwd_is_gone(resolver, monkeypatch, clean_env, tmp_path):
    """os.getcwd() raises if the working directory was deleted underneath us."""
    gone = tmp_path / "vanishing"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    assert resolver() == "converse"  # final fallback, no exception


# --- the name the user gave the Claude session (Robert, 2026-11-05) ----------
# Claude Code keeps ~/.claude/sessions/<pid>.json with sessionId, name and nameSource
# ("user" after /rename or a launch name, "derived" otherwise). Read 2026-11-05 on this
# machine: 48 user, 17 derived, 80 without a name, n=150 files.

def _claude_session(home, pid, sid, name, source):
    d = home / ".claude" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    rec = {"pid": pid, "sessionId": sid, "cwd": "/x", "kind": "interactive"}
    if name is not None:
        rec.update(name=name, nameSource=source)
    (d / f"{pid}.json").write_text(__import__("json").dumps(rec))


def test_a_name_the_user_set_wins_over_the_label_file(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    _claude_session(tmp_path, 4242, "s1", "FELIX-MAC", "user")
    labels = tmp_path / ".voicemode" / "session_names"
    labels.mkdir(parents=True)
    (labels / "s1.txt").write_text("agent-label")
    assert resolver() == "FELIX-MAC"


def test_a_derived_name_is_not_used(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    _claude_session(tmp_path, 4242, "s1", "felix-framework-30", "derived")
    monkeypatch.chdir(tmp_path)
    assert resolver() == tmp_path.name


def test_the_session_is_found_by_its_id_not_by_another_session(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "mine")
    _claude_session(tmp_path, 1, "other", "NOT-ME", "user")
    _claude_session(tmp_path, 2, "mine", "ME", "user")
    assert resolver() == "ME"


def test_without_a_session_id_the_parent_process_is_used(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _claude_session(tmp_path, os.getppid(), "whatever", "PARENT", "user")
    assert resolver() == "PARENT"


def test_claude_config_dir_is_honoured(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    d = tmp_path / "cfg" / "sessions"
    d.mkdir(parents=True)
    (d / "9.json").write_text('{"sessionId": "s1", "name": "CFG", "nameSource": "user"}')
    assert resolver() == "CFG"


def test_a_broken_session_file_falls_through(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    d = tmp_path / ".claude" / "sessions"
    d.mkdir(parents=True)
    (d / "1.json").write_text("{not json")
    (d / "2.json").write_text('{"sessionId": "s1", "name": 7, "nameSource": "user"}')
    monkeypatch.chdir(tmp_path)
    assert resolver() == tmp_path.name


def test_env_still_wins_over_the_session_name(resolver, monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "explicit")
    _claude_session(tmp_path, 4242, "s1", "FELIX-MAC", "user")
    assert resolver() == "explicit"


def test_a_venv_patched_before_the_session_name_lookup_gets_it(tmp_path, src_dir):
    sys.path.insert(0, str(PATCHES))
    try:
        import importlib
        mod = importlib.reload(importlib.import_module("patch_session_name"))
    finally:
        sys.path.remove(str(PATCHES))
    target = tmp_path / "converse.py"
    shutil.copy(src_dir / "converse.py", target)
    assert subprocess.run([sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
                          capture_output=True).returncode == 0
    # What a venv patched by the previous version holds: helper without the new step.
    target.write_text(target.read_text().replace(mod.R_CLAUDE_NAME, mod.A_CLAUDE_NAME))
    assert mod.CLAUDE_NAME_MARKER not in target.read_text()
    r = subprocess.run([sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert target.read_text().count(mod.CLAUDE_NAME_MARKER) == 1
    r = subprocess.run([sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
                       capture_output=True, text=True)
    assert "already patched" in r.stdout


# --- the Copilot chat's title (2026-11-11, Robert: yes) -----------------------
# The Copilot app gives each MCP connector COPILOT_AGENT_SESSION_ID (= its
# session-state/<id> folder) and COPILOT_SESSION_CWD (= <COPILOT_HOME>/chats/<date>/<slug>);
# the chat's title is `name:` in session-state/<id>/workspace.yaml (FELIX-voice, read on
# Robert's laptop 2026-11-11, n=2 chats). Copilot renames chats, so it is read on every call.

def _copilot_chat(tmp_path, monkeypatch, sid="90cbe34e", name="Voicemode test session a",
                  slug="jubilant-barnacle-90cbe34e", set_home=True):
    home = tmp_path / "copilot"
    ws = home / "session-state" / sid
    ws.mkdir(parents=True)
    if name is not None:
        (ws / "workspace.yaml").write_text(f"id: {sid}\nname: {name}\ncwd: x\n", encoding="utf-8")
    chat_dir = home / "chats" / "2026-11-11" / slug
    chat_dir.mkdir(parents=True)
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", sid)
    monkeypatch.setenv("COPILOT_SESSION_CWD", str(chat_dir))
    if set_home:
        monkeypatch.setenv("COPILOT_HOME", str(home))
    else:
        monkeypatch.delenv("COPILOT_HOME", raising=False)
    return ws


@pytest.fixture
def no_copilot(monkeypatch):
    for k in ("COPILOT_AGENT_SESSION_ID", "COPILOT_SESSION_CWD", "COPILOT_HOME"):
        monkeypatch.delenv(k, raising=False)


def test_a_copilot_chat_is_named_by_its_title(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _copilot_chat(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert resolver() == "Voicemode test session a"


def test_a_renamed_copilot_chat_is_read_again(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _copilot_chat(tmp_path, monkeypatch)
    assert resolver() == "Voicemode test session a"
    (ws / "workspace.yaml").write_text('name: "Voice test session"\n', encoding="utf-8")
    assert resolver() == "Voice test session"


def test_copilot_home_is_derived_from_the_chat_folder(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _copilot_chat(tmp_path, monkeypatch, set_home=False)
    assert resolver() == "Voicemode test session a"


def test_without_a_title_the_chat_slug_is_used(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _copilot_chat(tmp_path, monkeypatch, name=None)
    assert resolver() == "jubilant-barnacle-90cbe34e"


def test_a_session_id_with_a_path_in_it_is_not_followed(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _copilot_chat(tmp_path, monkeypatch)
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "../../etc")
    assert resolver() == "jubilant-barnacle-90cbe34e"


def test_the_env_override_still_wins_over_copilot(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    _copilot_chat(tmp_path, monkeypatch)
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "explicit")
    assert resolver() == "explicit"


def test_outside_copilot_nothing_changes(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert resolver() == tmp_path.name


def test_a_venv_patched_before_the_copilot_step_gets_it(tmp_path, src_dir):
    sys.path.insert(0, str(PATCHES))
    try:
        import importlib
        mod = importlib.reload(importlib.import_module("patch_session_name"))
    finally:
        sys.path.remove(str(PATCHES))
    target = tmp_path / "converse.py"
    shutil.copy(src_dir / "converse.py", target)
    assert subprocess.run([sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
                          capture_output=True).returncode == 0
    target.write_text(target.read_text().replace(mod.R_COPILOT_NAME, mod.A_COPILOT_NAME))
    assert mod.COPILOT_NAME_MARKER not in target.read_text()
    r = subprocess.run([sys.executable, str(PATCHES / "patch_session_name.py"), str(target)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert target.read_text().count(mod.COPILOT_NAME_MARKER) == 1


@pytest.mark.parametrize("yaml_text,want", [
    ('name: |\n  Voice test\n', "Voice test"),                          # block scalar
    ('name: >\n  Voice\n  test\n', "Voice test"),                       # folded block
    ('name: "Robert\'s \\"voice\\" test"\n', 'Robert\'s "voice" test'),  # escaped quotes
    ("name: 'Robert''s test'\n", "Robert's test"),                       # YAML '' escape
    ('name: |\n  line one\n  line two\n', "line one line two"),        # no newline in a label
])
def test_copilot_titles_are_read_as_yaml(resolver, monkeypatch, clean_env, no_copilot, tmp_path, yaml_text, want):
    # v1.1.1 final review minor: block scalars and escaped quotes were taken literally.
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _copilot_chat(tmp_path, monkeypatch)
    (ws / "workspace.yaml").write_text(yaml_text, encoding="utf-8")
    assert resolver() == want


def test_unparsable_yaml_falls_back_to_the_name_line(resolver, monkeypatch, clean_env, no_copilot, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    ws = _copilot_chat(tmp_path, monkeypatch)
    (ws / "workspace.yaml").write_text('name: Voice test\nbad: [unclosed\n', encoding="utf-8")
    assert resolver() == "Voice test"
