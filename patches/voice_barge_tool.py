"""MCP tools any client can call: voice_barge, voice_stop, voice_pill, voice_mute,
voice_sensitivity, voice_session_name and voice_session_voice.

voice_sensitivity lives here so every install that already loads this module
(VOICEMODE_TOOLS_ENABLED=...,voice_barge_tool) gets it without a settings change; it
imports voice_mode.voice_sensitivity only when called, so the other tools still load
where that module was not copied in.

voice-mode's update_config can write the barge setting but cannot start or stop
the trigger process, so voice_barge goes through voicemode-switch.

voice_session_name and voice_session_voice (per chat, docs/voice-pill/per-chat-interface.md) act
on the calling session, which is this voice server's own process: each chat has its own.

Installed into voice_mode/tools/voice_barge_tool.py by patches/apply.sh.
"""
import asyncio
import os
import sys
import time
from pathlib import Path

from voice_mode import pill_autostart, voice_pill_state
from voice_mode.server import mcp
from voice_mode.voice_barge import barge_control


@mcp.tool()
async def voice_barge(action: str = "status") -> str:
    """Turn voice interruption on or off: whether talking over the assistant stops its speech.

    Use when the user asks to enable, disable or check interrupting by voice.

    Args:
        action: "on", "off", "auto" or "status". auto listens only while the sound plays
            to headphones or a headset, decided at each reply. once interruptions have been measured, status also gives their
            latency (median and p90 of the last 50).
    """
    out = await asyncio.to_thread(barge_control, action)
    if isinstance(action, str) and action.strip().lower() == "status":
        try:
            summary = await asyncio.to_thread(voice_pill_state.latency_summary)
            # Only once there is something measured: the status answer is read by scripts and tests
            # that pin its exact lines, so it stays unchanged until then (real Windows, 2026-11-17).
            if summary and not summary.startswith("no interruption"):
                out = f"{out}\n{summary}"
        except Exception:  # the status itself must still answer
            pass
    return out


@mcp.tool()
async def voice_stop() -> str:
    """End voice mode for this session and remove it from the voice pill.

    Call this when the user says "stop voice mode", then continue in text and do not
    call converse again unless the user asks for voice.
    """
    voice_pill_state.unregister_session(os.getpid())
    return "Voice mode stopped for this session."


@mcp.tool()
async def voice_mute(action: str = "status") -> str:
    """Check or change VoiceMode's microphone mute without needing the pill.

    This is the user's privacy control. Use "off" only when the user explicitly
    asks to unmute. Mute never stops the assistant's playback or affects other apps.

    Args:
        action: "status", "on" to mute, or "off" to unmute.
    """
    try:
        return await asyncio.to_thread(voice_pill_state.mute_control, action.strip().lower())
    except (AttributeError, ValueError):
        return "Unknown action: use status, on or off."
    except OSError:
        return "Could not write the microphone mute setting. Check its file permissions and try again."


PILL_ACTIONS = "show, hide or status"


def _pill_log() -> str:
    return str(voice_pill_state.default_base() / "autostart.log")


def _pill_show() -> str:
    if not voice_pill_state.pill_enabled():
        return ("The voice pill is switched off (VOICEMODE_PILL is not true), so it was not started. "
                "Switching it on is part of this install's voice setup.")
    asked = time.time()
    try:
        before = pill_autostart.backend_pid()   # in a replacement, the old pill's
        outcome, why = pill_autostart.start(show=True)   # undoes an earlier close first
        up = pill_autostart.backend_alive()
    except Exception as e:  # the tool answers in words, never with a traceback
        return f"Could not start the pill window ({type(e).__name__}: {e}); see {_pill_log()}."
    if outcome == "failed":
        return f"Could not start the pill window: {why}"
    started = outcome == "started"
    if started:
        return _pill_refused(asked, before) or "The pill window is starting; it shows while a voice session is live."
    if up and why:
        return f"The pill is already showing. It runs an older version and was not replaced: {why}."
    found = voice_pill_state.blocked()
    if found and 0 <= time.time() - found["at"] < pill_autostart.LAUNCH_SPACING_S:
        return _refusal(found)
    if up:
        # It may be minimized to the tray or menu bar (FELIX #2177): ask it to come back.
        voice_pill_state.request_show()
        kept = pill_autostart.older_kept()
        return ("The pill is already showing (its window is running); if it was minimized to the "
                "tray or menu bar it was asked to come back, and any earlier close is undone."
                + (f" It runs an older version and was not replaced: {kept}." if kept else ""))
    return _pill_why_not()


SHOW_WAIT_S = 15.0   # a start says within this long that another pill is in use (WSL is slowest)
OPENING_S = 60.0     # a start this recent may still open its window (worst case: 3 s + 22 s + 10 s + 10 s)


