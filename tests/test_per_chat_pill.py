"""The pill backend's side of per-chat voices (docs/voice-pill/per-chat-interface.md).

Snapshot additions: sessions[i].voice / .language, floor.voice / .language, voice_per_chat,
voice_choices (ids of the floor's language with in_use_by). New command: random_voice.
"""
import importlib.util
import os
import subprocess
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
vp = _load("voice_pill")

VOICES = {"English": ["af_sky", "am_puck", "bf_emma"], "German": ["p_de_thorsten"]}
NO_CONCH = {"holder": None, "waiters": []}


def snap(sessions, overrides=None, last_floor=None, conch=NO_CONCH, **kw):
    return vp.build_snapshot({}, sessions, conch, last_floor=last_floor, overrides=overrides or {},
                             platform="linux", voices=VOICES, default_voice="af_sky", **kw)


def test_each_session_row_has_its_voice_and_language():
    sessions = [{"pid": 1, "label": "a", "voice": "af_sky"},
                {"pid": 2, "label": "b", "voice": "am_puck"},
                {"pid": 3, "label": "c", "voice": None}]
    s = snap(sessions, overrides={2: {"voice": "p_de_thorsten", "language": "German"}})
    rows = {r["pid"]: r for r in s["sessions"]}
    assert (rows[1]["voice"], rows[1]["language"]) == ("af_sky", "English")
    assert (rows[2]["voice"], rows[2]["language"]) == ("p_de_thorsten", "German")
    assert (rows[3]["voice"], rows[3]["language"]) == (None, None)


def test_the_floor_has_its_voice_and_language():
    sessions = [{"pid": 1, "label": "a", "voice": "af_sky"}, {"pid": 2, "label": "b", "voice": "bf_emma"}]
    s = snap(sessions, last_floor={"pid": 2, "label": "b"})
    assert s["floor"] == {"pid": 2, "label": "b", "voice": "bf_emma", "language": "English"}


def test_no_floor_stays_none():
    assert snap([])["floor"] is None


def test_voice_per_chat_is_in_the_snapshot():
    assert snap([])["voice_per_chat"] is True
    assert snap([], voice_per_chat=False)["voice_per_chat"] is False


def test_voice_choices_are_the_floors_language_with_who_uses_them():
    sessions = [{"pid": 1, "label": "a", "voice": "af_sky"}, {"pid": 2, "label": "b", "voice": "bf_emma"}]
    s = snap(sessions, last_floor={"pid": 1, "label": "a"})
    assert s["voice_choices"] == [{"id": "af_sky", "in_use_by": 1}, {"id": "am_puck", "in_use_by": None},
                                  {"id": "bf_emma", "in_use_by": 2}]


def test_voice_choices_follow_a_german_floor():
    sessions = [{"pid": 1, "label": "a", "voice": "af_sky"}]
    s = snap(sessions, last_floor={"pid": 1, "label": "a"},
             overrides={1: {"voice": "p_de_thorsten", "language": "German"}})
    assert s["voice_choices"] == [{"id": "p_de_thorsten", "in_use_by": 1}]


def test_existing_fields_keep_their_meaning():
    sessions = [{"pid": 1, "label": "a", "voice": "af_sky"}]
    s = snap(sessions, last_floor={"pid": 1, "label": "a"})
    assert (s["voice"], s["language"]) == ("af_sky", "English")
    assert {"pid", "label", "state", "position"} <= set(s["sessions"][0])


# -- gather and random_voice -------------------------------------------------------------------

