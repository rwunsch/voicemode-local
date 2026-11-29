"""patches/patch_conversation_text.py against pristine voice-mode 9.2.0 (VM812_SRC's package).

VOICEMODE_SAVE_CONVERSATION_TEXT=false stops voice-mode storing what was said and heard:
  - conversation_logger writes no exchanges_<date>.jsonl (callers still get None back);
  - the event log keeps every event, but TTS_START and STT_COMPLETE carry "chars" (the
    text's length) instead of "message" / "text";
  - config.save_transcription saves nothing, even with SAVE_TRANSCRIPTIONS / SAVE_ALL / DEBUG.
Unset (the default), every store is byte-for-byte what pristine voice-mode writes.
9.x's heard log has the same switch through patch_heard_text_switch.py (its own tests).

Each case runs in a child process with its own HOME and base dir, against the full pristine
package (VM812_SRC/../pkg/voice_mode) and the same package after patches/apply.py.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PATCHES = REPO / "patches"
PATCH = PATCHES / "patch_conversation_text.py"
MARKER = "voicemode-local conversation text"
SETTING = "VOICEMODE_SAVE_CONVERSATION_TEXT"
TARGETS = ["conversation_logger.py", "core.py", "tools/converse.py", "config.py"]


def _pkg_src() -> Path:
    raw = os.environ.get("VM812_SRC")
    if not raw:
        pytest.skip("VM812_SRC not set (dir holding pristine 8.12.0 sources)")
    pkg = Path(raw).parent / "pkg" / "voice_mode"
    if not (pkg / "conversation_logger.py").is_file():
        pytest.fail(f"no pristine package beside VM812_SRC: {pkg}")
    return pkg


@pytest.fixture(scope="module")
def pristine(tmp_path_factory):
    root = tmp_path_factory.mktemp("pristine")
    shutil.copytree(_pkg_src(), root / "voice_mode")
    return root


@pytest.fixture(scope="module")
def patched(tmp_path_factory):
    root = tmp_path_factory.mktemp("patched")
    shutil.copytree(_pkg_src(), root / "voice_mode")
    r = subprocess.run([sys.executable, str(PATCHES / "apply.py"), "--package-dir", str(root / "voice_mode")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return root


PROBE = r'''
import asyncio, json, os, random, sys, textwrap
from datetime import datetime as _dt

CASE = sys.argv[1]
SPOKEN = "SECRET SPOKEN WORDS " * 15          # 300 characters: TTS_START cuts at 200
HEARD = "SECRET HEARD WORDS"

if CASE == "exchanges":
    random.seed(7)
    from voice_mode import conversation_logger as cl

    class Fixed(_dt):
        @classmethod
        def now(cls, tz=None):
            return _dt(2026, 11, 29, 12, 0, 0, tzinfo=tz)
    cl.datetime = Fixed
    log = cl.get_conversation_logger()
    out = [log.log_tts(SPOKEN, voice="af_sky", model="tts-1", timing="ttfa 1.0s, gen 1.5s"),
           log.log_stt(HEARD, model="whisper-1", timing="record 3.0s, stt 0.5s")]
    print(json.dumps(out))

elif CASE in ("tts", "stt"):
    from voice_mode.utils import event_logger as el
    events = []

    class Recorder(el.EventLogger):
        def __init__(self):
            self.enabled = False
        def log_event(self, event_type, data=None):
            events.append([event_type, data])
    el._event_logger = Recorder()
    if CASE == "tts":
        from voice_mode import core
        for fn in (core.text_to_speech, core.synthesize_tts_audio):
            try:   # no client: TTS_START is logged, then the request fails at once
                asyncio.run(fn(SPOKEN, {}, "tts-1", "af_sky", "http://127.0.0.1:9/v1"))
            except BaseException:
                pass
    else:
        # converse's STT event block, lifted out of the tool and run as written.
        import voice_mode
        path = os.path.join(os.path.dirname(voice_mode.__file__), "tools", "converse.py")
        lines = open(path, encoding="utf-8").read().split("\n")
        start = next(i for i, l in enumerate(lines) if "# Log STT complete with metrics" in l) + 1
        end = next(i for i in range(start, len(lines))
                   if "event_logger.log_event(event_logger.STT_NO_SPEECH, stt_event_data)" in lines[i])
        block = textwrap.dedent("\n".join(lines[start:end + 1]))
        ns = {"event_logger": el._event_logger, "response_text": HEARD, "SAMPLE_RATE": 24000, "CHANNELS": 1,
              "stt_metrics": {"file_size_bytes": 10, "request_time_ms": 20, "is_local": True}}
        exec(block, ns)
    print(json.dumps([e for e in events if e[0] in ("TTS_START", "STT_COMPLETE")]))

elif CASE == "transcript":
    from voice_mode import config
    config.TRANSCRIPTIONS_DIR.mkdir(parents=True, exist_ok=True)
    p = config.save_transcription("Assistant: " + SPOKEN + "\n\nUser: " + HEARD, prefix="conversation",
                                  metadata={"type": "conversation"})
    print(json.dumps({"returned": str(p) if p else None,
                      "files": sorted(os.listdir(config.TRANSCRIPTIONS_DIR))}))
'''


def _run(root, tmp_path, case, env=None, cwd=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    base = {k: v for k, v in os.environ.items() if not k.startswith("VOICEMODE_")}
    e = dict(base, HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(root),
             VOICEMODE_SKIP_STARTUP_CHECKS="true", VOICEMODE_BASE_DIR=str(home / ".voicemode"))
    e.update(env or {})
    out = subprocess.run([sys.executable, "-X", "utf8", str(probe), case], capture_output=True, text=True,
                         env=e, timeout=180, cwd=str(cwd or tmp_path))
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1]), home


def _exchanges(home):
    d = home / ".voicemode" / "logs" / "conversations"
    return {p.name: p.read_bytes() for p in sorted(d.glob("exchanges_*.jsonl"))} if d.is_dir() else {}


# -- off -----------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["false", "0", " No ", '"off"'])
def test_off_no_exchanges_file_and_callers_get_none(patched, tmp_path, value):
    returns, home = _run(patched, tmp_path, "exchanges", {SETTING: value})
    assert returns == [None, None]
    assert _exchanges(home) == {}


def test_off_from_voicemode_env_too(patched, tmp_path):
    home = tmp_path / "home"
    (home / ".voicemode").mkdir(parents=True)
    (home / ".voicemode" / "voicemode.env").write_text(f"{SETTING}=false\n")
    _, home = _run(patched, tmp_path, "exchanges")
    assert _exchanges(home) == {}


def test_off_tts_start_carries_only_the_length(patched, tmp_path):
    events, _ = _run(patched, tmp_path, "tts", {SETTING: "false"})
    assert [e[0] for e in events] == ["TTS_START", "TTS_START"]   # text_to_speech, synthesize_tts_audio
    for _, data in events:
        assert data == {"chars": 300, "voice": "af_sky", "model": "tts-1"}
    assert "SECRET" not in json.dumps(events)


def test_off_stt_complete_carries_only_the_length(patched, tmp_path):
    events, _ = _run(patched, tmp_path, "stt", {SETTING: "false"})
    assert len(events) == 1 and events[0][0] == "STT_COMPLETE"
    data = events[0][1]
    assert data["chars"] == len("SECRET HEARD WORDS") and "text" not in data
    assert data["metrics"]["request_time_ms"] == 20       # the numbers stay
    assert "SECRET" not in json.dumps(events)


@pytest.mark.parametrize("save", ["VOICEMODE_SAVE_TRANSCRIPTIONS", "VOICEMODE_SAVE_ALL", "VOICEMODE_DEBUG"])
def test_off_no_transcription_file_even_when_saving_is_on(pristine, patched, tmp_path, save):
    before, _ = _run(pristine, tmp_path / "a", "transcript", {save: "true"})
    assert before["returned"] and len(before["files"]) == 1      # the instrument can see a file
    after, _ = _run(patched, tmp_path / "b", "transcript", {save: "true", SETTING: "false"})
    assert after == {"returned": None, "files": []}


# -- on (the default): byte-for-byte as pristine --------------------------------------------

@pytest.mark.parametrize("value", [None, "true"], ids=["unset", "true"])
def test_on_exchanges_are_byte_identical_to_pristine(pristine, patched, tmp_path, value):
    env = {SETTING: value} if value else {}
    work = tmp_path / "work"          # the record's project_path is the working folder
    work.mkdir()
    r_old, home_old = _run(pristine, tmp_path / "a", "exchanges", env, cwd=work)
    r_new, home_new = _run(patched, tmp_path / "b", "exchanges", env, cwd=work)
    old, new = _exchanges(home_old), _exchanges(home_new)
    assert r_old == r_new == [None, None]
    assert len(old) == 1 and b"SECRET HEARD WORDS" in next(iter(old.values()))
    assert new == old


@pytest.mark.parametrize("case", ["tts", "stt"])
def test_on_events_are_identical_to_pristine(pristine, patched, tmp_path, case):
    old, _ = _run(pristine, tmp_path / "a", case)
    new, _ = _run(patched, tmp_path / "b", case)
    assert old and json.dumps(new) == json.dumps(old)       # same keys, same order, same text
    assert "SECRET" in json.dumps(new)


def test_on_transcription_is_saved_as_before(patched, tmp_path):
    out, _ = _run(patched, tmp_path, "transcript", {"VOICEMODE_SAVE_TRANSCRIPTIONS": "true"})
    assert out["returned"] and len(out["files"]) == 1


# -- the patch itself ---------------------------------------------------------------------

def test_every_text_event_site_is_covered(patched):
    pkg = patched / "voice_mode"
    core = (pkg / "core.py").read_text(encoding="utf-8")
    converse = (pkg / "tools" / "converse.py").read_text(encoding="utf-8")
    assert '"message": text[:200]' not in core
    assert core.count("TTS_START, {") == 2 == core.count('_vml_event_text("message", text, 200)')
    assert 'stt_event_data["text"]' not in converse
    assert (pkg / "conversation_text.py").is_file()
    for rel in TARGETS:
        assert MARKER in (pkg / rel).read_text(encoding="utf-8"), rel


# A tripwire on upstream, not on the patch: every place in the package that puts spoken or
# heard text into the event log is one the patch covers. A new one fails here, so it gets
# covered instead of leaking text with the switch off. Read on 9.2.0, 2026-11-29.
TEXT_EVENT_SITES = {
    "TTS_START, {": {"core.py": 2, "utils/event_logger.py": 1},        # core: covered; event_logger: log_tts_start
    "STT_COMPLETE, ": {"tools/converse.py": 1, "utils/event_logger.py": 1},  # converse: covered; log_stt_complete
}


def test_no_text_event_site_outside_the_patch():
    pkg = _pkg_src()
    for needle, want in TEXT_EVENT_SITES.items():
        found = {}
        for f in sorted(pkg.rglob("*.py")):
            n = f.read_text(encoding="utf-8").count(needle)
            if n:
                found[f.relative_to(pkg).as_posix()] = n
        assert found == want, needle
    # event_logger's log_tts_start / log_stt_complete write text too, and have no caller.
    for name in ("log_tts_start(", "log_stt_complete("):
        calls = [f.relative_to(pkg).as_posix() for f in sorted(pkg.rglob("*.py"))
                 for line in f.read_text(encoding="utf-8").splitlines()
                 if name in line and not line.lstrip().startswith("def ")]
        assert calls == [], (name, calls)


def test_idempotent(patched, tmp_path):
    pkg = patched / "voice_mode"
    once = {rel: (pkg / rel).read_bytes() for rel in TARGETS}
    for rel in TARGETS:
        r = subprocess.run([sys.executable, str(PATCH), str(pkg / rel)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    assert {rel: (pkg / rel).read_bytes() for rel in TARGETS} == once


@pytest.mark.parametrize("rel", TARGETS)
def test_drift_fails_naming_the_anchor_and_writes_nothing(tmp_path, rel):
    target = tmp_path / Path(rel).name
    target.write_bytes(b"x = 1\n")
    r = subprocess.run([sys.executable, str(PATCH), str(target)], capture_output=True, text=True)
    assert r.returncode == 1
    assert "anchor" in r.stderr and "voice-mode has changed" in r.stderr
    assert target.read_bytes() == b"x = 1\n"


def test_an_unknown_file_is_refused(tmp_path):
    target = tmp_path / "server.py"
    target.write_bytes(b"x = 1\n")
    r = subprocess.run([sys.executable, str(PATCH), str(target)], capture_output=True, text=True)
    assert r.returncode == 1 and "not a file this patch knows" in r.stderr


def test_keeps_crlf(tmp_path):
    src = _pkg_src()
    for rel in TARGETS:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((src / rel).read_bytes().replace(b"\n", b"\r\n"))
        r = subprocess.run([sys.executable, str(PATCH), str(target)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        data = target.read_bytes()
        assert MARKER.encode() in data and b"\n" not in data.replace(b"\r\n", b""), rel
