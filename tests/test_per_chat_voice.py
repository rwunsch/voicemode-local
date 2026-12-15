"""Per-chat voices and names, the backend (docs/voice-pill/per-chat-interface.md, 2026-11-29).

VOICEMODE_VOICE_PER_CHAT (default true): the first live session keeps the default voice (or the
pill's remembered last pick); every new session gets a random voice of its language that no
other live session uses, stored in its own override, and is asked once whether it suits. Each
session's name is spoken before its first spoken turn and whenever another session spoke last.

State goes to tmp_path only; the installed voices are a fixed table (st.VOICE_POOL), never a
real server; other live sessions are real sleeping child processes.
"""
import asyncio
import importlib.util
import os
import subprocess
import time
import sys
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, PATCHES / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


st = _load("voice_pill_state")

POOL = {"English": ["af_sky", "am_puck", "bf_emma"], "German": ["p_de_thorsten"],
        "Spanish": ["ef_dora", "em_alex"]}
ME = os.getpid()


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("VOICEMODE_PILL_VOICE_FOLLOWS_LANGUAGE", "VOICEMODE_PILL_REMEMBER_LAST",
                "VOICEMODE_TTS_VOICE", "VOICEMODE_BASE_DIR", "VOICEMODE_VOICE_BARGE",
                "VOICEMODE_PILL_LANGUAGES", "VOICEMODE_VOICE_PER_CHAT", "VOICEMODE_TTS_BASE_URLS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VOICEMODE_VOICES", "af_sky,am_puck")
    # _install_default() reads TTS_VOICES from an already imported voice_mode.config/converse; in
    # the full suite an earlier test may have imported them under the machine's real voicemode.env.
    for mod in ("voice_mode.config", "voice_mode.tools.converse"):
        monkeypatch.delitem(sys.modules, mod, raising=False)
    monkeypatch.setattr(st, "capture_backend", lambda: None)   # no barge note
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {k: list(v) for k, v in POOL.items()})
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    monkeypatch.setattr(st, "install_dirs", lambda: [], raising=False)   # no model folders: as before
    st._KEPT_NOTES.clear()
    return tmp_path / "pill"


@pytest.fixture
def others():
    """Start n sleeping processes: live pids another session can be registered under."""
    procs = []

    def start(n=1):
        new = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(n)]
        procs.extend(new)
        return [p.pid for p in new]
    yield start
    for p in procs:
        p.kill()
        p.wait()


def enter(pid, voice=None, base=None, label="demo"):
    return asyncio.run(st.enter(pid, label, voice, base=base))


# -- the setting ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [(None, True), ("true", True), ("", True), ("false", False),
                                      ("0", False), ("no", False), ("OFF", False), ('"off"', False)])
def test_voice_per_chat_setting(base, monkeypatch, raw, want):
    if raw is not None:
        monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", raw)
    assert st.voice_per_chat() is want


# -- assignment ----------------------------------------------------------------------------

def test_the_first_live_session_keeps_the_default(base):
    enter(ME, "af_sky", base)
    assert st.get_override(ME, base) == {}
    assert st.effective_voice(ME, None, base) is None          # upstream speaks its default


def test_the_first_live_session_keeps_the_remembered_last_pick(base):
    st.set_last_choice("bf_emma", "English", base)
    enter(ME, "af_sky", base)
    assert st.get_override(ME, base) == {}
    assert st.effective_voice(ME, None, base) == "bf_emma"


def test_a_new_session_gets_a_random_free_voice_of_its_language(base, others):
    enter(ME, "af_sky", base)                       # the first: af_sky
    (b,) = others(1)
    enter(b, "af_sky", base)
    got = st.get_override(b, base)["voice"]
    assert got in POOL["English"] and got != "af_sky"
    assert st.effective_voice(b, None, base) == got
    assert st.effective_voice(b, "af_sky", base) == got        # same language: replaced


