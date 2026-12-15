"""Voice state from another voice home, read only (dictation standalone, Task 2).

On Windows the dictation helper reads the WSL voice's state from a configured voice home
(VOICEMODE_DICTATE_VOICE_HOME, e.g. \\\\wsl.localhost\\<distro>\\home\\<user>\\.voicemode): the
listening heartbeat, the pill's Mute mic and its Pause. It only reads: a WSL pid never exists as
seen from Windows, so the local is_paused() would delete the WSL pill's pause.

SAFETY: every home here is a temp folder; nothing reads the real ~/.voicemode or a real \\\\wsl path.
"""
import builtins
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

PATCHES = Path(__file__).resolve().parent.parent / "patches"
sys.path.insert(0, str(PATCHES))
import dictation  # noqa: E402
import dictation_voice_home as vh  # noqa: E402
import voice_pill_state as st  # noqa: E402
from hotkeys import parse  # noqa: E402

NOW = 1_800_000_000.0
DEAD_PID = 2 ** 22 + 12345   # above Linux's pid_max default; never a live process here


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv(vh.HOME_SETTING, raising=False)
    h = tmp_path / "wsl-voicemode"
    (h / "pill").mkdir(parents=True)
    return h


def _put(home, name, obj):
    (home / "pill" / name).write_text(obj if isinstance(obj, str) else json.dumps(obj),
                                      encoding="utf-8")


def _local_free(**kw):
    """voice_state_reader with the local state injected as free."""
    return dictation.voice_state_reader(status=lambda: {}, paused=lambda: False,
                                        muted=lambda: False, **kw)


# -- voice_home -------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    (None, None), ("", None), ("   ", None), ('""', None),
    ("/x/.voicemode", Path("/x/.voicemode")),
    ('"/x/.voicemode"', Path("/x/.voicemode")),
    (r"\\wsl.localhost\Ubuntu\home\u\.voicemode", Path(r"\\wsl.localhost\Ubuntu\home\u\.voicemode")),
])
def test_voice_home_from_the_setting(raw, want):
    read = lambda name, default=None: raw if name == vh.HOME_SETTING else default  # noqa: E731
    assert vh.voice_home(read) == want


@pytest.mark.parametrize("raw", [r"\\wsl.localhost\Ubuntu\home\u\.voicemode",
                                 r'"\\wsl.localhost\Ubuntu\home\u\.voicemode"'])
def test_a_wsl_localhost_home_keeps_its_windows_form(raw):
    """Parked from Task 2: on Linux Path(raw) == Path(raw) proves nothing; the text handed on
    must still be the same UNC path as Windows reads it."""
    from pathlib import PureWindowsPath
    read = lambda name, default=None: raw if name == vh.HOME_SETTING else default  # noqa: E731
    got = PureWindowsPath(str(vh.voice_home(read)))
    assert got == PureWindowsPath(r"\\wsl.localhost\Ubuntu\home\u\.voicemode")
    assert got.anchor == "\\\\wsl.localhost\\Ubuntu\\"
    assert got.parts[1:] == ("home", "u", ".voicemode")
    assert PureWindowsPath(str(got / "pill" / "listening.json")) == \
        PureWindowsPath(r"\\wsl.localhost\Ubuntu\home\u\.voicemode\pill\listening.json")


def test_voice_home_reads_the_environment_by_default(home, monkeypatch):
    assert vh.voice_home() is None
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    assert vh.voice_home() == home


# -- remote_state: each file -------------------------------------------------------------------

def test_an_empty_home_is_free(home):
    assert vh.remote_state(home, NOW) == "free"


@pytest.mark.parametrize("until,want", [
    (NOW + 1.5, "listening"),
    (NOW + 0.01, "listening"),
    (NOW, "free"),                 # until must be later than now
    (NOW - 0.5, "free"),           # the server died: stale
    (NOW + 9.9, "listening"),
    (NOW + 10.5, "free"),          # clock skew (sleep): more than 10 s ahead counts as stale
    (NOW + 3600, "free"),
])
def test_listening_heartbeat(home, until, want):
    _put(home, "listening.json", {"until": until})
    assert vh.remote_state(home, NOW) == want


