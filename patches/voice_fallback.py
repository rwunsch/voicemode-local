"""An uninstalled voice is spoken with an installed voice of the same language, never a 500.

Why (Stephan, 2026-11-16): FELIX's chat asked for a voice that was not installed and its first
reply failed with HTTP 500. kokoro_onnx looks a voice up with voices[name], so the server
answered the KeyError as a bare 500 (kokoro-onnx-server.py now answers 404 "Voice 'x' not
found"); every local server rejected the voice and the turn was lost.

What: patch_voice_fallback.py wraps simple_tts_failover and simple_tts_synthesize with
with_fallback. When the request failed and EVERY local endpoint rejected the voice as unknown,
the local servers are asked which voices they have (GET /v1/audio/voices), and the request is
sent once more with, in this order:
  1. the first VOICEMODE_VOICES entry they have that speaks the requested voice's language,
  2. the first voice they have that speaks it,
  3. the first VOICEMODE_VOICES entry they have.
Only a voice a local server has is ever chosen, and only local servers are asked: OpenAI is
never the fallback (no silent cloud substitution). Any other failure, or nothing to fall back
to, returns today's result unchanged. A success records "Voice X is not installed here; spoke
with Y." in the converse call's notes (notes_scope), which converse adds to its result.

A local server that FAILED (FELIX review, 2026-12-15): Piper dead (connection refused), answering
5xx, or timing out for p_de_thorsten lost the turn, because only "unknown voice" fell back. Now
the request also falls back when every local endpoint tried either lacks the voice or failed as a
server (is_server_failure: connection error, timeout, 5xx), but ONLY to a voice of the
requested voice's language that a local server lists (choose_same_language; review ruling
2026-12-15: rule 3, another language, is for an uninstalled voice only). With no such voice the
failure stands, noted "Voice X failed; no other <language> voice is available here." When a
stand-in is spoken, the note says "Voice X failed; spoke with Y." (or "tried Y, which failed."
if it failed too). A server that is down lists nothing, so its voices are never chosen;
dm_martin is listed only where the German Kokoro model is installed, so it is chosen only where
it can speak. Where the stand-in request goes (review 2026-12-15): only to local servers, and not
to one that timed out or could not be reached this turn (restrict_endpoints, which the wrapped
_resolve_tts_endpoints applies for that request only). A server that timed out is still
generating the first request, and a second request would make it synthesise twice, which
patch_tts_no_double_synthesis.py exists to prevent; it is not asked for its voices either. A
server that answered 5xx stays allowed (its other voices may speak). Never the cloud, in either
path: with VOICEMODE_TTS_VOICE_SUBSTITUTION=true OpenAI would speak any voice. A reply in parts (tts_chunks) whose later part failed
after earlier ones played is not retried: the retry sends the whole text and would repeat them.
No stand-in once the user stopped, held or barged in (user_stopped, as tts_chunks._cut; checked
before the voice lists are fetched and again just before the stand-in is sent). A voice this turn already sent (the requested one, the resolved one the attempts name, the
resolver's stand-in) is never the stand-in, and a resolver stand-in that failed keeps its single
note "tried Y, which failed." (review 2026-12-15). Any other failure (a 401, a local playback failure
"TTS request failed", a cloud-only failure) keeps today's result.

voice-mode 9.x resolves the voice before any endpoint is tried and refuses a name no endpoint
claims (voice_profiles.Unresolvable), so with_fallback never sees those. resolution_fallback is
the same choice made at that point: patch_voice_fallback.py wraps resolve_voice so a refused
bare voice id that names its language (dm_martin, p_de_eva, bf_x) resolves to the installed
voice choose() picks, with the same note. A name that names no language (a typo like
xx_nonexistent), a path, a group walk or an index stays refused.

Stdlib only; copied into voice_mode (manifest "copy" step), loaded on its own by the tests.
"""
import asyncio
import contextlib
import contextvars
import json
import logging
import re
import urllib.request

