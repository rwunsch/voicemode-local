"""patches/conversation_text.py: the VOICEMODE_SAVE_CONVERSATION_TEXT switch.

Default (unset) stores conversation text as upstream does. false/0/no/off, in any case,
with spaces and quotes around them, stores none. Read on every call: the environment
first, then ~/.voicemode/voicemode.env (voice_pill_state.setting, as other settings).
"""
import logging
import sys
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import conversation_text as ct  # noqa: E402
import voice_pill_state  # noqa: E402

SETTING = "VOICEMODE_SAVE_CONVERSATION_TEXT"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv(SETTING, raising=False)
    (tmp_path / ".voicemode").mkdir()
    voice_pill_state._ENV_CACHE.clear()
    ct._warned.clear()
    return tmp_path


@pytest.mark.parametrize("raw", ["false", "FALSE", "False", "0", "no", "No", "off", "OFF",
                                 " false ", '"false"', "'off'", ' "No" ', "\tfalse\n"])
def test_off_values(raw):
    assert ct.parse(raw) is False


@pytest.mark.parametrize("raw", [None, "", "  ", '""', "true", "TRUE", "1", "yes", "on", " On ", "'true'"])
def test_on_values(raw):
    assert ct.parse(raw) is True


def test_an_unknown_value_keeps_the_default_and_says_so_once(caplog):
    ct._warned.clear()
    with caplog.at_level(logging.WARNING, logger="voicemode"):
        assert ct.parse("flase") is True
        assert ct.parse("flase") is True
    warnings = [r for r in caplog.records if SETTING in r.getMessage()]
    assert len(warnings) == 1 and "flase" in warnings[0].getMessage()


def test_unset_stores_text(home):
    assert ct.enabled() is True


def test_environment_turns_it_off(home, monkeypatch):
    monkeypatch.setenv(SETTING, "off")
    assert ct.enabled() is False


def test_voicemode_env_turns_it_off_and_is_read_at_call_time(home):
    env = home / ".voicemode" / "voicemode.env"
    assert ct.enabled() is True
    env.write_text(f'# privacy\n{SETTING}="false"\n')
    assert ct.enabled() is False
    env.write_text(f"{SETTING}=true\n")
    assert ct.enabled() is True


def test_the_environment_wins_over_voicemode_env(home, monkeypatch):
    (home / ".voicemode" / "voicemode.env").write_text(f"{SETTING}=false\n")
    monkeypatch.setenv(SETTING, "true")
    assert ct.enabled() is True


def test_event_text_on_is_the_text_as_upstream_wrote_it(home):
    long = "x" * 250
    assert ct.event_text("message", long, 200) == {"message": long[:200]}
    assert ct.event_text("text", "hello there") == {"text": "hello there"}


def test_event_text_off_is_only_the_length_of_the_whole_text(home, monkeypatch):
    monkeypatch.setenv(SETTING, "no")
    long = "secret " * 50
    assert ct.event_text("message", long, 200) == {"chars": len(long)}
    assert ct.event_text("text", "hello there") == {"chars": 11}