@pytest.mark.parametrize("body", ["{", '{"until": "soon"}', "[1]", '{"until": true}', ""])
def test_a_bad_heartbeat_is_free(home, body):
    _put(home, "listening.json", body)
    assert vh.remote_state(home, NOW) == "free"


def test_the_clock_is_read_when_now_is_omitted(home):
    _put(home, "listening.json", {"until": time.time() + 1.5})
    assert vh.remote_state(home) == "listening"


@pytest.mark.parametrize("body,want", [
    ({"on": True, "revision": 5}, "muted"),
    ({"on": False, "revision": 5}, "free"),
    ("{not json", "muted"),                   # exists but cannot be parsed: a mute fails closed
    ({"on": "yes", "revision": 5}, "muted"),
    ({"on": False}, "muted"),                 # the local reader's shape rule, unchanged
    ("[]", "muted"),
])
def test_mic_mute(home, body, want):
    _put(home, "mic-mute.json", body)
    assert vh.remote_state(home, NOW) == want


@pytest.mark.parametrize("body", [{"owner": DEAD_PID}, {}, "garbage"])
def test_paused_present_is_muted(home, body):
    _put(home, "paused.json", body)
    assert vh.remote_state(home, NOW) == "muted"


def test_listening_wins_over_muted(home):
    _put(home, "paused.json", {"owner": 1})
    _put(home, "listening.json", {"until": NOW + 1})
    assert vh.remote_state(home, NOW) == "listening"


def test_a_home_that_does_not_exist_is_free(tmp_path):
    assert vh.remote_state(tmp_path / "no-such-home", NOW) == "free"
    assert not (tmp_path / "no-such-home").exists()          # and it was not created


def test_a_home_whose_pill_folder_cannot_be_read_is_free(tmp_path, monkeypatch):
    h = tmp_path / "h"
    real_stat = os.stat

    def stat(path, *a, **kw):
        if str(path).startswith(str(h)):
            raise PermissionError(13, "denied")
        return real_stat(path, *a, **kw)
    monkeypatch.setattr(vh.os, "stat", stat)
    assert vh.remote_state(h, NOW) == "free"


# -- the trap: read only ----------------------------------------------------------------------