try:
    from .voice_languages import language_from_id, voice_pairs
except ImportError:  # loaded on its own (tests): voice_languages.py is beside this file
    from voice_languages import language_from_id, voice_pairs

logger = logging.getLogger("voicemode")

VOICES_TIMEOUT_S = 2.0
NOTES = contextvars.ContextVar("vml_voice_fallback_notes", default=None)
# Notes of a stand-in chosen at resolution time, as (requested, used, note): they join NOTES
# only once a TTS request with that voice has succeeded, so "spoke with" is never said of
# speech that failed (Talos #2219 r2).
PENDING = contextvars.ContextVar("vml_voice_fallback_pending", default=None)

_SERVER_FAILURE = re.compile(
    r"connection\s+(?:error|refused|reset|aborted)|all connection attempts failed|server disconnected"
    r"|\btimed\s+out\b|\btimeout\b|error\s+code:\s*5\d\d\b", re.I)
_TIMEOUT = re.compile(r"\btimed\s+out\b|\btimeout\b", re.I)
_UNREACHABLE = re.compile(r"connection\s+(?:error|refused|reset|aborted)|all connection attempts failed"
                          r"|server disconnected", re.I)
# While a stand-in request is sent: the local base URLs it must not go to. None otherwise.
# restrict_endpoints reads it; patch_voice_fallback_route.py's wrapped _resolve_tts_endpoints calls that.
ROUTE = contextvars.ContextVar("vml_voice_fallback_route", default=None)
# A 404 whose error text is the status alone: openai 3.41.0 keeps the server's "Voice 'x' not
# found" in e.body only, not in str(e) (3.8.0 had both; FELIX's Windows runtime, 2026-12-28).
# tts_chunks may add its note about the part that failed.
_BARE_404 = re.compile(r"\s*error\s+code:\s*404\s*(?:\(part \d+ of \d+;[^)]*\)\s*)?", re.I)
_UNKNOWN = re.compile(r"voice\b.{0,80}?\bnot\s+found|unknown\s+voice|no\s+such\s+voice", re.I | re.S)


def is_bare_404(error):
    return isinstance(error, str) and _BARE_404.fullmatch(error) is not None


def is_unknown_voice_error(error, voice):
    """The error text says the server does not have the voice: "Voice 'x' not found" (our
    Kokoro server, Piper's HTML-escaped reply, Kokoro-FastAPI), "unknown voice", or the bare
    KeyError of a kokoro-onnx-server from before its 404 (a 500 whose error is 'voice'), or a
    404 with no body (with_fallback checks that against the servers' voice lists)."""
    if not isinstance(error, str) or not error:
        return False
    if _UNKNOWN.search(error) or is_bare_404(error):
        return True
    return bool(voice) and re.search(r"\b500\b", error) is not None and (
        f"\"'{voice}'\"" in error or f"'\\'{voice}\\''" in error or f"\"error\": \"'{voice}'\"" in error)


def is_server_failure(error):
    """The error text says the server failed, not the voice: no connection, a timeout, or a 5xx
    that is not an unknown voice."""
    if not isinstance(error, str) or not error or _UNKNOWN.search(error):
        return False
    return _SERVER_FAILURE.search(error) is not None


def _base(endpoint):
    return endpoint[:-len("/audio/speech")] if endpoint.endswith("/audio/speech") else endpoint


def unknown_everywhere(error_config, voice, is_local):
    """Every local endpoint that was tried rejected the voice as unknown (at least one was)."""
    if not isinstance(error_config, dict):
        return False
    attempts = [a for a in error_config.get("attempted_endpoints") or [] if isinstance(a, dict)]
    local = [a for a in attempts if is_local(_base(str(a.get("endpoint", ""))))]
    return bool(local) and all(is_unknown_voice_error(a.get("error"), voice) for a in local)