PID = os.getpid()


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("VOICEMODE_PILL_REMEMBER_LAST", "VOICEMODE_TTS_VOICE", "VOICEMODE_BASE_DIR",
                "VOICEMODE_VOICE_PER_CHAT", "VOICEMODE_PILL_LANGUAGES"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VOICEMODE_VOICES", "af_sky")
    monkeypatch.setattr(st, "capture_backend", lambda: None)
    monkeypatch.setattr(vp, "_install_dirs", lambda: [])
    monkeypatch.setattr(vp, "BACKGROUND_REFRESH", False, raising=False)
    monkeypatch.setattr(vp, "voices_by_language", lambda home=None, wait=True: {k: list(v) for k, v in VOICES.items()})
    return vp.Context(base=tmp_path / "pill", home=tmp_path / "vm", sock=tmp_path / "no.sock", switch=None)


@pytest.fixture
def other():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield p.pid
    p.kill()
    p.wait()


def _floor(ctx, voice="af_sky"):
    st.register_session(PID, "felix", voice, ctx.base)
    st._write_json(ctx.base / "last_floor.json", {"pid": PID, "label": "felix"})


def test_gather_carries_the_setting(ctx, monkeypatch):
    _floor(ctx)
    assert vp.gather(ctx)["voice_per_chat"] is True
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "false")
    assert vp.gather(ctx)["voice_per_chat"] is False


def test_random_voice_gives_the_floor_a_free_voice(ctx, other):
    _floor(ctx)
    st.register_session(other, "b", "am_puck", ctx.base)
    vp.handle_command({"cmd": "random_voice"}, ctx)
    assert st.get_override(PID, ctx.base) == {"voice": "bf_emma"}
    s = vp.gather(ctx)
    assert s["floor"]["voice"] == "bf_emma"


def test_random_voice_keeps_the_language(ctx):
    _floor(ctx, "p_de_thorsten")
    st.set_override(PID, "p_de_thorsten", "German", ctx.base)
    vp.handle_command({"cmd": "random_voice"}, ctx)     # the only German voice: no-op
    assert st.get_override(PID, ctx.base) == {"voice": "p_de_thorsten", "language": "German"}


def test_random_voice_without_a_free_one_is_a_no_op(ctx, other, monkeypatch):
    monkeypatch.setattr(vp, "voices_by_language", lambda home=None, wait=True: {"English": ["af_sky", "am_puck"]})
    _floor(ctx)
    st.register_session(other, "b", "bf_emma", ctx.base)
    st.set_override(other, "am_puck", None, ctx.base)   # its override, not its last turn, is in use
    vp.handle_command({"cmd": "random_voice"}, ctx)
    assert st.get_override(PID, ctx.base) == {}


def test_random_voice_without_a_floor_is_a_no_op(ctx):
    vp.handle_command({"cmd": "random_voice"}, ctx)
    assert not (ctx.base / f"override-{PID}.json").exists()


def test_random_voice_does_not_ask_the_question(ctx):
    _floor(ctx)
    vp.handle_command({"cmd": "random_voice"}, ctx)
    assert "voice_session_voice" not in st.result_note(PID, base=ctx.base)


def test_the_voice_commands_are_unchanged(ctx):
    _floor(ctx)
    vp.handle_command({"cmd": "set_voice", "voice": "am_puck"}, ctx)
    assert st.get_override(PID, ctx.base) == {"voice": "am_puck"}


def test_the_contract_doc_names_only_commands_the_backend_handles():
    """docs/voice-pill/per-chat-interface.md once said {"cmd": "voice"} / {"cmd": "language"};
    the backend's commands are set_voice / set_language."""
    import re
    doc = (PATCHES.parent / "docs" / "voice-pill" / "per-chat-interface.md").read_text(encoding="utf-8")
    named = set(re.findall(r'\{"cmd":\s*"([a-z_]+)"', doc))
    src = (PATCHES / "voice_pill.py").read_text(encoding="utf-8")
    handled = set(re.findall(r'cmd == "([a-z_]+)"', src))
    for group in re.findall(r'cmd in \(([^)]*)\)', src):
        handled |= set(re.findall(r'"([a-z_]+)"', group))
    assert {"set_voice", "set_language", "random_voice"} <= named
    assert named <= handled, named - handled


