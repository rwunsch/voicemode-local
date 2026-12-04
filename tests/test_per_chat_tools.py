"""voice_session_name and voice_session_voice (patches/voice_barge_tool.py), per chat.

The contract: docs/voice-pill/per-chat-interface.md. Both act on the calling session, which is
the voice server's own process (os.getpid()). The name override is the session-label file
~/.voicemode/session_names/<id>.txt under CLAUDE_CODE_SESSION_ID or COPILOT_AGENT_SESSION_ID.
"""
import asyncio
import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
POOL = {"English": ["af_sky", "am_puck", "bf_emma"], "German": ["p_de_thorsten", "p_de_eva"]}
ME = os.getpid()


@pytest.fixture()
def tool(monkeypatch, tmp_path):
    """(module, state, registered tools, pill dir) under a throwaway HOME."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("VOICEMODE_BASE_DIR", "VOICEMODE_VOICE_PER_CHAT", "CLAUDE_CODE_SESSION_ID",
                "COPILOT_AGENT_SESSION_ID", "VOICEMODE_TTS_VOICE", "VOICEMODE_PILL_REMEMBER_LAST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VOICEMODE_VOICES", "af_sky")
    spec = importlib.util.spec_from_file_location("vps_pc_tool", PATCHES / "voice_pill_state.py")
    st = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(st)
    monkeypatch.setattr(st, "upstream_home", lambda: tmp_path / ".voicemode")
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {k: list(v) for k, v in POOL.items()})
    monkeypatch.setattr(st, "install_dirs", lambda: [], raising=False)   # no model folders: as before

    tools = []
    server = types.ModuleType("voice_mode.server")
    server.mcp = types.SimpleNamespace(tool=lambda: (lambda f: tools.append(f) or f))
    barge = types.ModuleType("voice_mode.voice_barge")
    barge.barge_control = lambda a: a
    pa = types.ModuleType("voice_mode.pill_autostart")
    pkg = types.ModuleType("voice_mode")
    pkg.voice_pill_state, pkg.pill_autostart = st, pa
    for name, mod in (("voice_mode", pkg), ("voice_mode.server", server),
                      ("voice_mode.voice_barge", barge), ("voice_mode.voice_pill_state", st),
                      ("voice_mode.pill_autostart", pa)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "voice_mode.tools.converse", raising=False)
    spec = importlib.util.spec_from_file_location("vbt_pc_tool", PATCHES / "voice_barge_tool.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, st, tools, st.default_base()


def run(coro):
    return asyncio.run(coro)


def labels(tmp_path):
    return tmp_path / ".voicemode" / "session_names"


# -- voice_session_name ------------------------------------------------------------------------

def test_both_tools_are_registered(tool):
    mod, _, tools, _ = tool
    assert mod.voice_session_name in tools and mod.voice_session_voice in tools


def test_the_name_tool_text_says_it_is_spoken_aloud(tool):
    doc = tool[0].voice_session_name.__doc__
    assert "spoken aloud" in doc and "short" in doc and "topic" in doc


def test_a_copilot_session_writes_its_label_file(tool, tmp_path, monkeypatch):
    mod, st, _, base = tool
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "90cbe34e")
    out = run(mod.voice_session_name("Queue naming"))
    assert (labels(tmp_path) / "90cbe34e.txt").read_text() == "Queue naming"
    assert "Queue naming" in out


def test_a_claude_session_id_wins_over_copilots(tool, tmp_path, monkeypatch):
    mod, *_ = tool
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-1")
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "cop-1")
    run(mod.voice_session_name("x"))
    assert (labels(tmp_path) / "claude-1.txt").exists()
    assert not (labels(tmp_path) / "cop-1.txt").exists()


def test_an_empty_name_clears_the_override(tool, tmp_path, monkeypatch):
    mod, *_ = tool
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "90cbe34e")
    run(mod.voice_session_name("Queue naming"))
    out = run(mod.voice_session_name(""))
    assert not (labels(tmp_path) / "90cbe34e.txt").exists()
    assert "clear" in out.lower()


def test_the_name_is_cleaned_and_capped(tool, tmp_path, monkeypatch):
    mod, *_ = tool
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "s1")
    run(mod.voice_session_name("  a\n  b\t" + "c" * 100))
    assert (labels(tmp_path) / "s1.txt").read_text() == ("a b " + "c" * 100)[:64]


def test_without_a_session_id_nothing_is_written(tool, tmp_path):
    mod, *_ = tool
    out = run(mod.voice_session_name("x"))
    assert not labels(tmp_path).exists()
    assert "session id" in out.lower()


@pytest.mark.parametrize("sid", ["../evil", "a/b", ".", ".."])
def test_a_session_id_with_a_path_is_refused(tool, tmp_path, monkeypatch, sid):
    mod, *_ = tool
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", sid)
    run(mod.voice_session_name("x"))
    assert not any(tmp_path.rglob("*.txt"))


def test_the_pill_shows_the_new_name_at_once(tool, tmp_path, monkeypatch):
    mod, st, _, base = tool
    st.register_session(ME, "old", "af_sky")
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "s1")
    converse = types.ModuleType("voice_mode.tools.converse")
    converse._vml_session_name = lambda: (labels(tmp_path) / "s1.txt").read_text()
    monkeypatch.setitem(sys.modules, "voice_mode.tools.converse", converse)
    run(mod.voice_session_name("Queue naming"))
    assert [s["label"] for s in st.live_sessions()] == ["Queue naming"]


def test_a_higher_ranked_name_is_reported(tool, tmp_path, monkeypatch):
    mod, st, _, base = tool
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "s1")
    converse = types.ModuleType("voice_mode.tools.converse")
    converse._vml_session_name = lambda: "launch name"
    monkeypatch.setitem(sys.modules, "voice_mode.tools.converse", converse)
    out = run(mod.voice_session_name("Queue naming"))
    assert "launch name" in out


# -- voice_session_voice ---------------------------------------------------------------------

def test_status_names_the_voice_and_language(tool):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    out = run(mod.voice_session_voice("status"))
    assert "af_sky" in out and "English" in out


def test_random_gives_a_free_voice_of_the_language(tool, others):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    (b,) = others(1)
    st.register_session(b, "b", "am_puck")
    out = run(mod.voice_session_voice("random"))
    assert st.get_override(ME) == {"voice": "bf_emma"}
    assert "bf_emma" in out


def test_random_without_a_free_voice_changes_nothing(tool, others):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    b, c = others(2)
    st.register_session(b, "b", "am_puck")
    st.register_session(c, "c", "bf_emma")
    out = run(mod.voice_session_voice("random"))
    assert st.get_override(ME) == {}
    assert "no other" in out.lower()


def test_random_is_not_asked_about_again(tool, others):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    run(mod.voice_session_voice("random"))
    assert "voice_session_voice" not in st.result_note(ME)


def test_an_explicit_voice_that_cannot_speak_here_is_refused(tool, monkeypatch, tmp_path):
    """Naming dm_martin without the German Kokoro model: refused with the reason, the voice
    stays as it was (it would fail at speech time otherwise). An experimental voice named
    explicitly is still allowed: only "cannot speak" is a reason to refuse."""
    mod, st, _, _ = tool
    d = tmp_path / "install" / "models" / "kokoro"
    d.mkdir(parents=True)
    (d / "kokoro-v1.0.onnx").write_bytes(b"x")
    monkeypatch.setattr(st, "install_dirs", lambda: [tmp_path / "install"])
    monkeypatch.setenv("VOICEMODE_TTS_BASE_URLS", "http://127.0.0.1:8880/v1,http://127.0.0.1:8881/v1")
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {"German": ["dm_martin", "p_de_thorsten", "p_de_eva"]})
    st.register_session(ME, "demo", "p_de_thorsten")
    st.set_override(ME, "p_de_thorsten", "German")
    reply = run(mod.voice_session_voice("dm_martin"))
    assert "cannot speak" in reply and "German Kokoro model" in reply
    assert st.get_override(ME)["voice"] == "p_de_thorsten"


def test_random_never_picks_a_voice_the_pill_hides(tool, monkeypatch, tmp_path):
    """dm_martin without the German Kokoro model fails on every server: the pill hides it,
    and the tool's random pick and its free-voice list leave it out too."""
    mod, st, _, _ = tool
    d = tmp_path / "install" / "models" / "kokoro"
    d.mkdir(parents=True)
    (d / "kokoro-v1.0.onnx").write_bytes(b"x")
    monkeypatch.setattr(st, "install_dirs", lambda: [tmp_path / "install"])
    monkeypatch.setenv("VOICEMODE_TTS_BASE_URLS", "http://127.0.0.1:8880/v1,http://127.0.0.1:8881/v1")
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {"German": ["dm_martin", "p_de_thorsten", "p_de_eva"]})
    st.register_session(ME, "demo", "p_de_thorsten")
    st.set_override(ME, "p_de_thorsten", "German")
    status = run(mod.voice_session_voice("status"))
    assert "dm_martin" not in status and "p_de_eva" in status
    for _ in range(20):
        run(mod.voice_session_voice("random"))
        assert st.get_override(ME)["voice"] != "dm_martin"


def test_an_installed_voice_of_the_language_is_set(tool):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    out = run(mod.voice_session_voice("bf_emma"))
    assert st.get_override(ME) == {"voice": "bf_emma"}
    assert "bf_emma" in out


def test_a_voice_of_another_language_is_refused(tool):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    out = run(mod.voice_session_voice("p_de_eva"))
    assert st.get_override(ME) == {}
    assert "German" in out and "English" in out


def test_a_voice_that_is_not_installed_is_refused(tool):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    out = run(mod.voice_session_voice("am_michael"))
    assert st.get_override(ME) == {}
    assert "not installed" in out


def test_the_session_language_comes_from_its_override(tool):
    mod, st, _, _ = tool
    st.register_session(ME, "demo", "af_sky")
    st.set_override(ME, "p_de_thorsten", "German")
    assert "p_de_thorsten" in run(mod.voice_session_voice("status"))
    run(mod.voice_session_voice("p_de_eva"))
    assert st.get_override(ME) == {"voice": "p_de_eva", "language": "German"}


@pytest.fixture
def others():
    procs = []

    def start(n=1):
        new = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(n)]
        procs.extend(new)
        return [p.pid for p in new]
    yield start
    for p in procs:
        p.kill()
        p.wait()