def local_failure(error_config, voice, is_local):
    """Why every local endpoint that was tried failed the voice: "unknown" (all lack it),
    "failed" (all lack it or failed as a server, one at least failed), or None (no local endpoint
    was tried, or one failed otherwise). Also the local base URLs the stand-in must avoid: those
    that timed out (still generating) or could not be reached."""
    if not isinstance(error_config, dict):
        return None, set()
    attempts = [a for a in error_config.get("attempted_endpoints") or [] if isinstance(a, dict)]
    local = [(_base(str(a.get("endpoint", ""))), a.get("error")) for a in attempts]
    local = [(base, error) for base, error in local if is_local(base)]
    if not local:
        return None, set()
    unknown = [is_unknown_voice_error(error, voice) for _, error in local]
    if all(unknown):
        return "unknown", set()
    if not all(u or is_server_failure(error) for u, (_, error) in zip(unknown, local)):
        return None, set()
    avoid = {base.rstrip("/") for base, error in local
             if isinstance(error, str) and (_TIMEOUT.search(error) or _UNREACHABLE.search(error))}
    return "failed", avoid


def restrict_endpoints(endpoints, is_local):
    """The endpoints a TTS request may try: all of them, except while with_fallback sends a
    stand-in, when only local ones that did not time out or refuse this turn (never the cloud:
    with VOICEMODE_TTS_VOICE_SUBSTITUTION on, OpenAI would speak any voice)."""
    avoid = ROUTE.get()
    if avoid is None:
        return endpoints
    return [e for e in endpoints or [] if isinstance(e, str) and is_local(e) and e.rstrip("/") not in avoid]


def _fetch_json(url):
    """The JSON a local server answers at url, without any proxy."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=VOICES_TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


def installed_voices(base_urls, is_local, fetch=None, skip=()):
    """[(voice id, language)] every local TTS server has, in endpoint order. A server that is
    down or answers oddly is skipped; a non-local endpoint, or one in skip, is never asked."""
    fetch = fetch or _fetch_json
    skip = {s.rstrip("/") for s in skip}
    pairs = []
    for base in base_urls or []:
        if not isinstance(base, str) or not is_local(base) or base.rstrip("/") in skip:
            continue
        try:
            found = voice_pairs(fetch(base.rstrip("/") + "/audio/voices"))
        except Exception as error:  # noqa: BLE001 - one server's trouble must not stop the rest
            logger.info(f"voice fallback: could not list the voices at {base}: {error}")
            continue
        pairs += [pair for pair in found if pair not in pairs]
    return pairs


def choose(voice, installed, configured):
    """The fallback for voice among the installed (voice, language) pairs, or None."""
    have = [v for v, _ in installed if v != voice]
    language = language_from_id(voice)
    if language:
        same = [v for v, lang in installed if lang == language and v != voice]
        for candidate in configured or []:
            if candidate in same:
                return candidate
        if same:
            return same[0]
    for candidate in configured or []:
        if candidate in have:
            return candidate
    return None


def choose_same_language(voice, installed, configured):
    """After a server failure: a voice of the requested voice's language only (a configured one
    first, then the listed order), or None. Never another language: German text read by an
    English voice, or the reverse, is not a stand-in (review ruling, 2026-12-15)."""
    language = language_from_id(voice)
    if not language:
        return None
    same = [v for v, lang in installed if lang == language and v != voice]
    for candidate in configured or []:
        if candidate in same:
            return candidate
    return same[0] if same else None


def note(requested, used):
    return f"Voice {requested} is not installed here; spoke with {used}."


def note_failed(requested, used):
    return f"Voice {requested} is not installed here; tried {used}, which failed."


def note_server(requested, used):
    """The voice's local server failed (down, 5xx, timeout) and another voice spoke."""
    return f"Voice {requested} failed; spoke with {used}."


def note_server_failed(requested, used):
    return f"Voice {requested} failed; tried {used}, which failed."


def note_server_none(requested):
    """The voice's server failed and no other voice of its language can speak here."""
    language = language_from_id(requested)
    which = f"no other {language} voice" if language else "no other voice of its language"
    return f"Voice {requested} failed; {which} is available here."


