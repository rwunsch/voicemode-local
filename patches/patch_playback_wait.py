#!/usr/bin/env python3
"""The wait for buffered TTS playback ends when the device takes no more audio (2026-12-30).

``core.py::_wait_for_player_with_control`` loops on ``player.playback_complete``, which only
the output stream's callbacks set. A device that stops calling back hung converse for ever
and kept the voice floor. The logic is in voice_mode/audio_deadline.py (PlaybackProgress
and the closes); this script wires it in:

core.py
  - the wait ends once the player's queue has not moved for VOICEMODE_AUDIO_DEADLINE_S
    (default 10; 0 = no limit, as before). A slow device that keeps playing is never cut. The
    player is then closed on a thread of its own, because the close can hang too, and one
    warning is logged.
  - the metrics carry ``playback_unfinished``. The request counts as answered, so it is not
    sent to another endpoint or voice; tts_chunks does not speak the remaining parts.
tools/converse.py
  - such a turn ends with a message, without listening, and releases the floor even with
    hold_conch=true.
  - the two waits of turns=[...] (_play_samples_blocking, _play_samples_controllable, replays
    included) have the same limit. Later turns are neither generated nor spoken. A survey
    keeps the replies it has; stopped_at says playback_unfinished and carries the message.

Every close of a playback stream on these paths (a stop, skip, hold or barge-in, the normal end,
finally, cancel) runs on a thread of its own and is waited for only so long (audio_deadline: cut,
finish, release), so a stop pressed during a stall ends the turn as stopped and the event loop
keeps turning. Nothing opens a stream while such a close is unfinished (settle_closes).

The process is not marked wedged then: the device may be back at the next call. If the close is
still stuck at the next converse's device refresh, or when the recording code restarts PortAudio
after a microphone error, it is, instead of calling sd._terminate().

Needs audio_deadline.py and patch_audio_deadline. Its other anchors are upstream text the hold,
barge and orb patches leave alone. Idempotent; exits 1 without writing on drift; keeps CRLF.
Verified against voice-mode 9.2.0.

Usage: patch_playback_wait.py <voice_mode/core.py | tools/converse.py>
"""
import sys
from pathlib import Path

MARKER = "voicemode-local playback wait"
HOLD_MARKER = "voicemode-local hold barge-in"   # patch_hold_barges_in.py: one more cut

CORE = [
    ("wait loop start",
     "    while not player.playback_complete.is_set():\n"
     "        # VM-1739: skip_forward aborts the buffered player exactly like stop;\n",
     f"    # {MARKER}: until the device takes no more audio.\n"
     "    from . import audio_deadline as _vml_deadline\n"
     "    vml_progress = _vml_deadline.PlaybackProgress(player)\n"
     "    while not player.playback_complete.is_set():\n"
     "        # VM-1739: skip_forward aborts the buffered player exactly like stop;\n"),
    ("wait loop end",
     "            player.stop()\n"
     "            return True\n"
     "        await asyncio.sleep(_CONTROL_POLL_INTERVAL)\n",
     "            await _vml_deadline.cut(player)\n"
     "            return True\n"
     "        if vml_progress.gave_up():\n"
     "            player.vml_unfinished = True\n"
     "            return False\n"
     "        await asyncio.sleep(_CONTROL_POLL_INTERVAL)\n"),
    ("natural end",
     "    player.wait()\n"
     "    return False\n",
     "    return bool(await _vml_deadline.finish(player, control_state))\n"),
    ("before a request",   # nothing plays yet: the streaming and the buffered path both open later
     "    metrics = {}\n"
     "    \n"
     "    # Log TTS start event\n",
     f"    await _vml_audio_deadline.settle_closes()  # {MARKER}\n"
     "    metrics = {}\n"
     "    \n"
     "    # Log TTS start event\n"),
    ("call site",
     "                        if await _wait_for_player_with_control(player):\n"
     "                            metrics['control_stopped'] = True\n",
     "                        try:\n"
     "                            vml_cut = await _wait_for_player_with_control(player)\n"
     "                        except asyncio.CancelledError:\n"
     "                            if _vml_audio_deadline.deadline_slack() > 0:   # 0: as upstream\n"
     "                                _vml_audio_deadline.release(player)\n"
     "                            raise\n"
     "                        if vml_cut:\n"
     "                            metrics['control_stopped'] = True\n"
     f"                        if getattr(player, \"vml_unfinished\", False):  # {MARKER}\n"
     "                            metrics['playback_unfinished'] = True\n"),
    ("success log",
     "                        logger.info(\"✓ TTS played successfully\")\n",
     "                        if not metrics.get('playback_unfinished'):\n"
     "                            logger.info(\"✓ TTS played successfully\")\n"),
]