def _refusal(found: dict) -> str:
    """What blocked.json says now: pending, it holds only once the start had time to finish."""
    if found.get("pending") and 0 <= time.time() - found["at"] < OPENING_S:
        return "The pill is still opening; it is not known yet whether it comes up. Ask again in a minute."
    return found["reason"]


def _pill_refused(asked: float, before) -> str:
    """Wait for the start just made: why it opened no pill, or "" (the new backend is up, or
    nothing is known yet). before: the backend that was up when it was made."""
    deadline = time.monotonic() + SHOW_WAIT_S
    while True:
        found = voice_pill_state.blocked()
        told = found if found and found["at"] >= asked else {}
        if told and not told.get("pending"):
            return told["reason"]
        now = pill_autostart.backend_pid()
        if now is not None and now != before:
            return ""
        if time.monotonic() >= deadline:
            return _refusal(told) if told else ""
        time.sleep(0.25)


def _pill_why_not() -> str:
    """Why ensure() started nothing, in the order pill_autostart.should_start/ensure check it,
    so a chat asked to open the pill can say why it did not."""
    from pathlib import Path
    kind = pill_autostart.platform_kind()
    if kind is None:
        return "There is no pill window on this system (it runs on Windows/WSL and macOS desktops)."
    if not pill_autostart.autostart_on():
        return ("The pill was not started: its autostart is switched off "
                "(VOICEMODE_PILL_AUTOSTART is off).")
    if kind == "macos" and not Path(pill_autostart.mac_python()).exists():
        return ("The Mac pill is not set up yet: its window environment is missing. "
                "Setting it up is part of this install's voice setup.")
    return (f"A pill start was already tried in the last {int(pill_autostart.LAUNCH_SPACING_S)} s; "
            f"and no pill is running yet. If none appears, ask again in {int(pill_autostart.LAUNCH_SPACING_S)} s; "
            f"see {_pill_log()}.")


def _pill_hide() -> str:
    voice_pill_state.set_pill_closed(True)
    return "The pill is hidden; say 'show the pill' to bring it back."


def _pill_status() -> str:
    enabled = voice_pill_state.pill_enabled()
    closed = voice_pill_state.pill_closed()
    try:
        up = pill_autostart.backend_alive()
    except Exception:
        up = False
    found = voice_pill_state.blocked()
    refused = (f" The last start, at {time.strftime('%H:%M', time.localtime(found['at']))}, opened no "
               f"window yet: {_refusal(found)}" if found else "")
    return ("Pill is " + ("enabled" if enabled else "turned off (VOICEMODE_PILL is not true)")
            + "; " + ("its window is running" if up else "no window is running")
            + "; " + ("closed by the user (say 'show the pill' to bring it back)." if closed else "not closed.")
            + refused)


@mcp.tool()
async def voice_pill(action: str = "status") -> str:
    """Show, hide or check the voice pill: the small on-screen window with the voice status and controls.

    Use when the user asks to open, bring back, close or hide the pill.

    Args:
        action: "show", "hide" or "status". show also undoes the user's earlier close.
    """
    work = {"show": _pill_show, "hide": _pill_hide, "status": _pill_status}.get(
        action.strip().lower() if isinstance(action, str) else None)
    if work is None:
        return f"Unknown action {action!r}: use {PILL_ACTIONS}."
    try:
        return await asyncio.to_thread(work)
    except Exception as e:
        return f"The pill {action.strip().lower()} failed ({type(e).__name__}: {e})."


@mcp.tool()
async def voice_sensitivity(action: str = "status", level: str | None = None,
                            vad_aggressiveness: int | None = None,
                            silence_ms: int | None = None) -> str:
    """Change how early voice mode ends the user's turn: how much background noise counts as
    silence (VAD aggressiveness) and how long a pause ends the turn (silence length).

    Use when the user says voice mode reacts too late or too early, ends too soon, cuts them
    off, or keeps listening because of background noise (they have to mute to end a turn).
    A change applies from the next listen; no restart. Do not also pass vad_aggressiveness
    to converse: a converse argument wins over this setting for that call.

    Args:
        action: "status" (configured, override and effective values), "set" or "reset"
            (back to the configured values).
        level: for set, a preset: "earlier" (aggressiveness 3, 1200 ms: ends sooner, noise
            counts as silence), "noisy" (3, 800 ms: loud background) or "later" (1, 2500 ms:
            waits through pauses).
        vad_aggressiveness: for set, 0-3; higher counts more background noise as silence.
        silence_ms: for set, 300-5000; the pause in milliseconds that ends the turn.
    """
    try:
        from voice_mode.voice_sensitivity import control
    except Exception as e:
        return f"Voice sensitivity is not installed in this voice server ({type(e).__name__}: {e})."
    return await asyncio.to_thread(control, action, level, vad_aggressiveness, silence_ms)


# -- per chat: the session's name and voice (2026-11-29) ----------------------------------------

SESSION_ID_SETTINGS = ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID")


