# The heard log: VOICEMODE_SAVE_CONVERSATION_TEXT, and native Windows

voice-mode 9.x keeps a second conversation log beside `exchanges_*.jsonl`:
`$VOICEMODE_BASE_DIR/logs/conversations/heard_YYYY-MM-DD.jsonl`, one JSON line per heard or
spoken text. converse writes each turn the user said there (`tools/converse.py`, after the
transcription), the mouth writes what it says (`saying` / `said`), and listen writes its
partials and turns. `patches/patch_heard_text_switch.py` changes two things in `heard.py`;
`patches/patch_heard_text_setting.py`, the step after it, makes the switch read its setting as
the other conversation-text switches do (review, 2026-11-29).

## The switch

| Setting | Default | Effect |
|---|---|---|
| `VOICEMODE_SAVE_CONVERSATION_TEXT` | true | `false`, `0`, `no` or `off` (any case): `heard.append` writes nothing, not even the folder or the lock file |

- Read on every write as `conversation_text.enabled()` reads it: the process environment when
  it has the key, else `~/.voicemode/voicemode.env`; surrounding quotes are ignored. So
  `=false` added to voicemode.env stops the heard log at the next write, with no restart, as it
  stops `exchanges_*.jsonl`. Until 2026-11-29 the heard log read the environment only and kept
  quotes, so that same line left heard and spoken text in the heard log. A value already in
  voicemode.env when the voice server started is in its environment, and the environment wins
  (as for the exchanges log). The parser is embedded in `heard.py` (standard library only, see
  below); `tests/test_heard_text_setting_patch.py` compares it with `conversation_text.enabled()`
  on one table. Each writing process reads its own environment: the voice server, and
  `voicemode listen` or the mouth when they run as processes of their own.
- With the switch off, `heard.append` still checks its arguments (a bad kind still raises
  `ValueError`), then returns the record it would have written with `seq` 0. Callers carry on:
  converse's turn, the mouth's `saying`/`said`, listen's `Sink` (which reads `int(rec["seq"])`).
- The same setting also stops `exchanges_*.jsonl`, the event log's text fields and
  transcription files: `patch_conversation_text.py`, merged from main and verified on 9.2.0 in
  B3 (`docs/conversation-text/README.md`, which also lists what the mouth keeps and the switch
  does not reach).
- With the switch off, readers of the heard log (the ride-along hook, `heard_wait`,
  `voicemode exchanges`) find no new lines. That is the intended effect, not a fault.

## Native Windows: no fcntl

Upstream's `heard.py` starts with `import fcntl`, which native Windows Python does not have, so
importing it fails there. The patch imports `fcntl` only where it exists. Without it the two
locks (the log's `heard.lock` and the hook cursor's `<session>.lock`) use `msvcrt.locking` on
the first byte; a held cursor lock is reported as busy (`EAGAIN`), as `flock` with `LOCK_NB`
does. Without `msvcrt` as well, the locks are skipped. `heard.py` stays standard-library only,
because the ride-along hook runs it as a script under whatever `python3` is on PATH.

Tested on Linux with `fcntl` hidden and a stand-in `msvcrt`
(`tests/test_heard_text_switch_patch.py`). Not yet run on Windows itself.