def test_random_voice_in_the_pill_uses_the_pills_filter(ctx, other, monkeypatch, tmp_path):
    """The pill's Another voice draws from voices_by_language, the pill's own filter: no
    dm_martin without the German Kokoro model, and dm_martin once it is installed."""
    monkeypatch.undo()   # back to the real voices_by_language; set up again what is needed
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("VOICEMODE_PILL_REMEMBER_LAST", "VOICEMODE_TTS_VOICE", "VOICEMODE_BASE_DIR",
                "VOICEMODE_VOICE_PER_CHAT", "VOICEMODE_PILL_LANGUAGES"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VOICEMODE_VOICES", "af_sky")
    raw = "http://127.0.0.1:8880/v1,http://127.0.0.1:8881/v1"
    monkeypatch.setenv("VOICEMODE_TTS_BASE_URLS", raw)
    monkeypatch.setattr(st, "capture_backend", lambda: None)
    monkeypatch.setattr(vp, "BACKGROUND_REFRESH", False, raising=False)
    monkeypatch.setitem(vp._VOICES_CACHE, raw, (vp._clock(), ({"German": ["dm_martin", "p_de_thorsten"]}, set())))
    d = tmp_path / "install"
    (d / "models" / "kokoro").mkdir(parents=True)
    (d / "models" / "kokoro" / "kokoro-v1.0.onnx").write_bytes(b"x")
    monkeypatch.setattr(vp, "_install_dirs", lambda: [d])
    st.register_session(PID, "felix", "p_de_thorsten", ctx.base)
    st._write_json(ctx.base / "last_floor.json", {"pid": PID, "label": "felix"})
    st.set_override(PID, "p_de_thorsten", "German", ctx.base)
    vp.handle_command({"cmd": "random_voice"}, ctx)            # no other German voice can speak
    assert st.get_override(PID, ctx.base)["voice"] == "p_de_thorsten"
    assert [c["id"] for c in vp.gather(ctx)["voice_choices"]] == ["p_de_thorsten"]
    (d / "models" / "kokoro-de-martin").mkdir(parents=True)
    for name in ("kokoro-martin.onnx", "voices-martin.npz"):
        (d / "models" / "kokoro-de-martin" / name).write_bytes(b"x")
    vp.handle_command({"cmd": "random_voice"}, ctx)
    assert st.get_override(PID, ctx.base)["voice"] == "dm_martin"


# -- a pick for one chat changes only that chat (review, 2026-11-29) ----------------------------
# _set_override also writes the machine's last choice, and a session without an override of its
# own follows the last choice: a pick made for B moved A's voice. Per chat, the live sessions
# without an override are now kept on the voice they speak before the last choice is written.

def test_a_pick_for_one_chat_leaves_another_chats_voice(ctx, other):
    st.register_session(other, "a", "af_sky", ctx.base)        # A: no override, speaks af_sky
    _floor(ctx, "am_puck")
    st.set_override(PID, "am_puck", None, ctx.base, assigned="random")   # B: its random voice
    vp.handle_command({"cmd": "set_voice", "voice": "bf_emma"}, ctx)
    assert st.effective_voice(PID, None, ctx.base) == "bf_emma"
    assert st.effective_voice(other, None, ctx.base) == "af_sky"
    assert st.effective_voice(other, "af_sky", ctx.base) == "af_sky"


def test_a_pinned_chat_keeps_the_old_remembered_choice(ctx, other):
    st.set_last_choice("am_puck", "English", ctx.base)         # A follows this now
    st.register_session(other, "a", "am_puck", ctx.base)
    _floor(ctx, "bf_emma")
    st.set_override(PID, "bf_emma", None, ctx.base, assigned="random")
    vp.handle_command({"cmd": "set_voice", "voice": "af_sky"}, ctx)
    assert st.effective_voice(other, None, ctx.base) == "am_puck"
    assert "Write your next messages in English." in st.language_note(other, ctx.base)


def test_after_a_pick_a_new_chat_still_starts_with_the_remembered_choice(ctx, other):
    """#1901 / FELIX-MAC 2026-11-18: the remembered choice serves a NEW chat's first turn."""
    st.register_session(other, "a", "af_sky", ctx.base)
    _floor(ctx, "am_puck")
    vp.handle_command({"cmd": "set_voice", "voice": "bf_emma"}, ctx)
    new = 999999                                               # not registered, no override
    assert st.pill_choice(new, ctx.base, ctx.home) == {"voice": "bf_emma"}


def test_per_chat_off_a_pick_still_moves_every_chat(ctx, other, monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "false")
    st.register_session(other, "a", "af_sky", ctx.base)
    _floor(ctx, "am_puck")
    vp.handle_command({"cmd": "set_voice", "voice": "bf_emma"}, ctx)
    assert st.get_override(other, ctx.base) == {}
    assert st.effective_voice(other, None, ctx.base) == "bf_emma"   # one voice for all, as before


# -- late voice / language commands must not hit the next session (review, 2026-11-29) ---------
# Both pages send the pid of the session the menu showed; the backend drops the command when the
# floor has moved to another session (as Stop and Done do). No pid (an older page): as before.

def test_set_voice_aimed_at_another_session_is_dropped(ctx, other):
    _floor(ctx)
    st.register_session(other, "b", "am_puck", ctx.base)
    vp.handle_command({"cmd": "set_voice", "voice": "bf_emma", "pid": other}, ctx)
    assert st.get_override(PID, ctx.base) == {}
    assert st.get_override(other, ctx.base) == {}
    assert st.get_last_choice(ctx.base) == {}


def test_set_voice_aimed_at_the_floor_applies(ctx):
    _floor(ctx)
    vp.handle_command({"cmd": "set_voice", "voice": "bf_emma", "pid": PID}, ctx)
    assert st.get_override(PID, ctx.base) == {"voice": "bf_emma"}


def test_set_language_aimed_at_another_session_is_dropped(ctx, other):
    _floor(ctx)
    vp.handle_command({"cmd": "set_language", "language": "German", "pid": other}, ctx)
    assert st.get_override(PID, ctx.base) == {}


def test_random_voice_aimed_at_another_session_is_dropped(ctx, other):
    _floor(ctx)
    vp.handle_command({"cmd": "random_voice", "pid": other}, ctx)
    assert st.get_override(PID, ctx.base) == {}
    vp.handle_command({"cmd": "random_voice", "pid": PID}, ctx)
    assert st.get_override(PID, ctx.base)["voice"] in ("am_puck", "bf_emma")


@pytest.mark.parametrize("bad", ["123", None, 1.5])
def test_a_malformed_pid_is_dropped(ctx, bad):
    _floor(ctx)
    vp.handle_command({"cmd": "set_voice", "voice": "bf_emma", "pid": bad}, ctx)
    assert st.get_override(PID, ctx.base) == {}


def test_a_command_without_a_pid_still_applies(ctx):
    """An older page sends no pid: it keeps working."""
    _floor(ctx)
    vp.handle_command({"cmd": "set_language", "language": "German"}, ctx)
    assert st.get_override(PID, ctx.base)["language"] == "German"


# -- voice precedence per chat (Robert, 2026-11-29) ---------------------------------------------
# "The own session's voice, and the selector in the pill should change to that voice. If I switch
# the voice while the session talks or I answer to it (while I am engaged with the session) - I
# can switch the session's voice to another voice or language." Per chat: a voice the session
# passes (not the install's default) beats the pill's remembered last pick; a pick in the pill for
# that session beats the session's own voice; the last pick only seeds a session that passes none.
# The pill shows each session's actual voice. From the reviewer's probe (t1/explicit.py).

import asyncio  # noqa: E402

PRECEDENCE_POOL = {"English": ["af_sky", "am_adam", "af_heart", "am_echo", "af_bella"],
                   "German": ["p_de_thorsten"]}


@pytest.fixture
def per_chat(ctx, monkeypatch):
    for mod in ("voice_mode.config", "voice_mode.tools.converse"):
        monkeypatch.delitem(sys.modules, mod, raising=False)   # the install default is af_sky
    monkeypatch.setattr(st, "VOICE_POOL", lambda home=None: {k: list(v) for k, v in PRECEDENCE_POOL.items()})
    monkeypatch.setattr(st, "autostart_hook", lambda b: None)
    monkeypatch.setattr(vp, "voices_by_language",
                        lambda home=None, wait=True: {k: list(v) for k, v in PRECEDENCE_POOL.items()})
    st._KEPT_NOTES.clear()
    assert st._install_default() == "af_sky"
    return ctx


@pytest.fixture
def two():
    procs = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(2)]
    yield [p.pid for p in procs]
    for p in procs:
        p.kill()
        p.wait()


