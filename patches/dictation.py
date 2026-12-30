"""The dictation turn: hold the shortcut, speak, let go; the words are typed at the cursor.

One `Dictation` object owns the turn. Everything it touches comes in as a parameter, so the
same class serves Windows now and the Mac later, and the tests drive it with fakes:

- ``mic()``: a context manager whose value is an iterable of int16 blocks. It must yield at
  least every 0.1 s while open (an empty block is fine), so a release is seen at once.
- ``recognise(audio) -> str``: the local speech server, or None when there is none.
- ``keyboard.held() -> bool`` (any modifier down) and ``keyboard.type(text)`` (writes the text:
  pastes or types; may return a dict of facts for the log, no words; an error it raises may
  carry ``problem``, a (log code, message) pair to show instead of "Not written"), optionally
  ``keyboard.cancel()`` (called at close: a paced typing stops at its next character) and
  ``keyboard.blocked() -> str`` (why nothing can be written, as a message, or ""; asked at the
  press and again before writing: on a Mac the missing Accessibility permission).
- ``voice_state() -> "free" | "listening" | "muted"``.
- ``show()``: called at each press, before anything else. Its errors are logged by name only.
- ``clock()``: monotonic seconds; ``sleep(s)``: the wait between polls.

``press()`` returns at once; the turn runs on its own thread. ``release()`` only signals.
A press while a turn listens or writes is ignored, and so is a release with no turn.

Nothing dictated is stored or logged: the log holds times, lengths, counts and result codes.

The helper: ``python -m voice_mode.dictation [--log FILE]``, on its own (dictation standalone
Task 6): on Windows ``voicemode_native.py dictate run`` starts it (the runtime's pythonw.exe, its
log in <root>\\run\\dictation.log), never the voice host, and it takes no lease itself.
``main()`` loads the platform's keys module (PLATFORM_KEYS: Windows and Mac) and, with
--log, writes the helper's log lines (no words) to that file. ``run()`` serves the status at
<base>/dictation.sock (``Endpoint``; read it with dictation_client.status), registers
VOICEMODE_DICTATE_KEY (default ctrl+alt+space, on a Mac ctrl+shift+space; an invalid one falls
back to the default and says why in the status message), writes by VOICEMODE_DICTATE_INSERT (paste, the default, or
type; ruling R-PASTE, Task 8b; an invalid one is paste and says why the same way) and runs the
shortcut loop until stopped. A shortcut Windows refuses leaves the helper up with status "problem", so the
Pill can say why; so does a shortcut that is also the push-to-talk key (VOICEMODE_PTT_KEY,
default ctrl+space; Task 7), which the helper then does not register at all. One helper per install: a second one that finds the endpoint answering exits.

The words show in the helper's own box (dictation standalone, Task 5): on Windows
dictation_box_windows.Box, a plain Win32 window that never takes the focus, fed
view(status) at each press and each status change. A press no longer starts the pill. On a Mac
dictation_box_macos.Box, an AppKit panel with the same interface (Task 11). There Carbon's
shortcut and AppKit both want the main thread, so run() gives it to them (keys.MAIN_THREAD) and
watches for the stop on another.

Voice in another home (dictation standalone, Task 2): with VOICEMODE_DICTATE_VOICE_HOME set (the
WSL voice's base folder, seen from Windows), the voice state and the talk key are also read
there, read only (dictation_voice_home).

The native speech server (Task 4): when no loopback server answers (pick() is None) and the
environment holds VOICEMODE_DICTATE_STT_COMMAND (voicemode_native.py sets it: `serve
--stt-only`, a lease for the install's whisper.cpp alone through vml_supervisor), the helper
starts that command at the press, on its own thread (NativeSpeech); recording does not wait. A
request waits up to NATIVE_WAIT_S for it. It is released (stdin closed: serve drops its lease)
after NATIVE_IDLE_S with no turn and when the helper stops; a helper that dies leaves serve's
stdin closed too, and a dead serve's lease is reaped by the supervisor. A start that fails is
"No local speech recognition", tried again at the next press. The command is read from the
environment only, never from a settings file. On a Mac the sign-in entry holds the command:
scripts/dictate_stt.py, which starts the engine `voicemode-switch ensure` would, for itself alone.
There voice mode's own whisper.cpp does not count as a server that answers (speech_probe).
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import ipaddress
import json
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path

import numpy as np

try:
    from .dictation_core import MAX_S, MIN_S, RATE, Preview, heard, typed
    from . import dictation_client
    from . import dictation_voice_home
    from .hotkeys import _q as quoted, choose, shown, talk_key
except ImportError:  # loaded on its own (tests, a script): the modules are beside this file
    from dictation_core import MAX_S, MIN_S, RATE, Preview, heard, typed
    import dictation_client
    import dictation_voice_home
    from hotkeys import _q as quoted, choose, shown, talk_key

log = logging.getLogger("voice_mode.dictation")

TAIL_S = 0.3              # keep recording this long after the release: the last word
KEYS_WAIT_S = 3.0         # wait this long for Ctrl, Alt, Shift or Win to be let go
CLEAR_S = 1.5             # the result stays in status this long, then status is idle again
LONG_CHARS = 40           # a message longer than this stays longer: message_s()
READ_S = 0.06             # per character of a long message (about 17 characters a second)
LONG_MAX_S = 8.0          # and never longer than this
FINAL_TIMEOUT_S = 60.0    # the final recognition gives up after this
PREVIEW_TIMEOUT_S = 10.0  # a live-words request gives up after this
POLL_S = 0.02             # how often waits look again
RELEASE_WAIT_S = 60.0     # after the 60 s limit, wait this long for the release before writing
MAX_SAMPLES = int(MAX_S * RATE)

VOICE_LISTENING = "Voice is listening"
MIC_PAUSED = "Microphone is paused"
NOTHING_HEARD = "Nothing heard"
KEYS_HELD = "Not written: let go of all keys"
NO_MIC = "No microphone"
STT_FAILED = "Speech recognition did not answer"
NO_LOCAL_STT = "No local speech recognition"
NOT_WRITTEN = "Not written"          # the system refused the typing (not named in the brief)
FAILED = "Dictation failed"          # an unexpected error (not named in the brief)

PROBE_BUDGET_S = 0.5      # all speech-server probes together; pick() returns within about this
PICK_KEEP_S = 30.0        # a picked speech server is trusted this long
NATIVE_WAIT_S = 20.0      # a request waits this long for the native speech server to start
NATIVE_IDLE_S = 600.0     # the native speech server is released after this long with no turn
NATIVE_START_LIMIT_S = 90.0   # serve_starter: no port line in this long = the start failed
NATIVE_STOP_WAIT_S = 15.0     # serve_starter: after stdin closes, serve gets this long to release
TURN_END_S = 1.0          # run(): a stop waits this long for a turn, so a paste restores the clipboard
IDLE_LOOK_S = 5.0         # run(): how often the native server's idle time is looked at
NATIVE_COMMAND_SETTING = "VOICEMODE_DICTATE_STT_COMMAND"


def message_s(message) -> float:
    """How long a finished turn's message stays: CLEAR_S, a long one by its length. Every message
    Windows has is short; the Mac's clipboard and permission messages are the long ones."""
    if len(message) <= LONG_CHARS:
        return CLEAR_S
    return min(len(message) * READ_S, LONG_MAX_S)


class _Recording:
    """The audio of one turn, in memory only, capped at MAX_S."""

    def __init__(self):
        self._parts = []
        self._n = 0
        self._peak = 0
        self._lock = threading.Lock()
        self.fresh = threading.Event()  # set when a block arrives: the live words look again

    def add(self, block) -> bool:
        """Add a block; True when the recording is full."""
        a = np.asarray(block, dtype=np.int16).reshape(-1)
        with self._lock:
            room = MAX_SAMPLES - self._n
            if len(a) > room:
                a = a[:room]
            if len(a):
                self._parts.append(a.copy())
                self._n += len(a)
                self._peak = max(self._peak, int(np.abs(a.astype(np.int32)).max()))
            full = self._n >= MAX_SAMPLES
        if len(a):
            self.fresh.set()
        return full

    def size(self):
        with self._lock:
            return self._n, self._peak

    def audio(self) -> np.ndarray:
        with self._lock:
            parts = list(self._parts)
        return np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)