def test_the_random_voice_excludes_every_voice_in_use(base, others):
    enter(ME, "af_sky", base)
    b, c = others(2)
    st.register_session(b, "b", "am_puck", base)    # live, speaking am_puck
    enter(c, "af_sky", base)
    assert st.get_override(c, base)["voice"] == "bf_emma"     # the only free one


def test_the_random_voice_is_not_always_the_same(base, others):
    seen = set()
    enter(ME, "af_sky", base)
    pids = others(12)
    for pid in pids:
        enter(pid, "af_sky", base)
        seen.add(st.get_override(pid, base)["voice"])
        st.unregister_session(pid, base)
        st.set_override(pid, None, None, base)
    assert seen == {"am_puck", "bf_emma"}


def test_a_session_keeps_its_voice_on_later_turns(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    first = st.get_override(b, base)["voice"]
    for _ in range(5):
        enter(b, None, base)
    assert st.get_override(b, base)["voice"] == first


def test_a_language_with_one_voice_gives_that_voice(base, others):
    enter(ME, "p_de_thorsten", base)
    (b,) = others(1)
    st.set_last_choice(None, "German", base)         # its language (an explicit voice is kept)
    enter(b, None, base)                             # German, but only one German voice here
    assert st.get_override(b, base)["voice"] == "p_de_thorsten"


def test_a_voice_the_user_chose_is_kept(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    st.register_session(b, "b", "af_sky", base)
    st.set_override(b, "af_sky", None, base)         # chosen in the pill before its first turn
    enter(b, None, base)
    assert st.get_override(b, base) == {"voice": "af_sky"}


def test_a_choice_after_the_random_one_wins_and_stays(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    st.set_override(b, "af_sky", None, base)         # the user picks in the pill
    enter(b, None, base)
    assert st.get_override(b, base) == {"voice": "af_sky"}


def test_per_chat_off_is_todays_behaviour(base, others, monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "false")
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    assert st.get_override(b, base) == {}
    assert st.effective_voice(b, None, base) is None


def test_the_voice_follows_the_sessions_language(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    st.set_last_choice(None, "Spanish", base)        # its first turn is Spanish
    enter(b, None, base)
    assert st.get_override(b, base)["voice"] in POOL["Spanish"]


def test_an_assigned_voice_never_replaces_a_voice_of_another_language(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    assert st.effective_voice(b, "em_alex", base) == "em_alex"  # Spanish text keeps its voice


def test_the_remembered_language_picks_the_pool(base, others):
    st.set_last_choice("em_alex", "Spanish", base)
    enter(ME, None, base)
    (b,) = others(1)
    enter(b, None, base)
    assert st.get_override(b, base) == {"voice": "ef_dora", "language": "Spanish"}


def test_no_installed_voice_of_the_language_assigns_nothing(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, "ff_siwis", base)                       # French: none installed
    assert st.get_override(b, base) == {}


def test_a_broken_pool_never_costs_the_turn(base, others, monkeypatch):
    def boom(home=None):
        raise OSError("server down")
    monkeypatch.setattr(st, "VOICE_POOL", boom)
    enter(ME, "af_sky", base)
    (b,) = others(1)
    assert enter(b, None, base) is None
    assert st.get_override(b, base) == {}


def test_the_default_pool_asks_only_local_servers(base, monkeypatch):
    monkeypatch.setattr(st, "VOICE_POOL", None)
    monkeypatch.setenv("VOICEMODE_TTS_BASE_URLS",
                       "http://127.0.0.1:8880/v1,https://api.openai.com/v1,http://localhost:8881/v1/")
    asked = []

    def fetch(url):
        asked.append(url)
        if "8880" in url:
            return {"voices": ["af_sky", "bf_emma", "ef_dora"]}
        return {"data": [{"id": "p_de_thorsten", "language_name": "German"}, {"id": "af_sky"}]}
    monkeypatch.setattr(st, "_fetch_voices", fetch)
    st._POOL_CACHE.clear()
    assert st.voice_pool() == {"English": ["af_sky", "bf_emma"], "Spanish": ["ef_dora"],
                               "German": ["p_de_thorsten"]}
    assert asked == ["http://127.0.0.1:8880/v1/audio/voices", "http://localhost:8881/v1/audio/voices"]
    st.voice_pool()
    assert len(asked) == 2                           # cached


# -- the one-time question -------------------------------------------------------------------

def test_a_random_voice_is_asked_about_once(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    voice = st.get_override(b, base)["voice"]
    first = st.result_note(b, base=base)
    assert first.count("voice_session_voice") == 1 and voice in first
    assert "random" in first
    enter(b, None, base)
    assert "voice_session_voice" not in st.result_note(b, base=base)


def test_no_question_for_a_language_with_one_voice(base, others):
    enter(ME, "p_de_thorsten", base)
    (b,) = others(1)
    st.set_last_choice(None, "German", base)
    enter(b, None, base)
    assert st.get_override(b, base)["voice"] == "p_de_thorsten"
    assert "voice_session_voice" not in st.result_note(b, base=base)


def test_no_question_for_the_first_session(base):
    enter(ME, "af_sky", base)
    assert "voice_session_voice" not in st.result_note(ME, base=base)


def test_no_question_when_per_chat_is_off(base, others, monkeypatch):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "off")
    assert "voice_session_voice" not in st.result_note(b, base=base)


def test_no_question_once_the_user_chose(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    st.set_override(b, "af_sky", None, base)
    assert "voice_session_voice" not in st.result_note(b, base=base)


def test_a_reused_pid_is_asked_again(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    st.result_note(b, base=base)
    st.unregister_session(b, base)                   # voice_stop, then a new start
    st.set_override(b, None, None, base)
    enter(b, None, base)
    assert "voice_session_voice" in st.result_note(b, base=base)


# -- the spoken name -----------------------------------------------------------------------

def test_the_name_is_spoken_on_the_first_turn(base):
    enter(ME, "af_sky", base, label="voicemode-local")
    assert st.name_prefix(ME, base) == "voicemode-local: "


def test_the_same_speaker_again_is_not_named(base):
    enter(ME, "af_sky", base, label="voicemode-local")
    st.mark_spoken(ME, base)
    assert st.name_prefix(ME, base) == ""
    st.mark_spoken(ME, base)
    assert st.name_prefix(ME, base) == ""


def test_the_name_is_spoken_again_after_another_session_spoke(base, others):
    enter(ME, "af_sky", base, label="voicemode-local")
    st.mark_spoken(ME, base)
    (b,) = others(1)
    enter(b, None, base, label="windows-port")
    assert st.name_prefix(b, base) == "windows-port: "
    st.mark_spoken(b, base)
    assert st.name_prefix(ME, base) == "voicemode-local: "
    assert st.name_prefix(b, base) == ""


def test_a_new_process_on_the_same_pid_is_named_again(base):
    enter(ME, "af_sky", base, label="demo")
    st.mark_spoken(ME, base)
    st._write_json(st._last_speaker_path(base), {"pid": ME, "start": "another process"})
    assert st.name_prefix(ME, base) == "demo: "


def test_no_name_when_per_chat_is_off(base, monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "no")
    enter(ME, "af_sky", base, label="demo")
    assert st.name_prefix(ME, base) == ""
    st.mark_spoken(ME, base)
    assert not st._last_speaker_path(base).exists()


def test_no_name_for_an_unregistered_session(base):
    assert st.name_prefix(ME, base) == ""


def test_the_name_follows_the_current_label(base):
    enter(ME, "af_sky", base, label="old")
    enter(ME, "af_sky", base, label="new name")
    assert st.name_prefix(ME, base) == "new name: "


def test_a_corrupt_last_speaker_file_names_the_session(base):
    enter(ME, "af_sky", base, label="demo")
    st._last_speaker_path(base).write_bytes(b"\xff{")
    assert st.name_prefix(ME, base) == "demo: "
    st.mark_spoken(ME, base)
    assert st.name_prefix(ME, base) == ""


# -- only voices that can speak here are picked (the pill's filter, 2026-11-29) ---------------

def _models(tmp_path, german):
    """An install folder with the English Kokoro model, and the German one when german."""
    d = tmp_path / "install"
    (d / "models" / "kokoro").mkdir(parents=True, exist_ok=True)
    (d / "models" / "kokoro" / "kokoro-v1.0.onnx").write_bytes(b"x")
    if german:
        (d / "models" / "kokoro-de-martin").mkdir(parents=True, exist_ok=True)
        for name in ("kokoro-martin.onnx", "voices-martin.npz"):
            (d / "models" / "kokoro-de-martin" / name).write_bytes(b"x")
    return [d]


def _candidates(monkeypatch):
    """Every list pick_voice chooses from, in order."""
    seen = []

    def choice(seq):
        seen.append(list(seq))
        return list(seq)[0]
    monkeypatch.setattr(st.random, "choice", choice)
    return seen


GERMAN_POOL = {"English": ["af_sky", "am_puck"], "German": ["dm_martin", "p_de_thorsten", "p_de_eva"],
               "Japanese": ["jf_alpha", "jm_kumo"]}


@pytest.fixture
def german_pool(base, monkeypatch):
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {k: list(v) for k, v in GERMAN_POOL.items()})
    monkeypatch.setenv("VOICEMODE_TTS_BASE_URLS", "http://127.0.0.1:8880/v1,http://127.0.0.1:8881/v1")
    return base


def test_no_german_model_no_dm_martin_for_a_new_session(german_pool, others, monkeypatch, tmp_path):
    monkeypatch.setattr(st, "install_dirs", lambda: _models(tmp_path, german=False), raising=False)
    seen = _candidates(monkeypatch)
    enter(ME, "af_sky", german_pool)
    (b,) = others(1)
    st.set_last_choice(None, "German", german_pool)  # German by its language: an explicit voice is kept
    enter(b, None, german_pool)
    assert seen and all("dm_martin" not in s for s in seen)
    assert st.get_override(b, german_pool)["voice"] in ("p_de_thorsten", "p_de_eva")


def test_with_the_german_model_dm_martin_can_be_picked(german_pool, others, monkeypatch, tmp_path):
    monkeypatch.setattr(st, "install_dirs", lambda: _models(tmp_path, german=True), raising=False)
    seen = _candidates(monkeypatch)
    enter(ME, "af_sky", german_pool)
    (b,) = others(1)
    st.set_last_choice(None, "German", german_pool)  # German by its language: an explicit voice is kept
    enter(b, None, german_pool)
    assert any("dm_martin" in s for s in seen)
    assert st.get_override(b, german_pool)["voice"] == "dm_martin"


def test_no_german_model_no_dm_martin_on_reroll(german_pool, others, monkeypatch, tmp_path):
    monkeypatch.setattr(st, "install_dirs", lambda: _models(tmp_path, german=False), raising=False)
    st.register_session(ME, "demo", "p_de_thorsten", german_pool)
    seen = _candidates(monkeypatch)
    assert st.reroll_voice(ME, german_pool) == "p_de_eva"
    assert all("dm_martin" not in s for s in seen)


def test_experimental_voices_are_not_assigned_unless_allowed(german_pool, others, monkeypatch):
    enter(ME, "af_sky", german_pool)
    (b,) = others(1)
    st.set_last_choice(None, "Japanese", german_pool)   # Japanese: hidden in the pill by default
    enter(b, None, german_pool)
    assert st.get_override(b, german_pool) == {}
    monkeypatch.setenv("VOICEMODE_PILL_LANGUAGES", "English,Japanese")    # naming it opts in
    (c,) = others(1)
    enter(c, None, german_pool)
    assert st.get_override(c, german_pool)["voice"] in ("jf_alpha", "jm_kumo")


def test_the_pool_listing_is_not_filtered(german_pool, monkeypatch, tmp_path):
    """voice_pool stays every installed voice (an explicit choice is checked against it);
    speakable_pool is what random picks draw from."""
    monkeypatch.setattr(st, "install_dirs", lambda: _models(tmp_path, german=False), raising=False)
    assert "dm_martin" in st.voice_pool()["German"]
    assert st.speakable_pool() == {"English": ["af_sky", "am_puck"], "German": ["p_de_thorsten", "p_de_eva"]}


# -- an explicit caller voice wins (owner decision, review 2026-11-29) -----------------------
# Sessions that pass a fixed voice per product (STACK af_heart, FORUM am_echo ...) keep it: no
# random voice is assigned over it, and no question is asked. A random voice is given only when
# the caller passed no voice, or just the install's default (converse passes TTS_VOICES[0] for
# none, so the two cannot be told apart and are treated alike).

def test_an_explicit_voice_is_kept_for_a_second_session(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, "bf_emma", base)                       # explicit, not the default (af_sky)
    assert st.get_override(b, base) == {}
    assert st.effective_voice(b, "bf_emma", base) == "bf_emma"
    assert "voice_session_voice" not in st.result_note(b, base=base)
    enter(b, "bf_emma", base)                       # later turns: still its own
    assert st.get_override(b, base) == {}


def test_an_explicit_voice_of_another_language_is_kept(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, "em_alex", base)
    assert st.get_override(b, base) == {}
    assert st.effective_voice(b, "em_alex", base) == "em_alex"


def test_no_voice_gives_a_random_one(base, others):
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, None, base)
    assert st.get_override(b, base)["voice"] in ("am_puck", "bf_emma")


def test_the_install_default_gives_a_random_one(base, others):
    assert st._install_default() == "af_sky"
    enter(ME, "af_sky", base)
    (b,) = others(1)
    enter(b, "af_sky", base)
    assert st.get_override(b, base)["voice"] in ("am_puck", "bf_emma")
    assert "voice_session_voice" in st.result_note(b, base=base)


def test_an_explicit_voice_is_not_counted_free_for_a_third(base, others):
    enter(ME, "af_sky", base)
    b, c = others(2)
    enter(b, "bf_emma", base)                       # explicit, registered with it
    enter(c, None, base)
    assert st.get_override(c, base)["voice"] == "am_puck"


# -- the pick lock covers registration (review, 2026-11-29) ----------------------------------
# voices_in_use saw only registered sessions, and a session registers after its voice is picked
# and the lock released: two sessions starting together could pick the same voice, or both find
# nobody else and both keep the default. A live session's override counts as in use, and enter
# decides "first", picks and registers under the one lock.

def test_an_assigned_voice_is_in_use_before_its_session_registers(base, others):
    st.register_session(ME, "a", "af_sky", base)
    same = 0
    for _ in range(20):
        b, c = others(2)
        vb, vc = st.assign_voice(b, "af_sky", base), st.assign_voice(c, "af_sky", base)
        same += vb == vc
        for pid in (b, c):                          # gone again: their voices free for the next
            st.set_override(pid, None, None, base)
    assert same == 0


# Talos on FELIX #2219: a chat given a random voice that later passes a voice of its own speaks
# its own (its own voice beats random, _choice), but voices_in_use still counted the random one:
# the voice it really speaks looked free, so the next new chat could be given the same.

@pytest.mark.parametrize("assigned", ["random", "kept"])
def test_a_superseded_override_does_not_hide_the_voice_a_chat_speaks(base, others, assigned):
    enter(ME, None, base)                           # first: the default af_sky
    a, c = others(2)
    if assigned == "random":
        enter(a, None, base)                        # second: a random free English voice
    else:
        enter(a, None, base)
        st.set_override(a, st.get_override(a, base)["voice"], None, base, assigned="kept")
    given = st.get_override(a, base)["voice"]
    own = next(v for v in POOL["English"] if v not in ("af_sky", given))
    enter(a, own, base)                             # later turns pass a voice of its own
    assert st._read_json(st._session_path(a, base))["voice"] == own   # and speak it
    in_use = st.voices_in_use(base)
    assert in_use.get(own) == a and given not in in_use
    enter(c, None, base)                            # a new chat: own is taken, given is free
    assert st.get_override(c, base)["voice"] == given


def test_a_user_pick_still_counts_over_a_chats_own_voice(base, others):
    """A voice picked in the pill for this chat beats even the voice it passes (precedence 1)."""
    enter(ME, None, base)
    a, = others(1)
    enter(a, "bf_emma", base)
    st.set_override(a, "am_puck", None, base)       # a user pick (Another voice, the pill)
    enter(a, "bf_emma", base)
    assert st.voices_in_use(base).get("am_puck") == a


def test_an_override_of_a_dead_process_is_not_in_use(base, others):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    st.set_override(p.pid, "am_puck", None, base, assigned="random")
    p.wait()
    assert "am_puck" not in st.voices_in_use(base)


# Talos on FELIX #2219: an override of an exited chat (voice_stop unregisters but keeps it; the
# chat then exits, so live_sessions never prunes it) was skipped but never removed, so every later
# pick probed it again: one ps spawn each on macOS, for ever more files.

def test_an_override_of_a_dead_process_is_removed_once_seen(base, monkeypatch):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    st.set_override(p.pid, "am_puck", None, base, assigned="random")
    p.wait()
    st.voices_in_use(base)
    assert not st._override_path(p.pid, base).exists()
    probed = []
    real = st.process_start
    monkeypatch.setattr(st, "process_start", lambda pid: probed.append(pid) or real(pid))
    st.voices_in_use(base)
    assert p.pid not in probed                      # not probed again


def test_an_override_is_kept_when_the_start_cannot_be_read_but_the_process_lives(base, others, monkeypatch):
    """ps (or OpenProcess) failing for a moment is not "gone": the user's choice must stay."""
    b, = others(1)
    st.set_override(b, "am_puck", None, base)
    monkeypatch.setattr(st, "process_start", lambda pid: None)
    st.voices_in_use(base)
    assert st._override_path(b, base).exists()


# Review minor 5 (2026-12-07): on Windows process_start and pid_exists both go through the same
# OpenProcess call and both read an exception from the transport as "gone", so one transient error
# deleted a live chat's saved choice. Only a positive "no such process" may remove it.

class _BrokenTransport:
    def __getattr__(self, name):
        def fail(*a, **k):
            raise OSError("OpenProcess failed for a moment")
        return fail


@pytest.mark.parametrize("transport", ["raises", "method_raises", "no_process_gone"])
def test_on_windows_an_error_from_the_transport_never_removes_an_override(base, monkeypatch, transport):
    st.set_override(424242, "am_puck", None, base)
    monkeypatch.setattr(st, "_on_windows", lambda: True)
    if transport == "raises":
        def broken():
            raise OSError("no kernel32")
        monkeypatch.setattr(st, "_control_transport", broken)
    elif transport == "method_raises":
        monkeypatch.setattr(st, "_control_transport", lambda: _BrokenTransport())
    else:   # an older installed transport: process_start_time None, process_alive False, no more
        class Old:
            def process_start_time(self, pid):
                return None

            def process_alive(self, pid):
                return False
        monkeypatch.setattr(st, "_control_transport", lambda: Old())
    st.voices_in_use(base)
    assert st._override_path(424242, base).exists()


def test_on_windows_an_override_is_removed_when_the_transport_says_the_process_is_gone(base, monkeypatch):
    class Gone:
        def process_start_time(self, pid):
            return None

        def process_alive(self, pid):
            return False

        def process_gone(self, pid):
            return pid == 424242
    st.set_override(424242, "am_puck", None, base)
    st.set_override(424243, "bf_emma", None, base)
    monkeypatch.setattr(st, "_on_windows", lambda: True)
    monkeypatch.setattr(st, "_control_transport", lambda: Gone())
    st.voices_in_use(base)
    assert not st._override_path(424242, base).exists()
    assert st._override_path(424243, base).exists()        # unknown: kept


def test_on_posix_an_error_that_is_not_no_such_process_keeps_the_override(base, monkeypatch):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    st.set_override(p.pid, "am_puck", None, base)
    p.wait()

    def kill(pid, sig):
        raise OSError("EINVAL for a moment")
    monkeypatch.setattr(st.os, "kill", kill)
    st.voices_in_use(base)
    assert st._override_path(p.pid, base).exists()


def test_two_sessions_starting_together_do_not_both_count_as_first(base, others, monkeypatch):
    import threading
    real = st.register_session

    def slow(*a, **kw):
        time.sleep(0.15)          # widen the window between "anyone here?" and registering
        return real(*a, **kw)
    monkeypatch.setattr(st, "register_session", slow)
    b, c = others(2)
    go = threading.Barrier(2)

    def start(pid):
        go.wait()
        enter(pid, None, base)
    ts = [threading.Thread(target=start, args=(pid,)) for pid in (b, c)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    voices = [st.get_override(p, base).get("voice") or st._install_default() for p in (b, c)]
    assert voices[0] != voices[1], voices
    assert sum(bool(st.get_override(p, base)) for p in (b, c)) == 1   # one first, one random


def test_a_one_turn_voice_of_another_language_leaves_the_users_pick_in_force(base):
    """Talos #2219 r2 (declined, pinned here): after a turn that spoke the caller's German voice
    over the user's English pick (precedence 1: the voice follows the language of the text, for
    that turn), session_voice still reports the English pick, because the next turn without a
    voice, or with an English one, speaks exactly that. Without a user pick (a random voice), the
    chat's own German voice is the session's, so it reports German."""
    enter(ME, None, base)
    st.set_override(ME, "am_puck", None, base)              # the user's pick for this chat
    enter(ME, "p_de_thorsten", base)
    assert st._read_json(st._session_path(ME, base))["voice"] == "p_de_thorsten"   # spoke German
    assert st.session_voice(ME, base) == ("am_puck", "English")
    assert st.effective_voice(ME, None, base) == "am_puck"
    assert st.effective_voice(ME, "af_sky", base) == "am_puck"
    st.set_override(ME, "bf_emma", None, base, assigned="random")
    enter(ME, "p_de_thorsten", base)
    assert st.session_voice(ME, base) == ("p_de_thorsten", "German")


# Talos #2219 r3: a chat with the user's English pick that passes a German voice speaks German
# that turn (precedence 1: the voice follows the language of the text), but voices_in_use
# counted only the English pick, so a new German chat could be given the same German voice.

def test_a_one_turn_voice_of_another_language_is_in_use_too(base, others, monkeypatch):
    pool = {**POOL, "German": ["p_de_thorsten", "p_de_eva"]}
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {k: list(v) for k, v in pool.items()})
    enter(ME, None, base)
    st.set_override(ME, "am_puck", None, base)              # the user's pick for this chat
    enter(ME, "p_de_thorsten", base)                        # spoken: German text, German voice
    assert st._read_json(st._session_path(ME, base))["voice"] == "p_de_thorsten"
    in_use = st.voices_in_use(base)
    assert in_use.get("am_puck") == ME and in_use.get("p_de_thorsten") == ME
    st.set_last_choice(None, "German", base)                # a new chat of German
    c, = others(1)
    enter(c, None, base)
    assert st.get_override(c, base)["voice"] == "p_de_eva"
    # the next turn speaks English again (no voice passed): only the pick is in use
    enter(ME, None, base)
    assert "p_de_thorsten" not in st.voices_in_use(base, exclude=c)


def test_a_voice_of_the_same_language_as_the_pick_is_not_held_as_well(base, others):
    """The last turn spoke a voice of the pick's language before the user picked: the next turn
    speaks the pick, so only the pick is in use (no stale reservation)."""
    enter(ME, None, base)
    a, = others(1)
    enter(a, "bf_emma", base)                               # its own English voice
    st.set_override(a, "am_puck", None, base)               # then the user's pick, not spoken yet
    in_use = st.voices_in_use(base)
    assert in_use.get("am_puck") == a and "bf_emma" not in in_use
