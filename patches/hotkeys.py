"""Shortcut names for dictation and push-to-talk (voicemode-local, 2026-12-04).

A shortcut is written as plain text, for example "Ctrl + Alt+Space" or "f9".

  parse(text)      the text as a Hotkey, or ValueError with a plain reason
  shown(hk, mac)   the parts to draw on a key cap: ["Ctrl", "Alt", "Space"]
  exact(hk, held)  True when the modifiers held right now are exactly the shortcut's
  choose(text, default)            (Hotkey, problem): the setting, or the default and why
  talk_key(setting, mac_mods, mac) the push-to-talk key: VOICEMODE_PTT_KEY, else the platform's
                                   default (Ctrl+Space; on a Mac VOICEMODE_PTT_MACOS_MODIFIERS+Space)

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


QUOTE_MAX = 40   # the raw setting quoted in a problem or log line (fix round 1)


def _q(text: str) -> str:
    """Text as quoted in a message: at most QUOTE_MAX characters, "..." when cut."""
    text = text.strip()
    return text if len(text) <= QUOTE_MAX else text[:QUOTE_MAX] + "..."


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
            raise ValueError(f"The shortcut '{_q(text)}' has an empty part. "
                             "Write it like ctrl+alt+space.")
        part = _SYNONYMS.get(part, part)
        if part in MODIFIERS:
            if part in mods:
                raise ValueError(f"'{part}' is named twice in '{_q(text)}'.")
            mods.add(part)
        elif part in _PLAIN_KEYS or part in _F_KEYS:
            if key is not None:
                raise ValueError(f"'{_q(text)}' names two keys, '{key}' and '{_q(part)}'. "
                                 "Use one key and any modifiers.")
            key = part
        else:
            raise ValueError(f"'{_q(raw)}' is not a key name. Use space, a-z, 0-9, "
                             "f1-f24, or ctrl, alt, shift, cmd.")
    if key is None:
        raise ValueError(f"'{_q(text)}' has no key, only modifiers. Add a key, such as space.")
    if key not in _F_KEYS and not mods & {"ctrl", "alt", "cmd"}:
        raise ValueError(f"'{_q(text)}' needs ctrl, alt or cmd with '{key}', "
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


TALK_DEFAULT = "ctrl+space"           # VOICEMODE_PTT_KEY unset, off a Mac
MAC_TALK_MODIFIERS = "ctrl,alt"       # VOICEMODE_PTT_MACOS_MODIFIERS unset (Ctrl+Option+Space)
_OLD_MAC_NAMES = {"ctrl": "ctrl", "alt": "alt", "cmd": "cmd", "shift": "shift"}


def _clean(text):
    """A setting's value: spaces and the quotes a .env file may keep around it dropped."""
    return "" if text is None else str(text).strip().strip("\"'").strip()


def choose(text, default) -> tuple:
    """(Hotkey, problem). Unset or empty: the default, no problem. Invalid: the default, and the
    problem names the reason and the key used instead. default is a Hotkey or its text."""
    fallback = default if isinstance(default, Hotkey) else parse(default)
    word = _clean(text)
    if not word:
        return fallback, ""
    try:
        return parse(word), ""
    except ValueError as exc:
        reason = str(exc).strip().rstrip(".")
        return fallback, f"{reason}; using {'+'.join(shown(fallback))}"


def _mac_default(mac_modifiers) -> tuple:
    """The Mac's talk key from the old setting (comma list; unknown names ignored, as before)."""
    names = [p.strip().lower() for p in _clean(mac_modifiers if mac_modifiers is not None
                                               else MAC_TALK_MODIFIERS).split(",")]
    mods = frozenset(_OLD_MAC_NAMES[n] for n in names if n in _OLD_MAC_NAMES)
    if mods:
        return Hotkey(mods, "space"), ""
    default = Hotkey(frozenset({"ctrl", "alt"}), "space")
    return default, (f"VOICEMODE_PTT_MACOS_MODIFIERS names no modifier; "
                     f"using {'+'.join(shown(default, mac=True))}")


def talk_key(setting, mac_modifiers=None, mac=False) -> tuple:
    """(Hotkey, problem) of the push-to-talk key. VOICEMODE_PTT_KEY (setting) wins when set and
    valid. Otherwise the platform's default: Ctrl+Space, or on a Mac the old
    VOICEMODE_PTT_MACOS_MODIFIERS (default ctrl,alt) with Space. An invalid setting falls back
    to that default and problem says why."""
    if mac:
        fallback, old_problem = _mac_default(mac_modifiers)
    else:
        fallback, old_problem = parse(TALK_DEFAULT), ""
    word = _clean(setting)
    if not word:
        return fallback, old_problem
    try:
        return parse(word), ""
    except ValueError as exc:
        reason = str(exc).strip().rstrip(".")
        return fallback, f"{reason}; using {'+'.join(shown(fallback, mac=mac))}"