CONVERSE = [
    ("import",
     "from voice_mode.audio_player import NonBlockingAudioPlayer\n",
     "from voice_mode.audio_player import NonBlockingAudioPlayer\n"
     f"from voice_mode import audio_deadline as _vml_deadline  # {MARKER}\n"),
    ("device refresh",   # patch_audio_deadline's text
     "        await _vml_audio_deadline.call(lambda: (sd._terminate(), sd._initialize()),\n",
     f"        await _vml_audio_deadline.settle_closes()  # {MARKER}\n"
     "        await _vml_audio_deadline.call(lambda: (sd._terminate(), sd._initialize()),\n"),
    # -- turns=[...] with say turns only: playback on a worker thread
    ("say turn start",
     "    if stop_event is not None and stop_event.is_set():\n"
     "        return\n"
     "    player = NonBlockingAudioPlayer()\n",
     f"    _vml_deadline.refuse_if_close_stuck()  # {MARKER}\n"
     "    if stop_event is not None and stop_event.is_set():\n"
     "        return\n"
     "    player = NonBlockingAudioPlayer()\n"),
    ("say turn wait",
     "    while not player.playback_complete.wait(timeout=0.05):\n"
     "        if stop_event is not None and stop_event.is_set():\n"
     "            player.stop()\n"
     "            return\n"
     "    player.wait()\n",
     f"    # {MARKER}: until the device takes no more audio.\n"
     "    vml_progress = _vml_deadline.PlaybackProgress(player)\n"
     "    while not player.playback_complete.wait(timeout=0.05):\n"
     "        if stop_event is not None and stop_event.is_set():\n"
     "            _vml_deadline.release(player)\n"
     "            return\n"
     "        if vml_progress.gave_up():\n"
     "            raise _vml_deadline.PlaybackUnfinished()\n"
     "    _vml_deadline.finish_blocking(player, stop_event)\n"),
    ("say turn failure",
     "                except asyncio.CancelledError:\n"
     "                    stop_playback.set()\n"
     "                    raise\n"
     "                except Exception as e:\n"
     "                    logger.error(f\"Turn {idx} playback failed: {e}\")\n",
     "                except asyncio.CancelledError:\n"
     "                    stop_playback.set()\n"
     "                    raise\n"
     f"                except _vml_deadline.PlaybackUnfinished:  # {MARKER}\n"
     "                    rec.update(success=False, playback_unfinished=True,\n"
     "                               playback=time.perf_counter() - play_start)\n"
     "                    results.append(rec)\n"
     "                    raise\n"
     "                except Exception as e:\n"
     "                    logger.error(f\"Turn {idx} playback failed: {e}\")\n"),
    ("say turns gather",
     "    await asyncio.gather(producer(), consumer())\n",
     f"    # {MARKER}: a silent device ends the call; the later turns are not generated.\n"
     "    vml_producer = asyncio.ensure_future(producer())\n"
     "    try:\n"
     "        await asyncio.gather(vml_producer, consumer())\n"
     "    except _vml_deadline.PlaybackUnfinished:\n"
     "        vml_producer.cancel()\n"
     "        await asyncio.gather(vml_producer, return_exceptions=True)\n"),
    ("say turns result",
     "                    spoke_this_turn = any(r[\"success\"] for r in turn_results)\n",
     "                    spoke_this_turn = any(r[\"success\"] for r in turn_results)\n"
     f"                    # {MARKER}: say so, and give up the floor.\n"
     "                    if turn_results and turn_results[-1].get(\"playback_unfinished\"):\n"
     "                        result = (f\"{_vml_deadline.UNFINISHED_MESSAGE} (It stopped in turn \"\n"
     "                                  f\"{len(turn_results)} of {len(normalized_turns)}; later turns were not spoken.)\")\n"
     "                        success = spoke_this_turn = False\n"),
    # -- turns=[...] with an ask turn: playback on the event loop, replays included
    ("ask turn start",
     "    Returns \"played\" (ran to completion), \"stopped\", or \"skip_forward\".\n"
     "    \"\"\"\n",
     "    Returns \"played\" (ran to completion), \"stopped\", or \"skip_forward\".\n"
     "    \"\"\"\n"
     f"    await _vml_deadline.settle_closes()  # {MARKER}\n"),
    ("ask turn wait start",
     "        while not player.playback_complete.is_set():\n"
     "            snap = control_state.snapshot()\n",
     f"        # {MARKER}: until the device takes no more audio.\n"
     "        vml_progress = _vml_deadline.PlaybackProgress(player)\n"
     "        while not player.playback_complete.is_set():\n"
     "            snap = control_state.snapshot()\n"),
    ("ask turn wait end",
     "            await asyncio.sleep(poll_interval)\n"
     "        player.wait()\n"
     "        return \"played\"\n"
     "    finally:\n"
     "        if player.stream is not None:\n"
     "            player.stop()\n",
     "            if vml_progress.gave_up():\n"
     "                raise _vml_deadline.PlaybackUnfinished()\n"
     "            await asyncio.sleep(poll_interval)\n"
     "        return await _vml_deadline.finish(player, control_state) or \"played\"\n"
     "    finally:\n"
     "        _vml_deadline.release(player)\n"),
    ("ask turn stop",
     "                player.stop()\n"
     "                return \"stopped\"\n",
     "                await _vml_deadline.cut(player)\n"
     "                return \"stopped\"\n"),
    ("ask turn skip and hold",   # the hold's cut is patch_hold_barges_in's
     "                player.stop()\n"
     "                return \"skip_forward\"\n",
     "                await _vml_deadline.cut(player)\n"
     "                return \"skip_forward\"\n"),
    ("survey abort",
     "    except asyncio.CancelledError:\n"
     "        # VM-1775 impl-003 swallowed this and fell through to a normal return\n",
     f"    except _vml_deadline.PlaybackUnfinished:  # {MARKER}\n"
     "        # not_reached: the user may not have heard it, so the agent may ask it again\n"
     "        stopped_at = {\"turn\": idx, \"phase\": current_phase, \"reason\": _vml_deadline.PLAYBACK_UNFINISHED,\n"
     "                      \"message\": _vml_deadline.UNFINISHED_MESSAGE}\n"
     "        results[idx] = _not_reached_turn_result(turns[idx], idx)\n"
     "    except asyncio.CancelledError:\n"
     "        # VM-1775 impl-003 swallowed this and fell through to a normal return\n"),
    ("survey floor",
     "                        r[\"status\"] not in (\"not_reached\", \"tts_failed\")\n"
     "                        for r in survey_results\n"
     "                    )\n",
     "                        r[\"status\"] not in (\"not_reached\", \"tts_failed\")\n"
     "                        for r in survey_results\n"
     "                    )\n"
     f"                    # {MARKER}: give up the floor.\n"
     "                    if stopped_at and stopped_at[\"reason\"] == _vml_deadline.PLAYBACK_UNFINISHED:\n"
     "                        spoke_this_turn = False\n"),
    ("recording start",
     "    stop_event = threading.Event()\n"
     "    try:\n"
     "        audio_data, speech_detected = await",
     f"    await _vml_deadline.settle_closes()  # {MARKER}\n"
     "    stop_event = threading.Event()\n"
     "    try:\n"
     "        audio_data, speech_detected = await"),
    # -- microphone recovery, record_audio and record_audio_with_silence_detection: a stuck
    #    close wedges the process, and audio_deadline.guard ends the turn
    ("recovery, fixed-length recording",
     "'Previous device'\n                \n                sd._terminate()\n",
     "'Previous device'\n                \n"
     f"                _vml_deadline.refuse_if_close_stuck()  # {MARKER}\n"
     "                sd._terminate()\n"),
    ("recovery, silence detection",
     "'Previous device'\n                    \n                    sd._terminate()\n",
     "'Previous device'\n                    \n"
     f"                    _vml_deadline.refuse_if_close_stuck()  # {MARKER}\n"
     "                    sd._terminate()\n"),
    # -- one message
    ("turn end",
     "                # If speak-only mode, return success after TTS\n"
     "                if not wait_for_response:\n",
     f"                # {MARKER}: the device stopped before the reply was heard. End the turn\n"
     "                # here, and do not keep the floor for a turn that may have said nothing.\n"
     "                if tts_metrics and tts_metrics.get('playback_unfinished'):\n"
     "                    spoke_this_turn = False\n"
     "                    return _vml_deadline.UNFINISHED_MESSAGE\n"
     "\n"
     "                # If speak-only mode, return success after TTS\n"
     "                if not wait_for_response:\n"),
]

TARGETS = {"core.py": CORE, "converse.py": CONVERSE}


def apply(target: Path) -> int:
    raw = target.read_bytes().decode("utf-8")
    if MARKER in raw:
        print(f"  already patched (playback wait): {target}")
        return 0
    src = raw.replace("\r\n", "\n")
    held = HOLD_MARKER in src
    for name, old, new in TARGETS[target.name]:
        expected = 2 if held and name == "ask turn skip and hold" else 1
        if src.count(old) != expected:
            print(f"ANCHOR DRIFT: '{name}' matched {src.count(old)} times (expected {expected}) in {target}. "
                  "Update patches/patch_playback_wait.py.", file=sys.stderr)
            return 1
        src = src.replace(old, new)
    compile(src, str(target), "exec")
    target.write_bytes((src.replace("\n", "\r\n") if "\r\n" in raw else src).encode("utf-8"))
    print(f"  patched (playback wait): {target}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or Path(sys.argv[1]).name not in TARGETS:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        sys.exit(2)
    sys.exit(apply(Path(sys.argv[1])))
