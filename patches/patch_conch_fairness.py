#!/usr/bin/env python3
"""Fair holds, an MCP progress heartbeat, and a logged cancelled wait in tools/converse.py.

1. At the end of a turn, the hold goes through conch_hold.effective_hold: while someone
   else waits, a held turn without a reply releases, and at most 3 held turns in a row
   (VOICEMODE_CONCH_HOLD_MAX_TURNS) keep the mic. On 9.2.0 the input is upstream's own
   decision, `hold_conch and spoke_this_turn` (VM-2045: a held turn that spoke nothing is a
   full release, waiter or not), and the result goes to `conch.release(hold=..., spoke=...)`.
2. The converse tool runs inside mcp_progress.heartbeat, so a client with a 180 s tool
   timeout (Copilot CLI) sees progress every 30 s while converse waits or listens.
3. A wait in the conch queue that is cancelled logs CONCH_WAIT_END result=cancelled;
   upstream deregistered it silently.
4. The tool description says how to share the mic without leaving: call converse again
   with wait_for_conch=true; only the user ends a voice conversation.

Idempotent (marker). Stops setup if an anchor is not found the expected number of times.
Verified against pristine voice-mode 9.2.0 and the fully patched tree (8.12.0 anchors are
gone: one docstring since VM-2442, release(spoke=) since VM-2045). Every new branch fails
safe to upstream behaviour. The 8.12.0 edit that named a mic reserved for a queued turn
went with conch_wakers (VM-2078, deleted in B1).
"""
import sys
from pathlib import Path

MARKER = "VML: CONCH FAIRNESS"

PAIRS = [
    # 4. The tool description: sharing the mic is queueing again, never leaving (Windows
    #    2026-11-13: a chat "released the voice channel" for another session, then stopped).
    #    9.2.0 (VM-2442) has one short tool docstring; the note follows its conch line.
    ("\nhold_conch, wait_for_conch.\n",
     "\nhold_conch, wait_for_conch. To let another session speak, do not stop: call\n"
     "converse again with wait_for_conch=true and you get the floor back after it.\n"
     "Only the user ends a voice conversation.\n"),
    ("            held_seconds = conch.release(hold=hold_conch, spoke=spoke_this_turn)\n",
     "            try:  # " + MARKER + ": a hold does not starve a waiting session\n"
     "                from voice_mode import conch_hold as _vml_ch\n"
     "                _vml_speak_only = \"turn_results\" in locals() or (not turns and not wait_for_response)\n"
     "                _vml_replied = _vml_speak_only or _vml_ch.is_reply(locals().get(\"response_text\")) \\\n"
     "                    or bool(locals().get(\"n_answered\"))\n"
     "                _vml_at = conch._acquire_time.timestamp() if conch._acquire_time else None\n"
     "                _vml_hold = _vml_ch.effective_hold(bool(hold_conch and spoke_this_turn),\n"
     "                                                   conch.session_id, replied=_vml_replied,\n"
     "                                                   acquired_at=_vml_at,\n"
     "                                                   expiry_s=float(conch.hold_timeout or 10.0))\n"
     "            except Exception:\n"
     "                _vml_hold = hold_conch\n"
     "            held_seconds = conch.release(hold=_vml_hold, spoke=spoke_this_turn)\n"),
    ("                    \"hold_active\": bool(hold_conch and spoke_this_turn),\n",
     "                    \"hold_active\": bool(_vml_hold and spoke_this_turn),  # " + MARKER + ": the hold applied\n"),
    ("                while not conch.try_acquire() and waited < conch_wait_timeout:\n"
     "                    await asyncio.sleep(CONCH_CHECK_INTERVAL)\n"
     "                    waited += CONCH_CHECK_INTERVAL\n",
     "                try:  # " + MARKER + ": a cancelled wait is logged\n"
     "                    while not conch.try_acquire() and waited < conch_wait_timeout:\n"
     "                        await asyncio.sleep(CONCH_CHECK_INTERVAL)\n"
     "                        waited += CONCH_CHECK_INTERVAL\n"
     "                except asyncio.CancelledError:\n"
     "                    if event_logger:\n"
     "                        event_logger.log_event(\"CONCH_WAIT_END\", {\n"
     "                            \"pid\": os.getpid(),\n"
     "                            \"waited_seconds\": waited,\n"
     "                            \"result\": \"cancelled\"\n"
     "                        })\n"
     "                    raise\n"),
    ("    result = await _converse_core(\n",
     "    try:  # " + MARKER + ": progress every 30 s so a 180 s client timeout does not cancel us\n"
     "        from voice_mode.mcp_progress import heartbeat as _vml_heartbeat\n"
     "    except Exception:\n"
     "        from contextlib import nullcontext as _vml_heartbeat\n"
     "    async with _vml_heartbeat():\n"
     "        result = await _converse_core(\n"),
]


def _read(target):
    raw = target.read_bytes()
    ending = "\r\n" if b"\r\n" in raw else "\n"
    return raw.decode("utf-8").replace("\r\n", "\n"), ending


def _write(target, text, ending):
    target.write_bytes(text.replace("\n", ending).encode("utf-8"))


def apply(target):
    source, ending = _read(target)
    if target.name != "converse.py":
        print(f"[patch_conch_fairness] {target}: only tools/converse.py is patched", file=sys.stderr)
        return 1
    pairs = PAIRS
    if MARKER in source:
        if any(p[1] not in source for p in pairs):
            print(f"[{Path(__file__).name}] {target}: carries an older version of this patch; "
                  "it is kept. To get the new text, reinstall voice-mode and apply again "
                  "(docs/patching/README.md).", file=sys.stderr)
        return 0
    for pair in pairs:
        want = pair[2] if len(pair) > 2 else 1
        if source.count(pair[0]) != want:
            print(f"[patch_conch_fairness] {target}: an anchor was found {source.count(pair[0])} times, "
                  f"not {want}", file=sys.stderr)
            return 1
    for pair in pairs:
        source = source.replace(pair[0], pair[1])
    compile(source, str(target), "exec")
    _write(target, source, ending)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: patch_conch_fairness.py <path to tools/converse.py>", file=sys.stderr)
        sys.exit(2)
    sys.exit(apply(Path(sys.argv[1])))