def _turn(ctx, pid, label, voice):
    """One converse turn's voice handling: what the session then speaks."""
    asyncio.run(st.enter(pid, label, voice, base=ctx.base))
    return st._read_json(st._session_path(pid, ctx.base))["voice"]


def _engage(ctx, pid, label):
    st._write_json(ctx.base / "last_floor.json", {"pid": pid, "label": label})


def _rows(ctx):
    return {r["pid"]: r["voice"] for r in vp.gather(ctx)["sessions"]}


def test_an_explicit_voice_beats_the_remembered_pick(per_chat, two):
    stack, forum = two
    st.set_last_choice("am_adam", None, per_chat.base)
    assert _turn(per_chat, stack, "STACK", "af_heart") == "af_heart"
    assert _turn(per_chat, forum, "FORUM", "am_echo") == "am_echo"
    assert _turn(per_chat, stack, "STACK", "af_heart") == "af_heart"   # later turns too
    assert st.effective_voice(forum, "am_echo", per_chat.base) == "am_echo"
    assert st.get_override(stack, per_chat.base) == st.get_override(forum, per_chat.base) == {}


def test_a_session_passing_no_voice_gets_the_remembered_pick_first(per_chat, two):
    first, second = two
    st.set_last_choice("am_adam", None, per_chat.base)
    assert _turn(per_chat, first, "a", None) == "am_adam"            # #1901
    got = _turn(per_chat, second, "b", "af_sky")                       # the install default
    assert got in PRECEDENCE_POOL["English"] and got != "am_adam"     # a random free one


