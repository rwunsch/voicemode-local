"""patches/dictation_core.py: recording rules and live words, no I/O."""
import sys
from pathlib import Path

import numpy as np

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
from dictation_core import MAX_S, MIN_S, RATE, SILENT_PEAK, Preview, heard, typed  # noqa: E402

LOUD = SILENT_PEAK + 100


def clip(seconds, peak):
    a = np.zeros(int(seconds * RATE), dtype=np.int16)
    a[len(a) // 2] = peak
    return a


def test_constants():
    assert (RATE, MAX_S, MIN_S, SILENT_PEAK) == (16000, 60.0, 0.8, 600)


def test_heard_needs_length_and_peak():
    assert heard(clip(1.0, LOUD))
    assert not heard(clip(0.5, LOUD))          # too short
    assert not heard(clip(1.0, SILENT_PEAK - 1))  # too quiet
    assert heard(clip(MIN_S, SILENT_PEAK))     # both edges count


def test_heard_accepts_column_shape_and_negative_peak():
    assert heard(clip(1.0, LOUD).reshape(-1, 1))
    a = clip(1.0, 0)
    a[10] = -32768  # must not overflow
    assert heard(a)


def test_heard_empty():
    assert not heard(np.zeros(0, dtype=np.int16))


def test_preview_first_at_min_s_then_every_half_second():
    p = Preview()
    assert not p.due(int(0.79 * RATE), LOUD, False)
    assert p.due(int(0.8 * RATE), LOUD, False)
    assert not p.due(int(1.29 * RATE), LOUD, False)
    assert p.due(int(1.3 * RATE), LOUD, False)
    assert not p.due(int(1.7 * RATE), LOUD, False)
    assert p.due(int(1.8 * RATE), LOUD, False)


def test_preview_never_while_busy_and_not_counted_as_started():
    p = Preview()
    assert not p.due(RATE, LOUD, True)
    assert p.due(RATE, LOUD, False)  # the busy ask did not start one


def test_preview_never_when_silent():
    p = Preview()
    assert not p.due(2 * RATE, SILENT_PEAK - 1, False)
    assert p.due(2 * RATE, SILENT_PEAK, False)


def test_slow_preview_turns_previews_off():
    p = Preview()
    assert p.due(RATE, LOUD, False)
    p.took(3.01)
    assert not p.due(10 * RATE, LOUD, False)


def test_preview_of_exactly_three_seconds_stays_on():
    p = Preview()
    assert p.due(RATE, LOUD, False)
    p.took(3.0)
    assert p.due(2 * RATE, LOUD, False)


def test_one_slow_preview_stays_off_even_after_fast_ones():
    p = Preview()
    p.took(3.5)
    p.took(0.2)
    assert not p.due(10 * RATE, LOUD, False)


def test_typed_spec_examples():
    assert typed("a\nb\t c") == "a b c "
    assert typed(" ") == ""
    assert typed("") == ""


def test_typed_trims_collapses_and_ends_with_one_space():
    assert typed("  hello   world  ") == "hello world "
    assert typed("x") == "x "
    assert typed("a\r\n\r\nb") == "a b "
    assert typed("a  b") == "a b "


def test_typed_drops_control_characters():
    assert typed("a\x00b\x07c") == "abc "
    assert typed("a​b") == "ab "      # zero-width space is Cf
    assert typed("\x1b[31m") == "[31m "
    assert typed("\x00") == ""


def test_typed_keeps_format_characters_that_carry_meaning():
    zwnj, lrm, rlm, shy = "\u200c", "\u200e", "\u200f", "\u00ad"
    assert typed("می" + zwnj + "خواهم") == "می" + zwnj + "خواهم "   # Persian needs ZWNJ
    assert typed("a" + lrm + "b" + rlm + "c") == "a" + lrm + "b" + rlm + "c "
    assert typed("Silben" + shy + "trennung") == "Silben" + shy + "trennung "
    # the flag of Scotland: black flag, tag letters g b s c t, cancel tag
    scotland = "\U0001F3F4" + "".join(chr(0xE0000 + ord(c)) for c in "gbsct") + "\U000E007F"
    assert typed(scotland) == scotland + " "
    heart = "\u2764\ufe0f"                                       # variation selector 16
    assert typed(heart) == heart + " "
    assert typed("\u845b\U000E0100") == "\u845b\U000E0100 "        # ideographic variation


def test_typed_still_drops_other_format_and_control_characters():
    assert typed("a\u200bb\ufeffc\u202ed\u2066e") == "abcde "     # ZWSP, BOM, bidi overrides
    assert typed("a\x00b\x7fc\x9bd") == "abcd "
    assert typed("a\u2028b\u2029c\x85d") == "a b c d "              # line breaks are spaces


def test_typed_keeps_umlauts_and_emoji_and_zwj():
    assert typed("Grüße, schön") == "Grüße, schön "
    assert typed("ok 👍") == "ok 👍 "
    family = "👨‍👩‍👧"
    assert typed(family) == family + " "
