"""Dictation rules with no I/O: when a recording counts, when to ask for live words, what to type.

Task 3 (the dictation turn) uses these. Nothing here touches audio devices, files or the network.
"""
import unicodedata

import numpy as np

RATE = 16000          # samples per second
MAX_S = 60.0          # a dictation ends by itself after this many seconds
MIN_S = 0.8           # shorter recordings are not speech
SILENT_PEAK = 600     # a peak below this (int16) is silence
PREVIEW_STEP_S = 0.5  # a new live-words request at most this often
PREVIEW_SLOW_S = 3.0  # a live-words request slower than this turns them off

_ZWJ = "‍"  # joins emoji sequences, so it stays although it is a format character
_SPACE_CONTROLS = "\n\r\t\v\f\x85"


def _peak(audio: np.ndarray) -> int:
    if audio.size == 0:
        return 0
    return int(np.abs(audio.astype(np.int32)).max())  # int32: abs(-32768) fits


def heard(audio: np.ndarray) -> bool:
    """True when the recording is long enough and loud enough to be speech."""
    return len(audio) >= int(MIN_S * RATE) and _peak(audio) >= SILENT_PEAK


class Preview:
    """Decides when to start a live-words request. One object per dictation."""

    def __init__(self) -> None:
        self._last = None  # sample count at the last request that was started
        self._off = False

    def due(self, samples: int, peak: int, busy: bool) -> bool:
        if self._off or busy or peak < SILENT_PEAK:
            return False
        if self._last is None:
            ok = samples >= int(MIN_S * RATE)
        else:
            ok = samples - self._last >= int(PREVIEW_STEP_S * RATE)
        if ok:
            self._last = samples
        return ok

    def took(self, seconds: float) -> None:
        """Record how long the last request took; too slow means no more for this dictation."""
        if seconds > PREVIEW_SLOW_S:
            self._off = True


def typed(text: str) -> str:
    """The text to type: spaces collapsed, control characters dropped, one space at the end."""
    words = []
    word = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in _SPACE_CONTROLS or cat in ("Zs", "Zl", "Zp"):
            if word:
                words.append("".join(word))
                word = []
        elif cat in ("Cc", "Cf") and ch != _ZWJ:
            continue
        else:
            word.append(ch)
    if word:
        words.append("".join(word))
    return " ".join(words) + " " if words else ""
