"""The two converse patch steps of per-chat names (docs/voice-pill/per-chat-interface.md).

patch_session_label_override.py: the session-label file keyed by COPILOT_AGENT_SESSION_ID (the
voice_session_name tool's override in a Copilot chat) ranks above the Copilot chat title.

patch_spoken_name.py: text_to_speech_with_failover and synthesize_turn_with_failover say the
session's name before the message when voice_pill_state.name_prefix says it is due, and record
the speaker after a spoken turn. The caller's message (what the exchanges log stores) is unchanged.

Run with VM_SRC=<dir holding pristine voice-mode 9.2.0 sources>.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
SOURCES = {
    "control_channel.py": "control_channel.py", "control_socket.py": "control_socket.py",
    "core.py": "core.py", "simple_failover.py": "simple_failover.py", "streaming.py": "streaming.py",
    "audio_player.py": "audio_player.py",
    "server.py": "server.py", "tools/converse.py": "converse.py", "conch_notify.py": "conch_notify.py",
    "conch_queue.py": "conch_queue.py", "conch.py": "conch.py", "config.py": "config.py",
    "tools/configuration_management.py": "configuration_management.py",
    "conversation_logger.py": "conversation_logger.py", "provider_discovery.py": "provider_discovery.py",
    "voice_profiles.py": "voice_profiles.py", "heard.py": "heard.py",
}


def _src():
    raw = os.environ.get("VM_SRC")
    if not raw:
        pytest.skip("VM_SRC not set (dir holding pristine voice-mode sources)")
    return Path(raw)


def _run(script, target):
    return subprocess.run([sys.executable, str(PATCHES / script), str(target)],
                          capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))


@pytest.fixture(scope="module")
def applied(tmp_path_factory):
    """A pristine 9.2.0 tree with the whole default manifest applied."""
    src = _src()
    pkg = tmp_path_factory.mktemp("perchat") / "voice_mode"
    (pkg / "tools").mkdir(parents=True)
    for rel, name in SOURCES.items():
        shutil.copyfile(src / name, pkg / rel)
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(pkg)],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"))
    assert r.returncode == 0, r.stdout + r.stderr
    return pkg


# -- the manifests -------------------------------------------------------------------------

@pytest.mark.parametrize("manifest", ["manifest.json", "manifest.windows.json"])
def test_both_steps_are_in_both_manifests(manifest):
    steps = json.loads((PATCHES / manifest).read_text(encoding="utf-8"))["steps"]
    names = [s.get("patch") for s in steps]
    for script in ("patch_session_label_override.py", "patch_spoken_name.py"):
        assert script in names
        assert names.index(script) > names.index("patch_session_name.py")
        assert names.index(script) > names.index("patch_voice_pill.py")


# -- the label override ranks above the Copilot title ----------------------------------------

@pytest.fixture(scope="module")
def resolver(tmp_path_factory):
    target = tmp_path_factory.mktemp("label") / "converse.py"
    shutil.copyfile(_src() / "converse.py", target)
    for script in ("patch_session_name.py", "patch_session_label_override.py"):
        r = _run(script, target)
        assert r.returncode == 0, r.stdout + r.stderr
    text = target.read_text(encoding="utf-8")
    m = re.search(r"\ndef _vml_session_name\(\) -> str:.*?\n    return \"converse\"\n", text, re.S)
    assert m
    ns = {}
    exec(m.group(0), ns)
    return ns["_vml_session_name"]


@pytest.fixture
def copilot(monkeypatch, tmp_path):
    """Only COPILOT_AGENT_SESSION_ID: a Copilot chat titled "Chat title", HOME in tmp_path."""
    for key in ("VOICEMODE_SESSION_NAME", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR", "COPILOT_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / "copilot"
    (home / "session-state" / "90cbe34e").mkdir(parents=True)
    (home / "session-state" / "90cbe34e" / "workspace.yaml").write_text("name: Chat title\n")
    chat = home / "chats" / "2026-11-29" / "slug-90cbe34e"
    chat.mkdir(parents=True)
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "90cbe34e")
    monkeypatch.setenv("COPILOT_SESSION_CWD", str(chat))
    monkeypatch.chdir(tmp_path)
    labels = tmp_path / ".voicemode" / "session_names"
    labels.mkdir(parents=True)
    return labels


def test_without_an_override_the_copilot_title_names_it(resolver, copilot):
    assert resolver() == "Chat title"


def test_the_override_ranks_above_the_copilot_title(resolver, copilot):
    (copilot / "90cbe34e.txt").write_text("Queue naming\n")
    assert resolver() == "Queue naming"


def test_an_empty_override_falls_through_to_the_title(resolver, copilot):
    (copilot / "90cbe34e.txt").write_text("  \n")
    assert resolver() == "Chat title"


def test_the_launch_name_still_wins(resolver, copilot, monkeypatch):
    (copilot / "90cbe34e.txt").write_text("Queue naming")
    monkeypatch.setenv("VOICEMODE_SESSION_NAME", "launch")
    assert resolver() == "launch"


@pytest.mark.parametrize("sid", ["../x", "a/b", "..", "."])
def test_a_copilot_id_with_a_path_is_not_followed(resolver, copilot, monkeypatch, tmp_path, sid):
    (tmp_path / ".voicemode" / "x.txt").write_text("escaped")
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", sid)
    assert resolver() != "escaped"


def test_the_label_step_is_idempotent_and_needs_the_session_name_patch(tmp_path):
    target = tmp_path / "converse.py"
    shutil.copyfile(_src() / "converse.py", target)
    r = _run("patch_session_label_override.py", target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr
    assert _run("patch_session_name.py", target).returncode == 0
    assert _run("patch_session_label_override.py", target).returncode == 0
    once = target.read_bytes()
    r = _run("patch_session_label_override.py", target)
    assert r.returncode == 0 and "already patched" in r.stdout
    assert target.read_bytes() == once


def test_the_label_step_keeps_crlf(tmp_path):
    target = tmp_path / "converse.py"
    target.write_bytes((_src() / "converse.py").read_bytes().replace(b"\n", b"\r\n"))
    assert _run("patch_session_name.py", target).returncode == 0
    assert _run("patch_session_label_override.py", target).returncode == 0
    data = target.read_bytes()
    assert b"\n" not in data.replace(b"\r\n", b"")


# -- the spoken name -----------------------------------------------------------------------

def _wrappers(converse_text, state, inner_calls, ok=True):
    """Exec the patch's block with fake inner functions and a fake voice_pill_state."""
    start = converse_text.index("# voicemode-local spoken name:")
    end = converse_text.index("\n\n\n# ---", start)
    block = converse_text[start:end]

    async def inner_tts(message, voice=None, **kw):
        inner_calls.append(("tts", message, voice))
        return (ok, {}, {})

    async def inner_synth(message, voice=None, **kw):
        inner_calls.append(("synth", message, voice))
        return (ok, None, None, {}, {})
    ns = {"os": os, "logger": types.SimpleNamespace(warning=lambda *a, **k: None),
          "voice_pill_state": state, "text_to_speech_with_failover": inner_tts,
          "synthesize_turn_with_failover": inner_synth, "functools": __import__("functools")}
    exec(block, ns)
    return ns