def _record(said):
    """Add said to the converse call's notes, once: the resolver runs several times a turn."""
    notes = NOTES.get()
    if notes is not None and said not in notes:
        notes.append(said)


def _record_pending(requested, used, said):
    """A stand-in chosen at resolution time: noted once a request with it has spoken."""
    pending = PENDING.get()
    if pending is not None and (requested, used, said) not in pending:
        pending.append((requested, used, said))


def _confirm_spoken(voice):
    """A TTS request with voice succeeded: the resolution notes about it are now true."""
    pending = PENDING.get()
    if not pending or not voice:
        return
    for item in list(pending):
        requested, used, said = item
        if voice in (requested, used):
            _record(said)


def _confirm_failed(voice):
    """A TTS request with voice failed: say which stand-in was tried, so "voice missing" can be
    told from "TTS down"."""
    pending = PENDING.get()
    if not pending or not voice:
        return
    for requested, used, _said in list(pending):
        if voice in (requested, used):
            _record(note_failed(requested, used))


def _resolution_pair(voice):
    """The (requested, stand-in) the resolver chose this turn that voice belongs to, or None."""
    for requested, used, _said in PENDING.get() or []:
        if voice in (requested, used):
            return requested, used
    return None


def tried_voices(voice, error_config):
    """The voices this turn already sent: the requested one, the voice each attempted endpoint was
    given (the resolved one), and the resolver's stand-in for it. None is a stand-in again."""
    tried = {voice}
    if isinstance(error_config, dict):
        tried |= {a.get("voice") for a in error_config.get("attempted_endpoints") or []
                  if isinstance(a, dict) and isinstance(a.get("voice"), str)}
    pair = _resolution_pair(voice)
    if pair:
        tried |= set(pair)
    return tried


def _control_state():
    """voice-mode's control state, or None outside a voice_mode package (unit tests)."""
    try:
        from .control_channel import get_control_state
    except ImportError:
        return None
    try:
        return get_control_state()
    except Exception:  # noqa: BLE001 - no control state: nothing to honour
        return None


def user_stopped(control) -> bool:
    """The user ended this speech: Stop or Voice off (is_stopped), barge-in or skip
    (is_skip_forward), a push-to-talk hold (is_holding). As tts_chunks._cut. A control state
    that cannot be read counts as not stopped."""
    if control is None:
        return False
    try:
        snap = control.snapshot()
        return bool(snap.is_stopped or snap.is_skip_forward or getattr(snap, "is_holding", False))
    except Exception:  # noqa: BLE001
        logger.debug("voice fallback: control state unreadable", exc_info=True)
        return False


@contextlib.contextmanager
def notes_scope():
    """Collects the notes of one converse call (tasks it starts share the list)."""
    notes = []
    token = NOTES.set(notes)
    pending_token = PENDING.set([])
    try:
        yield notes
    finally:
        PENDING.reset(pending_token)
        NOTES.reset(token)


def suffix(notes):
    return " | " + " ".join(notes) if notes else ""


