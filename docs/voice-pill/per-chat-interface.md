# Per-chat names and voices: the pill interface (contract between the backend and a pill window)

Agreed 2026-11-29 (feat/per-chat = backend). On this release the classic pill is the window: its
voice and language selects use `set_voice` / `set_language` with the floor pid; it shows no
taken marks and sends no `random_voice`. A change needs the backend and the window, and a note here.

## Decided by Robert
- Voice per chat ON by default (setting VOICEMODE_VOICE_PER_CHAT, default true; false = all chats share one voice, as today).
- The first live session gets the default voice (or the last pick). Every NEW session gets a RANDOM voice of its language that no other
  live session is using. On its first turn, the session asks the user once whether the voice is good or another random one should be
  picked (server-driven one-time notice, like the barge notice). A language with one voice skips the question.
- The session's name is spoken on its first spoken turn, and again whenever a different session spoke the previous turn.
- The name = the session name as resolved today (VOICEMODE_SESSION_NAME, the user-set Claude session name, the session-label file
  keyed by CLAUDE_CODE_SESSION_ID or COPILOT_AGENT_SESSION_ID, the Copilot chat title, the repo/cwd). An optional override set by
  the model (tool below) ranks above the Copilot title.

## Snapshot (voice_pill.build_snapshot), additions
Existing fields keep their meaning: floor {pid, label}, sessions [{pid, label, state, position}], voice, language.
- `sessions[i].voice`: the voice that session speaks with (assigned or chosen), or null if unknown.
- `sessions[i].language`: that session's language, or null.
- `floor.voice`, `floor.language`: the same, for the session holding or last holding the floor.
- `voice_per_chat`: bool, the setting.
- `voice_choices`: for the floor's language, the list of voice ids it may switch to, each with `in_use_by` (a pid, or null),
  so the UI can show taken voices; ids only, display names come from the existing `voices` list.
- `name_spoken`: not needed in the UI (the server speaks it).
Labels: `label` is the resolved name, including the override.

## Commands (pill → backend), additions
- `{"cmd": "set_voice", "voice": <id>}` and `{"cmd": "set_language", "language": <name>}`: unchanged; act on the floor's session.
- Optional `"pid"` on `set_voice`, `set_language` and `random_voice`: the floor pid the window showed. A command naming another
  session than the floor now is dropped (a late pick); without `"pid"` it applies as before.
- NEW `{"cmd": "random_voice"}`: give the floor's session another random free voice of its language, among the voices the pill shows (never one it hides, such as dm_martin without its model). A no-op when there is none.

## MCP tools (registered in voice_barge_tool, so FELIX's VOICEMODE_TOOLS_ENABLED needs no change)
- `voice_session_voice(action: "status" | "random" | <voice id>)`: the calling session's voice.
- `voice_session_name(name: str = "")`: the calling session's spoken/displayed name override; "" clears it back to the title.
  Tool text: change it when the topic being talked about calls for it, keep it short, it is spoken aloud in the room.