class FakeState:
    def __init__(self, prefix="voicemode-local: "):
        self.prefix, self.marked = prefix, 0

    def name_prefix(self, pid):
        return self.prefix

    def mark_spoken(self, pid):
        self.marked += 1
        self.prefix = ""


def test_the_name_is_said_before_the_message(applied):
    calls, state = [], FakeState()
    ns = _wrappers((applied / "tools/converse.py").read_text(), state, calls)
    message = "Hello there."
    asyncio.run(ns["text_to_speech_with_failover"](message=message, voice="af_sky"))
    asyncio.run(ns["text_to_speech_with_failover"](message=message, voice="af_sky"))
    assert calls == [("tts", "voicemode-local: Hello there.", "af_sky"), ("tts", "Hello there.", "af_sky")]
    assert message == "Hello there." and state.marked == 2


def test_a_failed_turn_does_not_count_as_spoken(applied):
    calls, state = [], FakeState()
    ns = _wrappers((applied / "tools/converse.py").read_text(), state, calls, ok=False)
    asyncio.run(ns["text_to_speech_with_failover"](message="Hi.", voice="af_sky"))
    assert state.marked == 0 and state.prefix == "voicemode-local: "


def test_an_empty_message_gets_no_name(applied):
    calls, state = [], FakeState()
    ns = _wrappers((applied / "tools/converse.py").read_text(), state, calls)
    asyncio.run(ns["text_to_speech_with_failover"](message="  ", voice="af_sky"))
    assert calls == [("tts", "  ", "af_sky")]


def test_the_turns_pipeline_is_named_too(applied):
    calls, state = [], FakeState()
    ns = _wrappers((applied / "tools/converse.py").read_text(), state, calls)
    asyncio.run(ns["synthesize_turn_with_failover"](message="One.", voice="af_sky"))
    asyncio.run(ns["synthesize_turn_with_failover"](message="Two.", voice="af_sky"))
    assert [c[1] for c in calls] == ["voicemode-local: One.", "Two."]


def test_a_broken_state_never_costs_the_turn(applied):
    class Broken:
        def name_prefix(self, pid):
            raise OSError("x")

        def mark_spoken(self, pid):
            raise OSError("y")
    calls = []
    ns = _wrappers((applied / "tools/converse.py").read_text(), Broken(), calls)
    out = asyncio.run(ns["text_to_speech_with_failover"](message="Hi.", voice="af_sky"))
    assert out[0] is True and calls == [("tts", "Hi.", "af_sky")]


def test_the_wrappers_replace_the_module_names(applied):
    text = (applied / "tools/converse.py").read_text()
    compile(text, "converse.py", "exec")
    at = text.index("# voicemode-local spoken name:")
    assert text.index("\nasync def synthesize_turn_with_failover(\n") < at
    assert text.count("\nasync def text_to_speech_with_failover(") == 2
    # The exchange log is written from the caller's own variable, never the named text.
    assert "conversation_logger.log_tts(\n                            text=message," in text


def test_the_spoken_name_step_is_idempotent_and_needs_the_pill(tmp_path):
    target = tmp_path / "converse.py"
    shutil.copyfile(_src() / "converse.py", target)
    r = _run("patch_spoken_name.py", target)
    assert r.returncode == 1 and "ANCHOR DRIFT" in r.stderr


def test_the_spoken_name_step_says_already_patched(applied):
    target = applied / "tools/converse.py"
    once = target.read_bytes()
    r = _run("patch_spoken_name.py", target)
    assert r.returncode == 0 and "already patched" in r.stdout
    assert target.read_bytes() == once