async def with_fallback(call, text, voice, model, kwargs, *, base_urls, configured, is_local,
                        installed=None, fetch=None, control_state=None):
    """call(text, voice, model, **kwargs) -> a tuple whose first item is success and whose last
    is the config (the error config on failure). See the module docstring. installed (a
    callable giving the pairs) or fetch (installed_voices' fetch) replace the servers in tests;
    control_state replaces voice-mode's control state (looked up when not given)."""
    first = await call(text, voice, model, **kwargs)
    if first[0]:
        _confirm_spoken(voice)
    else:
        _confirm_failed(voice)
    if first[0] or not voice:
        return first
    if isinstance(first[-1], dict) and first[-1].get("parts_spoken"):
        # tts_chunks: a later part failed after earlier ones played. The retry would send the
        # whole text again and repeat what the user heard, so the failure stands.
        return first
    why, avoid = local_failure(first[-1], voice, is_local)
    if why is None:
        return first
    if user_stopped(control_state if control_state is not None else _control_state()):
        logger.info(f"voice fallback: voice {voice} failed, but the user stopped this speech; no stand-in")
        return first
    try:
        if installed is None:
            pairs = await asyncio.to_thread(installed_voices, base_urls, is_local, fetch, avoid)
        else:
            pairs = installed()
        if why == "unknown" and any(v == voice for v, _ in pairs) and any(
                is_bare_404(a.get("error")) for a in first[-1].get("attempted_endpoints") or []
                if isinstance(a, dict)):
            why = "failed"      # a server lists the voice: a bare 404 there is not "not installed"
        tried = tried_voices(voice, first[-1])
        pairs = [(v, lang) for v, lang in pairs if v not in tried]
        fallback = (choose if why == "unknown" else choose_same_language)(voice, pairs, configured)
    except Exception:  # noqa: BLE001 - the fallback must never make a failure worse
        logger.warning("voice fallback: could not choose a voice", exc_info=True)
        return first
    what = "is not installed here" if why == "unknown" else "failed"
    if not fallback:
        logger.warning(f"voice fallback: voice {voice} {what} and no installed voice can stand in")
        if why == "failed" and _resolution_pair(voice) is None:
            # (A resolver stand-in that failed is already noted "tried Y, which failed".)
            _record(note_server_none(voice))
        return first
    logger.warning(f"voice fallback: voice {voice} {what}; trying {fallback}")
    if user_stopped(control_state if control_state is not None else _control_state()):
        # The stop may have come while the voice lists were fetched (up to 2 s per server).
        logger.info(f"voice fallback: voice {voice} failed, the user stopped during the voice lists; no stand-in")
        return first
    route = ROUTE.set(frozenset(avoid))
    try:
        second = await call(text, fallback, model, **kwargs)
    finally:
        ROUTE.reset(route)
    if not second[0]:
        _record((note_failed if why == "unknown" else note_server_failed)(voice, fallback))
        return second
    said = (note if why == "unknown" else note_server)(voice, fallback)
    logger.warning(f"voice fallback: {said}")
    _record(said)
    config = second[-1]
    if isinstance(config, dict):
        config["requested_voice"] = voice
        config["voice_fallback_note"] = said
    return second


def resolution_fallback(voice, *, base_urls, configured, is_local, installed=None):
    """For a voice the resolver refused: the installed local voice to speak instead, or None.

    Only a bare voice id whose language its name tells (language_from_id) qualifies; choose()
    picks among the voices the local servers list (installed_voices, never a cloud endpoint).
    The note is held back until a TTS request with the stand-in succeeds (with_fallback), so a
    turn whose speech failed never says "spoke with".
    A voice a local server lists after all (the resolver's list was stale) is returned as
    itself, without a note. Records the note like with_fallback. Synchronous, as the resolver
    is. Never raises."""
    if not isinstance(voice, str) or not language_from_id(voice):
        return None
    if voice.startswith(("/", "./", "../", "~")) or "/" in voice or "[" in voice:
        return None
    try:
        pairs = installed() if installed is not None else installed_voices(base_urls, is_local)
        if any(v == voice for v, _ in pairs):
            # The resolver's voice list was stale (a listing that failed once) but a local
            # server lists the voice now: speak it as itself, no stand-in and no note.
            logger.info(f"voice fallback: voice {voice} is listed by a local server; speaking it as is")
            return voice
        fallback = choose(voice, pairs, configured)
    except Exception:  # noqa: BLE001 - the fallback must never make a refusal worse
        logger.warning("voice fallback: could not choose a voice", exc_info=True)
        return None
    if not fallback:
        logger.warning(f"voice fallback: voice {voice} is not installed and no installed voice can stand in")
        return None
    said = note(voice, fallback)
    logger.warning(f"voice fallback: chose {fallback} for {voice}; noted once it has spoken")
    _record_pending(voice, fallback, said)
    return fallback