def _snapshot(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [""] + sorted(dirnames) + sorted(filenames):
            p = os.path.join(dirpath, name) if name else dirpath
            s = os.lstat(p)
            out[os.path.relpath(p, root)] = (s.st_mode, s.st_mtime_ns, s.st_size, s.st_ino)
    return out


def test_a_paused_json_whose_owner_is_gone_here_stays(home):
    """The local is_paused() deletes it (its owner pid is not alive); from Windows a WSL pid is
    never alive, so that would delete the WSL pill's pause."""
    assert not st.pid_exists(DEAD_PID)
    _put(home, "paused.json", {"owner": DEAD_PID})
    assert vh.remote_state(home, NOW) == "muted"
    assert (home / "pill" / "paused.json").exists()
    assert json.loads((home / "pill" / "paused.json").read_text()) == {"owner": DEAD_PID}


def test_reads_change_nothing_in_the_voice_home(home):
    os.chmod(home, 0o755)
    os.chmod(home / "pill", 0o755)      # _base() would chmod this to 0700: it must not run
    _put(home, "paused.json", {"owner": DEAD_PID})
    _put(home, "mic-mute.json", {"on": False, "revision": 1})   # so the pause is read too
    _put(home, "listening.json", {"until": NOW - 100})
    (home / "voicemode.env").write_text("VOICEMODE_PTT_KEY=ctrl+alt+space\n", encoding="utf-8")
    old = os.stat(home).st_mtime_ns - 10_000_000_000
    for p in [home, home / "pill"] + list((home / "pill").iterdir()) + [home / "voicemode.env"]:
        os.utime(p, ns=(old, old))      # so a rewrite in the same clock tick still shows
    before = _snapshot(home)
    for _ in range(3):
        vh.remote_state(home, NOW)
        vh.remote_state(home, NOW + 1000)
        _local_free(homes=[home])()
        dictation.same_as_talk(parse("ctrl+shift+f9"), lambda n, d=None: d, homes=[home])
    assert _snapshot(home) == before


def test_an_empty_pill_folder_is_not_created(tmp_path):
    h = tmp_path / "h"
    h.mkdir()
    assert vh.remote_state(h, NOW) == "free"
    assert list(h.iterdir()) == []


# -- voice_state_reader with homes ------------------------------------------------------------

def test_the_reader_reads_each_home_after_the_local_state(home, tmp_path):
    other = tmp_path / "other"
    (other / "pill").mkdir(parents=True)
    read = _local_free(homes=[other, home], now=lambda: NOW)
    assert read() == "free"
    _put(home, "mic-mute.json", {"on": True, "revision": 1})
    assert read() == "muted"
    _put(other, "listening.json", {"until": NOW + 1})
    assert read() == "listening"


def test_local_state_comes_first(home):
    _put(home, "mic-mute.json", {"on": True, "revision": 1})
    read = dictation.voice_state_reader(status=lambda: {"listening": True}, paused=lambda: False,
                                        muted=lambda: False, homes=[home], now=lambda: NOW)
    assert read() == "listening"


def test_a_local_error_still_reads_the_homes(home):
    def broken():
        raise OSError("no socket")
    _put(home, "paused.json", {"owner": 1})
    read = dictation.voice_state_reader(status=broken, paused=lambda: False,
                                        muted=lambda: False, homes=[home], now=lambda: NOW)
    assert read() == "muted"
    (home / "pill" / "paused.json").unlink()
    with pytest.raises(OSError):        # unchanged: Dictation takes it as free
        read()


def test_a_slow_home_is_free_within_the_bound(home, monkeypatch):
    real = vh.remote_state

    def slow(h, now=None):
        time.sleep(1.0)
        return "listening"
    monkeypatch.setattr(vh, "remote_state", slow)
    read = _local_free(homes=[home])
    began = time.monotonic()
    assert read() == "free"
    assert time.monotonic() - began < 0.35
    monkeypatch.setattr(vh, "remote_state", real)


def test_the_bound_covers_local_and_all_homes_together(home, tmp_path, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(vh, "remote_state", lambda h, now=None: gate.wait(5) and "free")
    read = dictation.voice_state_reader(status=lambda: time.sleep(0.2) or {}, paused=lambda: False,
                                        muted=lambda: False,
                                        homes=[home, tmp_path / "a", tmp_path / "b"])
    began = time.monotonic()
    assert read() == "free"
    assert time.monotonic() - began < 0.35
    gate.set()


def _home_threads():
    return [t for t in threading.enumerate() if t.name == vh.THREAD_NAME and t.is_alive()]


def test_a_stuck_home_never_has_more_than_one_reader(home, monkeypatch):
    gate = threading.Event()
    calls = []

    def stuck(h, now=None):
        calls.append(h)
        gate.wait(10)
        return "listening"
    monkeypatch.setattr(vh, "remote_state", stuck)
    read = _local_free(homes=[home])
    earlier = set(_home_threads())          # other tests' slow reads may still be ending
    try:
        for _ in range(6):
            assert read() == "free"
        mine = [t for t in _home_threads() if t not in earlier]
        assert len(mine) == 1
        assert len(calls) == 1
    finally:
        gate.set()
    mine[0].join(5)
    assert not mine[0].is_alive()
    monkeypatch.setattr(vh, "remote_state", lambda h, now=None: "muted")
    assert read() == "muted"          # once the stuck read ended, the next press reads again


def test_one_stuck_home_does_not_hide_another(home, tmp_path, monkeypatch):
    gate = threading.Event()
    other = tmp_path / "other"
    real = vh.remote_state

    def state(h, now=None):
        if Path(h) == home:
            gate.wait(10)
            return "free"
        return "muted"
    monkeypatch.setattr(vh, "remote_state", state)
    try:
        assert _local_free(homes=[home, other])() == "muted"
    finally:
        gate.set()
    monkeypatch.setattr(vh, "remote_state", real)


def test_an_unset_voice_home_reads_no_remote_file(tmp_path, monkeypatch):
    decoy = tmp_path / "decoy"
    (decoy / "pill").mkdir(parents=True)
    (decoy / "pill" / "paused.json").write_text("{}")
    monkeypatch.delenv(vh.HOME_SETTING, raising=False)
    read = _local_free()                   # homes from the setting: unset
    opened, stats = [], []
    real_open, real_stat = builtins.open, os.stat
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: opened.append(str(p)) or real_open(p, *a, **k))
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: stats.append(str(p)) or real_stat(p, *a, **k))
    assert read() == "free"
    assert opened == []
    assert [p for p in stats if "pill" in p] == []