class Dictation:
    def __init__(self, mic, recognise, keyboard, voice_state, show, clock=time.monotonic,
                 sleep=time.sleep, on_change=None):
        self._mic = mic
        self._recognise = recognise
        self._keyboard = keyboard
        self._voice_state = voice_state
        self._show = show
        self._clock = clock
        self._sleep = sleep
        self._on_change = on_change  # called with each new status, under the lock: keep it quick
        self._lock = threading.Lock()
        self._status = {"state": "idle", "text": "", "message": "", "seq": 0}
        self._turn = 0
        self._thread = None          # the last turn's
        self._active = False
        self._released = threading.Event()
        self._closed = threading.Event()

    # -- the public side ---------------------------------------------------------------------

    def press(self) -> None:
        with self._lock:
            if self._active or self._closed.is_set():
                log.debug("dictation: press ignored, a turn is running")
                return
            self._active = True
            self._turn += 1
            turn = self._turn
            self._released = released = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(turn, released),
                                            name="dictation-turn", daemon=True)
            self._thread.start()

    def release(self) -> None:
        with self._lock:
            if self._active:
                self._released.set()

    def status(self) -> dict:
        with self._lock:
            return dict(self._status)

    def close(self) -> None:
        """Stop waiting: a running turn ends at its next look, status clears are dropped; a
        typing in progress stops at its next character (keyboard.cancel, where there is one)."""
        self._closed.set()
        with self._lock:
            self._released.set()
        cancel = getattr(self._keyboard, "cancel", None)
        if cancel is not None:
            try:
                cancel()
            except Exception as exc:  # noqa: BLE001 - closing anyway
                log.warning("dictation: cancel_failed %s", type(exc).__name__)

    def join(self, timeout) -> bool:
        """After close(): wait up to `timeout` s for the last turn's thread; False when it still
        runs. A paste in progress puts the old clipboard back on that thread."""
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    # -- status ------------------------------------------------------------------------------

    def _change(self, **fields) -> None:
        """Lock held. Bump seq only when something changed."""
        new = dict(self._status, **fields)
        if new == self._status:
            return
        new["seq"] = self._status["seq"] + 1
        self._status = new
        if self._on_change is not None:
            try:
                self._on_change(dict(new))
            except Exception as exc:
                log.warning("dictation: status listener failed: %s", type(exc).__name__)

    def _set(self, turn, **fields) -> None:
        with self._lock:
            if turn == self._turn:
                self._change(**fields)

    def _live(self, turn, text) -> None:
        shown = typed(text).strip()
        with self._lock:
            if turn == self._turn and self._status["state"] == "listening":
                self._change(text=shown)

    def _finish(self, turn, state, text="", message="") -> None:
        with self._lock:
            if turn == self._turn:
                self._change(state=state, text=text, message=message)
                self._active = False

    # -- the turn ----------------------------------------------------------------------------

    def _run(self, turn, released) -> None:
        facts = {"result": "error"}
        try:
            self._turn_body(turn, released, facts)
        except Exception as exc:
            facts["error"] = type(exc).__name__
            self._finish(turn, "problem", message=FAILED)
        finally:
            with self._lock:
                if turn == self._turn:
                    self._active = False
            _log_turn(facts)
        self._clear_later(turn)

    def _problem(self, turn, facts, code, message) -> None:
        facts["result"] = code
        self._finish(turn, "problem", message=message)

    def _write_blocked(self, turn, facts) -> bool:
        """True, with the turn ended as a problem, when the keyboard says it cannot write."""
        blocked = getattr(self._keyboard, "blocked", None)
        message = blocked() if blocked is not None else ""
        if message:
            self._problem(turn, facts, "not_allowed", message)
        return bool(message)

    def _closed_end(self, turn, facts) -> None:
        """Shutting down: never type, no problem message."""
        facts["result"] = "closed"
        self._finish(turn, "idle")

    def _turn_body(self, turn, released, facts) -> None:
        clock = self._clock
        began = clock()
        try:
            self._show()
        except Exception as exc:
            log.warning("dictation: show failed: %s", type(exc).__name__)
        if self._recognise is None:
            return self._problem(turn, facts, "no_local_stt", NO_LOCAL_STT)
        try:
            voice = self._voice_state()
        except Exception as exc:  # cannot tell: dictation still works
            log.warning("dictation: voice state unknown: %s", type(exc).__name__)
            voice = "free"
        if voice == "listening":
            return self._problem(turn, facts, "voice_listening", VOICE_LISTENING)
        if voice == "muted":
            return self._problem(turn, facts, "mic_paused", MIC_PAUSED)
        if self._write_blocked(turn, facts):   # said before anything is spoken in vain
            return None
        prepare = getattr(self._recognise, "prepare", None)
        if prepare is not None:   # returns at once: the speech server is looked for on its own thread
            try:
                prepare()
            except Exception as exc:
                log.warning("dictation: prepare failed: %s", type(exc).__name__)
        self._set(turn, state="listening", text="", message="")

        rec = _Recording()
        stop = threading.Event()
        previews = {"count": 0, "took": []}
        try:
            with self._mic() as blocks:
                opened = clock()
                facts["mic_ready_s"] = opened - began
                threading.Thread(target=self._previews, args=(turn, rec, stop, released, previews),
                                 name="dictation-preview", daemon=True).start()
                released_at = None
                for block in blocks:
                    full = rec.add(block)
                    now = clock()
                    if full or now - opened >= MAX_S:
                        facts["limit"] = True
                        break
                    if released_at is None and released.is_set():
                        released_at = now
                        self._set(turn, state="writing")
                    if released_at is not None and now - released_at >= TAIL_S:
                        break
        except Exception as exc:
            facts["error"] = type(exc).__name__
            return self._problem(turn, facts, "no_mic", NO_MIC)
        finally:
            stop.set()
            rec.fresh.set()
        if self._closed.is_set():
            return self._closed_end(turn, facts)
        self._set(turn, state="writing")
        written_from = clock()
        audio = rec.audio()
        facts["spoke_s"] = len(audio) / RATE
        facts["previews"] = previews["count"]
        if previews["took"]:
            facts["preview_median_s"] = sorted(previews["took"])[len(previews["took"]) // 2]
        if not heard(audio):
            # Not one sample above zero: a Mac gives that when the microphone is not allowed.
            silent = getattr(self._keyboard, "mic_silent", None)
            if silent is not None and len(audio) >= int(MIN_S * RATE) and not audio.any():
                return self._problem(turn, facts, "mic_silent", silent())
            return self._problem(turn, facts, "nothing_heard", NOTHING_HEARD)

        ok, text = self._ask(audio, FINAL_TIMEOUT_S)
        facts["recognise_s"] = clock() - written_from
        if not ok and text == "closed":
            return self._closed_end(turn, facts)
        if not ok and text == NoLocalSpeech.__name__:
            facts["error"] = text
            return self._problem(turn, facts, "no_local_stt", NO_LOCAL_STT)
        if not ok:
            facts["error"] = text
            return self._problem(turn, facts, "stt_failed", STT_FAILED)
        out = typed(text)
        facts["chars"] = len(out)
        if not out:
            return self._problem(turn, facts, "nothing_heard", NOTHING_HEARD)

        if facts.get("limit"):
            # The 60 s ran out while the shortcut is still held: wait for the release first,
            # or the modifier wait below would almost always end in "let go of all keys".
            deadline = clock() + RELEASE_WAIT_S
            while not released.is_set() and clock() < deadline:
                self._sleep(POLL_S)
            if self._closed.is_set():
                return self._closed_end(turn, facts)
        deadline = clock() + KEYS_WAIT_S
        while self._keyboard.held():  # typing with Ctrl or Alt down would be a shortcut
            if self._closed.is_set():
                return self._closed_end(turn, facts)
            if clock() >= deadline:
                return self._problem(turn, facts, "keys_held", KEYS_HELD)
            self._sleep(POLL_S)
        if self._closed.is_set():  # shutdown landed after recognition: never type
            return self._closed_end(turn, facts)
        if self._write_blocked(turn, facts):
            return None
        try:
            outcome = self._keyboard.type(out)
        except Exception as exc:
            _insert_facts(facts, getattr(exc, "facts", None))
            problem = getattr(exc, "problem", None)
            if problem is not None:
                return self._problem(turn, facts, *problem)
            facts["error"] = type(exc).__name__
            return self._problem(turn, facts, "type_failed", NOT_WRITTEN)
        _insert_facts(facts, outcome)
        if isinstance(outcome, dict) and outcome.get("stopped"):  # a close cut the typing short
            return self._closed_end(turn, facts)
        facts["result"] = "typed"
        facts["written_after_s"] = clock() - written_from
        self._finish(turn, "done", text=out.rstrip(" "))

    def _previews(self, turn, rec, stop, released, previews) -> None:
        """Live words: the recording so far, again and again, one request at a time.

        None starts after the release: its answer would be dropped. The audio is taken before
        the release is checked, so a request never holds the tail after the release.
        """
        try:
            self._preview_loop(turn, rec, stop, released, previews)
        except Exception as exc:
            # An uncaught thread error would print its message (maybe dictated words) to
            # stderr, which is the helper's log file. Live words stop; the turn goes on.
            log.warning("dictation: live words stopped: %s", type(exc).__name__)

    def _preview_loop(self, turn, rec, stop, released, previews) -> None:
        pv = Preview()
        # The recogniser's own live-words call (recogniser().live_words): it never waits for a
        # native speech server that is still starting.
        ask = getattr(self._recognise, "live_words", None)
        ask = ask if callable(ask) else None
        while not stop.is_set():
            rec.fresh.wait(0.1)
            rec.fresh.clear()
            if stop.is_set():
                return
            samples, peak = rec.size()
            if not pv.due(samples, peak, busy=False):
                continue
            audio = rec.audio()
            if released.is_set():
                return
            began = self._clock()
            ok, text = self._ask(audio, PREVIEW_TIMEOUT_S, ask)
            if not ok and text == NativeStarting.__name__:
                continue                  # skipped: the final request waits for the start
            took = self._clock() - began
            pv.took(took if ok else max(took, PREVIEW_TIMEOUT_S))
            previews["count"] += 1
            previews["took"].append(took)
            if ok:
                self._live(turn, text)

    def _ask(self, audio, limit, fn=None):
        """(True, text) or (False, error name, "timeout" or "closed"); gives up after `limit`
        seconds of the clock, or at once on close().

        The request runs on its own thread, so a server that hangs cannot hold the turn; its
        late answer is dropped.
        """
        deadline = self._clock() + limit
        box = {}
        done = threading.Event()

        def call():
            try:
                result = (fn or self._recognise)(audio)
                box["text"] = result if isinstance(result, str) else ""
            except Exception as exc:
                box["error"] = type(exc).__name__
            finally:
                done.set()
        threading.Thread(target=call, name="dictation-recognise", daemon=True).start()
        while not done.wait(POLL_S):
            if self._closed.is_set():
                return False, "closed"
            if self._clock() >= deadline:
                return False, "timeout"
        if "text" in box:
            return True, box["text"]
        return False, box.get("error", "error")

    def _clear_later(self, turn) -> None:
        """The result and any problem message go after message_s(); a new turn keeps its own."""
        deadline = self._clock() + message_s(self.status()["message"])
        while self._clock() < deadline:
            if self._closed.is_set():
                return
            with self._lock:
                if turn != self._turn:
                    return
            self._sleep(POLL_S)
        with self._lock:
            if turn == self._turn and not self._active:
                self._change(state="idle", text="", message="")


INSERT_FACTS = {"insert": str, "restored": str, "lost_formats": int, "saved_bytes": int,
                "save_s": float}


def _insert_facts(facts, outcome) -> None:
    """The keyboard's facts for the log, only the known keys and kinds (never words)."""
    if not isinstance(outcome, dict):
        return
    for key, kind in INSERT_FACTS.items():
        value = outcome.get(key)
        if isinstance(value, kind) and not isinstance(value, bool) and value != "":
            facts[key] = value


def _log_turn(facts) -> None:
    """One line per turn: result code, times, lengths and counts. Never text."""
    parts = [f"result={facts.get('result')}"]
    for key in ("mic_ready_s", "spoke_s", "previews", "preview_median_s", "recognise_s",
                "written_after_s", "chars", "limit", "insert", "restored", "lost_formats",
                "saved_bytes", "save_s", "error"):
        if key in facts:
            value = facts[key]
            parts.append(f"{key}={value:.2f}" if isinstance(value, float) else f"{key}={value}")
    log.info("dictation turn: %s", " ".join(parts))


# -- the local speech server -------------------------------------------------------------------

def _loopback(url: str) -> bool:
    """http(s) to 127.0.0.0/8, ::1 or localhost only: not 0.0.0.0, not a LAN or WSL host address."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version == 4:
        return ip in ipaddress.ip_network("127.0.0.0/8")
    return ip == ipaddress.ip_address("::1")


def _st():
    """voice_pill_state: the settings reader and the voice server's status."""
    try:
        from . import voice_pill_state as st
    except ImportError:
        import voice_pill_state as st
    return st


def _key(url: str) -> str:
    return url.strip().rstrip("/").lower()


def candidates(setting, home=None) -> list:
    """Local speech servers to try, in order, duplicates and non-loopback entries dropped.

    `setting(name, default)` reads settings here. VOICEMODE_DICTATE_STT_URLS when set; else the
    loopback entries of VOICEMODE_STT_BASE_URLS here, then those in `home`'s voicemode.env (the
    voice home, read once, bounded: home_setting). Never a remote server, even if listed.
    """
    lists = [setting("VOICEMODE_DICTATE_STT_URLS", "") or ""]
    if not lists[0].strip():
        lists = [setting("VOICEMODE_STT_BASE_URLS", "") or ""]
        if home is not None:
            lists.append(dictation_voice_home.home_setting(home, "VOICEMODE_STT_BASE_URLS") or "")
    out, seen = [], set()
    for raw in lists:
        for entry in str(raw).split(","):
            entry = entry.strip().strip("\"'").strip()
            if entry and _loopback(entry) and _key(entry) not in seen:
                seen.add(_key(entry))
                out.append(entry)
    return out


def speech_url(home=None):
    """The first local speech server candidate, else None (not probed). Never a cloud server."""
    st = _st()
    got = candidates(lambda name, default=None: st.setting(name, default, home),
                     dictation_voice_home.voice_home(lambda n, d=None: st.setting(n, d, home)))
    return got[0] if got else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _health(url: str, timeout: float, size: int = 0):
    """The first `size` bytes of what GET <url without /v1>/health answers with 2xx, proxies off, no redirects;
    None for anything else. A 503 (the proxy's dead backend, a model still loading) is not alive."""
    base = url.strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(base.rstrip("/") + "/health", timeout=timeout) as r:
            return (r.read(size) if size else b"") if 200 <= r.status < 300 else None
    except Exception:  # noqa: BLE001 - refused, timed out, 4xx/5xx: not alive
        return None


def http_probe(url: str, timeout: float = PROBE_BUDGET_S) -> bool:
    """True when the server's /health answers 2xx."""
    return _health(url, timeout) is not None


def speech_probe(setting, mac=None):
    """probe(url) for pick(): may dictation use the server at `url`?

    Windows and Linux: http_probe. On a Mac (`mac`, by default this platform) voice mode runs
    whisper.cpp with --convert, which writes each request's audio into a file and leaves it there
    when ffmpeg fails. So only a server whose /health names the engine faster-whisper counts (it
    decodes in memory), or one the user listed in VOICEMODE_DICTATE_STT_URLS, whatever it is."""
    def probe(url) -> bool:
        if not (sys.platform == "darwin" if mac is None else mac):
            return http_probe(url)
        named = {"VOICEMODE_DICTATE_STT_URLS": setting("VOICEMODE_DICTATE_STT_URLS", "")}
        if _key(url) in {_key(u) for u in candidates(lambda name, default=None: named.get(name, default))}:
            return http_probe(url)
        try:
            answer = json.loads(_health(url, PROBE_BUDGET_S, 4096) or b"")
        except ValueError:
            return False
        return isinstance(answer, dict) and answer.get("engine") == "faster-whisper"
    return probe


_PICKED = {}   # the helper's kept pick: {"hit": (candidates, url, until)}, one atomic entry


def pick(candidates, probe, clock=time.monotonic, cache=None):
    """The first candidate (in order) whose probe(url) is true, else None.

    All probes run at once and share one PROBE_BUDGET_S, so pick returns within about 0.5 s
    however many candidates hang; a probe that raises or is late counts as dead. A pick is kept
    for PICK_KEEP_S (by `clock`) in `cache` (default: the helper's own); no answer is not kept.
    forget(cache) drops it.
    """
    cache = _PICKED if cache is None else cache
    key = tuple(candidates)
    hit = cache.get("hit")      # one read: another thread may forget() at any moment
    if hit is not None and hit[0] == key and clock() < hit[2]:
        return hit[1]
    cache.pop("hit", None)
    results = [None] * len(key)
    cond = threading.Condition()

    def run(i, url):
        try:
            ok = bool(probe(url))
        except Exception:  # noqa: BLE001
            ok = False
        with cond:
            results[i] = ok
            cond.notify_all()
    for i, url in enumerate(key):
        threading.Thread(target=run, args=(i, url), name="dictation-probe", daemon=True).start()
    deadline = time.monotonic() + PROBE_BUDGET_S
    found = None
    with cond:
        while True:
            for i, r in enumerate(results):     # first undecided candidate holds back later ones
                if r is None:
                    break
                if r:
                    found = key[i]
                    break
            else:
                found = None
                if all(r is not None for r in results):
                    break
            if found is not None:
                break
            left = deadline - time.monotonic()
            if left <= 0:
                break
            cond.wait(left)
        if found is None:       # out of time: the first one that did answer, in order
            found = next((key[i] for i, r in enumerate(results) if r), None)
    if found is not None:
        cache["hit"] = (key, found, clock() + PICK_KEEP_S)
    return found


def kept(cache=None, clock=time.monotonic):
    """The kept pick if it is still fresh, else None (no probing)."""
    hit = (_PICKED if cache is None else cache).get("hit")
    return hit[1] if hit is not None and clock() < hit[2] else None


def forget(cache=None) -> None:
    (_PICKED if cache is None else cache).pop("hit", None)


def _wav(audio) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(np.asarray(audio, dtype=np.int16).reshape(-1).tobytes())
    return buf.getvalue()


def http_recogniser(url: str, timeout: float = FINAL_TIMEOUT_S):
    """recognise(audio) -> str against an OpenAI-style server on this computer, proxies off."""
    if not _loopback(url):
        raise ValueError("speech server must be on this computer")
    base = url.strip().rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    endpoint = base + "/audio/transcriptions"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def recognise(audio) -> str:
        b = uuid.uuid4().hex
        head = (f'--{b}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\njson\r\n'
                f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
                f'Content-Type: audio/wav\r\n\r\n').encode()
        body = head + _wav(audio) + f"\r\n--{b}--\r\n".encode()
        req = urllib.request.Request(endpoint, body,
                                     {"Content-Type": f"multipart/form-data; boundary={b}"})
        with opener.open(req, timeout=timeout) as r:
            return " ".join(str(json.loads(r.read().decode("utf-8")).get("text", "")).split())
    return recognise



class NoLocalSpeech(ConnectionError):
    """The native speech server could not be started: the turn says NO_LOCAL_STT."""


class NativeStarting(ConnectionError):
    """A live-words request found the native speech server still starting: it is skipped, never
    waited for (only the final request waits, NativeSpeech.url)."""


class NativeSpeech:
    """The install's own speech server, started on demand and released when idle.

    ``start() -> url`` brings it up and blocks until it answers (or raises); ``stop()`` releases
    it. Both are called on threads of their own, never on the turn's, and never at once.
    ``press()`` marks a new press: a start that failed is tried again only then, not by every
    live-words request of the same press. ``url()`` starts it once if needed and waits up to
    ``wait_s``: the url, NoLocalSpeech when the start failed, TimeoutError while it still starts.
    ``lost(url)`` says a request could not reach it: released, failed, started again by the next press.
    ``idle_check()`` releases it after ``idle_s`` (by ``clock``) with no press or request.
    ``close()`` releases it for good (the helper ends); a start still running is released when
    it returns."""

    def __init__(self, start, stop, clock=time.monotonic, wait_s=NATIVE_WAIT_S, idle_s=NATIVE_IDLE_S):
        self._start, self._stop, self._clock = start, stop, clock
        self._wait_s, self._idle_s = wait_s, idle_s
        self._lock = threading.Lock()
        self._op = threading.Lock()   # a start and a stop never overlap
        self._state = "idle"          # idle | starting | ready | failed
        self._url = None
        self._ready = threading.Event()
        self._last = clock()
        self._retry = False
        self._closed = False

    def press(self) -> None:
        with self._lock:
            self._retry = True
            self._last = self._clock()

    def begin(self) -> None:
        """Start it unless it runs or starts; a failed one only after a press. Returns at once."""
        with self._lock:
            self._last = self._clock()
            retry, self._retry = self._retry, False
            if self._closed or self._state in ("starting", "ready") or (self._state == "failed" and not retry):
                return
            self._state = "starting"
            self._ready = threading.Event()
            ready = self._ready
        threading.Thread(target=self._run_start, args=(ready,), name="dictation-native-stt", daemon=True).start()

    def _run_start(self, ready) -> None:
        url = None
        with self._op:
            try:
                url = self._start()
            except Exception as exc:  # noqa: BLE001 - said by name; the turn says NO_LOCAL_STT
                log.warning("dictation: native_stt_failed %s", type(exc).__name__)
        with self._lock:
            late = self._closed and url is not None
            if late:
                self._state = "idle"
            elif url:
                self._state, self._url, self._last = "ready", url, self._clock()
                log.info("dictation: native_stt_ready")
            else:
                self._state = "failed"
            ready.set()
        if late:
            self._release()

    def url(self) -> str:
        self.begin()
        with self._lock:
            if self._closed:
                raise NoLocalSpeech("the helper is stopping")
            ready = self._ready
        if not ready.wait(self._wait_s):
            raise TimeoutError("the native speech server is still starting")
        with self._lock:
            if self._state == "ready":
                self._last = self._clock()
                return self._url
        raise NoLocalSpeech("the native speech server could not be started")

    def ready_url(self) -> str:
        """For live words: the url when it is ready, else NativeStarting at once (a start is
        begun as url() would, but never waited for); NoLocalSpeech when the start failed."""
        self.begin()
        with self._lock:
            if self._closed:
                raise NoLocalSpeech("the helper is stopping")
            if self._state == "ready":
                self._last = self._clock()
                return self._url
            if self._state == "failed":
                raise NoLocalSpeech("the native speech server could not be started")
        raise NativeStarting("the native speech server is still starting")

    def lost(self, url) -> bool:
        """A request to `url` could not connect. When that is the current server: it failed, the
        next press starts it again, and the old child is released on a thread of its own (a start
        waits for that). False, and nothing changes, for any other url."""
        with self._lock:
            if self._state != "ready" or url != self._url:
                return False
            self._state, self._url = "failed", None
        log.warning("dictation: native_stt_lost")
        threading.Thread(target=self._release, name="dictation-native-stop", daemon=True).start()
        return True

    def idle_check(self) -> bool:
        """Release it when nothing used it for idle_s; True when it was released now."""
        with self._lock:
            if self._state != "ready" or self._clock() - self._last < self._idle_s:
                return False
            self._state, self._url = "idle", None
        log.info("dictation: native_stt_idle_release")
        self._release()
        return True

    def close(self) -> None:
        with self._lock:
            self._closed = True
            was, self._state, self._url = self._state, "idle", None
        if was == "ready":
            self._release()

    def _release(self) -> None:
        with self._op:
            try:
                self._stop()
            except Exception as exc:  # noqa: BLE001 - said by name
                log.warning("dictation: native_stt_stop_failed %s", type(exc).__name__)


def _port_line(line):
    """The STT port from serve's JSON line, else None."""
    try:
        value = json.loads(line or "")
    except ValueError:
        return None
    port = value.get("stt") if isinstance(value, dict) else None
    if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535:
        return port
    return None


def _say_codes(stream) -> None:
    """serve's stderr into the log, its Result codes only ("voicemode-local: <code>: ..."); never
    a detail. Ends with the stream."""
    try:
        for line in stream:
            found = re.match(r"voicemode-local: ([a-z][a-z0-9_]*):", line)
            log.info("dictation: native_stt: %s", found.group(1) if found else "line")
    except (OSError, ValueError):
        pass


def serve_starter(command, timeout=NATIVE_START_LIMIT_S):
    """(start, stop) for NativeSpeech from `command` (voicemode_native.py serve --stt-only, which
    holds a lease for STT alone while its stdin is open and prints {"stt": port} once STT
    answers). start() runs it with no window and returns http://127.0.0.1:<port>/v1; no port
    line within `timeout` (or a bad one) kills it and raises RuntimeError("native_stt_failed").
    stop() closes its stdin, so it releases its lease, and kills it if it has not ended within
    NATIVE_STOP_WAIT_S. The command line holds no audio or words."""
    box = {}
    lock = threading.Lock()

    def end(wait_s) -> None:
        with lock:
            proc = box.pop("proc", None)
        if proc is None:
            return
        with contextlib.suppress(OSError, ValueError):
            proc.stdin.close()
        try:
            proc.wait(wait_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(NATIVE_STOP_WAIT_S)

    def start() -> str:
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        proc = subprocess.Popen(list(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                **options)
        with lock:
            box["proc"] = proc
        threading.Thread(target=_say_codes, args=(proc.stderr,), name="dictation-native-log",
                         daemon=True).start()
        lines = queue.Queue()
        threading.Thread(target=lambda: lines.put(proc.stdout.readline()), name="dictation-native-port",
                         daemon=True).start()
        try:
            line = lines.get(timeout=timeout)
        except queue.Empty:
            line = None
        port = _port_line(line)
        if port is None:
            end(0)
            why = "timeout" if line is None else f"exit={proc.poll()}"
            raise RuntimeError(f"native_stt_failed {why}")
        return f"http://127.0.0.1:{port}/v1"

    return start, lambda: end(NATIVE_STOP_WAIT_S)


def native_from_env(environ=None):
    """NativeSpeech over serve_starter(VOICEMODE_DICTATE_STT_COMMAND), a JSON list of words, from
    the environment only (a settings file must not name a program to run); else None."""
    raw = (os.environ if environ is None else environ).get(NATIVE_COMMAND_SETTING, "")
    try:
        command = json.loads(raw)
    except ValueError:
        return None
    if not (isinstance(command, list) and command and all(isinstance(w, str) and w for w in command)):
        return None
    start, stop = serve_starter(command)
    return NativeSpeech(start, stop)


def _unreachable(exc) -> bool:
    """The server is gone: the connection was refused or broke. Not a timeout or an HTTP error."""
    return isinstance(getattr(exc, "reason", exc), ConnectionError)


_NATIVE_FROM_ENV = object()


def recogniser(home=None, probe=None, cache=None, clock=time.monotonic, native=_NATIVE_FROM_ENV):
    """recognise(audio) against a local speech server that answers, or None when none is
    configured, no voice home is (R7) and there is no native server. `home`: the local settings
    folder (tests). `native`: a NativeSpeech, None for none; by default native_from_env().

    Each call uses the kept pick, else looks at the candidates again (at most every 30 s: the
    local settings, and the voice home's voicemode.env through its bounded reader, so a home
    that was unreachable at start is found later) and probes (see pick). None answering: the
    native server (NativeSpeech.url: NoLocalSpeech when it cannot be started), then used without
    probing for PICK_KEEP_S. A failed request forgets the pick and the native choice; one that
    cannot connect to the native server also ends that server (NativeSpeech.lost). No server
    answering and no native one raises ConnectionError: the turn says so.

    The callable also has prepare() (the press: probe and, if none answers, start the native
    server, on threads of their own; returns at once), idle_check() and close() (the native
    server's; nothing without one)."""
    st = _st()
    setting = lambda name, default=None: st.setting(name, default, home)  # noqa: E731
    voice_home = dictation_voice_home.voice_home(setting)
    probe = probe or speech_probe(setting)
    if native is _NATIVE_FROM_ENV:
        native = native_from_env()
    made = {}
    look = {"urls": candidates(setting, voice_home), "at": clock(), "native_until": None}
    if not look["urls"] and voice_home is None and native is None:
        return None

    def on_native() -> bool:
        until = look["native_until"]
        return native is not None and until is not None and clock() < until

    def find():
        """The kept pick, else a fresh pick; None when none answers (no native start here)."""
        url = kept(cache, clock)
        if url is None:
            if clock() - look["at"] >= PICK_KEEP_S:
                look["urls"], look["at"] = candidates(setting, voice_home), clock()
            url = pick(look["urls"], probe, clock, cache=cache)
        return url

    def ask(audio, wait) -> str:
        native_url = None if native is None else native.url if wait else native.ready_url
        url = kept(cache, clock)
        if url is None and on_native():
            url = native_url()
        elif url is None:
            url = find()
            if url is None and native is not None:
                url = native_url()
                look["native_until"] = clock() + PICK_KEEP_S
        if url is None:
            raise ConnectionError("no local speech server answered")
        if url not in made:
            made[url] = http_recogniser(url)
        try:
            return made[url](audio)
        except Exception as exc:
            forget(cache)
            look["native_until"] = None
            if native is not None and _unreachable(exc):
                native.lost(url)
            raise

    def recognise(audio) -> str:
        return ask(audio, True)

    def preview(audio) -> str:
        """Live words: as recognise, but a native server still starting is NativeStarting at once."""
        return ask(audio, False)

    def prepared() -> None:
        try:
            if kept(cache, clock) is not None:
                return
            if on_native() or find() is None and native is not None:
                native.begin()
        except Exception as exc:  # noqa: BLE001 - the request itself tries again
            log.warning("dictation: prepare_failed %s", type(exc).__name__)

    def prepare() -> None:
        if native is not None:
            native.press()
        threading.Thread(target=prepared, name="dictation-prepare", daemon=True).start()

    recognise.prepare = prepare
    recognise.live_words = preview
    recognise.idle_check = native.idle_check if native is not None else (lambda: False)
    recognise.close = native.close if native is not None else (lambda: None)
    return recognise


# -- the helper's parts (Task 5) ------------------------------------------------------------

DEFAULT_KEY = "ctrl+alt+space"
MAC_DEFAULT_KEY = "ctrl+shift+space"   # Ctrl+Option+Space is the Mac's push-to-talk key
KEY_SETTING = "VOICEMODE_DICTATE_KEY"
TALK_KEY_SETTING = "VOICEMODE_PTT_KEY"
TALK_MAC_SETTING = "VOICEMODE_PTT_MACOS_MODIFIERS"
TALK_ENABLED_SETTING = "VOICEMODE_PTT_ENABLED"
_OFF_WORDS = ("false", "0", "no", "off")
KEYS_STOPPED = "The shortcut stopped working"
VOICE_STATE_TIMEOUT_S = 0.3
TALK_RECHECK_S = 15.0      # a voice home's talk key missed at start (too slow) is read again this often
# The endpoint takes a stop request: Windows only, which has no signal for a process with no
# console. Without it `dictate off` could only kill, and a paste's old clipboard was lost.
STOP_BY_REQUEST = sys.platform == "win32"
KEYS_END_S = 2.0           # a stop waits this long for the key loop to let go of the shortcut
MAIN_STEP_S = 0.2          # a Mac's main thread looks at the stop this often
MIC_OPEN_TIMEOUT_S = 3.0
MIC_BLOCK_S = 0.05
MIC_POLL_S = 0.1
MIC_DEAD_S = 1.0           # this long with no audio at all: the microphone is gone
MIC_CLOSE_TIMEOUT_S = 1.0  # closing the stream gives up after this (a stop can hang)


INSERT_SETTING = "VOICEMODE_DICTATE_INSERT"
INSERT_METHODS = ("paste", "type")
DEFAULT_INSERT = "paste"


def choose_insert(text):
    """(method, problem) from VOICEMODE_DICTATE_INSERT: paste (the default, ruling R-PASTE) or
    type, any case, the quotes of a .env file dropped. Unset or empty: paste, no problem;
    anything else: paste, and problem says why (as choose_key does for the key)."""
    word = "" if text is None else str(text).strip().strip("\"'").strip()
    if not word:
        return DEFAULT_INSERT, ""
    if word.lower() in INSERT_METHODS:
        return word.lower(), ""
    return DEFAULT_INSERT, f"{INSERT_SETTING} '{quoted(word)}' is not paste or type; using {DEFAULT_INSERT}"


def choose_key(text):
    """(Hotkey, problem). An unset or empty setting is this platform's default with no problem; an
    invalid one is the default, and problem names the reason and the default (ruling R3)."""
    return choose(text, MAC_DEFAULT_KEY if sys.platform == "darwin" else DEFAULT_KEY)


def _keys_text(hk) -> str:
    """The shortcut as this platform names its keys: Ctrl+Alt+Space, on a Mac Ctrl+Option+Space."""
    return "+".join(shown(hk, mac=sys.platform == "darwin"))


def same_as_talk(hk, setting=None, homes=None, missed=None) -> str:
    """"" or why dictation must not take hk: push-to-talk (VOICEMODE_PTT_KEY, its default
    Ctrl+Space, on a Mac the old modifier setting) uses the same keys. One press would then
    talk and dictate at once. Not while VOICEMODE_PTT_ENABLED says off (false/0/no/off):
    then no listener takes the talk key. Unset counts as on, since the WSL relay listener
    runs from the Windows Startup folder whatever that setting says.

    Also VOICEMODE_PTT_KEY in each voice home's voicemode.env (`homes`; default: the
    VOICEMODE_DICTATE_VOICE_HOME setting), since the WSL relay listener reads it there. Read
    only, and a home that is missing or slow (dictation_voice_home.HOME_ENV_TIMEOUT_S) adds
    nothing; a slow one is appended to `missed` (a list) when given, to be read again later."""
    read = setting or _st().setting
    if (read(TALK_ENABLED_SETTING, None) or "").strip().strip("\"'").strip().lower() in _OFF_WORDS:
        return ""
    mac = sys.platform == "darwin"
    talks = [talk_key(read(TALK_KEY_SETTING, None), read(TALK_MAC_SETTING, None), mac=mac)[0]]
    if homes is None:
        home = dictation_voice_home.voice_home(read)
        homes = [home] if home is not None else []
    for home in homes:
        word, slow = dictation_voice_home.home_setting_read(home, TALK_KEY_SETTING)
        if slow and missed is not None:
            missed.append(home)
        if word and word.strip():
            talks.append(talk_key(word, None, mac=mac)[0])
    for talk in talks:
        if talk == hk:
            return (f"Dictation and push-to-talk both use {_keys_text(talk)}: "
                    f"set {KEY_SETTING} to other keys")
    return ""


def voice_state_reader(status=None, paused=None, timeout=VOICE_STATE_TIMEOUT_S, muted=None,
                       homes=None, now=time.time, heartbeat=None):
    """voice_state() for Dictation (ruling R1): "listening" while the voice server records (its
    control status says listening, or holding: the push-to-talk key is down), "muted" while the
    Pill's microphone is paused (Pause) or muted (Mute mic), else "free". A spoken reply does
    not block (spec).

    On a Mac also "listening" while this home's own pill/listening.json says so (`heartbeat`, by
    default dictation_voice_home.heartbeat on it): the voice there needs no control channel. Only
    that file: pause and mute are read as above.

    Bounded: a read that takes longer than `timeout` raises TimeoutError, which Dictation takes
    as free (ruling R8).

    Then each voice home in `homes` (default: the VOICEMODE_DICTATE_VOICE_HOME setting, read
    once here, not at each press), read only (dictation_voice_home.remote_state): the first
    that is not free wins. All of it within the one `timeout`: a home still reading then counts
    as free, and a home whose earlier read is still stuck is not read again (no thread pile-up).
    A local error or timeout is raised only when no home says listening or muted. Like a home,
    the local read is single-flight: while an earlier one is still stuck, none is started and
    the local state counts as timed out at once (no thread pile-up on repeated presses)."""
    if status is None:
        status = lambda: _st()._status(_st().control_socket_path())  # noqa: E731
    if paused is None:
        paused = lambda: _st().is_paused()  # noqa: E731
    if muted is None:
        muted = lambda: _st().mic_muted()  # noqa: E731

    if heartbeat is None:
        mac = sys.platform == "darwin"
        heartbeat = lambda: mac and dictation_voice_home.heartbeat(_st().default_base(), now())  # noqa: E731

    def work():
        if heartbeat():
            return "listening"
        s = status()
        s = s if isinstance(s, dict) else {}
        if s.get("listening") or s.get("holding"):
            return "listening"
        return "muted" if paused() or muted() else "free"

    if homes is None:
        home = dictation_voice_home.voice_home()
        homes = [home] if home is not None else []
    readers = [dictation_voice_home.HomeReader(h, now) for h in homes]
    local_busy = [None]   # the last local read's done event
    busy_lock = threading.Lock()

    def read():
        deadline = time.monotonic() + timeout
        box, done = {}, threading.Event()
        with busy_lock:
            stuck = local_busy[0] is not None and not local_busy[0].is_set()
            if not stuck:
                local_busy[0] = done

        def run_it():
            try:
                box["value"] = work()
            except Exception as exc:  # noqa: BLE001 - handed to the caller
                box["error"] = exc
            finally:
                done.set()
        if not stuck:
            try:
                threading.Thread(target=run_it, name="dictation-voice-state", daemon=True).start()
            except RuntimeError:
                done.set()
                box["error"] = TimeoutError("the voice state could not be read")
        pending = [r.start() for r in readers]
        if stuck:
            local = TimeoutError("an earlier voice state read is still stuck")
        elif not done.wait(timeout):
            local = TimeoutError("the voice state took too long")
        elif "error" in box:
            local = box["error"]
        elif box["value"] != "free":
            return box["value"]
        else:
            local = None
        for p in pending:
            if p is None:       # an earlier read of this home is still stuck: free
                continue
            home_done, home_box = p
            if home_done.wait(max(0.0, deadline - time.monotonic())) and \
                    home_box.get("value") in ("listening", "muted"):
                return home_box["value"]
        if local is not None:
            raise local
        return "free"
    return read


def sounddevice_mic(sd=None, open_timeout=MIC_OPEN_TIMEOUT_S):
    """mic() for Dictation (ruling R7): sounddevice's InputStream, 16 kHz mono int16. Opening
    gives up after open_timeout (TimeoutError; a stream that opens later is closed at once), so
    status never sticks at listening. The blocks come at least every 0.1 s, empty when the
    device sent nothing. An unplugged microphone often just stops the callback, with no error:
    the blocks raise OSError when the stream is no longer active or after MIC_DEAD_S with no
    audio, so the turn says "No microphone". Closing is bounded (_close_stream). Audio stays
    in memory."""

    @contextlib.contextmanager
    def mic():
        module = sd
        if module is None:
            import sounddevice as module  # noqa: N813 - loaded on first use only
        blocks_q = queue.Queue()

        def callback(indata, frames, when, status):
            blocks_q.put(np.asarray(indata, dtype=np.int16).reshape(-1).copy())

        lock, opened = threading.Lock(), threading.Event()
        state = {"stream": None, "error": None, "abandoned": False}

        def opener():
            stream = None
            try:
                stream = module.InputStream(samplerate=RATE, channels=1, dtype="int16",
                                            blocksize=int(RATE * MIC_BLOCK_S), callback=callback)
                stream.start()
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                state["error"] = exc
                _close_stream(stream)
                stream = None
            with lock:
                if state["abandoned"]:
                    _close_stream(stream)
                else:
                    state["stream"] = stream
                opened.set()

        threading.Thread(target=opener, name="dictation-mic-open", daemon=True).start()
        opened.wait(open_timeout)
        with lock:
            if not opened.is_set():
                state["abandoned"] = True
                raise TimeoutError("the microphone did not open")
        if state["error"] is not None:
            raise state["error"]
        stream = state["stream"]

        def blocks():
            last = time.monotonic()
            while True:
                try:
                    block = blocks_q.get(timeout=MIC_POLL_S)
                except queue.Empty:
                    if not getattr(stream, "active", True):
                        raise OSError("the microphone stream stopped") from None
                    if time.monotonic() - last >= MIC_DEAD_S:
                        raise OSError("the microphone sent nothing") from None
                    yield np.zeros(0, dtype=np.int16)
                else:
                    last = time.monotonic()
                    yield block
        try:
            yield blocks()
        finally:
            _close_stream(stream)
    return mic


def _close_stream(stream) -> None:
    """Stop and close the stream on its own thread, waiting at most MIC_CLOSE_TIMEOUT_S: after
    the device went away PortAudio's stop can hang, and the turn (and so the next press) must
    not wait for it. A stream left hanging is logged by name only."""
    if stream is None:
        return

    def work():
        for step in ("stop", "close"):
            try:
                getattr(stream, step)()
            except Exception:  # noqa: BLE001 - closing on the way out
                pass
    t = threading.Thread(target=work, name="dictation-mic-close", daemon=True)
    t.start()
    t.join(MIC_CLOSE_TIMEOUT_S)
    if t.is_alive():
        log.warning("dictation: mic_close_timeout")


Endpoint = dictation_client.Endpoint   # stdlib only, so it lives beside the client


class _View:
    """What the endpoint answers: the turn's status, the key in use, and why the shortcut
    cannot be had (state problem) or why the setting was not used (message while idle)."""

    def __init__(self, dictation, key, key_problem):
        self._dictation = dictation
        self._key = key
        self._key_problem = key_problem
        self._problem = ""

    def fail(self, message: str) -> None:
        self._problem = message

    def answer(self) -> dict:
        s = dict(self._dictation.status())
        s["key"] = self._key
        if self._problem:   # the helper's own: lasting, shown in the pill, never as a dictation
            s.update(state="problem", text="", message=self._problem, lasting=True)
        elif self._key_problem and s.get("state") == "idle" and not s.get("message"):
            s["message"] = self._key_problem
        return s


def _pill_autostart():
    """pill_autostart, beside this module (voice_mode) or in patches/."""
    try:
        from . import pill_autostart
    except ImportError:
        import pill_autostart
    return pill_autostart


def _box_module():
    """This platform's box module, beside this module (voice_mode) or in patches/."""
    name = "dictation_box_macos" if sys.platform == "darwin" else "dictation_box_windows"
    return importlib.import_module(f"{__package__}.{name}" if __package__ else name)


def _own_box():
    """The helper's own word box (dictation standalone, Tasks 5 and 11): a Box on Windows
    and on a Mac (there on the main thread only), else None. A box that cannot open is logged by
    its kind; dictation goes on without it."""
    if sys.platform not in ("win32", "darwin"):
        return None
    try:
        return _box_module().Box()
    except Exception as exc:  # noqa: BLE001 - the words are typed anyway
        log.warning("dictation: box_failed %s", type(exc).__name__)
        return None


def pill_shower(base):
    """Not used since dictation standalone Task 5 (the helper draws its own box; the pill's
    dictation view stays in the code, not wired). Was dictation's show() (Task 6): at each
    press, bring the pill window up for the words, on its own thread so the turn never waits
    for a window. A closed (quit) pill stays closed: the window
    then shows only the box. pill_autostart.start_for_dictation decides; a failure is logged by
    its kind only and dictation goes on without the pill."""
    pill = Path(base) / "pill"

    def start():
        try:
            result, _why = _pill_autostart().start_for_dictation(pill)
        except Exception as exc:  # noqa: BLE001 - the words are typed anyway
            log.warning("dictation: pill_start_failed %s", type(exc).__name__)
            return
        if result == "failed":
            log.warning("dictation: pill_start_failed")

    def show():
        threading.Thread(target=start, name="dictation-pill", daemon=True).start()
    return show


_DEFAULT = object()


def _keep_stepping(step, stop) -> None:
    """The Mac's main thread with no key loop to run: keep the window alive until `stop`."""
    while step is not None and not stop.is_set():
        try:
            step(MAIN_STEP_S)
        except Exception as exc:  # noqa: BLE001 - said by name; the status is still served
            log.warning("dictation: box_step_failed %s", type(exc).__name__)
            break
    while not stop.is_set():    # not stop.wait(): a signal handler sets stop on this very thread
        time.sleep(MAIN_STEP_S)


def run(keys, *, base=None, mic=None, recognise=_DEFAULT, voice_state=None, stop=None, ready=None,
        dictation=None, box=_DEFAULT) -> int:
    """The helper until `stop` is set. `keys` has dictation_windows' interface: register(hk) ->
    "" or the reason, loop(on_press, on_release) on the registering thread, stop(), Keyboard.
    With keys.MAIN_THREAD (a Mac) call run() on the main thread: the box is made, stepped and
    closed there, and register() and loop(..., step=box.step) run there; without a box the keys'
    own step is used. Else the keys have a thread of their own and this one watches for the stop.
    `box` has dictation_box_windows.Box's interface (update(view), close(), on a Mac also
    step(seconds)); by default the helper's own box on Windows and a Mac, none elsewhere. Each
    status change and each press update it with the box module's view(status); it is made once the
    endpoint is ours and closed when the helper stops. A `dictation` given here is not wired to
    the box.
    Returns 0, also when another helper already serves this install (it exits before
    registering anything); 1 when the endpoint cannot be created at all."""
    st = _st()
    base = Path(base) if base is not None else st.voicemode_base()
    if dictation_client.status(base):
        log.info("dictation: already_running, exiting")
        return 0
    hk, key_problem = choose_key(st.setting(KEY_SETTING, None))
    label = _keys_text(hk)
    if key_problem:
        log.warning("dictation: key_invalid, using %s", label)
    insert, insert_problem = choose_insert(st.setting(INSERT_SETTING, None))
    if insert_problem:
        log.warning("dictation: insert_invalid, using %s", insert)
    missed = []   # voice homes whose talk key was too slow to read now: read again later
    same_keys = same_as_talk(hk, st.setting, missed=missed)
    if recognise is _DEFAULT:
        recognise = recogniser()
    if recognise is None:
        log.warning("dictation: no_local_stt")
    boxes = []   # the box once made; on_change runs under the Dictation's lock: update is quick

    def to_box(status) -> None:
        if boxes:
            boxes[0].update(_box_module().view(status))

    made = []
    if dictation is None:

        def show() -> None:
            if made:
                to_box(made[0].status())
        dictation = Dictation(mic or sounddevice_mic(), recognise, keys.Keyboard(insert=insert),
                              voice_state or voice_state_reader(), show=show, on_change=to_box)
        made.append(dictation)
    view = _View(dictation, label, ". ".join(p for p in (key_problem, insert_problem) if p))
    stop = stop if stop is not None else threading.Event()
    endpoint = Endpoint(dictation_client.socket_path(base), view.answer, stop.set if STOP_BY_REQUEST else None)
    try:
        endpoint.start()
    except PermissionError:
        log.info("dictation: already_running (endpoint taken), exiting")
        return 0
    except OSError as exc:
        log.error("dictation: endpoint_failed %s", type(exc).__name__)
        return 1
    if box is _DEFAULT:   # a dictation given by the caller is not wired to a box
        box = _own_box() if made else None
    if box is not None:
        boxes.append(box)
    on_main = getattr(keys, "MAIN_THREAD", False)
    step = getattr(box, "step", None) if on_main else None
    idle_check = getattr(recognise, "idle_check", None)

    def idle_look():
        try:
            idle_check()
        except Exception as exc:  # noqa: BLE001 - said by name
            log.warning("dictation: idle_check_failed %s", type(exc).__name__)

    def key_thread():
        try:
            if same_keys:   # the shortcut is not taken at all: push-to-talk keeps its key
                view.fail(same_keys)
                log.warning("dictation: key_same_as_talk key=%s", label)
                return
            reason = keys.register(hk)
            if reason:
                view.fail(reason)
                log.warning("dictation: register_failed key=%s", label)
                return
            log.info("dictation: ready key=%s insert=%s", label, insert)
            looping.set()
            try:
                keys.loop(dictation.press, dictation.release, **({} if step is None else {"step": step}))
            finally:
                looping.clear()
            if not stop.is_set() and not clash:
                view.fail(KEYS_STOPPED)
                log.warning("dictation: loop_ended")
        except Exception as exc:  # noqa: BLE001 - said in status; the helper stays up
            view.fail(FAILED)
            log.error("dictation: keys_failed %s", type(exc).__name__)

    # A voice home's talk key missed at start (WSL slow): read again every TALK_RECHECK_S on
    # its own thread, never at a press, while the key loop runs, until it is read. Found to be the dictation key: the
    # shortcut is given up and the status says why, as at start.
    clash = []
    talk = {"homes": [] if same_keys else list(missed), "thread": None}
    looping = threading.Event()   # the key loop runs: only then is a late clash news

    def talk_look():
        still = []
        try:
            why = same_as_talk(hk, st.setting, homes=talk["homes"], missed=still)
        except Exception as exc:  # noqa: BLE001 - said by name; read again later
            log.warning("dictation: talk_key_read_failed %s", type(exc).__name__)
            return
        talk["homes"] = still
        if why and looping.is_set():
            clash.append(why)
            view.fail(why)
            log.warning("dictation: key_same_as_talk_late key=%s", label)
            try:
                keys.stop()
            except Exception as exc:  # noqa: BLE001 - the status says why already
                log.warning("dictation: keys_stop_failed %s", type(exc).__name__)
            dictation.close()      # a held shortcut gets no release now (as at a stop, R13)

    def supervise():
        """Until `stop`: the idle and talk key looks. Then no more dictation, and the key loop is
        told to end."""
        try:
            next_look = time.monotonic() + IDLE_LOOK_S
            next_talk = time.monotonic() + TALK_RECHECK_S
            while not stop.wait(0.1):
                if talk["homes"] and not clash and looping.is_set() and time.monotonic() >= next_talk and \
                        (talk["thread"] is None or not talk["thread"].is_alive()):
                    next_talk = time.monotonic() + TALK_RECHECK_S
                    talk["thread"] = threading.Thread(target=talk_look, name="dictation-talk-key", daemon=True)
                    talk["thread"].start()
                if idle_check is not None and time.monotonic() >= next_look:
                    next_look = time.monotonic() + IDLE_LOOK_S
                    # Its own thread: a release may take NATIVE_STOP_WAIT_S, and a stop must not wait.
                    threading.Thread(target=idle_look, name="dictation-idle", daemon=True).start()
        finally:
            dictation.close()          # ruling R13: a held shortcut gets no release on stop
            try:
                keys.stop()
            except Exception as exc:  # noqa: BLE001 - shutting down
                log.warning("dictation: keys_stop_failed %s", type(exc).__name__)

    def finish(keep_lock):
        """After the key loop: another helper may start once the endpoint's lock is free, and must
        then find the shortcut free too. A loop that does not end keeps the lock."""
        endpoint.close(keep_lock=keep_lock)
        if box is not None:
            try:
                box.close()
            except Exception as exc:  # noqa: BLE001 - shutting down
                log.warning("dictation: box_close_failed %s", type(exc).__name__)
        # A paste waits 0.3 s before it puts the old clipboard back: let that turn end.
        join = getattr(dictation, "join", None)
        if join is not None and not join(TURN_END_S):
            log.warning("dictation: turn_still_running")
        # Last: the release can wait NATIVE_STOP_WAIT_S twice; the shortcut and the endpoint
        # are free by then.
        close_speech = getattr(recognise, "close", None)
        if close_speech is not None:   # the native speech server's lease goes with the helper
            try:
                close_speech()
            except Exception as exc:  # noqa: BLE001 - shutting down
                log.warning("dictation: speech_close_failed %s", type(exc).__name__)
        log.info("dictation: stopped")

    # One loop per process (ruling R15): register() and loop() on one thread, a Mac's main one.
    if not on_main:
        thread = threading.Thread(target=key_thread, name="dictation-keys", daemon=True)
        thread.start()
        if ready is not None:
            ready()
        try:
            supervise()
        finally:
            thread.join(KEYS_END_S)
            finish(keep_lock=thread.is_alive())
        return 0

    failed = []

    def supervisor():
        try:
            supervise()
        except Exception as exc:  # noqa: BLE001 - raised below, on the main thread
            failed.append(exc)
        finally:
            stop.set()
    thread = threading.Thread(target=supervisor, name="dictation-supervise", daemon=True)
    try:
        thread.start()
        if ready is not None:
            ready()
        key_thread()                # register and loop, until keys.stop()
        _keep_stepping(step, stop)  # no shortcut to wait for: the window and the status stay
    finally:
        stop.set()
        if thread.is_alive():
            thread.join(KEYS_END_S)
        finish(keep_lock=False)     # the key loop ran on this thread, so it has ended
    if failed:
        raise failed[0]
    return 0


def install_stop_handlers(stop: threading.Event) -> None:
    """Ctrl-C, SIGTERM and (Windows) Ctrl-Break set `stop`, as voice_barge does. On Windows
    `dictate off` asks over the endpoint (STOP_BY_REQUEST) and only then uses TerminateProcess;
    Windows then frees the shortcut and the pipe itself."""
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, lambda *_: stop.set())
        except (ValueError, OSError):
            pass


# The keys module of each platform: register, loop, stop, Keyboard (dictation_windows' interface).
PLATFORM_KEYS = {"win32": "dictation_windows", "darwin": "dictation_macos"}
LOG_FORMAT = "%(asctime)s %(name)s %(levelname)s %(message)s"


def platform_keys(platform=None):
    """The keys module of `platform` (default: this one), beside this module (voice_mode) or in
    patches/; None where dictation does not run yet."""
    name = PLATFORM_KEYS.get(platform or sys.platform)
    if name is None:
        return None
    return importlib.import_module(f"{__package__}.{name}" if __package__ else name)


def _file_log(path):
    """A handler writing the helper's log lines (logger voice_mode.dictation: times, lengths,
    codes, never words) to `path`, its folder made; None when it cannot be opened."""
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    return handler


def main(argv=None) -> int:
    """`python -m voice_mode.dictation [--log FILE]`. With --log (dictate run gives
    <root>\\run\\dictation.log; pythonw has no stderr) the lines go to that file, else to stderr.
    On a Mac it exits 0 at once unless voicemode.env switches dictation on (VOICEMODE_DICTATE)."""
    parser = argparse.ArgumentParser(prog="python -m voice_mode.dictation",
                                     description="The dictation helper: hold the shortcut, speak, let go.")
    parser.add_argument("--log", help="write the helper's log lines (no words) to this file")
    args = parser.parse_args(argv)
    logger = logging.getLogger("voice_mode.dictation")
    handler = _file_log(args.log) if args.log else None
    level = logger.level
    if handler is not None:
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    else:
        logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    previous_hook = threading.excepthook

    def thread_crashed(hook_args):   # review M6: never the message, which could hold words
        log.error("dictation: thread_crashed %s", getattr(hook_args.exc_type, "__name__", "unknown"))
    threading.excepthook = thread_crashed
    try:
        # A Mac's LaunchAgent starts this module itself; on Windows `dictate run` looks first.
        if sys.platform == "darwin" and not _st().dictation_switched_on():
            log.info("dictation: switched_off, exiting")
            return 0
        keys = platform_keys()
        if keys is None:
            print("dictation: not supported here (Windows and Mac only)", file=sys.stderr)
            log.info("dictation: not_supported platform=%s", sys.platform)
            return 0
        log.info("dictation: starting pid=%d", os.getpid())
        stop = threading.Event()
        install_stop_handlers(stop)
        return run(keys, stop=stop)
    except Exception as exc:  # noqa: BLE001 - pythonw has no stderr: say it by type, then exit 1
        log.error("dictation: crashed %s", type(exc).__name__)
        return 1
    finally:
        threading.excepthook = previous_hook
        if handler is not None:
            logger.removeHandler(handler)
            logger.setLevel(level)
            handler.close()


if __name__ == "__main__":
    sys.exit(main())
