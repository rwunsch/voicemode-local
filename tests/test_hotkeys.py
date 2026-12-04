"""patches/hotkeys.py: shortcut names for dictation and push-to-talk.

Plain names like "Ctrl + Alt+SPACE" in, a Hotkey out; a plain reason when a name is wrong.
"""
import sys
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
from hotkeys import Hotkey, exact, parse, shown  # noqa: E402


def test_parse_ignores_case_and_spaces():
    assert parse("Ctrl + Alt+SPACE") == Hotkey(frozenset({"ctrl", "alt"}), "space")


def test_synonyms_name_the_same_key():
    assert parse("ctrl+option+space") == parse("ctrl+alt+space")
    assert parse("control+space") == parse("ctrl+space")
    assert parse("command+k") == parse("cmd+k") == parse("win+k") == parse("super+k")


def test_an_f_key_may_stand_alone():
    assert parse("f9") == Hotkey(frozenset(), "f9")
    assert parse("F24").key == "f24"
    assert parse("shift+f1") == Hotkey(frozenset({"shift"}), "f1")


@pytest.mark.parametrize("text", [
    "", "   ", "ctrl", "space", "shift+a", "ctrl+space+x", "ctrl+banana",
    "ctrl+ctrl+space", "ctrl+alt", "a", "5", "f0", "f25", "ctrl++space", "+",
])
def test_bad_names_raise_value_error(text):
    with pytest.raises(ValueError):
        parse(text)


def test_the_reason_is_plain_english():
    with pytest.raises(ValueError, match="ctrl, alt or cmd"):
        parse("shift+a")
    with pytest.raises(ValueError, match="banana"):
        parse("ctrl+banana")
    with pytest.raises(ValueError, match="empty"):
        parse("")


def test_non_text_is_a_value_error():
    with pytest.raises(ValueError):
        parse(None)  # type: ignore[arg-type]


def test_shown_orders_the_modifiers():
    assert shown(parse("ctrl+alt+space")) == ["Ctrl", "Alt", "Space"]
    assert shown(parse("space+shift+alt+ctrl+cmd")) == ["Ctrl", "Alt", "Shift", "Win", "Space"]
    assert shown(parse("cmd+a")) == ["Win", "A"]
    assert shown(parse("f9")) == ["F9"]


def test_shown_on_a_mac():
    assert shown(parse("ctrl+alt+space"), mac=True) == ["Ctrl", "Option", "Space"]
    assert shown(parse("ctrl+shift+cmd+k"), mac=True) == ["Ctrl", "Shift", "Cmd", "K"]


def test_exact_means_no_other_modifier_is_down():
    assert exact(parse("ctrl+space"), {"ctrl"})
    assert not exact(parse("ctrl+space"), {"ctrl", "shift"})
    assert not exact(parse("ctrl+alt+space"), {"ctrl"})
    assert not exact(parse("ctrl+space"), set())
    assert exact(parse("f9"), set())
    assert not exact(parse("f9"), {"ctrl"})


def test_hotkey_is_frozen_and_hashable():
    hk = parse("ctrl+space")
    with pytest.raises(Exception):
        hk.key = "a"  # type: ignore[misc]
    assert {hk: 1}[parse("Ctrl+Space")] == 1