def test_a_pill_pick_for_the_engaged_session_changes_only_it(per_chat, two):
    stack, forum = two
    st.set_last_choice("am_adam", None, per_chat.base)
    _turn(per_chat, stack, "STACK", "af_heart")
    _turn(per_chat, forum, "FORUM", "am_echo")
    _engage(per_chat, stack, "STACK")
    vp.handle_command({"cmd": "set_voice", "voice": "af_bella", "pid": stack}, per_chat)
    assert _turn(per_chat, stack, "STACK", "af_heart") == "af_bella"   # the pick beats its own
    assert _turn(per_chat, forum, "FORUM", "am_echo") == "am_echo"     # the other is untouched


def test_a_language_switch_for_the_engaged_session_moves_its_voice(per_chat, two):
    """The switch moves the session's voice to German once its text can be German: a turn that
    still passes its English voice keeps it (the voice follows the language of the text, FELIX
    #1910) and the agent is told to write German; a turn without a voice of its own speaks the
    German pick."""
    stack, forum = two
    _turn(per_chat, stack, "STACK", "af_heart")
    _turn(per_chat, forum, "FORUM", "am_echo")
    _engage(per_chat, stack, "STACK")
    vp.handle_command({"cmd": "set_language", "language": "German", "pid": stack}, per_chat)
    assert _turn(per_chat, stack, "STACK", "af_heart") == "af_heart"   # English text, English voice
    assert "Write your next messages in German." in st.language_note(stack, per_chat.base)
    spoken = _turn(per_chat, stack, "STACK", None)
    assert vp.voice_language(spoken) == "German"
    assert _turn(per_chat, forum, "FORUM", "am_echo") == "am_echo"
    assert st.language_note(forum, per_chat.base) == ""


