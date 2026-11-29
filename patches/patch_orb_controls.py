#!/usr/bin/env python3
"""Identify Orb chats, expire a summoned chat, and scope Send now to one take.

Layered over the voice pill, conch wakers and atomic classic Done patches.
"""
import sys
from pathlib import Path

MARKER = "VML: ORB CONTROLS"

ENTER = "    _voice_pill_stopped = await _voice_pill_enter(voice)\n"
ENTER_DEF = "async def _voice_pill_enter(voice: Optional[str]) -> Optional[str]:\n"
ENTER_ARGS = "voice or (TTS_VOICES[0] if TTS_VOICES else None))\n"
DONE = "    def request_done(self) -> bool:  # voicemode-local pill done\n"
DONE_COMMAND = '        if isinstance(payload, dict) and payload.get("command") == "vml_done":  # voicemode-local pill done\n'
LOCAL_LIVE = "                return psutil.pid_exists(pid)\n"
STATUS = '        "request_id": request_id,\n        "state": snap.state,\n'
SEND_CAPABILITY = '        "pill_send_recording_supported": True,\n'

EDITS = {
    "converse.py": [
        (ENTER_DEF, "async def _voice_pill_enter(voice: Optional[str], session_id: Optional[str] = None) -> Optional[str]:\n"),
        (ENTER_ARGS, "voice or (TTS_VOICES[0] if TTS_VOICES else None),\n            session_id=session_id)\n"),
        (ENTER, f"    # {MARKER}: use the same stable session ID in the Pill and the conch.\n"
         '    session_id = (session_id or os.environ.get("VOICEMODE_SESSION_ID")\n'
         '                  or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID")\n'
         '                  or os.environ.get("COPILOT_AGENT_SESSION_ID"))\n'
         "    _voice_pill_stopped = await _voice_pill_enter(voice, session_id)\n"),
    ],
    "conch_queue.py": [
        (LOCAL_LIVE, f"                # {MARKER}: a summoned local chat has a short explicit deadline.\n"
         "                if not psutil.pid_exists(pid):\n"
         "                    return False\n"),
    ],
    "control_channel.py": [
        (DONE, f"    def request_recording(self, started) -> bool:  # {MARKER}\n"
         "        from voice_mode import turn_stats\n"
         "        with self._cond:\n"
         "            if type(started) not in (int, float) or turn_stats.listening_since() != started:\n"
         "                return False\n"
         "            return self.request_done()\n\n" + DONE),
    ],
    "control_socket.py": [
        (DONE_COMMAND,
         f'        if isinstance(payload, dict) and payload.get("command") == "vml_send_recording":  # {MARKER}\n'
         '            applied = bool(self._state.request_recording(payload.get("recording")))\n'
         '            reply = {"ok": True, "action": "vml_send_recording", "request_id": payload.get("request_id"),\n'
         '                     "applied": applied}\n'
         '            try:\n'
         '                conn.sendall((json.dumps(reply) + "\\n").encode("utf-8"))\n'
         '            except OSError:\n'
         '                pass\n'
         '            return True\n' + DONE_COMMAND),
    ],
}


def apply(target: Path) -> int:
    source = target.read_bytes().decode("utf-8")
    ending = "\r\n" if "\r\n" in source else "\n"
    source = source.replace("\r\n", "\n")
    edits = [] if MARKER in source else EDITS[target.name]
    if target.name == "control_socket.py" and SEND_CAPABILITY not in source:
        edits = [*edits, (STATUS, STATUS + SEND_CAPABILITY)]
    if not edits:
        return 0
    for old, new in edits:
        if source.count(old) != 1:
            print(f"{target}: Orb controls anchor {old.strip()!r} not found exactly once", file=sys.stderr)
            return 1
        source = source.replace(old, new)
    compile(source, str(target), "exec")
    target.write_bytes(source.replace("\n", ending).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(apply(Path(sys.argv[1])))
