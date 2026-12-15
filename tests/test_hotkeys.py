"""patches/hotkeys.py: shortcut names for dictation and push-to-talk.

Plain names like "Ctrl + Alt+SPACE" in, a Hotkey out; a plain reason when a name is wrong.
"""
import re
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


# -- Task 7: the talk key as a setting --------------------------------------------------------

from hotkeys import choose, talk_key  # noqa: E402


def test_choose_unset_is_the_default_with_no_problem():
    assert choose(None, "ctrl+space") == (parse("ctrl+space"), "")
    assert choose("  ", "ctrl+space") == (parse("ctrl+space"), "")
    assert choose('"f9"', "ctrl+space") == (parse("f9"), "")   # quotes from a .env file dropped


def test_choose_invalid_is_the_default_and_says_why():
    hk, problem = choose("banana+space", "ctrl+space")
    assert hk == parse("ctrl+space")
    assert "'banana' is not a key name" in problem
    assert problem.endswith("; using Ctrl+Space") and ".;" not in problem


def test_talk_key_defaults_to_ctrl_space_off_a_mac():
    assert talk_key(None) == (parse("ctrl+space"), "")
    assert talk_key("f9") == (parse("f9"), "")
    hk, problem = talk_key("ctrl+bogus")
    assert hk == parse("ctrl+space") and "'bogus' is not a key name" in problem


def test_talk_key_on_a_mac_keeps_the_old_modifier_setting_and_the_new_one_wins():
    assert talk_key(None, None, mac=True) == (parse("ctrl+alt+space"), "")
    assert talk_key(None, "cmd, shift", mac=True) == (Hotkey(frozenset({"cmd", "shift"}), "space"), "")
    assert talk_key(None, "shift", mac=True) == (Hotkey(frozenset({"shift"}), "space"), "")  # as before
    assert talk_key("f9", "cmd,shift", mac=True) == (parse("f9"), "")
    # Nothing usable in the old setting: the Mac default, and why.
    hk, problem = talk_key(None, "banana", mac=True)
    assert hk == parse("ctrl+alt+space") and problem.endswith("; using Ctrl+Option+Space")
    # An invalid new setting falls back to the Mac's own default (the old setting), not Ctrl+Space,
    # which is the Mac's input-source shortcut.
    hk, problem = talk_key("ctrl+bogus", "cmd", mac=True)
    assert hk == Hotkey(frozenset({"cmd"}), "space") and problem.endswith("; using Cmd+Space")


# Fix round 1: the raw setting quoted in a problem or log line is at most 40 characters.
@pytest.mark.parametrize("text", ["ctrl+" + "x" * 200, "y" * 200, "ctrl+alt+" + "z" * 200 + "+space",
                                  "ctrl+ctrl+space" + "+" * 100])
def test_the_raw_text_quoted_in_a_problem_is_capped_at_40_characters(text):
    _hk, problem = talk_key(text)
    assert problem and problem.endswith("; using Ctrl+Space")
    for quoted in re.findall(r"'([^']*)'", problem):
        assert len(quoted) <= 43, quoted          # 40 and "..."
    _hk, problem = choose(text, "ctrl+alt+space")
    assert all(len(q) <= 43 for q in re.findall(r"'([^']*)'", problem))