def test_the_snapshot_shows_each_sessions_actual_voice(per_chat, two):
    stack, forum = two
    st.set_last_choice("am_adam", None, per_chat.base)
    _turn(per_chat, stack, "STACK", "af_heart")
    _turn(per_chat, forum, "FORUM", "am_echo")
    _engage(per_chat, forum, "FORUM")
    s = vp.gather(per_chat)
    assert _rows(per_chat) == {stack: "af_heart", forum: "am_echo"}
    assert (s["floor"]["voice"], s["voice"]) == ("am_echo", "am_echo")
    _engage(per_chat, stack, "STACK")
    vp.handle_command({"cmd": "set_voice", "voice": "af_bella", "pid": stack}, per_chat)
    s = vp.gather(per_chat)
    assert (s["floor"]["voice"], s["voice"]) == ("af_bella", "af_bella")   # before its next turn
    assert _rows(per_chat) == {stack: "af_bella", forum: "am_echo"}


def test_a_pick_for_one_chat_does_not_pin_an_explicit_chat(per_chat, two):
    """keep_other_chats used to give an explicit chat a 'kept' override holding the old last
    pick; such an override must not beat the voice the chat passes."""
    stack, forum = two
    st.set_last_choice("am_adam", None, per_chat.base)
    _turn(per_chat, stack, "STACK", "af_heart")
    _turn(per_chat, forum, "FORUM", "am_echo")
    _engage(per_chat, stack, "STACK")
    vp.handle_command({"cmd": "set_voice", "voice": "af_bella", "pid": stack}, per_chat)
    st.set_override(forum, "am_adam", None, per_chat.base, assigned="kept")   # from before the fix
    assert _turn(per_chat, forum, "FORUM", "am_echo") == "am_echo"
    assert _rows(per_chat)[forum] == "am_echo"


def test_per_chat_off_the_pick_still_replaces_a_voice_of_the_same_language(per_chat, two, monkeypatch):
    monkeypatch.setenv("VOICEMODE_VOICE_PER_CHAT", "false")
    stack, _ = two
    st.set_last_choice("am_adam", None, per_chat.base)
    assert _turn(per_chat, stack, "STACK", "af_heart") == "am_adam"   # today's behaviour


def test_a_voice_only_pick_still_gives_way_to_a_voice_of_another_language(per_chat, two):
    """Kept from FELIX #1910: a pick without a language is a voice, not a language switch; a
    caller voice of another language (Spanish text) is still kept, and the agent told."""
    stack, _ = two
    _turn(per_chat, stack, "STACK", "af_heart")
    _engage(per_chat, stack, "STACK")
    vp.handle_command({"cmd": "set_voice", "voice": "af_bella", "pid": stack}, per_chat)
    assert st.get_override(stack, per_chat.base) == {"voice": "af_bella"}
    assert st.effective_voice(stack, "em_alex", per_chat.base) == "em_alex"
    assert "em_alex (Spanish)" in st.result_note(stack, base=per_chat.base)


def test_a_language_pick_gives_way_to_a_voice_of_another_language(per_chat, two):
    """FELIX #1910 for language picks too: a German pick must not read Spanish text. The
    session passes em_alex for Spanish text; em_alex speaks that turn, and the agent is told."""
    stack, _ = two
    _turn(per_chat, stack, "STACK", "af_heart")
    _engage(per_chat, stack, "STACK")
    st.set_override(stack, "dm_martin", "German", per_chat.base)
    assert st.effective_voice(stack, "em_alex", per_chat.base) == "em_alex"
    note = st.result_note(stack, base=per_chat.base)
    assert "em_alex (Spanish), not the pill's dm_martin (German)" in note
    assert st.get_override(stack, per_chat.base) == {"voice": "dm_martin", "language": "German"}
    assert st.effective_voice(stack, None, per_chat.base) == "dm_martin"   # the pick still holds


def test_a_language_pick_of_the_same_language_still_wins(per_chat, two):
    """Robert: while engaged, he can switch the session's voice; a pick of the caller voice's
    own language replaces it."""
    stack, _ = two
    _turn(per_chat, stack, "STACK", "af_heart")
    _engage(per_chat, stack, "STACK")
    st.set_override(stack, "am_adam", "English", per_chat.base)
    assert _turn(per_chat, stack, "STACK", "af_heart") == "am_adam"


