#!/usr/bin/env python3
"""VOICEMODE_SAVE_CONVERSATION_TEXT=false: voice-mode stores no spoken or heard text.

Upstream voice-mode stores the text of every exchange with no setting to stop it. The logic is
in voice_mode/conversation_text.py (copied by the manifest); this wires it in:

  conversation_logger.py  log_utterance returns before writing when the switch is off, so
                          no exchanges_<date>.jsonl record is written (every log_tts /
                          log_stt caller goes through it, and still gets None back).
  core.py                 both TTS_START events (text_to_speech, synthesize_tts_audio) carry
                          "chars" instead of "message" when off; unchanged when on.
  tools/converse.py       STT_COMPLETE carries "chars" instead of "text" when off.
  config.py               save_transcription saves nothing when off, whatever
                          SAVE_TRANSCRIPTIONS / SAVE_ALL / DEBUG say.

With the switch unset or true every file is written byte-for-byte as before.
Idempotent (marker). Exits 1 naming the anchor when voice-mode no longer matches, and
writes nothing then. Keeps CRLF. Verified against voice-mode 8.12.0 and, unchanged, 9.2.0
(2026-11-29: conversation_logger.py:144, core.py:261 and :721, tools/converse.py:4168,
config.py:1450), with the steps before it in manifest.json and manifest.windows.json.
On 9.x the heard log (heard.append, also used by converse and the mouth) has the same
switch through patch_heard_text_switch.py.

Usage: patch_conversation_text.py <voice_mode file> [...]
"""
import sys
from pathlib import Path

MARKER = "voicemode-local conversation text"

LOGGER = [
    ("log_utterance",
     "        # Check if we need to start a new conversation\n"
     "        self._check_conversation_continuity()\n",
     f"        from voice_mode import conversation_text as _vml_conversation_text  # {MARKER}\n"
     "        if not _vml_conversation_text.enabled():\n"
     "            return  # VOICEMODE_SAVE_CONVERSATION_TEXT is off: no text is stored\n"
     "        # Check if we need to start a new conversation\n"
     "        self._check_conversation_continuity()\n", 1),
]

CORE = [
    ("TTS_START in text_to_speech",
     "        event_logger.log_event(event_logger.TTS_START, {\n"
     '            "message": text[:200],  # Truncate for log\n',
     f"        from .conversation_text import event_text as _vml_event_text  # {MARKER}\n"
     "        event_logger.log_event(event_logger.TTS_START, {\n"
     '            **_vml_event_text("message", text, 200),  # Truncate for log; off: "chars" only\n', 1),
    ("TTS_START in synthesize_tts_audio",
     "        event_logger.log_event(event_logger.TTS_START, {\n"
     '            "message": text[:200],\n',
     f"        from .conversation_text import event_text as _vml_event_text  # {MARKER}\n"
     "        event_logger.log_event(event_logger.TTS_START, {\n"
     '            **_vml_event_text("message", text, 200),\n', 1),
]

CONVERSE = [
    ("STT_COMPLETE text",
     "                    if response_text:\n"
     '                        stt_event_data["text"] = response_text\n',
     "                    if response_text:\n"
     f"                        from voice_mode.conversation_text import event_text as _vml_event_text  # {MARKER}\n"
     '                        stt_event_data.update(_vml_event_text("text", response_text))\n', 1),
]

CONFIG = [
    ("save_transcription",
     "    if not SAVE_TRANSCRIPTIONS:\n"
     "        return None\n",
     "    if not SAVE_TRANSCRIPTIONS:\n"
     "        return None\n"
     f"    from .conversation_text import enabled as _vml_text_enabled  # {MARKER}\n"
     "    if not _vml_text_enabled():\n"
     "        return None  # VOICEMODE_SAVE_CONVERSATION_TEXT is off\n", 1),
]

EDITS = {
    "conversation_logger.py": LOGGER,
    "core.py": CORE,
    "converse.py": CONVERSE,
    "config.py": CONFIG,
}


def apply(target: Path) -> int:
    edits = EDITS.get(target.name)
    if edits is None:
        print(f"{target}: not a file this patch knows", file=sys.stderr)
        return 1
    source = target.read_bytes().decode("utf-8")
    if MARKER in source:
        return 0
    ending = "\r\n" if "\r\n" in source else "\n"
    text = source.replace("\r\n", "\n")
    for name, old, new, count in edits:
        found = text.count(old)
        if found != count:
            print(f"{target}: anchor '{name}' found {found} times, expected {count}; "
                  "voice-mode has changed", file=sys.stderr)
            return 1
        text = text.replace(old, new)
    compile(text, str(target), "exec")
    target.write_bytes(text.replace("\n", ending).encode("utf-8"))
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__.rsplit("Usage: ", 1)[1].strip(), file=sys.stderr)
        sys.exit(2)
    rc = 0
    for arg in sys.argv[1:]:
        rc = apply(Path(arg)) or rc
    sys.exit(rc)
