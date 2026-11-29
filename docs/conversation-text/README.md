# Conversation text: what voice-mode stores, and the switch that stops it

**Behaviour note:** default unchanged; `VOICEMODE_SAVE_CONVERSATION_TEXT=false` stops storing
conversation text.

## What is stored by default

Upstream voice-mode 8.12.0 writes the text of what was said and heard in three places, with
no setting to stop the first two (read in the 8.12.0 sources, 2026-11-29):

| store | where | what | switched by upstream |
|---|---|---|---|
| exchanges log | `<base>/logs/conversations/exchanges_<date>.jsonl` | every TTS and STT utterance: text, project path, conversation id, voice, provider, timings | nothing: `conversation_logger.py` reads no setting |
| event log | `<base>/logs/events/voicemode_events_<date>.jsonl` | `TTS_START` `"message"` (first 200 characters, `core.py:247`, `:702`); `STT_COMPLETE` `"text"` (`tools/converse.py:4032`) | `VOICEMODE_EVENT_LOG_ENABLED`, on by default; must stay on (turn numbers and diagnostics use it) |
| transcription files | `<base>/transcriptions/conversation_<time>.txt` | "Assistant: ... User: ..." per exchange (`config.save_transcription`, called at `tools/converse.py:4151`) | off unless `VOICEMODE_SAVE_TRANSCRIPTIONS`, `VOICEMODE_SAVE_ALL` or `VOICEMODE_DEBUG` |

`<base>` is `VOICEMODE_BASE_DIR`, else `~/.voicemode`.

## The switch

`VOICEMODE_SAVE_CONVERSATION_TEXT`, in the environment or `~/.voicemode/voicemode.env`
(the environment wins):

- unset, `true`, `1`, `yes`, `on`: stored, as upstream (the default);
- `false`, `0`, `no`, `off`: no conversation text is stored.

Any case; spaces and quotes around the value are ignored. Any other value keeps the default
and logs one warning. It is read on every write, so a value added to voicemode.env applies
at the next exchange. A value that was already in voicemode.env when the voice server
started is in its environment, and the environment wins: changing it then needs a voice
server restart (`/mcp` reconnect).

## What off removes

- **Exchanges log:** no record is written, so no `exchanges_<date>.jsonl` file is created.
  The whole record goes, not just its text (its metadata holds the project path and
  conversation id). Callers are unaffected (`log_tts` / `log_stt` return `None` as before).
  The empty `logs/conversations/` folder is still created.
- **Event log:** every event is still written. `TTS_START` carries `"chars"` (the length of
  the whole text) instead of `"message"`; `STT_COMPLETE` carries `"chars"` instead of
  `"text"`. Its metrics, and every other event (`RECORDING_END` with turn numbers,
  `TTS_FIRST_AUDIO`, `CONCH_*`, ...) are unchanged.
- **Transcription files:** none are saved, even with `VOICEMODE_SAVE_TRANSCRIPTIONS`,
  `VOICEMODE_SAVE_ALL` or `VOICEMODE_DEBUG` on.

## What still remains with it off

- Files written before the switch was turned off: nothing is deleted. Remove old
  `exchanges_*.jsonl`, `voicemode_events_*.jsonl` and `transcriptions/*.txt` by hand if wanted.
- Timings and every event in the event log, without text.
- Audio, only if `VOICEMODE_SAVE_AUDIO` (or `SAVE_ALL` / `DEBUG`) is on: `<base>/audio/`.
  The switch does not touch audio.
- **Log lines.** voice-mode's own log lines quote text (for example
  `TTS: Converting text to speech: '<first 100 characters>'`, `Transcribed: <first 100>`,
  `New response after wait: <text>`; 16 lines found by grep in `core.py`, `simple_failover.py`,
  `tools/converse.py`, `pronounce.py`). They go to stderr, and to a file only when
  `VOICEMODE_DEBUG` (`~/voicemode_debug.log`) or trace debugging
  (`~/.voicemode/logs/debug/`) is on. The switch does not change them. Whether the MCP client
  keeps the server's stderr on disk depends on the client; not checked.
- The reply text returned to the chat (`Voice response: ...`): that is the conversation the
  client already shows.

## Who reads these logs

- `voicemode-switch diagnose` (`patches/stall_diagnose.py`) reads only the timing metadata of
  today's exchanges log. With the switch off there is none; its report then says
  `VOICEMODE_SAVE_CONVERSATION_TEXT is off, so voice-mode writes none (turn timings are in the
  event log)`. Its slow-exchange suspects then have nothing to rank.
- Upstream's `voicemode exchanges` CLI (`cli_commands/exchanges.py`, `exchanges/reader.py`,
  `exchanges/stats.py`) is the only other reader of the exchanges log. With the switch off it
  has nothing to show.
- The event log's other readers (`session_wake.py`, `ptt_listener_macos.py`) read only
  `CONCH_*` events; upstream's own session metrics use event timestamps only. None reads the
  removed text.

## How it is built

- `patches/conversation_text.py` (copied into the package): `parse()`, `enabled()` (via
  `voice_pill_state.setting`, the environment first, then voicemode.env) and
  `event_text(key, text, limit)`.
- `patches/patch_conversation_text.py`, in both manifests after `patch_pill_done.py`:
  `conversation_logger.log_utterance` returns early when off; both `TTS_START` events in
  `core.py` and `STT_COMPLETE` in `tools/converse.py` use `event_text`; `config.save_transcription`
  returns `None` when off. Idempotent by marker; exits 1 naming the anchor on drift.
- Tests: `tests/test_conversation_text.py` (parsing, reading),
  `tests/test_conversation_text_patch.py` (off and on against pristine 8.12.0, byte-for-byte
  when on; idempotence; drift; CRLF), and `tests/test_stall_diagnose.py` (the report line).