def test_a_voice_passed_later_beats_the_random_one(per_chat, two):
    """Robert's order: the session's own voice (2) beats a random one (4). A chat that started with
    no voice got a random voice; when it later passes its own, it speaks its own (reviewer, n=3)."""
    ctx = per_chat
    a, b = two
    _turn(ctx, a, "first", None)                       # the first chat: default / last pick
    first = _turn(ctx, b, "second", None)              # the second: a random voice
    own = next(v for v in ("am_echo", "af_bella", "am_adam") if v != first)   # never the random one
    assert _turn(ctx, b, "second", own) == own


# -- Another voice for a chat that passes its own voice (live try 2026-12-05, n=1) -------------
# Session 2413621 passed dm_martin itself (own_voice). Five Another voice clicks each wrote an
# override (p_de_thorsten_emotional), but marked assigned="random", which _choice() ignores for
# a chat with its own voice: the floor kept dm_martin and the click did nothing visible.

def _own_voice_floor(ctx, voice="dm_martin"):
    st.register_session(PID, "orb-dictate", voice, ctx.base, own=voice)
    st.mark_stopped(PID, True, ctx.base)                       # voice was off in that chat
    st._write_json(ctx.base / "last_floor.json", {"pid": PID, "label": "orb-dictate"})


def test_another_voice_changes_a_chat_that_passes_its_own_voice(ctx, other, monkeypatch):
    german = {"German": ["dm_martin", "p_de_thorsten", "p_de_eva", "p_de_kerstin"]}
    monkeypatch.setattr(vp, "voices_by_language", lambda home=None, wait=True: {k: list(v) for k, v in german.items()})
    _own_voice_floor(ctx)
    st.register_session(other, "immobilien", "p_de_thorsten", ctx.base, own="p_de_thorsten")
    pid = vp.gather(ctx)["floor"]["pid"]                        # what the Orb page sends with it
    assert vp.handle_command({"cmd": "random_voice", "pid": pid}, ctx) is None
    after = vp.gather(ctx)["floor"]["voice"]
    assert after in ("p_de_eva", "p_de_kerstin")
    assert st.effective_voice(PID, "dm_martin", ctx.base) == after   # and the chat speaks it


def test_another_voice_that_changes_nothing_says_so(ctx, monkeypatch):
    monkeypatch.setattr(vp, "voices_by_language", lambda home=None, wait=True: {"German": ["dm_martin"]})
    _own_voice_floor(ctx)
    reply = vp.handle_command({"cmd": "random_voice", "pid": PID}, ctx)
    assert reply["window"]["another_voice"] == "none"
    assert "German" in reply["window"]["detail"]


def test_another_voice_before_the_voice_list_is_known_says_so(ctx, monkeypatch):
    monkeypatch.setattr(vp, "voices_by_language", lambda home=None, wait=True: {})
    _own_voice_floor(ctx)
    reply = vp.handle_command({"cmd": "random_voice", "pid": PID}, ctx)
    assert reply["window"]["another_voice"] == "none"


def test_another_voice_aimed_elsewhere_says_so(ctx, other):
    _floor(ctx)
    reply = vp.handle_command({"cmd": "random_voice", "pid": other}, ctx)
    assert reply["window"]["another_voice"] == "none"
    assert reply["window"]["detail"] == "the speaking chat changed; try again"


# Review 2026-12-07: every refusal said "the speaking chat changed", also with no floor at all
# or a pid that is not a number. Each case gets its own reason.
def test_another_voice_aimed_with_no_floor_says_there_is_no_chat(ctx):
    reply = vp.handle_command({"cmd": "random_voice", "pid": PID}, ctx)
    assert reply["window"] == {"another_voice": "none", "detail": "no chat to change"}


def test_another_voice_with_a_pid_that_is_not_a_number_says_so(ctx):
    _floor(ctx)
    for bad in ("123", None, 1.5, True):
        reply = vp.handle_command({"cmd": "random_voice", "pid": bad}, ctx)
        assert reply["window"]["another_voice"] == "none"
        assert reply["window"]["detail"] == "the page named no chat; try again", bad
