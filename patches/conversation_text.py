"""Whether voice-mode may store conversation text (voicemode-local, 2026-11-29).

VOICEMODE_SAVE_CONVERSATION_TEXT, read on every call: the process environment first, then
~/.voicemode/voicemode.env (voice_pill_state.setting, as the other settings are read).

  unset, true, 1, yes, on   stored, exactly as upstream voice-mode 8.12.0 does (the default)
  false, 0, no, off         no spoken or heard text is stored

Any case; surrounding spaces and quotes are ignored. Any other value keeps the default and
is logged once.

With it off (patch_conversation_text.py wires this in):
  - conversation_logger writes no exchanges_<date>.jsonl record;
  - the event log keeps every event, but TTS_START and STT_COMPLETE carry "chars", the
    text's length, instead of "message" / "text";
  - config.save_transcription saves nothing, even with VOICEMODE_SAVE_TRANSCRIPTIONS,
    VOICEMODE_SAVE_ALL or VOICEMODE_DEBUG on.
See docs/conversation-text/README.md for what it does not cover.

Standard library only; voice_pill_state is imported when a setting is read.
"""
import logging
import os

logger = logging.getLogger("voicemode")

SETTING = "VOICEMODE_SAVE_CONVERSATION_TEXT"
OFF = ("false", "0", "no", "off")
ON = ("true", "1", "yes", "on")
_warned = set()


def parse(raw) -> bool:
    """True (store text) unless raw is one of OFF. Unset or empty is the default, True."""
    if raw is None:
        return True
    value = str(raw).strip().strip("\"'").strip().lower()
    if not value or value in ON:
        return True
    if value in OFF:
        return False
    if value not in _warned:
        _warned.add(value)
        logger.warning("%s=%r is not one of %s; conversation text is stored (the default)",
                       SETTING, raw, "/".join(ON + OFF))
    return True


def _raw():
    try:
        try:
            from . import voice_pill_state as st
        except ImportError:
            import voice_pill_state as st
        return st.setting(SETTING)
    except Exception:  # noqa: BLE001 - a broken reader must not break a turn
        return os.environ.get(SETTING)


def enabled() -> bool:
    """May conversation text be stored now?"""
    return parse(_raw())


def event_text(key: str, text, limit=None) -> dict:
    """An event's text field: {key: text[:limit]} as upstream writes it, or, with the
    switch off, {"chars": the length of the whole text}."""
    if enabled():
        return {key: text[:limit] if limit is not None else text}
    return {"chars": len(text or "")}