def test_the_voice_home_setting_is_read_by_default(home, monkeypatch):
    _put(home, "listening.json", {"until": time.time() + 1.5})
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    assert _local_free()() == "listening"


# -- the talk key from the voice home ---------------------------------------------------------

def _no_settings(name, default=None):
    return default


def test_the_talk_key_only_in_the_homes_voicemode_env_is_the_same_keys(home):
    (home / "voicemode.env").write_text("VOICEMODE_PTT_KEY=ctrl+alt+space\n", encoding="utf-8")
    hk = parse("ctrl+alt+space")
    msg = dictation.same_as_talk(hk, _no_settings, homes=[home])
    assert "push-to-talk" in msg and "Ctrl+Alt+Space" in msg and dictation.KEY_SETTING in msg
    assert dictation.same_as_talk(hk, _no_settings, homes=[]) == ""        # local only: Ctrl+Space
    assert dictation.same_as_talk(parse("ctrl+shift+f9"), _no_settings, homes=[home]) == ""


def test_the_homes_talk_key_is_not_used_while_push_to_talk_is_off_here(home):
    (home / "voicemode.env").write_text("VOICEMODE_PTT_KEY=ctrl+alt+space\n", encoding="utf-8")
    read = lambda name, default=None: "false" if name == dictation.TALK_ENABLED_SETTING else default  # noqa: E731
    assert dictation.same_as_talk(parse("ctrl+alt+space"), read, homes=[home]) == ""


def test_a_missing_or_slow_home_env_is_no_conflict(home, tmp_path, monkeypatch):
    hk = parse("ctrl+alt+space")
    assert dictation.same_as_talk(hk, _no_settings, homes=[tmp_path / "gone"]) == ""
    monkeypatch.setattr(vh, "HOME_ENV_TIMEOUT_S", 0.1)
    gate = threading.Event()
    monkeypatch.setattr(vh, "_read_home_env", lambda h: gate.wait(5) and {})
    began = time.monotonic()
    assert dictation.same_as_talk(hk, _no_settings, homes=[home]) == ""
    assert time.monotonic() - began < 0.5
    gate.set()


def test_the_talk_key_from_the_voice_home_setting_by_default(home, monkeypatch):
    (home / "voicemode.env").write_text('VOICEMODE_PTT_KEY="ctrl+alt+space"\r\n', encoding="utf-8")
    monkeypatch.setenv(vh.HOME_SETTING, str(home))
    for name in ("VOICEMODE_PTT_KEY", "VOICEMODE_PTT_ENABLED", "VOICEMODE_PTT_MACOS_MODIFIERS"):
        monkeypatch.delenv(name, raising=False)
    assert dictation.same_as_talk(parse("ctrl+alt+space"))       # the local settings reader
