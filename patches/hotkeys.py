"""Shortcut names for dictation and push-to-talk (voicemode-local, 2026-12-04).

A shortcut is written as plain text, for example "Ctrl + Alt+Space" or "f9".

  parse(text)      the text as a Hotkey, or ValueError with a plain reason
  shown(hk, mac)   the parts to draw on a key cap: ["Ctrl", "Alt", "Space"]
  exact(hk, held)  True when the modifiers held right now are exactly the shortcut's

Names (case and spaces around "+" do not matter):
  modifiers  ctrl, alt, shift, cmd; also control = ctrl, option = alt,
             command, win, super = cmd
  keys       space, a-z, 0-9, f1-f24

Rules: exactly one key. A letter, digit or space needs ctrl, alt or cmd with it, so
typing never starts dictation by accident. An F key may stand alone. A modifier may
not be named twice.

Standard library only. No keyboard is read here; this module only names shortcuts.
"""
from __future__ import annotations

from dataclasses import dataclass

MODIFIERS = ("ctrl", "alt", "shift", "cmd")  # the order shown() uses
_SYNONYMS = {
    "control": "ctrl",
    "option": "alt",
    "command": "cmd",
    "win": "cmd",
    "super": "cmd",
}
_PLAIN_KEYS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789") | {"space"}
_F_KEYS = frozenset(f"f{n}" for n in range(1, 25))


@dataclass(frozen=True)
class Hotkey:
    mods: frozenset  # of modifier names: "ctrl", "alt", "shift", "cmd"
    key: str  # "space", "a", "7", "f9"


def parse(text: str) -> Hotkey:
    """The shortcut written in text. Raises ValueError saying what is wrong."""
    if not isinstance(text, str):
        raise ValueError("The shortcut must be text, such as ctrl+alt+space.")
    if not text.strip():
        raise ValueError("The shortcut is empty. Write it like ctrl+alt+space.")
    mods: set = set()
    key = None
    for raw in text.split("+"):
        part = raw.strip().lower()
        if not part:
            raise ValueError(f"The shortcut '{text.strip()}' has an empty part. "
                             "Write it like ctrl+alt+space.")
        part = _SYNONYMS.get(part, part)
        if part in MODIFIERS:
            if part in mods:
                raise ValueError(f"'{part}' is named twice in '{text.strip()}'.")
            mods.add(part)
        elif part in _PLAIN_KEYS or part in _F_KEYS:
            if key is not None:
                raise ValueError(f"'{text.strip()}' names two keys, '{key}' and '{part}'. "
                                 "Use one key and any modifiers.")
            key = part
        else:
            raise ValueError(f"'{raw.strip()}' is not a key name. Use space, a-z, 0-9, "
                             "f1-f24, or ctrl, alt, shift, cmd.")
    if key is None:
        raise ValueError(f"'{text.strip()}' has no key, only modifiers. Add a key, such as space.")
    if key not in _F_KEYS and not mods & {"ctrl", "alt", "cmd"}:
        raise ValueError(f"'{text.strip()}' needs ctrl, alt or cmd with '{key}', "
                         "or typing would start it. An F key may stand alone.")
    return Hotkey(frozenset(mods), key)


def shown(hk: Hotkey, mac: bool = False) -> list:
    """Key cap labels in a fixed order: Ctrl, Alt (Option on a Mac), Shift, Cmd (Win off a Mac), key."""
    labels = {"ctrl": "Ctrl", "alt": "Option" if mac else "Alt", "shift": "Shift",
              "cmd": "Cmd" if mac else "Win"}
    parts = [labels[m] for m in MODIFIERS if m in hk.mods]
    parts.append("Space" if hk.key == "space" else hk.key.upper())
    return parts


def exact(hk: Hotkey, held) -> bool:
    """True only when the modifiers held now are exactly the shortcut's (no extra, none missing)."""
    return frozenset(held) == hk.mods