def _session_id():
    """The chat's id from this server's environment (Claude Code first), or None. Never a
    path: the id names a file."""
    for name in SESSION_ID_SETTINGS:
        sid = (os.environ.get(name) or "").strip()
        if sid:
            return sid if Path(sid).name == sid and sid not in (".", "..") else None
    return None


def _labels_dir() -> Path:
    """Where patch_session_name's resolver reads the session label (step 3)."""
    return Path(os.path.expanduser("~/.voicemode")) / "session_names"


def _resolved_name():
    """The name the session is called now, by converse's own resolver when it is loaded."""
    resolve = getattr(sys.modules.get("voice_mode.tools.converse"), "_vml_session_name", None)
    try:
        return resolve() if callable(resolve) else None
    except Exception:  # noqa: BLE001
        return None


def _set_session_name(name):
    sid = _session_id()
    if sid is None:
        return ("This voice server has no usable session id (CLAUDE_CODE_SESSION_ID or "
                "COPILOT_AGENT_SESSION_ID), so the name cannot be set.")
    clean = " ".join(str(name or "").split())[:64]
    path = _labels_dir() / f"{sid}.txt"
    if clean:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{sid}.tmp")
        tmp.write_text(clean, encoding="utf-8")
        os.replace(tmp, path)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    resolved = _resolved_name()
    if resolved:
        try:
            voice_pill_state.set_session_label(os.getpid(), resolved)
        except Exception:  # noqa: BLE001 - the pill catches up at the next turn
            pass
    if not clean:
        return ("The name override is cleared"
                + (f"; this session is called '{resolved}' again." if resolved else "."))
    if resolved and resolved != clean:
        return (f"Saved '{clean}', but this session is still called '{resolved}': a name set at "
                "launch or by the user ranks above it.")
    return f"This session is now called '{clean}'; it is said before its turns when another session spoke last."


@mcp.tool()
async def voice_session_name(name: str = "") -> str:
    """Set this chat's spoken and displayed name: said aloud before its turns when another
    voice session spoke last, and shown in the voice pill.

    Change it when the topic being talked about calls for it. Keep it short (one to three
    words): it is spoken aloud in the room.

    Args:
        name: the new name; "" clears it back to the chat's title.
    """
    try:
        return await asyncio.to_thread(_set_session_name, name)
    except Exception as e:
        return f"The session name could not be set ({type(e).__name__}: {e})."


def _session_voice(action):
    st = voice_pill_state
    pid = os.getpid()
    action = (action or "status").strip() if isinstance(action, str) else "status"
    voice, language = st.session_voice(pid)
    pool = st.voice_pool()
    same = pool.get(language) or []
    speakable = st.speakable_pool()   # random picks and the free list: only voices that can speak here
    if action.lower() == "status":
        in_use = st.voices_in_use(exclude=pid)
        free = [v for v in speakable.get(language) or [] if v not in in_use and v != voice]
        per_chat = "" if st.voice_per_chat() else " Voice per chat is off (VOICEMODE_VOICE_PER_CHAT)."
        return (f"This session speaks with {voice} ({language or 'language unknown'})."
                + (f" Other free {language} voices: {', '.join(free)}." if free else "")
                + per_chat)
    if action.lower() == "random":
        pick = st.reroll_voice(pid, pool=speakable)
        if pick is None:
            return f"No other free {language} voice is installed; still {voice}."
        return f"This session now speaks with {pick} ({language})."
    installed = {v: lang for lang, ids in pool.items() for v in ids}
    if action not in installed:
        return (f"{action} is not installed here (no local TTS server lists it). "
                + (f"{language} voices: {', '.join(same)}." if same else ""))
    if action in st.GERMAN_VOICES and action not in set(st.german_voices()):
        # Listed by a server but unable to speak here (the pill hides it too): refuse now rather
        # than fail at speech time. Experimental voices named explicitly are still allowed.
        return (f"{action} cannot speak here: the German Kokoro model is not installed "
                "(kokoro-onnx-server.py --download-german). "
                + (f"{language} voices: {', '.join(v for v in same if v != action)}." if same else ""))
    if language and installed[action] != language:
        return (f"{action} speaks {installed[action]}, and this session speaks {language}: the voice "
                f"follows the language. Choose a {language} voice"
                + (f" ({', '.join(same)})" if same else "") + ".")
    st.set_override(pid, action, st.pill_choice(pid).get("language"))
    return f"This session now speaks with {action} ({installed[action]})."


@mcp.tool()
async def voice_session_voice(action: str = "status") -> str:
    """This chat's voice: each voice session has its own, of its language.

    Use when the user wants another voice for this chat, or asks which voice it has.

    Args:
        action: "status" (the voice, its language and the other free voices), "random"
            (another random voice of the language that no other session uses) or a voice id
            (it must be installed and speak the session's language).
    """
    try:
        return await asyncio.to_thread(_session_voice, action)
    except Exception as e:
        return f"The session voice could not be changed ({type(e).__name__}: {e})."
